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
    configuration = definition["actions"]["Check_configuration"]
    assert definition["parameters"]["BridgeHost"]["type"] == "String"
    assert configuration["else"]["actions"]["Invalid_configuration"]["inputs"]["statusCode"] == 503
    assert {"equals": ["@uriHost(parameters('BridgeUri'))", "@parameters('BridgeHost')"]} in configuration["expression"]["and"]
    assert {
        "equals": ["@parameters('BridgeUri')", "@concat('https://', parameters('BridgeHost'), '/bridge/hr')"]
    } in configuration["expression"]["and"]
    assert {"greaterOrEquals": ["@length(trim(parameters('BridgeIngress')))", 32]} in configuration["expression"]["and"]
    action = configuration["actions"]["Submit"]
    assert action["inputs"]["uri"] == "@parameters('BridgeUri')"
    assert action["inputs"]["body"] == "@triggerBody()"
    assert action["inputs"]["retryPolicy"] == {"type": "none"}
    assert action["operationOptions"] == "DisableAsyncPattern"
    assert action["runtimeConfiguration"]["secureData"]["properties"] == ["inputs", "outputs"]
    branches = configuration["actions"]["Check_HTTP"]
    assert branches["actions"]["Invalid_receipt"]["inputs"]["statusCode"] == 503
    accepted = branches["actions"]["Validate_receipt"]["actions"]["Accepted"]["inputs"]
    assert accepted["statusCode"] == 202
    assert accepted["body"] == "@body('Parse_receipt')"
    assert branches["actions"]["Parse_receipt"]["inputs"]["schema"]["additionalProperties"] is False
    queued = branches["actions"]["Validate_receipt"]["expression"]["and"][1]["or"][0]["and"]
    assert {"equals": ["@contains(body('Parse_receipt'), 'delivery_status')", False]} in queued


@pytest.mark.parametrize(("body", "expected"), [
    ({"event_id": "hire-1", "data": {"name": "Test Hire", "email": "test@example.test", "department": "IT"}}, True),
    ({"event_id": "hire-1", "tenant_key": "other", "data": {}}, False),
    ({"event_id": "hire-1", "data": {"name": "Test Hire", "email": "test@example.test", "department": "IT", "role": "admin"}}, False),
    ({"event_id": True, "data": {"name": "Test Hire", "email": "test@example.test", "department": "IT"}}, False),
    ({"event_id": "hire / 1", "data": {"name": "Test Hire", "email": "test@example.test", "department": "IT"}}, False),
    ({"event_id": "hire.1:abc_2", "data": {"name": "Test Hire", "email": "test@example.test", "department": "IT"}}, True),
    ({"event_id": "hire-1", "data": {"name": " ", "email": "test@example.test", "department": "IT"}}, False),
    ({"event_id": "hire-1", "data": []}, False),
    (None, False),
])
def test_rewst_native_webhook_envelope_preserves_original_body(body, expected):
    config = load("rewst/signed-hr-trigger.builder.json")
    assert config["trigger"]["enabled"] is False
    assert config["trigger"]["parameters"]["Allowed methods"] == ["POST"]
    assert config["trigger"]["parameters"]["Wait for results"] is False
    assert config["trigger"]["parameters"]["Secret key"]
    assert config["task"]["fields"]["JSON"] == "{{ CTX.body }}"
    template = Environment(undefined=StrictUndefined).from_string(
        (FLOWS / "rewst" / config["preflight"]["customConditionFile"]).read_text()
    )
    assert template.render(CTX={"body": body}).strip() == str(expected)


@pytest.mark.parametrize(("result", "expected"), [
    ({"status_code": 200, "data": {"status": "queued", "delivery_id": 7}}, True),
    ({"status_code": 200, "data": {"status": "queued", "delivery_id": 7, "unexpected": "value"}}, False),
    ({"status_code": 200, "data": {"status": "replayed", "delivery_id": 7, "delivery_status": "succeeded", "unexpected": True}}, False),
    ({"status_code": 200, "data": {"status": "queued", "delivery_id": 7, "delivery_status": "failed"}}, False),
    ({"status_code": 200, "data": {"status": "queued", "delivery_id": 7, "delivery_status": None}}, False),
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
