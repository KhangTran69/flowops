"""Offline checks for native platform authoring artifacts; no workspace calls."""

import json
from pathlib import Path

import pytest
from jinja2 import Environment, StrictUndefined

FLOWS = Path(__file__).resolve().parents[1] / "flows"


def load(path):
    return json.loads((FLOWS / path).read_text())


def test_power_automate_definition_uses_shared_input_and_managed_http_action():
    definition = load("power-automate/signed-hr-trigger.definition.json")
    assert definition["triggers"]["Receive_HR"]["inputs"]["schema"] == load("signed-hr-event.schema.json")
    assert definition["parameters"]["BridgeIngress"]["type"] == "SecureString"
    action = definition["actions"]["Submit"]
    assert action["inputs"]["uri"] == "@parameters('BridgeUri')"
    assert action["inputs"]["body"] == "@triggerBody()"
    assert action["inputs"]["retryPolicy"] == {"type": "none"}
    assert action["operationOptions"] == "DisableAsyncPattern"
    assert action["runtimeConfiguration"]["secureData"]["properties"] == ["inputs", "outputs"]
    branches = definition["actions"]["Check_HTTP"]
    assert branches["actions"]["Invalid_receipt"]["inputs"]["statusCode"] == 503
    assert branches["actions"]["Validate_receipt"]["actions"]["Accepted"]["inputs"]["statusCode"] == 202


@pytest.mark.parametrize(("result", "expected"), [
    ({"status_code": 200, "data": {"status": "queued", "delivery_id": 7}}, True),
    ({"status_code": 200, "data": {"status": "replayed", "delivery_id": 7, "delivery_status": "succeeded"}}, True),
    ({"status_code": 200, "data": {"status": "replayed", "delivery_id": 7, "delivery_status": "failed"}}, False),
    ({"status_code": 200, "data": {"status": "replayed", "delivery_id": 7}}, False),
    ({"status_code": 200, "data": {"status": "queued", "delivery_id": True}}, False),
    ({"status_code": 200, "data": {"status": "queued", "delivery_id": 0}}, False),
    ({"status_code": 200, "data": {"status": "queued", "delivery_id": "7"}}, False),
    ({"status_code": 200, "data": "unexpected"}, False),
    ({"status_code": 409, "data": {"status": "queued", "delivery_id": 7}}, False),
    ({"status_code": 503}, False),
    ({}, False),
    (None, False),
])
def test_rewst_receipt_transition_fails_closed(result, expected):
    config = load("rewst/signed-hr-trigger.builder.json")
    assert config["nativeExportRequired"] is True
    assert config["task"]["fields"]["Allow Redirects"] is False
    assert config["task"]["automaticRetry"] is False
    template = Environment(undefined=StrictUndefined).from_string(
        (FLOWS / "rewst" / config["transitions"][0]["customConditionFile"]).read_text()
    )
    assert template.render(RESULT=result).strip() == str(expected)
