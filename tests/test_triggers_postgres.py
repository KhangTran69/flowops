"""PostgreSQL-specific tests for event-driven triggers (v1.4)."""

import os

import pytest

from src import db, definitions, jobs, triggers, worker

# Skip if PostgreSQL not available
pytestmark = pytest.mark.skipif(
    not os.environ.get("FLOWOPS_TEST_POSTGRES_URL"),
    reason="FLOWOPS_TEST_POSTGRES_URL not set",
)


@pytest.fixture
def pg_session():
    url = os.environ["FLOWOPS_TEST_POSTGRES_URL"]
    db.use_database(url)
    # Other PostgreSQL modules recreate the schema per test; do the same so the
    # fixed keys used by the helpers below cannot collide across tests.
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    session = db.SessionLocal()
    try:
        yield session
        session.rollback()
    finally:
        session.close()
        # CI runs queue benchmarks against this disposable database after
        # the last trigger test. Reset committed fixtures, retaining schema.
        db.Base.metadata.drop_all(bind=db.engine)
        db.Base.metadata.create_all(bind=db.engine)


def _create_event_source(session, key="pg-test-source"):
    source = db.EventSourceRecord(
        key=key,
        name="PG Test Source",
        secret="pg-secret-key-12345-test-secret-key-67890",
        global_scope=True,
        secret_generated=True,
        active=True,
        created_at=db.utcnow(),
    )
    session.add(source)
    session.commit()
    return source


def _create_definition(session, key="pg-test-def"):
    definition = definitions.create_definition(
        session,
        key=key,
        name="PG Test Definition",
        request_type="onboarding",
        steps=[
            {
                "key": "step1",
                "step": "Step 1",
                "queue": "it",
                "requires_approval": False,
                "action": "none",
                "depends_on": [],
            }
        ],
    )
    definitions.publish_version(session, key, 1)
    session.commit()
    return definition


def _create_trigger(
    session,
    key="pg-test-trigger",
    source_key="pg-test-source",
    target_type="onboarding_request",
    definition_key=None,
):
    import json

    trigger = db.TriggerRecord(
        key=key,
        name="PG Test Trigger",
        source_key=source_key,
        event_type="user.created",
        target_type=target_type,
        definition_key=definition_key,
        mapping_json=json.dumps(
            {
                "employee_name": "$event.data.name",
                "employee_email": "$event.data.email",
                "department": "$event.data.department",
                "requester_id": 1,
            },
            separators=(",", ":"),
        ),
        schedule_kind="webhook",
        active=True,
        created_at=db.utcnow(),
        updated_at=db.utcnow(),
    )
    session.add(trigger)
    session.commit()
    return trigger


def test_pg_delivery_deduplication(pg_session):
    """PostgreSQL delivery deduplication works with unique constraint."""
    trigger = _create_trigger(pg_session)
    event_id = "pg-evt-12345"
    payload = {"test": "data"}

    delivery1 = triggers.record_delivery(pg_session, trigger.key, event_id, payload)
    delivery2 = triggers.record_delivery(pg_session, trigger.key, event_id, payload)

    assert delivery1.id == delivery2.id


def test_pg_scheduler_tick_fires_due_triggers(pg_session):
    """PostgreSQL scheduler ticks fire due triggers."""
    from datetime import timedelta

    _create_event_source(pg_session)
    trigger = _create_trigger(pg_session)
    trigger.schedule_kind = "interval"
    trigger.interval_seconds = 60
    trigger.last_fired_at = db.utcnow() - timedelta(seconds=120)
    pg_session.commit()

    ticks = triggers.tick_scheduler(pg_session)
    assert len(ticks) == 1
    assert ticks[0].trigger_key == "pg-test-trigger"


def test_pg_trigger_worker_creates_onboarding_request(pg_session, monkeypatch):
    """PostgreSQL trigger worker creates onboarding request."""
    from src.actions import ActionResult

    _create_event_source(pg_session)
    _create_definition(pg_session)
    trigger = _create_trigger(pg_session, definition_key="pg-test-def")

    # Create delivery
    delivery = triggers.record_delivery(
        pg_session,
        trigger.key,
        "pg-evt-123",
        {"data": {"name": "Alice", "email": "alice@example.com", "department": "IT"}},
        status="queued",
    )

    # Enqueue job
    jobs.enqueue_job(
        pg_session,
        job_type=jobs.JOB_TRIGGER_EXECUTE,
        payload={
            "delivery_id": delivery.id,
            "trigger_key": trigger.key,
            "event_id": "pg-evt-123",
            "event_payload": {"data": {"name": "Alice", "email": "alice@example.com", "department": "IT"}},
        },
    )
    pg_session.commit()

    # Process job
    class FakeAdapter:
        def execute(self, action, context):
            return ActionResult(action=action, detail="fake")

    monkeypatch.setattr(worker, "ACTION_ADAPTER", FakeAdapter())

    processed = worker.run_once(worker_id="test-worker")
    assert processed is not None
    assert processed.status == "succeeded"

    # Verify request created
    from sqlalchemy import select

    request = pg_session.execute(
        select(db.OnboardingRequestRecord).where(
            db.OnboardingRequestRecord.employee_name == "Alice"
        )
    ).scalar_one_or_none()
    assert request is not None
    assert request.definition_key == "pg-test-def"


