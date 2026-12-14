"""Event-driven trigger framework (v1.4).

This module provides:
* Safe event-to-request mapping without eval/exec
* Scheduler for interval and daily triggers
* Lease-based fencing to prevent double-firing
* Deterministic event IDs for deduplication
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from datetime import time as datetime_time
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from src import db, lease_clock

VALID_TARGET_TYPES = ("onboarding_request", "offboarding_request", "ticket")
VALID_SCHEDULE_KINDS = ("webhook", "interval", "daily")
MAX_INTERVAL_SECONDS = 2**31 - 1  # PostgreSQL INTEGER storage limit.
DELIVERY_STATUSES = ("received", "queued", "succeeded", "failed", "skipped")

_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*\Z")


class MappingError(ValueError):
    """Raised when a mapping references an unknown path or fails validation."""


class TriggerError(ValueError):
    """Raised when a trigger cannot be processed or scheduled."""


def _resolve_path(path: str, scope: Mapping[str, Any]) -> Any:
    """Resolve a dotted path like event.data.user against a scope dictionary.

    Unknown paths return None (fail closed). Only dict lookups are allowed.
    """
    if not path:
        return None
    segments = path.split(".")
    current: Any = scope
    for segment in segments:
        if not isinstance(current, Mapping):
            return None
        current = current.get(segment)
        if current is None:
            return None
    return current


TRIGGER_SCOPE_FIELDS = ("key", "name", "source_key", "event_type")
MAX_MAPPING_DEPTH = 16
MAX_MAPPING_NODES = 1000
MAX_EVENT_ID_LENGTH = 128
MIN_WEBHOOK_SECRET_BYTES = 32
_DANGEROUS_WORDS = re.compile(r"\b(import|exec|eval|compile)\b|__", re.IGNORECASE)


def has_valid_source_scope(source: db.EventSourceRecord) -> bool:
    """Return whether a source has exactly one explicit scope."""
    if source.tenant_key is None:
        return bool(source.global_scope)
    return not source.global_scope


def source_is_runnable(session: Session, source: db.EventSourceRecord) -> bool:
    """Check that a source and its tenant can still create trigger work."""
    if not source.active or not has_valid_source_scope(source):
        return False
    if source.tenant_key is None:
        return True
    tenant = session.get(db.TenantRecord, source.tenant_key)
    return tenant is not None and tenant.active


def _validate_reference(value: str) -> None:
    """Validate a ``$``-prefixed reference string."""
    if value.startswith("$event."):
        path = value[len("$event."):]
    elif value.startswith("$trigger."):
        path = value[len("$trigger."):]
        if path not in TRIGGER_SCOPE_FIELDS:
            raise MappingError(
                f"Unknown trigger field {value!r}; allowed: {TRIGGER_SCOPE_FIELDS}"
            )
    else:
        raise MappingError(
            f"Unsupported reference {value!r}; only $event.<path> and $trigger.<field> are allowed"
        )
    if not _PATH.match(path):
        raise MappingError(f"Invalid path reference: {value!r}")
    if any(segment.startswith("_") for segment in path.split(".")):
        raise MappingError(f"Private/dunder path segments are not allowed: {value!r}")


def _validate_node(value: Any, depth: int, counter: list[int]) -> None:
    counter[0] += 1
    if counter[0] > MAX_MAPPING_NODES:
        raise MappingError(f"Mapping exceeds {MAX_MAPPING_NODES} nodes")
    if depth > MAX_MAPPING_DEPTH:
        raise MappingError(f"Mapping nesting exceeds depth {MAX_MAPPING_DEPTH}")
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise MappingError(f"Non-finite number {value!r} is not allowed")
        return
    if isinstance(value, str):
        if value.startswith("$"):
            _validate_reference(value)
        elif _DANGEROUS_WORDS.search(value):
            raise MappingError(f"Potentially dangerous literal: {value!r}")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key:
                raise MappingError(f"Mapping keys must be non-empty strings: {key!r}")
            if key.startswith("$") or key.startswith("__"):
                raise MappingError(f"Mapping key {key!r} is not allowed")
            _validate_node(item, depth + 1, counter)
        return
    if isinstance(value, list):
        for item in value:
            _validate_node(item, depth + 1, counter)
        return
    raise MappingError(f"Mapping value {value!r} is not a literal, dict, or list")


def _validate_mapping(mapping: dict[str, Any]) -> None:
    """Validate that a mapping only uses allowed patterns.

    Allowed patterns:
    * Fixed literals (strings, finite numbers, booleans, null)
    * $event.<dot.path> (no private/dunder segments)
    * $trigger.<field> where field is one of TRIGGER_SCOPE_FIELDS
    * Nested dicts/lists of the above, bounded in depth and size

    Any other ``$``-prefixed string, non-string or reserved key, or literal
    containing code-like keywords raises MappingError.
    """
    if not isinstance(mapping, dict):
        raise MappingError("Mapping must be a JSON object")
    _validate_node(mapping, 0, [0])


def validate_mapping(mapping: Any) -> None:
    """Public validation entry point used by the API on create/update."""
    _validate_mapping(mapping)


def apply_mapping(
    mapping: dict[str, Any],
    event: dict[str, Any],
    trigger: db.TriggerRecord,
) -> dict[str, Any]:
    """Apply a mapping to an event, substituting event and trigger references.

    Mapping values starting with "$event." or "$trigger." are resolved as paths.
    All other values are treated as literals.

    Returns a new dictionary with resolved values. Unknown paths fail closed
    by returning None for that field.
    """
    _validate_mapping(mapping)

    scope = {
        "event": event,
        "trigger": {
            "key": trigger.key,
            "name": trigger.name,
            "source_key": trigger.source_key,
            "event_type": trigger.event_type,
        },
    }

    def resolve(value: Any) -> Any:
        if isinstance(value, (str, int, float, bool, type(None))):
            if isinstance(value, str) and value.startswith("$event."):
                return _resolve_path(value[7:], scope["event"])
            if isinstance(value, str) and value.startswith("$trigger."):
                return _resolve_path(value[9:], scope["trigger"])
            return value
        if isinstance(value, dict):
            return {k: resolve(v) for k, v in value.items()}
        if isinstance(value, list):
            return [resolve(item) for item in value]
        return None

    return {k: resolve(v) for k, v in mapping.items()}


def verify_signature(
    payload: bytes,
    signature: str,
    secret: str,
    timestamp: int,
) -> bool:
    """Verify an HMAC-SHA256 signature with constant-time comparison.

    Returns False if:
    * timestamp is outside 5-minute window
    * signature does not match
    """
    now = int(time.time())
    if abs(now - timestamp) > 300:  # 5 minutes
        return False

    if (
        not isinstance(secret, str)
        or len(secret.encode("utf-8")) < MIN_WEBHOOK_SECRET_BYTES
        or not secret.strip()
        or secret != secret.strip()
    ):
        return False

    if not isinstance(signature, str) or not signature.startswith("sha256="):
        return False

    expected = hmac.new(
        secret.encode(),
        str(timestamp).encode() + b"." + payload,
        hashlib.sha256,
    ).hexdigest()
    provided = signature[len("sha256="):]
    try:
        return hmac.compare_digest(expected, provided)
    except TypeError:  # non-ASCII signature text
        return False


def generate_webhook_secret() -> str:
    """Generate a 256-bit URL-safe key for one-time webhook setup/rotation."""
    return secrets.token_urlsafe(MIN_WEBHOOK_SECRET_BYTES)


def generate_event_id() -> str:
    """Generate a unique event ID for deduplication."""
    return secrets.token_urlsafe(32)


def schedule_event_id(trigger_key: str, window_start: datetime) -> str:
    """Generate a deterministic event ID for scheduled triggers.

    Format: schedule:<trigger_key>:<window_start_iso>
    """
    return f"schedule:{trigger_key}:{window_start.isoformat()}"


def lease_trigger(
    session: Session,
    trigger_key: str,
    lease_duration_seconds: int = 60,
    *,
    now: datetime | None = None,
) -> str | None:
    """Atomically acquire a lease on a trigger to prevent double-firing.

    Returns the lease token if acquired, None if already leased.
    """
    trigger = session.get(db.TriggerRecord, trigger_key)
    if trigger is None or not trigger.active:
        return None

    now = lease_clock.sample(session, now)
    lease_expires = trigger.last_fired_at or trigger.created_at
    if lease_expires.tzinfo is None:
        lease_expires = lease_expires.replace(tzinfo=timezone.utc)

    if lease_expires + timedelta(seconds=lease_duration_seconds) > now:
        return None

    token = secrets.token_hex(16)
    last_fired_filter = (
        db.TriggerRecord.last_fired_at.is_(None)
        if trigger.last_fired_at is None
        else db.TriggerRecord.last_fired_at == trigger.last_fired_at
    )
    result = session.execute(
        update(db.TriggerRecord)
        .where(
            db.TriggerRecord.key == trigger_key,
            db.TriggerRecord.active.is_(True),
            last_fired_filter,
        )
        .values(last_fired_at=now, updated_at=now)
        .execution_options(synchronize_session="fetch")
    )
    if result.rowcount != 1:
        return None
    return token


def claim_delivery(
    session: Session,
    trigger_key: str,
    event_id: str,
    payload: dict[str, Any],
    status: str = "received",
    request_id: str | None = None,
    error: str | None = None,
) -> tuple[db.TriggerDeliveryRecord, bool]:
    """Reserve a delivery in the caller's transaction; only its creator may enqueue."""
    table = db.TriggerDeliveryRecord.__table__
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgres_insert(table)
    elif dialect == "sqlite":
        insert = sqlite_insert(table)
    else:
        raise RuntimeError(f"Trigger delivery does not support database dialect {dialect!r}.")
    stmt = insert.values(
        trigger_key=trigger_key,
        event_id=event_id,
        payload_json=json.dumps(payload, separators=(",", ":")),
        status=status,
        request_id=request_id,
        error=error,
        received_at=lease_clock.sample(session),
    ).on_conflict_do_nothing(index_elements=[table.c.trigger_key, table.c.event_id])
    if dialect == "postgresql":
        created = session.execute(stmt.returning(table.c.id)).scalar_one_or_none() is not None
    else:
        created = session.execute(stmt).rowcount == 1
    # A separate SELECT sees the winning committed row in PostgreSQL's default
    # READ COMMITTED isolation even if the conflicting insert had to wait.
    delivery = session.execute(
        select(db.TriggerDeliveryRecord).where(
            db.TriggerDeliveryRecord.trigger_key == trigger_key,
            db.TriggerDeliveryRecord.event_id == event_id,
        ).execution_options(populate_existing=True)
    ).scalar_one()
    return delivery, created


