"""Tests for event-driven triggers (v1.4)."""

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src import api, db, definitions, jobs, scheduler, triggers, worker
from src.actions import ActionResult


@pytest.fixture
def client(tmp_path):
    db.use_database(f"sqlite:///{tmp_path}/triggers.db")
    db.Base.metadata.create_all(bind=db.engine)
    db._ensure_tables()
    return TestClient(api.app)


@pytest.fixture
def session(tmp_path):
    db.use_database(f"sqlite:///{tmp_path}/triggers.db")
    db.Base.metadata.create_all(bind=db.engine)
    db._ensure_tables()
    session = db.SessionLocal()
    try:
        yield session
        session.rollback()
    finally:
        session.close()


def _create_event_source(session, key=None):
    if key is None:
        import uuid
        key = f"test-source-{uuid.uuid4().hex[:8]}"
    source = db.EventSourceRecord(
        key=key,
        name="Test Source",
        secret="test-secret-key-12345-test-secret-key-67890",
        global_scope=True,
        secret_generated=True,
        active=True,
        created_at=db.utcnow(),
    )
    session.add(source)
    session.commit()
    return source


def _create_definition(session, key=None):
    if key is None:
        import uuid
        key = f"test-def-{uuid.uuid4().hex[:8]}"
    definition = definitions.create_definition(
        session,
        key=key,
        name="Test Definition",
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
    key=None,
    source_key=None,
    target_type="onboarding_request",
    definition_key=None,
):
    import uuid
    if key is None:
        key = f"test-trigger-{uuid.uuid4().hex[:8]}"
    if source_key is None:
        source_key = f"test-source-{uuid.uuid4().hex[:8]}"
        _create_event_source(session, source_key)

    trigger = db.TriggerRecord(
        key=key,
        name="Test Trigger",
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


def test_mapping_literal_values(session):
    """Mapping with literal values."""
    mapping = {"employee_name": "John Doe", "department": "IT"}
    trigger = _create_trigger(session)
    event = {"data": {"name": "Jane"}}
    result = triggers.apply_mapping(mapping, event, trigger)
    assert result["employee_name"] == "John Doe"
    assert result["department"] == "IT"


def test_mapping_event_path(session):
    """Mapping with $event.<path> references."""
    trigger = _create_trigger(session)
    event = {"data": {"name": "Alice", "email": "alice@example.com", "department": "Sales"}}
    mapping = json.loads(trigger.mapping_json)
    result = triggers.apply_mapping(mapping, event, trigger)
    assert result["employee_name"] == "Alice"
    assert result["employee_email"] == "alice@example.com"
    assert result["department"] == "Sales"


def test_mapping_trigger_path(session):
    """Mapping with $trigger.<field> references."""
    trigger = _create_trigger(session)
    event = {"data": {"name": "Bob"}}
    mapping = {"trigger_key": "$trigger.key", "event_type": "$trigger.event_type"}
    result = triggers.apply_mapping(mapping, event, trigger)
    assert result["trigger_key"] == trigger.key
    assert result["event_type"] == "user.created"


def test_mapping_unknown_path_fails_closed(session):
    """Unknown paths return None (fail closed)."""
    trigger = _create_trigger(session)
    event = {"data": {"name": "Charlie"}}
    mapping = {"employee_name": "$event.data.unknown_field"}
    result = triggers.apply_mapping(mapping, event, trigger)
    assert result["employee_name"] is None


def test_mapping_validation_rejects_eval(session):
    """Mapping validation rejects unsupported patterns."""
    with pytest.raises(triggers.MappingError):
        triggers._validate_mapping({"employee_name": "__import__('os')"})


def test_signature_verification_valid():
    """Valid signature passes verification."""
    secret = "test-secret-key-12345-test-secret-key-67890"
    payload = b'{"test": "data"}'
    timestamp = int(time.time())
    signature = hmac.new(
        secret.encode(),
        f"{timestamp}.{payload.decode()}".encode(),
        hashlib.sha256,
    ).hexdigest()
    assert triggers.verify_signature(payload, f"sha256={signature}", secret, timestamp)


def test_signature_verification_invalid():
    """Invalid signature fails verification."""
    secret = "test-secret-key-12345-test-secret-key-67890"
    payload = b'{"test": "data"}'
    timestamp = int(time.time())
    assert not triggers.verify_signature(payload, "sha256=wrong", secret, timestamp)


def test_signature_verification_expired_timestamp():
    """Expired timestamp fails verification."""
    secret = "test-secret-key-12345-test-secret-key-67890"
    payload = b'{"test": "data"}'
    old_timestamp = int(time.time()) - 400  # > 5 minutes
    signature = hmac.new(
        secret.encode(),
        f"{old_timestamp}.{payload.decode()}".encode(),
        hashlib.sha256,
    ).hexdigest()
    assert not triggers.verify_signature(payload, f"sha256={signature}", secret, old_timestamp)


def test_delivery_deduplication(session):
    """Same event_id creates only one delivery."""
    trigger = _create_trigger(session)
    event_id = "evt-12345"
    payload = {"test": "data"}

    delivery1 = triggers.record_delivery(session, trigger.key, event_id, payload)
    delivery2 = triggers.record_delivery(session, trigger.key, event_id, payload)

    assert delivery1.id == delivery2.id
    assert session.execute(
        select(db.TriggerDeliveryRecord).where(
            db.TriggerDeliveryRecord.event_id == event_id
        )
    ).scalar_one_or_none() is not None


def test_interval_schedule_due(session):
    """Interval trigger fires when due."""
    trigger = _create_trigger(session)
    trigger.schedule_kind = "interval"
    trigger.interval_seconds = 60
    trigger.last_fired_at = db.utcnow() - timedelta(seconds=120)
    session.commit()

    now = db.utcnow()
    assert triggers.is_due_interval(trigger, now)


def test_interval_schedule_not_due(session):
    """Interval trigger does not fire when not due."""
    trigger = _create_trigger(session)
    trigger.schedule_kind = "interval"
    trigger.interval_seconds = 60
    trigger.last_fired_at = db.utcnow() - timedelta(seconds=30)
    session.commit()

    now = db.utcnow()
    assert not triggers.is_due_interval(trigger, now)


def test_daily_schedule_due(session):
    """Daily trigger fires when due."""
    trigger = _create_trigger(session)
    trigger.schedule_kind = "daily"
    trigger.daily_at_utc = "12:00"
    trigger.last_fired_at = db.utcnow() - timedelta(days=1)
    session.commit()

    now = db.utcnow()
    assert triggers.is_due_daily(trigger, now)


def test_daily_schedule_not_due(session):
    """Daily trigger does not fire when not due."""
    trigger = _create_trigger(session)
    trigger.schedule_kind = "daily"
    trigger.daily_at_utc = "12:00"
    now = db.utcnow()
    # Model a run that already happened in the current scheduling window;
    # using a fixed noon schedule relative to wall-clock time makes this test
    # fail whenever the suite runs after noon UTC.
    trigger.last_fired_at = now
    session.commit()

    assert not triggers.is_due_daily(trigger, now)


def test_scheduler_tick_fires_due_triggers(session):
    """Scheduler ticks fire due triggers."""
    trigger = _create_trigger(session)
    trigger.schedule_kind = "interval"
    trigger.interval_seconds = 60
    trigger.last_fired_at = db.utcnow() - timedelta(seconds=120)
    session.commit()

    ticks = triggers.tick_scheduler(session)
    assert len(ticks) == 1
    assert ticks[0].trigger_key == trigger.key


def test_scheduler_lease_prevents_double_fire(session):
    """Scheduler lease prevents double-firing."""
    trigger = _create_trigger(session)
    trigger.schedule_kind = "interval"
    trigger.interval_seconds = 60
    trigger.last_fired_at = db.utcnow() - timedelta(seconds=120)
    session.commit()

    ticks1 = triggers.tick_scheduler(session)
    ticks2 = triggers.tick_scheduler(session)

    assert len(ticks1) == 1
    assert len(ticks2) == 0


@pytest.mark.parametrize(
    ("schedule", "already_fired"),
    [
        ({"schedule_kind": "daily", "daily_at_utc": "24:00"}, True),
        ({"schedule_kind": "daily", "daily_at_utc": "09:60"}, False),
        ({"schedule_kind": "daily", "daily_at_utc": "noon"}, False),
        ({"schedule_kind": "interval", "interval_seconds": -60}, False),
        ({"schedule_kind": "interval", "interval_seconds": 0}, True),
        ({"schedule_kind": "monthly"}, False),
    ],
)
def test_scheduler_skips_invalid_saved_schedules_and_dispatches_due_trigger(session, monkeypatch, schedule, already_fired):
    now = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(db, "utcnow", lambda: now)
    source = _create_event_source(session)
    invalid = _create_trigger(session, key="invalid-schedule", source_key=source.key)
    invalid.schedule_kind = schedule["schedule_kind"]
    invalid.daily_at_utc = schedule.get("daily_at_utc")
    invalid.interval_seconds = schedule.get("interval_seconds")
    invalid.created_at = now - timedelta(days=2)
    invalid.last_fired_at = now - timedelta(days=1) if already_fired else None
    valid = _create_trigger(session, key="valid-schedule", source_key=source.key)
    valid.schedule_kind = "daily"
    valid.daily_at_utc = "7:30"
    valid.last_fired_at = now - timedelta(days=1)
    session.commit()
    invalid_last_fired_at = (
        invalid.last_fired_at.replace(tzinfo=None) if invalid.last_fired_at else None
    )

    scheduler.tick_all(now=now)

    delivery = session.execute(select(db.TriggerDeliveryRecord)).scalar_one()
    assert delivery.trigger_key == "valid-schedule"
    assert delivery.event_id == "schedule:valid-schedule:2026-06-16T07:30:00+00:00"
    assert delivery.status == "queued"
    job = session.execute(select(db.WorkflowJobRecord)).scalar_one()
    assert job.job_type == jobs.JOB_TRIGGER_EXECUTE
    assert job.status == "queued"
    assert json.loads(job.payload_json)["delivery_id"] == delivery.id
    session.refresh(invalid)
    assert invalid.last_fired_at == invalid_last_fired_at


@pytest.mark.parametrize(
    ("created_ago", "first_tick_count"),
    [(timedelta(hours=1), 0), (timedelta(hours=20), 1)],
    ids=["first-slot-pending", "first-slot-elapsed"],
)
def test_new_daily_trigger_requires_a_slot_since_creation(session, monkeypatch, created_ago, first_tick_count):
    now = datetime(2026, 6, 15, 8, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(db, "utcnow", lambda: now)
    trigger = _create_trigger(session, key="daily-noon")
    trigger.schedule_kind = "daily"
    trigger.daily_at_utc = "12:00"
    trigger.created_at = now - created_ago
    session.commit()

    scheduler.tick_all(now=now)

    deliveries = session.execute(select(db.TriggerDeliveryRecord)).scalars().all()
    assert len(deliveries) == first_tick_count

    now = now.replace(hour=12)
    scheduler.tick_all(now=now)
    scheduler.tick_all(now=now)

    deliveries = session.execute(select(db.TriggerDeliveryRecord).order_by(db.TriggerDeliveryRecord.id)).scalars().all()
    assert len(deliveries) == first_tick_count + 1
    assert deliveries[-1].event_id == "schedule:daily-noon:2026-06-16T12:00:00+00:00"


def test_webhook_endpoint_valid_signature(client, session):
    """Valid webhook signature is accepted."""
    source = _create_event_source(session)
    definition = _create_definition(session)
    trigger = _create_trigger(session, source_key=source.key, definition_key=definition.key)

    secret = "test-secret-key-12345-test-secret-key-67890"
    payload_str = '{"event_id":"evt-123","data":{"name":"Alice","email":"alice@example.com","department":"IT"}}'
    timestamp = int(time.time())
    signature = hmac.new(
        secret.encode(),
        f"{timestamp}.{payload_str}".encode(),
        hashlib.sha256,
    ).hexdigest()

    response = client.post(
        f"/webhooks/triggers/{trigger.key}",
        content=payload_str.encode(),
        headers={
            "X-FlowOps-Timestamp": str(timestamp),
            "X-FlowOps-Signature": f"sha256={signature}",
            "X-FlowOps-Event-ID": "evt-123",
        },
    )
    assert response.status_code == 200
    assert response.json()["status"] == "queued"


def test_webhook_endpoint_invalid_signature(client, session):
    """Invalid webhook signature is rejected."""
    source = _create_event_source(session)
    trigger = _create_trigger(session, source_key=source.key)

    response = client.post(
        f"/webhooks/triggers/{trigger.key}",
        json={"test": "data"},
        headers={
            "X-FlowOps-Timestamp": str(int(time.time())),
            "X-FlowOps-Signature": "sha256=invalid",
            "X-FlowOps-Event-ID": "evt-123",
        },
    )
    assert response.status_code == 401


def test_webhook_endpoint_replay_returns_previous(client, session):
    """Replay with same event_id returns previous delivery."""
    source = _create_event_source(session)
    definition = _create_definition(session)
    trigger = _create_trigger(session, source_key=source.key, definition_key=definition.key)

    secret = "test-secret-key-12345-test-secret-key-67890"
    payload_str = '{"event_id":"evt-123","data":{"name":"Alice"}}'
    timestamp = int(time.time())
    signature = hmac.new(
        secret.encode(),
        f"{timestamp}.{payload_str}".encode(),
        hashlib.sha256,
    ).hexdigest()

    headers = {
        "X-FlowOps-Timestamp": str(timestamp),
        "X-FlowOps-Signature": f"sha256={signature}",
        "X-FlowOps-Event-ID": "evt-123",
    }

    response1 = client.post(
        f"/webhooks/triggers/{trigger.key}",
        content=payload_str.encode(),
        headers=headers,
    )
    assert response1.status_code == 200

    response2 = client.post(
        f"/webhooks/triggers/{trigger.key}",
        content=payload_str.encode(),
        headers=headers,
    )
    assert response2.status_code == 200
    assert response2.json()["status"] == "replayed"
    assert response2.json()["delivery_id"] == response1.json()["delivery_id"]


def test_webhook_endpoint_unknown_trigger(client):
    """Unknown trigger returns 404."""
    response = client.post(
        "/webhooks/triggers/unknown",
        json={"test": "data"},
        headers={
            "X-FlowOps-Timestamp": str(int(time.time())),
            "X-FlowOps-Signature": "sha256=invalid",
            "X-FlowOps-Event-ID": "evt-123",
        },
    )
    assert response.status_code == 404


def test_trigger_crud_api(client, session):
    """Trigger CRUD endpoints work."""
    import uuid
    source_key = f"api-source-{uuid.uuid4().hex[:8]}"
    def_key = f"api-def-{uuid.uuid4().hex[:8]}"
    trigger_key = f"api-trigger-{uuid.uuid4().hex[:8]}"

    _create_event_source(session, key=source_key)
    _create_definition(session, key=def_key)

    # Create
    create_resp = client.post(
        "/triggers",
        json={
            "key": trigger_key,
            "name": "API Trigger",
            "source_key": source_key,
            "event_type": "test.event",
            "target_type": "onboarding_request",
            "definition_key": def_key,
            "mapping_json": {"employee_name": "$event.name"},
            "schedule_kind": "webhook",
        },
    )
    assert create_resp.status_code == 201

    # List
    list_resp = client.get("/triggers")
    assert list_resp.status_code == 200
    assert len(list_resp.json()) >= 1

    # Get
    get_resp = client.get(f"/triggers/{trigger_key}")
    assert get_resp.status_code == 200
    assert get_resp.json()["key"] == trigger_key

    # Update
    update_resp = client.put(
        f"/triggers/{trigger_key}",
        json={"active": False},
    )
    assert update_resp.status_code == 200
    assert update_resp.json()["active"] is False

    # Delete
    delete_resp = client.delete(f"/triggers/{trigger_key}")
    assert delete_resp.status_code == 200


@pytest.mark.parametrize(
    ("schedule", "field"),
    [
        ({"schedule_kind": "daily", "daily_at_utc": "24:00"}, "daily_at_utc"),
        ({"schedule_kind": "daily", "daily_at_utc": "09:60"}, "daily_at_utc"),
        ({"schedule_kind": "daily", "daily_at_utc": "noon"}, "daily_at_utc"),
        ({"schedule_kind": "daily", "daily_at_utc": "7:30"}, "daily_at_utc"),
        ({"schedule_kind": "interval", "interval_seconds": -60}, "interval_seconds"),
        ({"schedule_kind": "interval", "interval_seconds": 2**31}, "interval_seconds"),
    ],
)
def test_create_trigger_rejects_invalid_schedule(client, session, schedule, field):
    source = _create_event_source(session)
    response = client.post(
        "/triggers",
        json={
            "key": "invalid-schedule",
            "name": "Invalid schedule",
            "source_key": source.key,
            "event_type": "scheduled",
            "target_type": "ticket",
            "mapping_json": {},
            **schedule,
        },
    )

    assert response.status_code == 422
    assert field in response.json()["detail"]
    assert client.get("/triggers/invalid-schedule").status_code == 404


def test_trigger_worker_creates_onboarding_request(session, monkeypatch):
    """Trigger worker creates onboarding request for onboarding_request target."""
    source = _create_event_source(session)
    definition = _create_definition(session)
    trigger = _create_trigger(session, source_key=source.key, definition_key=definition.key)
    # Override mapping to resolve properly
    trigger.mapping_json = json.dumps({
        "employee_name": "$event.data.name",
        "employee_email": "$event.data.email",
        "department": "$event.data.department",
        "requester_id": 1,
    }, separators=(",", ":"))
    session.commit()

    # Create delivery
    delivery = triggers.record_delivery(
        session,
        trigger.key,
        "evt-123",
        {"data": {"name": "Alice", "email": "alice@example.com", "department": "IT"}},
        status="queued",
    )

    # Enqueue job
    jobs.enqueue_job(
        session,
        job_type=jobs.JOB_TRIGGER_EXECUTE,
        payload={
            "delivery_id": delivery.id,
            "trigger_key": trigger.key,
            "event_id": "evt-123",
            "event_payload": {"data": {"name": "Alice", "email": "alice@example.com", "department": "IT"}},
        },
    )
    session.commit()

    # Process job
    class FakeAdapter:
        def execute(self, action, context):
            return ActionResult(action=action, detail="fake")

    monkeypatch.setattr(worker, "ACTION_ADAPTER", FakeAdapter())

    processed = worker.run_once(worker_id="test-worker")
    assert processed is not None
    assert processed.status == "succeeded"

    # Verify request created
    request = session.execute(
        select(db.OnboardingRequestRecord).where(
            db.OnboardingRequestRecord.employee_name == "Alice"
        )
    ).scalar_one_or_none()
    assert request is not None
    assert request.definition_key == definition.key

    # Verify delivery updated
    session.expire_all()
    delivery = session.get(db.TriggerDeliveryRecord, delivery.id)
    assert delivery.status == "succeeded"
    assert delivery.request_id == str(request.id)


def test_trigger_worker_mapping_error_permanent_failure(session, monkeypatch):
    """Mapping errors cause permanent job failure."""
    source = _create_event_source(session)
    trigger = _create_trigger(session, source_key=source.key, target_type="ticket", definition_key=None)
    trigger.mapping_json = json.dumps({"title": "$event.data.unknown_field"}, separators=(",", ":"))
    session.commit()

    delivery = triggers.record_delivery(
        session,
        trigger.key,
        "evt-123",
        {"data": {"name": "Alice"}},
        status="queued",
    )

    jobs.enqueue_job(
        session,
        job_type=jobs.JOB_TRIGGER_EXECUTE,
        payload={
            "delivery_id": delivery.id,
            "trigger_key": trigger.key,
            "event_id": "evt-123",
            "event_payload": {"data": {"name": "Alice"}},
        },
    )
    session.commit()

    class FakeAdapter:
        def execute(self, action, context):
            return ActionResult(action=action, detail="fake")

    monkeypatch.setattr(worker, "ACTION_ADAPTER", FakeAdapter())

    processed = worker.run_once(worker_id="test-worker")
    assert processed is not None
    # Invalid mapped fields are permanent failures, not transient errors.
    assert processed.status == "failed"
    session.expire_all()
    assert session.query(db.TriggerDeliveryRecord).one().status == "failed"
    assert session.query(db.TicketRecord).count() == 0


def test_event_source_crud_api(client, session):
    """Event source CRUD endpoints work."""
    # Create
    create_resp = client.post(
        "/event-sources",
        json={
            "key": "api-source",
            "name": "API Source",
            "global_scope": True,
        },
    )
    assert create_resp.status_code == 201

    # List
    list_resp = client.get("/event-sources")
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1


def test_workflow_sweep_visits_waiting_runs_and_dispatches_due_trigger(session, monkeypatch):
    from src.services import connectors

    now = db.utcnow()
    ids = []
    for index in range(3):
        request = db.OnboardingRequestRecord(
            request_type="onboarding",
            employee_name=f"Sweep {index}",
            employee_email=f"sweep-{index}@example.test",
            department="IT",
            requester_id=7,
        )
        session.add(request)
        session.flush()
        session.add(db.ChecklistItemRecord(
            request_id=request.id, step="Gated", step_key="gated",
            queue="it", requires_approval=True, status="pending", action="none",
        ))
        session.flush()
        ids.append(scheduler.start_run(session, request.id, now=now).id)
    held = session.get(db.WorkflowRunRecord, ids[1])
    held.lease_owner_token = "another-scheduler"
    held.lease_expires_at = now + timedelta(minutes=5)
    session.commit()

    trigger = _create_trigger(session, key="sweep-due")
    trigger.schedule_kind = "interval"
    trigger.interval_seconds = 60
    trigger.last_fired_at = now - timedelta(minutes=2)
    session.commit()

    real_tick = scheduler.tick
    seen = []

    def once_per_run(session, run_id=None, **kwargs):
        assert run_id is not None and run_id not in seen
        seen.append(run_id)
        return real_tick(session, run_id=run_id, **kwargs)

    monkeypatch.setattr(scheduler, "tick", once_per_run)
    monkeypatch.setattr(scheduler, "SWEEP_PAGE_SIZE", 1)
    polls = []

    def fake_poll(*, now=None):
        polls.append(now)
        return 0

    monkeypatch.setattr(connectors, "poll_all_connectors", fake_poll)
    advanced = scheduler.tick_all(now=now)
    assert seen == ids
    assert [(run.id, run.status) for run in advanced] == [
        (ids[0], "running"), (ids[2], "running"),
    ]
    assert polls == [now]
    session.refresh(held)
    assert held.lease_owner_token == "another-scheduler"
    delivery = session.execute(select(db.TriggerDeliveryRecord)).scalar_one()
    assert delivery.trigger_key == "sweep-due"
    assert delivery.status == "queued"
    job = session.execute(select(db.WorkflowJobRecord)).scalar_one()
    assert job.job_type == jobs.JOB_TRIGGER_EXECUTE

def test_webhook_enqueue_failure_rolls_back_receipt(client, session, monkeypatch):
    source = _create_event_source(session)
    trigger = _create_trigger(session, source_key=source.key)
    payload = b'{"event_id":"atomic-receipt","data":{"name":"Synthetic"}}'
    timestamp = str(int(time.time()))
    signature = hmac.new(source.secret.encode(), timestamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    headers = {"X-FlowOps-Timestamp": timestamp, "X-FlowOps-Signature": "sha256=" + signature}
    path = f"/webhooks/triggers/{trigger.key}"

    real_enqueue = jobs.enqueue_job

    def fail_enqueue(*args, **kwargs):
        raise RuntimeError("synthetic enqueue failure")

    monkeypatch.setattr(jobs, "enqueue_job", fail_enqueue)
    with pytest.raises(RuntimeError, match="synthetic enqueue failure"):
        client.post(path, content=payload, headers=headers)
    session.expire_all()
    assert session.query(db.TriggerDeliveryRecord).count() == 0
    assert session.query(db.WorkflowJobRecord).count() == 0
    session.rollback()

    monkeypatch.setattr(jobs, "enqueue_job", real_enqueue)
    first = client.post(path, content=payload, headers=headers)
    replay = client.post(path, content=payload, headers=headers)
    assert first.status_code == replay.status_code == 200
    assert first.json()["status"] == "queued" and replay.json()["status"] == "replayed"
    assert first.json()["delivery_id"] == replay.json()["delivery_id"]
    assert session.query(db.TriggerDeliveryRecord).count() == 1
    assert session.query(db.WorkflowJobRecord).count() == 1


def test_scheduler_does_not_enqueue_existing_delivery(session, monkeypatch):
    source = _create_event_source(session)
    trigger = _create_trigger(session, source_key=source.key)
    stamp = db.utcnow()
    tick = triggers.ScheduledTick(trigger.key, "existing-receipt", stamp)
    triggers.record_delivery(session, trigger.key, tick.event_id, {}, status="succeeded")
    session.commit()
    monkeypatch.setattr(triggers, "tick_scheduler", lambda *a, **kw: [tick])
    scheduler.tick_all(now=stamp)
    assert session.query(db.TriggerDeliveryRecord).count() == 1
    assert session.query(db.WorkflowJobRecord).count() == 0

def test_duplicate_trigger_job_reuses_committed_request(session, monkeypatch):
    source = _create_event_source(session)
    definition = _create_definition(session)
    trigger = _create_trigger(session, source_key=source.key, definition_key=definition.key)
    body = {"data": {"name": "Synthetic", "email": "synthetic@example.test", "department": "IT"}}
    delivery = triggers.record_delivery(session, trigger.key, "legacy-duplicate", body, status="queued")
    payload = {"delivery_id": delivery.id, "trigger_key": trigger.key, "event_id": delivery.event_id, "event_payload": body}
    for _ in range(2):
        jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload=payload)
    session.commit()
    monkeypatch.setattr(worker, "ACTION_ADAPTER", None)
    for _ in range(2):
        assert worker.run_once().status == "succeeded"
    session.expire_all()
    assert session.query(db.OnboardingRequestRecord).count() == 1
    assert session.query(db.ExecutionLogRecord).filter_by(action="trigger.delivery.succeeded").count() == 1
    assert session.get(db.TriggerDeliveryRecord, delivery.id).status == "succeeded"

def test_trigger_receipt_failure_retry_cancel_and_replay(session, client):
    source = _create_event_source(session)
    definition = _create_definition(session)
    trigger = _create_trigger(session, source_key=source.key, definition_key=definition.key)
    original_mapping = trigger.mapping_json
    trigger.mapping_json = '{"employee_name":"$event.data.missing"}'
    body = {"data": {"name": "Synthetic", "email": "synthetic@example.test", "department": "IT"}}
    receipt = triggers.record_delivery(session, trigger.key, "recovery", body, status="queued")
    payload = {"delivery_id": receipt.id, "trigger_key": trigger.key, "event_id": receipt.event_id, "event_payload": body}
    job = jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload=payload, max_attempts=1)
    session.commit()
    rid, jid = receipt.id, job.id
    assert worker.run_once().status == "failed"
    session.expire_all()
    assert session.get(db.TriggerDeliveryRecord, rid).status == "failed"
    assert session.get(db.TriggerDeliveryRecord, rid).processed_at is not None
    assert 'flowops_trigger_receipts{status="failed"} 1\n' in client.get("/metrics").text
    trigger.mapping_json = original_mapping
    session.commit()
    assert client.post(f"/workflow-jobs/{jid}/retry").status_code == 200
    session.expire_all()
    assert session.get(db.TriggerDeliveryRecord, rid).status == "queued"
    assert session.get(db.TriggerDeliveryRecord, rid).processed_at is None
    assert worker.run_once().status == "succeeded"
    session.expire_all()
    assert session.get(db.TriggerDeliveryRecord, rid).status == "succeeded"
    assert session.get(db.TriggerDeliveryRecord, rid).error is None
    metrics = client.get("/metrics").text
    assert 'flowops_trigger_receipts{status="failed"} 0\n' in metrics
    assert 'flowops_trigger_receipts{status="succeeded"} 1\n' in metrics

    cancelled = triggers.record_delivery(session, trigger.key, "cancelled", body, status="queued")
    payload.update(delivery_id=cancelled.id, event_id=cancelled.event_id)
    first = jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload=payload)
    duplicate = jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload=payload)
    session.commit()
    cid, first_id, duplicate_id = cancelled.id, first.id, duplicate.id
    assert client.post(f"/workflow-jobs/{first_id}/cancel").status_code == 200
    session.expire_all()
    assert session.get(db.TriggerDeliveryRecord, cid).status == "skipped"
    assert worker.run_once().status == "failed"
    assert client.post(f"/workflow-jobs/{duplicate_id}/retry").status_code == 409
    session.expire_all()
    assert session.get(db.TriggerDeliveryRecord, cid).status == "skipped"
    assert session.query(db.OnboardingRequestRecord).count() == 1

