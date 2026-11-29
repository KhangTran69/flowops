"""Tests for the remaining low-coverage seams: M365 simulation and ticket CLI.

``M365Simulator`` backs the onboarding ``m365_provision`` action and the
``/onboarding-requests/m365-status/{user_id}`` endpoint; ``ticket_processor``
is the v0.1 CLI. Both were exercised only indirectly (or not at all).
"""

from unittest.mock import Mock, patch

import pytest
import requests

from src import ticket_processor
from src.m365_simulator import M365Simulator

TICKET = {"userId": 7, "id": 9001, "title": "VPN outage - all users cannot work", "completed": False}


def test_m365_create_user_is_deterministic_per_mail():
    first = M365Simulator().create_user("Avery Santos", "Avery.Santos@Example.TEST", "Finance")
    second = M365Simulator().create_user("Avery Santos", "avery.santos@example.test", "Finance")
    assert first["id"] == second["id"]
    assert first["mail"] == "avery.santos@example.test"  # normalized to lower case
    # 8-4-4-4-12 GUID shape, purely for realism.
    parts = first["id"].split("-")
    assert [len(part) for part in parts] == [8, 4, 4, 4, 12]
    assert first["simulated"] is True
    assert first["account_enabled"] is True
    assert first["user_principal_name"] == "avery.santos@contoso.example"
    assert first["assigned_licenses"] == ["ENTERPRISEPREMIUM_SIMULATED"]


def test_m365_create_user_ids_differ_per_address():
    left = M365Simulator().create_user("A", "a@example.test", "IT")
    right = M365Simulator().create_user("B", "b@example.test", "IT")
    assert left["id"] != right["id"]


def test_m365_status_reports_success_and_echoes_the_id():
    status = M365Simulator().get_status("abc-123")
    assert status["id"] == "abc-123"
    assert status["provisioning_state"] == "success"
    assert status["simulated"] is True


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient

    from src import api

    db_path = tmp_path / "m365.db"
    from src import db as database

    database.use_database(f"sqlite:///{db_path}")
    return TestClient(api.app)


def test_m365_status_is_exposed_by_the_api(client):
    response = client.get("/onboarding-requests/m365-status/sim-user-1")
    assert response.status_code == 200
    assert response.json()["provisioning_state"] == "success"


def test_ticket_processor_main_success(tmp_path, capsys, monkeypatch):
    target = tmp_path / "ticket.json"
    # save_ticket's default argument binds the module constant at def time, so
    # patch the function the CLI actually calls.
    with patch("src.ticket_processor.fetch_ticket", return_value=dict(TICKET)), \
            patch("src.ticket_processor.save_ticket", return_value=target):
        assert ticket_processor.main() == 0
    out = capsys.readouterr().out
    assert "Ticket processed successfully." in out
    assert str(target) in out
    assert "9001" in out


def test_ticket_processor_main_reports_network_errors(capsys, monkeypatch):
    with patch(
        "src.ticket_processor.fetch_ticket",
        side_effect=requests.ConnectionError("refused"),
    ):
        assert ticket_processor.main() == 1
    assert "could not reach the sample API" in capsys.readouterr().err


def test_ticket_processor_main_reports_invalid_payloads(capsys):
    with patch(
        "src.ticket_processor.fetch_ticket",
        side_effect=ticket_processor.TicketValidationError("bad"),  # type: ignore[arg-type]
    ):
        assert ticket_processor.main() == 1
    assert "invalid ticket data" in capsys.readouterr().err


def test_ticket_processor_main_reports_write_errors(capsys, monkeypatch, tmp_path):
    with patch("src.ticket_processor.fetch_ticket", return_value=dict(TICKET)), \
            patch("src.ticket_processor.save_ticket", side_effect=OSError("disk full")):
        assert ticket_processor.main() == 1
    assert "could not save the ticket file" in capsys.readouterr().err


@pytest.mark.parametrize(
    "payload, message",
    [
        (["not", "a", "dict"], "Expected a JSON object"),
        ({"userId": 7, "id": 1, "title": "x"}, "Missing required field"),
        ({"userId": "7", "id": 1, "title": "x", "completed": False}, "must be of type int"),
        ({"userId": True, "id": 1, "title": "x", "completed": False}, "must be of type int"),
        ({"userId": 7, "id": 1, "title": "   ", "completed": False}, "non-empty"),
    ],
)
def test_ticket_validation_rejects_malformed_payloads(payload, message):
    with pytest.raises(ticket_processor.TicketValidationError, match=message):
        ticket_processor.validate_ticket(payload)


def test_normalized_ticket_validation_rejects_bad_shapes():
    with pytest.raises(ticket_processor.TicketValidationError):
        ticket_processor.validate_normalized_ticket("nope")
    with pytest.raises(ticket_processor.TicketValidationError, match="Ticket is missing field"):
        ticket_processor.validate_normalized_ticket({"ticket_id": "1"})
    with pytest.raises(ticket_processor.TicketValidationError):
        ticket_processor.validate_normalized_ticket({
            "ticket_id": 1, "requester_id": 7, "title": "x", "status": "open", "priority": "normal",
        })


def test_fetch_ticket_raises_for_http_errors():
    response = Mock()
    response.raise_for_status.side_effect = requests.HTTPError("500")
    with patch("src.ticket_processor.requests.get", return_value=response):
        with pytest.raises(requests.HTTPError):
            ticket_processor.fetch_ticket("https://api.example/ticket")