def test_pg_concurrent_scheduler_prevents_double_fire(pg_session):
    """PostgreSQL concurrent schedulers prevent double-firing."""
    from datetime import timedelta

    _create_event_source(pg_session)
    trigger = _create_trigger(pg_session)
    trigger.schedule_kind = "interval"
    trigger.interval_seconds = 60
    trigger.last_fired_at = db.utcnow() - timedelta(seconds=120)
    pg_session.commit()

    # Simulate two concurrent schedulers
    ticks1 = triggers.tick_scheduler(pg_session)
    ticks2 = triggers.tick_scheduler(pg_session)

    assert len(ticks1) == 1
    assert len(ticks2) == 0

@pytest.mark.parametrize("skew_hours", [-6, 6])
def test_pg_schedule_clock_skew_cannot_advance_or_delay_trigger(pg_session, monkeypatch, skew_hours):
    from datetime import timedelta

    from sqlalchemy import func, select

    _create_event_source(pg_session)
    trigger = _create_trigger(pg_session)
    actual = pg_session.execute(select(func.clock_timestamp())).scalar_one()
    trigger.schedule_kind = "interval"
    trigger.interval_seconds = 60
    trigger.last_fired_at = actual - timedelta(seconds=10)
    pg_session.commit()
    monkeypatch.setattr(db, "utcnow", lambda: actual + timedelta(hours=skew_hours))
    assert triggers.tick_scheduler(pg_session) == []
    trigger.last_fired_at = actual - timedelta(seconds=120)
    pg_session.commit()
    ticks = triggers.tick_scheduler(pg_session)
    assert len(ticks) == 1
    assert actual <= trigger.last_fired_at <= pg_session.execute(select(func.clock_timestamp())).scalar_one()
    assert triggers.tick_scheduler(pg_session) == []

def test_pg_concurrent_signed_webhook_reserves_one_delivery_and_job(pg_session, monkeypatch):
    import hashlib
    import hmac
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from fastapi.testclient import TestClient

    from src import api

    source = _create_event_source(pg_session)
    trigger = _create_trigger(pg_session)
    payload = b'{"event_id":"concurrent-receipt","data":{"name":"Synthetic"}}'
    timestamp = str(int(time.time()))
    signature = hmac.new(source.secret.encode(), timestamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    headers = {"X-FlowOps-Timestamp": timestamp, "X-FlowOps-Signature": "sha256=" + signature}
    path = f"/webhooks/triggers/{trigger.key}"
    pg_session.rollback()
    gate = Barrier(2)
    original = triggers.verify_signature

    def synchronized_verify(*args, **kwargs):
        valid = original(*args, **kwargs)
        gate.wait(timeout=10)
        return valid

    monkeypatch.setattr(triggers, "verify_signature", synchronized_verify)
    with TestClient(api.app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: client.post(path, content=payload, headers=headers), range(2)))
    assert all(reply.status_code == 200 for reply in replies), [reply.text for reply in replies]
    assert sorted(reply.json()["status"] for reply in replies) == ["queued", "replayed"]
    assert len({reply.json()["delivery_id"] for reply in replies}) == 1
    with db.SessionLocal() as session:
        assert session.query(db.TriggerDeliveryRecord).count() == 1
        assert session.query(db.WorkflowJobRecord).filter_by(job_type=jobs.JOB_TRIGGER_EXECUTE).count() == 1
        assert session.query(db.ExecutionLogRecord).filter_by(action="trigger.delivery.received").count() == 1

def test_pg_duplicate_trigger_jobs_serialize_on_receipt(pg_session):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _create_event_source(pg_session)
    _create_definition(pg_session)
    trigger = _create_trigger(pg_session, definition_key="pg-test-def")
    body = {"data": {"name": "Synthetic", "email": "synthetic@example.test", "department": "IT"}}
    receipt = triggers.record_delivery(pg_session, trigger.key, "legacy-duplicate", body, status="queued")
    payload = {"delivery_id": receipt.id, "trigger_key": trigger.key, "event_id": receipt.event_id, "event_payload": body}
    for _ in range(2):
        jobs.enqueue_job(pg_session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload=payload)
    pg_session.commit()
    gate = Barrier(2)

    def execute(index):
        with db.SessionLocal() as session:
            claimed = jobs.claim_job(session, f"legacy-{index}")
            assert claimed is not None
            gate.wait(timeout=10)
            return worker._execute_job(session, claimed)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(execute, range(2))) == ["succeeded", "succeeded"]
    with db.SessionLocal() as session:
        assert session.query(db.OnboardingRequestRecord).count() == 1
        assert session.query(db.ExecutionLogRecord).filter_by(action="trigger.delivery.succeeded").count() == 1
        assert session.query(db.WorkflowJobRecord).filter_by(status="succeeded").count() == 2

