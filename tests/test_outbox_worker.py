"""Tests for the automatic, leased notification-outbox dispatcher."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from src import db, outbox, outbox_worker
from src.notify import DeliveryResult


@pytest.fixture
def database(tmp_path):
    db.use_database(f"sqlite:///{tmp_path}/outbox_worker.db")
    db._ensure_tables()
    yield


def _insert(status="pending", attempts=0):
    session = db.SessionLocal()
    try:
        record = db.NotificationOutboxRecord(
            url="https://hooks.example/dispatch",
            payload_json='{"event":"ticket.created"}',
            ticket_id="42",
            status=status,
            attempts=attempts,
            last_error="old error" if attempts else None,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        session.add(record)
        session.commit()
        return record.id
    finally:
        session.close()


def _row(notification_id):
    session = db.SessionLocal()
    try:
        return session.get(db.NotificationOutboxRecord, notification_id)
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


def test_dispatcher_delivers_pending_row(database, monkeypatch):
    notification_id = _insert()
    calls = []

    def fake_deliver(url, payload, **kwargs):
        calls.append((url, payload))
        return DeliveryResult(success=True, attempts=1, last_error=None)

    monkeypatch.setattr(outbox_worker, "deliver_webhook", fake_deliver)
    processed = outbox_worker.run_once(worker_id="outbox-test")
    assert processed is not None
    assert processed.id == notification_id
    assert processed.status == "delivered"
    assert processed.attempts == 1
    assert calls
    logs = outbox_worker.db.SessionLocal()
    try:
        actions = [
            row.action
            for row in logs.execute(select(db.ExecutionLogRecord)).scalars()
        ]
    finally:
        logs.close()
    assert "notification.dispatched" in actions


def test_dispatcher_retries_with_backoff_then_dead_letters(database, monkeypatch):
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "2")
    notification_id = _insert(attempts=0)

    def failing(url, payload, **kwargs):
        return DeliveryResult(success=False, attempts=1, last_error="boom")

    monkeypatch.setattr(outbox_worker, "deliver_webhook", failing)
    first = outbox_worker.run_once(worker_id="outbox-test")
    assert first is not None
    assert first.status == "pending"
    assert first.attempts == 1
    assert first.next_attempt_at is not None
    due = first.next_attempt_at
    if due.tzinfo is None:
        due = due.replace(tzinfo=timezone.utc)
    assert due > datetime.now(timezone.utc)

    # Not due yet.
    assert outbox_worker.run_once(worker_id="outbox-test") is None

    # Make it due and fail once more -> dead letter.
    session = db.SessionLocal()
    try:
        row = session.get(db.NotificationOutboxRecord, notification_id)
        row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        session.commit()
    finally:
        session.close()
    second = outbox_worker.run_once(worker_id="outbox-test")
    assert second is not None
    assert second.status == "failed"
    assert second.attempts == 2


def test_stale_dispatcher_cannot_finalize_takeover(database):
    notification_id = _insert()
    session = db.SessionLocal()
    try:
        first = outbox.claim_delivery(session, "outbox-a", lease_seconds=1)
        assert first is not None and first.id == notification_id
        stale_token = first.lease_owner_token
        future = datetime.now(timezone.utc) + timedelta(minutes=5)
        second = outbox.claim_delivery(session, "outbox-b", now=future)
        assert second is not None and second.id == notification_id
        current_token = second.lease_owner_token
        assert current_token != stale_token

        assert outbox.finalize_delivery(
            session,
            notification_id,
            stale_token or "",
            success=True,
            attempt_delta=1,
            error=None,
            max_attempts=5,
        ) is None
        assert outbox.finalize_delivery(
            session,
            notification_id,
            current_token or "",
            success=True,
            attempt_delta=1,
            error=None,
            max_attempts=5,
        ) == "delivered"
        session.commit()
    finally:
        session.close()


def test_concurrent_claims_only_one_owner(database):
    notification_id = _insert()
    session = db.SessionLocal()
    try:
        first = outbox.claim_delivery(session, "outbox-a", lease_seconds=60)
        second = outbox.claim_delivery(session, "outbox-b", lease_seconds=60)
        assert first is not None and first.id == notification_id
        assert second is None
    finally:
        session.close()


def test_expired_dispatcher_cannot_finalize_without_takeover(database):
    notification_id = _insert()
    with db.SessionLocal() as session:
        at = datetime.now(timezone.utc)
        first = outbox.claim_delivery(session, now=at, lease_seconds=1)
        assert first is not None
        token = first.lease_owner_token or ""
        expired = at + timedelta(seconds=1)
        assert outbox.finalize_delivery(session, notification_id, token,
            success=True, attempt_delta=1, error=None, max_attempts=5, now=expired) is None
        session.commit()
        replacement = outbox.claim_delivery(session, now=expired)
        assert replacement is not None and replacement.lease_owner_token != token


def test_expired_lease_metric_excludes_active_and_terminal_rows(database):
    from fastapi.testclient import TestClient

    from src import api

    expired_id = _insert()
    active_id = _insert()
    delivered_id = _insert(status="delivered")
    with db.SessionLocal() as session:
        for notification_id, seconds in ((expired_id, -60), (active_id, 60), (delivered_id, -60)):
            row = session.get(db.NotificationOutboxRecord, notification_id)
            row.lease_owner_token = "synthetic-owner"
            row.lease_expires_at = db.utcnow() + timedelta(seconds=seconds)
        session.commit()
    response = TestClient(api.app).get("/metrics")
    assert response.status_code == 200
    assert "flowops_notification_expired_leases 1\n" in response.text


def test_abandoned_notification_attempts_are_bounded(database, monkeypatch):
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


def test_invalid_notification_payload_is_dead_lettered(database, monkeypatch):
    notification_id = _insert()
    with db.SessionLocal() as session:
        row = session.get(db.NotificationOutboxRecord, notification_id)
        row.payload_json = "[]"
        session.commit()
    monkeypatch.setattr(outbox_worker, "deliver_webhook", lambda *args, **kwargs: pytest.fail("invalid payload sent"))
    processed = outbox_worker.run_once()
    assert processed is not None and processed.status == "failed" and processed.attempts == 1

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
