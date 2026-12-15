"""Offline tests for the protected release boundary."""
import pytest

from scripts import release_preflight


@pytest.fixture
def release_env():
    return {
        "FLOWOPS_ENVIRONMENT": "production",
        "FLOWOPS_RUN_MIGRATIONS": "false",
        "FLOWOPS_RATE_LIMIT_PER_MINUTE": "120",
        "FLOWOPS_ACTION_ADAPTER": "simulated",
        "FLOWOPS_AUTOMATION_ADAPTER": "simulated",
        "FLOWOPS_AI_ADAPTER": "simulated",
        "FLOWOPS_DATABASE_URL": "postgresql+psycopg://test:example@db.invalid/flowops",
        "FLOWOPS_AUTH_REQUIRED": "true",
        "FLOWOPS_UI_AUTH_REQUIRED": "true",
        "FLOWOPS_SESSION_COOKIE_SECURE": "true",
        "FLOWOPS_SESSION_SECRET": "s" * 32,
        "FLOWOPS_WEBHOOK_API_KEY": "w" * 32,
        "FLOWOPS_ENTRA_ISSUER": "https://issuer.invalid",
        "FLOWOPS_ENTRA_AUDIENCE": "test",
        "FLOWOPS_ENTRA_JWKS_URL": "https://issuer.invalid/keys",
    }


def test_release_configuration(release_env):
    release_preflight.validate_release(release_env)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("FLOWOPS_ENVIRONMENT", "development"),
        ("FLOWOPS_RUN_MIGRATIONS", "true"),
        ("FLOWOPS_LEGACY_UI_REHEARSAL", "1"),
        ("FLOWOPS_LEGACY_UI_REHEARSAL", "unexpected"),
        ("FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL", "1"),
        ("FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL", "unexpected"),
        ("FLOWOPS_COMMAND_CENTER_DEV", "true"),
        ("FLOWOPS_COMMAND_CENTER_WORKFORCE_DEV", "true"),
        ("FLOWOPS_RATE_LIMIT_PER_MINUTE", "0"),
        ("FLOWOPS_RATE_LIMIT_PER_MINUTE", "-1"),
        ("FLOWOPS_RATE_LIMIT_PER_MINUTE", "100001"),
        ("FLOWOPS_RATE_LIMIT_PER_MINUTE", "bad"),
        ("FLOWOPS_DEV_BEARER_TOKEN", "not-for-production"),
        ("FLOWOPS_DEMO_USERS", "{}"),
        ("FLOWOPS_DATABASE_URL", "sqlite:///local.db"),
        ("FLOWOPS_DATABASE_URL", "invalid"),
        ("FLOWOPS_AUTH_REQUIRED", "false"),
        ("FLOWOPS_UI_AUTH_REQUIRED", "false"),
        ("FLOWOPS_SESSION_COOKIE_SECURE", "false"),
        ("FLOWOPS_WEBHOOK_API_KEY", "short"),
        ("FLOWOPS_ENTRA_JWKS_URL", ""),
        ("FLOWOPS_ACTION_ADAPTER", "live"),
        ("FLOWOPS_NOTIFICATION_WEBHOOK_URL", "https://example.invalid"),
        ("FLOWOPS_ACTION_FAILURE_WEBHOOK_URL", "https://example.invalid"),
        ("FLOWOPS_N8N_WEBHOOK_URL", "https://example.invalid"),
        ("FLOWOPS_AUTOMATION_CALLBACK_SECRET", "c" * 32),
        ("FLOWOPS_ENTRA_JWKS_URL", "http://issuer.invalid/keys"),
        ("FLOWOPS_WEBHOOK_API_KEY", "s" * 32),
    ],
)
def test_invalid_release_configuration(release_env, key, value):
    with pytest.raises(ValueError):
        release_preflight.validate_release({**release_env, key: value})


def test_preflight_failure_never_runs_migration(monkeypatch):
    def reject(_):
        raise ValueError("invalid configuration")

    def unexpected(*args, **kwargs):
        pytest.fail("migration started before configuration validation")

    monkeypatch.setattr(release_preflight, "validate_release", reject)
    monkeypatch.setattr(release_preflight, "migrate_once", unexpected)
    with pytest.raises(ValueError, match="invalid configuration"):
        release_preflight.main()


