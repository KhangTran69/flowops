"""PostgreSQL coverage for orchestrator run leases and claims."""

import os
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from src import api, db, scheduler

POSTGRES_URL = os.environ.get("FLOWOPS_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="FLOWOPS_TEST_POSTGRES_URL is not set"
)


@pytest.fixture
def client():
    db.use_database(POSTGRES_URL)
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    try:
        yield TestClient(api.app)
    finally:
        db.Base.metadata.drop_all(bind=db.engine)


def test_postgres_run_claim_and_stale_takeover(client):
    created = client.post(
        "/onboarding-requests",
        json={
            "request_type": "onboarding",
            "employee_name": "Dana",
            "employee_email": "dana@example.com",
            "department": "Eng",
            "requester_id": 1,
            "template": "onboarding-dag",
        },
    )
    assert created.status_code == 201
    request_id = created.json()["id"]
    run = client.post(f"/onboarding-requests/{request_id}/run").json()
    assert run["status"] == "running"

    first_session = db.SessionLocal()
    second_session = db.SessionLocal()
    try:
        first = scheduler.claim_run(first_session, run_id=run["id"], worker_id="pg-a")
        first_session.commit()
        second = scheduler.claim_run(second_session, run_id=run["id"], worker_id="pg-b")
        assert first is not None
        assert second is None
        first_session.rollback()
        record = first_session.get(db.WorkflowRunRecord, run["id"])
        record.lease_owner_token = "stale"
        record.lease_expires_at = db.utcnow() - timedelta(seconds=120)
        first_session.commit()
        takeover = scheduler.claim_run(
            first_session, run_id=run["id"], worker_id="pg-c"
        )
        assert takeover is not None
        assert takeover.lease_owner_token.startswith("pg-c:")
    finally:
        first_session.close()
        second_session.close()


