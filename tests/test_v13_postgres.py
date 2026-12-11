"""PostgreSQL coverage for v1.3 definitions and SLA timers."""

import os

import pytest
from fastapi.testclient import TestClient

from src import api, db

POSTGRES_URL = os.environ.get("FLOWOPS_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="FLOWOPS_TEST_POSTGRES_URL is not set"
)

STEPS = [
    {
        "key": "independent",
        "step": "Independent",
        "queue": "it-service-desk",
        "requires_approval": False,
        "action": "none",
        "depends_on": [],
        "join": "all",
        "when": [],
        "sla_minutes": 5,
    }
]


@pytest.fixture
def client():
    db.use_database(POSTGRES_URL)
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    try:
        yield TestClient(api.app)
    finally:
        db.Base.metadata.drop_all(bind=db.engine)


def test_postgres_definition_publish_pin_and_timer(client):
    created = client.post(
        "/workflow-definitions",
        json={
            "key": "pg-definition",
            "name": "PG definition",
            "request_type": "onboarding",
            "steps": STEPS,
        },
    )
    assert created.status_code == 200
    published = client.post(
        "/workflow-definitions/pg-definition/publish", json={"version": 1}
    )
    assert published.status_code == 200
    request = client.post(
        "/onboarding-requests",
        json={
            "request_type": "onboarding",
            "employee_name": "Dana",
            "employee_email": "dana@example.com",
            "department": "Eng",
            "requester_id": 1,
            "definition_key": "pg-definition",
        },
    )
    assert request.status_code == 201
    assert request.json()["definition_version"] == 1
    session = db.SessionLocal()
    try:
        assert session.query(db.WorkflowTimerRecord).count() == 1
    finally:
        session.close()

@pytest.mark.parametrize("skew_hours", [-6, 6])
def test_postgres_sla_timer_uses_database_clock(client, monkeypatch, skew_hours):
    from datetime import timedelta

    from sqlalchemy import func, select

    from src import timers

    with db.SessionLocal() as session:
        actual = session.execute(select(func.clock_timestamp())).scalar_one()
        monkeypatch.setattr(db, "utcnow", lambda: actual + timedelta(hours=skew_hours))
        created = client.post("/workflow-definitions", json={
            "key": "clock-definition", "name": "Clock definition", "request_type": "onboarding", "steps": STEPS,
        })
        assert created.status_code == 200, created.text
        assert client.post("/workflow-definitions/clock-definition/publish", json={"version": 1}).status_code == 200
        response = client.post("/onboarding-requests", json={
            "request_type": "onboarding", "employee_name": "Synthetic",
            "employee_email": "timer@example.test", "department": "IT",
            "requester_id": 1, "definition_key": "clock-definition",
        })
        assert response.status_code == 201, response.text
        timer = session.execute(select(db.WorkflowTimerRecord)).scalar_one()
        assert actual + timedelta(minutes=5) <= timer.due_at <= (
            session.execute(select(func.clock_timestamp())).scalar_one() + timedelta(minutes=5)
        )
        assert timers.fire_due(session) == []
        assert "flowops_overdue_sla_timers 0\n" in client.get("/metrics").text
        timer.due_at = actual - timedelta(seconds=1)
        session.commit()
        assert "flowops_overdue_sla_timers 1\n" in client.get("/metrics").text
        fired = timers.fire_due(session)
        assert len(fired) == 1 and fired[0].attempts == 1
        assert actual <= fired[0].fired_at <= session.execute(select(func.clock_timestamp())).scalar_one()
        session.commit()
        assert timers.fire_due(session) == []
        assert "flowops_overdue_sla_timers 0\n" in client.get("/metrics").text
