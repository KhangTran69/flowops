"""Guardrail tests for the disposable migration rehearsal."""

import pytest
from sqlalchemy import create_engine, text

from scripts.rehearse_migrations import require_empty, validate_target


def _environment(**changes):
    return {
        "FLOWOPS_DISPOSABLE_MIGRATION_REHEARSAL": "1",
        "FLOWOPS_ENVIRONMENT": "development",
        "FLOWOPS_DATABASE_URL": "postgresql+psycopg://flowops:flowops@127.0.0.1/flowops_migration_rehearsal",
        **changes,
    }


@pytest.mark.parametrize("changes", [
    {"FLOWOPS_DISPOSABLE_MIGRATION_REHEARSAL": "0"},
    {"FLOWOPS_ENVIRONMENT": "production"},
    {"FLOWOPS_DATABASE_URL": "postgresql+psycopg://flowops@database.example/flowops_migration_rehearsal"},
    {"FLOWOPS_DATABASE_URL": "postgresql+psycopg://flowops@127.0.0.1/flowops"},
    {"FLOWOPS_DATABASE_URL": "postgresql+psycopg://flowops@127.0.0.1/flowops_migration_rehearsal?host=remote.example"},
    {"FLOWOPS_DATABASE_URL": "sqlite:///data/flowops.db"},
])
def test_rehearsal_rejects_unapproved_target(changes):
    with pytest.raises(ValueError):
        validate_target(_environment(**changes))


def test_rehearsal_accepts_dedicated_local_target():
    assert validate_target(_environment()).database == "flowops_migration_rehearsal"


def test_rehearsal_refuses_existing_tables_before_migration():
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE existing_data (id integer)"))
            connection.execute(text("INSERT INTO existing_data VALUES (7)"))
            with pytest.raises(ValueError, match="empty database"):
                require_empty(connection)
            assert connection.execute(text("SELECT id FROM existing_data")).scalar_one() == 7
    finally:
        engine.dispose()
