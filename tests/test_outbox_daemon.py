"""Offline tests for the outbox dispatcher's daemon loop and retention seams.

``run_once`` was already well covered; ``main`` was not, so the ``--once``
exit paths, the OperationalError backoff, the poll-interval floor, the
retention sweeps, and the trigger-payload routing were untested.

The ``stopping`` flag inside ``main`` is closure-local, so the daemon tests
stop the loop the same way a real operator would: by invoking the SIGTERM
handler that ``main`` installed. ``time.sleep`` is always stubbed — these
tests never actually sleep.
"""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from src import db, outbox_worker


@pytest.fixture
def database(tmp_path):
    db.use_database(f"sqlite:///{tmp_path}/outbox-main.db")
    db._ensure_tables()
    yield


@pytest.fixture
def handlers(monkeypatch):
    """Replace the signal module inside outbox_worker with a recording stub.

    Returns the {signum: handler} map main() populated; invoking a handler
    from a test is exactly what a delivered SIGTERM/SIGINT does.
    """
    installed = {}

    class SignalStub:
        SIGTERM = "sigterm"
        SIGINT = "sigint"

        @staticmethod
        def signal(signum, handler):
            installed[signum] = handler

    monkeypatch.setattr(outbox_worker, "signal", SignalStub())
    return installed


def _stop_after(handlers, calls, threshold):
    """Invoke the installed stop handler once `calls` reaches `threshold`."""
    if len(calls) >= threshold:
        next(iter(handlers.values()))(None, None)


def _pending(url="https://hooks.example/dispatch", payload='{"event":"ticket.created"}'):
    session = db.SessionLocal()
    try:
        record = db.NotificationOutboxRecord(
            url=url, payload_json=payload, ticket_id="42", status="pending", attempts=0,
            created_at=db.utcnow(), updated_at=db.utcnow(),
        )
        session.add(record)
        session.commit()
        return record.id
    finally:
        session.close()


# --- --once mode -------------------------------------------------------------


def test_main_once_prints_and_returns_after_delivering_one_row(
    database, handlers, monkeypatch, capsys
):
    monkeypatch.setattr(
        outbox_worker, "run_once", lambda **kwargs: SimpleNamespace(id=7, status="delivered")
    )
    assert outbox_worker.main(["--once"]) == 0
    assert "7 delivered" in capsys.readouterr().out


def test_main_once_returns_zero_when_the_queue_is_empty(database, handlers, monkeypatch):
    monkeypatch.setattr(outbox_worker, "run_once", lambda **kwargs: None)
    assert outbox_worker.main(["--once"]) == 0


def test_main_passes_its_lease_and_worker_settings_through(
    database, handlers, monkeypatch
):
    seen = {}
    monkeypatch.setattr(
        outbox_worker,
        "run_once",
        lambda **kwargs: seen.update(kwargs) or None,
    )
    outbox_worker.main(["--once", "--worker-id", "op-1", "--lease-seconds", "33"])
    assert seen["worker_id"] == "op-1"
    assert seen["lease_seconds"] == 33


def test_main_installs_sigterm_and_sigint_handlers(database, handlers, monkeypatch):
    monkeypatch.setattr(outbox_worker, "run_once", lambda **kwargs: None)
    outbox_worker.main(["--once"])
    assert len(handlers) == 2  # one for SIGTERM, one for SIGINT


def test_main_once_reraises_a_database_error(database, handlers, monkeypatch):
    def explode(**kwargs):
        raise OperationalError("SELECT 1", {}, Exception("down"))

    monkeypatch.setattr(outbox_worker, "run_once", explode)
    with pytest.raises(OperationalError):
        outbox_worker.main(["--once"])


# --- daemon (polling) mode ---------------------------------------------------


def test_main_polling_mode_stops_when_a_signal_handler_fires(
    database, handlers, monkeypatch
):
    calls = []

    def run_once(**kwargs):
        calls.append(kwargs)
        _stop_after(handlers, calls, 2)
        return None

    monkeypatch.setattr(outbox_worker, "run_once", run_once)
    monkeypatch.setattr(outbox_worker.time, "sleep", lambda _: None)
    assert outbox_worker.main(["--poll-interval", "0", "--sweep-interval", "0"]) == 0
    assert len(calls) == 2


