"""Submit a signed HR trigger from a trusted bridge runner; never print secrets or payloads."""

import hashlib
import hmac
import json
import math
import os
import re
import sys
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

MAX_BODY = 32 * 1024
MAX_RESPONSE = 16 * 1024
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class BridgeError(ValueError):
    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


def strict_json_loads(raw: bytes | bytearray) -> Any:
    """Reject ambiguous object members and non-finite JSON numbers."""
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON member.")
            result[key] = value
        return result

    def reject_constant(_value):
        raise ValueError("Non-finite JSON constant.")

    def finite_float(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("Non-finite JSON number.")
        return parsed

    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant, parse_float=finite_float)


def encode_event(value: Any) -> bytes:
    if not isinstance(value, dict) or set(value) != {"event_id", "data"}:
        raise BridgeError("Expected event_id and data.")
    identity = value["event_id"]
    if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", identity):
        raise BridgeError("Invalid stable event ID.")
    data = value["data"]
    if not isinstance(data, dict) or set(data) != {"name", "email", "department"}:
        raise BridgeError("Expected name, email and department.")
    for key, limit in (("name", 200), ("email", 255), ("department", 120)):
        field = data[key]
        if not isinstance(field, str) or not field.strip() or len(field) > limit:
            raise BridgeError("Invalid HR event fields.")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+", data["email"]):
        raise BridgeError("Invalid HR event email.")
    try:
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeError:
        raise BridgeError("Invalid HR event fields.") from None
    if len(body) > MAX_BODY:
        raise BridgeError("Event exceeds bridge size limit.")
    return body


def configuration(environ):
    endpoint = environ.get("FLOWOPS_BRIDGE_TRIGGER_URL", "")
    secret = environ.get("FLOWOPS_BRIDGE_TRIGGER_SECRET", "")
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError:
        raise BridgeError("Invalid trigger endpoint.") from None
    loopback = (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
                and environ.get("FLOWOPS_BRIDGE_ALLOW_LOCAL_HTTP") == "1")
    if (
        not (parsed.scheme == "https" or loopback)
        or not parsed.hostname or parsed.username is not None or parsed.password is not None
        or parsed.query or parsed.fragment or port == 0
        or not re.fullmatch(r"/webhooks/triggers/[A-Za-z0-9._-]{1,80}", parsed.path)
    ):
        raise BridgeError("Expected a trusted HTTPS trigger URL (or explicit loopback demo URL).")
    if not secret:
        raise BridgeError("Trigger signing credential is not configured.")
    return endpoint, secret


def signed_headers(body: bytes, secret: str, timestamp: int) -> dict[str, str]:
    stamp = str(timestamp)
    signature = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return {"Content-Type": "application/json", "X-FlowOps-Timestamp": stamp,
            "X-FlowOps-Signature": "sha256=" + signature}


def parse_receipt(status_code: int, payload: Any) -> dict[str, Any]:
    if status_code != 200:
        raise BridgeError("FlowOps rejected delivery.", retryable=status_code in RETRYABLE_STATUS)
    if not isinstance(payload, dict) or type(payload.get("delivery_id")) is not int or payload["delivery_id"] < 1:
        raise BridgeError("Invalid receipt; reconcile before retry.", retryable=True)
    status = payload.get("status")
    if status == "queued" and "delivery_status" not in payload:
        return {"status": status, "delivery_id": payload["delivery_id"]}
    delivery_status = payload.get("delivery_status")
    if status == "replayed" and isinstance(delivery_status, str):
        if delivery_status in {"queued", "received", "succeeded"}:
            return {"status": status, "delivery_id": payload["delivery_id"], "delivery_status": delivery_status}
        if delivery_status in {"failed", "skipped"}:
            raise BridgeError("Existing delivery requires operator reconciliation.")
    raise BridgeError("Unknown receipt; reconcile before retry.", retryable=True)


def submit(client, endpoint: str, secret: str, value: Any, *, timestamp: int | None = None):
    body = encode_event(value)
    headers = signed_headers(body, secret, int(time.time()) if timestamp is None else timestamp)
    try:
        with client.stream("POST", endpoint, content=body, headers=headers, follow_redirects=False) as response:
            if response.status_code != 200:
                return parse_receipt(response.status_code, None)
            data = bytearray()
            for chunk in response.iter_bytes():
                if len(data) + len(chunk) > MAX_RESPONSE:
                    raise BridgeError("Receipt exceeds size limit; reconcile before retry.", retryable=True)
                data.extend(chunk)
            try:
                payload = strict_json_loads(data)
            except (ValueError, UnicodeError, RecursionError):
                raise BridgeError("Invalid receipt; reconcile before retry.", retryable=True) from None
            return parse_receipt(response.status_code, payload)
    except httpx.RequestError:
        raise BridgeError("Transport outcome uncertain; reconcile before retry.", retryable=True) from None


def main() -> int:
    try:
        endpoint, secret = configuration(os.environ)
        raw = sys.stdin.buffer.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise BridgeError("Event exceeds bridge size limit.")
        try:
            event = strict_json_loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise BridgeError("Expected a valid JSON HR event.") from None
        encode_event(event)
        with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
            receipt = submit(client, endpoint, secret, event)
        print(json.dumps(receipt))
        return 0
    except BridgeError as error:
        print(str(error), file=sys.stderr)
        return 75 if error.retryable else 2


if __name__ == "__main__":
    raise SystemExit(main())
