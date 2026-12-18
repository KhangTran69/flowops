"""Leased outbox dispatcher helpers.

The dispatcher claims a pending delivery with a unique owner token and lease,
delivers once, then commits a conditional transition. A stale owner cannot
overwrite a takeover or double-finalize the row.
"""

import os
import re
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, true, update
from sqlalchemy.orm import Session

from src import db, jobs, lease_clock, payloads

DEFAULT_LEASE_SECONDS = 60


def _record_trigger_attempt(session, record, phase, actor_subject=None):
    """Append redacted reconciliation evidence atomically with lease transitions."""
    if record is None:
        return
    payload = decode_payload(record.payload_json)
    if not payload or payload.get("event") != "trigger.fired":
        return
    key = payload.get("delivery_key")
    fingerprint = payload.get("event_fingerprint")
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        return
    if not isinstance(fingerprint, str) or not re.fullmatch(r"v2:[0-9a-f]{64}", fingerprint):
        return
    db.log_execution(
        session, run_id=uuid.uuid4().hex[:12], action=f"notification.trigger_{phase}",
        status="success" if phase in ("claimed", "delivered") else "failure",
        detail=f"outbox #{record.id}; attempt {record.attempts}; event={fingerprint}; phase={phase}",
        correlation_id=key, actor_subject=actor_subject or "notification-worker",
    )


def enqueue_delivery(
    session: Session, *, url: str, payload_json: str, ticket_id: str | None = None,
    attempts: int = 0, last_error: str | None = None,
) -> db.NotificationOutboxRecord:
    """Queue a delivery on the same clock used to determine retry eligibility."""
    at = lease_clock.sample(session)
    record = db.NotificationOutboxRecord(
        url=url, payload_json=payload_json, ticket_id=ticket_id, status="pending",
        attempts=attempts, last_error=last_error, next_attempt_at=at, created_at=at, updated_at=at,
    )
    session.add(record)
    return record


def _due(now: datetime, *, manual: bool = False):
    table = db.NotificationOutboxRecord
    return and_(
        table.status == "pending",
        true() if manual else or_(table.next_attempt_at.is_(None), table.next_attempt_at <= now),
        or_(
            table.lease_owner_token.is_(None),
            table.lease_expires_at.is_(None),
            table.lease_expires_at <= now,
        ),
    )