def test_main_polling_mode_retries_a_database_error_with_backoff(
    database, handlers, monkeypatch
):
    """A transient DB outage must back off and retry, not kill the daemon."""
    sleeps = []
    attempts = []
    monkeypatch.setattr(outbox_worker.time, "sleep", lambda seconds: sleeps.append(seconds))

    def flaky(**kwargs):
        attempts.append(1)
        _stop_after(handlers, attempts, 2)
        raise OperationalError("SELECT 1", {}, Exception("down"))

    monkeypatch.setattr(outbox_worker, "run_once", flaky)
    assert outbox_worker.main(["--poll-interval", "1", "--sweep-interval", "0"]) == 0
    assert len(attempts) == 2
    # failures = 1 then 2: poll_interval * 2**failures, clamped to 30s.
    assert sleeps == [2.0, 4.0]


def test_main_polling_mode_reraises_a_database_error_in_once_mode(
    database, handlers, monkeypatch
):
    def explode(**kwargs):
        raise OperationalError("SELECT 1", {}, Exception("down"))

    monkeypatch.setattr(outbox_worker, "run_once", explode)
    with pytest.raises(OperationalError):
        outbox_worker.main(["--once"])


def test_poll_interval_is_never_below_a_tenth_of_a_second(
    database, handlers, monkeypatch
):
    sleeps = []
    monkeypatch.setattr(outbox_worker.time, "sleep", lambda seconds: sleeps.append(seconds))
    calls = []

    def run_once(**kwargs):
        calls.append(kwargs)
        _stop_after(handlers, calls, 3)
        return None

    monkeypatch.setattr(outbox_worker, "run_once", run_once)
    outbox_worker.main(["--poll-interval", "0", "--sweep-interval", "0"])
    assert sleeps and all(seconds >= 0.1 for seconds in sleeps)


# --- retention sweeps --------------------------------------------------------


def test_sweep_idempotency_keys_returns_the_row_count_and_closes_its_session(
    database, monkeypatch
):
    from src import idempotency

    closed = {"value": False}
    session = db.SessionLocal()
    original_close = session.close

    def tracking_close():
        closed["value"] = True
        original_close()

    monkeypatch.setattr(session, "close", tracking_close)
    monkeypatch.setattr(db, "SessionLocal", lambda: session)
    monkeypatch.setattr(idempotency, "sweep_expired", lambda _: 3)
    assert outbox_worker.sweep_idempotency_keys() == 3
    assert closed["value"] is True


def test_sweep_idempotency_keys_returns_zero_when_the_sweep_fails(
    database, monkeypatch
):
    """A failed sweep must be logged, never crash the dispatcher loop."""
    from src import idempotency, logging_config

    logged = []

    def explode(_):
        raise RuntimeError("boom")

    monkeypatch.setattr(idempotency, "sweep_expired", explode)
    monkeypatch.setattr(logging_config, "configure", lambda *a, **k: None)
    monkeypatch.setattr(
        logging_config, "log_exception", lambda context, error, **kw: logged.append(context)
    )
    assert outbox_worker.sweep_idempotency_keys() == 0
    assert logged == ["idempotency sweep failed"]


def test_main_runs_the_retention_sweep_between_polls(database, handlers, monkeypatch, capsys):
    """--sweep-interval triggers the sweep on the first loop, then dispatch continues."""
    sweeps = []
    monkeypatch.setattr(
        outbox_worker, "sweep_idempotency_keys", lambda: sweeps.append(1) or 4
    )
    # last_sweep starts at 0.0, so the sweep fires when monotonic() >= the
    # interval; pin the clock instead of assuming the machine's uptime.
    monkeypatch.setattr(outbox_worker.time, "monotonic", lambda: 100000.0)
    monkeypatch.setattr(outbox_worker.rate_limit, "sweep_expired", lambda: 0)
    monkeypatch.setattr(outbox_worker.time, "sleep", lambda _: None)
    calls = []

    def run_once(**kwargs):
        calls.append(kwargs)
        _stop_after(handlers, calls, 2)
        return None

    monkeypatch.setattr(outbox_worker, "run_once", run_once)
    assert outbox_worker.main(["--poll-interval", "0", "--sweep-interval", "3600"]) == 0
    assert len(sweeps) == 1
    assert "idempotency sweep removed 4 expired keys" in capsys.readouterr().out


