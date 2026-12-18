"""Capture a complete screenshot pack from an explicitly synthetic demo.

Local loopback capture remains available. Deployed capture requires a
maintainer-authorized synthetic environment, HTTPS, an expected revision and
tenant, and the React console. Browser credentials are never supplied to or
persisted by this script. Interactive sign-in uses the actual browser gateway.
"""

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

VIEWPORT = {"width": 1440, "height": 900}


def origin(value: str) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid demo origin.") from None
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parsed.hostname or parsed.username is not None or parsed.password is not None
        or parsed.path not in {"", "/"} or parsed.query or parsed.fragment or port == 0
        or any(char.isspace() for char in value)
        or not (parsed.scheme == "https" or (parsed.scheme == "http" and local))
    ):
        raise ValueError("Use an HTTPS origin or an explicit local loopback HTTP origin.")
    return f"{parsed.scheme}://{parsed.netloc}"


def settings(environ):
    app = origin(environ.get("FLOWOPS_DEMO_URL", "http://127.0.0.1:8000"))
    raw_console = environ.get("FLOWOPS_CONSOLE_URL", "")
    console = origin(raw_console) if raw_console else None
    deployed = any(urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"} for url in (app, console) if url)
    output = Path(environ.get("FLOWOPS_SCREENSHOT_DIR", "docs/assets"))
    revision = environ.get("FLOWOPS_SCREENSHOT_REVISION", "")
    tenant = environ.get("FLOWOPS_SCREENSHOT_EXPECTED_TENANT", "")
    if deployed:
        if environ.get("FLOWOPS_SCREENSHOT_AUTHORIZED_DEMO") != "1":
            raise ValueError("Deployed capture requires explicit authorization and synthetic-demo confirmation.")
        if not console or not all(url.startswith("https://") for url in (app, console)):
            raise ValueError("Deployed capture requires both HTTPS application and console origins.")
        if not re.fullmatch(r"[0-9a-f]{40}", revision) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", tenant):
            raise ValueError("Specify the expected full deployed revision and synthetic tenant key.")
        if environ.get("FLOWOPS_SCREENSHOT_ADMIN_AUTHORIZED") != "1" or environ.get("FLOWOPS_SCREENSHOT_INTERACTIVE") != "1":
            raise ValueError("Complete deployed pack requires separately authorized interactive administrator capture.")
        if not environ.get("FLOWOPS_SCREENSHOT_DIR") or output.resolve() == Path("docs/assets").resolve():
            raise ValueError("Use a separate evidence directory for deployed screenshots.")
        if output.exists() and (not output.is_dir() or any(output.iterdir())):
            raise ValueError("Deployed evidence directory must be empty.")
    return {
        "app": app, "console": console, "deployed": deployed, "output": output,
        "revision": revision, "tenant": tenant,
        "interactive": environ.get("FLOWOPS_SCREENSHOT_INTERACTIVE") == "1",
    }


def verify_identity(api, console, expected_tenant):
    """Verify the gateway and API agree on the authenticated, scoped operator."""
    if not isinstance(api, dict) or not isinstance(console, dict):
        raise ValueError("Unexpected identity response.")
    subject = api.get("subject")
    if (
        not isinstance(subject, str) or not subject
        or api.get("tenant_key") != expected_tenant or api.get("role") != "operator"
        or console.get("configured") is not True or console.get("role") != "operator"
        or console.get("email") != subject or console.get("workforceDemo") is True
    ):
        raise ValueError("Protected demo identity, role or tenant did not match.")
    # No subject, tenant claim, credential or cookie is written to evidence.
    return {"operator_session_verified": True, "tenant_scope_verified": True}


def verify_admin_identity(api, console, operator_subject):
    """The definitions page requires a separate global administrator."""
    if not isinstance(api, dict) or not isinstance(console, dict):
        raise ValueError("Unexpected administrator identity response.")
    subject = api.get("subject")
    if (
        not isinstance(subject, str) or not subject or subject == operator_subject
        or api.get("role") != "admin" or "tenant_key" not in api or api["tenant_key"] is not None
        or console.get("configured") is not True or console.get("role") != "admin"
        or console.get("email") != subject or console.get("workforceDemo") is True
    ):
        raise ValueError("Separate global administrator identity did not match.")
    return {"separate_global_admin_session_verified": True}


def find_approval_run(rows):
    if not isinstance(rows, list):
        raise ValueError("Invalid run list.")
    matches = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("employee_name") != "Marcus Webb" or row.get("status") != "paused":
            continue
        if type(row.get("id")) is not int or row["id"] < 1:
            continue
        checklist = row.get("checklist")
        if not isinstance(checklist, list):
            continue
        if any(isinstance(item, dict) and item.get("requires_approval") is True and item.get("status") == "pending"
               for item in checklist):
            matches.append(row["id"])
    if len(matches) != 1:
        raise ValueError("Expected one seeded paused approval run; no screenshot pack was accepted.")
    return matches[0]


def _json_response(response):
    if response.status != 200:
        raise ValueError("Protected read returned a non-success response.")
    return response.json()


def verify_packaged_revisions(request, app, console, expected):
    """Require both served artifacts to report the intended packaged revision."""
    evidence = {}
    for component, url in (("api", app + "/build-info"), ("console", console + "/api/build-info")):
        payload = _json_response(request.get(url, max_redirects=0))
        if payload != {"component": component, "revision": expected}:
            raise ValueError("Packaged deployment revision did not match.")
        evidence[component] = expected
    return evidence


def verify_anonymous_boundary(request, app, console):
    """Require a clean browser context to fail all protected identity/read probes."""
    headers = {"X-FlowOps-Request": "1", "X-User-Role": "admin"}
    responses = (
        request.get(app + "/command-center/session", headers=headers, max_redirects=0),
        request.get(console + "/api/session", headers=headers, max_redirects=0),
        request.post(console + "/api/flowops", headers=headers, max_redirects=0,
                     data={"method": "GET", "path": "/tickets"}),
    )
    for response in responses:
        if response.status in (401, 403):
            continue
        if response.status in (302, 303, 307, 308) and response.headers.get("location"):
            continue
        raise ValueError("Protected demo did not deny the anonymous identity/read probe.")
    return {"anonymous_identity_and_read_denied": True}


def verify_proxy_denial(response, allowed_statuses):
    """A proxy error envelope must be a denial without protected data."""
    denial = response.json()
    if (
        response.status not in (200, *allowed_statuses)
        or not isinstance(denial, dict)
        or denial.get("ok") is not False
        or denial.get("status") not in allowed_statuses
        or "data" in denial
    ):
        raise ValueError("Protected proxy denial did not match the expected boundary.")


def capture_pack(options):
    from playwright.sync_api import expect, sync_playwright

    app, console = options["app"], options["console"]
    output = options["output"]
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="flowops-screenshots-") as temp, sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not options["interactive"])
        context = browser.new_context(viewport=VIEWPORT)
        page = context.new_page()
        captured = []
        identity_evidence = {}
        revision_evidence = {}
        try:
            if options["deployed"]:
                identity_evidence.update(verify_anonymous_boundary(page.request, app, console))
            if options["interactive"]:
                for url in dict.fromkeys(url for url in (app, console) if url):
                    page.goto(url)
                    input("Complete sign-in in the browser for the authorized demo, then press Enter here: ")
            if options["deployed"]:
                revision_evidence = verify_packaged_revisions(page.request, app, console, options["revision"])
                backend = _json_response(page.request.get(app + "/command-center/session", max_redirects=0))
                frontend = _json_response(page.request.get(console + "/api/session", max_redirects=0))
                identity_evidence.update(verify_identity(backend, frontend, options["tenant"]))
                operator_subject = backend["subject"]
                for path in ("/event-sources", "/workflow-definitions"):
                    denied = page.request.post(
                        console + "/api/flowops", data={"method": "GET", "path": path},
                        headers={"X-FlowOps-Request": "1", "X-User-Role": "admin"}, max_redirects=0,
                    )
                    verify_proxy_denial(denied, (403,))
                workforce = page.request.post(
                    console + "/api/flowops", data={"method": "GET", "path": "/workforce/employees"},
                    headers={"X-FlowOps-Request": "1"}, max_redirects=0,
                )
                verify_proxy_denial(workforce, (400, 403))
                identity_evidence.update(forged_admin_denied=True, workforce_gate_preserved=True)

            def capture(url, name, heading, content=None):
                response = page.goto(url, wait_until="domcontentloaded")
                if response is None or not response.ok or page.url.rstrip("/") != url.rstrip("/"):
                    raise ValueError("Screenshot route redirected or failed.")
                expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible(timeout=15000)
                if content is not None:
                    expect(content()).to_be_visible(timeout=15000)
                expect(page.locator('[aria-busy="true"]:visible')).to_have_count(0, timeout=15000)
                if page.get_by_role("alert").filter(has_text=re.compile("Unauthorized|Could not load data")).count():
                    raise ValueError("Screenshot page contains an authorization or data error.")
                target = Path(temp) / f"{name}.png"
                page.screenshot(path=str(target), animations="disabled")
                captured.append({"file": target.name, "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})

            capture(app + "/", "landing", "Tickets, routing, and onboarding in one reliable workflow.")
            capture(app + "/dashboard", "dashboard", "FlowOps monitoring dashboard")
            if console:
                rows = _json_response(page.request.post(
                    console + "/api/flowops",
                    data={"method": "GET", "path": "/workflow-runs", "query": {"status": "paused", "limit": 200}},
                    headers={"X-FlowOps-Request": "1"}, max_redirects=0,
                ))
                if not isinstance(rows, dict) or rows.get("ok") is not True:
                    raise ValueError("Console could not read the synthetic approval fixture.")
                run_id = find_approval_run(rows.get("data"))
                capture(console + "/tickets", "tickets", "Tickets", lambda: page.locator("table:visible tbody tr").first)
                capture(console + "/runs", "console-runs", "Workflow runs", lambda: page.locator("table:visible tbody tr").first)
                capture(console + f"/runs/{run_id}", "approval-journey", f"Run #{run_id}",
                        lambda: page.get_by_role("heading", name="Steps", exact=True))
                capture(console + "/analytics", "analytics", "Run analytics and SLA reporting",
                        lambda: page.get_by_role("heading", name="Runs", exact=True))
                if options["deployed"]:
                    # Close the operator context before opening the separately
                    # authorized administrator browser. Never reuse its cookies.
                    context.close()
                    context = browser.new_context(viewport=VIEWPORT)
                    page = context.new_page()
                    verify_anonymous_boundary(page.request, app, console)
                    identity_evidence["fresh_admin_context_anonymous_denied"] = True
                    for url in dict.fromkeys((app, console)):
                        page.goto(url)
                        input("Complete the separately authorized administrator sign-in, then press Enter: ")
                    backend = _json_response(page.request.get(app + "/command-center/session", max_redirects=0))
                    frontend = _json_response(page.request.get(console + "/api/session", max_redirects=0))
                    identity_evidence.update(verify_admin_identity(backend, frontend, operator_subject))
                capture(console + "/definitions", "console-definitions", "Workflow definitions",
                        lambda: page.locator("table:visible tbody tr").first)
            else:
                # Backward-compatible local Jinja-only preview. It is never a
                # complete deployed portfolio pack or a retirement decision.
                capture(app + "/ui/tickets", "tickets", "Tickets")
                rows = _json_response(page.request.get(app + "/workflow-runs",
                                      params={"status": "paused", "limit": 200}, max_redirects=0))
                try:
                    run_id = find_approval_run(rows)
                except ValueError:
                    # Preserve the original local preview's optional approval
                    # screenshot when the fixture has not been seeded.
                    run_id = None
                if run_id is not None:
                    request_id = next(row.get("request_id") for row in rows if isinstance(row, dict) and row.get("id") == run_id)
                    if type(request_id) is not int or request_id < 1:
                        raise ValueError("Invalid synthetic approval request.")
                    capture(app + f"/ui/onboarding-requests/{request_id}", "approval-journey", "Marcus Webb")
                capture(app + "/ui/analytics", "analytics", "Run analytics & SLA reporting")
            if options["deployed"]:
                if verify_packaged_revisions(page.request, app, console, options["revision"]) != revision_evidence:
                    raise ValueError("Packaged deployment revision changed during capture.")
            manifest = {
                "schema_version": 1,
                "environment": "authorized_synthetic_deployed_demo" if options["deployed"] else "local_synthetic_preview",
                "complete_react_pack": bool(console),
                "expected_revision_operator_supplied": options["revision"] or None,
                "packaged_revision_checks": revision_evidence,
                "captured_at_utc": datetime.now(timezone.utc).isoformat(),
                "viewport": VIEWPORT,
                "identity_checks": identity_evidence,
                "files": captured,
                "limitations": ["Not independent deployment attestation", "Not manual accessibility or provider acceptance"],
            }
            for record in captured:
                (output / record["file"]).write_bytes((Path(temp) / record["file"]).read_bytes())
            (output / "screenshot-evidence.json").write_text(json.dumps(manifest, indent=2) + "\n")
            return len(captured)
        finally:
            browser.close()


def main():
    try:
        options = settings(os.environ)
        count = capture_pack(options)
    except Exception:
        # Browser/provider errors can include sensitive redirect or payload
        # details. Do not write raw exception output to the evidence.
        print("Screenshot capture failed; verify authorization, fixture, identity and page readiness.", file=sys.stderr)
        return 2
    print(f"Captured {count} validated screenshots and evidence manifest.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