def test_pg_stale_trigger_owner_cannot_change_receipt_or_create_target(pg_session):
    from datetime import timedelta

    from sqlalchemy import func, select

    _create_event_source(pg_session)
    _create_definition(pg_session)
    trigger = _create_trigger(pg_session, definition_key="pg-test-def")
    body = {"data": {"name": "Synthetic", "email": "synthetic@example.test", "department": "IT"}}
    receipt = triggers.record_delivery(pg_session, trigger.key, "stale-owner", body, status="queued")
    payload = {"delivery_id": receipt.id, "trigger_key": trigger.key, "event_id": receipt.event_id, "event_payload": body}
    job = jobs.enqueue_job(pg_session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload=payload)
    pg_session.commit()
    job_id, receipt_id = job.id, receipt.id
    pg_session.rollback()
    with db.SessionLocal() as first, db.SessionLocal() as second:
        old = jobs.claim_job(first, "old")
        assert old is not None
        token = old.lease_owner_token
        record = second.get(db.WorkflowJobRecord, job_id)
        record.lease_expires_at = second.execute(select(func.clock_timestamp())).scalar_one() - timedelta(seconds=1)
        second.commit()
        new = jobs.claim_job(second, "new")
        assert new is not None and new.lease_owner_token != token
        assert worker._execute_job(first, old) == "fenced"
        assert jobs.fail_job(first, job_id, token, "stale failure", retryable=False) is None
        first.rollback()
        assert second.get(db.TriggerDeliveryRecord, receipt_id).status == "queued"
        assert second.query(db.OnboardingRequestRecord).count() == 0
        assert worker._execute_job(second, new) == "succeeded"
        assert second.get(db.TriggerDeliveryRecord, receipt_id).status == "succeeded"
        assert second.query(db.OnboardingRequestRecord).count() == 1

def test_pg_trigger_ticket_id_fits_column_and_uses_full_event_identity(pg_session):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    _create_event_source(pg_session)
    trigger = _create_trigger(pg_session, key="t" * 80, target_type="ticket")
    trigger.mapping_json = '{"title":"$event.data.title","requester_id":1}'
    body = {"data": {"title": "Synthetic ticket"}}
    for identity in ("same-prefix-first", "same-prefix-second"):
        receipt = triggers.record_delivery(pg_session, trigger.key, identity, body, status="queued")
        jobs.enqueue_job(pg_session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={
            "delivery_id": receipt.id, "trigger_key": trigger.key, "event_id": identity, "event_payload": body,
        })
    pg_session.commit()
    gate = Barrier(2)

    def execute(index):
        with db.SessionLocal() as session:
            claimed = jobs.claim_job(session, f"ticket-{index}")
            assert claimed is not None
            gate.wait(timeout=10)
            status = worker._execute_job(session, claimed)
            if status != "succeeded":
                session.expire_all()
                raise AssertionError(session.get(db.WorkflowJobRecord, claimed.id).last_error)
            return status

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(execute, range(2))) == ["succeeded", "succeeded"]
    with db.SessionLocal() as session:
        receipts = session.query(db.TriggerDeliveryRecord).all()
        ids = {r.request_id for r in receipts}
        assert len(ids) == 2 and all(len(ticket_id) == 64 for ticket_id in ids)
        assert {r.ticket_id for r in session.query(db.TicketRecord).all()} == ids
        for ticket_id in ("10", "2", "0002", "9" * 64, "DEMO-1"):
            session.add(db.TicketRecord(ticket_id=ticket_id, requester_id=1, title="Synthetic ticket",
                                        status="open", priority="normal"))
        session.commit()

    from fastapi.testclient import TestClient

    from src import api

    with TestClient(api.app) as client:
        response = client.get("/tickets", params={"limit": 3})
        assert response.status_code == 200, response.text
        assert [row["ticket_id"] for row in response.json()] == ["0002", "2", "10"]
        remainder = client.get("/tickets", params={"limit": 10, "offset": 3})
        assert remainder.status_code == 200, remainder.text
        assert [row["ticket_id"] for row in remainder.json()] == ["9" * 64, "DEMO-1", *sorted(ids)]
