"""PostgreSQL coverage for the leased outbox dispatcher."""

import os
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from src import api, db, outbox, outbox_worker
from src.notify import DeliveryResult

POSTGRES_URL = os.environ.get("FLOWOPS_TEST_POSTGRES_URL")
pytestmark = pytest.mark.skipif(
    not POSTGRES_URL, reason="FLOWOPS_TEST_POSTGRES_URL is not set"
)


@pytest.fixture
def database():
    db.use_database(POSTGRES_URL)
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    yield
    db.Base.metadata.drop_all(bind=db.engine)


def _insert():
    session = db.SessionLocal()
    try:
        row = db.NotificationOutboxRecord(
            url="https://hooks.example/pg-outbox",
            payload_json='{"event":"ticket.created"}',
            ticket_id="42",
            status="pending",
            attempts=0,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        session.add(row)
        session.commit()
        return row.id
    finally:
        session.close()


@pytest.mark.parametrize("transition", ["takeover", "exhaustion"])
def test_notification_claim_reload_cannot_adopt_new_owner(database, monkeypatch, transition):
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "1" if transition == "exhaustion" else "2")
    notification_id = _insert()
    at = db.utcnow()
    with db.SessionLocal() as primary, db.SessionLocal() as other:
        commit = primary.commit
        replacement = []

        def commit_and_interleave():
            commit()
            claimed = outbox.claim_delivery(other, "replacement", now=at + timedelta(seconds=2))
            if transition == "takeover":
                assert claimed is not None
                replacement.append(claimed.lease_owner_token)
            else:
                assert claimed is None

        monkeypatch.setattr(primary, "commit", commit_and_interleave)
        assert outbox.claim_delivery(primary, "original", lease_seconds=1, now=at) is None
    with db.SessionLocal() as check:
        current = check.get(db.NotificationOutboxRecord, notification_id)
        if transition == "takeover":
            assert current.status == "pending" and current.attempts == 2
            assert current.lease_owner_token == replacement[0]
        else:
            assert current.status == "failed" and current.attempts == 1
            assert current.lease_owner_token is None


def test_postgres_outbox_takeover_and_dispatcher(database, monkeypatch):
    notification_id = _insert()
    session = db.SessionLocal()
    try:
        first = outbox.claim_delivery(session, "outbox-a", lease_seconds=1)
        assert first is not None
        stale_token = first.lease_owner_token
        future = datetime.now(timezone.utc) + timedelta(minutes=5)
        second = outbox.claim_delivery(session, "outbox-b", now=future)
        assert second is not None
        current_token = second.lease_owner_token
        assert current_token != stale_token
        assert outbox.finalize_delivery(
            session, notification_id, stale_token or "",
            success=True, attempt_delta=1, error=None, max_attempts=5,
        ) is None
        session.rollback()
    finally:
        session.close()

    def fake_deliver(url, payload, **kwargs):
        return DeliveryResult(success=True, attempts=1, last_error=None)

    monkeypatch.setattr(outbox_worker, "deliver_webhook", fake_deliver)
    # Make the row due again for the dispatcher.
    session = db.SessionLocal()
    try:
        row = session.get(db.NotificationOutboxRecord, notification_id)
        row.lease_owner_token = None
        row.lease_expires_at = None
        row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()
    finally:
        session.close()
    processed = outbox_worker.run_once(worker_id="pg-outbox")
    assert processed is not None
    assert processed.status == "delivered"


def test_postgres_abandoned_notification_attempts_are_bounded(database, monkeypatch):
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "2")
    notification_id = _insert()
    with db.SessionLocal() as session:
        at = db.utcnow()
        first = outbox.claim_delivery(session, now=at, lease_seconds=1)
        assert first is not None and first.attempts == 1
        second = outbox.claim_delivery(session, now=at + timedelta(seconds=1), lease_seconds=1)
        assert second is not None and second.attempts == 2
        assert outbox.claim_delivery(session, now=at + timedelta(seconds=2)) is None
        row = session.get(db.NotificationOutboxRecord, notification_id, populate_existing=True)
        assert row.status == "failed" and row.attempts == 2
        assert row.lease_owner_token is None
        assert "reconcile external effects" in row.last_error

