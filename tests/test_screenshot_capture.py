"""Offline validation of screenshot evidence preflight and scope checks."""

import pytest

from scripts import capture_demo_screenshots as capture


@pytest.mark.parametrize("url", [
    "http://staging.example.test", "https://user:secret@example.test",
    "https://example.test/path", "https://example.test/?token=x", "https://example.test/#fragment",
    "https://example.test:0",
])
def test_capture_rejects_unsafe_origins(url):
    with pytest.raises(ValueError):
        capture.origin(url)


def test_deployed_capture_requires_explicit_scope(tmp_path):
    env = {"FLOWOPS_DEMO_URL": "https://app.example.test",
           "FLOWOPS_CONSOLE_URL": "https://console.example.test", "FLOWOPS_SCREENSHOT_DIR": str(tmp_path / "evidence")}
    with pytest.raises(ValueError, match="authorization"):
        capture.settings(env)
    env["FLOWOPS_SCREENSHOT_AUTHORIZED_DEMO"] = "1"
    with pytest.raises(ValueError, match="revision"):
        capture.settings(env)
    env.update(FLOWOPS_SCREENSHOT_REVISION="a" * 40, FLOWOPS_SCREENSHOT_EXPECTED_TENANT="demo")
    with pytest.raises(ValueError, match="administrator"):
        capture.settings(env)
    env.update(FLOWOPS_SCREENSHOT_ADMIN_AUTHORIZED="1", FLOWOPS_SCREENSHOT_INTERACTIVE="1")
    options = capture.settings(env)
    assert options["deployed"] and options["tenant"] == "demo"
    options["output"].mkdir()
    (options["output"] / "stale.png").write_bytes(b"old")
    with pytest.raises(ValueError, match="empty"):
        capture.settings(env)


def test_local_capture_preserves_loopback_preview():
    options = capture.settings({})
    assert not options["deployed"] and options["console"] is None
    assert options["app"] == "http://127.0.0.1:8000"


def test_capture_identity_matches_scoped_operator_without_exposing_subject():
    backend = {"subject": "synthetic-user", "role": "operator", "tenant_key": "demo"}
    frontend = {"email": "synthetic-user", "role": "operator", "configured": True}
    assert capture.verify_identity(backend, frontend, "demo") == {
        "operator_session_verified": True, "tenant_scope_verified": True,
    }
    for changed in ({**backend, "tenant_key": "other"}, {**backend, "role": "admin"}):
        with pytest.raises(ValueError):
            capture.verify_identity(changed, frontend, "demo")
    with pytest.raises(ValueError):
        capture.verify_identity(backend, {**frontend, "email": "different"}, "demo")
    with pytest.raises(ValueError):
        capture.verify_identity(backend, {**frontend, "workforceDemo": True}, "demo")


def test_approval_capture_requires_exactly_one_seeded_pending_gate():
    row = {"id": 7, "employee_name": "Marcus Webb", "status": "paused",
           "checklist": [{"requires_approval": True, "status": "pending"}]}
    assert capture.find_approval_run([row]) == 7
    for rows in ([], [row, {**row, "id": 8}], [{**row, "status": "completed"}],
                 [{**row, "checklist": [{"requires_approval": True, "status": "approved"}]}]):
        with pytest.raises(ValueError):
            capture.find_approval_run(rows)


def test_definition_capture_requires_separate_global_admin():
    backend = {"subject": "synthetic-admin", "role": "admin", "tenant_key": None}
    frontend = {"email": "synthetic-admin", "role": "admin", "configured": True}
    assert capture.verify_admin_identity(backend, frontend, "synthetic-operator") == {
        "separate_global_admin_session_verified": True,
    }
    for changed in ({**backend, "tenant_key": "demo"}, {**backend, "role": "operator"},
                    {"subject": "synthetic-admin", "role": "admin"}):
        with pytest.raises(ValueError):
            capture.verify_admin_identity(changed, frontend, "synthetic-operator")
    with pytest.raises(ValueError):
        capture.verify_admin_identity(backend, frontend, "synthetic-admin")
    with pytest.raises(ValueError):
        capture.verify_admin_identity(backend, {**frontend, "email": "different"}, "synthetic-operator")
    with pytest.raises(ValueError):
        capture.verify_admin_identity(backend, {**frontend, "workforceDemo": True}, "synthetic-operator")
