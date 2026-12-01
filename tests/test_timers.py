"""Offline tests for leased SLA timer reconciliation and firing.

``timers.sync_timers`` had no direct coverage at all: it is only reached
indirectly through onboarding transitions, which never exercise the cancel
branch, the zero-SLA branch, or the escalation re-queue. ``fire_due`` was
covered only for the happy path, so the lease-guard skips, the missing
item/timer rows, and the escalation notice were untested.
"""

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from src import db, timers


@pytest.fixture
def session_db(tmp_path):
    db.use_database(f"sqlite:///{tmp_path / 'timers.db'}")
    db._ensure_tables()
    session = db.SessionLocal()
    yield session
    session.close()


def _item(session, *, request_id=1, step="provision_hardware", status="pending",
          sla_minutes=30, escalation_queue=None):
    item = db.ChecklistItemRecord(
        request_id=request_id,
        step=step,
        step_key=step,
        queue="it-hardware",
        requires_approval=False,
        status=status,
        sla_minutes=sla_minutes,
        escalation_queue=escalation_queue,
    )
    session.add(item)
    session.commit()
    return item


def _pending_timer(session, item, *, minutes_ago=0):
    due_at = db.utcnow() - timedelta(minutes=minutes_ago)
    timer = db.WorkflowTimerRecord(
        request_id=item.request_id,
        item_id=item.id,
        kind="step_sla",
        due_at=due_at,
        status=timers.PENDING,
    )
    session.add(timer)
    session.commit()
    return timer


# --- sync_timers ------------------------------------------------------------


def test_sync_timers_creates_a_timer_for_an_active_step(session_db):
    item = _item(session_db, sla_minutes=45)
    at = db.utcnow()
    timers.sync_timers(session_db, item.request_id, now=at)
    session_db.commit()

    timer = session_db.execute(
        select(db.WorkflowTimerRecord).where(db.WorkflowTimerRecord.item_id == item.id)
    ).scalar_one()
    assert timer.status == timers.PENDING
    assert timer.kind == "step_sla"
    assert timer.due_at.replace(tzinfo=None) == (at + timedelta(minutes=45)).replace(tzinfo=None)


def test_sync_timers_is_idempotent_once_a_pending_timer_exists(session_db):
    item = _item(session_db)
    timers.sync_timers(session_db, item.request_id)
    session_db.commit()
    timers.sync_timers(session_db, item.request_id)
    session_db.commit()

    rows = session_db.execute(
        select(db.WorkflowTimerRecord).where(db.WorkflowTimerRecord.item_id == item.id)
    ).scalars().all()
    assert len(rows) == 1


def test_sync_timers_cancels_timers_for_completed_steps(session_db):
    item = _item(session_db)
    timer = _pending_timer(session_db, item)
    item.status = "completed"
    session_db.commit()

    timers.sync_timers(session_db, item.request_id)
    session_db.commit()
    session_db.expire_all()

    assert session_db.get(db.WorkflowTimerRecord, timer.id).status == timers.CANCELLED


def test_sync_timers_skips_steps_without_an_sla(session_db):
    """A step with no SLA minutes is not active even while pending."""
    item = _item(session_db, sla_minutes=None)
    timers.sync_timers(session_db, item.request_id)
    session_db.commit()

    assert session_db.execute(
        select(db.WorkflowTimerRecord).where(db.WorkflowTimerRecord.item_id == item.id)
    ).scalar_one_or_none() is None


def test_sync_timers_only_touches_the_request_it_was_given(session_db):
    mine = _item(session_db, request_id=1, step="mine")
    other = _item(session_db, request_id=2, step="other")
    timers.sync_timers(session_db, 1)
    session_db.commit()

    assert session_db.execute(
        select(db.WorkflowTimerRecord).where(db.WorkflowTimerRecord.item_id == mine.id)
    ).scalar_one_or_none() is not None
    assert session_db.execute(
        select(db.WorkflowTimerRecord).where(db.WorkflowTimerRecord.item_id == other.id)
    ).scalar_one_or_none() is None


def test_sync_timers_replaces_a_non_pending_timer(session_db):
    """A fired timer is not reused; the step gets a fresh pending one."""
    item = _item(session_db)
    stale = _pending_timer(session_db, item)
    stale.status = timers.FIRED
    session_db.commit()

    timers.sync_timers(session_db, item.request_id)
    session_db.commit()

    statuses = sorted(
        row.status for row in session_db.execute(
            select(db.WorkflowTimerRecord).where(db.WorkflowTimerRecord.item_id == item.id)
        ).scalars()
    )
    assert statuses == sorted([timers.FIRED, timers.PENDING])


# --- fire_due ---------------------------------------------------------------


def test_fire_due_ignores_timers_that_are_not_yet_due(session_db):
    item = _item(session_db)
    timer = _pending_timer(session_db, item)
    timer.due_at = db.utcnow() + timedelta(minutes=10)
    session_db.commit()

    assert timers.fire_due(session_db) == []


