"""PostgreSQL workforce races: disposable database only."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from src import api, db
from src.auth import Actor
from src.deps import _actor_from_header

POSTGRES_URL = os.environ.get("FLOWOPS_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="FLOWOPS_TEST_POSTGRES_URL is not set")


@pytest.fixture
def workforce(monkeypatch):
    db.use_database(POSTGRES_URL)
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    monkeypatch.setenv("FLOWOPS_ENVIRONMENT", "development")
    monkeypatch.setenv("FLOWOPS_AUTOMATION_ADAPTER", "simulated")
    monkeypatch.setenv("FLOWOPS_AUTOMATION_CALLBACK_SECRET", "synthetic-test-key")
    with db.SessionLocal() as session:
        session.add(db.TenantRecord(key="tenant-a", name="Tenant A", active=True))
        session.commit()
    actor = Actor("manager-a", ("automation.admin",), source="bearer", tenant_key="tenant-a")
    api.app.dependency_overrides[_actor_from_header] = lambda: actor
    try:
        with TestClient(api.app) as client:
            employee = client.post("/workforce/employees", json={
                "employee_number": "PG-01", "full_name": "Synthetic employee",
                "work_email": "pg@example.test", "department": "IT", "job_title": "Analyst",
                "start_date": "2027-01-01", "manager_subject": "manager-a",
            })
            assert employee.status_code == 201, employee.text
            draft = client.post("/workforce/onboarding-requests", json={"employee_id": employee.json()["id"]})
            assert draft.status_code == 201, draft.text
            request_id = draft.json()["id"]
            assert client.post(f"/workforce/onboarding-requests/{request_id}/submit").status_code == 200
            assert client.post(f"/workforce/onboarding-requests/{request_id}/approve", json={}).status_code == 200
            yield client, request_id
    finally:
        api.app.dependency_overrides.pop(_actor_from_header, None)
        db.Base.metadata.drop_all(bind=db.engine)


def test_postgres_callback_and_cancel_serialize_without_deadlock(workforce):
    client, request_id = workforce
    event = client.get("/workforce/automation/events").json()[0]
    gate = Barrier(2)

    def cancel():
        gate.wait(timeout=10)
        return client.post(f"/workforce/onboarding-requests/{request_id}/cancel").status_code

    def callback():
        gate.wait(timeout=10)
        return client.post("/workforce/automation/callbacks/provisioning", headers={
            "X-FlowOps-Automation-Key": "synthetic-test-key",
        }, json={"eventId": event["event_id"], "tenantKey": "tenant-a", "outcome": "success"}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancelled, completed = pool.submit(cancel), pool.submit(callback)
        assert cancelled.result(timeout=20) == 200
        callback_status = completed.result(timeout=20)
        assert callback_status in (200, 409)
    assert client.get(f"/workforce/onboarding-requests/{request_id}").json()["status"] == "CANCELLED"
    with db.SessionLocal() as session:
        row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
        # Cancellation cannot retract a provider outcome that committed first.
        # If cancellation won, the callback must instead be rejected.
        if callback_status == 200:
            assert row.delivery_status == "DELIVERED" and row.workflow_status == "SUCCEEDED"
            assert row.delivered_at is not None
        else:
            assert row.delivery_status == "CANCELLED" and row.workflow_status == "CANCELLED"
        assert row.lease_token is None and row.lease_until is None


def test_postgres_duplicate_task_completion_preserves_original_notes(workforce):
    client, request_id = workforce
    task = next(row for row in client.get(f"/workforce/onboarding-requests/{request_id}").json()["tasks"]
                if row["task_key"] == "prepare_laptop")
    gate = Barrier(2)

    def complete(note):
        gate.wait(timeout=10)
        response = client.patch(f"/workforce/tasks/{task['id']}", json={"status": "DONE", "completion_notes": note})
        return response.status_code, note

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(complete, ["first", "second"]))
    assert sorted(status for status, _ in results) == [200, 409]
    winner = next(note for status, note in results if status == 200)
    tasks = client.get(f"/workforce/onboarding-requests/{request_id}").json()["tasks"]
    assert next(row for row in tasks if row["id"] == task["id"])["completion_notes"] == winner


def test_postgres_manager_audit_filters_text_entity_ids(workforce):
    client, request_id = workforce
    actor = Actor("manager-a", ("MANAGER",), source="bearer", tenant_key="tenant-a")
    api.app.dependency_overrides[_actor_from_header] = lambda: actor
    response = client.get("/workforce/audit")
    assert response.status_code == 200, response.text
    assert any(row["entity_id"] == str(request_id) and row["action"] == "onboarding.approved"
               for row in response.json())
    other = Actor("other-manager", ("MANAGER",), source="bearer", tenant_key="tenant-a")
    api.app.dependency_overrides[_actor_from_header] = lambda: other
    assert client.get("/workforce/audit").json() == []


def test_postgres_concurrent_worker_and_cancellation_fence_delivery(workforce, monkeypatch):
    from threading import Event

    from src import workforce_worker

    client, request_id = workforce
    monkeypatch.setenv("FLOWOPS_AUTOMATION_ADAPTER", "n8n")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_URL", "https://n8n.example.test/webhook")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_SECRET", "synthetic-webhook-key")
    entered, release = Event(), Event()
    calls = []

    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

    def send(*_args, **kwargs):
        calls.append(kwargs["headers"]["X-FlowOps-Event-ID"])
        entered.set()
        assert release.wait(timeout=10)
        return Response()

    monkeypatch.setattr(workforce_worker.requests, "post", send)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(workforce_worker.run_once)
        try:
            assert entered.wait(timeout=10)
            second = pool.submit(workforce_worker.run_once)
            assert second.result(timeout=10) is None
            assert client.post(f"/workforce/onboarding-requests/{request_id}/cancel").status_code == 200
        finally:
            release.set()
        assert first.result(timeout=20)["status"] == "lease_lost"
    assert len(calls) == 1
    with db.SessionLocal() as session:
        row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
        assert row.delivery_status == "CANCELLED" and row.workflow_status == "CANCELLED"
        assert row.lease_token is None and row.attempts == 1
    callback = client.post("/workforce/automation/callbacks/provisioning", headers={
        "X-FlowOps-Automation-Key": "synthetic-test-key",
    }, json={"eventId": calls[0], "tenantKey": "tenant-a", "outcome": "success"})
    assert callback.status_code == 409


def test_postgres_timeout_after_lease_expiry_cannot_overwrite_recovery(workforce, monkeypatch):
    from datetime import timedelta
    from threading import Event

    from src import workforce_worker

    monkeypatch.setenv("FLOWOPS_AUTOMATION_ADAPTER", "n8n")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_URL", "https://n8n.example.test/webhook")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_SECRET", "synthetic-webhook-key")
    entered, release = Event(), Event()
    calls = []

    def send(*_args, **kwargs):
        calls.append(kwargs["headers"]["X-FlowOps-Event-ID"])
        entered.set()
        assert release.wait(timeout=10)
        raise workforce_worker.requests.Timeout("synthetic timeout")

    monkeypatch.setattr(workforce_worker.requests, "post", send)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(workforce_worker.run_once)
        try:
            assert entered.wait(timeout=10)
            with db.SessionLocal() as session:
                row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
                row.lease_until = db.utcnow() - timedelta(seconds=1)
                session.commit()
            with db.SessionLocal() as session:
                recovered = workforce_worker._claim(session)
                assert recovered is not None and recovered[4] == 2
        finally:
            release.set()
        assert first.result(timeout=20)["status"] == "lease_lost"
    assert len(calls) == 1
    with db.SessionLocal() as session:
        row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
        assert row.delivery_status == "PENDING" and row.lease_token == recovered[3]
        assert row.attempts == 2 and row.last_error is None


@pytest.mark.parametrize("outcome", ["success", "failure"])
def test_postgres_callback_during_http_timeout_prevents_redelivery(workforce, monkeypatch, outcome):
    from threading import Event

    from src import workforce_worker

    client, _ = workforce
    monkeypatch.setenv("FLOWOPS_AUTOMATION_ADAPTER", "n8n")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_URL", "https://n8n.example.test/webhook")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_SECRET", "synthetic-webhook-key")
    entered, release = Event(), Event()
    calls = []

    def send(*_args, **kwargs):
        calls.append(kwargs["headers"]["X-FlowOps-Event-ID"])
        entered.set()
        assert release.wait(timeout=10)
        raise workforce_worker.requests.Timeout("synthetic timeout after callback")

    monkeypatch.setattr(workforce_worker.requests, "post", send)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(workforce_worker.run_once)
        try:
            assert entered.wait(timeout=10)
            response = client.post("/workforce/automation/callbacks/provisioning", headers={
                "X-FlowOps-Automation-Key": "synthetic-test-key",
            }, json={"eventId": calls[0], "tenantKey": "tenant-a", "outcome": outcome})
            assert response.status_code == 200, response.text
        finally:
            release.set()
        assert first.result(timeout=20)["status"] == "lease_lost"
    assert workforce_worker.run_once() is None
    assert len(calls) == 1
    with db.SessionLocal() as session:
        row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
        assert row.delivery_status == "DELIVERED" and row.attempts == 1
        assert row.workflow_status == ("SUCCEEDED" if outcome == "success" else "FAILED")
        assert row.lease_token is None and row.lease_until is None


def test_postgres_callback_recovers_after_database_finalize_failure(workforce, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from src import workforce_worker
    from src.routes import workforce as routes

    client, _ = workforce
    monkeypatch.setenv("FLOWOPS_AUTOMATION_ADAPTER", "n8n")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_URL", "https://n8n.example.test/webhook")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_SECRET", "synthetic-webhook-key")
    calls = []

    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

    def send(*_args, **kwargs):
        calls.append(kwargs["headers"]["X-FlowOps-Event-ID"])
        return Response()

    def unavailable(*_args):
        raise OperationalError("synthetic", {}, RuntimeError("private detail"))

    monkeypatch.setattr(workforce_worker.requests, "post", send)
    with monkeypatch.context() as fault:
        fault.setattr(routes, "_locked_automation_event", unavailable)
        with pytest.raises(OperationalError):
            workforce_worker.run_once()
    with db.SessionLocal() as session:
        row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
        assert row.delivery_status == "PENDING" and row.lease_token and row.attempts == 1

    response = client.post("/workforce/automation/callbacks/provisioning", headers={
        "X-FlowOps-Automation-Key": "synthetic-test-key",
    }, json={"eventId": calls[0], "tenantKey": "tenant-a", "outcome": "success"})
    assert response.status_code == 200, response.text
    assert workforce_worker.run_once() is None
    assert len(calls) == 1
    with db.SessionLocal() as session:
        row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
        assert row.delivery_status == "DELIVERED" and row.workflow_status == "SUCCEEDED"
        assert row.lease_token is None and row.attempts == 1


def test_postgres_legacy_callback_first_row_is_not_dispatched(workforce, monkeypatch):
    from src import workforce_worker

    client, _ = workforce
    event_id = client.get("/workforce/automation/events").json()[0]["event_id"]
    assert client.post("/workforce/automation/callbacks/provisioning", headers={
        "X-FlowOps-Automation-Key": "synthetic-test-key",
    }, json={"eventId": event_id, "tenantKey": "tenant-a", "outcome": "success"}).status_code == 200
    with db.SessionLocal() as session:
        row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
        row.delivery_status = "PENDING"
        row.delivered_at = None
        session.commit()
    monkeypatch.setenv("FLOWOPS_AUTOMATION_ADAPTER", "n8n")
    monkeypatch.setattr(workforce_worker.requests, "post", lambda *a, **kw: pytest.fail("terminal callback resent"))
    assert workforce_worker.run_once() is None
    with db.SessionLocal() as session:
        row = session.execute(select(db.WorkforceAutomationEventRecord)).scalar_one()
        assert row.delivery_status == "DELIVERED" and row.delivered_at is not None

@pytest.mark.parametrize("skew_hours", [-6, 6])
def test_workforce_delivery_retry_uses_database_clock(workforce, monkeypatch, skew_hours):
    from datetime import timedelta

    from src import workforce_worker

    client, _ = workforce
    with db.SessionLocal() as session:
        actual = session.execute(select(func.clock_timestamp())).scalar_one()
        monkeypatch.setattr(db, "utcnow", lambda: actual + timedelta(hours=skew_hours))
        claimed = workforce_worker._claim(session)
        assert claimed is not None and claimed[4] == 1
        event = session.get(db.WorkforceAutomationEventRecord, claimed[0])
        assert actual < event.lease_until <= session.execute(select(func.clock_timestamp())).scalar_one() + timedelta(seconds=60)
        with db.SessionLocal() as other:
            assert workforce_worker._claim(other) is None
        assert client.post(f"/workforce/automation/events/{claimed[1]}/simulate").status_code == 409
        # The fixture is tenant-scoped, so exercise the internal metrics
        # function without weakening the global-admin HTTP boundary.
        assert b'flowops_expired_work_leases{kind="workforce_delivery"} 0\n' in api.metrics_endpoint(session=session).body
        event.lease_until = actual - timedelta(seconds=1)
        session.commit()
        assert b'flowops_expired_work_leases{kind="workforce_delivery"} 1\n' in api.metrics_endpoint(session=session).body
    monkeypatch.setenv("FLOWOPS_AUTOMATION_ADAPTER", "n8n")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_URL", "https://n8n.example.test/webhook")
    monkeypatch.setenv("FLOWOPS_N8N_WEBHOOK_SECRET", "synthetic-webhook-key")

    def fail(*args, **kwargs):
        raise workforce_worker.requests.Timeout("synthetic timeout")

    monkeypatch.setattr(workforce_worker.requests, "post", fail)
    result = workforce_worker.run_once()
    assert result is not None and result["attempts"] == 2 and result["status"] == "PENDING"
    with db.SessionLocal() as session:
        event = session.get(db.WorkforceAutomationEventRecord, claimed[0])
        now = session.execute(select(func.clock_timestamp())).scalar_one()
        assert now < event.next_attempt_at <= now + timedelta(seconds=4)
        assert event.lease_token is None and event.lease_until is None
        assert workforce_worker._claim(session) is None
        event.next_attempt_at = actual - timedelta(seconds=1)
        session.commit()
    monkeypatch.setenv("FLOWOPS_AUTOMATION_ADAPTER", "simulated")
    result = workforce_worker.run_once()
    assert result is not None and result["status"] == "DELIVERED"
    with db.SessionLocal() as session:
        event = session.get(db.WorkforceAutomationEventRecord, claimed[0])
        assert actual <= event.delivered_at <= session.execute(select(func.clock_timestamp())).scalar_one()
        assert event.attempts == 3 and event.workflow_status == "SUCCEEDED"
        assert b'flowops_expired_work_leases{kind="workforce_delivery"} 0\n' in api.metrics_endpoint(session=session).body
