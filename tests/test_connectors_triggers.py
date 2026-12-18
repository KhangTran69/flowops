"""v1.4 event-driven triggers & connector framework (in-process, offline)."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from src import api, db
from src.routes import connectors as connector_routes
from src.services import connectors


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWOPS_ACTION_ADAPTER", "simulated")
    db.use_database(f"sqlite:///{tmp_path / 'connectors.db'}")
    db._ensure_tables()  # direct SessionLocal use below needs tables before first request
    with TestClient(api.app) as test_client:
        yield test_client


ADMIN = {"X-Test-Actor": "admin-1", "X-Test-Roles": "automation.admin"}


def _make_rule(client, **overrides):
    payload = {
        "name": "jira-high-priority",
        "event_type": "issue_updated",
        "predicate": "priority == 'High'",
        "action_type": "notify",
        "notify_url": "http://localhost:9/trigger-hook",
    }
    payload.update(overrides)
    response = client.post("/trigger-rules", json=payload, headers=ADMIN)
    assert response.status_code == 201, response.text
    return response.json()


def test_trigger_rule_crud_and_validation(client):
    rule = _make_rule(client)
    assert rule["id"] and rule["fired_count"] == 0
    assert [r["name"] for r in client.get("/trigger-rules").json()] == ["jira-high-priority"]

    # Bad predicate is rejected at creation time.
    bad = client.post(
        "/trigger-rules",
        json={**_RULE_BASE(), "predicate": "priority === (("},
        headers=ADMIN,
    )
    assert bad.status_code == 422

    # notify rules need a URL; start_workflow needs valid static inputs.
    no_url = client.post(
        "/trigger-rules",
        json={"name": "n", "action_type": "notify"},
        headers=ADMIN,
    )
    assert no_url.status_code == 422
    bad_inputs = client.post(
        "/trigger-rules",
        json={
            "name": "w",
            "action_type": "start_workflow",
            "request_type": "onboarding",
            "static_inputs": {"employee_emails": ["not-an-email"]},
        },
        headers=ADMIN,
    )
    assert bad_inputs.status_code == 422

    updated = client.put(
        f"/trigger-rules/{rule['id']}",
        json={**{k: rule[k] for k in ("name", "event_type", "predicate", "action_type", "notify_url")}},
        headers=ADMIN,
    )
    assert updated.status_code == 200
    assert client.delete(f"/trigger-rules/{rule['id']}", headers=ADMIN).status_code == 200
    assert client.get("/trigger-rules").json() == []


def _RULE_BASE():
    return {"name": "bad-pred", "action_type": "notify", "notify_url": "http://x/y"}


def test_notify_trigger_fires_once_per_event_with_dedupe(client):
    _make_rule(client)
    event = {
        "source": "jira",
        "type": "issue_updated",
        "id": "OPS-1",
        "title": "VPN broken",
        "payload": {"priority": "High", "status": "In Progress"},
    }
    first = client.post("/events", json=event)
    assert first.status_code == 201, first.text
    body = first.json()["results"][0]
    assert body["duplicate"] is False
    assert len(body["triggers_fired"]) == 1
    fired = body["triggers_fired"][0]
    assert fired["action"] == "notify" and fired["ok"] is True

    # Retried webhook delivery: same fingerprint -> duplicate, nothing fires.
    replay = client.post("/events", json=event).json()["results"][0]
    assert replay["duplicate"] is True and replay["triggers_fired"] == []

    with db.SessionLocal() as session:
        outbox = session.query(db.NotificationOutboxRecord).all()
        assert len(outbox) == 1
        payload = json.loads(outbox[0].payload_json)
        assert payload["event"] == "trigger.fired"
        assert payload["event_fingerprint"] == body["fingerprint"]
        assert len(payload["delivery_key"]) == 64
        rule_row = session.get(db.TriggerRuleRecord, 1)
        assert rule_row.fired_count == 1

    # Non-matching payload does not fire the predicate.
    low = client.post(
        "/events",
        json={"source": "jira", "type": "issue_updated", "id": "OPS-2",
              "payload": {"priority": "Low"}},
    ).json()["results"][0]
    assert low["triggers_fired"] == []


@pytest.mark.parametrize(
    "event_batch",
    [{"type": "ping"}, "not a list", [None]],
)
def test_events_api_rejects_malformed_event_batches(client, event_batch):
    response = client.post("/events", json={"events": event_batch})

    assert response.status_code == 422


def test_events_api_rejects_batches_over_limit(client):
    batch = [{"type": "ping", "id": f"event-{index}"} for index in range(101)]

    response = client.post("/events", json={"events": batch})

    assert response.status_code == 413


def test_event_ingress_caps_raw_request_bodies(client):
    connector = client.post(
        "/connectors",
        headers=ADMIN,
        json={"name": "Generic events", "connector_type": "generic", "config": {}},
    )
    assert connector.status_code == 201, connector.text
    oversized_body = b"{}" + b" " * connector_routes.MAX_EVENT_REQUEST_BYTES
    endpoints = (
        "/events",
        f"/connectors/{connector.json()['id']}/webhook",
    )

    for endpoint in endpoints:
        response = client.post(
            endpoint,
            content=oversized_body,
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 413, (endpoint, response.text)


def test_connector_webhook_rejects_batches_over_limit(client):
    connector = client.post(
        "/connectors",
        headers=ADMIN,
        json={"name": "Generic events", "connector_type": "generic", "config": {}},
    )
    assert connector.status_code == 201, connector.text
    batch = {
        "events": [
            {"type": "ping", "id": f"event-{index}"} for index in range(101)
        ]
    }

    response = client.post(
        f"/connectors/{connector.json()['id']}/webhook", json=batch
    )

    assert response.status_code == 413


def test_start_workflow_trigger_creates_and_starts_request(client):
    _make_rule(
        client,
        name="provision-new-hire",
        event_type="new_hire",
        predicate="true",
        action_type="start_workflow",
        request_type="onboarding",
        notify_url=None,
        static_inputs={"employee_emails": ["zoe@acme.example"], "department": "IT"},
    )
    result = client.post(
        "/events",
        json={"source": "generic", "type": "new_hire", "id": "EVT-7"},
    ).json()["results"][0]
    fired = result["triggers_fired"]
    assert len(fired) == 1 and fired[0]["ok"] is True, fired

    requests = client.get("/onboarding-requests").json()
    assert len(requests) == 1
    assert requests[0]["employee_email"] == "zoe@acme.example"
    assert requests[0]["department"] == "trigger:provision-new-hire" or requests[0]["department"] == "IT"

    run = client.get(f"/onboarding-requests/{requests[0]['id']}/run")
    assert run.status_code == 200 and run.json()["status"] in ("running", "completed")

    # Replaying the same event must not create a second request.
    replay = client.post(
        "/events",
        json={"source": "generic", "type": "new_hire", "id": "EVT-7"},
    ).json()["results"][0]
    assert replay["duplicate"] is True
    assert len(client.get("/onboarding-requests").json()) == 1


def test_bad_rule_is_logged_and_never_breaks_ingestion(client):
    # Insert a rule with a runtime-broken predicate directly (bypass API).
    # ``getattr`` on a missing field raises at evaluation time even though the
    # expression compiles fine (the API's create-time validation would accept
    # it), so this exercises the trigger engine's error isolation path.
    with db.SessionLocal() as session:
        session.add(
            db.TriggerRuleRecord(
                name="broken",
                event_type="*",
                predicate="missing_field.sub == 1",
                action_type="notify",
                notify_url="http://localhost:9/x",
            )
        )
        session.commit()
    result = client.post(
        "/events", json={"source": "generic", "type": "ping", "id": "P-1"}
    )
    assert result.status_code == 201
    body = result.json()["results"][0]
    assert body["duplicate"] is False
    with db.SessionLocal() as session:
        actions = [r.action for r in session.query(db.ExecutionLogRecord).all()]
    assert "trigger.rule_error" in actions or body["triggers_fired"] == []


def test_connector_crud_and_webhook_sink(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*":["j.example"]}')
    created = client.post(
        "/connectors",
        json={"name": "Acme Jira", "connector_type": "jira",
              "config": {"base_url": "https://j.example", "email": "b@x",
                         "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "project=OPS"}},
        headers=ADMIN,
    )
    assert created.status_code == 201, created.text
    jira = created.json()
    assert jira["kind"] == "polling"
    assert jira["config"]["api_token_env"] == "FLOWOPS_CONNECTOR_JIRA_API_TOKEN"

    slack = client.post(
        "/connectors",
        json={"name": "Ops Slack", "connector_type": "slack",
              "config": {"signing_secret_env": "FLOWOPS_CONNECTOR_SLACK_SIGNING_SECRET"}},
        headers=ADMIN,
    ).json()
    assert slack["kind"] == "webhook"

    # Missing required config keys are rejected.
    bad = client.post(
        "/connectors", json={"name": "x", "connector_type": "jira", "config": {}},
        headers=ADMIN,
    )
    assert bad.status_code == 422

    # Server-side policy rejects arbitrary credential references and hosts.
    arbitrary_secret = client.post(
        "/connectors",
        json={"name": "Untrusted Jira", "connector_type": "jira",
              "config": {"base_url": "https://j.example", "email": "b@x",
                         "api_token_env": "FLOWOPS_JIRA_TOKEN", "jql": "project=OPS"}},
        headers=ADMIN,
    )
    assert arbitrary_secret.status_code == 422
    assert "server-managed" in arbitrary_secret.text
    unapproved_host = client.post(
        "/connectors",
        json={"name": "Unapproved Jira", "connector_type": "jira",
              "config": {"base_url": "https://other.example", "email": "b@x",
                         "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "project=OPS"}},
        headers=ADMIN,
    )
    assert unapproved_host.status_code == 422
    assert "not approved" in unapproved_host.text

    # Polling connectors reject pushed webhooks and vice versa.
    assert client.post(f"/connectors/{jira['id']}/webhook", json={}).status_code == 405

    # Generic webhook sink ingests canonical events.
    generic = client.post(
        "/connectors",
        json={"name": "Gen", "connector_type": "generic", "config": {}},
        headers=ADMIN,
    ).json()
    delivered = client.post(
        f"/connectors/{generic['id']}/webhook",
        json={"events": [{"type": "alert", "id": "A-1", "payload": {"sev": 3}}]},
    )
    assert delivered.status_code == 201  # first delivery creates events, like POST /events
    assert delivered.json()["received"] == 1

    # A misconfigured secret env surfaces as 503, not a crash.
    slack_hook = client.post(f"/connectors/{slack['id']}/webhook", json={"text": "hi"})
    assert slack_hook.status_code == 503  # FLOWOPS_SLACK_SECRET unset in tests

    assert client.delete(f"/connectors/{jira['id']}", headers=ADMIN).status_code == 200


def test_build_connector_resolves_env_secrets(monkeypatch):
    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*":["j.example"]}')
    monkeypatch.setenv("FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "tok")
    connector = connectors.build_connector(
        "jira",
        {"base_url": "https://j.example", "email": "b@x",
         "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "p=1"},
    )
    assert isinstance(connector, connectors.JiraConnector)
    assert connector.api_token == "tok"

    monkeypatch.delenv("FLOWOPS_CONNECTOR_JIRA_API_TOKEN", raising=False)
    with pytest.raises(ValueError, match="not set"):
        connectors.build_connector(
            "jira",
            {"base_url": "https://j.example", "email": "b@x",
             "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "p=1"},
        )


def test_poll_all_connectors_survives_failures(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*":["j.example"]}')
    monkeypatch.delenv("FLOWOPS_CONNECTOR_JIRA_API_TOKEN", raising=False)
    created = client.post(
        "/connectors",
        json={"name": "Dead Jira", "connector_type": "jira",
              "config": {"base_url": "https://j.example", "email": "e",
                         "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "x"}},
        headers=ADMIN,
    )
    assert created.status_code == 201, created.text
    ingested = connectors.poll_all_connectors()
    assert ingested == 0
    with db.SessionLocal() as session:
        actions = [r.action for r in session.query(db.ExecutionLogRecord).all()]
    assert "connector.poll_failed" in actions


def test_connector_due_normalizes_naive_time_and_bad_backoff_state():
    record = db.ConnectorRecord(
        name="legacy",
        connector_type="generic_json",
        kind="polling",
        config_json='{"poll_interval": 30}',
        cursor_json='{"failures": "not-a-number"}',
        last_polled_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )

    assert connectors.connector_due(record, datetime.now()) is True


def test_tenant_scoped_rules_only_fire_for_their_tenant(client, monkeypatch):
    # Tenants must exist before a tenant-scoped rule can be created.
    with db.SessionLocal() as session:
        session.add(db.TenantRecord(key="acme", name="Acme", credential_ref="ACME"))
        session.add(db.TenantRecord(key="globex", name="Globex", credential_ref="GLOBEX"))
        session.commit()
    monkeypatch.setenv("FLOWOPS_TENANT_ACME_WEBHOOK_API_KEY", "acme-test-key")
    monkeypatch.setenv("FLOWOPS_TENANT_GLOBEX_WEBHOOK_API_KEY", "globex-test-key")
    monkeypatch.setenv("FLOWOPS_TENANT_ACME_NOTIFY_ALLOWED_HOSTS", "hooks.acme.example")
    _make_rule(
        client,
        name="acme-only",
        tenant_key="acme",
        event_type="*",
        predicate="1 == 1",
        notify_url="https://hooks.acme.example/trigger-hook",
    )

    other = client.post(
        "/events",
        json={"source": "generic", "type": "x", "id": "T-1", "tenant": "globex"},
        headers={"X-Tenant-Key": "globex", "X-API-Key": "globex-test-key"},
    ).json()["results"][0]
    assert other["triggers_fired"] == []

    mine = client.post(
        "/events",
        json={"source": "generic", "type": "x", "id": "T-2", "tenant": "acme"},
        headers={"X-Tenant-Key": "acme", "X-API-Key": "acme-test-key"},
    ).json()["results"][0]
    assert len(mine["triggers_fired"]) == 1


def test_sweep_expired_removes_stale_completed_records(client):
    """Retention sweep deletes records past the window, keeps fresh ones."""
    import datetime as dt
    import json as _json

    from src import idempotency

    def _record(key: str, state: str, age_hours: float) -> db.IdempotencyRecord:
        return db.IdempotencyRecord(
            key=key,
            ticket_id="res-1",
            owner_token=None if state == "completed" else "tok-" + key,
            resource_type=idempotency.SCOPE_TICKET,
            response_json=_json.dumps({"request_hash": "h", "state": state}),
            created_at=db.utcnow() - dt.timedelta(hours=age_hours),
        )

    with db.SessionLocal() as session:
        session.add_all(
            [
                _record("fresh-completed", "completed", 1),
                _record("stale-completed", "completed", 8 * 24),
                _record("stale-abandoned", "processing", 8 * 24),
                _record("recent-processing", "processing", 0.01),
            ]
        )
        session.commit()

        deleted = idempotency.sweep_expired(session)
        assert deleted == 2  # stale completed + stale abandoned reservation
        keys = {r.key for r in session.query(db.IdempotencyRecord).all()}
        assert keys == {"fresh-completed", "recent-processing"}


@pytest.mark.parametrize("payload", [
    {"events": {}},
    {"events": [None]},
    {"events": [{"type": "alert"}]},
    {"events": [{"id": "abc", "payload": ["invalid"]}]},
])
def test_connector_webhook_rejects_missing_stable_id_and_bad_shapes(client, payload):
    connector = client.post("/connectors", headers=ADMIN,
        json={"name": "Strict generic", "connector_type": "generic", "config": {}}).json()
    response = client.post(f"/connectors/{connector['id']}/webhook", json=payload)
    assert response.status_code == 422
    with db.SessionLocal() as session:
        assert session.query(db.EventRecord).count() == 0


def test_connector_edit_and_resume_preserve_or_reset_checkpoint(client, monkeypatch):
    import hashlib
    import json

    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*":["j.example"]}')
    payload = {
        "name": "Paged source", "connector_type": "jira",
        "config": {"base_url": "https://j.example", "email": "b@x",
                   "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "project=OPS"},
    }
    result = client.post("/connectors", json=payload, headers=ADMIN)
    assert result.status_code == 201, result.text
    connector_id = result.json()["id"]
    path = f"/connectors/{connector_id}"
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, connector_id)
        state = {"cursor": "opaque-page", "config_digest": hashlib.sha256(record.config_json.encode()).hexdigest(),
                 "failures": 5, "last_batch": 50}
        record.cursor_json = json.dumps(state)
        record.last_polled_at = db.utcnow()
        session.commit()

    reordered = dict(reversed(list(payload["config"].items())))
    renamed = {**payload, "name": "Renamed source", "config": reordered}
    assert client.put(path, json=renamed, headers=ADMIN).status_code == 200
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, connector_id)
        assert json.loads(record.cursor_json) == state
        assert record.last_polled_at is not None

    assert client.put(path, json={**renamed, "enabled": False}, headers=ADMIN).status_code == 200
    assert client.put(path, json=renamed, headers=ADMIN).status_code == 200
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, connector_id)
        assert record.last_polled_at is None
        assert json.loads(record.cursor_json) == {**state, "failures": 0}

    changed = {**renamed, "config": {**reordered, "jql": "project=NEW"}}
    assert client.put(path, json=changed, headers=ADMIN).status_code == 200
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, connector_id)
        assert record.cursor_json is None and record.last_polled_at is None
        assert connectors.connector_due(record, db.utcnow())
        logs = session.query(db.ExecutionLogRecord).filter_by(action="connector.updated").all()
        assert len(logs) == 4 and all(log.actor_subject for log in logs)
        assert all("opaque-page" not in (log.detail or "") for log in logs)


def test_restart_disabled_connector_replays_without_duplicate_events(client, monkeypatch):
    import json

    from src.auth import Actor
    from src.deps import _actor_from_header

    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*":["j.example"],"acme":["j.example"]}')
    with db.SessionLocal() as session:
        session.add(db.TenantRecord(key="acme", name="Acme", active=True))
        record = db.ConnectorRecord(name="Paged source", connector_type="jira", kind="polling",
                                    enabled=True, config_json="{}", tenant_key="acme")
        session.add(record)
        session.commit()
        connector_id = record.id

    calls = []

    class Paged:
        def fetch_page(self, session, cursor):
            calls.append(cursor)
            return [connectors.NormalizedEvent("jira", "issue_updated", "historical", {})], "opaque-next"

    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: Paged())
    assert connectors.poll_all_connectors(only_due=False) == 1
    restart = f"/connectors/{connector_id}/restart-scan"
    assert client.post(restart).status_code == 409
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, connector_id)
        assert json.loads(record.cursor_json)["cursor"] == "opaque-next"
        record.enabled = False
        session.commit()
    original_override = api.app.dependency_overrides.get(_actor_from_header)
    try:
        api.app.dependency_overrides[_actor_from_header] = lambda: Actor(
            "other-admin", ("automation.admin",), source="bearer", tenant_key="other")
        assert client.post(restart).status_code == 404
        api.app.dependency_overrides[_actor_from_header] = lambda: Actor(
            "acme-operator", ("automation.operator",), source="bearer", tenant_key="acme")
        assert client.post(restart).status_code == 403
        api.app.dependency_overrides[_actor_from_header] = lambda: Actor(
            "acme-admin", ("automation.admin",), source="bearer", tenant_key="acme")
        assert client.post(restart).status_code == 200
    finally:
        if original_override is None:
            api.app.dependency_overrides.pop(_actor_from_header, None)
        else:
            api.app.dependency_overrides[_actor_from_header] = original_override
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, connector_id)
        assert not record.enabled and record.cursor_json is None and record.last_polled_at is None
        audit = session.query(db.ExecutionLogRecord).filter_by(action="connector.scan_restarted").one()
        assert audit.actor_subject == "acme-admin" and "opaque-next" not in audit.detail
        record.enabled = True
        session.commit()
    assert connectors.poll_all_connectors(only_due=False) == 0
    assert calls == [None, None]
    with db.SessionLocal() as session:
        assert session.query(db.EventRecord).count() == 1

def test_restart_incremental_window_keeps_watermark_and_deduplicates(client, monkeypatch):
    import hashlib
    import json
    from datetime import datetime, timezone

    at = datetime(2026, 12, 12, 12, 15, tzinfo=timezone.utc)
    config = '{"incremental_polling":true}'
    with db.SessionLocal() as session:
        row = db.ConnectorRecord(name="Incremental", connector_type="jira", kind="polling", enabled=True,
                                 config_json=config)
        row.cursor_json = json.dumps({
            "watermark": "2026-12-12T12:00:00+00:00",
            "window_end": "2026-12-12T12:10:00+00:00",
            "cursor": "expired-token", "failures": 3,
            "config_digest": hashlib.sha256(config.encode()).hexdigest(),
        })
        session.add(row)
        session.commit()
        cid = row.id
    path = f"/connectors/{cid}/restart-window"
    assert client.post(path).status_code == 409
    with db.SessionLocal() as session:
        row = session.get(db.ConnectorRecord, cid)
        row.enabled = False
        session.commit()
    assert client.post(path).status_code == 200
    with db.SessionLocal() as session:
        row = session.get(db.ConnectorRecord, cid)
        state = connectors._poll_state(row)
        assert state["watermark"] == "2026-12-12T12:00:00+00:00"
        assert state["window_end"] == "2026-12-12T12:10:00+00:00"
        assert state["cursor"] is None and state["failures"] == 0 and not row.enabled
        audit = session.query(db.ExecutionLogRecord).filter_by(action="connector.window_restarted").one()
        assert audit.actor_subject and "expired-token" not in audit.detail
        row.enabled = True
        session.commit()
    seen = []

    class Paged:
        def fetch_page(self, session, cursor, *, window):
            seen.append((cursor, window))
            return [connectors.NormalizedEvent("jira", "issue_revision_observed", "stable-revision", {})], None

    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: Paged())
    assert connectors.poll_all_connectors(at, only_due=False) == 1
    assert seen[0][0] is None
    assert seen[0][1].end == datetime(2026, 12, 12, 12, 10, tzinfo=timezone.utc)
    assert connectors.poll_all_connectors(at, only_due=False) == 0
    with db.SessionLocal() as session:
        assert session.query(db.EventRecord).count() == 1

def test_console_connector_checkpoint_is_redacted_and_global_admin_only(client):
    import hashlib
    import json

    from src.auth import Actor
    from src.deps import _actor_from_header

    config = '{"incremental_polling":true,"legacy_private_value":"not-for-browser"}'
    with db.SessionLocal() as session:
        row = db.ConnectorRecord(name="Synthetic checkpoint", connector_type="jira", kind="polling",
                                 config_json=config, enabled=False)
        row.cursor_json = json.dumps({"watermark": "2026-12-12T12:00:00+00:00",
                                      "window_end": "2026-12-12T12:10:00+00:00", "cursor": "private-token",
                                      "config_digest": hashlib.sha256(config.encode()).hexdigest(), "failures": 2})
        session.add(row)
        session.commit()
        cid = row.id
    path = f"/connectors/{cid}/recover-window"
    original = api.app.dependency_overrides.get(_actor_from_header)

    def override(value):
        return lambda: value

    try:
        for actor in (Actor("operator", ("automation.operator",), source="bearer", tenant_key="a"),
                      Actor("tenant-admin", ("automation.admin",), source="bearer", tenant_key="a")):
            api.app.dependency_overrides[_actor_from_header] = override(actor)
            assert client.get("/connectors/status").status_code == 403
            assert client.post(path).status_code == 403
        api.app.dependency_overrides[_actor_from_header] = lambda: Actor("global-admin", ("automation.admin",), source="bearer")
        listed = client.get("/connectors/status")
        assert listed.status_code == 200 and listed.json()[0]["continuation_pending"]
        assert "private-token" not in listed.text and "not-for-browser" not in listed.text
        recovered = client.post(path)
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()["watermark"] == "2026-12-12T12:00:00+00:00"
        assert recovered.json()["window_end"] == "2026-12-12T12:10:00+00:00"
        assert not recovered.json()["enabled"] and not recovered.json()["continuation_pending"]
        assert "private-token" not in recovered.text and "not-for-browser" not in recovered.text
    finally:
        if original is None:
            api.app.dependency_overrides.pop(_actor_from_header, None)
        else:
            api.app.dependency_overrides[_actor_from_header] = original

@pytest.mark.parametrize("config,cursor", [
    ("{broken", "{}"),
    ("[]", "{}"),
    ('{"incremental_polling":true}', "{broken"),
    ('{"incremental_polling":true}', '{"cursor":123}'),
])
def test_console_checkpoint_corrupt_metadata_is_isolated(client, config, cursor):
    with db.SessionLocal() as session:
        row = db.ConnectorRecord(name="Damaged metadata", connector_type="jira", kind="polling",
                                 enabled=False, config_json=config, cursor_json=cursor)
        session.add(row)
        session.commit()
        cid = row.id
    response = client.get("/connectors/status", headers=ADMIN)
    assert response.status_code == 200, response.text
    assert response.json()[0]["checkpoint_valid"] is False
    assert response.json()[0]["watermark"] is None
    assert response.json()[0]["window_end"] is None
    assert client.post(f"/connectors/{cid}/recover-window", headers=ADMIN).status_code == 409


def test_incremental_resume_requires_explicit_recovery_of_damaged_checkpoint(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*":["j.example"]}')
    monkeypatch.setenv("FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "synthetic")
    payload = {
        "name": "Jira sandbox", "connector_type": "jira", "enabled": False,
        "config": {"base_url": "https://j.example", "email": "jira@example.test",
                   "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "project=OPS",
                   "incremental_polling": True, "track_updates": True, "provider_timezone": "UTC"},
    }
    created = client.post("/connectors", json=payload, headers=ADMIN)
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    raw = '{"cursor":123,"window_end":"2026-12-12T12:00:00+00:00"}'
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, cid)
        record.cursor_json = raw
        session.commit()

    path = f"/connectors/{cid}"
    status = client.get("/connectors/status", headers=ADMIN).json()[0]
    assert status["incremental"] is True and status["checkpoint_valid"] is False
    assert client.post(path + "/restart-window", headers=ADMIN).status_code == 409
    assert client.post(path + "/recover-window", headers=ADMIN).status_code == 409
    assert client.put(path, json={**payload, "enabled": True}, headers=ADMIN).status_code == 409
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, cid)
        assert record.cursor_json == raw and record.enabled is False

    assert client.post(path + "/restart-scan", headers=ADMIN).status_code == 200
    assert client.put(path, json={**payload, "enabled": True}, headers=ADMIN).status_code == 200
    assert client.get("/connectors/status", headers=ADMIN).json()[0]["checkpoint_valid"] is True


def test_slack_verification_requires_both_ingress_and_signature(client, monkeypatch):
    import hashlib
    import hmac
    import json
    import time

    signing = "synthetic-slack-signing"
    ingress = "synthetic-slack-ingress"
    monkeypatch.setenv("FLOWOPS_CONNECTOR_SLACK_SIGNING_SECRET", signing)
    monkeypatch.setenv("FLOWOPS_WEBHOOK_API_KEY", ingress)
    created = client.post("/connectors", json={
        "name": "Slack sandbox", "connector_type": "slack",
        "config": {"signing_secret_env": "FLOWOPS_CONNECTOR_SLACK_SIGNING_SECRET"},
    }, headers=ADMIN)
    assert created.status_code == 201, created.text
    path = f"/connectors/{created.json()['id']}/webhook"
    now = int(time.time())

    def send(payload, stamp=now, key=ingress, secret=signing):
        body = json.dumps(payload).encode()
        signature = hmac.new(secret.encode(), b"v0:" + str(stamp).encode() + b":" + body, hashlib.sha256).hexdigest()
        return client.post(path, content=body, headers={
            "Content-Type": "application/json", "X-API-Key": key,
            "X-Slack-Request-Timestamp": str(stamp), "X-Slack-Signature": "v0=" + signature,
        })

    challenge = {"type": "url_verification", "challenge": "synthetic-challenge"}
    assert send(challenge, key="wrong").status_code == 401
    assert send(challenge, secret="wrong").status_code == 401
    assert send(challenge, stamp=now - 600).status_code == 401
    assert send({"type": "url_verification", "challenge": []}).status_code == 422
    accepted = send(challenge)
    assert accepted.status_code == 200 and accepted.text == "synthetic-challenge"
    assert accepted.headers["content-type"].startswith("text/plain")
    with db.SessionLocal() as session:
        assert session.query(db.EventRecord).count() == 0

    message = {"type": "event_callback", "event_id": "Ev1", "event": {
        "type": "message", "ts": "123.456", "channel": "C1", "text": "Synthetic message",
    }}
    first, second = send(message), send(message)
    assert first.status_code == second.status_code == 201
    assert first.json()["results"][0]["duplicate"] is False
    assert second.json()["results"][0]["duplicate"] is True
    with db.SessionLocal() as session:
        assert session.query(db.EventRecord).count() == 1


def test_jira_expired_token_recovery_preserves_frozen_window_and_delayed_updates(client, monkeypatch):
    import hashlib
    import json

    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*":["j.example"]}')
    monkeypatch.setenv("FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "synthetic")
    payload = {
        "name": "Jira sandbox", "connector_type": "jira", "enabled": True,
        "config": {"base_url": "https://j.example", "email": "jira@example.test",
                   "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "project=OPS",
                   "incremental_polling": True, "track_updates": True, "provider_timezone": "UTC"},
    }
    created = client.post("/connectors", json=payload, headers=ADMIN)
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    path = f"/connectors/{cid}"
    at = datetime(2026, 12, 12, 12, 12, tzinfo=timezone.utc)
    with db.SessionLocal() as session:
        row = session.get(db.ConnectorRecord, cid)
        row.cursor_json = json.dumps({
            "watermark": "2026-12-12T12:00:00+00:00",
            "config_digest": hashlib.sha256(row.config_json.encode()).hexdigest(),
        })
        session.commit()

    def issue(identity, minute):
        return {"id": identity, "fields": {"updated": f"2026-12-12T12:{minute}:00+0000"}}

    def page(rows, token=None):
        return {"issues": rows, "isLast": token is None, **({"nextPageToken": token} if token else {})}

    pages = [
        (200, page([issue("42", "03")], "expired-page")),
        (400, {"errorMessages": ["synthetic expired token"]}),
        (200, page([issue("42", "03")], "fresh-page")),
        (200, page([issue("43", "05")])),
        (200, page([issue("43", "05"), issue("44", "07"), issue("42", "10")])),
    ]
    queries = []

    def get(url, **kwargs):
        assert url == "https://j.example/rest/api/3/search/jql"
        assert kwargs["allow_redirects"] is False
        queries.append(kwargs["params"])
        status, body = pages.pop(0)
        response = connectors.requests.Response()
        response.status_code = status
        response._content = json.dumps(body).encode()
        response._content_consumed = True
        return response

    def checkpoint():
        with db.SessionLocal() as session:
            return connectors._poll_state(session.get(db.ConnectorRecord, cid))

    monkeypatch.setattr(connectors.requests, "get", get)
    assert connectors.poll_all_connectors(at, only_due=False) == 1
    assert connectors.poll_all_connectors(at + timedelta(minutes=1), only_due=False) == 0
    failed = checkpoint()
    assert failed["cursor"] == "expired-page" and failed["failures"] == 1
    assert failed["watermark"] == "2026-12-12T12:00:00+00:00"
    assert failed["window_end"] == "2026-12-12T12:10:00+00:00"
    assert client.put(path, json={**payload, "enabled": False}, headers=ADMIN).status_code == 200
    recovered = client.post(path + "/recover-window", headers=ADMIN)
    assert recovered.status_code == 200 and "expired-page" not in recovered.text
    assert client.put(path, json=payload, headers=ADMIN).status_code == 200
    assert connectors.poll_all_connectors(at + timedelta(minutes=30), only_due=False) == 0
    assert connectors.poll_all_connectors(at + timedelta(minutes=31), only_due=False) == 1
    assert checkpoint()["watermark"] == "2026-12-12T12:10:00+00:00"
    assert connectors.poll_all_connectors(at + timedelta(minutes=33), only_due=False) == 2
    assert checkpoint()["watermark"] == "2026-12-12T12:43:00+00:00"
    assert queries[1]["nextPageToken"] == "expired-page"
    assert "nextPageToken" not in queries[2]
    assert queries[3]["nextPageToken"] == "fresh-page"
    assert len({query["jql"] for query in queries[:4]}) == 1
    assert 'updated >= "2026/12/12 12:05"' in queries[4]["jql"]
    assert not pages
    with db.SessionLocal() as session:
        assert session.query(db.EventRecord).count() == 4
