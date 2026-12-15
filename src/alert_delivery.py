"""Durable monitoring alert handoff with idempotent receiver custody.

No network action is triggered by an alert other than the configured receipt
handoff. Receipt acknowledgment is not evidence of human notification.
"""

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from src import db, lease_clock

MAX_BATCH = 100
MAX_BODY = 128 * 1024
MAX_RECEIPT = 4096
ATTEMPTS = 5
LEASE_SECONDS = 60
HEX = re.compile(r"[a-f0-9]{16,64}")
NAME = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
RFC3339 = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})")
FIELDS = {"source", "fingerprint", "alertname", "severity", "status", "starts_at", "ends_at"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def strict_json(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON member.")
            result[key] = value
        return result

    def invalid(_):
        raise ValueError("Invalid JSON constant.")

    def finite_float(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("Invalid JSON number.")
        return parsed

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid, parse_float=finite_float)


def timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("Invalid alert timestamp.")
    match = RFC3339.fullmatch(value)
    if match is None:
        raise ValueError("Invalid alert timestamp.")
    seconds, fraction, offset = match.groups()
    parsed = datetime.fromisoformat(seconds + offset.replace("Z", "+00:00"))
    if parsed.year < 2000:
        raise ValueError("Invalid alert timestamp.")
    utc = parsed.astimezone(timezone.utc)
    # Preserve nanosecond occurrence identity even on Python 3.10.
    return utc.strftime("%Y-%m-%dT%H:%M:%S") + "." + (fraction or "").ljust(9, "0") + "Z"


def token(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("Invalid alert identity.")
    return value


def normalized_event(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise ValueError("Invalid alert event.")
    status = value["status"]
    if status not in ("firing", "resolved"):
        raise ValueError("Invalid alert status.")
    starts = timestamp(value["starts_at"])
    ends = timestamp(value["ends_at"]) if status == "resolved" else None
    if status == "resolved" and ends < starts:
        raise ValueError("Invalid alert interval.")
    if status == "firing" and value["ends_at"] is not None:
        raise ValueError("A firing alert must not include an end time.")
    return {
        "source": token(value["source"], NAME),
        "fingerprint": token(value["fingerprint"], HEX),
        "alertname": token(value["alertname"], NAME),
        "severity": token(value["severity"], NAME),
        "status": status, "starts_at": starts, "ends_at": ends,
    }


def normalize_batch(body, source):
    """Deduplicate per alert occurrence, independent of Alertmanager group batching."""
    if not isinstance(body, dict) or body.get("version") != "4":
        raise ValueError("Expected Alertmanager webhook version 4.")
    # A truncated delivery cannot establish complete custody.
    if type(body.get("truncatedAlerts")) is not int or body["truncatedAlerts"] != 0:
        raise ValueError("Truncated alert batch.")
    alerts = body.get("alerts")
    if not isinstance(alerts, list) or not 1 <= len(alerts) <= MAX_BATCH:
        raise ValueError("Invalid alert batch size.")
    events = {}
    for item in alerts:
        if not isinstance(item, dict) or not isinstance(item.get("labels"), dict):
            raise ValueError("Invalid alert.")
        labels = item["labels"]
        event = normalized_event({
            "source": source, "fingerprint": item.get("fingerprint"),
            "alertname": labels.get("alertname"), "severity": labels.get("severity", "unspecified"),
            "status": item.get("status"), "starts_at": item.get("startsAt"),
            "ends_at": item.get("endsAt") if item.get("status") == "resolved" else None,
        })
        payload = canonical(event)
        events[digest(payload)] = payload
    return events


def insert_once(session, model, values):
    dialect = session.get_bind().dialect.name
    statement = (pg_insert if dialect == "postgresql" else sqlite_insert)(model)
    return session.execute(statement.values(**values).on_conflict_do_nothing(index_elements=["event_id"])
                           .returning(model.event_id)).scalar_one_or_none() is not None


def enqueue(session, events, destination, now=None):
    at = lease_clock.sample(session, now)
    count = 0
    for event_id, payload in sorted(events.items()):
        count += insert_once(session, db.AlertDeliveryRecord, {
            "event_id": event_id, "payload_json": payload, "destination_digest": digest(destination),
            "status": "pending", "attempts": 0, "attempt_limit": ATTEMPTS, "next_attempt_at": at,
            "created_at": at, "updated_at": at,
        })
    return count


def receipt(session, envelope, now=None):
    if not isinstance(envelope, dict) or set(envelope) != {"event_id", "event"}:
        raise ValueError("Invalid delivery envelope.")
    event = normalized_event(envelope["event"])
    payload = canonical(event)
    event_id = digest(payload)
    if envelope["event_id"] != event_id:
        raise ValueError("Alert identity does not match payload.")
    created = insert_once(session, db.AlertReceiptRecord, {
        "event_id": event_id, "payload_json": payload, "received_at": lease_clock.sample(session, now),
    })
    stored = session.get(db.AlertReceiptRecord, event_id)
    if stored is None or stored.payload_json != payload:
        raise ValueError("Receipt conflict.")
    return {"event_id": event_id, "status": "accepted" if created else "replayed"}


def _escalate(session, row_id, event_id, reason):
    db.log_execution(session, run_id=uuid.uuid4().hex[:12], action="alert.delivery_escalated",
                     status="failure", detail=f"alert #{row_id}: {reason}",
                     actor_subject="alert-relay", correlation_id=event_id)


@dataclass(frozen=True)
class Claim:
    id: int
    event_id: str
    payload_json: str
    destination_digest: str
    owner: str
    attempts: int
    limit: int


def _due(at):
    row = db.AlertDeliveryRecord
    return (row.status == "pending") & (row.next_attempt_at <= at) & (
        or_(row.owner_token.is_(None), row.lease_until <= at)
    )


def claim(session, now=None):
    row = db.AlertDeliveryRecord
    for _ in range(10):
        at = lease_clock.sample(session, now)
        query = select(row).where(_due(at)).order_by(row.next_attempt_at, row.id).limit(1)
        if session.get_bind().dialect.name == "postgresql":
            query = query.with_for_update(skip_locked=True)
        candidate = session.execute(query).scalar_one_or_none()
        if candidate is None:
            session.commit()
            return None
        if candidate.attempts >= candidate.attempt_limit:
            changed = session.execute(
                update(row).execution_options(synchronize_session=False).where(row.id == candidate.id, _due(at)).values(
                    status="escalated", owner_token=None, lease_until=None, next_attempt_at=None,
                    updated_at=at, last_error="abandoned_attempt_budget",
                )
            ).rowcount
            if changed:
                _escalate(session, candidate.id, candidate.event_id, "abandoned_attempt_budget")
            session.commit()
            continue
        owner = uuid.uuid4().hex
        result = session.execute(update(row).execution_options(synchronize_session=False).where(row.id == candidate.id, _due(at)).values(
            owner_token=owner, lease_until=at + timedelta(seconds=LEASE_SECONDS),
            attempts=row.attempts + 1, updated_at=at,
        ).returning(row.id, row.event_id, row.payload_json, row.destination_digest, row.attempts, row.attempt_limit)).one_or_none()
        session.commit()
        if result is not None:
            checked_at = lease_clock.sample(session, now)
            still_owned = session.execute(select(row.id).where(
                row.id == result.id, row.status == "pending",
                row.owner_token == owner, row.lease_until > checked_at,
            )).scalar_one_or_none()
            if still_owned is None:
                return None
            return Claim(result.id, result.event_id, result.payload_json, result.destination_digest,
                         owner, result.attempts, result.attempt_limit)
    return None


@dataclass(frozen=True)
class Outcome:
    accepted: bool
    reason: str
    permanent: bool = False


def finish(session, claimed, outcome, now=None):
    row = db.AlertDeliveryRecord
    at = lease_clock.after_row_lock(session, row.id, claimed.id, now)
    terminal = outcome.permanent or claimed.attempts >= claimed.limit
    status = "delivered" if outcome.accepted else "escalated" if terminal else "pending"
    delay = min(300, 5 * 2 ** min(6, claimed.attempts - 1))
    changed = session.execute(update(row).execution_options(synchronize_session=False).where(
        row.id == claimed.id, row.status == "pending", row.owner_token == claimed.owner, row.lease_until > at,
    ).values(
        status=status, owner_token=None, lease_until=None, updated_at=at,
        next_attempt_at=at + timedelta(seconds=delay) if status == "pending" else None,
        last_error=None if outcome.accepted else outcome.reason,
    )).rowcount
    if not changed:
        session.rollback()
        return None
    if status == "escalated":
        _escalate(session, claimed.id, claimed.event_id, outcome.reason)
    session.commit()
    return status


def destination_url(value):
    if not isinstance(value, str) or not value.isascii() or any(ord(c) < 33 or ord(c) > 126 or c == "\\" for c in value):
        raise ValueError("Invalid alert receiver URL.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError("Invalid alert receiver URL.") from None
    if (parsed.scheme != "https" or not parsed.hostname or port not in (None, 443)
            or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment
            or parsed.path != "/alerts/receipt"):
        raise ValueError("Expected a fixed HTTPS alert receipt endpoint.")
    return value


def send(client, claimed, destination, credential):
    if digest(destination) != claimed.destination_digest:
        return Outcome(False, "destination_changed", True)
    try:
        event = normalized_event(strict_json(claimed.payload_json))
        if digest(canonical(event)) != claimed.event_id:
            raise ValueError("Stored event identity mismatch.")
    except (ValueError, TypeError, OverflowError, RecursionError):
        return Outcome(False, "invalid_persisted_event", True)
    try:
        with client.stream("POST", destination, json={"event_id": claimed.event_id, "event": event},
                           headers={"Authorization": "Bearer " + credential}, follow_redirects=False) as response:
            if response.status_code != 200:
                transient = response.status_code in (408, 429) or response.status_code >= 500
                return Outcome(False, "receiver_unavailable" if transient else "receiver_rejected", not transient)
            raw = bytearray()
            for chunk in response.iter_bytes():
                if len(raw) + len(chunk) > MAX_RECEIPT:
                    return Outcome(False, "invalid_acknowledgment")
                raw.extend(chunk)
            ack = strict_json(raw)
            if (not isinstance(ack, dict) or set(ack) != {"event_id", "status"}
                    or ack["event_id"] != claimed.event_id or ack["status"] not in ("accepted", "replayed")):
                return Outcome(False, "invalid_acknowledgment")
            return Outcome(True, "acknowledged")
    except (httpx.RequestError, httpx.InvalidURL, ValueError, UnicodeError, RecursionError):
        return Outcome(False, "uncertain_acknowledgment")


def run_once(destination, credential, *, transport=None):
    with db.SessionLocal() as session:
        claimed = claim(session)
    if claimed is None:
        return None
    with httpx.Client(timeout=10, trust_env=False, transport=transport) as client:
        outcome = send(client, claimed, destination, credential)
    with db.SessionLocal() as session:
        return finish(session, claimed, outcome)


def requeue(session, event_id, destination, actor, now=None):
    """Explicit operator reconciliation; grant one attempt without changing identity."""
    row = db.AlertDeliveryRecord
    at = lease_clock.sample(session, now)
    changed = session.execute(update(row).execution_options(synchronize_session=False).where(
        row.event_id == event_id, row.status == "escalated", row.destination_digest == digest(destination),
    ).values(status="pending", attempt_limit=row.attempts + 1, next_attempt_at=at, updated_at=at)).rowcount
    if changed:
        db.log_execution(session, run_id=uuid.uuid4().hex[:12], action="alert.delivery_requeued",
                         status="success", actor_subject=actor, correlation_id=event_id)
    session.commit()
    return bool(changed)