def record_delivery(
    session: Session,
    trigger_key: str,
    event_id: str,
    payload: dict[str, Any],
    status: str = "received",
    request_id: str | None = None,
    error: str | None = None,
) -> db.TriggerDeliveryRecord:
    """Compatibility helper for callers that do not enqueue a job."""
    return claim_delivery(session, trigger_key, event_id, payload, status, request_id, error)[0]


def update_delivery(
    session: Session,
    delivery: db.TriggerDeliveryRecord,
    status: str,
    request_id: str | None = None,
    error: str | None = None,
) -> None:
    """Update a delivery's status and optional fields."""
    delivery.status = status
    if request_id is not None:
        delivery.request_id = request_id
    if error is not None:
        delivery.error = error
    delivery.processed_at = lease_clock.sample(session)
    session.flush()


def is_due_interval(trigger: db.TriggerRecord, now: datetime) -> bool:
    """Check if an interval trigger is due to fire."""
    seconds = trigger.interval_seconds
    if trigger.schedule_kind != "interval" or not isinstance(seconds, int) or not 1 <= seconds <= MAX_INTERVAL_SECONDS:
        return False
    if trigger.last_fired_at is None:
        return True
    if trigger.last_fired_at.tzinfo is None:
        trigger.last_fired_at = trigger.last_fired_at.replace(tzinfo=timezone.utc)
    return now >= trigger.last_fired_at + timedelta(seconds=seconds)


