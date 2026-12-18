"""Offline HTTP boundary tests for the Power Automate/Rewst runner adapter."""

import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from scripts import bridge_http, bridge_trigger

INGRESS = "synthetic-ingress-" + "i" * 32
SIGNING = "synthetic-signing-" + "s" * 32
URL = "https://flowops.example.test/webhooks/triggers/bridge-new-hire"
EVENT = {"event_id": "hr-001", "data": {"name": "Test Hire", "email": "hire@example.test", "department": "IT"}}
CONFIG = {
    "FLOWOPS_BRIDGE_TRIGGER_URL": URL,
    "FLOWOPS_BRIDGE_TRIGGER_SECRET": SIGNING,
    "FLOWOPS_BRIDGE_INGRESS_TOKEN": INGRESS,
}
HEADERS = {"Authorization": "Bearer " + INGRESS}


@pytest.mark.parametrize("token", ["", "short", SIGNING, "a" * 32 + " "])
def test_adapter_requires_distinct_ingress_token(token):
    with pytest.raises(bridge_trigger.BridgeError):
        bridge_http.create_app({**CONFIG, "FLOWOPS_BRIDGE_INGRESS_TOKEN": token})


def test_adapter_authenticates_and_forwards_only_valid_signed_events():
    seen = []

    def upstream(request):
        assert str(request.url) == URL
        assert "authorization" not in request.headers
        stamp = request.headers["X-FlowOps-Timestamp"].encode()
        expected = hmac.new(SIGNING.encode(), stamp + b"." + request.content, hashlib.sha256).hexdigest()
        assert request.headers["X-FlowOps-Signature"] == "sha256=" + expected
        assert json.loads(request.content) == EVENT
        seen.append(request.content)
        return httpx.Response(200, json=(
            {"status": "queued", "delivery_id": 7} if len(seen) == 1
            else {"status": "replayed", "delivery_id": 7, "delivery_status": "succeeded"}
        ))

    with TestClient(bridge_http.create_app(CONFIG, transport=httpx.MockTransport(upstream))) as client:
        assert client.post("/bridge/hr", json=EVENT).status_code == 401
        assert client.post("/bridge/hr", json=EVENT, headers={"Authorization": "Bearer " + SIGNING}).status_code == 401
        assert client.post("/bridge/hr", json=EVENT, headers=list(HEADERS.items()) * 2).status_code == 401
        assert client.post("/bridge/hr", content="not json", headers=HEADERS).status_code == 415
        assert client.post("/bridge/hr", json={**EVENT, "tenant": "foreign"}, headers=HEADERS).status_code == 422
        assert client.post("/bridge/hr", content=b"x" * (bridge_trigger.MAX_BODY + 1),
                           headers={**HEADERS, "Content-Type": "application/json"}).status_code == 413
        assert not seen
        first = client.post("/bridge/hr", json=EVENT, headers=HEADERS)
        second = client.post("/bridge/hr", json=EVENT, headers=HEADERS)
        assert first.status_code == second.status_code == 200
        assert first.json()["delivery_id"] == second.json()["delivery_id"] == 7
        assert second.json()["status"] == "replayed"
        assert first.headers["Cache-Control"] == "no-store"
        assert len(seen) == 2 and seen[0] == seen[1]
        assert client.get("/docs").status_code == 404


@pytest.mark.parametrize("status, expected", [(401, 409), (302, 409), (429, 503), (503, 503), (200, 503)])
def test_adapter_does_not_report_uncertain_or_rejected_delivery_as_success(status, expected):
    def upstream(request):
        return httpx.Response(status, json={"private": SIGNING}, headers={"Location": "https://elsewhere.example.test/"})

    with TestClient(bridge_http.create_app(CONFIG, transport=httpx.MockTransport(upstream))) as client:
        result = client.post("/bridge/hr", json=EVENT, headers=HEADERS)
    assert result.status_code == expected
    assert result.json()["reconciliation_required"] is True
    assert SIGNING not in result.text and INGRESS not in result.text


def test_adapter_requires_reconciliation_for_transport_timeout():
    def upstream(request):
        raise httpx.ReadTimeout("private upstream detail", request=request)

    with TestClient(bridge_http.create_app(CONFIG, transport=httpx.MockTransport(upstream))) as client:
        result = client.post("/bridge/hr", json=EVENT, headers=HEADERS)
    assert result.status_code == 503
    assert result.json()["reconciliation_required"] is True
    assert "private upstream detail" not in result.text


@pytest.mark.parametrize("raw", [
    b'{"event_id":"hr-1","event_id":"hr-2","data":{"name":"Hire","email":"hire@example.test","department":"IT"}}',
    b'{"event_id":"hr-1","data":{"name":"Hire","email":"hire@example.test","department":"IT","department":"HR"}}',
    b'{"event_id":"hr-1","data":{"name":"\\ud800","email":"hire@example.test","department":"IT"}}',
])
def test_adapter_rejects_ambiguous_or_unencodable_event(raw):
    def upstream(request):
        pytest.fail("Invalid HR input must not reach FlowOps")

    with TestClient(bridge_http.create_app(CONFIG, transport=httpx.MockTransport(upstream))) as client:
        result = client.post("/bridge/hr", content=raw, headers={**HEADERS, "Content-Type": "application/json"})
    assert result.status_code == 422
    assert result.json() == {"error": "Invalid HR event."}


@pytest.mark.parametrize("raw", [
    b'{"status":"replayed","delivery_id":7,"delivery_status":[]}',
    b'{"status":"replayed","delivery_id":7,"delivery_status":"failed","delivery_status":"succeeded"}',
    b'{"status":"queued","delivery_id":7,"metadata":-1e999}',
    b'{"status":"queued","delivery_id":7,"delivery_status":"failed"}',
])
def test_adapter_malformed_receipt_returns_uncertain_without_leaking_payload(raw):
    def upstream(request):
        return httpx.Response(200, content=raw)

    with TestClient(bridge_http.create_app(CONFIG, transport=httpx.MockTransport(upstream))) as client:
        result = client.post("/bridge/hr", json=EVENT, headers=HEADERS)
    assert result.status_code == 503
    assert result.json() == {"error": "Delivery uncertain.", "reconciliation_required": True}
