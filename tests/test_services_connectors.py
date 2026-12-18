"""Characterization tests for the connector/trigger service surface.

These pin the behavior of ``src/services/connectors.py``: pure validation
errors, fingerprint stability, ingestion dedupe, rule scoping/idempotency,
poll backoff, and outbox delivery revalidation. Written against the
pre-extraction owner (``src.connectors``) and repointed with the move.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from src import db
from src.services import connectors


@pytest.fixture
def fresh_db(tmp_path):
    db.use_database(f"sqlite:///{tmp_path / 'svc-connectors.db'}")
    db._ensure_tables()


def _event(**overrides):
    defaults = dict(
        source="jira",
        event_type="issue_updated",
        external_id="ISSUE-1",
        payload={"key": "OPS-1"},
        tenant_key=None,
        title="Jira OPS-1",
        description="",
        connector_id=None,
    )
    defaults.update(overrides)
    return connectors.NormalizedEvent(**defaults)


def test_fingerprint_is_stable_and_scope_sensitive(fresh_db):
    first = _event().fingerprint()
    assert first == _event().fingerprint()
    assert first.startswith("v2:")
    assert first != _event(external_id="ISSUE-2").fingerprint()
    assert first != _event(tenant_key="tenant-a").fingerprint()


def test_trigger_context_envelope_fields_win_over_payload(fresh_db):
    event = _event(payload={"source": "spoofed", "custom": 1})
    context = event.trigger_context()
    assert context["source"] == "jira"  # envelope cannot be spoofed
    assert context["custom"] == 1  # payload keys still available


def test_validate_connector_config_requires_managed_env_reference(monkeypatch):
    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*": ["j.example"]}')
    config = {"base_url": "https://j.example", "email": "e", "api_token_env": "x", "jql": "x"}
    with pytest.raises(ValueError, match="server-managed"):
        connectors.validate_connector_config("jira", config)
    config["api_token_env"] = "FLOWOPS_CONNECTOR_JIRA_API_TOKEN"
    connectors.validate_connector_config("jira", config)  # no raise


def test_validate_connector_config_enforces_https_and_allowlist(monkeypatch):
    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*": ["j.example"]}')
    base = {"email": "e", "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "x"}
    with pytest.raises(ValueError, match="HTTPS"):
        connectors.validate_connector_config("jira", {"base_url": "http://j.example", **base})
    with pytest.raises(ValueError, match="not approved"):
        connectors.validate_connector_config("jira", {"base_url": "https://other.example", **base})


def test_build_connector_resolves_env_secret_and_fails_closed(monkeypatch):
    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*": ["j.example"]}')
    monkeypatch.setenv("FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "tok")
    config = {"base_url": "https://j.example", "email": "e",
              "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "project = OPS"}
    connector = connectors.build_connector("jira", config)
    assert isinstance(connector, connectors.JiraConnector)
    assert connector.api_token == "tok"
    monkeypatch.delenv("FLOWOPS_CONNECTOR_JIRA_API_TOKEN")
    with pytest.raises(ValueError, match="not set"):
        connectors.build_connector("jira", config)


def test_ingest_event_dedupes_and_fires_notify_rule_once(fresh_db):
    session = db.SessionLocal()
    try:
        session.add(db.TriggerRuleRecord(
            name="notify-on-issue", source="", event_type="issue_updated",
            predicate="True", action_type="notify", notify_url="https://hooks.example/x",
            enabled=True,
        ))
        session.commit()
        first = connectors.ingest_event(session, _event())
        second = connectors.ingest_event(session, _event())
        assert first["duplicate"] is False
        assert len(first["triggers_fired"]) == 1
        assert first["triggers_fired"][0]["ok"] is True
        assert second["duplicate"] is True
        assert second["triggers_fired"] == []
        assert session.query(db.NotificationOutboxRecord).count() == 1
        rule = session.query(db.TriggerRuleRecord).one()
        assert rule.fired_count == 1
    finally:
        session.close()


def test_evaluate_triggers_skips_other_tenant_rules(fresh_db):
    session = db.SessionLocal()
    try:
        session.add(db.TriggerRuleRecord(
            name="tenant-a-only", source="", event_type="issue_updated",
            predicate="True", action_type="notify", notify_url="https://hooks.example/x",
            enabled=True, tenant_key="tenant-a",
        ))
        session.commit()
        fired = connectors.evaluate_triggers(session, _event(tenant_key="tenant-b"), db.EventRecord(
            source="jira", event_type="issue_updated", external_id="ISSUE-1",
            fingerprint="v2:x", payload_json="{}",
        ))
        assert fired == []
    finally:
        session.close()


def test_ingest_event_rejects_oversized_payload(fresh_db):
    session = db.SessionLocal()
    try:
        with pytest.raises(HTTPException) as excinfo:
            connectors.ingest_event(session, _event(payload={"blob": "x" * 65536}))
        assert excinfo.value.status_code == 413
    finally:
        session.close()


def test_connector_due_applies_exponential_backoff(fresh_db):
    record = db.ConnectorRecord(
        name="backoff", connector_type="generic_json", kind="polling",
        config_json='{"poll_interval": 30}',
        cursor_json='{"failures": 2, "last_batch": 0}',
        last_polled_at=datetime.now(timezone.utc) - timedelta(seconds=90),
    )
    now = datetime.now(timezone.utc)
    assert connectors.connector_due(record, now) is False  # 30 * 2**2 = 120s
    record.cursor_json = '{"failures": 0, "last_batch": 0}'
    assert connectors.connector_due(record, now) is True


def test_deliver_outbox_notification_revalidates_trigger_destinations(fresh_db, monkeypatch):
    session = db.SessionLocal()
    try:
        # No tenant credential/allowlist configured -> revalidation fails closed.
        result = connectors.deliver_outbox_notification(
            "https://hooks.example/x", {"event": "trigger.fired", "tenant": "acme"},
            session,
        )
        assert result.success is False
        assert result.attempts == 1
        assert "credential reference" in (result.last_error or "")
        # Plain (non-trigger) payloads skip revalidation and go straight out.
        delivered = {}
        from src import notify

        def fake_deliver(url, payload, *, max_attempts=1, **kwargs):
            delivered["url"] = url
            return notify.DeliveryResult(success=True, attempts=1, last_error=None)

        monkeypatch.setattr(notify, "deliver_webhook", fake_deliver)
        ok = connectors.deliver_outbox_notification(
            "https://hooks.example/x", {"event": "other"}, session,
        )
        assert ok.success is True
        assert delivered["url"] == "https://hooks.example/x"
    finally:
        session.close()


class _PollResponse:
    def __init__(self, chunks, status=200):
        self.chunks = chunks
        self.status_code = status
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def raise_for_status(self):
        pass

    def iter_content(self, **_):
        yield from self.chunks


@pytest.mark.parametrize("response, message", [
    (_PollResponse([b'{"issues":[]}'], 302), "not successful"),
    (_PollResponse([b"x" * (connectors.MAX_POLL_RESPONSE_BYTES + 1)]), "size limit"),
    (_PollResponse([b'{"issues":{}}']), "page shape"),
    (_PollResponse([b'{"issues":[null]}']), "invalid or excessive"),
    (_PollResponse([b'{"issues":[{"id":"42","id":"43"}]}']), "Duplicate JSON member"),
    (_PollResponse([b'{"issues":[],"issues":[]}']), "Duplicate JSON member"),
    (_PollResponse([b'{"issues":[{"value":NaN}]}']), "Non-finite JSON"),
    (_PollResponse([b'{"issues":[{"value":1e999}]}']), "Non-finite JSON"),
    (_PollResponse([b'{"issues":[{"value":-1e999}]}']), "Non-finite JSON"),
])
def test_poll_response_is_bounded_and_closed(response, message):
    with pytest.raises(ValueError, match=message):
        connectors._read_poll_records(response, "issues")
    assert response.closed


def test_poll_response_success_is_closed():
    response = _PollResponse([b'{"issues":[{"id":"42"}]}'])
    assert connectors._read_poll_records(response, "issues") == [{"id": "42"}]
    assert response.closed


def test_jira_continuation_token_and_existing_identity(monkeypatch):
    import json

    calls = []
    pages = [
        {"issues": [{"id": "42", "fields": {}}], "isLast": False, "nextPageToken": "page-two"},
        {"issues": [{"id": "43", "fields": {}}], "isLast": True},
    ]

    def get(url, **kwargs):
        calls.append((url, kwargs))
        return _PollResponse([json.dumps(pages.pop(0)).encode()])

    monkeypatch.setattr(connectors.requests, "get", get)
    connector = connectors.JiraConnector("https://jira.example", "test", "test", "project = OPS")
    first, cursor = connector.fetch_page(None, None)
    second, end = connector.fetch_page(None, cursor)
    assert [first[0].external_id, second[0].external_id] == ["42", "43"]
    assert cursor == "page-two" and end is None
    assert calls[0][0].endswith("/rest/api/3/search/jql")
    assert calls[1][1]["params"]["nextPageToken"] == cursor
    assert calls[1][1]["allow_redirects"] is False


def test_servicenow_keyset_page(monkeypatch):
    import json

    calls = []
    rows = [{"sys_id": f"{i:032x}", "number": f"INC{i}"} for i in range(1, 51)]

    def get(url, **kwargs):
        calls.append(kwargs["params"])
        return _PollResponse([json.dumps({"result": rows if len(calls) == 1 else []}).encode()])

    monkeypatch.setattr(connectors.requests, "get", get)
    connector = connectors.ServiceNowConnector("https://snow.example", "test", "test")
    first, cursor = connector.fetch_page(None, None)
    assert len(first) == 50 and first[0].external_id == "INC1"
    assert cursor == f"{50:032x}"
    assert connector.fetch_page(None, cursor) == ([], None)
    assert calls[1]["sysparm_query"] == f"sys_id>{cursor}^ORDERBYsys_id"


def test_jira_revision_mode_preserves_legacy_identity_and_dedupes_observed_versions(monkeypatch):
    import json

    def page(updated):
        return _PollResponse([json.dumps({
            "issues": [{"id": "42", "fields": {"updated": updated}}],
            "isLast": True,
        }).encode()])

    old = "2026-11-28T01:02:03.000+0000"
    new = "2026-11-28T01:02:04.000+0000"
    monkeypatch.setattr(connectors.requests, "get", lambda *a, **kw: page(old))
    legacy = connectors.JiraConnector("https://jira.example", "test", "test", "project = OPS")
    tracked = connectors.JiraConnector("https://jira.example", "test", "test", "project = OPS", track_updates=True)
    assert legacy.fetch_page(None, None)[0][0].external_id == "42"
    first = tracked.fetch_page(None, None)[0][0]
    assert first.event_type == "issue_revision_observed"
    assert first.fingerprint() == tracked.fetch_page(None, None)[0][0].fingerprint()
    monkeypatch.setattr(connectors.requests, "get", lambda *a, **kw: page(new))
    second = tracked.fetch_page(None, None)[0][0]
    assert first.fingerprint() != second.fingerprint()
    assert second.payload["object_id"] == "42"


def test_servicenow_revision_mode_distinguishes_same_second_updates(monkeypatch):
    import json

    row = {"sys_id": "a" * 32, "number": "INC42", "sys_updated_on": "2026-11-28 01:02:03", "sys_mod_count": "2"}
    monkeypatch.setattr(connectors.requests, "get", lambda *a, **kw: _PollResponse([json.dumps({"result": [row]}).encode()]))
    tracked = connectors.ServiceNowConnector("https://snow.example", "test", "test", track_updates=True)
    first = tracked.fetch_page(None, None)[0][0]
    row["sys_mod_count"] = "3"
    second = tracked.fetch_page(None, None)[0][0]
    assert first.event_type == "incident_revision_observed"
    assert first.fingerprint() != second.fingerprint()
    assert second.fingerprint() == tracked.fetch_page(None, None)[0][0].fingerprint()
    row.pop("sys_mod_count")
    with pytest.raises(ValueError, match="revision"):
        tracked.fetch_page(None, None)


def test_incremental_window_is_frozen_and_never_moves_backwards():
    at = datetime(2026, 12, 12, 12, 8, 45, tzinfo=timezone.utc)
    watermark = "2026-12-12T12:00:00+00:00"
    window = connectors._incremental_window({"watermark": watermark}, at)
    assert window.start == datetime(2026, 12, 12, 11, 55, tzinfo=timezone.utc)
    assert window.end == datetime(2026, 12, 12, 12, 6, tzinfo=timezone.utc)
    assert connectors._incremental_window(
        {"watermark": watermark, "window_end": window.end.isoformat(), "cursor": "next"},
        at + timedelta(hours=1),
    ) == window
    assert connectors._incremental_window({"watermark": watermark}, at - timedelta(hours=1)) is None
    with pytest.raises(ValueError, match="missing its window"):
        connectors._incremental_window({"cursor": "next"}, at)
    for bad in (123, "2026-12-12T12:00:01+00:00", "2026-12-12T12:00:00"):
        with pytest.raises(ValueError, match="watermark"):
            connectors._incremental_window({"watermark": bad}, at)
    with pytest.raises(ValueError, match="Invalid incremental polling window"):
        connectors._incremental_window({"watermark": watermark, "window_end": watermark}, at)


@pytest.mark.parametrize("config, message", [
    ({"incremental_polling": "true"}, "boolean"),
    ({"incremental_polling": True}, "track_updates"),
    ({"incremental_polling": True, "track_updates": True, "provider_timezone": "Asia/Manila"}, "timezone"),
    ({"incremental_polling": True, "track_updates": True, "provider_timezone": "UTC", "jql": "project=OPS ORDER BY updated"}, "ORDER BY"),
])
def test_incremental_config_requires_explicit_safe_provider_settings(config, message):
    base = {"base_url": "https://j.example", "email": "e", "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "project=OPS"}
    with pytest.raises(ValueError, match=message):
        connectors.validate_connector_config(
            "jira", {**base, **config}, environ={"FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON": '{"*":["j.example"]}'},
        )


def test_incremental_provider_queries_and_response_bounds(monkeypatch):
    import json

    start = datetime(2026, 12, 12, 11, 55, tzinfo=timezone.utc)
    end = datetime(2026, 12, 12, 12, 6, tzinfo=timezone.utc)
    window = connectors.PollWindow(start, end)
    calls = []
    row = {"id": "42", "fields": {"updated": "2026-12-12T12:00:00+0000"}}

    def jira_get(url, **kwargs):
        calls.append(kwargs["params"])
        return _PollResponse([json.dumps({"issues": [row], "isLast": True}).encode()])

    monkeypatch.setattr(connectors.requests, "get", jira_get)
    jira = connectors.JiraConnector("https://j.example", "e", "t", "project=OPS OR project=IT", track_updates=True)
    events, cursor = jira.fetch_page(None, None, window=window)
    assert events[0].event_type == "issue_revision_observed" and cursor is None
    assert calls[-1]["jql"] == (
        '(project=OPS OR project=IT) AND updated < "2026/12/12 12:06" '
        'AND updated >= "2026/12/12 11:55" ORDER BY updated ASC, key ASC'
    )
    row["fields"]["updated"] = "2026-12-12T12:06:00+0000"
    with pytest.raises(ValueError, match="outside the polling window"):
        jira.fetch_page(None, None, window=window)

    record = {"sys_id": "a" * 32, "number": "INC1", "sys_mod_count": "2", "sys_updated_on": "2026-12-12 12:00:00"}
    pages = [[record], []]

    def snow_get(url, **kwargs):
        calls.append(kwargs["params"])
        return _PollResponse([json.dumps({"result": pages.pop(0)}).encode()])

    monkeypatch.setattr(connectors.requests, "get", snow_get)
    snow = connectors.ServiceNowConnector("https://s.example", "e", "t", track_updates=True)
    events, cursor = snow.fetch_page(None, None, window=window)
    assert events[0].event_type == "incident_revision_observed" and cursor == record["sys_id"]
    assert snow.fetch_page(None, cursor, window=window) == ([], None)
    assert calls[-1]["sysparm_query"] == (
        "sys_updated_on<2026-12-12 12:06:00^sys_updated_on>=2026-12-12 11:55:00^"
        f"sys_id>{cursor}^ORDERBYsys_id"
    )
    assert calls[-1]["sysparm_display_value"] == "false"


def test_incremental_poll_persists_window_until_all_pages_ingested(fresh_db, monkeypatch):

    at = datetime(2026, 12, 12, 12, 8, tzinfo=timezone.utc)
    with db.SessionLocal() as session:
        record = db.ConnectorRecord(name="Incremental", connector_type="jira", kind="polling", enabled=True,
                                    config_json='{"incremental_polling":true}')
        session.add(record)
        session.commit()
        record_id = record.id
    calls = []
    fail = True

    class Paged:
        def fetch_page(self, session, cursor, *, window):
            calls.append((cursor, window))
            if cursor is None:
                return [_event(external_id="one"), _event(external_id="two")], "next"
            return [_event(external_id="three")], None

    real = connectors.ingest_event

    def flaky(session, event):
        nonlocal fail
        if event.external_id == "two" and fail:
            fail = False
            raise RuntimeError("synthetic failure")
        return real(session, event)

    def checkpoint():
        with db.SessionLocal() as session:
            return connectors._poll_state(session.get(db.ConnectorRecord, record_id))

    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: Paged())
    monkeypatch.setattr(connectors, "ingest_event", flaky)
    assert connectors.poll_all_connectors(at, only_due=False) == 1
    assert checkpoint()["window_end"] == "2026-12-12T12:06:00+00:00"
    assert "watermark" not in checkpoint() and checkpoint()["cursor"] is None
    assert connectors.poll_all_connectors(at + timedelta(minutes=1), only_due=False) == 1
    assert checkpoint()["cursor"] == "next"
    assert connectors.poll_all_connectors(at + timedelta(minutes=2), only_due=False) == 1
    state = checkpoint()
    assert state["watermark"] == "2026-12-12T12:06:00+00:00" and "window_end" not in state
    assert calls[0][1] == calls[1][1] == calls[2][1]
    assert connectors.poll_all_connectors(at + timedelta(minutes=3), only_due=False) == 0
    assert calls[-1][1].start == datetime(2026, 12, 12, 12, 1, tzinfo=timezone.utc)
    assert calls[-1][1].end == datetime(2026, 12, 12, 12, 9, tzinfo=timezone.utc)

@pytest.mark.parametrize("key,value", [
    ("watermark_overlap_minutes", 4), ("watermark_overlap_minutes", 1441),
    ("watermark_overlap_minutes", True), ("watermark_lag_minutes", 1),
    ("watermark_lag_minutes", 61), ("watermark_lag_minutes", "5"),
])
def test_incremental_window_config_bounds(key, value):
    config = {"incremental_polling": True, "track_updates": True, "provider_timezone": "UTC", key: value}
    with pytest.raises(ValueError, match=key):
        connectors.validate_connector_config("jira", config)


def test_incremental_configurable_overlap_and_lag():
    watermark = "2026-12-12T12:00:00+00:00"
    at = datetime(2026, 12, 12, 12, 15, 35, tzinfo=timezone.utc)
    window = connectors._incremental_window(
        {"watermark": watermark}, at, overlap_minutes=60, lag_minutes=10,
    )
    assert window.start == datetime(2026, 12, 12, 11, 0, tzinfo=timezone.utc)
    assert window.end == datetime(2026, 12, 12, 12, 5, tzinfo=timezone.utc)
    window.check(window.start)
    with pytest.raises(ValueError, match="outside"):
        window.check(window.end)
    assert connectors._incremental_window(
        {"watermark": watermark}, at - timedelta(minutes=5), overlap_minutes=60, lag_minutes=10,
    ) is None


def test_incremental_first_fetch_failure_freezes_window(fresh_db, monkeypatch):
    at = datetime(2026, 12, 12, 12, 15, tzinfo=timezone.utc)
    with db.SessionLocal() as session:
        record = db.ConnectorRecord(name="First failure", connector_type="jira", kind="polling", enabled=True,
                                    config_json='{"incremental_polling":true,"watermark_lag_minutes":10}')
        session.add(record)
        session.commit()
        record_id = record.id
    calls = []

    class Paged:
        def fetch_page(self, session, cursor, *, window):
            calls.append((cursor, window))
            if len(calls) == 1:
                raise RuntimeError("synthetic first page failure")
            return [_event(external_id="new-revision")], None

    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: Paged())
    assert connectors.poll_all_connectors(at, only_due=False) == 0
    with db.SessionLocal() as session:
        state = connectors._poll_state(session.get(db.ConnectorRecord, record_id))
        assert state["window_end"] == "2026-12-12T12:05:00+00:00"
        assert state["cursor"] is None and state["failures"] == 1
        assert "watermark" not in state
    assert connectors.poll_all_connectors(at + timedelta(hours=1), only_due=False) == 1
    assert calls[0] == calls[1]
    with db.SessionLocal() as session:
        state = connectors._poll_state(session.get(db.ConnectorRecord, record_id))
        assert state["watermark"] == "2026-12-12T12:05:00+00:00"
        assert "window_end" not in state and state["failures"] == 0


@pytest.mark.parametrize("reference,expected", [
    ({"value": "a" * 32, "link": "https://snow.example/api/now/table/sys_user/example"}, "a" * 32),
    ("a" * 32, "a" * 32), ("", None), (None, None),
])
def test_servicenow_reference_fields_do_not_break_incremental_pages(monkeypatch, reference, expected):
    import json

    row = {"sys_id": "b" * 32, "number": "INC42", "sys_updated_on": "2026-12-12 12:00:00",
           "sys_mod_count": "2", "assigned_to": reference}
    monkeypatch.setattr(connectors.requests, "get",
                        lambda *a, **kw: _PollResponse([json.dumps({"result": [row]}).encode()]))
    adapter = connectors.ServiceNowConnector("https://snow.example", "test", "test", track_updates=True)
    window = connectors.PollWindow(datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
                                   datetime(2026, 12, 12, 12, 1, tzinfo=timezone.utc))
    events, cursor = adapter.fetch_page(None, None, window=window)
    assert cursor == row["sys_id"]
    assert events[0].payload["assigned_to"] == expected


def test_servicenow_short_pages_preserve_checkpoint_and_replay_delayed_records(fresh_db, monkeypatch):
    import json

    at = datetime(2026, 12, 12, 12, 12, tzinfo=timezone.utc)
    with db.SessionLocal() as session:
        row = db.ConnectorRecord(
            name="Short ServiceNow pages", connector_type="servicenow", kind="polling",
            enabled=True, config_json='{"incremental_polling":true}',
        )
        session.add(row)
        session.commit()
        cid = row.id

    def incident(key, minute, version=1):
        return {"sys_id": f"{key:032x}", "number": f"INC{key}",
                "sys_updated_on": f"2026-12-12 12:{minute:02d}:00", "sys_mod_count": str(version)}

    pages = [
        [incident(2, 6)],
        [incident(3, 10)],
        [incident(3, 7)],
        [],
        [incident(1, 5), incident(2, 6), incident(3, 7, 2), incident(4, 10)],
        [],
    ]
    queries = []

    def get(url, **kwargs):
        assert url.endswith("/api/now/table/incident")
        queries.append(kwargs["params"]["sysparm_query"])
        return _PollResponse([json.dumps({"result": pages.pop(0)}).encode()])

    def checkpoint():
        with db.SessionLocal() as session:
            return connectors._poll_state(session.get(db.ConnectorRecord, cid))

    adapter = connectors.ServiceNowConnector("https://snow.example", "test", "test", track_updates=True)
    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: adapter)
    monkeypatch.setattr(connectors.requests, "get", get)
    assert connectors.poll_all_connectors(at, only_due=False) == 1
    first = checkpoint()
    assert first["cursor"] == f"{2:032x}"
    assert first["window_end"] == "2026-12-12T12:10:00+00:00"
    assert "watermark" not in first
    assert connectors.poll_all_connectors(at + timedelta(minutes=1), only_due=False) == 0
    failed = checkpoint()
    assert failed["cursor"] == first["cursor"]
    assert failed["window_end"] == first["window_end"] and failed["failures"] == 1
    assert connectors.poll_all_connectors(at + timedelta(minutes=2), only_due=False) == 1
    assert "watermark" not in checkpoint()
    assert connectors.poll_all_connectors(at + timedelta(minutes=3), only_due=False) == 0
    assert checkpoint()["watermark"] == first["window_end"]
    assert connectors.poll_all_connectors(at + timedelta(minutes=4), only_due=False) == 3
    assert checkpoint()["watermark"] == first["window_end"]
    assert connectors.poll_all_connectors(at + timedelta(minutes=5), only_due=False) == 0
    assert checkpoint()["watermark"] == "2026-12-12T12:14:00+00:00"
    assert queries[1] == queries[2]
    assert "sys_updated_on>=2026-12-12 12:05:00" in queries[4]
    assert f"sys_id>{4:032x}" in queries[5]
    assert not pages
    with db.SessionLocal() as session:
        assert session.query(db.EventRecord).count() == 5


@pytest.mark.parametrize("provider", ["jira", "servicenow"])
@pytest.mark.parametrize("raw", [
    "{broken",
    "[]",
    '{"cursor":123}',
    '{"cursor":"next","watermark":"2026-12-12T12:00:00+00:00"}',
    '{"watermark":"2026-12-12T12:00:00+00:00","config_digest":"wrong"}',
    '{"window_end":"2026-12-12T12:00:00+00:00","window_end":null}',
    '{"failures":1e999}',
])
def test_corrupt_incremental_checkpoint_is_not_silently_replaced(fresh_db, monkeypatch, provider, raw):
    at = datetime(2026, 12, 12, 12, 15, tzinfo=timezone.utc)
    with db.SessionLocal() as session:
        record = db.ConnectorRecord(
            name="Damaged incremental checkpoint", connector_type=provider, kind="polling",
            enabled=True, config_json='{"incremental_polling":true}', cursor_json=raw,
        )
        session.add(record)
        session.commit()
        record_id = record.id

    def unexpected(*args, **kwargs):
        pytest.fail("A corrupt checkpoint must not construct a provider or fetch pages")

    monkeypatch.setattr(connectors, "build_connector", unexpected)
    assert connectors.poll_all_connectors(at, only_due=False) == 0
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, record_id)
        assert record.cursor_json == raw
        assert record.last_polled_at is not None
        assert session.query(db.EventRecord).count() == 0
        failures = session.query(db.ExecutionLogRecord).filter_by(action="connector.poll_failed").all()
        assert len(failures) == 1
        assert "InvalidIncrementalCheckpoint" in failures[0].detail
