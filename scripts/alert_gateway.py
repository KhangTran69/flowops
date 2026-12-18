"""Private, opt-in alert relay or receipt service. Never mount on the public API."""

import argparse
import hmac
import json
import logging
import os
import time
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from starlette.concurrency import run_in_threadpool

from src import alert_delivery as alerts
from src import db


def secret(environ, key):
    value = environ.get(key, "")
    if len(value) < 32 or not value.isascii() or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError("Configure a managed alert credential.")
    return value


@dataclass(frozen=True)
class RelayConfig:
    source: str
    ingress: str
    destination: str
    egress: str


def relay_config(environ):
    source = alerts.token(environ.get("FLOWOPS_ALERT_SOURCE"), alerts.NAME)
    ingress = secret(environ, "FLOWOPS_ALERT_INGRESS_TOKEN")
    egress = secret(environ, "FLOWOPS_ALERT_EGRESS_TOKEN")
    if hmac.compare_digest(ingress, egress):
        raise ValueError("Alert ingress and egress credentials must be distinct.")
    destination = alerts.destination_url(environ.get("FLOWOPS_ALERT_RECEIVER_URL", ""))
    return RelayConfig(source, ingress, destination, egress)


def create_app(environ=None):
    env = os.environ if environ is None else environ
    mode = env.get("FLOWOPS_ALERT_MODE")
    if mode == "relay":
        config = relay_config(env)
        credential = config.ingress
    elif mode == "receiver":
        credential = secret(env, "FLOWOPS_ALERT_RECEIPT_TOKEN")
    else:
        raise ValueError("Select the private alert relay or receiver mode.")
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def reply(status, body):
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    def persist(body):
        with db.SessionLocal() as session:
            if mode == "relay":
                events = alerts.normalize_batch(body, config.source)
                count = alerts.enqueue(session, events, config.destination)
                result = {"accepted": len(events), "new": count}
            else:
                result = alerts.receipt(session, body)
            session.commit()
            return result

    @app.post("/alerts/intake" if mode == "relay" else "/alerts/receipt")
    async def receive(request: Request):
        credentials = request.headers.getlist("authorization")
        if len(credentials) != 1 or not hmac.compare_digest(
            credentials[0].encode(), ("Bearer " + credential).encode(),
        ):
            return reply(401, {"error": "Authentication required."})
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return reply(415, {"error": "Expected application/json."})
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > alerts.MAX_BODY:
                return reply(413, {"error": "Alert batch exceeds size limit."})
            raw.extend(chunk)
        try:
            body = alerts.strict_json(raw)
            result = await run_in_threadpool(persist, body)
        except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError):
            return reply(422, {"error": "Invalid alert envelope."})
        except OperationalError:
            return reply(503, {"error": "Alert custody unavailable."})
        return reply(202 if mode == "relay" else 200, result)

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description="Private alert relay worker and reconciliation tools")
    parser.add_argument("command", choices=["worker", "list", "requeue"])
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--event-id")
    parser.add_argument("--actor")
    parser.add_argument("--reconciled", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "list":
        with db.SessionLocal() as session:
            rows = session.execute(select(db.AlertDeliveryRecord).where(
                db.AlertDeliveryRecord.status.in_(("pending", "escalated"))
            ).order_by(db.AlertDeliveryRecord.id).limit(100)).scalars()
            print(json.dumps([{"event_id": row.event_id, "status": row.status, "attempts": row.attempts,
                               "last_error": row.last_error} for row in rows]))
        return 0
    config = relay_config(os.environ)
    if args.command == "requeue":
        if not args.reconciled or not args.actor or not args.event_id:
            parser.error("Requeue requires a reconciled event ID and accountable operator.")
        alerts.token(args.actor, alerts.NAME)
        if not alerts.HEX.fullmatch(args.event_id) or len(args.event_id) != 64:
            parser.error("Invalid event ID.")
        with db.SessionLocal() as session:
            return 0 if alerts.requeue(session, args.event_id, config.destination, args.actor) else 2
    while True:
        try:
            state = alerts.run_once(config.destination, config.egress)
        except OperationalError:
            if args.once:
                raise
            logging.getLogger(__name__).warning("Alert custody database unavailable.")
            time.sleep(5)
            continue
        if state is not None:
            print(state, flush=True)
        if args.once:
            return 0
        time.sleep(2 if state is None else 0.1)


if __name__ == "__main__":
    raise SystemExit(main())
