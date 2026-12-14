"""Offline checks for the isolated synthetic workflow canary."""

import pytest
from fastapi.testclient import TestClient

from scripts import workflow_canary
from src import api, db, worker
from src.actions import SimulatedMicrosoftAdapter


@pytest.mark.parametrize("key", list(workflow_canary.REQUIRED_ENV))
def test_canary_refuses_unsafe_or_missing_configuration(key):
    env = dict(workflow_canary.REQUIRED_ENV)
    env.pop(key)
    with pytest.raises(workflow_canary.CanaryError):
        workflow_canary.validate_environment(env)


def test_canary_accepts_only_explicit_disposable_configuration():
    workflow_canary.validate_environment(workflow_canary.REQUIRED_ENV)


def test_canary_reconciles_real_offline_workflow(tmp_path, monkeypatch):
    db.use_database(f"sqlite:///{tmp_path}/canary.db")
    db.Base.metadata.create_all(bind=db.engine)
    monkeypatch.setattr(worker, "ACTION_ADAPTER", SimulatedMicrosoftAdapter())
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "false")
    monkeypatch.setenv("FLOWOPS_UI_AUTH_REQUIRED", "false")
    monkeypatch.delenv("FLOWOPS_ACTION_FAILURE_WEBHOOK_URL", raising=False)
    client = TestClient(api.app)

    def call(method, path, payload=None):
        if method == "GET" and path.endswith("/run"):
            worker.run_once(heartbeat_interval=0)
        response = client.request(method, path, json=payload)
        assert 200 <= response.status_code < 300, response.text
        return response.json()

    report = {"definition_key": "canary-offline", "status": "failed"}
    workflow_canary.run_canary(call, report, wait=lambda _: None)
    assert report["status"] == "passed"
    assert len(report["job_ids"]) == 2
    with db.SessionLocal() as session:
        assert session.query(db.WorkflowRunRecord).count() == 1
        assert session.query(db.WorkflowJobRecord).count() == 2


@pytest.mark.parametrize("status", ["failed", "cancelled", "paused"])
def test_canary_fails_on_unsuccessful_terminal_run(status):
    with pytest.raises(workflow_canary.CanaryError, match="did not complete successfully"):
        workflow_canary.wait_for_completion(lambda *_: {"status": status}, 1, wait=lambda _: None)


def test_canary_fails_when_worker_does_not_complete():
    ticks = iter([0.0, 0.0, 1.0, 2.0])
    with pytest.raises(workflow_canary.CanaryError, match="deadline"):
        workflow_canary.wait_for_completion(
            lambda *_: {"status": "running"}, 1, clock=lambda: next(ticks), wait=lambda _: None, timeout=2,
        )
