"""Exercise the Alembic revision chain on a separate empty disposable PostgreSQL database."""

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

DATABASE_NAME = "flowops_migration_rehearsal"
TICKET_COUNT = 1000
RUN_COUNT = 50
EMPLOYEE_COUNT = 50
STAMP = datetime(2026, 11, 27, tzinfo=timezone.utc)


def validate_target(environ):
    if environ.get("FLOWOPS_DISPOSABLE_MIGRATION_REHEARSAL") != "1" or environ.get("FLOWOPS_ENVIRONMENT") != "development":
        raise ValueError("Migration rehearsal requires explicit disposable development opt-in.")
    try:
        url = sa.engine.make_url(environ.get("FLOWOPS_DATABASE_URL", ""))
    except (ValueError, sa.exc.ArgumentError):
        raise ValueError("A valid local PostgreSQL rehearsal URL is required.") from None
    if (
        url.drivername != "postgresql+psycopg"
        or url.host not in {"127.0.0.1", "localhost", "::1"}
        or url.database != DATABASE_NAME
        or url.query
    ):
        raise ValueError("Migration rehearsal requires the dedicated loopback PostgreSQL database.")
    return url


def require_empty(connection):
    inspector = sa.inspect(connection)
    if (
        inspector.get_table_names()
        or inspector.get_view_names()
        or inspector.get_materialized_view_names()
        or inspector.get_sequence_names()
    ):
        raise ValueError("Migration rehearsal requires an empty database; existing data was not changed.")


def insert_fixture(connection, expected, name, rows):
    table = sa.Table(name, sa.MetaData(), autoload_with=connection)
    connection.execute(table.insert(), rows)
    columns = tuple(rows[0])
    expected[name] = columns, [tuple(row[column] for column in columns) for row in rows]


def seed_baseline(connection, expected):
    insert_fixture(connection, expected, "tickets", [
        dict(ticket_id=f"migration-{index:04d}", requester_id=index, title=f"Synthetic ticket {index}",
             status="open", priority="urgent" if index % 5 == 0 else "normal", created_at=STAMP, updated_at=STAMP)
        for index in range(1, TICKET_COUNT + 1)
    ])


def seed_workflows(connection, expected):
    ids = range(1, RUN_COUNT + 1)
    insert_fixture(connection, expected, "onboarding_requests", [
        dict(id=index, request_type="onboarding", employee_name=f"Synthetic hire {index}",
             employee_email=f"hire-{index}@example.test", department="IT", requester_id=index,
             status="completed", created_at=STAMP)
        for index in ids
    ])
    insert_fixture(connection, expected, "checklist_items", [
        dict(id=index, request_id=index, step="Synthetic task", queue="it-support", requires_approval=False,
             status="completed", updated_at=STAMP)
        for index in ids
    ])
    insert_fixture(connection, expected, "workflow_runs", [
        dict(id=index, request_id=index, status="completed", max_parallel=4,
             created_at=STAMP, started_at=STAMP, completed_at=STAMP)
        for index in ids
    ])
    insert_fixture(connection, expected, "workflow_step_runs", [
        dict(id=index, run_id=index, checklist_item_id=index, attempt=1, status="succeeded",
             scheduled_at=STAMP, started_at=STAMP, completed_at=STAMP, output_json='{"synthetic":true}')
        for index in ids
    ])
    insert_fixture(connection, expected, "workflow_events", [
        dict(id=index, run_id=index, step_run_id=index, event_type="workflow.step.succeeded",
             payload_json='{"synthetic":true}', created_at=STAMP)
        for index in ids
    ])


def seed_workforce(connection, expected):
    ids = range(1, EMPLOYEE_COUNT + 1)
    insert_fixture(connection, expected, "employees", [
        dict(id=index, employee_number=f"SYN-{index:04d}", full_name=f"Synthetic employee {index}",
             work_email=f"legacy-{index}@example.test", department="IT", job_title="Analyst",
             start_date="2026-11-27", manager_subject="synthetic-manager", status="ACTIVE", created_at=STAMP)
        for index in ids
    ])
    insert_fixture(connection, expected, "staff_onboarding_requests", [
        dict(id=index, employee_id=index, status="DRAFT", created_by="synthetic-manager",
             created_at=STAMP, updated_at=STAMP)
        for index in ids
    ])
    insert_fixture(connection, expected, "it_setup_tasks", [
        dict(id=index, request_id=index, task_key="synthetic-task", title="Synthetic task",
             description="Migration rehearsal", required=True, status="TODO", created_at=STAMP)
        for index in ids
    ])


