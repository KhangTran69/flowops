"""Offline tests for the API-facing workflow control-plane service.

``src/workflow_control`` is the single boundary the HTTP handlers use for
queue operations (authorization and audit logging live here, lease mechanics
in ``src.jobs``), but it had no direct tests — only indirect coverage through
the job routes. These pin its contract: enqueue audit attribution, the
lookup/retry/cancel error semantics, and history scoping.
"""

import pytest

from src import db, jobs, workflow_control


@pytest.fixture
def session_db(tmp_path):
    db.use_database(f"sqlite:///{tmp_path / 'workflow-control.db'}")
    db._ensure_tables()
    session = db.SessionLocal()
    yield session
    session.close()


def _enqueue(session, request_id=1, item_id=2, action="none"):
    return workflow_control.enqueue_onboarding_item(
        session,
        request_id=request_id,
        item_id=item_id,
        action=action,
        label=f"Request {request_id}: step {item_id}",
        actor_subject="operator-test",
    )


def test_correlation_id_is_hex16():
    value = workflow_control.correlation_id()
    assert len(value) == 16
    assert int(value, 16) >= 0


def test_enqueue_audits_with_actor_and_correlation(session_db):
    job = _enqueue(session_db)
    session_db.commit()
    assert job.job_type == jobs.JOB_ONBOARDING_ITEM
    assert job.resource_type == "onboarding"
    assert job.resource_id == "1"
    assert job.label == "Request 1: step 2"
    payload = job.payload
    assert payload["request_id"] == 1 and payload["item_id"] == 2
    log = session_db.query(db.ExecutionLogRecord).filter_by(
        action="workflow.job.enqueued"
    ).one()
    assert log.actor_subject == "operator-test"
    assert log.correlation_id == payload["correlation_id"]
    assert log.ticket_id == "1"


def test_enqueue_accepts_an_explicit_correlation(session_db):
    job = workflow_control.enqueue_onboarding_item(
        session_db, request_id=7, item_id=8, action="none",
        label="explicit", actor_subject=None, correlation="deadbeefdeadbeef",
    )
    assert job.payload["correlation_id"] == "deadbeefdeadbeef"
    log = session_db.query(db.ExecutionLogRecord).filter_by(
        action="workflow.job.enqueued"
    ).one()
    assert log.correlation_id == "deadbeefdeadbeef"
    assert log.actor_subject is None


def test_enqueue_is_idempotent_per_request_item(session_db):
    first = _enqueue(session_db)
    second = _enqueue(session_db, action="different")
    assert first.id == second.id


def test_get_job_raises_lookup_error_when_missing(session_db):
    with pytest.raises(LookupError, match="Workflow job 999 was not found"):
        workflow_control.get_job(session_db, 999)


def test_retry_returns_job_to_queue_and_audits(session_db):
    job = _enqueue(session_db)
    job.status = "failed"
    job.attempts = job.max_attempts
    job.last_error = "boom"
    session_db.commit()

    retried = workflow_control.retry(session_db, job.id, "operator-test")
    # jobs.retry_failed_job() writes with a Core UPDATE
    # (synchronize_session=False), so the returned ORM instance still holds
    # the pre-update status; the committed row is what matters.
    session_db.expire_all()
    persisted = session_db.get(db.WorkflowJobRecord, job.id)
    assert retried.id == job.id
    assert persisted.status == "queued"
    assert persisted.attempts == 0
    assert persisted.last_error is None
    log = session_db.query(db.ExecutionLogRecord).filter_by(
        action="workflow.job.retried"
    ).one()
    assert log.actor_subject == "operator-test"
    assert log.ticket_id == "1"


def test_retry_rejects_jobs_that_are_not_failed(session_db):
    job = _enqueue(session_db)  # queued
    with pytest.raises(ValueError, match="is not failed"):
        workflow_control.retry(session_db, job.id, "operator-test")


def test_cancel_cancels_queued_job_and_audits(session_db):
    job = _enqueue(session_db)
    cancelled = workflow_control.cancel(session_db, job.id, "operator-test")
    session_db.expire_all()
    assert session_db.get(db.WorkflowJobRecord, cancelled.id).status == "cancelled"
    log = session_db.query(db.ExecutionLogRecord).filter_by(
        action="workflow.job.cancelled"
    ).one()
    assert log.actor_subject == "operator-test"


def test_cancel_rejects_terminal_jobs(session_db):
    job = _enqueue(session_db)
    job.status = "succeeded"
    session_db.commit()
    with pytest.raises(ValueError, match="cannot be cancelled"):
        workflow_control.cancel(session_db, job.id, "operator-test")


def test_cancel_and_retry_reject_unknown_jobs(session_db):
    with pytest.raises(LookupError):
        workflow_control.cancel(session_db, 404, "operator-test")
    with pytest.raises(LookupError):
        workflow_control.retry(session_db, 404, "operator-test")


def test_history_is_scoped_to_the_jobs_checklist_item(session_db):
    mine = _enqueue(session_db, request_id=1, item_id=2)
    other = _enqueue(session_db, request_id=1, item_id=3)
    session_db.add(db.ActionExecutionRecord(
        request_id=1, checklist_item_id=2, action="provision_hardware",
        actor_subject="worker", adapter="simulated", correlation_id="c1",
        attempt=1, status="succeeded", external_reference="ref-1",
    ))
    session_db.add(db.ActionExecutionRecord(
        request_id=1, checklist_item_id=3, action="create_user_account",
        actor_subject="worker", adapter="simulated", correlation_id="c2",
        attempt=1, status="failed", error_detail="nope",
    ))
    session_db.commit()

    rows = workflow_control.history(session_db, mine.id)
    assert [row.action for row in rows] == ["provision_hardware"]
    assert mine.id != other.id
    assert [row.action for row in workflow_control.history(session_db, other.id)] == [
        "create_user_account"
    ]


def test_history_raises_for_unknown_job(session_db):
    with pytest.raises(LookupError):
        workflow_control.history(session_db, 12345)