def parse_daily_time(value: str | None) -> datetime_time | None:
    """Parse a daily UTC clock time, including previously accepted unpadded values."""
    if not isinstance(value, str):
        return None
    try:
        hour, minute = map(int, value.split(":"))
        return datetime_time(hour, minute)
    except (OverflowError, ValueError):
        return None


def is_due_daily(trigger: db.TriggerRecord, now: datetime) -> bool:
    """Check if a daily trigger is due to fire."""
    if trigger.schedule_kind != "daily":
        return False
    daily_time = parse_daily_time(trigger.daily_at_utc)
    if daily_time is None:
        return False

    today_target = now.replace(hour=daily_time.hour, minute=daily_time.minute, second=0, microsecond=0)
    latest_target = today_target if today_target <= now else today_target - timedelta(days=1)
    reference = trigger.last_fired_at or trigger.created_at
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    if trigger.last_fired_at is None:
        return reference <= latest_target
    return reference < latest_target


def next_window_start(trigger: db.TriggerRecord, now: datetime) -> datetime:
    """Calculate the next scheduling window start for a trigger."""
    if trigger.schedule_kind == "interval" and trigger.interval_seconds:
        if trigger.last_fired_at is None:
            return now
        if trigger.last_fired_at.tzinfo is None:
            trigger.last_fired_at = trigger.last_fired_at.replace(tzinfo=timezone.utc)
        return trigger.last_fired_at + timedelta(seconds=trigger.interval_seconds)

    if trigger.schedule_kind == "daily":
        daily_time = parse_daily_time(trigger.daily_at_utc)
        if daily_time is None:
            return now
        today_target = now.replace(hour=daily_time.hour, minute=daily_time.minute, second=0, microsecond=0)
        if now < today_target:
            return today_target
        return today_target + timedelta(days=1)

    return now


