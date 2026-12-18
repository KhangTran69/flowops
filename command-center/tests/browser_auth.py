"""Protected browser journey using synthetic signed sessions, never live credentials."""
import os
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_smoke import wait_ready


def seed_migration_requests():
    """Seed only the disposable, isolated protected-browser CI database."""
    expected = {
        "FLOWOPS_DATABASE_URL": "sqlite:///data/console-auth-browser.db",
        "FLOWOPS_ENVIRONMENT": "development",
        "FLOWOPS_AUTH_REQUIRED": "true",
        "FLOWOPS_UI_AUTH_REQUIRED": "true",
        "FLOWOPS_ACTION_ADAPTER": "simulated",
        "FLOWOPS_AI_ADAPTER": "simulated",
        "FLOWOPS_AUTOMATION_ADAPTER": "simulated",
        "FLOWOPS_API_URL": "http://127.0.0.1:8000",
        "FLOWOPS_DEV_TENANT_KEY": "browser-test",
    }
    assert all(os.environ.get(key) == value for key, value in expected.items())
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    # Initialize the API before importing its extracted onboarding service.
    import src.api  # noqa: F401
    from src import db, definitions
    from src.schemas import OnboardingRequestIn
    from src.services.onboarding import _create_onboarding_request

    with db.SessionLocal() as session:
        for key in ("browser-test", "browser-other"):
            if session.get(db.TenantRecord, key) is None:
                session.add(db.TenantRecord(key=key, name=key))
        session.flush()
        key = "protected-browser-migration"
        steps = [{"key": "manual_review", "step": "Review", "queue": "IT"}]
        definitions.create_definition(session, key=key, name="Protected migration",
                                      request_type="onboarding", steps=steps)
        definitions.publish_version(session, key, 1)
        definitions.create_version(session, key, [{**steps[0], "step": "Review updated"}])
        definitions.publish_version(session, key, 2)
        ids = []
        for tenant in ("browser-test", "browser-other"):
            request = _create_onboarding_request(OnboardingRequestIn(
                request_type="onboarding", employee_name="Synthetic employee",
                employee_email="synthetic@example.test", department="IT", requester_id=7,
                definition_key=key, definition_version=1, tenant_key=tenant,
            ), session, "synthetic-browser-fixture")
            ids.append(request.id)
        session.commit()
    return ids


