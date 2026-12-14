"""Durable workflow jobs: enqueue, leased claim, retry, and completion.

The lease/fencing model mirrors the idempotency reservations: a claim gets a
unique owner token and a lease deadline, and every terminal transition is a
conditional update on that token. A stale worker cannot finish or reschedule a
job after another worker has taken it over.
"""

import json
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from src import db, lease_clock, payloads

JOB_ONBOARDING_ITEM = "onboarding.item.execute"
JOB_TRIGGER_EXECUTE = "trigger.execute"

JOB_STATUSES = (
    "queued",
    "running",
    "succeeded",
    "retry_scheduled",
    "failed",
    "cancelled",
)
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_LEASE_SECONDS = 60
MAX_BACKOFF_SECONDS = 300


def backoff_seconds(attempts: int) -> int:
    """Exponential backoff capped at five minutes."""
    return min(MAX_BACKOFF_SECONDS, 2 ** min(9, max(0, attempts - 1)))


def enqueue_job(
    session: Session,
    *,
    job_type: str,
    payload: dict[str, Any],
    idempotency_key: str | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
    label: str | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> db.WorkflowJobRecord:
    """Insert a queued job, deduplicating by idempotency key when supplied."""
    if idempotency_key:
        existing = session.execute(
            select(db.WorkflowJobRecord).where(
                db.WorkflowJobRecord.idempotency_key == idempotency_key
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing
    at = lease_clock.sample(session)
    job = db.WorkflowJobRecord(
        job_type=job_type,
        payload_json=json.dumps(payload, separators=(",", ":")),
        idempotency_key=idempotency_key,
        status="queued",
        attempts=0,
        max_attempts=max(1, max_attempts),
        available_at=at,
        created_at=at,
        updated_at=at,
        resource_type=resource_type,
        resource_id=resource_id,
        label=label,
    )
    session.add(job)
    session.flush()
    return job


def trigger_receipt(session: Session, job: db.WorkflowJobRecord) -> db.TriggerDeliveryRecord | None:
    """Lock a matching receipt after the job row; never trust mismatched payload IDs."""
    if job.job_type != JOB_TRIGGER_EXECUTE:
        return None
    payload = payloads.decode_object(job.payload_json)
    if payload is None:
        return None
    delivery_id = payloads.record_id(payload.get("delivery_id"))
    if delivery_id is None:
        return None
    receipt = session.execute(
        select(db.TriggerDeliveryRecord).where(
            db.TriggerDeliveryRecord.id == delivery_id,
            db.TriggerDeliveryRecord.trigger_key == payload.get("trigger_key"),
        ).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if receipt is not None and payload.get("event_id", receipt.event_id) != receipt.event_id:
        return None
    return receipt


def _sync_trigger_receipt(session: Session, job_id: int, status: str, at: datetime, error: str | None = None) -> None:
    """Keep receipt and job transitions atomic, without regressing committed success."""
    job = session.get(db.WorkflowJobRecord, job_id, populate_existing=True)
    if job is None:
        return
    receipt = trigger_receipt(session, job)
    if receipt is None or receipt.status in {"succeeded", "skipped"}:
        return
    receipt.status = status
    receipt.error = error
    receipt.processed_at = at if status in {"failed", "skipped"} else None
    session.flush()


def _claimable(now: datetime):
    return or_(
        and_(
            db.WorkflowJobRecord.status.in_(("queued", "retry_scheduled")),
            db.WorkflowJobRecord.available_at <= now,
        ),
        and_(
            db.WorkflowJobRecord.status == "running",
            db.WorkflowJobRecord.lease_expires_at.is_not(None),
            db.WorkflowJobRecord.lease_expires_at <= now,
        ),
    )


def claim_job(
    session: Session,
    worker_id: str | None = None,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: datetime | None = None,
    candidate_limit: int = 10,
) -> db.WorkflowJobRecord | None:
    """Atomically claim the oldest due job for this worker."""
    use_live_clock = now is None
    postgres = session.get_bind().dialect.name == "postgresql"
    now = lease_clock.sample(session, now)
    token = uuid.uuid4().hex
    table = db.WorkflowJobRecord
    candidate_query = (
        select(table.id)
        .where(_claimable(now), table.attempts < table.max_attempts)
        .order_by(table.available_at, table.id)
        .limit(candidate_limit)
    )
    if postgres:
        # PostgreSQL locks every selected candidate until commit. A worker
        # claims only one job; locking a batch hides unrelated due work from
        # competing workers and can exhaust a bounded drain with false empties.
        candidate_query = candidate_query.limit(min(candidate_limit, 1)).with_for_update(skip_locked=True)
    candidate_ids = session.execute(candidate_query).scalars().all()

    for job_id in candidate_ids:
        if postgres and use_live_clock:
            # The candidate row is locked; refresh time before writing its lease.
            now = lease_clock.sample(session)
        result = session.execute(
            update(table).execution_options(synchronize_session=False)
            .where(and_(table.id == job_id, _claimable(now), table.attempts < table.max_attempts))
            .values(
                status="running",
                attempts=table.attempts + 1,
                lease_owner_token=token,
                lease_expires_at=now + timedelta(seconds=lease_seconds),
                updated_at=now,
            )
        )
        if result.rowcount == 1:  # type: ignore[attr-defined]  # rowcount is CursorResult-only at runtime
            session.commit()
            session.expire_all()
            # The commit releases the row lock. Never return a replacement
            # owner's token if takeover or terminalization won before reload.
            checked_at = lease_clock.sample(session) if use_live_clock else now
            return session.execute(select(table).where(
                table.id == job_id, table.status == "running",
                table.lease_owner_token == token, table.lease_expires_at > checked_at,
            )).scalar_one_or_none()
    session.commit()
    return None


EXHAUSTED_LEASE_ERROR = "Execution attempt budget exhausted after abandoned ownership; reconcile any external effects before retry."


def reap_exhausted_job(session: Session, *, now: datetime | None = None) -> db.WorkflowJobRecord | None:
    """Terminalize one due, over-budget job without another external attempt.

    The caller must commit the job and associated ledger updates together.
    """
    use_live_clock = now is None
    postgres = session.get_bind().dialect.name == "postgresql"
    now = lease_clock.sample(session, now)
    table = db.WorkflowJobRecord
    condition = and_(_claimable(now), table.attempts >= table.max_attempts)
    query = select(table.id).where(condition).order_by(table.available_at, table.id).limit(1)
    if postgres:
        query = query.with_for_update(skip_locked=True)
    job_id = session.execute(query).scalar_one_or_none()
    if job_id is None:
        return None
    if postgres and use_live_clock:
        now = lease_clock.sample(session)
        condition = and_(_claimable(now), table.attempts >= table.max_attempts)
    result = session.execute(update(table).execution_options(synchronize_session=False)
        .where(table.id == job_id, condition)
        .values(status="failed", last_error=EXHAUSTED_LEASE_ERROR,
                lease_owner_token=None, lease_expires_at=None, completed_at=now, updated_at=now))
    if result.rowcount != 1:  # type: ignore[attr-defined]
        return None
    _sync_trigger_receipt(session, job_id, "failed", now, EXHAUSTED_LEASE_ERROR)
    return session.get(table, job_id, populate_existing=True)


def heartbeat_job(
    session: Session,
    job_id: int,
    owner_token: str,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    now: datetime | None = None,
) -> bool:
    """Extend a running job lease only while this worker still owns it."""
    now = lease_clock.after_row_lock(session, db.WorkflowJobRecord.id, job_id, now)
    table = db.WorkflowJobRecord
    result = session.execute(
        update(table).execution_options(synchronize_session=False)
        .where(
            and_(
                table.id == job_id,
                table.lease_owner_token == owner_token,
                table.lease_expires_at > now,
                table.status == "running",
            )
        )
        .values(
            lease_expires_at=now + timedelta(seconds=lease_seconds),
            updated_at=now,
        )
    )
    return result.rowcount == 1  # type: ignore[attr-defined]  # rowcount is CursorResult-only at runtime


def complete_job(
    session: Session,
    job_id: int,
    owner_token: str,
    *,
    result: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> bool:
    """Mark a job succeeded only if this worker still owns the lease."""
    now = lease_clock.after_row_lock(session, db.WorkflowJobRecord.id, job_id, now)
    table = db.WorkflowJobRecord
    outcome = session.execute(
        update(table).execution_options(synchronize_session=False)
        .where(
            and_(
                table.id == job_id,
                table.lease_owner_token == owner_token,
                table.lease_expires_at > now,
                table.status == "running",
            )
        )
        .values(
            status="succeeded",
            result_json=json.dumps(result or {}, separators=(",", ":")),
            last_error=None,
            lease_owner_token=None,
            lease_expires_at=None,
            completed_at=now,
            updated_at=now,
        )
    )
    return outcome.rowcount == 1  # type: ignore[attr-defined]  # rowcount is CursorResult-only at runtime


def fail_job(
    session: Session,
    job_id: int,
    owner_token: str,
    error: str,
    *,
    retryable: bool = True,
    now: datetime | None = None,
    delay_seconds: int | None = None,
) -> str | None:
    """Schedule a retry or dead-letter a job, fenced on the owner token.

    Returns the resulting status, or ``None`` if this worker no longer owns the
    job (for example after a stale-lease takeover).
    """
    now = lease_clock.after_row_lock(session, db.WorkflowJobRecord.id, job_id, now)
    table = db.WorkflowJobRecord
    job = session.get(table, job_id)
    if job is None or job.lease_owner_token != owner_token or job.status != "running":
        return None
    terminal = not retryable or job.attempts >= job.max_attempts
    if terminal:
        values = {
            "status": "failed",
            "last_error": error,
            "lease_owner_token": None,
            "lease_expires_at": None,
            "completed_at": now,
            "updated_at": now,
        }
        resulting_status = "failed"
    else:
        delay = backoff_seconds(job.attempts) if delay_seconds is None else max(0, delay_seconds)
        values = {
            "status": "retry_scheduled",
            "last_error": error,
            "available_at": now + timedelta(seconds=delay),
            "lease_owner_token": None,
            "lease_expires_at": None,
            "updated_at": now,
        }
        resulting_status = "retry_scheduled"
    outcome = session.execute(
        update(table).execution_options(synchronize_session=False)
        .where(
            and_(
                table.id == job_id,
                table.lease_owner_token == owner_token,
                table.lease_expires_at > now,
                table.status == "running",
            )
        )
        .values(**values)
    )
    if outcome.rowcount != 1:  # type: ignore[attr-defined]
        return None
    _sync_trigger_receipt(session, job_id, "failed" if terminal else "queued", now, error)
    return resulting_status


def retry_failed_job(
    session: Session, job_id: int, *, now: datetime | None = None
) -> bool:
    """Operator action: return a failed job to the queue with a fresh budget."""
    now = lease_clock.after_row_lock(session, db.WorkflowJobRecord.id, job_id, now)
    table = db.WorkflowJobRecord
    job = session.get(table, job_id, populate_existing=True)
    if job is None or job.status != "failed":
        return False
    receipt = trigger_receipt(session, job)
    if receipt is not None and receipt.status == "skipped":
        return False
    result = session.execute(
        update(table).execution_options(synchronize_session=False)
        .where(and_(table.id == job_id, table.status == "failed"))
        .values(
            status="queued",
            attempts=0,
            available_at=now,
            last_error=None,
            result_json=None,
            lease_owner_token=None,
            lease_expires_at=None,
            completed_at=None,
            updated_at=now,
        )
    )
    if result.rowcount != 1:  # type: ignore[attr-defined]
        return False
    _sync_trigger_receipt(session, job_id, "queued", now)
    return True


def cancel_job(
    session: Session, job_id: int, *, now: datetime | None = None
) -> bool:
    """Operator action: cancel a job that has not started yet."""
    now = lease_clock.after_row_lock(session, db.WorkflowJobRecord.id, job_id, now)
    table = db.WorkflowJobRecord
    result = session.execute(
        update(table).execution_options(synchronize_session=False)
        .where(
            and_(
                table.id == job_id,
                table.status.in_(("queued", "retry_scheduled")),
            )
        )
        .values(
            status="cancelled",
            completed_at=now,
            lease_owner_token=None,
            lease_expires_at=None,
            updated_at=now,
        )
    )
    if result.rowcount != 1:  # type: ignore[attr-defined]
        return False
    _sync_trigger_receipt(session, job_id, "skipped", now, "Trigger delivery cancelled by operator.")
    return True


def list_jobs(
    session: Session,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> Iterable[db.WorkflowJobRecord]:
    statement = (
        select(db.WorkflowJobRecord)
        .order_by(db.WorkflowJobRecord.id.desc())
        .offset(max(0, offset))
        .limit(max(1, min(limit, 200)))
    )
    if status in JOB_STATUSES:
        statement = statement.where(db.WorkflowJobRecord.status == status)
    return session.execute(statement).scalars().all()