def test_main_survives_a_failing_rate_limit_retention_sweep(
    database, handlers, monkeypatch
):
    """Retention must not interrupt dispatch; a failed sweep only logs."""
    monkeypatch.setattr(outbox_worker, "sweep_idempotency_keys", lambda: 0)

    def explode():
        raise RuntimeError("retention down")

    monkeypatch.setattr(outbox_worker.rate_limit, "sweep_expired", explode)
    monkeypatch.setattr(outbox_worker.time, "monotonic", lambda: 100000.0)
    monkeypatch.setattr(outbox_worker.time, "sleep", lambda _: None)
    calls = []

    def run_once(**kwargs):
        calls.append(kwargs)
        _stop_after(handlers, calls, 2)
        return None

    monkeypatch.setattr(outbox_worker, "run_once", run_once)
    assert outbox_worker.main(["--poll-interval", "0", "--sweep-interval", "3600"]) == 0


def test_main_rate_limit_sweep_loops_until_under_the_batch_cap(
    database, handlers, monkeypatch
):
    """The retention loop repeats while a sweep reports a full 1000-row page."""
    sweeps = {"count": 0}

    def rate_limit_sweep():
        sweeps["count"] += 1
        return 1000 if sweeps["count"] < 3 else 0

    monkeypatch.setattr(outbox_worker, "sweep_idempotency_keys", lambda: 0)
    monkeypatch.setattr(outbox_worker.rate_limit, "sweep_expired", rate_limit_sweep)
    monkeypatch.setattr(outbox_worker.time, "monotonic", lambda: 100000.0)
    monkeypatch.setattr(outbox_worker.time, "sleep", lambda _: None)
    calls = []

    def run_once(**kwargs):
        calls.append(kwargs)
        _stop_after(handlers, calls, 2)
        return None

    monkeypatch.setattr(outbox_worker, "run_once", run_once)
    outbox_worker.main(["--poll-interval", "0", "--sweep-interval", "3600"])
    assert sweeps["count"] == 3


# --- payload routing inside run_once ----------------------------------------


def test_trigger_payloads_route_through_the_tenant_aware_delivery(database, monkeypatch):
    """A trigger.fired payload must use the connector delivery, not plain webhook."""
    _pending(payload=json.dumps({"event": "trigger.fired", "tenant": "acme"}))
    delivered = []

    def fake_delivery(url, payload, session, **kwargs):
        delivered.append((url, payload))
        from src.notify import DeliveryResult

        return DeliveryResult(success=True, attempts=1, last_error=None)

    monkeypatch.setattr(outbox_worker, "deliver_outbox_notification", fake_delivery)
    monkeypatch.setattr(
        outbox_worker, "deliver_webhook", lambda *a, **k: pytest.fail("wrong delivery path")
    )
    processed = outbox_worker.run_once(worker_id="t")
    assert processed is not None
    assert processed.status == "delivered"
    assert delivered and delivered[0][1]["tenant"] == "acme"


def test_plain_payloads_still_use_the_direct_webhook_path(database, monkeypatch):
    from src.notify import DeliveryResult

    _pending(payload=json.dumps({"event": "ticket.created"}))
    seen = {}

    def fake_webhook(url, payload, **kwargs):
        seen["url"] = url
        return DeliveryResult(success=True, attempts=1, last_error=None)

    monkeypatch.setattr(outbox_worker, "deliver_webhook", fake_webhook)
    processed = outbox_worker.run_once(worker_id="t")
    assert processed is not None and processed.status == "delivered"
    assert seen["url"] == "https://hooks.example/dispatch"
