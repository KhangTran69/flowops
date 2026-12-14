"""Tests for the server-rendered operator UI (Phase 1)."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from src import api, db, web

TICKET = {
    "userId": 7,
    "id": 42,
    "title": "Laptop will not start",
    "completed": False,
}

ONBOARDING = {
    "request_type": "onboarding",
    "employee_name": "Jane Doe",
    "employee_email": "jane@example.com",
    "department": "Sales",
    "requester_id": 3,
    "start_date": "2026-11-02",
}


@pytest.fixture
def client(tmp_path):
    db.use_database(f"sqlite:///{tmp_path}/web.db")
    return TestClient(api.app)


def test_landing_renders_design_and_live_counts(client):
    assert client.post("/tickets", json=TICKET).status_code == 201
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    page = response.text
    assert "FlowOps" in page
    assert "Open dashboard" in page
    assert "API healthy" in page
    assert "Quick start" in page
    assert "/static/css/app.css" in page
    assert "/ui/onboarding-requests" in page


def test_ticket_ui_sorts_non_numeric_ids_without_erroring(client):
    """Ticket ids are opaque strings; the UI must not 500 on them."""
    assert client.post("/tickets", json=TICKET).status_code == 201
    with db.SessionLocal() as session:
        session.add(db.TicketRecord(
            ticket_id="trig-demo-source-abcd1234", requester_id=7,
            title="Triggered ticket", status="open", priority="normal",
        ))
        session.commit()
    response = client.get("/ui/tickets")
    assert response.status_code == 200
    page = response.text
    assert "Laptop will not start" in page
    assert "Triggered ticket" in page
    assert page.index("Laptop will not start") < page.index("Triggered ticket")


def test_static_assets_are_served(client):
    css = client.get("/static/css/app.css")
    js = client.get("/static/js/app.js")
    assert css.status_code == 200
    assert js.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert "text/javascript" in js.headers["content-type"]


def test_knowledge_base_ui_renders_articles_instead_of_json(client):
    response = client.get("/ui/knowledge-base", params={"query": "kb-hardware"})
    assert response.status_code == 200
    assert "Knowledge base" in response.text
    assert "Triage laptop, monitor, and peripheral faults" in response.text
    assert "Recommended steps" in response.text
    assert "application/json" not in response.headers.get("content-type", "")


def test_dashboard_template_and_empty_states(client):
    page = client.get("/dashboard").text
    assert "FlowOps monitoring dashboard" in page
    assert "No workflow runs yet." in page
    assert "No pending deliveries." in page
    assert "No dead letters." in page
    assert "auto-refresh" in page


def test_dashboard_shows_filtered_runs(client):
    client.post("/tickets", json=TICKET)
    success = client.get("/dashboard", params={"status": "success"})
    failure = client.get("/dashboard", params={"status": "failure"})
    assert "ticket.created" in success.text
    assert "No workflow runs yet." in failure.text


def test_onboarding_list_and_detail_pages(client):
    created = client.post("/onboarding-requests", json=ONBOARDING)
    assert created.status_code == 201
    request_id = created.json()["id"]

    listing = client.get("/ui/onboarding-requests")
    assert listing.status_code == 200
    assert "Jane Doe" in listing.text
    assert f"/ui/onboarding-requests/{request_id}" in listing.text

    detail = client.get(f"/ui/onboarding-requests/{request_id}")
    assert detail.status_code == 200
    assert "Jane Doe" in detail.text
    assert "Checklist" in detail.text
    assert f"/onboarding-requests/{request_id}/items/" in detail.text


def test_onboarding_detail_escapes_untrusted_data(client):
    created = client.post(
        "/onboarding-requests",
        json={**ONBOARDING, "employee_name": "<script>alert(1)</script>"},
    )
    request_id = created.json()["id"]
    page = client.get(f"/ui/onboarding-requests/{request_id}").text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<script>alert(1)</script>" not in page


def test_onboarding_missing_request_renders_404_page(client):
    response = client.get("/ui/onboarding-requests/999")
    assert response.status_code == 404
    assert "Page not found" in response.text


def test_notifications_page_lists_pending_and_dead_letters(client):
    client.post("/tickets", json=TICKET)
    session = db.SessionLocal()
    try:
        session.add(
            db.NotificationOutboxRecord(
                url="https://hooks.example/dead",
                payload_json='{"event":"ticket.created"}',
                ticket_id="42",
                status="failed",
                attempts=5,
                last_error="boom",
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )
        )
        session.commit()
    finally:
        session.close()

    page = client.get("/ui/notifications").text
    assert "Notification outbox" in page
    assert "Dead letters (1)" in page
    assert "hooks.example/dead" in page
    assert "/requeue" in page


def test_unknown_ui_path_renders_friendly_404(client):
    response = client.get("/ui/does-not-exist")
    assert response.status_code == 404
    assert "Page not found" in response.text


def test_jobs_page_renders(client):
    response = client.get("/ui/workflow-jobs")
    assert response.status_code == 200
    assert "Workflow jobs" in response.text


def test_audit_page_renders_actor_rows(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_DEV_BEARER_TOKEN", "dev-secret")
    monkeypatch.setenv("FLOWOPS_DEV_TENANT_KEY", "tenant-a")
    payload = {"userId": 7, "id": 42, "title": "Laptop will not start", "completed": False}
    assert client.post(
        "/tickets", json=payload, headers={"Authorization": "Bearer dev-secret"}
    ).status_code == 201
    page = client.get(
        "/ui/audit", headers={"Authorization": "Bearer dev-secret"}
    ).text
    assert "Audit trail" in page
    assert "configured-bearer" in page
    assert "ticket.created" in page


def test_job_detail_page_renders(client):
    created = client.post("/onboarding-requests", json=ONBOARDING)
    request_id = created.json()["id"]
    item_id = next(
        item["id"] for item in created.json()["checklist"] if not item["requires_approval"]
    )
    job = client.post(
        f"/onboarding-requests/{request_id}/items/{item_id}/jobs"
    ).json()
    page = client.get(f"/ui/workflow-jobs/{job['id']}")
    assert page.status_code == 200
    assert "Job state" in page.text
    assert "What was requested" in page.text
    assert "Item Id" in page.text
    assert "View raw data" in page.text
    assert f"/workflow-jobs/{job['id']}/cancel" in page.text


def test_job_detail_missing_renders_404(client):
    response = client.get("/ui/workflow-jobs/999")
    assert response.status_code == 404
    assert "Page not found" in response.text


def test_offboarding_detail_uses_ledger_completion_endpoint(client):
    created = client.post(
        "/onboarding-requests",
        json={**ONBOARDING, "request_type": "offboarding"},
    )
    assert created.status_code == 201
    body = created.json()
    page = client.get(f"/ui/onboarding-requests/{body['id']}").text
    assert f"/offboarding-requests/{body['id']}/steps/recover_laptop/complete" in page
    assert f"/offboarding-requests/{body['id']}/steps/disable_user_account/complete" not in page


def test_dashboard_shows_offboarding_progress(client):
    created = client.post(
        "/onboarding-requests",
        json={**ONBOARDING, "request_type": "offboarding", "employee_name": "Leaving Person"},
    )
    assert created.status_code == 201
    page = client.get("/dashboard").text
    assert "Offboarding progress" in page
    assert "Leaving Person" in page


def test_legacy_ui_retirement_rehearsal(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_ENVIRONMENT", "development")
    for adapter in ("ACTION", "AI", "AUTOMATION"):
        monkeypatch.setenv(f"FLOWOPS_{adapter}_ADAPTER", "simulated")
    monkeypatch.setenv("FLOWOPS_LEGACY_UI_REHEARSAL", "1")
    monkeypatch.setenv("FLOWOPS_LEGACY_UI_CONSOLE_ORIGIN", "http://127.0.0.1:8787")
    for path in ("/ui", "/ui/tickets", "/ui/analytics", "/ui/onboarding-requests/1"):
        assert client.get(path).status_code == 404
    assert client.post("/tickets", json=TICKET).status_code == 201
    assert client.get("/tickets").status_code == 200
    for path in ("/", "/dashboard"):
        page = client.get(path)
        assert page.status_code == 200
        assert 'href="/ui/' not in page.text
        assert 'href="http://127.0.0.1:8787/requests"' in page.text
    assert client.get("/health").status_code == 200
    monkeypatch.delenv("FLOWOPS_LEGACY_UI_REHEARSAL")
    assert client.get("/ui/tickets").status_code == 200
    assert 'href="/ui/tickets"' in client.get("/").text


@pytest.mark.parametrize("origin", ["https://example.com", "http://localhost:8787/path", "http://user@localhost", "http://localhost:0"])
def test_retirement_rehearsal_rejects_external_or_invalid_origin(monkeypatch, origin):
    monkeypatch.setenv("FLOWOPS_LEGACY_UI_REHEARSAL", "1")
    monkeypatch.setenv("FLOWOPS_ENVIRONMENT", "development")
    monkeypatch.setenv("FLOWOPS_LEGACY_UI_CONSOLE_ORIGIN", origin)
    with pytest.raises(ValueError, match="loopback"):
        web.retirement_console_origin()


def test_retirement_rehearsal_refuses_production(monkeypatch):
    monkeypatch.setenv("FLOWOPS_LEGACY_UI_REHEARSAL", "1")
    monkeypatch.setenv("FLOWOPS_ENVIRONMENT", "production")
    with pytest.raises(ValueError, match="simulated development"):
        web.retirement_console_origin()


def test_workforce_retirement_requires_explicit_preview_and_can_roll_back(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_ENVIRONMENT", "development")
    for adapter in ("ACTION", "AI", "AUTOMATION"):
        monkeypatch.setenv(f"FLOWOPS_{adapter}_ADAPTER", "simulated")
    monkeypatch.setenv("FLOWOPS_LEGACY_UI_REHEARSAL", "1")
    monkeypatch.setenv("FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL", "1")
    with pytest.raises(ValueError, match="administrator preview"):
        web.workforce_retirement_console_origin()
    monkeypatch.setenv("FLOWOPS_COMMAND_CENTER_DEV", "true")
    monkeypatch.setenv("FLOWOPS_COMMAND_CENTER_WORKFORCE_DEV", "true")
    monkeypatch.setenv("DEV_USER_ROLE", "admin")
    monkeypatch.setenv("FLOWOPS_LEGACY_UI_CONSOLE_ORIGIN", "http://127.0.0.1:8787")
    db._ensure_tables()
    for path in ("/workforce/ui", "/workforce/ui/employees", "/workforce/ui/onboarding/1",
                 "/workforce/ui/tasks", "/workforce/ui/automation", "/workforce/ui/audit"):
        response = client.get(path)
        assert response.status_code == 404
        assert response.headers.get("X-Correlation-ID")
    assert client.get("/workforce/dashboard").status_code == 200
    assert 'href="http://127.0.0.1:8787/workforce"' in client.get("/").text
    monkeypatch.delenv("FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL")
    assert client.get("/workforce/ui").status_code == 200
    assert 'href="/workforce/ui"' in client.get("/").text
    assert client.get("/ui/tickets").status_code == 404


@pytest.mark.parametrize("key,value", [
    ("FLOWOPS_ENVIRONMENT", "production"),
    ("FLOWOPS_AUTOMATION_ADAPTER", "live"),
    ("DEV_USER_ROLE", "operator"),
    ("FLOWOPS_LEGACY_UI_REHEARSAL", "0"),
    ("FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL", "invalid"),
])
def test_workforce_retirement_rejects_incompatible_configuration(monkeypatch, key, value):
    for name, setting in {
        "FLOWOPS_ENVIRONMENT": "development",
        "FLOWOPS_ACTION_ADAPTER": "simulated",
        "FLOWOPS_AI_ADAPTER": "simulated",
        "FLOWOPS_AUTOMATION_ADAPTER": "simulated",
        "FLOWOPS_LEGACY_UI_REHEARSAL": "1",
        "FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL": "1",
        "FLOWOPS_COMMAND_CENTER_DEV": "true",
        "FLOWOPS_COMMAND_CENTER_WORKFORCE_DEV": "true",
        "DEV_USER_ROLE": "admin",
    }.items():
        monkeypatch.setenv(name, setting)
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        web.workforce_retirement_console_origin()
