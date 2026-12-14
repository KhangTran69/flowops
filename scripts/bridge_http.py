"""Private authenticated HTTP adapter for platform-managed bridge clients.

Run only behind an authorized TLS gateway; no default service or credentials.
The inbound credential never travels to FlowOps and the caller cannot select
the destination, tenant or signing credential.
"""

import os
import secrets

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from scripts import bridge_trigger as bridge


def create_app(environ=None, *, transport=None):
    config = os.environ if environ is None else environ
    endpoint, signing_secret = bridge.configuration(config)
    ingress_token = config.get("FLOWOPS_BRIDGE_INGRESS_TOKEN", "")
    if (
        len(ingress_token) < 32 or not ingress_token.isascii()
        or any(char.isspace() for char in ingress_token)
        or secrets.compare_digest(ingress_token.encode(), signing_secret.encode())
    ):
        raise bridge.BridgeError("Configure a distinct managed ingress credential.")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def reply(status, payload):
        return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})

    def deliver(event):
        with httpx.Client(timeout=15, follow_redirects=False, trust_env=False, transport=transport) as client:
            return bridge.submit(client, endpoint, signing_secret, event)

    @app.post("/bridge/hr")
    async def receive(request: Request):
        credentials = request.headers.getlist("authorization")
        if len(credentials) != 1 or not secrets.compare_digest(
            credentials[0].encode(), ("Bearer " + ingress_token).encode()
        ):
            return reply(401, {"error": "Authentication required."})
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            return reply(415, {"error": "Expected application/json."})
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > bridge.MAX_BODY:
                return reply(413, {"error": "Event exceeds bridge size limit."})
            raw.extend(chunk)
        try:
            event = bridge.strict_json_loads(raw)
            bridge.encode_event(event)
        except (ValueError, UnicodeError, RecursionError):
            return reply(422, {"error": "Invalid HR event."})
        try:
            receipt = await run_in_threadpool(deliver, event)
        except bridge.BridgeError as error:
            if error.retryable:
                return reply(503, {"error": "Delivery uncertain.", "reconciliation_required": True})
            return reply(409, {"error": "Delivery rejected.", "reconciliation_required": True})
        return reply(200, receipt)

    return app