def main():
    api = "http://127.0.0.1:8000"
    console = "http://127.0.0.1:8787"
    wait_ready(api + "/health")
    own_id, foreign_id = seed_migration_requests()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        page.goto(console + "/tickets")
        expect(page.get_by_role("heading", name="Console access unavailable")).to_be_visible()
        page.goto(api + "/login")
        page.get_by_label("Username").fill("ci-operator")
        page.get_by_label("Password").fill(os.environ["FLOWOPS_BROWSER_TEST_PASSWORD"])
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url("**/dashboard")
        page.goto(console + "/tickets")
        expect(page.get_by_role("button", name="New ticket")).to_be_visible()
        session = page.request.get(console + "/api/session")
        assert session.json()["email"] == "ci-operator"
        assert session.json()["role"] == "operator"
        page.get_by_role("button", name="New ticket").click()
        dialog = page.get_by_role("dialog", name="Create ticket")
        dialog.get_by_label("Title", exact=True).fill("Protected browser ticket")
        dialog.get_by_label("Description", exact=True).fill("Signed session and CSRF")
        dialog.get_by_label("Requester ID").fill("7")
        dialog.get_by_role("button", name="Create", exact=True).click()
        expect(dialog).not_to_be_visible(timeout=15000)
        expect(page.locator("table:visible tbody tr").filter(has_text="Protected browser ticket")).to_be_visible()
        # Backend enforces CSRF independently of the proxy.
        direct = page.request.post(api + "/tickets/manual", data={
            "title": "Unauthorized CSRF", "description": "must fail", "requester_id": 7,
        }, headers={"Idempotency-Key": "must-fail"})
        assert direct.status == 403
        forged = page.request.post(console + "/api/flowops", data={
            "method": "POST", "path": "/workflow-definitions", "body": {},
        }, headers={"X-FlowOps-Request": "1", "X-User-Role": "admin"})
        assert forged.status == 403
        for path in ("/triggers", "/event-sources", "/triggers/browser-smoke-trigger/deliveries", "/workflow-definitions"):
            denied = page.request.post(console + "/api/flowops", data={"method": "GET", "path": path},
                                       headers={"X-FlowOps-Request": "1", "X-User-Role": "admin"})
            # Upstream errors are returned in the proxy JSON envelope.
            denial = denied.json()
            assert denied.status in (200, 403), path
            assert denial["ok"] is False and denial["status"] == 403, path
            assert "data" not in denial, path
        for method, path in (("GET", "/workforce/employees"), ("POST", "/workforce/employees"),
                             ("PATCH", "/workforce/tasks/1"), ("POST", "/workforce/automation/events/test/retry-simulated")):
            denied = page.request.post(console + "/api/flowops", data={"method": method, "path": path, "body": {}},
                                       headers={"X-FlowOps-Request": "1", "X-User-Role": "admin"})
            assert denied.status in (400, 403)
        # Exercise migration under the protected proxy, not the development bypass.
        own_path = f"/onboarding-requests/{own_id}/definition"
        foreign_path = f"/onboarding-requests/{foreign_id}/definition"
        for dry_run in (True, False):
            body = {"version": 2, "dry_run": dry_run, "expected_from_version": 1}
            direct = page.request.post(api + own_path, data=body)
            assert direct.status == 403
            denied = page.request.post(console + "/api/flowops", data={
                "method": "POST", "path": foreign_path, "body": body,
            }, headers={"X-FlowOps-Request": "1", "X-User-Role": "admin"})
            denial = denied.json()
            assert denial["ok"] is False and denial["status"] == 404
            assert "data" not in denial
        page.goto(console + f"/requests/{own_id}")
        panel = page.get_by_role("region", name="Workflow definition migration")
        expect(panel.get_by_text("Pinned definition: protected-browser-migration · Version 1")).to_be_visible()
        panel.get_by_label("Target version").fill("2")
        panel.get_by_role("button", name="Preview migration").click()
        expect(panel.get_by_role("heading", name="Migration preview: v1 to v2")).to_be_focused()
        panel.get_by_role("button", name="Apply migration").click()
        page.get_by_role("dialog", name="Apply workflow migration?").get_by_role(
            "button", name="Apply migration").click()
        expect(panel.get_by_text("Pinned definition: protected-browser-migration · Version 2")).to_be_visible(timeout=15000)
        expect(panel.get_by_role("status")).to_have_text("Migration applied to version 2.")
        expect(panel.get_by_role("status")).to_be_focused()
        from src import db
        with db.SessionLocal() as session:
            assert session.get(db.OnboardingRequestRecord, foreign_id).definition_version == 1
            assert session.get(db.OnboardingRequestRecord, own_id).definition_version == 2
        print("PROTECTED_MIGRATION_TENANT_FENCE_OK", flush=True)
        page.goto(console + "/workforce")
        expect(page.get_by_role("heading", name="Workforce browser access unavailable")).to_be_visible()
        print("WORKFORCE_PROTECTED_OPERATOR_DENIED", flush=True)
        page.goto(console + "/triggers")
        expect(page.get_by_text("Global administrator access required.")).to_be_visible()
        page.goto(console + "/tickets")
        expect(page.get_by_role("button", name="New ticket")).to_be_visible()
        # Verify server-side revocation, even when a previously copied cookie is replayed.
        copied = context.cookies()
        identity = page.request.get(api + "/command-center/session").json()
        logged_out = page.request.post(api + "/logout", form={"csrf_token": identity["csrf_token"]}, max_redirects=0)
        assert logged_out.status == 303
        context.add_cookies(copied)
        assert page.request.get(console + "/api/session").status == 401
        page.get_by_label("Search").fill("trigger identity check")
        expect(page.get_by_role("heading", name="Console access unavailable")).to_be_visible(timeout=15000)
        browser.close()


if __name__ == "__main__":
    main()
