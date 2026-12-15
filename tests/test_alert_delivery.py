"""Offline alert custody and real PostgreSQL concurrency tests."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from scripts import alert_gateway
from src import alert_delivery as alerts
from src import api, db, lease_clock

AT = datetime(2026, 12, 15, tzinfo=timezone.utc)
DESTINATION = "https://receiver.example.test/alerts/receipt"
INGRESS = "synthetic-ingress-" + "i" * 32
EGRESS = "synthetic-egress-" + "e" * 32
CONFIG = {
    "FLOWOPS_ALERT_MODE": "relay", "FLOWOPS_ALERT_SOURCE": "isolated-demo",
    "FLOWOPS_ALERT_INGRESS_TOKEN": INGRESS, "FLOWOPS_ALERT_EGRESS_TOKEN": EGRESS,
    "FLOWOPS_ALERT_RECEIVER_URL": DESTINATION,
}
RECEIVER = {"FLOWOPS_ALERT_MODE": "receiver", "FLOWOPS_ALERT_RECEIPT_TOKEN": EGRESS}


@pytest.fixture(params=["sqlite", "postgres"])
def database(request, tmp_path):
    if request.param == "postgres":
        url = os.environ.get("FLOWOPS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("Disposable PostgreSQL test database not configured")
    else:
        url = f"sqlite:///{tmp_path}/alerts.db"
    db.use_database(url)
    db.Base.metadata.drop_all(bind=db.engine)
    db.Base.metadata.create_all(bind=db.engine)
    try:
        yield request.param
    finally:
        db.Base.metadata.drop_all(bind=db.engine)


def batch(*, status="firing", fingerprint="0123456789abcdef"):
    return {"version": "4", "truncatedAlerts": 0, "alerts": [{
        "status": status, "fingerprint": fingerprint,
        "startsAt": "2026-12-15T00:00:00Z", "endsAt": "2026-12-15T00:10:00Z",
        "labels": {"alertname": "FlowOpsTest", "severity": "warning", "tenant": "never-forward"},
        "annotations": {"summary": "never-forward"},
    }]}


def headers(credential):
    return {"Authorization": "Bearer " + credential}


def seed():
    with db.SessionLocal() as session:
        events = alerts.normalize_batch(batch(), CONFIG["FLOWOPS_ALERT_SOURCE"])
        assert alerts.enqueue(session, events, DESTINATION, AT) == 1
        session.commit()
        return next(iter(events))


def claim(at=AT):
    with db.SessionLocal() as session:
        return alerts.claim(session, at)


def finish(claimed, outcome, at=AT):
    with db.SessionLocal() as session:
        return alerts.finish(session, claimed, outcome, at)


def state(event_id):
    with db.SessionLocal() as session:
        return session.execute(select(db.AlertDeliveryRecord).where(
            db.AlertDeliveryRecord.event_id == event_id)).scalar_one()


@pytest.mark.parametrize("change", [
    {"FLOWOPS_ALERT_MODE": "unknown"},
    {"FLOWOPS_ALERT_INGRESS_TOKEN": "short"},
    {"FLOWOPS_ALERT_INGRESS_TOKEN": EGRESS},
    {"FLOWOPS_ALERT_SOURCE": "invalid source"},
    {"FLOWOPS_ALERT_RECEIVER_URL": "http://receiver.example.test/alerts/receipt"},
    {"FLOWOPS_ALERT_RECEIVER_URL": "https://user:pass@receiver.example.test/alerts/receipt"},
    {"FLOWOPS_ALERT_RECEIVER_URL": DESTINATION + "?token=private"},
    {"FLOWOPS_ALERT_RECEIVER_URL": "https://receiver.example.test:8443/alerts/receipt"},
])
def test_configuration_fails_closed(change):
    with pytest.raises(ValueError):
        alert_gateway.create_app({**CONFIG, **change})


@pytest.mark.parametrize("change", [
    {"version": "3"}, {"truncatedAlerts": 1}, {"truncatedAlerts": False}, {"alerts": []},
    {"alerts": [None]}, {"alerts": [{}]},
])
def test_invalid_alert_batches(change):
    with pytest.raises(ValueError):
        alerts.normalize_batch({**batch(), **change}, "isolated-demo")


def test_repeated_firing_and_resolution_are_distinct_and_redacted():
    body = batch()
    first = alerts.normalize_batch(body, "isolated-demo")
    body["alerts"][0]["endsAt"] = "2026-12-15T00:20:00Z"
    assert alerts.normalize_batch(body, "isolated-demo") == first
    second = alerts.normalize_batch(batch(status="resolved"), "isolated-demo")
    assert first.keys().isdisjoint(second)
    assert "never-forward" not in next(iter(first.values()))
    assert alerts.normalize_batch(batch(), "other-source").keys().isdisjoint(first)
    body["alerts"][0]["startsAt"] = "2026-12-15T08:00:00.000000000+08:00"
    assert alerts.normalize_batch(body, "isolated-demo") == first
    body["alerts"][0]["startsAt"] = "2026-12-15T00:00:00.000000001Z"
    assert alerts.normalize_batch(body, "isolated-demo").keys().isdisjoint(first)


def test_authenticated_intake_and_receipt_replay(database):
    with TestClient(alert_gateway.create_app(CONFIG)) as relay, TestClient(alert_gateway.create_app(RECEIVER)) as receiver:
        assert relay.post("/alerts/intake", json=batch()).status_code == 401
        assert relay.post("/alerts/intake", json=batch(), headers=headers(EGRESS)).status_code == 401
        assert relay.post("/alerts/intake", json=batch(), headers=list(headers(INGRESS).items()) * 2).status_code == 401
        assert relay.post("/alerts/intake", content=b"x", headers=headers(INGRESS)).status_code == 415
        assert relay.post("/alerts/intake", content=b"x" * (alerts.MAX_BODY + 1),
                          headers={**headers(INGRESS), "Content-Type": "application/json"}).status_code == 413
        assert relay.post("/alerts/intake", json={**batch(), "truncatedAlerts": 1}, headers=headers(INGRESS)).status_code == 422
        first = relay.post("/alerts/intake", json=batch(), headers=headers(INGRESS))
        assert first.status_code == 202 and first.json() == {"accepted": 1, "new": 1}
        assert relay.post("/alerts/intake", json=batch(), headers=headers(INGRESS)).json()["new"] == 0
        event_id, payload = next(iter(alerts.normalize_batch(batch(), "isolated-demo").items()))
        envelope = {"event_id": event_id, "event": json.loads(payload)}
        assert receiver.post("/alerts/receipt", json=envelope, headers=headers(INGRESS)).status_code == 401
        assert receiver.post("/alerts/receipt", json={**envelope, "event_id": "bad"}, headers=headers(EGRESS)).status_code == 422
        assert receiver.post("/alerts/receipt", json=envelope, headers=headers(EGRESS)).json()["status"] == "accepted"
        replay = receiver.post("/alerts/receipt", json=envelope, headers=headers(EGRESS))
        assert replay.json() == {"event_id": event_id, "status": "replayed"}
        assert replay.headers["Cache-Control"] == "no-store"
        assert receiver.post("/alerts/intake", json=batch(), headers=headers(EGRESS)).status_code == 404
    with db.SessionLocal() as session:
        assert session.query(db.AlertDeliveryRecord).count() == session.query(db.AlertReceiptRecord).count() == 1


def test_lost_acknowledgment_replays_same_committed_receipt(database):
    event_id = seed()
    with TestClient(alert_gateway.create_app(RECEIVER)) as receiver:
        first = claim()
        assert first is not None

        def lost(request):
            assert request.headers["Authorization"] == "Bearer " + EGRESS
            response = receiver.post("/alerts/receipt", content=request.content,
                                     headers={**headers(EGRESS), "Content-Type": "application/json"})
            assert response.status_code == 200 and response.json()["status"] == "accepted"
            raise httpx.ReadTimeout("private detail", request=request)

        with httpx.Client(transport=httpx.MockTransport(lost)) as client:
            outcome = alerts.send(client, first, DESTINATION, EGRESS)
        assert not outcome.accepted and outcome.reason == "uncertain_acknowledgment"
        # Worker dies before finalizing. Expired lease is taken over.
        later = AT + timedelta(seconds=alerts.LEASE_SECONDS + 1)
        replacement = claim(later)
        assert replacement is not None and replacement.attempts == 2 and replacement.owner != first.owner
        assert finish(first, alerts.Outcome(True, "acknowledged"), later) is None

        def replay(request):
            response = receiver.post("/alerts/receipt", content=request.content,
                                     headers={**headers(EGRESS), "Content-Type": "application/json"})
            assert response.json()["status"] == "replayed"
            return httpx.Response(response.status_code, json=response.json())

        with httpx.Client(transport=httpx.MockTransport(replay)) as client:
            outcome = alerts.send(client, replacement, DESTINATION, EGRESS)
        assert finish(replacement, outcome, later) == "delivered"
    assert state(event_id).attempts == 2
    with db.SessionLocal() as session:
        assert session.query(db.AlertReceiptRecord).count() == 1


@pytest.mark.parametrize("status,body,permanent", [
    (302, {}, True), (401, {}, True), (429, {}, False), (503, {}, False),
    (200, {"event_id": "wrong", "status": "accepted"}, False),
    (200, {"event_id": "wrong", "status": "unknown"}, False),
])
def test_rejected_or_uncertain_acknowledgments(database, status, body, permanent):
    event_id = seed()
    claimed = claim()
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body))) as client:
        result = alerts.send(client, claimed, DESTINATION, EGRESS)
    assert not result.accepted and result.permanent is permanent
    assert finish(claimed, result) == ("escalated" if permanent else "pending")
    assert state(event_id).last_error == result.reason


def test_destination_change_and_corrupt_payload_do_not_send(database):
    seed()
    claimed = claim()
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("Unexpected HTTP request"))) as client:
        changed = alerts.send(client, claimed, "https://other.example.test/alerts/receipt", EGRESS)
        corrupted = alerts.send(client, replace(claimed, payload_json="{}"), DESTINATION, EGRESS)
    assert changed == alerts.Outcome(False, "destination_changed", True)
    assert corrupted == alerts.Outcome(False, "invalid_persisted_event", True)


def test_retry_budget_and_explicit_requeue(database):
    event_id = seed()
    at = AT
    for attempt in range(1, alerts.ATTEMPTS + 1):
        claimed = claim(at)
        assert claimed.attempts == attempt
        # Every attempt is abandoned, even before a response.
        at += timedelta(seconds=alerts.LEASE_SECONDS)
    assert claim(at) is None
    assert state(event_id).status == "escalated"
    with db.SessionLocal() as session:
        assert session.query(db.ExecutionLogRecord).filter_by(action="alert.delivery_escalated").count() == 1
        assert not alerts.requeue(session, event_id, "https://other.example.test/alerts/receipt", "operator", at)
        assert alerts.requeue(session, event_id, DESTINATION, "operator", at)
        assert not alerts.requeue(session, event_id, DESTINATION, "operator", at)
    last = claim(at)
    assert last.attempts == alerts.ATTEMPTS + 1
    assert finish(last, alerts.Outcome(False, "receiver_unavailable"), at) == "escalated"


def test_retry_delay_is_durable(database):
    event_id = seed()
    claimed = claim()
    assert finish(claimed, alerts.Outcome(False, "receiver_unavailable")) == "pending"
    assert claim(AT + timedelta(seconds=4)) is None
    second = claim(AT + timedelta(seconds=5))
    assert second.event_id == event_id and second.attempts == 2


def test_concurrent_postgres_claim_and_receipt(database):
    if database != "postgres":
        pytest.skip("PostgreSQL row ownership regression")
    event_id = seed()
    with ThreadPoolExecutor(max_workers=6) as pool:
        claimed = list(pool.map(lambda _: claim(), range(6)))
    assert sum(row is not None for row in claimed) == 1
    event = json.loads(state(event_id).payload_json)

    def accept(_):
        with db.SessionLocal() as session:
            result = alerts.receipt(session, {"event_id": event_id, "event": event}, AT)
            session.commit()
            return result["status"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        receipts = list(pool.map(accept, range(6)))
    assert sorted(receipts) == ["accepted"] + ["replayed"] * 5


def test_worker_sends_and_finalizes(database):
    with db.SessionLocal() as session:
        events = alerts.normalize_batch(batch(), CONFIG["FLOWOPS_ALERT_SOURCE"])
        event_id = next(iter(events))
        alerts.enqueue(session, events, DESTINATION, lease_clock.sample(session) - timedelta(seconds=1))
        session.commit()

    def accepted(request):
        body = json.loads(request.content)
        assert body["event_id"] == event_id
        return httpx.Response(200, json={"event_id": event_id, "status": "accepted"})

    assert alerts.run_once(DESTINATION, EGRESS, transport=httpx.MockTransport(accepted)) == "delivered"
    assert alerts.run_once(DESTINATION, EGRESS) is None
    assert state(event_id).status == "delivered"

def test_escalation_metric_clears_after_operator_reconciliation(database):
    event_id = seed()
    claimed = claim()
    assert finish(claimed, alerts.Outcome(False, "receiver_rejected", True)) == "escalated"
    with TestClient(api.app) as client:
        assert 'flowops_alert_deliveries{status="escalated"} 1\n' in client.get("/metrics").text
        with db.SessionLocal() as session:
            assert alerts.requeue(session, event_id, DESTINATION, "operator", AT)
        assert 'flowops_alert_deliveries{status="escalated"} 0\n' in client.get("/metrics").text


def test_oversized_and_duplicate_acknowledgments_fail_closed(database):
    seed()
    claimed = claim()
    for payload in (b"x" * (alerts.MAX_RECEIPT + 1), b'{"status":"accepted","status":"replayed"}', b'{"value":1e999}'):
        with httpx.Client(transport=httpx.MockTransport(lambda _, raw=payload: httpx.Response(200, content=raw))) as client:
            assert not alerts.send(client, claimed, DESTINATION, EGRESS).accepted


def test_atomic_batch_rejects_bad_alert_without_partial_custody(database):
    body = batch()
    body["alerts"].append({**body["alerts"][0], "fingerprint": "invalid"})
    with TestClient(alert_gateway.create_app(CONFIG)) as relay:
        assert relay.post("/alerts/intake", json=body, headers=headers(INGRESS)).status_code == 422
    with db.SessionLocal() as session:
        assert session.query(db.AlertDeliveryRecord).count() == 0


def test_claim_never_returns_replacement_owner(database, monkeypatch):
    event_id = seed()
    later = AT + timedelta(seconds=alerts.LEASE_SECONDS + 1)
    with db.SessionLocal() as first, db.SessionLocal() as other:
        original = first.commit
        replacements = []

        def interleave():
            original()
            replacements.append(alerts.claim(other, later))

        monkeypatch.setattr(first, "commit", interleave)
        assert alerts.claim(first, AT) is None
        assert len(replacements) == 1 and replacements[0] is not None
    assert state(event_id).owner_token == replacements[0].owner
    assert state(event_id).attempts == 2
