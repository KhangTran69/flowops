import hashlib
import hmac
import io
import json
from types import SimpleNamespace

import httpx
import pytest

from scripts import bridge_trigger as bridge

EVENT = {"event_id": "hr-demo-001", "data": {"name": "Synthetic Hire", "email": "hire@example.test", "department": "IT"}}
URL = "https://flowops.example.test/webhooks/triggers/bridge-new-hire"


@pytest.mark.parametrize("value", [
    {},
    {**EVENT, "tenant": "other"},
    {**EVENT, "event_id": ""},
    {**EVENT, "event_id": "a" * 129},
    {**EVENT, "data": {**EVENT["data"], "email": "invalid"}},
    {**EVENT, "data": {**EVENT["data"], "department": " "}},
])
def test_bridge_rejects_invalid_inputs(value):
    with pytest.raises(bridge.BridgeError):
        bridge.encode_event(value)


@pytest.mark.parametrize("url", [
    "http://example.test/webhooks/triggers/bridge-new-hire",
    "https://user:password@example.test/webhooks/triggers/bridge-new-hire",
    "https://example.test/webhooks/triggers/bridge-new-hire?secret=x",
    "https://example.test/other",
])
def test_bridge_rejects_untrusted_endpoint_shapes(url):
    with pytest.raises(bridge.BridgeError):
        bridge.configuration({"FLOWOPS_BRIDGE_TRIGGER_URL": url, "FLOWOPS_BRIDGE_TRIGGER_SECRET": "synthetic"})


def test_bridge_config_requires_secret_and_explicit_loopback():
    with pytest.raises(bridge.BridgeError):
        bridge.configuration({"FLOWOPS_BRIDGE_TRIGGER_URL": URL})
    local = "http://127.0.0.1:8000/webhooks/triggers/demo"
    values = {"FLOWOPS_BRIDGE_TRIGGER_URL": local, "FLOWOPS_BRIDGE_TRIGGER_SECRET": "synthetic"}
    with pytest.raises(bridge.BridgeError):
        bridge.configuration(values)
    assert bridge.configuration({**values, "FLOWOPS_BRIDGE_ALLOW_LOCAL_HTTP": "1"}) == (local, "synthetic")


def test_bridge_signs_exact_bytes_and_keeps_event_identity():
    seen = []

    def handler(request):
        assert str(request.url) == URL
        stamp = request.headers["X-FlowOps-Timestamp"]
        expected = hmac.new(b"synthetic", stamp.encode() + b"." + request.content, hashlib.sha256).hexdigest()
        assert request.headers["X-FlowOps-Signature"] == "sha256=" + expected
        assert json.loads(request.content) == EVENT
        seen.append(stamp)
        return httpx.Response(200, json=(
            {"status": "queued", "delivery_id": 7} if len(seen) == 1
            else {"status": "replayed", "delivery_id": 7, "delivery_status": "succeeded"}
        ))

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        first = bridge.submit(client, URL, "synthetic", EVENT, timestamp=123)
        second = bridge.submit(client, URL, "synthetic", EVENT, timestamp=124)
    assert first["delivery_id"] == second["delivery_id"] == 7
    assert seen == ["123", "124"]


@pytest.mark.parametrize("status, body, retryable", [
    (401, {}, False), (302, {}, False), (429, {}, True), (503, {}, True),
    (200, {"status": "replayed", "delivery_id": 1, "delivery_status": "failed"}, False),
    (200, {"status": "queued", "delivery_id": True}, True),
])
def test_bridge_does_not_accept_failed_or_invalid_receipt(status, body, retryable):
    def handler(request):
        return httpx.Response(status, json=body, headers={"Location": "https://other.example.test/"})
    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        with pytest.raises(bridge.BridgeError) as caught:
            bridge.submit(client, URL, "synthetic", EVENT)
    assert caught.value.retryable is retryable


def test_bridge_transport_failure_is_uncertain_and_redacted():
    def handler(request):
        raise httpx.ReadTimeout("synthetic-private-detail", request=request)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(bridge.BridgeError) as caught:
            bridge.submit(client, URL, "synthetic", EVENT)
    assert caught.value.retryable and "synthetic-private-detail" not in str(caught.value)


@pytest.mark.parametrize("raw", [
    b'{"event_id":"hr-1","event_id":"hr-2","data":{"name":"Hire","email":"hire@example.test","department":"IT"}}',
    b'{"event_id":"hr-1","data":{"name":"Hire","email":"hire@example.test","department":"IT","department":"HR"}}',
    b'{"event_id":"hr-1","data":{"name":"\\ud800","email":"hire@example.test","department":"IT"}}',
])
def test_cli_rejects_ambiguous_or_unencodable_event_without_transport(raw, monkeypatch, capsys):
    monkeypatch.setenv("FLOWOPS_BRIDGE_TRIGGER_URL", URL)
    monkeypatch.setenv("FLOWOPS_BRIDGE_TRIGGER_SECRET", "synthetic")
    monkeypatch.setattr(bridge.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw)))

    def forbidden(*args, **kwargs):
        pytest.fail("Invalid input must never open the HTTP client")

    monkeypatch.setattr(bridge.httpx, "Client", forbidden)
    assert bridge.main() == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("raw", [
    b'{"status":"replayed","delivery_id":7,"delivery_status":[]}',
    b'{"status":"replayed","delivery_id":7,"delivery_status":{}}',
    b'{"status":"replayed","delivery_id":7,"delivery_status":"failed","delivery_status":"succeeded"}',
    b'{"status":"queued","delivery_id":7,"delivery_id":8}',
    b'{"status":"queued","delivery_id":7,"metadata":NaN}',
    b'{"status":"queued","delivery_id":7,"metadata":1e999}',
    b'{"status":"queued","delivery_id":7,"delivery_status":"failed"}',
])
def test_bridge_malformed_receipt_requires_reconciliation(raw):
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=raw))) as client:
        with pytest.raises(bridge.BridgeError) as caught:
            bridge.submit(client, URL, "synthetic", EVENT)
    assert caught.value.retryable
    assert "reconcile" in str(caught.value).lower()
