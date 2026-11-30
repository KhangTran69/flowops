"""Defensive decoding of durable workflow and delivery payloads."""

import json
import math
from typing import Any

# Bound traversal/serialization depth independently of Python's JSON recursion
# limit. Existing workflow and event envelopes are shallow JSON objects.
MAX_PAYLOAD_DEPTH = 128


def decode_object(raw: str | None) -> dict[str, Any] | None:
    """Reject malformed or non-JSON data before performing external effects."""
    try:
        payload = json.loads(raw) if raw is not None else None
    except (TypeError, ValueError, RecursionError):
        return None
    if not isinstance(payload, dict):
        return None
    pending: list[tuple[Any, int]] = [(payload, 0)]
    while pending:
        value, depth = pending.pop()
        if depth > MAX_PAYLOAD_DEPTH:
            return None
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, dict):
            pending.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value)
    return payload


def record_id(value: Any) -> int | None:
    """Accept positive database integer identifiers, including legacy strings."""
    if type(value) is int:
        identifier = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 10:
        identifier = int(value)
    else:
        return None
    return identifier if 0 < identifier <= 2_147_483_647 else None
