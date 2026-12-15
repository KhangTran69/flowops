"""Rehearse interrupted alert custody on two explicitly disposable databases."""

import argparse
import json
import os
import re
from datetime import datetime, timedelta, timezone

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from src import alert_delivery as alerts
from src import db

AT = datetime(2026, 12, 15, tzinfo=timezone.utc)
DESTINATION = "https://synthetic-receiver.example.test/alerts/receipt"
SOURCE = "backup-rehearsal"


def database_urls(environ, restored):
    if environ.get("FLOWOPS_DISPOSABLE_ALERT_REHEARSAL") != "1" or environ.get("FLOWOPS_ENVIRONMENT") != "development":
        raise ValueError("Alert rehearsal requires explicit disposable development opt-in.")
    url = make_url(environ["FLOWOPS_DATABASE_URL"])
    if (
        url.drivername != "postgresql+psycopg" or not re.fullmatch(r"flowops-rehearsal-pg-[0-9]+", url.host or "")
        or url.database != "flowops_alert_sender" or url.query
    ):
        raise ValueError("Expected the dedicated disposable alert rehearsal server and sender database.")
    suffix = "_restored" if restored else ""
    return url.set(database="flowops_alert_sender" + suffix), url.set(database="flowops_alert_receiver" + suffix)


def fixture_event():
    event = alerts.normalized_event({
        "source": SOURCE, "fingerprint": "0123456789abcdef", "alertname": "FlowOpsSyntheticRestore",
        "severity": "warning", "status": "firing", "starts_at": "2026-12-15T00:00:00Z", "ends_at": None,
    })
    payload = alerts.canonical(event)
    return alerts.digest(payload), payload


def initialize(engine):
    with engine.connect() as connection:
        if inspect(connection).get_table_names():
            raise ValueError("Alert rehearsal source must be empty.")
        connection.rollback()
        config = Config("alembic.ini")
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        connection.commit()


def seed(sender, receiver):
    initialize(sender)
    initialize(receiver)
    event_id, payload = fixture_event()
    with Session(sender) as session:
        if alerts.enqueue(session, {event_id: payload}, DESTINATION, AT) != 1:
            raise RuntimeError("Synthetic sender custody was not inserted.")
        session.commit()
        claimed = alerts.claim(session, AT)
        if claimed is None or claimed.event_id != event_id or claimed.attempts != 1:
            raise RuntimeError("Synthetic sender did not claim the original event.")
    with Session(receiver) as session:
        acknowledgment = alerts.receipt(session, {"event_id": event_id, "event": json.loads(payload)}, AT)
        if acknowledgment != {"event_id": event_id, "status": "accepted"}:
            raise RuntimeError("Synthetic receiver did not accept original custody.")
        session.commit()
    # Deliberately abandon the sender lease after the receiver commits.


def reconcile(sender, receiver):
    event_id, payload = fixture_event()
    later = AT + timedelta(seconds=alerts.LEASE_SECONDS + 1)
    with Session(sender) as session:
        row = session.execute(select(db.AlertDeliveryRecord)).scalar_one()
        if row.event_id != event_id or row.payload_json != payload or row.attempts != 1 or row.status != "pending":
            raise RuntimeError("Restored sender custody differs.")
        original_owner = row.owner_token
        if not original_owner or alerts.claim(session, AT) is not None:
            raise RuntimeError("Restored sender did not preserve active lease.")
        claimed = alerts.claim(session, later)
        if claimed is None or claimed.event_id != event_id or claimed.attempts != 2 or claimed.owner == original_owner:
            raise RuntimeError("Restored sender could not take over expired ownership.")
        session.rollback()
    with Session(receiver) as session:
        row = session.execute(select(db.AlertReceiptRecord)).scalar_one()
        if row.event_id != event_id or row.payload_json != payload:
            raise RuntimeError("Restored receiver custody differs.")
        acknowledgment = alerts.receipt(session, {"event_id": event_id, "event": json.loads(payload)}, later)
        if acknowledgment != {"event_id": event_id, "status": "replayed"}:
            raise RuntimeError("Restored receiver created duplicate custody.")
        session.commit()
    with Session(sender) as session:
        if alerts.finish(session, claimed, alerts.Outcome(True, "acknowledged"), later) != "delivered":
            raise RuntimeError("Restored sender could not reconcile the original receipt.")
        row = session.execute(select(db.AlertDeliveryRecord)).scalar_one()
        if row.status != "delivered" or row.attempts != 2:
            raise RuntimeError("Unexpected final sender custody.")
    print("ALERT_CUSTODY_RESTORE: PASS")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["seed", "reconcile"])
    args = parser.parse_args()
    urls = database_urls(os.environ, args.mode == "reconcile")
    sender, receiver = (create_engine(url) for url in urls)
    try:
        if args.mode == "seed":
            seed(sender, receiver)
        else:
            reconcile(sender, receiver)
    finally:
        sender.dispose()
        receiver.dispose()


if __name__ == "__main__":
    main()