@pytest.mark.parametrize("lost_ack", [False, True])
def test_signed_bridge_journey_preserves_tenant_and_human_approval(client, session, monkeypatch, lost_ack):
    import httpx

    from scripts import bridge_trigger as bridge
    from src.auth import Actor
    from src.deps import _actor_from_header

    monkeypatch.setenv("FLOWOPS_RATE_LIMIT_PER_MINUTE", "0")
    session.add(db.TenantRecord(key="bridge-test", name="Bridge sandbox", active=True))
    session.commit()
    source = _create_event_source(session)
    source.global_scope = False
    source.tenant_key = "bridge-test"
    definition = definitions.create_definition(
        session, key="bridge-test-definition", name="Bridge acceptance", request_type="onboarding",
        steps=[{"key": "approve", "step": "Review synthetic request", "queue": "it",
                "requires_approval": True, "action": "none", "depends_on": []}],
    )
    definitions.publish_version(session, definition.key, 1)
    session.commit()
    trigger = _create_trigger(session, key="bridge-new-hire", source_key=source.key, definition_key=definition.key)
    endpoint = f"http://testserver/webhooks/triggers/{trigger.key}"
    event = {"event_id": "bridge-e2e-001",
             "data": {"name": "Synthetic Hire", "email": "hire@example.test", "department": "IT"}}
    with pytest.raises(bridge.BridgeError) as rejected:
        bridge.submit(client, endpoint, "synthetic-incorrect", event)
    assert rejected.value.retryable is False
    assert session.query(db.TriggerDeliveryRecord).count() == 0

    if lost_ack:
        def lose_response(request):
            committed = client.post(endpoint, content=request.content, headers=dict(request.headers))
            assert committed.status_code == 200 and committed.json()["status"] == "queued"
            raise httpx.ReadTimeout("synthetic lost acknowledgment", request=request)

        with httpx.Client(transport=httpx.MockTransport(lose_response)) as transport:
            with pytest.raises(bridge.BridgeError) as uncertain:
                bridge.submit(transport, endpoint, source.secret, event)
        assert uncertain.value.retryable
        session.expire_all()
        first = {"delivery_id": session.query(db.TriggerDeliveryRecord).one().id}
    else:
        first = bridge.submit(client, endpoint, source.secret, event)
        assert first["status"] == "queued"
    replay = bridge.submit(client, endpoint, source.secret, event)
    assert replay["status"] == "replayed"
    assert first["delivery_id"] == replay["delivery_id"]
    assert session.query(db.WorkflowJobRecord).count() == 1

    executed = []

    class FakeAdapter:
        def execute(self, action, context):
            executed.append(context["tenant_key"])
            return ActionResult(action=action, detail="synthetic")

    monkeypatch.setattr(worker, "ACTION_ADAPTER", FakeAdapter())
    assert worker.run_once().status == "succeeded"
    session.expire_all()
    request = session.query(db.OnboardingRequestRecord).one()
    assert request.tenant_key == "bridge-test" and request.definition_version == 1
    item = session.query(db.ChecklistItemRecord).one()
    assert item.requires_approval and item.status == "pending"
    assert not executed
    assert session.query(db.WorkflowRunRecord).count() == 0
    rid, item_id = request.id, item.id

    original = api.app.dependency_overrides.get(_actor_from_header)
    try:
        api.app.dependency_overrides[_actor_from_header] = lambda: Actor(
            "foreign-operator", ("automation.operator",), source="bearer", tenant_key="other")
        assert client.post(f"/onboarding-requests/{rid}/run").status_code == 404
        api.app.dependency_overrides[_actor_from_header] = lambda: Actor(
            "bridge-operator", ("automation.operator",), source="bearer", tenant_key="bridge-test")
        started = client.post(f"/onboarding-requests/{rid}/run")
        assert started.status_code == 200, started.text
        assert started.json()["steps"] == []
        assert worker.run_once() is None
        approved = client.post(f"/onboarding-requests/{rid}/items/{item_id}/approve")
        assert approved.status_code == 200, approved.text
        assert worker.run_once().status == "succeeded"
        result = client.get(f"/onboarding-requests/{rid}/run")
        assert result.status_code == 200 and result.json()["status"] == "completed"
        assert executed == ["bridge-test"]
        again = bridge.submit(client, endpoint, source.secret, event)
        assert again["delivery_id"] == first["delivery_id"] and again["delivery_status"] == "succeeded"
        session.expire_all()
        assert session.query(db.OnboardingRequestRecord).count() == 1
        assert session.query(db.WorkflowRunRecord).count() == 1
    finally:
        if original is None:
            api.app.dependency_overrides.pop(_actor_from_header, None)
        else:
            api.app.dependency_overrides[_actor_from_header] = original


