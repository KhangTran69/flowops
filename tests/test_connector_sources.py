"""Offline tests for the webhook source connectors' verification and parsing.

``SlackConnector.verify_webhook`` is the HMAC signature check that decides
whether a Slack delivery is trusted; neither it nor the Slack/Teams parsers
had any direct coverage. No network access: requests are plain stand-ins.
"""

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src import db
from src.services import connectors


def _request(headers):
    return SimpleNamespace(headers=headers)


def _signed(secret, body, timestamp=None):
    timestamp = str(int(time.time())) if timestamp is None else str(timestamp)
    base = b"v0:" + timestamp.encode() + b":" + body
    signature = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return {"x-slack-signature": signature, "x-slack-request-timestamp": timestamp}


BODY = b'{"type":"event_callback","event":{"ts":"1700000000.000100","text":"laptop broken"}}'


# --- Slack signature verification -------------------------------------------


def test_slack_rejects_a_connector_without_a_signing_secret():
    connector = connectors.SlackConnector()
    assert connector.verify_webhook(_request(_signed("anything", BODY)), BODY) is False


def test_slack_accepts_a_correctly_signed_delivery():
    connector = connectors.SlackConnector("s3cret")
    assert connector.verify_webhook(_request(_signed("s3cret", BODY)), BODY) is True


def test_slack_rejects_a_tampered_body():
    """A valid signature over different bytes must not verify."""
    connector = connectors.SlackConnector("s3cret")
    headers = _signed("s3cret", BODY)
    tampered = BODY.replace(b"broken", b"stolen!")
    assert connector.verify_webhook(_request(headers), tampered) is False


def test_slack_rejects_a_wrong_secret():
    connector = connectors.SlackConnector("s3cret")
    assert connector.verify_webhook(_request(_signed("other", BODY)), BODY) is False


def test_slack_rejects_missing_signature_or_timestamp():
    connector = connectors.SlackConnector("s3cret")
    headers = _signed("s3cret", BODY)
    assert connector.verify_webhook(
        _request({"x-slack-request-timestamp": headers["x-slack-request-timestamp"]}), BODY
    ) is False
    assert connector.verify_webhook(
        _request({"x-slack-signature": headers["x-slack-signature"]}), BODY
    ) is False


def test_slack_rejects_deliveries_outside_the_replay_window():
    """Replaying a signed delivery more than five minutes later must fail."""
    connector = connectors.SlackConnector("s3cret")
    stale = int(time.time()) - 301
    assert connector.verify_webhook(_request(_signed("s3cret", BODY, stale)), BODY) is False
    future = int(time.time()) + 301
    assert connector.verify_webhook(_request(_signed("s3cret", BODY, future)), BODY) is False


def test_slack_rejects_a_non_numeric_timestamp():
    connector = connectors.SlackConnector("s3cret")
    headers = _signed("s3cret", BODY, "not-a-number")
    assert connector.verify_webhook(_request(headers), BODY) is False


# --- Slack parsing -----------------------------------------------------------


def test_slack_parses_an_event_callback_envelope():
    events = connectors.SlackConnector().parse_webhook(json.loads(BODY))
    assert len(events) == 1
    event = events[0]
    assert event.source == "slack"
    assert event.event_type == "message_posted"
    assert event.external_id == "1700000000.000100"
    assert event.description == "laptop broken"
    assert event.title == "Slack #unknown"


def test_slack_parses_a_bare_event_body():
    events = connectors.SlackConnector().parse_webhook({"ts": "1", "text": "hi", "channel": "C1"})
    assert events[0].external_id == "1"
    assert events[0].payload == {"channel": "C1", "user": None, "team": None}
    assert events[0].title == "Slack #C1"


def test_slack_ignores_non_objects_and_url_verification_handshakes():
    parser = connectors.SlackConnector()
    assert parser.parse_webhook("nope") == []
    assert parser.parse_webhook({"type": "url_verification", "challenge": "x"}) == []
    assert parser.parse_webhook({"type": "event_callback", "event": "nope"}) == []
    assert parser.parse_webhook({"type": "event_callback", "event": {"type": "url_verification"}}) == []
    assert parser.parse_webhook({"type": "event_callback", "event": {"subtype": "bot_message"}}) == []


@pytest.mark.parametrize(
    "body, message",
    [
        ({"text": "no identity"}, "stable event identity"),
        ({"ts": "   ", "text": "x"}, "stable event identity"),
        ({"ts": "x" * 256, "text": "x"}, "stable event identity"),
        ({"ts": "1", "text": 42}, "text must be a string"),
    ],
)
def test_slack_rejects_deliveries_without_a_usable_identity(body, message):
    with pytest.raises(ValueError, match=message):
        connectors.SlackConnector().parse_webhook({"type": "event_callback", "event": body})


def test_slack_truncates_long_message_text():
    events = connectors.SlackConnector().parse_webhook({"ts": "1", "text": "x" * 5000})
    assert len(events[0].description) == 4000


# --- Teams parsing -----------------------------------------------------------


