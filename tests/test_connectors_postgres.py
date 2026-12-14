"""PostgreSQL connector concurrency regressions on disposable test database."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select

from src import db
from src.services import connectors

POSTGRES_URL = os.environ.get("FLOWOPS_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="FLOWOPS_TEST_POSTGRES_URL is not set")


@pytest.fixture
def database():
    db.use_database(POSTGRES_URL)
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    try:
        yield
    finally:
        db.Base.metadata.drop_all(bind=db.engine)


def test_concurrent_event_insert_returns_duplicate(database):
    gate = Barrier(2)
    event = connectors.NormalizedEvent("jira", "issue_updated", "42", {})
    def ingest(_):
        with db.SessionLocal() as session:
            gate.wait(timeout=10)
            result = connectors.ingest_event(session, event)
            session.commit()
            return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(ingest, range(2)))
    assert sorted(row["duplicate"] for row in results) == [False, True]
    assert len({row["event_id"] for row in results}) == 1
    with db.SessionLocal() as session:
        assert len(session.execute(select(db.EventRecord)).scalars().all()) == 1


def test_postgres_concurrent_poll_claims_fetch_once(database, monkeypatch):
    from datetime import datetime, timezone
    from threading import Event

    with db.SessionLocal() as session:
        session.add(db.ConnectorRecord(name="Synthetic polling source", connector_type="jira",
            kind="polling", enabled=True, config_json="{}"))
        session.commit()
    entered, release = Event(), Event()
    calls = []

    class FakeConnector:
        def fetch_events(self, session):
            calls.append(1)
            entered.set()
            assert release.wait(timeout=10)
            return [connectors.NormalizedEvent("jira", "issue_updated", "one", {})]

    monkeypatch.setattr(connectors, "build_connector", lambda *args, **kwargs: FakeConnector())
    at = datetime.now(timezone.utc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(connectors.poll_all_connectors, at)
        try:
            assert entered.wait(timeout=10)
            second = pool.submit(connectors.poll_all_connectors, at)
            assert second.result(timeout=10) == 0
        finally:
            release.set()
        assert first.result(timeout=10) == 1
    assert calls == [1]
    assert connectors.poll_all_connectors(at) == 0


def test_page_checkpoint_replays_after_partial_failure(database, monkeypatch):
    import json
    from datetime import datetime, timezone

    with db.SessionLocal() as session:
        record = db.ConnectorRecord(name="Paged", connector_type="jira", kind="polling",
            enabled=True, config_json="{}")
        session.add(record)
        session.commit()
        record_id = record.id
    calls = []

    class Paged:
        def fetch_page(self, session, cursor):
            calls.append(cursor)
            if cursor is None:
                return [connectors.NormalizedEvent("jira", "issue_updated", key, {}) for key in ("a", "b")], "next"
            return [connectors.NormalizedEvent("jira", "issue_updated", "c", {})], None

    real_ingest = connectors.ingest_event
    failed = False

    def flaky(session, event):
        nonlocal failed
        if event.external_id == "b" and not failed:
            failed = True
            raise RuntimeError("synthetic page failure")
        return real_ingest(session, event)

    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: Paged())
    monkeypatch.setattr(connectors, "ingest_event", flaky)
    at = datetime.now(timezone.utc)
    assert connectors.poll_all_connectors(at, only_due=False) == 1
    with db.SessionLocal() as session:
        assert json.loads(session.get(db.ConnectorRecord, record_id).cursor_json)["cursor"] is None
    assert connectors.poll_all_connectors(at, only_due=False) == 1
    with db.SessionLocal() as session:
        assert json.loads(session.get(db.ConnectorRecord, record_id).cursor_json)["cursor"] == "next"
    assert connectors.poll_all_connectors(at, only_due=False) == 1
    assert calls == [None, None, "next"]
    with db.SessionLocal() as session:
        assert json.loads(session.get(db.ConnectorRecord, record_id).cursor_json)["cursor"] is None
        assert len(session.execute(select(db.EventRecord)).scalars().all()) == 3


def test_postgres_config_edit_waits_for_poll_and_resets_checkpoint(database, monkeypatch):
    import json
    from datetime import datetime, timezone
    from threading import Event

    from fastapi.testclient import TestClient

    from src import api
    from src.auth import Actor
    from src.deps import _actor_from_header

    monkeypatch.setenv("FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON", '{"*":["j.example"]}')
    config = {"base_url": "https://j.example", "email": "b@x",
              "api_token_env": "FLOWOPS_CONNECTOR_JIRA_API_TOKEN", "jql": "project=OLD"}
    with db.SessionLocal() as session:
        record = db.ConnectorRecord(name="Paged", connector_type="jira", kind="polling",
                                    enabled=True, config_json=json.dumps(config))
        session.add(record)
        session.commit()
        connector_id = record.id
    entered, release, editing = Event(), Event(), Event()
    calls = []

    class Paged:
        def fetch_page(self, session, cursor):
            calls.append(cursor)
            entered.set()
            assert release.wait(timeout=10)
            return [connectors.NormalizedEvent("jira", "issue_updated", "existing", {})], "next"

    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: Paged())
    actor = Actor("connector-admin", ("automation.admin",), source="bearer")
    api.app.dependency_overrides[_actor_from_header] = lambda: actor
    try:
        with TestClient(api.app) as client, ThreadPoolExecutor(max_workers=2) as pool:
            def edit():
                editing.set()
                return client.put(f"/connectors/{connector_id}", json={
                    "name": "Paged", "connector_type": "jira",
                    "config": {**config, "jql": "project=NEW"}, "enabled": False,
                })

            poll = pool.submit(connectors.poll_all_connectors, datetime.now(timezone.utc))
            try:
                assert entered.wait(timeout=10)
                change = pool.submit(edit)
                assert editing.wait(timeout=10)
            finally:
                release.set()
            assert poll.result(timeout=20) == 1
            response = change.result(timeout=20)
            assert response.status_code == 200, response.text
        with db.SessionLocal() as session:
            record = session.get(db.ConnectorRecord, connector_id)
            assert record.enabled is False
            assert record.cursor_json is None and record.last_polled_at is None
            assert json.loads(record.config_json)["jql"] == "project=NEW"
            assert len(session.execute(select(db.EventRecord)).scalars().all()) == 1
        assert connectors.poll_all_connectors(only_due=False) == 0
        assert calls == [None]
    finally:
        api.app.dependency_overrides.pop(_actor_from_header, None)

@pytest.mark.parametrize("skew_hours", [-6, 6])
def test_postgres_connector_poll_backoff_uses_database_clock(database, monkeypatch, skew_hours):
    import json
    from datetime import datetime, timedelta

    from sqlalchemy import func

    with db.SessionLocal() as session:
        actual = session.execute(select(func.clock_timestamp())).scalar_one()
        record = db.ConnectorRecord(name="Clock test", connector_type="jira", kind="polling",
            enabled=True, config_json="{}", last_polled_at=actual)
        session.add(record)
        session.commit()
        record_id = record.id
    monkeypatch.setattr(db, "utcnow", lambda: actual + timedelta(hours=skew_hours))

    class SkewedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return actual + timedelta(hours=skew_hours)

    monkeypatch.setattr(connectors, "datetime", SkewedClock)
    calls = []

    class Failing:
        def fetch_events(self, session):
            calls.append(1)
            raise RuntimeError("synthetic failure")

    monkeypatch.setattr(connectors, "build_connector", lambda *args, **kwargs: Failing())
    assert connectors.poll_all_connectors() == 0
    assert calls == []
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, record_id)
        record.last_polled_at = actual - timedelta(days=1)
        session.commit()
    assert connectors.poll_all_connectors() == 0
    assert calls == [1]
    with db.SessionLocal() as session:
        record = session.get(db.ConnectorRecord, record_id)
        assert actual <= record.last_polled_at <= session.execute(select(func.clock_timestamp())).scalar_one()
        assert json.loads(record.cursor_json)["failures"] == 1
    assert connectors.poll_all_connectors() == 0
    assert calls == [1]

@pytest.mark.parametrize("provider", ["jira", "servicenow"])
def test_postgres_incremental_window_survives_concurrent_poll_and_failure(database, monkeypatch, provider):
    from datetime import datetime, timedelta, timezone
    from threading import Event

    at = datetime(2026, 12, 12, 12, 8, tzinfo=timezone.utc)
    with db.SessionLocal() as session:
        row = db.ConnectorRecord(name="Window", connector_type=provider, kind="polling", enabled=True,
                                 config_json='{"incremental_polling":true}')
        session.add(row)
        session.commit()
        record_id = row.id
    entered, release = Event(), Event()
    seen = []

    class Paged:
        def fetch_page(self, session, cursor, *, window):
            seen.append((cursor, window))
            if len(seen) == 1:
                entered.set()
                assert release.wait(timeout=10)
                return [connectors.NormalizedEvent(provider, "revision", "first", {})], "next"
            if len(seen) == 2:
                raise RuntimeError("synthetic provider failure")
            return [connectors.NormalizedEvent(provider, "revision", "second", {})], None

    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: Paged())
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(connectors.poll_all_connectors, at)
        try:
            assert entered.wait(timeout=10)
            assert pool.submit(connectors.poll_all_connectors, at).result(timeout=10) == 0
        finally:
            release.set()
        assert first.result(timeout=10) == 1
    assert connectors.poll_all_connectors(at + timedelta(minutes=10), only_due=False) == 0
    with db.SessionLocal() as session:
        state = connectors._poll_state(session.get(db.ConnectorRecord, record_id))
        assert state["cursor"] == "next" and "watermark" not in state
        assert state["window_end"] == "2026-12-12T12:06:00+00:00"
    assert connectors.poll_all_connectors(at + timedelta(minutes=20), only_due=False) == 1
    assert seen[0][1] == seen[1][1] == seen[2][1]
    with db.SessionLocal() as session:
        state = connectors._poll_state(session.get(db.ConnectorRecord, record_id))
        assert state["watermark"] == "2026-12-12T12:06:00+00:00"
        assert state["cursor"] is None and "window_end" not in state
        assert session.query(db.EventRecord).count() == 2


@pytest.mark.parametrize("provider", ["jira", "servicenow"])
def test_postgres_real_provider_page_replay_deduplicates_trigger_effects(database, monkeypatch, provider):
    import json
    from datetime import datetime, timedelta, timezone
    from threading import Event

    at = datetime(2026, 12, 12, 12, 12, tzinfo=timezone.utc)
    with db.SessionLocal() as session:
        connector = db.ConnectorRecord(name="Provider replay", connector_type=provider, kind="polling",
                                       enabled=True, config_json='{"incremental_polling":true}')
        rule = db.TriggerRuleRecord(name="Notify on observed revision", source=provider, event_type="*",
                                    predicate="True", action_type="notify", notify_url="https://hooks.example/synthetic",
                                    enabled=True)
        session.add_all([connector, rule])
        session.commit()
        connector_id, rule_id = connector.id, rule.id

    def row(identity, minute):
        if provider == "jira":
            return {"id": str(identity), "fields": {"updated": f"2026-12-12T12:{minute:02d}:00+0000"}}
        return {"sys_id": f"{identity:032x}", "number": f"INC{identity}",
                "sys_updated_on": f"2026-12-12 12:{minute:02d}:00", "sys_mod_count": "1"}

    def page(rows, token=None):
        if provider == "jira":
            return {"issues": rows, "isLast": token is None, **({"nextPageToken": token} if token else {})}
        return {"result": rows}

    pages = [(200, page([row(42, 6)], "next")), (503, {}), (200, page([row(43, 7)]))]
    if provider == "servicenow":
        pages.append((200, page([])))
    pages.append((200, page([row(41, 5), row(42, 6), row(43, 7), row(44, 10)])))
    if provider == "servicenow":
        pages.append((200, page([])))
    entered, release = Event(), Event()
    queries = []

    def get(url, **kwargs):
        assert kwargs["allow_redirects"] is False
        queries.append(kwargs["params"])
        if len(queries) == 1:
            entered.set()
            assert release.wait(timeout=10)
        status, payload = pages.pop(0)
        response = connectors.requests.Response()
        response.status_code = status
        response._content = json.dumps(payload).encode()
        response._content_consumed = True
        return response

    if provider == "jira":
        adapter = connectors.JiraConnector("https://jira.example", "test", "test", "project=OPS", track_updates=True)
    else:
        adapter = connectors.ServiceNowConnector("https://snow.example", "test", "test", track_updates=True)
    monkeypatch.setattr(connectors, "build_connector", lambda *a, **kw: adapter)
    monkeypatch.setattr(connectors.requests, "get", get)

    def checkpoint():
        with db.SessionLocal() as session:
            return connectors._poll_state(session.get(db.ConnectorRecord, connector_id))

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(connectors.poll_all_connectors, at, only_due=False)
        try:
            assert entered.wait(timeout=10)
            assert pool.submit(connectors.poll_all_connectors, at, only_due=False).result(timeout=10) == 0
        finally:
            release.set()
        assert first.result(timeout=10) == 1

    initial = checkpoint()
    assert initial["window_end"] == "2026-12-12T12:10:00+00:00"
    assert connectors.poll_all_connectors(at + timedelta(minutes=1), only_due=False) == 0
    assert checkpoint()["cursor"] == initial["cursor"]
    assert checkpoint()["window_end"] == initial["window_end"]
    assert checkpoint()["failures"] == 1
    assert connectors.poll_all_connectors(at + timedelta(minutes=2), only_due=False) == 1
    assert queries[1] == queries[2]
    if provider == "servicenow":
        assert "watermark" not in checkpoint()
        assert connectors.poll_all_connectors(at + timedelta(minutes=3), only_due=False) == 0
    assert checkpoint()["watermark"] == initial["window_end"]
    assert connectors.poll_all_connectors(at + timedelta(minutes=30), only_due=False) == 2
    if provider == "servicenow":
        assert connectors.poll_all_connectors(at + timedelta(minutes=31), only_due=False) == 0
    assert checkpoint()["watermark"] == "2026-12-12T12:40:00+00:00"
    assert checkpoint()["cursor"] is None
    assert not pages
    with db.SessionLocal() as session:
        assert session.query(db.EventRecord).count() == 4
        assert session.query(db.NotificationOutboxRecord).count() == 4
        assert session.get(db.TriggerRuleRecord, rule_id).fired_count == 4
        assert session.query(db.ExecutionLogRecord).filter_by(action="trigger.notified", status="success").count() == 4