@dataclass
class ScheduledTick:
    """One trigger that fired during a scheduler tick."""

    trigger_key: str
    event_id: str
    window_start: datetime


def tick_scheduler(
    session: Session,
    now: datetime | None = None,
    *,
    commit: bool = True,
) -> list[ScheduledTick]:
    """Find due triggers, acquire leases, and return fired events.

    This is the core scheduler loop. Two concurrent schedulers will not
    double-fire because lease_trigger uses last_fired_at as a fence. Set
    commit=False to group the leases with related work in the caller's
    transaction.
    """
    now = lease_clock.sample(session, now)

    triggers = session.execute(
        select(db.TriggerRecord).where(
            db.TriggerRecord.active.is_(True),
            db.TriggerRecord.schedule_kind.in_(("interval", "daily")),
        )
    ).scalars().all()

    ticks: list[ScheduledTick] = []
    for trigger in triggers:
        source = session.get(db.EventSourceRecord, trigger.source_key)
        if source is None or not source_is_runnable(session, source):
            continue
        if trigger.schedule_kind == "interval" and not is_due_interval(trigger, now):
            continue
        if trigger.schedule_kind == "daily" and not is_due_daily(trigger, now):
            continue

        token = lease_trigger(session, trigger.key, now=now)
        if token is None:
            continue

        window_start = next_window_start(trigger, now)
        event_id = schedule_event_id(trigger.key, window_start)
        ticks.append(ScheduledTick(trigger_key=trigger.key, event_id=event_id, window_start=window_start))

    session.flush()
    if commit:
        session.commit()
    return ticks


# ---------------------------------------------------------------------------
# CLI entrypoint


def main_once() -> None:
    """Run a single scheduler tick and exit."""
    from src import db as db_module

    db_module._ensure_tables()
    session = db_module.SessionLocal()
    try:
        ticks = tick_scheduler(session)
        print(f"Scheduled {len(ticks)} trigger(s)")
        for tick in ticks:
            print(f"  {tick.trigger_key}: {tick.event_id}")
    finally:
        session.close()


def main_poll(interval_seconds: int = 2) -> None:
    """Run the scheduler in a poll loop."""
    import time

    from src import db as db_module

    db_module._ensure_tables()
    while True:
        session = db_module.SessionLocal()
        try:
            ticks = tick_scheduler(session)
            if ticks:
                print(f"[{db_module.utcnow().isoformat()}] Scheduled {len(ticks)} trigger(s)")
        finally:
            session.close()
        time.sleep(interval_seconds)


if __name__ == "__main__":
    import sys

    if "--once" in sys.argv:
        main_once()
    elif "--poll" in sys.argv:
        interval = 2
        for i, arg in enumerate(sys.argv):
            if arg == "--interval" and i + 1 < len(sys.argv):
                try:
                    interval = int(sys.argv[i + 1])
                except ValueError:
                    pass
        main_poll(interval)
    else:
        print("Usage: python -m src.triggers --once | --poll [--interval SECONDS]")
        sys.exit(1)