def claim_delivery(
    session: Session,
    worker_id: str | None = None,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: datetime | None = None,
    notification_id: int | None = None,
    manual: bool = False,
    actor_subject: str = "notification-worker",
) -> db.NotificationOutboxRecord | None:
    """Claim one due pending delivery for this dispatcher."""
    if lease_seconds <= 0:
        raise ValueError("Notification lease must be positive.")
    use_live_clock = now is None
    postgres = session.get_bind().dialect.name == "postgresql"
    now = lease_clock.sample(session, now)
    token = uuid.uuid4().hex
    table = db.NotificationOutboxRecord
    condition = _due(now, manual=manual)
    query = select(table.id).where(condition).order_by(table.next_attempt_at, table.id).limit(10)
    if notification_id is not None:
        query = query.where(table.id == notification_id)
    def candidates() -> Iterator[int]:
        if not postgres:
            yield from session.execute(query).scalars().all()
            return
        # Lock only the row being processed. If it is an abandoned delivery
        # that must be dead-lettered, select the next row after terminalizing
        # it, up to the existing per-call candidate budget.
        locked_query = query.limit(1).with_for_update(skip_locked=True)
        for _ in range(10):
            candidate = session.execute(locked_query).scalar_one_or_none()
            if candidate is None:
                return
            yield candidate

    for notification_id in candidates():
        if postgres and use_live_clock:
            now = lease_clock.sample(session)
            condition = _due(now, manual=manual)
        # A claim consumes one attempt before any external request. A crash
        # after sending is ambiguous; stop after the budget, rather than
        # silently delivering forever. Explicit requeue clears the lease
        # and permits one further attempt, preserving history.
        exhausted = session.execute(
            update(table).execution_options(synchronize_session=False)
            .where(table.id == notification_id, condition,
                   table.lease_owner_token.is_not(None),
                   table.attempts >= max_attempts_from_environment())
            .values(status="failed", lease_owner_token=None, lease_expires_at=None,
                    next_attempt_at=None, updated_at=now,
                    last_error="Abandoned delivery exhausted retry budget; reconcile external effects before retry.")
        )
        if exhausted.rowcount == 1:  # type: ignore[attr-defined]
            record = session.get(table, notification_id, populate_existing=True)
            db.log_execution(session, run_id=uuid.uuid4().hex[:12], action="notification.dead_lettered",
                             status="failure", ticket_id=record.ticket_id if record else None,
                             duration_ms=0, detail=f"outbox #{notification_id}: abandoned attempt budget exhausted",
                             actor_subject=actor_subject)
            _record_trigger_attempt(session, record, "abandoned", actor_subject)
            continue
        result = session.execute(
            update(table)
            .execution_options(synchronize_session=False)
            .where(and_(table.id == notification_id, condition))
            .values(
                lease_owner_token=token,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                attempts=table.attempts + 1,
                updated_at=now,
            )
        )
        if result.rowcount == 1:  # type: ignore[attr-defined]  # rowcount is CursorResult-only at runtime
            claimed = session.get(table, notification_id, populate_existing=True)
            _record_trigger_attempt(session, claimed, "claimed", actor_subject)
            session.commit()
            session.expire_all()
            # The commit releases the row lock. Never return a replacement
            # owner's token if takeover or terminalization won before reload.
            checked_at = lease_clock.sample(session) if use_live_clock else now
            return session.execute(select(table).where(
                table.id == notification_id, table.status == "pending",
                table.lease_owner_token == token, table.lease_expires_at > checked_at,
            )).scalar_one_or_none()
    session.commit()
    return None


def finalize_delivery(
    session: Session,
    notification_id: int,
    owner_token: str,
    *,
    success: bool,
    attempt_delta: int,
    error: str | None,
    max_attempts: int,
    now: datetime | None = None,
    delay_seconds: int | None = None,
) -> str | None:
    """Finalize a claimed delivery, or return None if the lease was lost."""
    now = lease_clock.after_row_lock(session, db.NotificationOutboxRecord.id, notification_id, now)
    table = db.NotificationOutboxRecord
    record = session.get(table, notification_id)
    if (
        record is None
        or record.status != "pending"
        or record.lease_owner_token != owner_token
    ):
        return None
    # The claim already recorded the first attempt durably.
    attempts = record.attempts + max(0, attempt_delta - 1)
    values = {
        "attempts": attempts,
        "last_error": error,
        "lease_owner_token": None,
        "lease_expires_at": None,
        "updated_at": now,
    }
    if success:
        values.update(status="delivered", next_attempt_at=None)
        resulting = "delivered"
    elif attempts >= max_attempts:
        values.update(status="failed", next_attempt_at=None)
        resulting = "failed"
    else:
        delay = jobs.backoff_seconds(attempts) if delay_seconds is None else max(0, delay_seconds)
        values.update(
            status="pending",
            next_attempt_at=now + timedelta(seconds=delay),
        )
        resulting = "pending"
    outcome = session.execute(
        update(table)
        .execution_options(synchronize_session=False)
        .where(
            and_(
                table.id == notification_id,
                table.status == "pending",
                table.lease_owner_token == owner_token,
                table.lease_expires_at > now,
            )
        )
        .values(**values)
    )
    if outcome.rowcount != 1:  # type: ignore[attr-defined]
        return None
    record = session.get(table, notification_id, populate_existing=True)
    _record_trigger_attempt(session, record, resulting)
    return resulting


def decode_payload(value: str) -> dict[str, Any] | None:
    """Invalid stored envelopes must be dead-lettered, not crash the daemon."""
    return payloads.decode_object(value)


def max_attempts_from_environment() -> int:
    """Read the same bounded dead-letter threshold as the API."""
    try:
        configured = int(os.environ.get("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "5"))
        return max(1, min(20, configured))
    except (TypeError, ValueError):
        return 5
