"""Add durable monitoring alert delivery and receipt ledgers."""

import sqlalchemy as sa
from alembic import op

revision = "0019_durable_alerts"
down_revision = "0018_shared_rate_limit"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("alert_deliveries"):
        op.create_table(
            "alert_deliveries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("event_id", sa.String(64), nullable=False, unique=True),
            sa.Column("destination_digest", sa.String(64), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("attempt_limit", sa.Integer(), nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
            sa.Column("owner_token", sa.String(64)),
            sa.Column("lease_until", sa.DateTime(timezone=True)),
            sa.Column("last_error", sa.String(80)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_alert_deliveries_due", "alert_deliveries", ["status", "next_attempt_at"])
    if not inspector.has_table("alert_receipts"):
        op.create_table(
            "alert_receipts",
            sa.Column("event_id", sa.String(64), primary_key=True),
            sa.Column("payload_json", sa.Text(), nullable=False),
            sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade():
    # A rollback of a release containing committed alert custody would lose
    # reconciliation state. Restore an approved backup instead.
    for name in ("alert_deliveries", "alert_receipts"):
        if op.get_bind().execute(sa.text(f"SELECT count(*) FROM {name}")).scalar_one():
            raise RuntimeError("Alert custody is not empty; preserve the ledger before downgrade.")
    op.drop_table("alert_receipts")
    op.drop_table("alert_deliveries")
