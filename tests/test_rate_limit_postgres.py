"""Shared rate limiter: disposable PostgreSQL and independent processes."""
import os
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from multiprocessing import get_context

import pytest
from sqlalchemy import select

from src import db, rate_limit

POSTGRES_URL = os.environ.get("FLOWOPS_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="FLOWOPS_TEST_POSTGRES_URL is not set")


@pytest.fixture
def database():
    db.use_database(POSTGRES_URL)
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    yield
    db.Base.metadata.drop_all(bind=db.engine)


def _process_consume(args):
    url, key, seconds = args
    db.use_database(url)
    # Use a shared logical minute; real PostgreSQL transactions and spawned
    # processes still contend for the row. Wall-clock rollover is tested separately.
    rate_limit._database_seconds = lambda _connection: seconds
    return rate_limit.consume(key, 7)[0]


def test_postgres_shared_rate_limit_across_processes(database):
    key = rate_limit.actor_key("same-actor", "tenant-a")
    with db.engine.connect() as connection:
        seconds = rate_limit._database_seconds(connection)
    with ProcessPoolExecutor(max_workers=4, mp_context=get_context("spawn")) as pool:
        outcomes = list(pool.map(_process_consume, [(POSTGRES_URL, key, seconds)] * 24))
    assert sum(outcomes) == 7
    with db.SessionLocal() as session:
        row = session.execute(select(db.RateLimitBucketRecord)).scalar_one()
        assert row.count == 7 and row.digest != key


def test_postgres_rate_limit_is_tenant_scoped_and_recovers(database, monkeypatch):
    with db.engine.connect() as connection:
        seconds = rate_limit._database_seconds(connection)
    monkeypatch.setattr(rate_limit, "_database_seconds", lambda _connection: seconds)
    a, b = (rate_limit.actor_key("shared", tenant) for tenant in ("a", "b"))
    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(lambda _: rate_limit.consume(a, 4)[0], range(16)))
    assert sum(outcomes) == 4
    assert rate_limit.consume(b, 4)[0]
    with db.SessionLocal() as session:
        for row in session.execute(select(db.RateLimitBucketRecord)).scalars():
            row.window_id -= 10
        session.commit()
    assert rate_limit.sweep_expired() == 2
    assert rate_limit.consume(a, 4)[0]


def test_authenticated_api_quota_shared_across_clients(database, monkeypatch):
    from fastapi.testclient import TestClient

    from src import api
    from src.auth import Actor
    from src.deps import _actor_from_header

    with db.engine.connect() as connection:
        seconds = rate_limit._database_seconds(connection)
    monkeypatch.setattr(rate_limit, "_database_seconds", lambda _connection: seconds)
    monkeypatch.setenv("FLOWOPS_RATE_LIMIT_PER_MINUTE", "5")
    actor = Actor("synthetic-api-principal", ("automation.admin",), source="bearer")
    api.app.dependency_overrides[_actor_from_header] = lambda: actor
    try:
        # Separate clients contend for the same authenticated quota.
        def request(_):
            with TestClient(api.app) as client:
                return client.get("/tickets").status_code

        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(request, range(16)))
        assert statuses.count(200) == 5
        assert statuses.count(429) == 11
    finally:
        api.app.dependency_overrides.pop(_actor_from_header, None)


def test_postgres_lock_contention_fails_closed_then_recovers(database, monkeypatch):
    import hashlib

    with db.engine.connect() as connection:
        seconds = rate_limit._database_seconds(connection)
    monkeypatch.setattr(rate_limit, "_database_seconds", lambda _connection: seconds)
    key = rate_limit.actor_key("locked-principal", "tenant-a")
    digest = hashlib.sha256(key.encode()).hexdigest()
    assert rate_limit.consume(key, 10)[0]
    # Keep the quota row locked in an independent transaction, as a stalled
    # process would. The admission call must not fall back to local memory.
    with db.engine.begin() as connection:
        connection.execute(select(db.RateLimitBucketRecord.digest).where(
            db.RateLimitBucketRecord.digest == digest).with_for_update())
        with pytest.raises(rate_limit.Unavailable):
            rate_limit.consume(key, 10)
    assert rate_limit.consume(key, 10)[0]
    with db.SessionLocal() as session:
        assert session.get(db.RateLimitBucketRecord, digest).count == 2


def test_postgres_minute_rollover_and_clock_regression(database, monkeypatch):
    key = rate_limit.actor_key("boundary", "tenant-a")
    clock = [119]
    monkeypatch.setattr(rate_limit, "_database_seconds", lambda _connection: clock[0])
    assert rate_limit.consume(key, 1) == (True, 1)
    assert rate_limit.consume(key, 1) == (False, 1)
    clock[0] = 120
    assert rate_limit.consume(key, 1) == (True, 60)
    assert rate_limit.consume(key, 1) == (False, 60)
    clock[0] = 119
    assert rate_limit.consume(key, 1)[0] is False
    with db.SessionLocal() as session:
        row = session.execute(select(db.RateLimitBucketRecord)).scalar_one()
        assert row.window_id == 2 and row.count == 1


def test_postgres_admission_samples_clock_under_row_lock(database, monkeypatch):
    from sqlalchemy import text

    key = rate_limit.actor_key("clock-order", "tenant-a")
    observed = []

    def check_lock(connection):
        # NOWAIT in another transaction proves the current transaction holds
        # the row lock before reading its clock, without any timing or sleep.
        from sqlalchemy.exc import OperationalError

        with db.engine.connect() as independent:
            with pytest.raises(OperationalError):
                independent.execute(text("SELECT digest FROM rate_limit_buckets FOR UPDATE NOWAIT"))
            independent.rollback()
        observed.append(True)
        return 120

    assert rate_limit.consume(key, 1)[0]
    monkeypatch.setattr(rate_limit, "_database_seconds", check_lock)
    rate_limit.consume(key, 1)
    assert observed == [True]


def test_postgres_api_admission_unavailable_returns_retryable_503(database, monkeypatch):
    from fastapi.testclient import TestClient

    from src import api
    from src.auth import Actor
    from src.deps import _actor_from_header

    monkeypatch.setenv("FLOWOPS_RATE_LIMIT_PER_MINUTE", "5")

    def unavailable(*_args):
        raise rate_limit.Unavailable("synthetic fault")

    monkeypatch.setattr(rate_limit, "consume", unavailable)
    actor = Actor("synthetic-api-principal", ("automation.admin",), source="bearer")
    api.app.dependency_overrides[_actor_from_header] = lambda: actor
    try:
        with TestClient(api.app) as client:
            response = client.get("/tickets")
        assert response.status_code == 503
        assert response.headers["Retry-After"] == "3"
        assert response.json()["detail"] == "Rate limiter temporarily unavailable."
    finally:
        api.app.dependency_overrides.pop(_actor_from_header, None)
