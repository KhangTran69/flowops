"""Shared database time for leased work; SQLite retains its development clock."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from src import db


def sample(session: Session, explicit: datetime | None = None) -> datetime:
    """Explicit logical times keep deterministic tests independent of the live clock."""
    if explicit is not None:
        return explicit
    if session.get_bind().dialect.name == "postgresql":
        return session.execute(select(func.clock_timestamp())).scalar_one()
    return db.utcnow()


def after_row_lock(
    session: Session, id_column: InstrumentedAttribute[int], row_id: int, explicit: datetime | None = None,
) -> datetime:
    """Sample live PostgreSQL time only after any wait for the target row's lock."""
    if explicit is None and session.get_bind().dialect.name == "postgresql":
        session.execute(select(id_column).where(id_column == row_id).with_for_update()).scalar_one_or_none()
    return sample(session, explicit)