def test_teams_parses_a_card_and_truncates_title_and_text():
    events = connectors.MSTeamsConnector().parse_webhook({
        "id": "card-1", "title": "T" * 300, "text": "y" * 5000, "themeColor": "FF0000",
    })
    assert events[0].source == "msteams"
    assert events[0].external_id == "card-1"
    assert events[0].title.startswith("Teams: ") and len(events[0].title) == 200
    assert len(events[0].description) == 4000
    assert events[0].payload == {"summary": None, "themeColor": "FF0000"}


def test_teams_accepts_the_message_field_as_text():
    events = connectors.MSTeamsConnector().parse_webhook({"id": "card-2", "message": "hello"})
    assert events[0].description == "hello"
    assert events[0].title == "Teams: message"


def test_teams_ignores_non_objects():
    assert connectors.MSTeamsConnector().parse_webhook(["x"]) == []


@pytest.mark.parametrize(
    "payload",
    [
        {"text": "no id"},
        {"id": " ", "text": "x"},
        {"id": "i" * 256, "text": "x"},
        {"id": "ok", "text": 7},
    ],
)
def test_teams_rejects_cards_without_a_stable_id_and_text(payload):
    with pytest.raises(ValueError, match="stable ID and text"):
        connectors.MSTeamsConnector().parse_webhook(payload)


# --- Generic JSON connector --------------------------------------------------


def test_generic_accepts_envelope_list_and_single_object_shapes():
    parser = connectors.GenericJsonConnector()
    item = {"id": "e1", "type": "incidents.created", "title": "Disk full", "tenant": "acme",
            "payload": {"severity": 1}}
    for shape in ({"events": [item]}, [item], item):
        events = parser.parse_webhook(shape)
        assert [event.external_id for event in events] == ["e1"]
        assert events[0].tenant_key == "acme"
        assert events[0].payload == {"severity": 1}


def test_generic_defaults_and_truncation():
    events = connectors.GenericJsonConnector().parse_webhook({"id": "e2", "type": "t" * 100})
    assert events[0].source == "generic"
    assert events[0].event_type == "t" * 80
    assert events[0].tenant_key is None
    assert events[0].payload == {}


def test_generic_ignores_non_object_payloads():
    assert connectors.GenericJsonConnector().parse_webhook("nope") == []
    assert connectors.GenericJsonConnector().parse_webhook(7) == []


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"events": "nope"}, "must be a list"),
        ({"events": ["nope"]}, "must be an object"),
        ([{"id": " "}], "stable ID"),
        ([{"id": "ok", "payload": "nope"}], "payload must be an object"),
    ],
)
def test_generic_rejects_malformed_events(payload, message):
    with pytest.raises(ValueError, match=message):
        connectors.GenericJsonConnector().parse_webhook(payload)


# --- registry and poll-state helpers ----------------------------------------


def test_registry_exposes_every_source_connector():
    assert set(connectors.CONNECTOR_REGISTRY) == {"jira", "servicenow", "slack", "msteams", "generic"}
    for name, cls in connectors.CONNECTOR_REGISTRY.items():
        assert cls.name == name
    assert {name: cls.kind for name, cls in connectors.CONNECTOR_REGISTRY.items()} == {
        "jira": "polling", "servicenow": "polling",
        "slack": "webhook", "msteams": "webhook", "generic": "webhook",
    }


def _record(config=None, cursor=None):
    record = db.ConnectorRecord()
    record.config_json = config
    record.cursor_json = cursor
    return record


@pytest.mark.parametrize("cursor", [None, "not json", "[]", '"text"', "null"])
def test_poll_state_falls_back_to_defaults_on_unusable_cursors(cursor):
    assert connectors._poll_state(_record(cursor=cursor)) == {
        "failures": 0, "last_batch": 0, "cursor": None, "config_digest": None,
    }


def test_poll_state_clamps_negative_counts_and_ignores_non_string_cursors():
    state = connectors._poll_state(_record(cursor=json.dumps({
        "failures": -4, "last_batch": "12", "cursor": 42, "config_digest": "d1",
    })))
    assert state == {"failures": 0, "last_batch": 12, "cursor": None, "config_digest": "d1"}


@pytest.mark.parametrize(
    "config, expected",
    [
        (None, connectors.POLL_INTERVAL_SECONDS),
        ("not json", connectors.POLL_INTERVAL_SECONDS),
        ("{}", connectors.POLL_INTERVAL_SECONDS),
        (json.dumps({"poll_interval": "fast"}), connectors.POLL_INTERVAL_SECONDS),
        (json.dumps({"poll_interval": 90}), 90),
        # An operator cannot poll faster than the floor, however it is configured.
        (json.dumps({"poll_interval": "1"}), connectors.MIN_CONNECTOR_POLL_SECONDS),
    ],
)
def test_connector_base_interval_honours_config_and_the_floor(config, expected):
    assert connectors._connector_base_interval(_record(config=config)) == expected


def test_safe_int_and_as_utc_helpers():
    assert connectors._safe_int("7") == 7
    assert connectors._safe_int(None, default=3) == 3
    naive = datetime(2026, 11, 30, 12, 0, 0)
    assert connectors._as_utc(naive).tzinfo == timezone.utc
    aware = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    assert connectors._as_utc(aware) is aware
