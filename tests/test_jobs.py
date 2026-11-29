"""Tests for the durable workflow job queue and worker."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from src import api, db, jobs, worker
from src.actions import ActionResult

ONBOARDING = {
    "request_type": "onboarding",
    "employee_name": "Jane Doe",
    "employee_email": "jane@example.com",
    "department": "Sales",
    "requester_id": 3,
    "start_date": "2026-11-02",
}


class FakeAdapter:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def execute(self, action, context):
        self.calls.append((action, context))
        if self.error:
            raise RuntimeError(self.error)
        return ActionResult(action=action, detail="fake action completed")


@pytest.fixture
def client(tmp_path):
    db.use_database(f"sqlite:///{tmp_path}/jobs.db")
    db.Base.metadata.create_all(bind=db.engine)
    return TestClient(api.app)


def _create_onboarding_item(client):
    created = client.post("/onboarding-requests", json=ONBOARDING)
    assert created.status_code == 201
    body = created.json()
    item = next(item for item in body["checklist"] if not item["requires_approval"])
    return body["id"], item["id"]


@pytest.mark.parametrize("transition", ["takeover", "cancel"])
def test_job_claim_reload_cannot_adopt_new_owner(client, monkeypatch, transition):
    with db.SessionLocal() as seed:
        job = jobs.enqueue_job(seed, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={})
        seed.commit()
        job_id = job.id
    at = db.utcnow()
    with db.SessionLocal() as primary, db.SessionLocal() as other:
        commit = primary.commit
        replacement = []

        def commit_and_interleave():
            commit()
            if transition == "takeover":
                claimed = jobs.claim_job(other, "replacement", now=at + timedelta(seconds=2))
                assert claimed is not None
                replacement.append(claimed.lease_owner_token)
            else:
                current = other.get(db.WorkflowJobRecord, job_id)
                current.status = "cancelled"
                current.lease_owner_token = None
                current.lease_expires_at = None
                other.commit()

        monkeypatch.setattr(primary, "commit", commit_and_interleave)
        assert jobs.claim_job(primary, "original", lease_seconds=1, now=at) is None
    with db.SessionLocal() as check:
        current = check.get(db.WorkflowJobRecord, job_id)
        if transition == "takeover":
            assert current.status == "running" and current.attempts == 2
            assert current.lease_owner_token == replacement[0]
        else:
            assert current.status == "cancelled" and current.attempts == 1


def test_enqueue_and_worker_completes_onboarding_item(client, monkeypatch):
    request_id, item_id = _create_onboarding_item(client)
    adapter = FakeAdapter()
    monkeypatch.setattr(worker, "ACTION_ADAPTER", adapter)

    response = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs"
    )
    assert response.status_code == 202
    job = response.json()
    assert job["status"] == "queued"
    assert job["job_type"] == jobs.JOB_ONBOARDING_ITEM

    processed = worker.run_once(worker_id="test-worker")
    assert processed is not None
    assert processed.id == job["id"]
    assert processed.status == "succeeded"
    assert adapter.calls

    detail = client.get(f"/onboarding-requests/{request_id}").json()
    done = next(item for item in detail["checklist"] if item["id"] == item_id)
    assert done["status"] == "completed"
    stored = client.get(f"/workflow-jobs/{job['id']}").json()
    assert stored["status"] == "succeeded"
    assert stored["attempts"] == 1


def test_enqueue_is_idempotent_per_item(client):
    request_id, item_id = _create_onboarding_item(client)
    first = client.post(f"/onboarding-requests/{request_id}/items/{item_id}/jobs")
    second = client.post(f"/onboarding-requests/{request_id}/items/{item_id}/jobs")
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    assert len(client.get("/workflow-jobs").json()) == 1


def test_worker_finalizes_job_when_item_was_already_completed(client):
    request_id, item_id = _create_onboarding_item(client)
    session = db.SessionLocal()
    try:
        item = session.get(db.ChecklistItemRecord, item_id)
        item.status = "completed"
        job = jobs.enqueue_job(
            session,
            job_type=jobs.JOB_ONBOARDING_ITEM,
            payload={"request_id": request_id, "item_id": item_id, "action": "none"},
        )
        session.commit()
        job_id = job.id
    finally:
        session.close()

    processed = worker.run_once(worker_id="idempotent-worker")
    assert processed is not None
    assert processed.id == job_id
    assert processed.status == "succeeded"
    assert processed.result_json and "already_completed" in processed.result_json


def test_stale_worker_cannot_complete_after_takeover(client):
    request_id, item_id = _create_onboarding_item(client)
    job = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs"
    ).json()

    session = db.SessionLocal()
    try:
        claimed = jobs.claim_job(session, "worker-a", lease_seconds=1)
        assert claimed is not None and claimed.id == job["id"]
        token_a = claimed.lease_owner_token
        future = db.utcnow() + timedelta(minutes=5)
        taken = jobs.claim_job(session, "worker-b", now=future)
        assert taken is not None and taken.id == job["id"]
        token_b = taken.lease_owner_token
        assert token_b != token_a

        assert jobs.complete_job(session, job["id"], token_a) is False
        assert jobs.fail_job(session, job["id"], token_a, "late failure") is None
        assert jobs.complete_job(session, job["id"], token_b) is True
        session.commit()
    finally:
        session.close()


def test_worker_retries_then_dead_letters(client, monkeypatch):
    request_id, item_id = _create_onboarding_item(client)
    adapter = FakeAdapter(error="adapter exploded")
    monkeypatch.setattr(worker, "ACTION_ADAPTER", adapter)
    session = db.SessionLocal()
    try:
        job = jobs.enqueue_job(
            session,
            job_type=jobs.JOB_ONBOARDING_ITEM,
            payload={"request_id": request_id, "item_id": item_id, "action": "provision_hardware"},
            max_attempts=2,
        )
        session.commit()
        job_id = job.id
    finally:
        session.close()

    first = worker.run_once(worker_id="retry-worker")
    assert first is not None and first.status == "retry_scheduled"
    assert first.attempts == 1

    session = db.SessionLocal()
    try:
        row = session.get(db.WorkflowJobRecord, job_id)
        row.available_at = db.utcnow() - timedelta(seconds=1)
        session.commit()
    finally:
        session.close()

    second = worker.run_once(worker_id="retry-worker")
    assert second is not None and second.status == "failed"
    assert second.attempts == 2
    assert second.last_error == "adapter exploded"


def test_job_api_list_get_cancel_and_retry(client):
    request_id, item_id = _create_onboarding_item(client)
    created = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs"
    ).json()
    job_id = created["id"]

    assert client.get("/workflow-jobs").status_code == 200
    assert client.get(f"/workflow-jobs/{job_id}").json()["status"] == "queued"
    assert client.get("/workflow-jobs/999").status_code == 404

    cancelled = client.post(f"/workflow-jobs/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert client.post(f"/workflow-jobs/{job_id}/cancel").status_code == 409
    assert client.post(f"/workflow-jobs/{job_id}/retry").status_code == 409

    session = db.SessionLocal()
    try:
        row = session.get(db.WorkflowJobRecord, job_id)
        row.status = "failed"
        row.last_error = "boom"
        session.commit()
    finally:
        session.close()

    retried = client.post(f"/workflow-jobs/{job_id}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "queued"
    assert retried.json()["attempts"] == 0


def test_job_api_exposes_console_parity_fields(client):
    """Additive fields the React job detail renders (payload/result/lease)."""
    request_id, item_id = _create_onboarding_item(client)
    created = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs"
    ).json()
    job_id = created["id"]
    job = client.get(f"/workflow-jobs/{job_id}").json()
    assert job["payload"]["request_id"] == request_id
    assert job["payload"]["item_id"] == item_id
    assert job["result"] is None
    assert job["lease_owner_token"] is None
    assert job["lease_expires_at"] is None


def test_jobs_page_lists_queue(client):
    request_id, item_id = _create_onboarding_item(client)
    client.post(f"/onboarding-requests/{request_id}/items/{item_id}/jobs")
    page = client.get("/ui/workflow-jobs")
    assert page.status_code == 200
    assert "Workflow jobs" in page.text
    assert "request #" in page.text


class SlowAdapter:
    def __init__(self):
        self.contexts = []
        self.delay = 0.2

    def execute(self, action, context):
        import time
        self.contexts.append(context)
        time.sleep(self.delay)
        return ActionResult(action=action, detail="slow fake")


def test_worker_heartbeats_and_passes_idempotency_key(client, monkeypatch):
    request_id, item_id = _create_onboarding_item(client)
    adapter = SlowAdapter()
    monkeypatch.setattr(worker, "ACTION_ADAPTER", adapter)
    calls = []
    original_heartbeat = jobs.heartbeat_job

    def counting_heartbeat(*args, **kwargs):
        calls.append(1)
        return original_heartbeat(*args, **kwargs)

    monkeypatch.setattr(jobs, "heartbeat_job", counting_heartbeat)
    job = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs"
    ).json()
    processed = worker.run_once(
        worker_id="heartbeat-worker",
        lease_seconds=1,
        heartbeat_interval=0.05,
    )
    assert processed is not None and processed.status == "succeeded"
    assert calls, "heartbeat should fire during a slow action"
    assert adapter.contexts
    assert adapter.contexts[0]["idempotency_key"] == f"onboarding:{request_id}:{item_id}"
    assert adapter.contexts[0]["job_id"] == job["id"]


def test_heartbeat_rejects_a_lost_lease(client):
    request_id, item_id = _create_onboarding_item(client)
    client.post(f"/onboarding-requests/{request_id}/items/{item_id}/jobs")
    session = db.SessionLocal()
    try:
        claimed = jobs.claim_job(session, "owner-a", lease_seconds=1)
        assert claimed is not None
        assert jobs.heartbeat_job(
            session, claimed.id, "not-the-owner", lease_seconds=1
        ) is False
        assert jobs.heartbeat_job(
            session, claimed.id, claimed.lease_owner_token or "", lease_seconds=1
        ) is True
        session.commit()
    finally:
        session.close()


def test_worker_terminal_failure_triggers_notification_webhook(client, monkeypatch):
    from src.notify import DeliveryResult

    request_id, item_id = _create_onboarding_item(client)
    job = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs"
    ).json()

    class AlwaysFailingAdapter:
        def execute(self, action, context):
            raise RuntimeError("adapter critical failure")

    webhook_calls = []

    def fake_deliver(url, payload):
        webhook_calls.append((url, payload))
        return DeliveryResult(success=True, attempts=1, last_error=None)

    monkeypatch.setattr(worker, "ACTION_ADAPTER", AlwaysFailingAdapter())
    monkeypatch.setenv("FLOWOPS_ACTION_FAILURE_WEBHOOK_URL", "https://alert.example/worker-fail")
    monkeypatch.setattr("src.notify.deliver_webhook", fake_deliver)

    session = db.SessionLocal()
    try:
        row = session.get(db.WorkflowJobRecord, job["id"])
        row.max_attempts = 2
        session.commit()
    finally:
        session.close()

    # Exhaust retries (max_attempts=2)
    first = worker.run_once(worker_id="fail-worker-1")
    assert first is not None and first.status == "retry_scheduled"
    assert len(webhook_calls) == 0  # not terminal yet

    # Advance availability
    session = db.SessionLocal()
    try:
        row = session.get(db.WorkflowJobRecord, job["id"])
        row.available_at = db.utcnow() - timedelta(seconds=1)
        session.commit()
    finally:
        session.close()

    second = worker.run_once(worker_id="fail-worker-2")
    assert second is not None and second.status == "failed"
    assert len(webhook_calls) == 1
    url, payload = webhook_calls[0]
    assert url == "https://alert.example/worker-fail"
    assert payload["event"] == "workflow.job.failed"
    assert payload["job_id"] == job["id"]
    assert "critical failure" in payload["error"]

    logs = client.get("/execution-logs").json()
    assert any(log["action"] == "notification.action_failure" for log in logs)


def test_control_plane_propagates_correlation_and_exposes_history(client):
    request_id, item_id = _create_onboarding_item(client)
    response = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs",
        headers={"X-Correlation-ID": "control-plane-test"},
    )
    assert response.status_code == 202
    job_id = response.json()["id"]
    history = client.get(f"/workflow-jobs/{job_id}/history")
    assert history.status_code == 200
    assert history.json() == []
    metrics = client.get("/metrics").text
    assert "flowops_workflow_job_attempts_total" in metrics


def test_expired_lease_cannot_be_renewed_or_finalized(client):
    with db.SessionLocal() as session:
        row = jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={})
        session.commit()
        at = db.utcnow()
        claimed = jobs.claim_job(session, "expired-owner", now=at, lease_seconds=1)
        assert claimed is not None and claimed.id == row.id
        token = claimed.lease_owner_token
        expired = at + timedelta(seconds=1)
        assert not jobs.heartbeat_job(session, row.id, token, now=expired)
        assert not jobs.complete_job(session, row.id, token, now=expired)
        assert jobs.fail_job(session, row.id, token, "late failure", now=expired) is None
        session.commit()
        replacement = jobs.claim_job(session, "replacement", now=expired)
        assert replacement is not None and replacement.lease_owner_token != token
        assert jobs.complete_job(session, row.id, replacement.lease_owner_token, now=expired)
        session.commit()


def test_worker_does_not_adopt_replacement_claim_after_rollback(client, monkeypatch):
    with db.SessionLocal() as session:
        row = jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={})
        session.commit()
        job_id = row.id
        claimed = jobs.claim_job(session, "old-owner", lease_seconds=1)
        assert claimed is not None

        def takeover_then_fail(active_session, *_):
            active_session.rollback()
            with db.SessionLocal() as replacement:
                newer = jobs.claim_job(replacement, "new-owner", now=db.utcnow() + timedelta(seconds=2))
                assert newer is not None and newer.id == job_id
            raise RuntimeError("old claim failed")

        monkeypatch.setattr(worker, "_complete_trigger_job", takeover_then_fail)
        assert worker._execute_job(session, claimed) == "fenced"
        session.expire_all()
        current = session.get(db.WorkflowJobRecord, job_id)
        assert current.status == "running"
        assert current.attempts == 2
        assert current.last_error is None


def test_exhausted_abandoned_claim_is_terminalized_without_another_attempt(client):
    with db.SessionLocal() as session:
        row = jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={}, max_attempts=1)
        session.commit()
        job_id = row.id
        at = db.utcnow()
        claimed = jobs.claim_job(session, "abandoned", now=at, lease_seconds=1)
        assert claimed is not None
        expired = at + timedelta(seconds=2)
        assert jobs.claim_job(session, "too-late", now=expired) is None
        terminal = jobs.reap_exhausted_job(session, now=expired)
        assert terminal is not None and terminal.id == job_id
        assert terminal.attempts == 1 and terminal.status == "failed"
        assert terminal.lease_owner_token is None
        session.commit()
        assert jobs.reap_exhausted_job(session, now=expired) is None


def test_worker_recovers_exhausted_lease_without_calling_adapter(client, monkeypatch):
    request_id, item_id = _create_onboarding_item(client)
    adapter = FakeAdapter()
    monkeypatch.setattr(worker, "ACTION_ADAPTER", adapter)
    with db.SessionLocal() as session:
        jobs.enqueue_job(session, job_type=jobs.JOB_ONBOARDING_ITEM,
            payload={"request_id": request_id, "item_id": item_id}, max_attempts=1)
        session.commit()
        claimed = jobs.claim_job(session, "abandoned", lease_seconds=1)
        assert claimed is not None
        claimed.lease_expires_at = db.utcnow() - timedelta(seconds=1)
        session.commit()
    recovered = worker.run_once()
    assert recovered is not None and recovered.status == "failed"
    assert recovered.attempts == 1 and adapter.calls == []
    item = next(row for row in client.get(f"/onboarding-requests/{request_id}").json()["checklist"] if row["id"] == item_id)
    assert item["status"] == "failed"

@pytest.mark.parametrize("raw", ["[]", "{", '{"value":1e999}', '{"deep":' + "[" * 140 + "0" + "]" * 140 + "}"])
def test_invalid_stored_job_payload_is_terminal_and_next_job_runs(client, monkeypatch, raw):
    from src import worker

    adapter = type("NeverAdapter", (), {"execute": lambda *a, **kw: pytest.fail("invalid payload executed")})()
    monkeypatch.setattr(worker, "ACTION_ADAPTER", adapter)
    with db.SessionLocal() as session:
        job = jobs.enqueue_job(session, job_type=jobs.JOB_ONBOARDING_ITEM, payload={})
        job.payload_json = raw
        following = jobs.enqueue_job(session, job_type="synthetic-unsupported", payload={})
        ids = job.id, following.id
        session.commit()

    failed = worker.run_once()
    assert failed is not None and failed.id == ids[0]
    assert failed.status == "failed" and failed.attempts == 1
    assert failed.last_error == "Invalid job payload."
    assert failed.lease_owner_token is None
    processed = worker.run_once()
    assert processed is not None and processed.id == ids[1]
    assert processed.last_error == "Unsupported job type: synthetic-unsupported"
    with db.SessionLocal() as session:
        assert session.query(db.ExecutionLogRecord).filter_by(action="workflow.job.invalid_payload").count() == 1


@pytest.mark.parametrize("raw", ["[]", '{"item_id":[],"request_id":1}', '{"run_id":"bad","step_run_id":2}',
                                '{"deep":' + "[" * 140 + "0" + "]" * 140 + "}"])
def test_exhausted_corrupt_job_is_reaped_without_rollback_loop(client, raw):
    from src import worker

    with db.SessionLocal() as session:
        job = jobs.enqueue_job(session, job_type=jobs.JOB_ONBOARDING_ITEM, payload={}, max_attempts=1)
        job.payload_json = raw
        job_id = job.id
        session.commit()
        claimed = jobs.claim_job(session, "abandoned", lease_seconds=1)
        assert claimed is not None
        claimed.lease_expires_at = db.utcnow() - timedelta(seconds=1)
        session.commit()
    reaped = worker.run_once()
    assert reaped is not None and reaped.id == job_id and reaped.status == "failed"
    assert reaped.attempts == 1 and reaped.lease_owner_token is None
    assert worker.run_once() is None
    with db.SessionLocal() as session:
        assert session.query(db.ExecutionLogRecord).filter_by(action="workflow.job.exhausted").count() == 1

@pytest.mark.parametrize("raw", ["[]", "{", '{"value":1e999}', '{"deep":' + "[" * 140 + "0" + "]" * 140 + "}"])
def test_operator_job_views_remain_available_for_corrupt_records(client, raw):
    with db.SessionLocal() as session:
        broken = jobs.enqueue_job(session, job_type=jobs.JOB_ONBOARDING_ITEM, payload={})
        broken.payload_json = raw
        broken.result_json = raw
        broken.status = "failed"
        broken.last_error = "Stored payload requires reconciliation"
        healthy = jobs.enqueue_job(session, job_type=jobs.JOB_ONBOARDING_ITEM, payload={"item_id": 1})
        healthy.result_json = '{"completed":true}'
        ids = broken.id, healthy.id
        session.commit()
    listing = client.get("/workflow-jobs")
    assert listing.status_code == 200, listing.text
    records = {entry["id"]: entry for entry in listing.json()}
    assert records[ids[0]]["payload"] is None and records[ids[0]]["result"] is None
    assert records[ids[1]]["payload"] == {"item_id": 1}
    assert records[ids[1]]["result"] == {"completed": True}
    detail = client.get(f"/workflow-jobs/{ids[0]}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "failed"
    assert detail.json()["last_error"] == "Stored payload requires reconciliation"