def test_validated_release_runs_single_migration(monkeypatch, release_env):
    calls = []
    monkeypatch.setenv("FLOWOPS_DATABASE_URL", release_env["FLOWOPS_DATABASE_URL"])
    monkeypatch.setattr(release_preflight, "validate_release", lambda _: None)
    monkeypatch.setattr(release_preflight.build_info, "read_revision", lambda: "a" * 40)
    monkeypatch.setattr(release_preflight, "migrate_once", calls.append)
    release_preflight.main()
    assert calls == [release_env["FLOWOPS_DATABASE_URL"]]


@pytest.mark.parametrize("acquired", [True, False])
def test_release_lock_prevents_concurrent_migration(monkeypatch, acquired):
    from unittest.mock import MagicMock

    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execute.return_value.scalar_one.return_value = acquired
    monkeypatch.setattr(release_preflight, "create_engine", lambda *args, **kwargs: engine)
    connection.invalidated = False
    upgrade = MagicMock()
    monkeypatch.setattr(release_preflight.command, "upgrade", upgrade)
    monkeypatch.setattr(release_preflight.ScriptDirectory, "from_config", lambda _: MagicMock(get_heads=lambda: ["head"]))
    monkeypatch.setattr(release_preflight.MigrationContext, "configure", lambda _: MagicMock(get_current_heads=lambda: ("head",)))
    if acquired:
        release_preflight._migrate_locked("unused")
        upgrade.assert_called_once()
        config, target = upgrade.call_args.args
        assert target == "head" and config.attributes["connection"] is connection
        assert "pg_advisory_unlock" in str(connection.execute.call_args.args[0])
    else:
        with pytest.raises(RuntimeError, match="migration lock"):
            release_preflight._migrate_locked("unused")
        upgrade.assert_not_called()
    engine.dispose.assert_called_once()


def test_release_child_preserves_wall_clock_deadline_and_database_target(monkeypatch):
    from unittest.mock import MagicMock

    run = MagicMock()
    monkeypatch.setattr(release_preflight.subprocess, "run", run)
    release_preflight.migrate_once("postgresql+psycopg://db.invalid/target")
    args, = run.call_args.args
    assert args == [release_preflight.sys.executable, "-m", "scripts.release_preflight", "--locked-migrate"]
    assert run.call_args.kwargs["env"]["FLOWOPS_DATABASE_URL"] == "postgresql+psycopg://db.invalid/target"
    assert run.call_args.kwargs["timeout"] == 600 and run.call_args.kwargs["check"] is True


def test_locked_child_revalidates_configuration(monkeypatch):
    def reject(_):
        raise ValueError("invalid configuration")

    def unexpected(*args, **kwargs):
        pytest.fail("Database lock started before child validation")

    monkeypatch.setattr(release_preflight, "validate_release", reject)
    monkeypatch.setattr(release_preflight, "_migrate_locked", unexpected)
    with pytest.raises(ValueError, match="invalid configuration"):
        release_preflight.main(locked=True)


def test_local_rehearsal_flags_prevent_migration_before_database_access(monkeypatch, release_env):
    for key, value in release_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL", "1")

    def unexpected(*args, **kwargs):
        pytest.fail("Protected migration began with a local-only rehearsal enabled")

    monkeypatch.setattr(release_preflight, "migrate_once", unexpected)
    with pytest.raises(ValueError):
        release_preflight.main()


def test_missing_packaged_revision_prevents_release_migration(monkeypatch):
    monkeypatch.setattr(release_preflight, "validate_release", lambda _: None)
    monkeypatch.setattr(release_preflight.build_info, "read_revision", lambda: None)
    monkeypatch.setattr(release_preflight, "migrate_once", lambda _: pytest.fail("Migration started without revision"))
    monkeypatch.setattr(release_preflight, "_migrate_locked", lambda _: pytest.fail("Child started without revision"))
    for locked in (False, True):
        with pytest.raises(ValueError, match="packaged build revision"):
            release_preflight.main(locked=locked)
