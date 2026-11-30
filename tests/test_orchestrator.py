"""Offline tests for the v1.2 DB-backed DAG orchestrator."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src import api, db, scheduler, worker


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "false")
    monkeypatch.setenv("FLOWOPS_UI_AUTH_REQUIRED", "false")
    monkeypatch.setenv("FLOWOPS_RATE_LIMIT_PER_MINUTE", "0")
    monkeypatch.setenv("FLOWOPS_DAG_MAX_PARALLEL", "4")
    db.use_database(f"sqlite:///{tmp_path}/orchestrator.db")
    with TestClient(api.app) as test_client:
        yield test_client


def _create(client, template="onboarding-dag"):
    response = client.post(
        "/onboarding-requests",
        json={
            "request_type": "onboarding",
            "employee_name": "Dana Engineer",
            "employee_email": "dana@example.com",
            "department": "Engineering",
            "requester_id": 7,
            "template": template,
        },
    )
    assert response.status_code == 201
    body = response.json()
    return body["id"], {item["step_key"]: item for item in body["checklist"]}


def _start(client, request_id):
    response = client.post(f"/onboarding-requests/{request_id}/run")
    assert response.status_code == 200
    return response.json()


def test_start_schedules_only_ready_non_gated_steps(client):
    request_id, items = _create(client)
    run = _start(client, request_id)
    assert run["status"] == "running"
    assert [step["checklist_item_id"] for step in run["steps"]] == [
        items["provision_laptop"]["id"]
    ]
    jobs = client.get("/workflow-jobs").json()
    assert len(jobs) == 1
    assert jobs[0]["status"] == "queued"


def test_approval_schedules_gated_step_exactly_once(client):
    request_id, items = _create(client)
    run = _start(client, request_id)
    create_id = items["create_user_account"]["id"]
    client.post(f"/onboarding-requests/{request_id}/items/{create_id}/approve")
    jobs_after_approval = client.get("/workflow-jobs").json()
    assert len(jobs_after_approval) == 2

    session = db.SessionLocal()
    try:
        scheduler.tick(session, run["id"])
        scheduler.tick(session, run["id"])
    finally:
        session.close()
    assert len(client.get("/workflow-jobs").json()) == 2


def test_worker_advances_run_and_unblocks_dependent_steps(client):
    request_id, items = _create(client)
    _start(client, request_id)
    assert worker.run_once().status == "succeeded"

    client.post(
        f"/onboarding-requests/{request_id}/items/"
        f"{items['create_user_account']['id']}/approve"
    )
    assert worker.run_once().status == "succeeded"
    run = client.get(f"/onboarding-requests/{request_id}/run").json()
    statuses = {row["checklist_item_id"]: row["status"] for row in run["steps"]}
    assert statuses[items["create_user_account"]["id"]] == "succeeded"
    # Mailbox has no approval gate and becomes ready; licences remain gated.
    assert items["configure_mailbox"]["id"] in statuses
    assert items["grant_licenses"]["id"] not in statuses


def test_pause_blocks_scheduling_and_resume_continues(client):
    request_id, items = _create(client)
    run = _start(client, request_id)
    paused = client.post(f"/workflow-runs/{run['id']}/pause").json()
    assert paused["status"] == "paused"
    client.post(
        f"/onboarding-requests/{request_id}/items/"
        f"{items['create_user_account']['id']}/approve"
    )
    assert len(client.get("/workflow-jobs").json()) == 1

    resumed = client.post(f"/workflow-runs/{run['id']}/resume").json()
    assert resumed["status"] == "running"
    assert len(client.get("/workflow-jobs").json()) == 2


def test_cancel_cancels_queued_jobs_and_prevents_scheduling(client):
    request_id, items = _create(client)
    run = _start(client, request_id)
    cancelled = client.post(f"/workflow-runs/{run['id']}/cancel").json()
    assert cancelled["status"] == "cancelled"
    jobs = client.get("/workflow-jobs").json()
    assert all(job["status"] == "cancelled" for job in jobs)

    client.post(
        f"/onboarding-requests/{request_id}/items/"
        f"{items['create_user_account']['id']}/approve"
    )
    assert len(client.get("/workflow-jobs").json()) == 1


def test_terminal_failure_cascades_and_fails_run(client, monkeypatch):
    request_id, items = _create(client)
    _start(client, request_id)

    class BrokenAdapter:
        def execute(self, action, context):
            raise RuntimeError("adapter exploded")

    monkeypatch.setattr(worker, "ACTION_ADAPTER", BrokenAdapter())
    session = db.SessionLocal()
    try:
        job = session.execute(
            select(db.WorkflowJobRecord).where(db.WorkflowJobRecord.status == "queued")
        ).scalar_one()
        item = session.get(db.ChecklistItemRecord, job.payload_json and items["provision_laptop"]["id"])
        item.status = "failed"
        session.commit()
        scheduler.advance_from_job(session, job, success=False, error="adapter exploded")
        session.commit()
    finally:
        session.close()
    updated = client.get(f"/onboarding-requests/{request_id}/run").json()
    assert updated["status"] == "failed"


def test_claim_is_exclusive_and_stale_lease_can_be_taken_over(client):
    request_id, _ = _create(client)
    run = _start(client, request_id)
    session = db.SessionLocal()
    try:
        first = scheduler.claim_run(
            session, run_id=run["id"], worker_id="scheduler-a"
        )
        second = scheduler.claim_run(
            session, run_id=run["id"], worker_id="scheduler-b"
        )
        assert first is not None
        assert second is None
        session.rollback()
        record = session.get(db.WorkflowRunRecord, run["id"])
        record.lease_owner_token = "stale-owner"
        record.lease_expires_at = db.utcnow() - timedelta(seconds=120)
        session.commit()
        takeover = scheduler.claim_run(
            session,
            run_id=run["id"],
            worker_id="scheduler-c",
            now=db.utcnow(),
        )
        assert takeover is not None
        assert takeover.lease_owner_token.startswith("scheduler-c:")
    finally:
        session.close()


def test_flat_template_remains_compatible(client):
    request_id, items = _create(client, template=None)
    run = _start(client, request_id)
    # Non-gated flat steps are scheduled; gated steps wait for approval.
    scheduled = {step["checklist_item_id"] for step in run["steps"]}
    assert items["provision_laptop"]["id"] in scheduled
    assert items["create_user_account"]["id"] not in scheduled


def test_workflow_runs_ui_and_metrics(client):
    request_id, _ = _create(client)
    _start(client, request_id)
    page = client.get("/ui/workflow-runs")
    assert page.status_code == 200
    assert "Workflow runs" in page.text
    detail = client.get(f"/ui/onboarding-requests/{request_id}")
    assert "Workflow run" in detail.text
    metrics = client.get("/metrics").text
    assert "flowops_dag_runs" in metrics
    assert "flowops_dag_steps" in metrics
    assert "flowops_dag_scheduler_ticks_total" in metrics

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