def reconcile(connection, expected, head):
    version = connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one()
    if version != head:
        raise RuntimeError("Migration rehearsal did not reach the expected revision.")
    for name, (columns, rows) in expected.items():
        table = sa.Table(name, sa.MetaData(), autoload_with=connection)
        actual = connection.execute(
            sa.select(*(table.c[column] for column in columns)).order_by(*table.primary_key.columns)
        ).all()
        if [tuple(row) for row in actual] != rows:
            raise RuntimeError(f"Migration fixture reconciliation failed: {name}")
    for name in ("employees", "staff_onboarding_requests", "it_setup_tasks"):
        table = sa.Table(name, sa.MetaData(), autoload_with=connection)
        assigned = connection.scalar(sa.select(sa.func.count()).select_from(table).where(table.c.tenant_key.is_not(None)))
        if assigned:
            raise RuntimeError(f"Legacy workforce records unexpectedly acquired a tenant: {name}")
    tickets = sa.Table("tickets", sa.MetaData(), autoload_with=connection)
    unexpected = connection.scalar(sa.select(sa.func.count()).select_from(tickets).where(
        sa.or_(tickets.c.description.is_not(None), tickets.c.requester_email.is_not(None))
    ))
    if unexpected:
        raise RuntimeError("Legacy ticket metadata was unexpectedly populated.")


def main():
    url = validate_target(os.environ)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
    directory = ScriptDirectory.from_config(config)
    head = directory.get_current_head()
    revisions = list(reversed(list(directory.walk_revisions())))
    seeders = {
        "0001_initial_schema": seed_baseline,
        "0007_workflow_orchestrator": seed_workflows,
        "0011_workforce": seed_workforce,
    }
    expected = {}
    report = {
        "environment": "disposable-postgresql-synthetic",
        "git_sha": os.environ.get("GITHUB_SHA"),
        "expected_head": head,
        "revisions": [],
        "fixture_counts": {},
        "migration_seconds": 0.0,
        "status": "failed",
    }
    report_path = Path(os.environ.get("FLOWOPS_MIGRATION_REPORT", "tmp/migration-rehearsal.json"))
    phase = "preflight"
    engine = sa.create_engine(url)
    started = time.perf_counter()
    try:
        with engine.connect() as connection:
            require_empty(connection)
        for revision in revisions:
            phase = revision.revision
            begin = time.perf_counter()
            command.upgrade(config, revision.revision)
            duration = time.perf_counter() - begin
            report["revisions"].append({"revision": revision.revision, "seconds": round(duration, 6)})
            report["migration_seconds"] += duration
            if revision.revision in seeders:
                with engine.begin() as connection:
                    seeders[revision.revision](connection, expected)
                report["fixture_counts"] = {name: len(rows) for name, (_, rows) in expected.items()}
        phase = "reconciliation"
        if len(expected) != 9:
            raise RuntimeError("A required migration fixture boundary was not exercised.")
        with engine.connect() as connection:
            reconcile(connection, expected, head)
        phase = "repeat-upgrade"
        command.upgrade(config, "head")
        with engine.connect() as connection:
            reconcile(connection, expected, head)
        report["status"] = "passed"
        print("MIGRATION_REHEARSAL: PASS; complete chain, fixture integrity and repeat upgrade verified.")
    except Exception as error:
        report["failed_phase"] = phase
        report["error_type"] = type(error).__name__
        raise
    finally:
        engine.dispose()
        report["migration_seconds"] = round(report["migration_seconds"], 6)
        report["elapsed_seconds"] = round(time.perf_counter() - started, 6)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