def test_postgres_notification_claim_does_not_lock_unrelated_rows(database, monkeypatch):
    first_id, second_id = _insert(), _insert()
    at = db.utcnow()
    with db.SessionLocal() as primary, db.SessionLocal() as competitor:
        execute = primary.execute
        competing = []

        def interleave(*args, **kwargs):
            result = execute(*args, **kwargs)
            if not competing:
                other = outbox.claim_delivery(competitor, "outbox-b", now=at)
                assert other is not None, "claim locked an unrelated notification"
                competing.append(other)
            return result

        monkeypatch.setattr(primary, "execute", interleave)
        first = outbox.claim_delivery(primary, "outbox-a", now=at)
        assert first is not None and first.id == first_id
        second = competing[0]
        assert second.id == second_id
        assert first.lease_owner_token != second.lease_owner_token
        assert first.attempts == second.attempts == 1
        for session, row in ((primary, first), (competitor, second)):
            assert outbox.finalize_delivery(
                session, row.id, row.lease_owner_token or "",
                success=True, attempt_delta=1, error=None, max_attempts=5, now=at,
            ) == "delivered"
            session.commit()
    with db.SessionLocal() as check:
        assert all(check.get(db.NotificationOutboxRecord, row_id).status == "delivered" for row_id in (first_id, second_id))
        assert outbox.claim_delivery(check, now=at) is None


def test_postgres_notification_claim_continues_after_exhausted_row(database, monkeypatch):
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "1")
    exhausted_id, due_id = _insert(), _insert()
    at = db.utcnow()
    with db.SessionLocal() as session:
        first = outbox.claim_delivery(session, now=at, lease_seconds=1, notification_id=exhausted_id)
        assert first is not None and first.attempts == 1
        # Both rows are due, but the abandoned one is first by ID.
        recovered = outbox.claim_delivery(session, now=at + timedelta(seconds=1))
        assert recovered is not None and recovered.id == due_id
        dead = session.get(db.NotificationOutboxRecord, exhausted_id)
        assert dead.status == "failed" and dead.attempts == 1
        assert dead.lease_owner_token is None
        assert recovered.attempts == 1
        assert outbox.finalize_delivery(
            session, due_id, recovered.lease_owner_token or "",
            success=True, attempt_delta=1, error=None, max_attempts=1, now=at + timedelta(seconds=1),
        ) == "delivered"
        session.commit()
@pytest.mark.parametrize("raw", ['{"value":NaN}', '{"value":1e999}', '{"deep":' + "[" * 140 + "0" + "]" * 140 + "}"])
def test_corrupt_notification_does_not_block_following_delivery(database, monkeypatch, raw):
    bad_id, good_id = _insert(), _insert()
    with db.SessionLocal() as session:
        session.get(db.NotificationOutboxRecord, bad_id).payload_json = raw
        session.commit()
    deliveries = []

    def send(url, payload, **kwargs):
        deliveries.append(payload)
        return DeliveryResult(success=True, attempts=1, last_error=None)

    monkeypatch.setattr(outbox_worker, "deliver_webhook", send)
    failed = outbox_worker.run_once()
    assert failed is not None and failed.id == bad_id
    assert failed.status == "failed" and failed.attempts == 1
    assert failed.lease_owner_token is None and deliveries == []
    delivered = outbox_worker.run_once()
    assert delivered is not None and delivered.id == good_id and delivered.status == "delivered"
    assert deliveries == [{"event": "ticket.created"}]


