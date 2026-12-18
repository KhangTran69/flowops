"""Database setup and models for FlowOps (v0.3).

SQLAlchemy 2.0 with a SQLite default for local development and tests.
The same code runs on PostgreSQL by setting FLOWOPS_DATABASE_URL to a
postgresql+psycopg:// connection string.
"""

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from typing import cast

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
    text,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    sessionmaker,
)

DEFAULT_DATABASE_URL = os.environ.get(
    "FLOWOPS_DATABASE_URL", "sqlite:///data/flowops.db"
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class TicketRecord(Base):
    """A normalized ticket as stored by the intake API."""

    __tablename__ = "tickets"

    ticket_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    requester_id: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    queue: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # Ticket closing (v1.0 preview): both columns are nullable, so rows
    # written before this change stay valid (NULL = never closed).
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    requester_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ExecutionLogRecord(Base):
    """One workflow execution step: what ran, whether it worked, how long."""

    __tablename__ = "execution_logs"
    __table_args__ = (
        Index("ix_execution_logs_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # success|failure
    ticket_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_subject: Mapped[str | None] = mapped_column(String(256), nullable=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class IdempotencyRecord(Base):
    """Reservation and stored response for an Idempotency-Key."""

    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    ticket_id: Mapped[str] = mapped_column(String(64), nullable=False)
    response_json: Mapped[str] = mapped_column(Text, nullable=False)
    owner_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    resource_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ActionExecutionRecord(Base):
    """Durable audit record for one onboarding action attempt."""

    __tablename__ = "action_executions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    checklist_item_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_subject: Mapped[str | None] = mapped_column(String(256), nullable=True)
    adapter: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    error_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_reference: Mapped[str | None] = mapped_column(String(256), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class WorkflowJobRecord(Base):
    """A durable, leased unit of workflow work.

    ``lease_owner_token`` and ``lease_expires_at`` fence completion: a worker
    that lost its lease cannot mark the job succeeded or schedule a retry.
    """

    @property
    def payload(self) -> dict | None:
        """Parsed ``payload_json`` (None when absent or malformed)."""
        try:
            return json.loads(self.payload_json) if self.payload_json else None
        except (TypeError, json.JSONDecodeError):
            return None

    @property
    def result(self) -> dict | None:
        """Parsed ``result_json`` (None when absent or malformed)."""
        try:
            return json.loads(self.result_json) if self.result_json else None
        except (TypeError, json.JSONDecodeError):
            return None

    __tablename__ = "workflow_jobs"
    __table_args__ = (
        Index("ix_workflow_jobs_status_available", "status", "available_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(
        String(200), nullable=True, unique=True
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="queued"
    )  # queued|running|succeeded|retry_scheduled|failed|cancelled
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    lease_owner_token: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    resource_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AlertDeliveryRecord(Base):
    """Durable handoff of a normalized monitoring alert to one configured receiver."""

    __tablename__ = "alert_deliveries"
    __table_args__ = (Index("ix_alert_deliveries_due", "status", "next_attempt_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    destination_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempt_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    owner_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(80), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AlertReceiptRecord(Base):
    """Receiver-side inbox: acknowledge only after the immutable event is committed."""

    __tablename__ = "alert_receipts"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class NotificationOutboxRecord(Base):
    """A failed outbound webhook delivery kept for a later retry (v1.0 preview).

    When ``deliver_webhook`` exhausts its in-request retries, the payload is
    stored here so operators can see it and retry manually via
    ``POST /notifications/retry`` instead of losing the event silently.
    """

    __tablename__ = "notification_outbox"
    __table_args__ = (
        Index("ix_notification_outbox_status_next", "status", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    ticket_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending"
    )  # pending | delivered | failed
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_owner_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=utcnow
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class OnboardingRequestRecord(Base):
    """An onboarding or offboarding request (v0.5)."""

    __tablename__ = "onboarding_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_type: Mapped[str] = mapped_column(String(16), nullable=False)
    employee_name: Mapped[str] = mapped_column(String(200), nullable=False)
    employee_email: Mapped[str] = mapped_column(String(320), nullable=False)
    department: Mapped[str] = mapped_column(String(120), nullable=False)
    requester_id: Mapped[int] = mapped_column(Integer, nullable=False)
    start_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="in_progress", index=True
    )
    # v1.3: request is pinned to an immutable definition version.
    definition_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    definition_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class TenantRecord(Base):
    """A managed client tenant (MSP / GDAP context).

    Secrets are never stored here: ``credential_ref`` names the environment
    variables (``FLOWOPS_TENANT_<REF>_GRAPH_CLIENT_SECRET``) that hold them.
    """

    __tablename__ = "tenants"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    entra_tenant_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    default_domain: Mapped[str | None] = mapped_column(String(255), nullable=True)
    licence_sku: Mapped[str | None] = mapped_column(String(120), nullable=True)
    usage_location: Mapped[str | None] = mapped_column(String(2), nullable=True)
    psa_company_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    credential_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    baseline_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class ExternalLinkRecord(Base):
    """Maps a FlowOps record to its id in an external system (e.g. ConnectWise)."""

    __tablename__ = "external_links"
    __table_args__ = (
        UniqueConstraint("system", "local_type", "local_id", name="uq_external_link_local"),
        UniqueConstraint("system", "local_type", "external_id", name="uq_external_link_remote"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    system: Mapped[str] = mapped_column(String(32), nullable=False)
    local_type: Mapped[str] = mapped_column(String(32), nullable=False)
    local_id: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChecklistItemRecord(Base):
    """One step of an onboarding/offboarding checklist (v0.5)."""

    __tablename__ = "checklist_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(
        Integer, nullable=False, index=True
    )
    step: Mapped[str] = mapped_column(String(200), nullable=False)
    # v0.6.1: stable identifier for the step (e.g. "disable_user_account").
    # Nullable so rows written before this change stay valid; the API fills
    # it in for every new checklist, and _add_missing_columns() migrates
    # pre-existing SQLite files additively (no data is touched).
    step_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    queue: Mapped[str] = mapped_column(String(64), nullable=False)
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    # v0.6 placeholder: which automation runs when this step completes
    # ("none" for manual steps, "m365_provision" for the simulated one).
    # Both new columns are nullable so older rows stay valid; the API fills
    # them in, and _add_missing_columns() migrates pre-existing SQLite files.
    action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON from the action
    # v1.1 DAG: prerequisite step keys and structured action output.
    # Both nullable so pre-v1.1 rows stay valid and SQLite can add them.
    depends_on_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    output_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    join_mode: Mapped[str | None] = mapped_column(String(8), nullable=True, default="all")
    when_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    sla_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    escalation_queue: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class OffboardingCompletionRecord(Base):
    """Idempotent completion ledger for offboarding steps (v0.6.1).

    One row per ``(checklist_id, step_key)`` records that an offboarding
    step was executed and stores its result. The unique constraint is the
    hard guarantee: even if two requests race past the pre-check, only one
    row can exist, so account-disable side effects never run twice.

    Onboarding uses a different mechanism (the checklist item's own status
    plus ``result`` column) — see the note in src/api.py near
    ``complete_offboarding_step`` for why they are not unified yet.
    """

    __tablename__ = "offboarding_completions"
    __table_args__ = (
        UniqueConstraint("checklist_id", "step_key", name="uq_offboarding_completion_step"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    checklist_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    step_key: Mapped[str] = mapped_column(String(64), nullable=False)
    # NULL means a legacy completed row (the table predates status tracking).
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    owner_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    result_json: Mapped[str] = mapped_column(Text, nullable=False)  # stored response body


_tables_ready = False
_tables_lock = threading.Lock()

def _sqlite_connect_args(url: str) -> dict:
    """SQLite needs a generous busy timeout so concurrent workers queue, not fail."""
    if not str(url).startswith("sqlite"):
        return {}
    return {"check_same_thread": False, "timeout": 30}


def _enable_sqlite_pragmas(target_engine) -> None:
    """WAL + busy_timeout keep concurrent workers from raising 'database is locked'.

    WAL lets readers proceed during a write and busy_timeout makes a blocked
    writer wait instead of failing immediately, which is what makes running more
    than one worker against SQLite viable.
    """
    if target_engine.dialect.name != "sqlite":
        return
    if target_engine.url.database in (None, "", ":memory:"):
        return

    @event.listens_for(target_engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - driver hook
        cursor = dbapi_connection.cursor()
        try:
            # journal_mode is set once in _ensure_tables: switching it requires an
            # exclusive lock, so doing it on every connect can block under load.
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


engine = create_engine(
    DEFAULT_DATABASE_URL,
    connect_args=_sqlite_connect_args(DEFAULT_DATABASE_URL),
)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
_enable_sqlite_pragmas(engine)


def use_database(url: str) -> None:
    """Point the module at a different database (used by tests)."""
    global engine, SessionLocal, _tables_ready
    engine = create_engine(
        url,
        connect_args=_sqlite_connect_args(url),
    )
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    _enable_sqlite_pragmas(engine)
    _tables_ready = False


def _ensure_sqlite_dir() -> None:
    url = str(engine.url)
    if not url.startswith("sqlite:///") or url.endswith(":memory"):
        return
    parent = os.path.dirname(url[len("sqlite:///"):])
    if parent:
        os.makedirs(parent, exist_ok=True)


def _add_missing_columns() -> None:
    """Add newly introduced nullable columns to pre-existing SQLite tables.

    ``Base.metadata.create_all`` only creates *missing tables*; it never
    changes an existing table. So an older ``flowops.db`` would keep its
    old ``tickets`` shape and break new code that reads, for example,
    ``resolution_note``. This tiny migration adds any missing nullable
    column with ``ALTER TABLE ... ADD COLUMN`` (no data is touched).
    New databases created by ``create_all`` already have every column,
    so this is a no-op for them.
    """
    if engine.dialect.name != "sqlite":
        return  # PostgreSQL deployments should use Alembic-style migrations.
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            if not inspector.has_table(table.name):
                continue
            existing = {column["name"] for column in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in existing or not column.nullable:
                    continue  # Only safe to auto-add optional columns.
                spec = column.type.compile(dialect=engine.dialect)
                connection.execute(
                    text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {spec}')
                )


def _ensure_event_identity() -> None:
    """Upgrade legacy local event fingerprints to tenant/connector-scoped IDs."""
    if engine.dialect.name != "sqlite":
        return
    if not inspect(engine).has_table("events"):
        return
    with engine.begin() as connection:
        connection.execute(
            text("CREATE INDEX IF NOT EXISTS ix_events_connector_id ON events (connector_id)")
        )
        select = text(
            "SELECT id, tenant_key, connector_id, source, event_type, external_id, fingerprint "
            "FROM events WHERE id > :last_id ORDER BY id LIMIT 1000"
        )
        update = text("UPDATE events SET fingerprint = :fingerprint WHERE id = :event_id")
        last_id = 0
        while batch := connection.execute(select, {"last_id": last_id}).fetchall():
            updates = []
            for row in batch:
                if re.fullmatch(r"v2:[a-f0-9]{64}", row.fingerprint or ""):
                    continue
                identity = json.dumps(
                    [
                        2,
                        row.tenant_key[:64] if row.tenant_key else row.tenant_key,
                        row.connector_id,
                        row.source[:40],
                        row.event_type[:80],
                        row.external_id[:255],
                    ],
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
                updates.append(
                    {
                        "event_id": row.id,
                        "fingerprint": "v2:" + hashlib.sha256(identity.encode("utf-8")).hexdigest(),
                    }
                )
            if updates:
                connection.execute(update, updates)
            last_id = batch[-1].id


def _ensure_idempotency_owner_token() -> None:
    """Add the fencing column to databases created before it existed.

    ``create_all`` only creates missing tables, so an existing local
    ``idempotency_keys`` table needs a small, additive migration. The column is
    nullable so pre-fencing rows remain readable and can be taken over.
    """
    inspector = inspect(engine)
    if "idempotency_keys" not in inspector.get_table_names():
        return
    column_names = {
        column["name"] for column in inspector.get_columns("idempotency_keys")
    }
    if "owner_token" in column_names:
        return
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE idempotency_keys ADD COLUMN owner_token VARCHAR(64)")
        )


def _ensure_idempotency_resource_type() -> None:
    """Add the ticket/onboarding scope to databases created before it existed."""
    inspector = inspect(engine)
    if "idempotency_keys" not in inspector.get_table_names():
        return
    column_names = {
        column["name"] for column in inspector.get_columns("idempotency_keys")
    }
    if "resource_type" in column_names:
        return
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE idempotency_keys ADD COLUMN resource_type VARCHAR(32)")
        )


def _ensure_execution_log_actor() -> None:
    """Add actor attribution to execution logs created before it existed."""
    inspector = inspect(engine)
    if "execution_logs" not in inspector.get_table_names():
        return
    columns = {
        column["name"] for column in inspector.get_columns("execution_logs")
    }
    if "actor_subject" in columns:
        return
    with engine.begin() as connection:
        connection.execute(
            text("ALTER TABLE execution_logs ADD COLUMN actor_subject VARCHAR(256)")
        )


def _ensure_outbox_lease_columns() -> None:
    """Add dispatcher lease columns to databases created before they existed."""
    inspector = inspect(engine)
    if "notification_outbox" not in inspector.get_table_names():
        return
    columns = {
        column["name"]
        for column in inspector.get_columns("notification_outbox")
    }
    additions = {
        "lease_owner_token": "VARCHAR(64)",
        "lease_expires_at": "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME",
        "next_attempt_at": "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME",
    }
    with engine.begin() as connection:
        for name, ddl_type in additions.items():
            if name not in columns:
                connection.execute(
                    text(f"ALTER TABLE notification_outbox ADD COLUMN {name} {ddl_type}")
                )


def _ensure_trigger_tables() -> None:
    """Add trigger schema compatibility for older local SQLite databases."""
    if engine.dialect.name != "sqlite":
        return
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as connection:
        if "event_sources" not in tables:
            connection.execute(
                text(
                    "CREATE TABLE event_sources ("
                    "key VARCHAR(80) PRIMARY KEY, "
                    "name VARCHAR(200) NOT NULL, "
                    "secret VARCHAR(128) NOT NULL, "
                    "active BOOLEAN NOT NULL DEFAULT 1, "
                    "created_at DATETIME NOT NULL)"
                )
            )
            source_columns = set()
        else:
            source_columns = {
                column["name"] for column in inspect(connection).get_columns("event_sources")
            }
        if "global_scope" not in source_columns:
            connection.execute(
                text(
                    "ALTER TABLE event_sources "
                    "ADD COLUMN global_scope BOOLEAN NOT NULL DEFAULT 0"
                )
            )
        if "secret_generated" not in source_columns:
            connection.execute(
                text(
                    "ALTER TABLE event_sources "
                    "ADD COLUMN secret_generated BOOLEAN NOT NULL DEFAULT 0"
                )
            )
        if "triggers" not in tables:
            connection.execute(
                text(
                    "CREATE TABLE triggers ("
                    "key VARCHAR(80) PRIMARY KEY, "
                    "name VARCHAR(200) NOT NULL, "
                    "source_key VARCHAR(80) NOT NULL, "
                    "event_type VARCHAR(64) NOT NULL, "
                    "target_type VARCHAR(32) NOT NULL, "
                    "definition_key VARCHAR(80), "
                    "mapping_json TEXT NOT NULL, "
                    "schedule_kind VARCHAR(16) NOT NULL DEFAULT 'webhook', "
                    "interval_seconds INTEGER, "
                    "daily_at_utc VARCHAR(5), "
                    "active BOOLEAN NOT NULL DEFAULT 1, "
                    "last_fired_at DATETIME, "
                    "created_at DATETIME NOT NULL, "
                    "updated_at DATETIME NOT NULL)"
                )
            )
            connection.execute(
                text("CREATE INDEX ix_triggers_source_key ON triggers(source_key)")
            )
            connection.execute(
                text("CREATE INDEX ix_triggers_active ON triggers(active)")
            )
        if "trigger_deliveries" not in tables:
            connection.execute(
                text(
                    "CREATE TABLE trigger_deliveries ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "trigger_key VARCHAR(80) NOT NULL, "
                    "event_id VARCHAR(128) NOT NULL, "
                    "payload_json TEXT NOT NULL, "
                    "status VARCHAR(16) NOT NULL DEFAULT 'received', "
                    "request_id VARCHAR(64), "
                    "error TEXT, "
                    "received_at DATETIME NOT NULL, "
                    "processed_at DATETIME, "
                    "UNIQUE(trigger_key, event_id))"
                )
            )
            connection.execute(
                text("CREATE INDEX ix_trigger_deliveries_trigger_key ON trigger_deliveries(trigger_key)")
            )
            connection.execute(
                text("CREATE INDEX ix_trigger_deliveries_status ON trigger_deliveries(status)")
            )


def _ensure_tables() -> None:
    """Create missing tables once and apply additive compatibility migrations."""
    global _tables_ready
    if _tables_ready:
        return
    with _tables_lock:
        if _tables_ready:
            return
        _ensure_sqlite_dir()
        if engine.dialect.name == "sqlite" and engine.url.database not in (None, "", ":memory:"):
            with engine.begin() as connection:
                connection.execute(text("PRAGMA journal_mode=WAL"))
        Base.metadata.create_all(engine)
        _add_missing_columns()
        _ensure_event_identity()
        if engine.dialect.name == "sqlite":
            _ensure_workforce_indexes()
        _ensure_idempotency_owner_token()
        _ensure_idempotency_resource_type()
        _ensure_execution_log_actor()
        _ensure_outbox_lease_columns()
        _ensure_trigger_tables()
        from src import reports

        reports.ensure_views(engine)
        _tables_ready = True


def _ensure_workforce_indexes() -> None:
    """Keep local SQLite databases aligned with Alembic-created workforce indexes."""
    for model in (
        EmployeeRecord,
        StaffOnboardingRecord,
        WorkforceApprovalRecord,
        ITTaskRecord,
        ITAssetRecord,
        AssetAssignmentRecord,
        WorkforceAuditRecord,
        WorkforceAutomationEventRecord,
        WorkforceReminderRecord,
    ):
        for index in cast(Table, model.__table__).indexes:
            index.create(engine, checkfirst=True)


def get_session():
    """FastAPI dependency yielding a session; commits on success."""
    _ensure_tables()
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def log_execution(
    session: Session,
    *,
    run_id: str,
    action: str,
    status: str,
    ticket_id: str | None = None,
    duration_ms: int = 0,
    detail: str | None = None,
    actor_subject: str | None = None,
    correlation_id: str | None = None,
) -> None:
    """Append an execution-log row for the current run."""
    session.add(
        ExecutionLogRecord(
            run_id=run_id,
            action=action,
            status=status,
            ticket_id=ticket_id,
            duration_ms=duration_ms,
            detail=detail,
            actor_subject=actor_subject,
            correlation_id=correlation_id,
        )
    )


class RateLimitBucketRecord(Base):
    """Shared fixed-window admission counter (no raw actor identities)."""

    __tablename__ = "rate_limit_buckets"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False)


class RevokedUISessionRecord(Base):
    """A revoked signed session, retained until its maximum validity ends."""

    __tablename__ = "revoked_ui_sessions"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class ChatOpsTokenUseRecord(Base):
    """Single-use record for signed ChatOps approval tokens (v1.1)."""

    __tablename__ = "chatops_token_uses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    jti: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    request_id: Mapped[int] = mapped_column(Integer, nullable=False)
    item_id: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_subject: Mapped[str] = mapped_column(String(120), nullable=False)
    used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WorkflowRunRecord(Base):
    """One DAG execution for an onboarding/offboarding request (v1.2)."""

    __tablename__ = "workflow_runs"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_workflow_run_request"),
        Index("ix_workflow_runs_status_lease", "status", "lease_expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    max_parallel: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    lease_owner_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_tick_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WorkflowStepRunRecord(Base):
    """Execution attempt for one DAG step inside a run (v1.2)."""

    __tablename__ = "workflow_step_runs"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "checklist_item_id", "attempt", name="uq_workflow_step_attempt"
        ),
        Index("ix_workflow_step_runs_run_status", "run_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    checklist_item_id: Mapped[int] = mapped_column(Integer, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="scheduled")
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    output_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class WorkflowEventRecord(Base):
    """Append-only orchestration event stream for a run (v1.2)."""

    __tablename__ = "workflow_events"
    __table_args__ = (Index("ix_workflow_events_run_created", "run_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    step_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WorkflowDefinitionRecord(Base):
    """Versioned workflow definition (v1.3)."""

    __tablename__ = "workflow_definitions"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    request_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    current_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class WorkflowDefinitionVersionRecord(Base):
    """Immutable published/draft step graph for a definition (v1.3)."""

    __tablename__ = "workflow_definition_versions"
    __table_args__ = (
        UniqueConstraint(
            "definition_key", "version", name="uq_workflow_definition_version"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    definition_key: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    steps_json: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ConnectorRecord(Base):
    """Configured event source (v1.4 connector framework).

    ``config_json`` holds connector settings; secret values are stored as
    server-managed environment-variable names, never as raw credentials.
    Example tenant-scoped Jira config::

        {"base_url": "https://acme.atlassian.net", "email": "bot@acme.io",
         "api_token_env": "FLOWOPS_TENANT_ACME_CONNECTOR_JIRA_API_TOKEN",
         "jql": "project = OPS"}
    """

    __tablename__ = "connectors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    connector_type: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="polling")
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    cursor_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_polled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EventRecord(Base):
    """Raw normalized external event (v1.4 event-driven triggers).

    ``fingerprint`` covers tenant, connector, source, type, and external ID so
    retries are no-ops without merging events from separate sources.
    """

    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("fingerprint", name="uq_event_fingerprint"),
        Index("ix_events_source_type", "source", "event_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(400), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    connector_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class TriggerRuleRecord(Base):
    """Event-driven trigger rule (v1.4).

    Matches events by ``event_type`` (or ``"*"``) plus a safe predicate over
    the event context, then fires exactly one action: start an onboarding
    workflow run (``start_workflow``) or enqueue an outbox notification
    (``notify``).
    """

    __tablename__ = "trigger_rules"
    __table_args__ = (
        UniqueConstraint(
            "name", "tenant_key", name="uq_trigger_rule_name_tenant"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False, default="*")
    predicate: Mapped[str] = mapped_column(String(2000), nullable=False, default="true")
    action_type: Mapped[str] = mapped_column(String(24), nullable=False)
    request_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    static_inputs_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    notify_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    fired_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class WorkflowTimerRecord(Base):
    """Leased SLA timer for a checklist item (v1.3)."""

    __tablename__ = "workflow_timers"
    __table_args__ = (
        Index("ix_workflow_timers_status_due", "status", "due_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    item_id: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="step_sla")
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    lease_owner_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    fired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class EventSourceRecord(Base):
    """An external webhook source with a shared secret (v1.4)."""

    __tablename__ = "event_sources"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    secret: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    global_scope: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    secret_generated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TriggerRecord(Base):
    """An event-driven workflow trigger (v1.4)."""

    __tablename__ = "triggers"
    __table_args__ = (
        Index("ix_triggers_source_key", "source_key"),
        Index("ix_triggers_active", "active"),
    )

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    source_key: Mapped[str] = mapped_column(String(80), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    definition_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    mapping_json: Mapped[str] = mapped_column(Text, nullable=False)
    schedule_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="webhook"
    )
    interval_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    daily_at_utc: Mapped[str | None] = mapped_column(String(5), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_fired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class TriggerDeliveryRecord(Base):
    """One event delivery attempt with deduplication (v1.4)."""

    __tablename__ = "trigger_deliveries"
    __table_args__ = (
        UniqueConstraint("trigger_key", "event_id", name="uq_trigger_delivery_event"),
        Index("ix_trigger_deliveries_trigger_key", "trigger_key"),
        Index("ix_trigger_deliveries_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    trigger_key: Mapped[str] = mapped_column(String(80), nullable=False)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="received"
    )
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class EmployeeRecord(Base):
    """Employee directory entry for HR onboarding (employees do not log in)."""

    __tablename__ = "employees"
    __table_args__ = (
        UniqueConstraint("employee_number", name="uq_employee_number"),
        UniqueConstraint("work_email", name="uq_employee_work_email"),
        Index("ix_employees_tenant_status", "tenant_key", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_number: Mapped[str] = mapped_column(String(64), nullable=False)
    full_name: Mapped[str] = mapped_column(String(200), nullable=False)
    work_email: Mapped[str] = mapped_column(String(320), nullable=False)
    department: Mapped[str] = mapped_column(String(120), nullable=False)
    job_title: Mapped[str] = mapped_column(String(160), nullable=False)
    start_date: Mapped[str] = mapped_column(String(10), nullable=False)
    manager_subject: Mapped[str] = mapped_column(String(256), nullable=False, index=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StaffOnboardingRecord(Base):
    """Employee-specific request and approval lifecycle."""

    __tablename__ = "staff_onboarding_requests"
    __table_args__ = (
        Index("ix_staff_onboarding_status", "status"),
        Index("ix_staff_onboarding_tenant_status", "tenant_key", "status"),
        Index("uq_staff_onboarding_one_active", "employee_id", unique=True,
              sqlite_where=text("status IN ('DRAFT','PENDING_APPROVAL','APPROVED','IN_PROGRESS')"),
              postgresql_where=text("status IN ('DRAFT','PENDING_APPROVAL','APPROVED','IN_PROGRESS')")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), nullable=False, index=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="DRAFT")
    created_by: Mapped[str] = mapped_column(String(256), nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WorkforceApprovalRecord(Base):
    __tablename__ = "workforce_approval_decisions"
    __table_args__ = (UniqueConstraint("request_id", name="uq_workforce_approval_request"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("staff_onboarding_requests.id"), nullable=False, index=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    decision: Mapped[str] = mapped_column(String(16), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ITTaskRecord(Base):
    __tablename__ = "it_setup_tasks"
    __table_args__ = (
        UniqueConstraint("request_id", "task_key", name="uq_it_task_request_key"),
        Index("ix_it_setup_tasks_status_due", "status", "due_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("staff_onboarding_requests.id"), nullable=False, index=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    task_key: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    assignee_subject: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="TODO")
    completion_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ITAssetRecord(Base):
    __tablename__ = "it_assets"
    __table_args__ = (UniqueConstraint("asset_tag", name="uq_it_asset_tag"),
                      UniqueConstraint("serial_number", name="uq_it_asset_serial"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    serial_number: Mapped[str | None] = mapped_column(String(120), nullable=True)
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    brand_model: Mapped[str] = mapped_column(String(200), nullable=False)
    condition: Mapped[str] = mapped_column(String(24), nullable=False, default="GOOD")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="AVAILABLE", index=True)
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True, index=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AssetAssignmentRecord(Base):
    __tablename__ = "it_asset_assignments"
    __table_args__ = (Index("ix_asset_assignment_current", "asset_id", "returned_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("it_assets.id"), nullable=False, index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), nullable=False, index=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    assigned_by: Mapped[str] = mapped_column(String(256), nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    return_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class WorkforceAuditRecord(Base):
    __tablename__ = "workforce_audit_events"
    __table_args__ = (
        Index("ix_workforce_audit_created", "created_at"),
        Index("uq_workforce_error_tenant", "tenant_key", "entity_id", unique=True,
              sqlite_where=text("action = 'automation.error' AND entity_type = 'automation_event' AND tenant_key IS NOT NULL"),
              postgresql_where=text("action = 'automation.error' AND entity_type = 'automation_event' AND tenant_key IS NOT NULL")),
        Index("uq_workforce_error_global", "entity_id", unique=True,
              sqlite_where=text("action = 'automation.error' AND entity_type = 'automation_event' AND tenant_key IS NULL"),
              postgresql_where=text("action = 'automation.error' AND entity_type = 'automation_event' AND tenant_key IS NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_subject: Mapped[str] = mapped_column(String(256), nullable=False)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WorkforceAutomationEventRecord(Base):
    """Transactional outbox for n8n event delivery and callback idempotency."""

    __tablename__ = "workforce_automation_events"
    __table_args__ = (UniqueConstraint("event_id", name="uq_workforce_event_id"),
                      Index("ix_workforce_event_delivery", "delivery_status", "next_attempt_at"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    request_id: Mapped[int] = mapped_column(ForeignKey("staff_onboarding_requests.id"), nullable=False, index=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    delivery_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    workflow_status: Mapped[str] = mapped_column(String(24), nullable=False, default="WAITING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkforceReminderRecord(Base):
    __tablename__ = "workforce_reminder_events"
    __table_args__ = (UniqueConstraint("event_id", name="uq_workforce_reminder_event"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(String(128), nullable=False)
    task_id: Mapped[int] = mapped_column(ForeignKey("it_setup_tasks.id"), nullable=False, index=True)
    tenant_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

@event.listens_for(Base.metadata, "before_drop")
def _drop_reporting_views(target, connection, **kw) -> None:
    """Reporting views depend on the tables, so drop them first."""
    from src import reports

    reports.drop_views(connection)
