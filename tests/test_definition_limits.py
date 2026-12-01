"""Regression coverage for definition length limits (column contracts)."""

import pytest
from fastapi.testclient import TestClient

from src import api, db

STEPS = [
    {
        "key": "s1",
        "step": "One",
        "queue": "q",
        "requires_approval": False,
        "action": "none",
        "depends_on": [],
        "join": "all",
        "when": [],
    }
]


def body(key="d1", name="Def", steps=None):
    return {
        "key": key,
        "name": name,
        "request_type": "onboarding",
        "steps": steps if steps is not None else STEPS,
    }


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "false")
    monkeypatch.setenv("FLOWOPS_UI_AUTH_REQUIRED", "false")
    monkeypatch.setenv("FLOWOPS_RATE_LIMIT_PER_MINUTE", "0")
    db.use_database(f"sqlite:///{tmp_path}/definition-length.db")
    with TestClient(api.app) as test_client:
        yield test_client


def start(client, key):
    return client.post(
        "/onboarding-requests",
        json={
            "request_type": "onboarding",
            "employee_name": "Dana",
            "employee_email": "dana@example.com",
            "department": "Engineering",
            "requester_id": 1,
            "definition_key": key,
        },
    )


def test_definition_key_and_name_at_column_width_accepted(client):
    created = client.post("/workflow-definitions", json=body("k" * 80, "n" * 200))
    assert created.status_code == 200, created.text


def test_definition_at_column_width_starts_a_request(client):
    key = "k" * 80
    assert client.post("/workflow-definitions", json=body(key)).status_code == 200
    published = client.post(f"/workflow-definitions/{key}/publish", json={"version": 1})
    assert published.status_code == 200, published.text
    started = start(client, key)
    assert started.status_code == 201, started.text


@pytest.mark.parametrize("width", [81, 5000])
def test_definition_key_over_column_width_is_rejected(client, width):
    response = client.post("/workflow-definitions", json=body("k" * width))
    assert response.status_code == 422, response.text
    assert "Definition key" in response.json()["detail"]


def test_definition_name_over_column_width_is_rejected(client):
    response = client.post("/workflow-definitions", json=body("d1", "n" * 201))
    assert response.status_code == 422, response.text
    assert "Definition name" in response.json()["detail"]


@pytest.mark.parametrize(
    ("field", "limit"),
    [
        ("key", 64),
        ("step", 200),
        ("queue", 64),
        ("action", 32),
        ("escalation_queue", 64),
    ],
)
def test_step_field_at_column_width_is_accepted(client, field, limit):
    step = dict(STEPS[0], **{field: "x" * limit})
    key = f"fits-{field}"
    assert client.post("/workflow-definitions", json=body(key, steps=[step])).status_code == 200
    assert client.post(f"/workflow-definitions/{key}/publish", json={"version": 1}).status_code == 200
    assert start(client, key).status_code == 201


@pytest.mark.parametrize(
    ("field", "limit"),
    [
        ("key", 64),
        ("step", 200),
        ("queue", 64),
        ("action", 32),
        ("escalation_queue", 64),
    ],
)
def test_step_field_over_column_width_is_rejected(client, field, limit):
    step = dict(STEPS[0], **{field: "x" * (limit + 1)})
    response = client.post(
        "/workflow-definitions", json=body(f"wide-{field}", steps=[step])
    )
    assert response.status_code == 422, response.text
    assert client.get(f"/workflow-definitions/wide-{field}").status_code == 404
