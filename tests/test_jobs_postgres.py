"""PostgreSQL coverage for durable workflow job leases and fencing."""

import os
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from src import api, db, jobs

POSTGRES_URL = os.environ.get("FLOWOPS_TEST_POSTGRES_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="FLOWOPS_TEST_POSTGRES_URL is not set"
)

ONBOARDING = {
    "request_type": "onboarding",
    "employee_name": "Jane Doe",
    "employee_email": "jane@example.com",
    "department": "Sales",
    "requester_id": 3,
    "start_date": "2026-11-02",
}


@pytest.fixture
def client():
    db.use_database(POSTGRES_URL)
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    try:
        yield TestClient(api.app)
    finally:
        db.Base.metadata.drop_all(bind=db.engine)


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


def test_postgres_claim_takeover_and_completion_fence(client):
    session = db.SessionLocal()
    try:
        job = jobs.enqueue_job(
            session,
            job_type=jobs.JOB_ONBOARDING_ITEM,
            payload={"request_id": 1, "item_id": 1, "action": "provision_hardware"},
            max_attempts=3,
        )
        session.commit()
        job_id = job.id

        first = jobs.claim_job(session, "worker-a", lease_seconds=1)
        assert first is not None and first.id == job_id
        stale_token = first.lease_owner_token
        future = db.utcnow() + timedelta(minutes=5)

        second = jobs.claim_job(session, "worker-b", now=future)
        assert second is not None and second.id == job_id
        current_token = second.lease_owner_token
        assert current_token != stale_token

        assert jobs.complete_job(session, job_id, stale_token) is False
        assert jobs.fail_job(session, job_id, stale_token, "late") is None
        assert jobs.complete_job(session, job_id, current_token) is True
        session.commit()
        session.expire_all()
        row = session.get(db.WorkflowJobRecord, job_id)
        assert row.status == "succeeded"
        assert row.attempts == 2
    finally:
        session.close()


