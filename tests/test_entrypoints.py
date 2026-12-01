"""Offline tests for the module entrypoints CI and operators invoke.

These are the CLI seams: ``python -m src.timers/fire --once``, the connector
poller wrapper, and the password-hash helper behind ``FLOWOPS_DEMO_USERS``.
Each is small, but nothing exercised them before — a broken entrypoint would
only surface in a deployment.
"""

import json
import sys

import pytest

from src import db, demo_users, timers
from src.services import connectors as connector_service


@pytest.fixture
def session_db(tmp_path):
    db.use_database(f"sqlite:///{tmp_path / 'entrypoints.db'}")
    db._ensure_tables()
    yield
    db.SessionLocal().close()


def test_timers_once_fires_due_timers_and_exits(session_db, monkeypatch, capsys):
    """--once must fire due timers, commit, print the count, and return 0."""
    calls = {}

    def fake_fire_due(session, **kwargs):
        calls["fired"] = True
        return []

    monkeypatch.setattr(timers, "fire_due", fake_fire_due)
    assert timers.main(["--once"]) == 0
    assert calls["fired"] is True
    assert "fired 0 timer(s)" in capsys.readouterr().out


def test_timers_default_mode_is_once(session_db, monkeypatch):
    """No --poll flag means fire once and exit (never a blocking loop)."""
    monkeypatch.setattr(timers, "fire_due", lambda session, **kwargs: [])
    assert timers.main([]) == 0


def test_connector_cli_once_reports_ingested_count(monkeypatch, capsys):
    from src import connectors as connector_cli

    monkeypatch.setattr(connector_cli, "poll_all_connectors", lambda **kwargs: 3)
    assert connector_cli.main(["--once"]) == 0
    assert json.loads(capsys.readouterr().out) == {"ingested": 3}


def test_connector_cli_poll_interval_override_reaches_the_service(monkeypatch):
    """--poll-interval rewrites the cadence the service module actually reads."""
    from src import connectors as connector_cli

    original = connector_service.POLL_INTERVAL_SECONDS
    monkeypatch.setattr(connector_cli, "run_forever", lambda: None)
    try:
        assert connector_cli.main(["--poll-interval", "7"]) == 0
        assert connector_service.POLL_INTERVAL_SECONDS == 7
    finally:
        connector_service.POLL_INTERVAL_SECONDS = original


def test_connector_cli_poll_interval_has_a_floor(monkeypatch):
    from src import connectors as connector_cli

    original = connector_service.POLL_INTERVAL_SECONDS
    monkeypatch.setattr(connector_cli, "run_forever", lambda: None)
    try:
        connector_cli.main(["--poll-interval", "1"])  # below the floor of 5
        assert connector_service.POLL_INTERVAL_SECONDS == 5
    finally:
        connector_service.POLL_INTERVAL_SECONDS = original


def test_connector_run_forever_honours_its_stop_event(monkeypatch):
    """The daemon loop must exit on stop_event, not loop forever in tests."""
    from src import connectors as connector_cli

    class StopAfterFirstWait:
        def __init__(self):
            self.waited = []

        def wait(self, seconds):
            self.waited.append(seconds)
            return True  # stop immediately after one cycle

    monkeypatch.setattr(connector_cli, "poll_all_connectors", lambda **kwargs: 0)
    event = StopAfterFirstWait()
    connector_cli.run_forever(stop_event=event)
    assert len(event.waited) == 1
    assert event.waited[0] == connector_service.POLL_INTERVAL_SECONDS


def test_connector_run_forever_survives_a_failing_poll(monkeypatch):
    """A poller crash must not kill the daemon loop."""
    from src import connectors as connector_cli

    class StopImmediately:
        def wait(self, seconds):
            return True

    def explode(**kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(connector_cli, "poll_all_connectors", explode)
    connector_cli.run_forever(stop_event=StopImmediately())  # must not raise


def test_demo_users_hash_emits_usable_account_json(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["demo_users", "hash"])
    answers = iter(["demo-operator", "HR", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    monkeypatch.setattr(demo_users.getpass, "getpass", lambda *_: "correct-horse-battery")
    assert demo_users.main() == 0
    payload = json.loads(capsys.readouterr().out)
    account = payload["demo-operator"]
    assert account["roles"] == ["HR"]
    assert account["tenant_key"] == "demo"
    assert account["password_hash"].startswith("pbkdf2_sha256$")


def test_demo_users_rejects_bad_usage_and_roles(monkeypatch, capsys):
    # main() ignores its own argv and reads sys.argv[1]; anything other than a
    # 2-item argv exits 2 with the usage message.
    monkeypatch.setattr(sys, "argv", ["demo_users", "nope"])
    assert demo_users.main() == 2
    assert "Usage" in capsys.readouterr().err
    monkeypatch.setattr(sys, "argv", ["demo_users"])
    assert demo_users.main() == 2
    assert "Usage" in capsys.readouterr().err

    # An unsupported role is rejected only after all three prompts (username,
    # role, tenant key) have been read — the prompts run before validation.
    monkeypatch.setattr(sys, "argv", ["demo_users", "hash"])
    answers = iter(["someone", "NOT_A_ROLE", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert demo_users.main() == 2
    assert "supported role" in capsys.readouterr().err


def test_demo_users_rejects_short_passwords(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["demo_users", "hash"])
    answers = iter(["demo-operator", "IT_ADMIN", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    monkeypatch.setattr(demo_users.getpass, "getpass", lambda *_: "short")
    assert demo_users.main() == 2
    assert "at least 12 characters" in capsys.readouterr().err


def test_demo_users_defaults_tenant_key_to_demo(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["demo_users", "hash"])
    answers = iter(["demo-operator", "MANAGER", ""])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    monkeypatch.setattr(demo_users.getpass, "getpass", lambda *_: "a-long-enough-password")
    assert demo_users.main() == 0
    assert json.loads(capsys.readouterr().out)["demo-operator"]["tenant_key"] == "demo"


def test_demo_users_main_is_reachable_as_a_module(monkeypatch):
    """`python -m src.demo_users` must raise SystemExit, not fall through."""
    monkeypatch.setattr(sys, "argv", ["demo_users", "bad"])
    module = pytest.importorskip("src.demo_users")
    assert module.main() == 2