@pytest.mark.parametrize("skew_hours", [-6, 6])
def test_postgres_notification_lease_and_retry_ignore_host_clock(database, monkeypatch, skew_hours):
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "2")
    with db.SessionLocal() as owner, db.SessionLocal() as other:
        actual = owner.execute(select(func.clock_timestamp())).scalar_one()
        monkeypatch.setattr(db, "utcnow", lambda: actual + timedelta(hours=skew_hours))
        row = outbox.enqueue_delivery(owner, url="https://hooks.example/synthetic",
                                      payload_json='{"event":"ticket.created"}')
        owner.flush()
        notification_id = row.id
        assert actual <= row.next_attempt_at <= owner.execute(select(func.clock_timestamp())).scalar_one()
        owner.commit()

        before = owner.execute(select(func.clock_timestamp())).scalar_one()
        first = outbox.claim_delivery(owner, "first", lease_seconds=60)
        assert first is not None and first.id == notification_id and first.attempts == 1
        token = first.lease_owner_token
        assert token is not None
        assert first.lease_expires_at >= before + timedelta(seconds=60)
        assert outbox.claim_delivery(other, "competing", manual=True) is None
        assert "flowops_notification_expired_leases 0\n" in api.metrics_endpoint(session=other).body.decode()
        other.commit()

        assert outbox.finalize_delivery(
            owner, notification_id, token, success=False, attempt_delta=1,
            error="retry", max_attempts=2, delay_seconds=60,
        ) == "pending"
        owner.commit()
        owner.expire_all()
        current = owner.get(db.NotificationOutboxRecord, notification_id)
        at = owner.execute(select(func.clock_timestamp())).scalar_one()
        assert at < current.next_attempt_at <= at + timedelta(seconds=60)
        assert outbox.claim_delivery(other, "early") is None
        current.next_attempt_at = at - timedelta(seconds=1)
        owner.commit()

        replacement = outbox.claim_delivery(other, "replacement", lease_seconds=60)
        assert replacement is not None and replacement.attempts == 2
        replacement_token = replacement.lease_owner_token
        assert replacement_token is not None and replacement_token != token
        replacement.lease_expires_at = other.execute(select(func.clock_timestamp())).scalar_one() - timedelta(seconds=1)
        other.commit()
        assert "flowops_notification_expired_leases 1\n" in api.metrics_endpoint(session=owner).body.decode()
        owner.commit()
        assert outbox.finalize_delivery(
            other, notification_id, replacement_token, success=True, attempt_delta=1,
            error=None, max_attempts=2,
        ) is None
        other.commit()

        assert outbox.claim_delivery(owner, "reaper") is None
        owner.expire_all()
        exhausted = owner.get(db.NotificationOutboxRecord, notification_id)
        assert exhausted.status == "failed" and exhausted.attempts == 2
        assert exhausted.lease_owner_token is None
        assert "flowops_notification_expired_leases 0\n" in api.metrics_endpoint(session=owner).body.decode()


def test_postgres_notification_can_finalize_with_fast_host_clock(database, monkeypatch):
    notification_id = _insert()
    with db.SessionLocal() as session:
        row = outbox.claim_delivery(session, lease_seconds=60)
        assert row is not None and row.id == notification_id and row.lease_owner_token is not None
        actual = session.execute(select(func.clock_timestamp())).scalar_one()
        monkeypatch.setattr(db, "utcnow", lambda: actual + timedelta(hours=6))
        assert outbox.finalize_delivery(
            session, notification_id, row.lease_owner_token, success=True,
            attempt_delta=1, error=None, max_attempts=5,
        ) == "delivered"
        session.commit()
        session.expire_all()
        assert session.get(db.NotificationOutboxRecord, notification_id).status == "delivered"


def test_trigger_delivery_reconciliation_records_interrupted_attempt_and_takeover(database):
    notification_id = _insert()
    with db.SessionLocal() as session:
        row = session.get(db.NotificationOutboxRecord, notification_id)
        row.payload_json = (
            '{"event":"trigger.fired","event_fingerprint":"v2:' + "a" * 64
            + '","delivery_key":"' + "b" * 64 + '"}'
        )
        session.commit()
    at = db.utcnow()
    with db.SessionLocal() as session:
        first = outbox.claim_delivery(session, now=at, lease_seconds=1)
        assert first is not None
        token = first.lease_owner_token
    later = at + timedelta(seconds=2)
    with db.SessionLocal() as session:
        replacement = outbox.claim_delivery(session, now=later)
        assert replacement is not None and replacement.attempts == 2
        assert outbox.finalize_delivery(session, notification_id, token, success=True,
                                        attempt_delta=1, error=None, max_attempts=5, now=later) is None
        session.rollback()
        assert outbox.finalize_delivery(session, notification_id, replacement.lease_owner_token,
                                        success=True, attempt_delta=1, error=None, max_attempts=5, now=later) == "delivered"
        session.commit()
    with db.SessionLocal() as session:
        evidence = session.execute(select(db.ExecutionLogRecord).where(
            db.ExecutionLogRecord.correlation_id == "b" * 64
        ).order_by(db.ExecutionLogRecord.id)).scalars().all()
        assert [record.action for record in evidence] == [
            "notification.trigger_claimed", "notification.trigger_claimed", "notification.trigger_delivered",
        ]
        assert "attempt 1" in evidence[0].detail and "attempt 2" in evidence[1].detail
        assert all("v2:" + "a" * 64 in record.detail for record in evidence)