def test_fire_due_ignores_already_fired_timers(session_db):
    item = _item(session_db)
    timer = _pending_timer(session_db, item, minutes_ago=5)
    timer.status = timers.FIRED
    session_db.commit()

    assert timers.fire_due(session_db) == []


def test_fire_due_takes_a_lease_and_records_one_attempt(session_db):
    item = _item(session_db)
    timer = _pending_timer(session_db, item, minutes_ago=3)

    fired = timers.fire_due(session_db, lease_seconds=90)
    session_db.commit()
    session_db.expire_all()

    assert [row.id for row in fired] == [timer.id]
    persisted = session_db.get(db.WorkflowTimerRecord, timer.id)
    assert persisted.status == timers.FIRED
    assert persisted.attempts == 1
    assert persisted.lease_owner_token
    assert persisted.fired_at is not None


def test_fire_due_reports_the_elapsed_minutes(session_db):
    item = _item(session_db)
    _pending_timer(session_db, item, minutes_ago=7)

    timers.fire_due(session_db)
    session_db.commit()

    log = session_db.execute(
        select(db.ExecutionLogRecord).where(
            db.ExecutionLogRecord.action == "onboarding.step.overdue"
        )
    ).scalar_one()
    assert "overdue by 7 minute(s)" in (log.detail or "")
    assert log.duration_ms == 7 * 60_000
    assert log.actor_subject.startswith("scheduler:")
    assert log.ticket_id == "1"


def test_fire_due_skips_timers_whose_item_was_deleted(session_db):
    item = _item(session_db)
    _pending_timer(session_db, item, minutes_ago=2)
    session_db.delete(item)
    session_db.commit()

    assert timers.fire_due(session_db) == []
    # The lease is still consumed so the orphan cannot fire every poll.
    session_db.expire_all()
    assert session_db.execute(
        select(db.WorkflowTimerRecord).where(
            db.WorkflowTimerRecord.status == timers.FIRED
        )
    ).scalar_one() is not None


def test_fire_due_enqueues_an_escalation_notice_when_configured(session_db, monkeypatch):
    monkeypatch.setenv("FLOWOPS_ESCALATION_WEBHOOK_URL", "https://hooks.example/escalate")
    item = _item(session_db)
    _pending_timer(session_db, item, minutes_ago=4)

    timers.fire_due(session_db)
    session_db.commit()

    row = session_db.execute(select(db.NotificationOutboxRecord)).scalar_one()
    assert row.url == "https://hooks.example/escalate"
    assert row.status == "pending"
    assert row.ticket_id == "1"
    payload = json.loads(row.payload_json)
    assert payload == {
        "event": "onboarding.step.overdue",
        "request_id": 1,
        "item_id": item.id,
        "step": "provision_hardware",
        "minutes": 4,
    }


def test_fire_due_falls_back_to_the_notification_webhook(session_db, monkeypatch):
    monkeypatch.delenv("FLOWOPS_ESCALATION_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_WEBHOOK_URL", "https://hooks.example/notify")
    item = _item(session_db)
    _pending_timer(session_db, item, minutes_ago=1)

    timers.fire_due(session_db)
    session_db.commit()

    assert session_db.execute(select(db.NotificationOutboxRecord)).scalar_one().url == (
        "https://hooks.example/notify"
    )


def test_fire_due_writes_no_notice_when_no_webhook_is_configured(session_db, monkeypatch):
    monkeypatch.delenv("FLOWOPS_ESCALATION_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("FLOWOPS_NOTIFICATION_WEBHOOK_URL", raising=False)
    item = _item(session_db)
    _pending_timer(session_db, item, minutes_ago=1)

    timers.fire_due(session_db)
    session_db.commit()

    assert session_db.execute(select(db.NotificationOutboxRecord)).scalar_one_or_none() is None


def test_fire_due_reroutes_a_pending_step_to_its_escalation_queue(session_db):
    item = _item(session_db, escalation_queue="it-messaging-escalations")
    _pending_timer(session_db, item, minutes_ago=2)

    timers.fire_due(session_db)
    session_db.commit()
    session_db.expire_all()

    assert session_db.get(db.ChecklistItemRecord, item.id).queue == "it-messaging-escalations"


def test_fire_due_leaves_a_non_pending_step_in_its_queue(session_db):
    """Only steps still awaiting action are re-routed by an overdue timer."""
    item = _item(session_db, status="blocked", escalation_queue="it-messaging-escalations")
    _pending_timer(session_db, item, minutes_ago=2)

    timers.fire_due(session_db)
    session_db.commit()
    session_db.expire_all()

    assert session_db.get(db.ChecklistItemRecord, item.id).queue == "it-hardware"


def test_fire_due_respects_its_batch_limit(session_db):
    for index in range(4):
        item = _item(session_db, step=f"step-{index}")
        _pending_timer(session_db, item, minutes_ago=index + 1)

    fired = timers.fire_due(session_db, limit=2)
    assert len(fired) == 2