def test_concurrent_start_and_control_replay(client):
    from concurrent.futures import ThreadPoolExecutor
    created = client.post("/onboarding-requests", json={
        "request_type": "onboarding", "employee_name": "Concurrent",
        "employee_email": "concurrent@example.test", "department": "IT",
        "requester_id": 7, "template": "onboarding-dag",
    })
    assert created.status_code == 201, created.text
    start_path = f"/onboarding-requests/{created.json()['id']}/run"
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.post(start_path), range(2)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    assert results[0].json()["id"] == results[1].json()["id"]
    run_id = results[0].json()["id"]
    path = f"/workflow-runs/{run_id}"
    headers = {"Idempotency-Key": "concurrent-pause"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        pauses = list(pool.map(lambda _: client.post(path + "/pause", headers=headers), range(2)))
    assert any(r.status_code == 200 for r in pauses)
    assert all(r.status_code in (200, 409) for r in pauses)
    resumed = client.post(path + "/resume", headers={"Idempotency-Key": "resume"})
    assert resumed.status_code == 200 and resumed.json()["status"] == "running"
    replay = client.post(path + "/pause", headers=headers)
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json()["status"] == "paused"
    assert client.get(path).json()["status"] == "running"
    assert client.post(path + "/cancel", headers=headers).status_code == 409
    assert client.post(path + "/cancel", headers={"Idempotency-Key": "cancel"}).json()["status"] == "cancelled"
    assert client.post(path + "/resume").status_code == 409
    session = db.SessionLocal()
    try:
        assert session.query(db.WorkflowRunRecord).count() == 1
        assert session.query(db.ExecutionLogRecord).filter_by(action="workflow.run.paused").count() == 1
    finally:
        session.close()

def test_scheduler_pass_visits_waiting_runs_once_and_reaches_other_sources(client, monkeypatch):
    from src.services import connectors

    def create_run():
        response = client.post("/onboarding-requests", json={
            "request_type": "onboarding", "employee_name": "Scheduler fixture",
            "employee_email": "scheduler@example.test", "department": "IT",
            "requester_id": 7, "template": "onboarding-dag",
        })
        assert response.status_code == 201
        return client.post(f"/onboarding-requests/{response.json()['id']}/run").json()["id"]

    ids = [create_run(), create_run()]
    calls = []
    real_tick = scheduler.tick

    def bounded_tick(session, run_id=None, **kwargs):
        calls.append(run_id)
        assert len(calls) <= len(ids), "scheduler repeatedly claimed a waiting run"
        return real_tick(session, run_id, **kwargs)

    polls = []
    trigger_calls = []
    monkeypatch.setattr(scheduler, "tick", bounded_tick)
    monkeypatch.setattr(scheduler.triggers, "tick_scheduler", lambda *a, **kw: trigger_calls.append(True) or [])
    monkeypatch.setattr(connectors, "poll_all_connectors", lambda **kw: polls.append(True) or 0)
    for _ in range(2):
        calls.clear()
        assert [run.id for run in scheduler.tick_all()] == ids
        assert calls == ids
    assert polls == trigger_calls == [True, True]
    with db.SessionLocal() as session:
        assert session.query(db.WorkflowJobRecord).count() == 2


def test_postgres_scheduler_skips_locked_run_and_visits_peer(client, monkeypatch):
    from sqlalchemy import text

    from src.services import connectors

    ids = []
    for _ in range(2):
        response = client.post("/onboarding-requests", json={
            "request_type": "onboarding", "employee_name": "Locked fixture",
            "employee_email": "locked@example.test", "department": "IT",
            "requester_id": 7, "template": "onboarding-dag",
        })
        assert response.status_code == 201
        ids.append(client.post(f"/onboarding-requests/{response.json()['id']}/run").json()["id"])
    monkeypatch.setattr(scheduler.triggers, "tick_scheduler", lambda *a, **kw: [])
    monkeypatch.setattr(connectors, "poll_all_connectors", lambda **kw: 0)
    with db.SessionLocal() as owner:
        assert scheduler.claim_run(owner, run_id=ids[0]) is not None
        # A separate session owns the first row throughout the sweep.
        with db.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        assert [row.id for row in scheduler.tick_all()] == [ids[1]]
        owner.rollback()
    assert [row.id for row in scheduler.tick_all()] == ids

@pytest.mark.parametrize("scenario", ["malformed", "mismatched", "abandoned"])
def test_scheduled_corrupt_job_recovers_its_own_ledger(client, monkeypatch, scenario):
    from src import jobs, worker

    def create_run():
        created = client.post("/onboarding-requests", json={
            "request_type": "onboarding", "employee_name": "Recovery fixture",
            "employee_email": "recover@example.test", "department": "IT",
            "requester_id": 7, "template": "onboarding-dag",
        })
        assert created.status_code == 201
        return client.post(f"/onboarding-requests/{created.json()['id']}/run").json()

    first, peer = create_run(), create_run()
    with db.SessionLocal() as session:
        step = session.query(db.WorkflowStepRunRecord).filter_by(run_id=first["id"]).one()
        other_step = session.query(db.WorkflowStepRunRecord).filter_by(run_id=peer["id"]).one()
        job = session.get(db.WorkflowJobRecord, step.job_id)
        other = session.get(db.WorkflowJobRecord, other_step.job_id)
        job_id, step_id, item_id, peer_job_id = job.id, step.id, step.checklist_item_id, other.id
        job.payload_json = other.payload_json if scenario == "mismatched" else "[]"
        if scenario == "abandoned":
            job.max_attempts = 1
        session.commit()
        if scenario == "abandoned":
            claimed = jobs.claim_job(session, lease_seconds=1)
            assert claimed is not None and claimed.id == job_id
            claimed.lease_expires_at = db.utcnow() - timedelta(seconds=1)
            session.commit()

    class NeverAdapter:
        def execute(self, *args, **kwargs):
            pytest.fail("corrupt scheduled job dispatched an action")

    monkeypatch.setattr(worker, "ACTION_ADAPTER", NeverAdapter())
    processed = worker.run_once()
    assert processed is not None and processed.id == job_id and processed.status == "failed"
    with db.SessionLocal() as session:
        assert session.get(db.WorkflowStepRunRecord, step_id).status == "failed"
        assert session.get(db.ChecklistItemRecord, item_id).status == "failed"
        assert session.get(db.WorkflowRunRecord, first["id"]).status == "failed"
        assert session.get(db.WorkflowJobRecord, peer_job_id).status == "queued"
        assert session.get(db.WorkflowRunRecord, peer["id"]).status == "running"
        assert session.query(db.WorkflowEventRecord).filter_by(
            run_id=first["id"], event_type="workflow.step.failed"
        ).count() == 1

@pytest.mark.parametrize("scenario", ["malformed", "nested", "predicate", "cycle", "duplicate"])
def test_corrupt_persisted_graph_blocks_dispatch_and_scheduler_recovers(client, monkeypatch, scenario):
    from src import worker

    created = client.post("/onboarding-requests", json={
        "request_type": "onboarding", "employee_name": "Graph fixture",
        "employee_email": "graph@example.test", "department": "IT",
        "requester_id": 7, "template": "onboarding-dag",
    })
    assert created.status_code == 201
    request_id = created.json()["id"]
    run = client.post(f"/onboarding-requests/{request_id}/run").json()
    with db.SessionLocal() as session:
        items = session.query(db.ChecklistItemRecord).filter_by(request_id=request_id).order_by(db.ChecklistItemRecord.id).all()
        step = session.query(db.WorkflowStepRunRecord).filter_by(run_id=run["id"]).one()
        item = session.get(db.ChecklistItemRecord, step.checklist_item_id)
        if scenario == "malformed":
            item.depends_on_json = "{"
        elif scenario == "nested":
            item.depends_on_json = "[" * 1200 + "]" * 1200
        elif scenario == "predicate":
            item.when_json = '{"bad": true}'
        elif scenario == "cycle":
            item.depends_on_json = '["' + item.step_key + '"]'
        else:
            items[-1].step_key = items[0].step_key
        session.commit()
        job_id = step.job_id

    class NeverAdapter:
        def execute(self, *args, **kwargs):
            pytest.fail("corrupt graph dispatched an action")

    monkeypatch.setattr(worker, "ACTION_ADAPTER", NeverAdapter())
    processed = worker.run_once()
    assert processed is not None and processed.id == job_id and processed.status == "failed"
    with db.SessionLocal() as session:
        stored = session.get(db.WorkflowRunRecord, run["id"])
        assert stored.status == "failed"
        assert stored.error
        assert session.query(db.WorkflowJobRecord).count() == 1

@pytest.mark.parametrize("scenario", ["shared", "orphan", "terminal"])
def test_inconsistent_active_ledger_is_quarantined_without_guessing_owner(client, monkeypatch, scenario):
    from src import worker
    from src.services import connectors

    def create_run():
        created = client.post("/onboarding-requests", json={
            "request_type": "onboarding", "employee_name": "Ledger fixture",
            "employee_email": "ledger@example.test", "department": "IT",
            "requester_id": 7, "template": "onboarding-dag",
        })
        assert created.status_code == 201
        return client.post(f"/onboarding-requests/{created.json()['id']}/run").json()["id"]

    first, peer = create_run(), create_run()
    with db.SessionLocal() as session:
        step = session.query(db.WorkflowStepRunRecord).filter_by(run_id=first).one()
        other = session.query(db.WorkflowStepRunRecord).filter_by(run_id=peer).one()
        job = session.get(db.WorkflowJobRecord, step.job_id)
        original_job_id = job.id
        if scenario == "shared":
            other.job_id = job.id
        elif scenario == "orphan":
            step.job_id = None
        else:
            job.status = "failed"
        session.commit()

    class NeverAdapter:
        def execute(self, *args, **kwargs):
            pytest.fail("ambiguous ledger dispatched an action")

    monkeypatch.setattr(worker, "ACTION_ADAPTER", NeverAdapter())
    monkeypatch.setattr(scheduler.triggers, "tick_scheduler", lambda *a, **kw: [])
    monkeypatch.setattr(connectors, "poll_all_connectors", lambda **kw: 0)
    if scenario == "shared":
        failed = worker.run_once()
        assert failed is not None and failed.id == original_job_id and failed.status == "failed"
    scheduler.tick_all()
    with db.SessionLocal() as session:
        assert session.get(db.WorkflowRunRecord, first).status == "failed"
        assert session.get(db.WorkflowRunRecord, peer).status == ("failed" if scenario == "shared" else "running")
        assert session.query(db.WorkflowJobRecord).count() == 2
        assert session.query(db.WorkflowStepRunRecord).filter_by(run_id=first).one().status == "scheduled"
        assert session.query(db.WorkflowEventRecord).filter_by(run_id=first, event_type="workflow.run.failed").count() == 1
        if scenario == "shared":
            assert session.query(db.ExecutionLogRecord).filter_by(action="workflow.job.ambiguous_ledger").count() == 1

def test_scheduler_paged_sweep_bounds_scan_and_defers_new_runs(client, monkeypatch):
    from src.services import connectors

    db._ensure_tables()
    def seed(count):
        ids = []
        with db.SessionLocal() as session:
            for index in range(count):
                request = db.OnboardingRequestRecord(
                    request_type="onboarding", employee_name="Sweep fixture",
                    employee_email=f"sweep{index}@example.test", department="IT", requester_id=7,
                )
                session.add(request)
                session.flush()
                session.add(db.ChecklistItemRecord(
                    request_id=request.id, step="Approval", step_key="approval",
                    queue="IT", requires_approval=True, status="pending",
                ))
                run = db.WorkflowRunRecord(request_id=request.id)
                session.add(run)
                session.flush()
                ids.append(run.id)
            session.commit()
        return ids

    original = seed(33)
    monkeypatch.setattr(scheduler, "RUN_SWEEP_PAGE_SIZE", 7)
    real_tick = scheduler.tick
    visited = []
    added = []

    def record_tick(session, run_id=None, **kwargs):
        visited.append(run_id)
        if not added:
            added.extend(seed(1))
        return real_tick(session, run_id, **kwargs)

    monkeypatch.setattr(scheduler, "tick", record_tick)
    polls = []
    monkeypatch.setattr(scheduler.triggers, "tick_scheduler", lambda *a, **kw: [])
    monkeypatch.setattr(connectors, "poll_all_connectors", lambda **kw: polls.append(True) or 0)
    assert scheduler.tick_all(collect_results=False) == []
    assert visited == original
    visited.clear()
    assert [row.id for row in scheduler.tick_all()] == original + added
    assert visited == original + added and polls == [True, True]
    with db.SessionLocal() as session:
        assert session.query(db.WorkflowJobRecord).count() == 0