def test_distinct_signed_ticket_events_do_not_collide(client, session):
    source = _create_event_source(session)
    trigger = _create_trigger(session, key="t" * 80, source_key=source.key, target_type="ticket")
    trigger.mapping_json = '{"title":"$event.data.title","requester_id":1}'
    session.commit()
    from scripts.bridge_trigger import signed_headers

    endpoint = f"/webhooks/triggers/{trigger.key}"
    for event_id in ("common-prefix-first", "common-prefix-second", "common-prefix-first"):
        body = json.dumps({"event_id": event_id, "data": {"title": "Synthetic VPN outage"}}).encode()
        response = client.post(endpoint, content=body, headers=signed_headers(body, source.secret, int(time.time())))
        assert response.status_code == 200
    assert worker.run_once().status == "succeeded"
    assert worker.run_once().status == "succeeded"
    assert worker.run_once() is None
    session.expire_all()
    receipts = session.query(db.TriggerDeliveryRecord).all()
    assert len(receipts) == 2 and all(row.status == "succeeded" for row in receipts)
    ids = {row.request_id for row in receipts}
    assert len(ids) == 2 and all(len(ticket_id) == 64 for ticket_id in ids)
    tickets = session.query(db.TicketRecord).all()
    assert {row.ticket_id for row in tickets} == ids
    assert all(row.category == "network" and row.priority == "urgent" and row.queue == "it-network" for row in tickets)
    listed = client.get("/tickets")
    assert listed.status_code == 200 and {row["ticket_id"] for row in listed.json()} == ids

@pytest.mark.parametrize("requester,title", [(True, "Valid title"), (0, "Valid title"), (2147483648, "Valid title"),
                                              (1, " "), (1, "a" * 501), (1, None)])
def test_invalid_trigger_ticket_mapping_fails_without_retry(session, requester, title):
    source = _create_event_source(session)
    trigger = _create_trigger(session, source_key=source.key, target_type="ticket")
    trigger.mapping_json = json.dumps({"requester_id": "$event.data.requester", "title": "$event.data.title"})
    body = {"data": {"requester": requester, "title": title}}
    delivery = triggers.record_delivery(session, trigger.key, "invalid-ticket", body, status="queued")
    jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={
        "delivery_id": delivery.id, "trigger_key": trigger.key, "event_id": delivery.event_id, "event_payload": body,
    })
    session.commit()
    assert worker.run_once().status == "failed"
    session.expire_all()
    assert session.query(db.TriggerDeliveryRecord).one().status == "failed"
    assert session.query(db.TicketRecord).count() == 0
