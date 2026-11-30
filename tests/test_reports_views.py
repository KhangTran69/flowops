"""Offline tests for the reporting-view lifecycle on SQLite.

``ensure_views``/``drop_views`` were only exercised indirectly through the
API routes: the guard that skips a half-migrated database and the teardown
path had no coverage.
"""

import pytest
from sqlalchemy import create_engine, inspect, text

from src import db, reports


@pytest.fixture
def database(tmp_path):
    db.use_database(f"sqlite:///{tmp_path / 'reports-views.db'}")
    db._ensure_tables()
    yield


def test_ensure_views_returns_quietly_when_base_tables_are_missing():
    """A half-migrated database must not crash view creation."""
    bare = create_engine("sqlite://")  # in-memory, no FlowOps tables
    reports.ensure_views(bare)  # must not raise
    assert inspect(bare).get_view_names() == []


def test_ensure_views_is_idempotent_and_creates_every_view(database):
    reports.ensure_views(db.engine)
    assert set(inspect(db.engine).get_view_names()) == set(reports.VIEWS)
    # A second pass must not raise (CREATE VIEW IF NOT EXISTS on SQLite).
    reports.ensure_views(db.engine)
    assert set(inspect(db.engine).get_view_names()) == set(reports.VIEWS)


def test_drop_views_removes_every_view_but_not_the_tables(database):
    reports.ensure_views(db.engine)
    with db.engine.connect() as connection:
        reports.drop_views(connection)
    assert inspect(db.engine).get_view_names() == []
    assert "tickets" in inspect(db.engine).get_table_names()


def test_views_remains_queryable_after_recreation(database):
    """Create, drop, recreate — the second generation must still query."""
    reports.ensure_views(db.engine)
    with db.engine.connect() as connection:
        reports.drop_views(connection)
    reports.ensure_views(db.engine)
    with db.engine.connect() as connection:
        for name in reports.VIEWS:
            connection.execute(text(f"SELECT * FROM {name} LIMIT 1"))
