"""Offline tests for event-source administration: scope changes and rotation.

``PATCH /event-sources/{key}`` and ``/rotate-secret`` guard two things an
operator can get wrong: re-scoping a source that triggers already depend on,
and leaking a rotated secret through caches or list responses. Neither path
had coverage.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src import api, db


@pytest.fixture
def client(tmp_path):
    db.use_database(f"sqlite:///{tmp_path}/event-source-admin.db")
    db._ensure_tables()
    return TestClient(api.app, raise_server_exceptions=False)


def _tenant(key, *, active=True):
    session = db.SessionLocal()
    try:
        session.add(db.TenantRecord(key=key, name=key.title(), active=active))
        session.commit()
    finally:
        session.close()


def _source(client, **overrides):
    payload = {"key": "src", "name": "Source", "global_scope": True}
    payload.update(overrides)
    response = client.post("/event-sources", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _trigger(client):
    response = client.post("/triggers", json={
        "key": "trg", "name": "Trigger", "source_key": "src", "event_type": "user.created",
        "target_type": "ticket", "mapping_json": {"subject": "$event.data.subject", "body": "x"},
    })
    assert response.status_code == 201, response.text


def _audits(action):
    session = db.SessionLocal()
    try:
        return session.execute(
            select(db.ExecutionLogRecord).where(db.ExecutionLogRecord.action == action)
        ).scalars().all()
    finally:
        session.close()


# --- errors ------------------------------------------------------------------


def test_updating_an_unknown_source_is_404(client):
    assert client.patch("/event-sources/nope", json={"active": False}).status_code == 404
    assert client.post("/event-sources/nope/rotate-secret").status_code == 404


def test_an_empty_update_is_rejected(client):
    _source(client)
    assert client.patch("/event-sources/src", json={}).status_code == 422


def test_scoping_to_an_unknown_or_inactive_tenant_is_404(client):
    _source(client)
    move = {"tenant_key": "ghost", "global_scope": False}
    assert client.patch("/event-sources/src", json=move).status_code == 404
    _tenant("retired", active=False)
    assert client.patch(
        "/event-sources/src", json={**move, "tenant_key": "retired"}
    ).status_code == 404


# --- scope transitions -------------------------------------------------------


def test_a_global_source_can_be_reassigned_to_a_tenant_only_by_leaving_global(client):
    _source(client)
    _tenant("acme")
    response = client.patch("/event-sources/src", json={"tenant_key": "acme", "global_scope": False})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tenant_key"] == "acme" and body["global_scope"] is False
    assert "secret" not in body  # the list/update shape never carries the secret


def test_a_tenant_source_cannot_be_made_global_without_opting_in(client):
    """Clearing tenant_key alone is ambiguous and must be refused."""
    _tenant("acme")
    _source(client, tenant_key="acme", global_scope=False)
    response = client.patch("/event-sources/src", json={"tenant_key": None})
    assert response.status_code == 422
    assert "global_scope" in response.json()["detail"]


def test_a_tenant_source_can_be_promoted_to_global_explicitly(client):
    _tenant("acme")
    _source(client, tenant_key="acme", global_scope=False)
    response = client.patch("/event-sources/src", json={"tenant_key": None, "global_scope": True})
    assert response.status_code == 200
    body = response.json()
    assert body["tenant_key"] is None and body["global_scope"] is True


def test_a_source_cannot_be_both_tenant_scoped_and_global(client):
    _tenant("acme")
    _source(client)
    response = client.patch("/event-sources/src", json={"tenant_key": "acme", "global_scope": True})
    assert response.status_code == 422
    assert "both" in response.json()["detail"]


def test_scope_cannot_change_once_a_trigger_uses_the_source(client):
    """Re-scoping would silently re-home every trigger bound to this source."""
    _source(client)
    _tenant("acme")
    _trigger(client)
    response = client.patch("/event-sources/src", json={"tenant_key": "acme", "global_scope": False})
    assert response.status_code == 409
    assert "cannot change" in response.json()["detail"]


def test_an_unchanged_scope_is_allowed_even_when_triggers_exist(client):
    _tenant("acme")
    _source(client, tenant_key="acme", global_scope=False)
    _trigger(client)
    response = client.patch("/event-sources/src", json={"tenant_key": "acme", "active": False})
    assert response.status_code == 200
    assert response.json()["active"] is False


def test_active_can_be_toggled_without_touching_scope(client):
    _source(client)
    assert client.patch("/event-sources/src", json={"active": False}).json()["active"] is False
    assert client.patch("/event-sources/src", json={"active": True}).json()["active"] is True


def test_updates_are_audited_with_the_changed_fields(client):
    _tenant("acme")
    _source(client)
    response = client.patch(
        "/event-sources/src", json={"tenant_key": "acme", "global_scope": False, "active": False}
    )
    assert response.status_code == 200, response.text
    log = _audits("event_source.updated")
    assert len(log) == 1
    assert "tenant_key=acme" in log[0].detail
    assert "fields=active,global_scope,tenant_key" in log[0].detail
    assert log[0].actor_subject


# --- secret rotation ---------------------------------------------------------


def test_rotation_replaces_the_secret_and_is_never_cached(client):
    original = _source(client)["secret"]
    response = client.post("/event-sources/src/rotate-secret")
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    rotated = response.json()["secret"]
    assert rotated and rotated != original


def test_listing_sources_after_rotation_does_not_expose_the_secret(client):
    secret = _source(client)["secret"]
    rotated = client.post("/event-sources/src/rotate-secret").json()["secret"]
    listed = client.get("/event-sources").json()
    assert len(listed) == 1
    assert "secret" not in listed[0]
    assert secret not in str(listed) and rotated not in str(listed)
    assert listed[0]["secret_generated"] is True


def test_rotation_is_audited_without_the_secret_value(client):
    _source(client)
    assert client.post("/event-sources/src/rotate-secret").status_code == 200
    log = _audits("event_source.secret_rotated")
    assert len(log) == 1
    assert log[0].detail == "key=src"
    assert log[0].actor_subject
