"""Offline tests for outbox claim/admission guards and the timer daemon loop.

Covers the small branches adjacent to the well-tested delivery paths:
``claim_delivery`` argument validation, ``max_attempts_from_environment``
parsing, and ``timers.main``'s ``--poll`` loop.
"""

import pytest

from src import db, outbox, timers


@pytest.fixture
def database(tmp_path):
    db.use_database(f"sqlite:///{tmp_path}/guards.db")
    db._ensure_tables()
    yield


def test_claim_delivery_rejects_a_non_positive_lease(database):
    session = db.SessionLocal()
    try:
        with pytest.raises(ValueError, match="lease must be positive"):
            outbox.claim_delivery(session, lease_seconds=0)
        with pytest.raises(ValueError, match="lease must be positive"):
            outbox.claim_delivery(session, lease_seconds=-5)
    finally:
        session.close()


def test_manual_claim_targets_rows_even_if_not_yet_due(database):
    """--retry-now style claims must reach rows the normal scheduler skips."""
    from datetime import timedelta

    session = db.SessionLocal()
    try:
        record = db.NotificationOutboxRecord(
            url="https://hooks.example/retry",
            payload_json='{"event":"ticket.created"}',
            ticket_id="42",
            status="pending",
            attempts=1,
            next_attempt_at=db.utcnow() + timedelta(seconds=60),  # backoff not elapsed
            created_at=db.utcnow(),
            updated_at=db.utcnow(),
        )
        session.add(record)
        session.commit()
        record_id = record.id

        # The regular scheduler must skip it while it is in backoff...
        assert outbox.claim_delivery(session, "scheduler") is None
        # ...but a manual operator claim must reach it.
        claimed = outbox.claim_delivery(session, "manual-operator", manual=True)
        assert claimed is not None
        assert claimed.id == record_id
        assert claimed.lease_owner_token
    finally:
        session.close()


def test_max_attempts_from_environment_bounds_and_defaults(monkeypatch):
    monkeypatch.delenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", raising=False)
    assert outbox.max_attempts_from_environment() == 5
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "99")
    assert outbox.max_attempts_from_environment() == 20  # clamped
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "0")
    assert outbox.max_attempts_from_environment() == 1  # floored
    monkeypatch.setenv("FLOWOPS_NOTIFICATION_MAX_ATTEMPTS", "not-a-number")
    assert outbox.max_attempts_from_environment() == 5  # falls back to default


def test_timer_poll_loop_repeats_until_interrupted(tmp_path, monkeypatch):
    """--poll must keep firing on its interval, not exit after one pass.

    ``timers.main`` has no signal handling of its own; a SIGINT surfaces as
    KeyboardInterrupt from inside ``time.sleep``, which is how the loop ends.
    """
    db.use_database(f"sqlite:///{tmp_path}/timer-poll.db")
    db._ensure_tables()
    fired = []
    sleeps = []
    monkeypatch.setattr(timers, "fire_due", lambda session, **kwargs: fired.append(1) or [])

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise KeyboardInterrupt  # Ctrl-C after two full cycles

    monkeypatch.setattr(timers.time, "sleep", fake_sleep)
    with pytest.raises(KeyboardInterrupt):
        timers.main(["--poll", "--interval", "0.2"])
    assert len(fired) == 2  # one pass per sleep, then the interrupt
    assert sleeps == [0.2, 0.2]