def test_postgres_enqueue_and_cancel_via_api(client):
    created = client.post("/onboarding-requests", json=ONBOARDING)
    assert created.status_code == 201
    request_id = created.json()["id"]
    item_id = next(
        item["id"] for item in created.json()["checklist"] if not item["requires_approval"]
    )
    queued = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs"
    )
    assert queued.status_code == 202
    job_id = queued.json()["id"]
    assert client.get(f"/workflow-jobs/{job_id}").json()["status"] == "queued"
    cancelled = client.post(f"/workflow-jobs/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"


def test_postgres_expired_lease_cannot_be_renewed_or_finalized(client):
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


def test_postgres_exhausted_abandoned_claim_is_terminalized_without_another_attempt(client):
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

def test_postgres_claim_does_not_lock_unrelated_due_jobs(client, monkeypatch):
    # Interleave two real database sessions immediately after the first claim
    # query, before its owner updates or commits. No thread scheduling or sleep.
    with db.SessionLocal() as seed:
        ids = [jobs.enqueue_job(seed, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={}).id for _ in range(2)]
        seed.commit()
    at = db.utcnow() + timedelta(seconds=1)
    with db.SessionLocal() as primary, db.SessionLocal() as competitor:
        execute = primary.execute
        competing = []

        def execute_with_competitor(*args, **kwargs):
            result = execute(*args, **kwargs)
            if not competing:
                other = jobs.claim_job(competitor, "worker-b", now=at)
                assert other is not None, "claim locked a job it would not own"
                competing.append(other)
            return result

        monkeypatch.setattr(primary, "execute", execute_with_competitor)
        first = jobs.claim_job(primary, "worker-a", now=at)
        assert first is not None and first.id == ids[0]
        assert len(competing) == 1 and competing[0].id == ids[1]
        second = competing[0]
        assert first.attempts == second.attempts == 1
        assert first.lease_owner_token != second.lease_owner_token
        assert jobs.complete_job(primary, first.id, first.lease_owner_token, now=at)
        primary.commit()
        assert jobs.complete_job(competitor, second.id, second.lease_owner_token, now=at)
        competitor.commit()
    with db.SessionLocal() as check:
        for job_id in ids:
            row = check.get(db.WorkflowJobRecord, job_id)
            assert row.status == "succeeded" and row.attempts == 1
        assert jobs.claim_job(check, "worker-c", now=at) is None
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


def _database_now(session):
    return session.execute(select(func.clock_timestamp())).scalar_one()


@pytest.mark.parametrize("skew_hours", [-6, 6])
def test_postgres_job_lease_ignores_worker_clock_skew(client, monkeypatch, skew_hours):
    with db.SessionLocal() as session, db.SessionLocal() as other:
        actual = _database_now(session)
        monkeypatch.setattr(db, "utcnow", lambda: actual + timedelta(hours=skew_hours))
        job = jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={}, max_attempts=2)
        job_id = job.id
        assert actual <= job.available_at <= _database_now(session)
        session.commit()

        before = _database_now(session)
        first = jobs.claim_job(session, "first", lease_seconds=60)
        assert first is not None and first.id == job_id
        token = first.lease_owner_token
        assert token is not None
        assert before + timedelta(seconds=60) <= first.lease_expires_at <= _database_now(session) + timedelta(seconds=60)

        # A fast host must not steal a live lease, and a slow host must not
        # prevent its owner from renewing or scheduling the next attempt.
        assert jobs.claim_job(other, "competing") is None
        assert jobs.heartbeat_job(session, job_id, token, lease_seconds=60)
        assert jobs.fail_job(session, job_id, token, "retry", delay_seconds=60) == "retry_scheduled"
        session.commit()
        session.expire_all()
        current = session.get(db.WorkflowJobRecord, job_id)
        assert _database_now(session) < current.available_at <= _database_now(session) + timedelta(seconds=60)
        assert jobs.claim_job(other, "early-retry") is None

        current.available_at = _database_now(session) - timedelta(seconds=1)
        session.commit()
        replacement = jobs.claim_job(other, "replacement", lease_seconds=60)
        assert replacement is not None and replacement.id == job_id and replacement.attempts == 2
        replacement_token = replacement.lease_owner_token
        assert replacement_token is not None and replacement_token != token

        assert 'flowops_expired_work_leases{kind="workflow_job"} 0\n' in client.get("/metrics").text
        replacement.lease_expires_at = _database_now(other) - timedelta(seconds=1)
        other.commit()
        assert 'flowops_expired_work_leases{kind="workflow_job"} 1\n' in client.get("/metrics").text
        assert not jobs.heartbeat_job(other, job_id, replacement_token)
        assert not jobs.complete_job(other, job_id, replacement_token)
        assert jobs.fail_job(other, job_id, replacement_token, "late") is None
        other.commit()
        exhausted = jobs.reap_exhausted_job(session)
        assert exhausted is not None and exhausted.id == job_id
        assert exhausted.status == "failed" and exhausted.attempts == 2
        session.commit()
        assert 'flowops_expired_work_leases{kind="workflow_job"} 0\n' in client.get("/metrics").text


def test_postgres_job_can_complete_with_fast_worker_clock(client, monkeypatch):
    with db.SessionLocal() as session:
        row = jobs.enqueue_job(session, job_type=jobs.JOB_TRIGGER_EXECUTE, payload={})
        session.commit()
        claimed = jobs.claim_job(session, "worker", lease_seconds=60)
        assert claimed is not None and claimed.lease_owner_token is not None
        actual = _database_now(session)
        monkeypatch.setattr(db, "utcnow", lambda: actual + timedelta(hours=6))
        assert jobs.complete_job(session, row.id, claimed.lease_owner_token)
        session.commit()
        session.expire_all()
        current = session.get(db.WorkflowJobRecord, row.id)
        assert current.status == "succeeded"
        assert actual <= current.completed_at <= _database_now(session)
