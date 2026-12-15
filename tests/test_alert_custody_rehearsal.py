"""Configuration guard and deterministic alert restoration fixture checks."""

import json

import pytest

from scripts import rehearse_alert_custody as rehearsal
from src import alert_delivery as alerts


def test_rehearsal_uses_separate_fixed_database_names():
    env = {
        "FLOWOPS_DISPOSABLE_ALERT_REHEARSAL": "1", "FLOWOPS_ENVIRONMENT": "development",
        "FLOWOPS_DATABASE_URL": "postgresql+psycopg://example@flowops-rehearsal-pg-123/flowops_alert_sender",
    }
    assert [url.database for url in rehearsal.database_urls(env, False)] == ["flowops_alert_sender", "flowops_alert_receiver"]
    assert [url.database for url in rehearsal.database_urls(env, True)] == [
        "flowops_alert_sender_restored", "flowops_alert_receiver_restored",
    ]
    for change in (
        {"FLOWOPS_DISPOSABLE_ALERT_REHEARSAL": "0"}, {"FLOWOPS_ENVIRONMENT": "production"},
        {"FLOWOPS_DATABASE_URL": "postgresql+psycopg://example@production/flowops_alert_sender"},
        {"FLOWOPS_DATABASE_URL": "postgresql+psycopg://example@flowops-rehearsal-pg-123/flowops"},
    ):
        with pytest.raises(ValueError):
            rehearsal.database_urls({**env, **change}, False)


def test_rehearsal_event_is_canonical_and_stable():
    event_id, payload = rehearsal.fixture_event()
    assert event_id == alerts.digest(payload)
    assert alerts.canonical(alerts.normalized_event(json.loads(payload))) == payload
