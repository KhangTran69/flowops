"""PostgreSQL coverage for the leased outbox dispatcher."""

import os
from datetime import datetime, timedelta, timezone

import pytest

from src import db, outbox, outbox_worker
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
