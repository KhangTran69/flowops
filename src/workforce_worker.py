"""Deliver the workforce transactional outbox to n8n or the local simulator."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from datetime import timedelta

import requests
from sqlalchemy import or_, select, update
from sqlalchemy.exc import OperationalError

from src import db, lease_clock

MAX_ATTEMPTS = 5
LEASE_SECONDS = 60


def _safe_error(value: str | None) -> str | None:
    if not value:
        return value
    value = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [REDACTED]", value)
    value = re.sub(r"(?i)(authorization|password|secret|token|api[_-]?key)(\s*[=:]\s*|\s+)[^\s,;]+",
                   r"\1\2[REDACTED]", value)
    return value[:1000]


def _claim(session):
    now = lease_clock.sample(session)
    candidate = session.execute(select(db.WorkforceAutomationEventRecord).where(
        db.WorkforceAutomationEventRecord.delivery_status == "PENDING",
        db.WorkforceAutomationEventRecord.next_attempt_at <= now,
        or_(db.WorkforceAutomationEventRecord.lease_until.is_(None),
            db.WorkforceAutomationEventRecord.lease_until < now),
    ).order_by(db.WorkforceAutomationEventRecord.created_at).limit(1).with_for_update(skip_locked=True)).scalar_one_or_none()
    if candidate is None:
        return None
    now = lease_clock.sample(session)
    if candidate.workflow_status in {"SUCCEEDED", "FAILED"}:
        # Reconcile legacy callback-first rows without sending again. The
        # conditional update also protects the development SQLite path.
        values = {"delivery_status": "DELIVERED", "lease_token": None, "lease_until": None,
                  "delivered_at": candidate.delivered_at or now}
        if candidate.workflow_status == "SUCCEEDED":
            values["last_error"] = None
        session.execute(update(db.WorkforceAutomationEventRecord).where(
            db.WorkforceAutomationEventRecord.id == candidate.id,
            db.WorkforceAutomationEventRecord.delivery_status == "PENDING",
            db.WorkforceAutomationEventRecord.workflow_status == candidate.workflow_status,
            or_(db.WorkforceAutomationEventRecord.lease_until.is_(None),
                db.WorkforceAutomationEventRecord.lease_until < now),
        ).values(**values).execution_options(synchronize_session=False))
        session.commit()
        return None
    if candidate.attempts >= MAX_ATTEMPTS:
        session.execute(update(db.WorkforceAutomationEventRecord).where(
            db.WorkforceAutomationEventRecord.id == candidate.id,
            db.WorkforceAutomationEventRecord.delivery_status == "PENDING",
            db.WorkforceAutomationEventRecord.attempts >= MAX_ATTEMPTS,
            or_(db.WorkforceAutomationEventRecord.lease_until.is_(None),
                db.WorkforceAutomationEventRecord.lease_until < now),
        ).values(delivery_status="FAILED", lease_token=None, lease_until=None,
                 last_error="Attempt budget exhausted after abandoned ownership; reconcile before retry.")
            .execution_options(synchronize_session=False))
        session.commit()
        return None
    lease_token = uuid.uuid4().hex
    attempt_number = candidate.attempts + 1
    result = session.execute(update(db.WorkforceAutomationEventRecord).where(
        db.WorkforceAutomationEventRecord.id == candidate.id,
        db.WorkforceAutomationEventRecord.delivery_status == "PENDING",
        db.WorkforceAutomationEventRecord.workflow_status == "WAITING",
        db.WorkforceAutomationEventRecord.attempts < MAX_ATTEMPTS,
        db.WorkforceAutomationEventRecord.next_attempt_at <= now,
        or_(db.WorkforceAutomationEventRecord.lease_until.is_(None),
            db.WorkforceAutomationEventRecord.lease_until < now),
    ).values(lease_until=now + timedelta(seconds=LEASE_SECONDS), lease_token=lease_token,
             attempts=db.WorkforceAutomationEventRecord.attempts + 1)
        .execution_options(synchronize_session=False))
    if result.rowcount != 1:
        session.rollback()
        return None
    event_row_id, event_id, payload_json = candidate.id, candidate.event_id, candidate.payload_json
    session.commit()
    # The commit releases the row lock; do not adopt another owner's payload.
    if session.execute(select(db.WorkforceAutomationEventRecord.id).where(
        *_active_claim(session, event_row_id, lease_token),
    )).scalar_one_or_none() is None:
        return None
    return event_row_id, event_id, payload_json, lease_token, attempt_number


def _active_claim(session, event_row_id, lease_token, *, remaining: float = 0, now=None):
    record = db.WorkforceAutomationEventRecord
    return (
        record.id == event_row_id,
        record.delivery_status == "PENDING",
        record.lease_token == lease_token,
        record.lease_until > lease_clock.sample(session, now) + timedelta(seconds=remaining),
    )


def _finish_without_delivery(session, event_row_id, event_id, lease_token, **values):
    """Do not overwrite cancellation or a new owner during preflight."""
    now = lease_clock.after_row_lock(session, db.WorkforceAutomationEventRecord.id, event_row_id)
    updated = session.execute(update(db.WorkforceAutomationEventRecord).where(
        *_active_claim(session, event_row_id, lease_token, now=now),
    ).values(lease_until=None, lease_token=None, **values).execution_options(synchronize_session=False))
    if updated.rowcount != 1:
        session.rollback()
        return {"event_id": event_id, "status": "lease_lost"}
    session.commit()
    return {"event_id": event_id, "status": values["delivery_status"]}


def run_once(*, timeout: float = 10.0) -> dict | None:
    if not 0 < timeout <= 30:
        raise ValueError("Workforce HTTP timeout must be between zero and 30 seconds.")
    db._ensure_tables()
    session = db.SessionLocal()
    try:
        claimed = _claim(session)
    finally:
        session.close()
    if claimed is None:
        return None
    event_row_id, event_id, payload_json, lease_token, attempt_number = claimed
    mode = os.environ.get("FLOWOPS_AUTOMATION_ADAPTER", "simulated").lower()
    # Cancellation committed after enqueue but before dispatch must suppress
    # queued work. The callback also rejects a cancellation that races with
    # an already-started external execution.
    session = db.SessionLocal()
    try:
        event = session.get(db.WorkforceAutomationEventRecord, event_row_id)
        request = session.get(db.StaffOnboardingRecord, event.request_id) if event else None
        if event is None:
            return {"event_id": event_id, "status": "lease_lost"}
        if event.delivery_status == "CANCELLED":
            return {"event_id": event_id, "status": "CANCELLED"}
        if session.execute(select(db.WorkforceAutomationEventRecord.id).where(
            *_active_claim(session, event_row_id, lease_token),
        )).scalar_one_or_none() is None:
            return {"event_id": event_id, "status": "lease_lost"}
        if request is None or request.tenant_key != event.tenant_key:
            return _finish_without_delivery(session, event_row_id, event_id, lease_token,
                delivery_status="FAILED", last_error="Onboarding request is missing or tenant ownership does not match.")
        if request.status in {"CANCELLED", "REJECTED", "COMPLETED"}:
            return _finish_without_delivery(session, event_row_id, event_id, lease_token,
                delivery_status="CANCELLED", workflow_status="CANCELLED")
        if event.tenant_key:
            tenant = session.get(db.TenantRecord, event.tenant_key)
            if tenant is None or not tenant.active:
                return _finish_without_delivery(session, event_row_id, event_id, lease_token,
                    delivery_status="FAILED", last_error="Tenant is missing or inactive; automation was not sent.")
        elif mode == "n8n":
            return _finish_without_delivery(session, event_row_id, event_id, lease_token,
                delivery_status="FAILED", last_error="Tenant ownership is unknown; map this legacy record before n8n delivery.")
        # Recheck immediately before leaving the database boundary. An HTTP
        # request can still race cancellation or overrun its nominal timeout.
        if session.execute(select(db.WorkforceAutomationEventRecord.id).where(
            *_active_claim(session, event_row_id, lease_token, remaining=timeout if mode == "n8n" else 0),
        )).scalar_one_or_none() is None:
            return {"event_id": event_id, "status": "lease_lost"}
    finally:
        session.close()
    success, error = False, None
    if mode == "simulated":
        success = True
    elif mode == "n8n":
        url = os.environ.get("FLOWOPS_N8N_WEBHOOK_URL", "")
        secret = os.environ.get("FLOWOPS_N8N_WEBHOOK_SECRET", "")
        if not url or not secret:
            error = "n8n webhook URL and secret are required."
        else:
            signature = hmac.new(secret.encode(), payload_json.encode(), hashlib.sha256).hexdigest()
            try:
                response = requests.post(url, data=payload_json.encode(), headers={
                    "Content-Type": "application/json", "X-FlowOps-Event-ID": event_id,
                    "X-FlowOps-Signature": "sha256=" + signature,
                    "X-FlowOps-Automation-Key": os.environ.get("FLOWOPS_N8N_API_KEY", ""),
                }, timeout=timeout, allow_redirects=False)
                response.raise_for_status()
                if not 200 <= response.status_code < 300:
                    raise requests.HTTPError("n8n redirect or non-success response.")
                success = True  # Workflow outcome still requires an authenticated callback.
            except requests.RequestException as exc:
                error = f"{type(exc).__name__}: n8n webhook delivery failed."
    else:
        error = "Unknown FLOWOPS_AUTOMATION_ADAPTER; expected simulated or n8n."

    session = db.SessionLocal()
    try:
        from src.routes.workforce import _locked_automation_event

        event = _locked_automation_event(session, event_id)
        if event is None or event.id != event_row_id or event.lease_token != lease_token:
            return {"event_id": event_id, "status": "lease_lost"}
        if event.workflow_status in {"SUCCEEDED", "FAILED"} and mode == "simulated":
            success = True
        now = lease_clock.sample(session)
        next_status = "DELIVERED" if success else ("FAILED" if attempt_number >= MAX_ATTEMPTS else "PENDING")
        values = {
            "attempts": attempt_number,
            "lease_until": None,
            "lease_token": None,
            "delivery_status": next_status,
        }
        if success:
            values["delivered_at"] = now
        else:
            values["last_error"] = _safe_error(error)
            if next_status == "PENDING":
                values["next_attempt_at"] = now + timedelta(seconds=min(300, 2 ** attempt_number))
        updated = session.execute(update(db.WorkforceAutomationEventRecord).where(
            db.WorkforceAutomationEventRecord.id == event_row_id,
            db.WorkforceAutomationEventRecord.delivery_status == "PENDING",
            db.WorkforceAutomationEventRecord.lease_token == lease_token,
            db.WorkforceAutomationEventRecord.lease_until > now,
        ).values(**values).execution_options(synchronize_session=False))
        if updated.rowcount != 1:
            session.rollback()
            return {"event_id": event_id, "status": "lease_lost"}
        session.refresh(event)
        if success and mode == "simulated":
            from src.routes.workforce import _complete_provisioning
            event = session.get(db.WorkforceAutomationEventRecord, event_row_id)
            if event.workflow_status not in {"SUCCEEDED", "FAILED"}:
                _complete_provisioning(session, event, "mock-automation", "success")
        session.commit()
        event = session.get(db.WorkforceAutomationEventRecord, event_row_id)
        return {"event_id": event_id, "status": event.delivery_status, "workflow_status": event.workflow_status,
                "attempts": event.attempts, "error": error}
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def main() -> None:
    interval = max(0.1, float(os.environ.get("FLOWOPS_WORKFORCE_POLL_INTERVAL", "2")))
    failures = 0
    while True:
        try:
            result = run_once()
            failures = 0
        except OperationalError as error:
            failures = min(6, failures + 1)
            logging.getLogger(__name__).warning("Workforce database unavailable: %s", type(error).__name__)
            time.sleep(min(30.0, interval * 2 ** failures))
            continue
        if result is None:
            time.sleep(interval)
        else:
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
