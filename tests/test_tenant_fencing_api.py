"""Tenant fencing regressions for the core ticket and onboarding APIs."""
import pytest
from fastapi.testclient import TestClient

from src import api, chatops, connectwise, db
from src.auth import Actor
from src.deps import _actor_from_header
from src.mcp_server import FlowOpsToolError, FlowOpsTools

ONBOARDING = {
    "request_type": "onboarding",
    "employee_name": "Jane Doe",
    "employee_email": "jane@example.com",
    "department": "Sales",
    "requester_id": 3,
    "start_date": "2026-11-02",
}


@pytest.fixture
def fencing_client(tmp_path, monkeypatch):
    db.use_database(f"sqlite:///{tmp_path}/tenancy.db")
    db._ensure_tables()
    setup = db.SessionLocal()
    try:
        setup.add(db.TenantRecord(key="tenant-a", name="Tenant A", active=True))
        setup.add(db.TenantRecord(key="tenant-b", name="Tenant B", active=True))
        setup.commit()
    finally:
        setup.close()
    monkeypatch.setenv("FLOWOPS_ENVIRONMENT", "development")
    actors = {"actor": Actor("ops-a", ("automation.operator",), source="bearer", tenant_key="tenant-a")}
    api.app.dependency_overrides[_actor_from_header] = lambda: actors["actor"]
    with TestClient(api.app) as client:
        def set_actor(value):
            actors["actor"] = value
        yield client, set_actor
    api.app.dependency_overrides.pop(_actor_from_header, None)


def _tenant_actor(key):
    return Actor(f"ops-{key}", ("automation.operator",), source="bearer", tenant_key=key)


def _local_actor():
    return Actor("local-development", ("automation.operator", "automation.admin"), source="local")


def test_tenant_actor_sees_only_its_tenant_tickets(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    created = client.post("/tickets", json={
        "id": 1001, "userId": 77, "title": "Email broken for Tenant A",
        "completed": False, "tenant": "tenant-a",
    })
    assert created.status_code == 201, created.text
    ticket_id = created.json()["ticket_id"]

    set_actor(_tenant_actor("tenant-b"))
    assert client.get("/tickets").json() == []
    assert client.get(f"/tickets/{ticket_id}").status_code == 404

    set_actor(_tenant_actor("tenant-a"))
    assert [row["ticket_id"] for row in client.get("/tickets").json()] == [ticket_id]
    assert client.get(f"/tickets/{ticket_id}").status_code == 200


def test_blank_tenant_admin_is_not_treated_as_global(fencing_client):
    client, set_actor = fencing_client
    for tenant_key, ticket_id in (("tenant-a", 1101), ("tenant-b", 1102)):
        set_actor(_tenant_actor(tenant_key))
        response = client.post(
            "/tickets",
            json={
                "id": ticket_id,
                "userId": 77,
                "title": f"Ticket for {tenant_key}",
                "completed": False,
            },
        )
        assert response.status_code == 201, response.text

    set_actor(
        Actor(
            "misconfigured-admin",
            ("automation.operator", "automation.admin"),
            source="bearer",
            tenant_key="   ",
        )
    )
    assert client.get("/tickets").status_code == 403


def test_foreign_ticket_lookup_is_denied_without_mutation(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    created = client.post("/tickets", json={
        "id": 1010, "userId": 77, "title": "Tenant A VPN issue",
        "completed": False,
    })
    assert created.status_code == 201, created.text
    ticket_id = created.json()["ticket_id"]
    before = client.get(f"/tickets/{ticket_id}")
    assert before.status_code == 200
    before_representation = before.json()

    session = db.SessionLocal()
    try:
        record = session.get(db.TicketRecord, ticket_id)
        assert record.tenant_key == "tenant-a"
        before_row = (record.tenant_key, record.title, record.status, record.priority, record.queue)
    finally:
        session.close()

    set_actor(_tenant_actor("tenant-b"))
    assert client.get(f"/tickets/{ticket_id}").status_code == 404

    set_actor(_tenant_actor("tenant-a"))
    after = client.get(f"/tickets/{ticket_id}")
    assert after.status_code == 200
    assert after.json() == before_representation
    session = db.SessionLocal()
    try:
        record = session.get(db.TicketRecord, ticket_id)
        assert (record.tenant_key, record.title, record.status, record.priority, record.queue) == before_row
    finally:
        session.close()


def test_ticket_creation_requires_actor_tenant(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-b"))
    response = client.post("/tickets", json={
        "id": 2002, "userId": 88, "title": "Cross-tenant write attempt",
        "completed": False, "tenant": "tenant-a",
    })
    assert response.status_code == 404, response.text
    stamped = client.post("/tickets", json={
        "id": 2003, "userId": 88, "title": "No tenant in payload",
        "completed": False,
    })
    assert stamped.status_code == 201, stamped.text
    set_actor(_local_actor())
    stored = {row["ticket_id"] for row in client.get("/tickets").json()}
    assert stamped.json()["ticket_id"] in stored
    session = db.SessionLocal()
    try:
        record = session.get(db.TicketRecord, stamped.json()["ticket_id"])
        assert record.tenant_key == "tenant-b"
    finally:
        session.close()


def test_local_actor_stays_global(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    first = client.post("/tickets", json={"id": 1, "userId": 1, "title": "One", "completed": False})
    set_actor(_tenant_actor("tenant-b"))
    second = client.post("/tickets", json={"id": 2, "userId": 2, "title": "Two", "completed": False})
    assert {first.status_code, second.status_code} == {201}
    set_actor(_local_actor())
    assert len(client.get("/tickets").json()) == 2
    set_actor(_tenant_actor("tenant-a"))
    assert len(client.get("/tickets").json()) == 1


def test_tenant_actor_cannot_read_unassigned_legacy_records(fencing_client):
    client, set_actor = fencing_client
    set_actor(_local_actor())
    ticket = client.post("/tickets", json={
        "id": 301, "userId": 3, "title": "Legacy unassigned ticket", "completed": False,
    })
    request = client.post("/onboarding-requests", json={**ONBOARDING, "employee_email": "legacy@example.com"})
    assert ticket.status_code == 201, ticket.text
    assert request.status_code == 201, request.text

    set_actor(_tenant_actor("tenant-a"))
    assert client.get(f"/tickets/{ticket.json()['ticket_id']}").status_code == 404
    assert client.get(f"/onboarding-requests/{request.json()['id']}").status_code == 404


def test_workflow_runs_and_jobs_are_fenced_by_request_tenant(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    request_a = client.post("/onboarding-requests", json=ONBOARDING)
    set_actor(_tenant_actor("tenant-b"))
    request_b = client.post("/onboarding-requests", json={**ONBOARDING, "employee_email": "b@example.com"})
    assert request_a.status_code == request_b.status_code == 201

    session = db.SessionLocal()
    try:
        run_a = db.WorkflowRunRecord(request_id=request_a.json()["id"], status="running")
        run_b = db.WorkflowRunRecord(request_id=request_b.json()["id"], status="running")
        session.add_all([run_a, run_b])
        session.flush()
        job_a = db.WorkflowJobRecord(
            job_type="onboarding.item.execute", payload_json="{}", status="failed",
            resource_type="onboarding", resource_id=str(request_a.json()["id"]),
        )
        job_b = db.WorkflowJobRecord(
            job_type="onboarding.item.execute", payload_json="{}", status="failed",
            resource_type="onboarding", resource_id=str(request_b.json()["id"]),
        )
        session.add_all([job_a, job_b])
        session.commit()
        run_a_id, _, job_a_id, _ = run_a.id, run_b.id, job_a.id, job_b.id
    finally:
        session.close()

    set_actor(_tenant_actor("tenant-a"))
    assert client.get("/workflow-runs").json()[0]["id"] == run_a_id
    assert client.get("/workflow-jobs").json()[0]["id"] == job_a_id
    set_actor(_tenant_actor("tenant-b"))
    assert client.get(f"/onboarding-requests/{request_a.json()['id']}/run").status_code == 404
    assert client.post(f"/workflow-runs/{run_a_id}/cancel").status_code == 404
    assert client.get(f"/workflow-jobs/{job_a_id}").status_code == 404
    assert client.get(f"/workflow-jobs/{job_a_id}/history").status_code == 404
    assert client.post(f"/workflow-jobs/{job_a_id}/retry").status_code == 404


def test_mcp_tools_keep_the_api_actor_tenant_boundary(fencing_client):
    client, set_actor = fencing_client
    tools = FlowOpsTools(client, allow_writes=True)
    set_actor(_tenant_actor("tenant-a"))
    ticket_a = client.post("/tickets", json={
        "id": 1201, "userId": 77, "title": "Tenant A VPN issue", "completed": False,
    }).json()["ticket_id"]
    request_a = client.post("/onboarding-requests", json=ONBOARDING).json()["id"]
    set_actor(_tenant_actor("tenant-b"))
    ticket_b = client.post("/tickets", json={
        "id": 1202, "userId": 77, "title": "Tenant B VPN issue", "completed": False,
    }).json()["ticket_id"]
    request_b = client.post("/onboarding-requests", json={
        **ONBOARDING, "employee_email": "b@example.com",
    }).json()["id"]
    with db.SessionLocal() as session:
        job_b = db.WorkflowJobRecord(
            job_type="onboarding.item.execute", payload_json="{}", status="failed",
            resource_type="onboarding", resource_id=str(request_b),
        )
        session.add(job_b)
        session.commit()
        job_b_id = job_b.id

    set_actor(_tenant_actor("tenant-a"))
    assert [ticket["ticket_id"] for ticket in tools.list_tickets()] == [ticket_a]
    assert tools.get_ticket(ticket_a)["ticket_id"] == ticket_a
    assert tools.list_failed_jobs() == []
    assert all(item["tenant_key"] == "tenant-a" for item in tools.list_pending_approvals())
    for action in (
        lambda: tools.get_ticket(ticket_b),
        lambda: tools.triage_ticket(ticket_b),
        lambda: tools.retry_job(job_b_id),
        lambda: tools.request_onboarding(
            "onboarding", "Another Person", "other@example.com", "IT", 1,
            tenant_key="tenant-b",
        ),
        lambda: tools.tenant_drift_report("tenant-b"),
    ):
        with pytest.raises(FlowOpsToolError, match="404"):
            action()
    with pytest.raises(FlowOpsToolError, match="403"):
        tools.automation_kpis()
    assert client.get(f"/onboarding-requests/{request_a}").status_code == 200


def test_guessed_foreign_workflow_run_actions_are_fenced(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    request = client.post("/onboarding-requests", json=ONBOARDING)
    assert request.status_code == 201, request.text
    session = db.SessionLocal()
    try:
        run = db.WorkflowRunRecord(request_id=request.json()["id"], status="running")
        session.add(run)
        session.commit()
        run_id = run.id
    finally:
        session.close()

    set_actor(_tenant_actor("tenant-b"))
    for action in ("pause", "resume", "cancel"):
        response = client.post(f"/workflow-runs/{run_id}/{action}")
        assert response.status_code == 404, response.text

    session = db.SessionLocal()
    try:
        assert session.get(db.WorkflowRunRecord, run_id).status == "running"
    finally:
        session.close()


def test_operator_routes_do_not_accept_missing_or_foreign_record_ids(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    request = client.post("/onboarding-requests", json=ONBOARDING)
    assert request.status_code == 201, request.text
    request_id = request.json()["id"]
    session = db.SessionLocal()
    try:
        run = db.WorkflowRunRecord(request_id=request_id, status="running")
        session.add(run)
        session.flush()
        job = db.WorkflowJobRecord(
            job_type="onboarding.item.execute", payload_json="{}", status="failed",
            resource_type="onboarding", resource_id=str(request_id),
        )
        session.add(job)
        session.commit()
        run_id, job_id = run.id, job.id
    finally:
        session.close()

    set_actor(_tenant_actor("tenant-b"))
    expected_status = {
        f"/workflow-runs/{run_id}/cancel": 404,
        f"/workflow-jobs/{job_id}/retry": 404,
        f"/workflow-jobs/{job_id}/cancel": 403,  # admin-only operator route
        "/workflow-runs/999999/pause": 404,
        "/workflow-jobs/999999/retry": 404,
    }
    for url, expected in expected_status.items():
        response = client.post(url)
        assert response.status_code == expected, f"{url}: {response.status_code} {response.text}"


def test_psa_sync_rejects_unassigned_and_foreign_tickets(fencing_client, monkeypatch):
    client, set_actor = fencing_client
    set_actor(_local_actor())
    unassigned = client.post("/tickets", json={
        "id": 711, "userId": 7, "title": "Legacy ticket", "completed": False,
    })
    set_actor(_tenant_actor("tenant-b"))
    foreign = client.post("/tickets", json={
        "id": 712, "userId": 7, "title": "Tenant B ticket", "completed": False,
    })
    assert unassigned.status_code == foreign.status_code == 201

    sync_calls = []
    monkeypatch.setattr(connectwise, "client_from_environment", lambda: object())
    monkeypatch.setattr(
        connectwise, "sync_ticket",
        lambda *_args: sync_calls.append(_args[1].ticket_id) or {"action": "created", "connectwise_id": "1"},
    )
    set_actor(_tenant_actor("tenant-a"))
    for ticket_id in (unassigned.json()["ticket_id"], foreign.json()["ticket_id"]):
        response = client.post(f"/tickets/{ticket_id}/psa-sync")
        assert response.status_code == 404, response.text
    assert sync_calls == []


def test_onboarding_requests_are_tenant_scoped(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    created = client.post("/onboarding-requests", json=ONBOARDING)
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    assert created.json()["tenant_key"] == "tenant-a"

    set_actor(_tenant_actor("tenant-b"))
    assert client.get("/onboarding-requests").json() == []
    assert client.get(f"/onboarding-requests/{request_id}").status_code == 404
    assert client.get(f"/onboarding-requests/{request_id}/status").status_code == 404
    foreign = client.post("/onboarding-requests", json={**ONBOARDING, "tenant_key": "tenant-a"})
    assert foreign.status_code == 404, foreign.text

    set_actor(_tenant_actor("tenant-a"))
    assert client.get(f"/onboarding-requests/{request_id}").status_code == 200


def test_chatops_token_cannot_leave_its_tenant(fencing_client, monkeypatch):
    client, set_actor = fencing_client
    secret = "chatops-test-secret"
    monkeypatch.setenv("FLOWOPS_CHATOPS_SECRET", secret)
    environ = {"FLOWOPS_CHATOPS_SECRET": secret}
    set_actor(_tenant_actor("tenant-a"))
    created = client.post("/onboarding-requests", json=ONBOARDING)
    assert created.status_code == 201, created.text
    record_id = created.json()["id"]
    item = next(item for item in created.json()["checklist"] if item["requires_approval"])
    token = chatops.generate_token(
        record_id, item["id"], "approve", tenant_key="tenant-b", environ=environ,
    )

    # The action itself is actor-free; the token's tenant binding guards it.
    assert client.post(f"/webhooks/actions/approve?token={token}").status_code == 404
    token = chatops.generate_token(
        record_id, item["id"], "approve", tenant_key="tenant-a", environ=environ,
    )
    approval = client.post(f"/webhooks/actions/approve?token={token}")
    assert approval.status_code == 200, approval.text
    replay = client.post(f"/webhooks/actions/approve?token={token}")
    assert replay.status_code == 409, replay.text


def test_chatops_token_without_tenant_still_actions(fencing_client, monkeypatch):
    """Legacy tokens minted before tenant binding keep working."""
    client, set_actor = fencing_client
    secret = "chatops-test-secret"
    monkeypatch.setenv("FLOWOPS_CHATOPS_SECRET", secret)
    environ = {"FLOWOPS_CHATOPS_SECRET": secret}
    set_actor(_tenant_actor("tenant-a"))
    created = client.post("/onboarding-requests", json=ONBOARDING)
    assert created.status_code == 201, created.text
    record_id = created.json()["id"]
    item = next(item for item in created.json()["checklist"] if item["requires_approval"])
    token = chatops.generate_token(record_id, item["id"], "approve", environ=environ)
    response = client.post(f"/webhooks/actions/approve?token={token}")
    assert response.status_code == 200, response.text


def test_trigger_rules_are_tenant_fenced(fencing_client):
    client, set_actor = fencing_client

    def admin_tenant(key):
        return Actor(f"admin-{key}", ("automation.operator", "automation.admin"), source="bearer", tenant_key=key)

    set_actor(admin_tenant("tenant-a"))
    rule_payload = {
        "name": "auto-escalate",
        "tenant_key": "tenant-a",
        "source": "webhook",
        "event_type": "ticket.created",
        "predicate": "event.priority == \"urgent\"",
        "action_type": "start_workflow",
        "request_type": "onboarding",
        "static_inputs": {},
        "enabled": True,
    }
    created = client.post("/trigger-rules", json=rule_payload)
    assert created.status_code == 201, created.text
    rule_id = created.json()["id"]
    assert created.json()["tenant_key"] == "tenant-a"

    # Cross-tenant actor cannot see, update or delete it
    set_actor(admin_tenant("tenant-b"))
    assert client.get("/trigger-rules").json() == []
    assert client.put(f"/trigger-rules/{rule_id}", json=rule_payload).status_code == 404
    assert client.delete(f"/trigger-rules/{rule_id}").status_code == 404

    # Foreign tenant payload creation rejected
    foreign = client.post("/trigger-rules", json={**rule_payload, "tenant_key": "tenant-a"})
    assert foreign.status_code == 404, foreign.text

    # Own tenant can see and delete it
    set_actor(admin_tenant("tenant-a"))
    rules = client.get("/trigger-rules").json()
    assert len(rules) == 1 and rules[0]["id"] == rule_id
    # Omitting the optional tenant in a full replacement must preserve the
    # authenticated tenant instead of turning the rule into a global rule.
    unscoped_update = {
        key: value for key, value in rule_payload.items() if key != "tenant_key"
    }
    updated = client.put(f"/trigger-rules/{rule_id}", json=unscoped_update)
    assert updated.status_code == 200, updated.text
    assert updated.json()["tenant_key"] == "tenant-a"
    assert client.delete(f"/trigger-rules/{rule_id}").status_code == 200


@pytest.mark.parametrize("allowed_tenants", [None, ["tenant-a"]])
def test_global_trigger_rules_require_an_explicit_tenant_allowlist(
    fencing_client, monkeypatch, allowed_tenants
):
    client, set_actor = fencing_client
    with db.SessionLocal() as session:
        tenant = session.get(db.TenantRecord, "tenant-a")
        tenant.credential_ref = "TENANT_A"
        session.commit()

    monkeypatch.delenv("FLOWOPS_WEBHOOK_API_KEY", raising=False)
    monkeypatch.setenv(
        "FLOWOPS_TENANT_TENANT_A_WEBHOOK_API_KEY", "tenant-a-webhook-key"
    )
    set_actor(_local_actor())
    connector = client.post(
        "/connectors",
        json={
            "name": "Tenant A events",
            "connector_type": "generic",
            "tenant_key": "tenant-a",
            "config": {},
        },
    )
    assert connector.status_code == 201, connector.text

    static_inputs = {"employee_emails": ["triggered@example.com"]}
    if allowed_tenants is not None:
        static_inputs["allowed_tenants"] = allowed_tenants
    rule = client.post(
        "/trigger-rules",
        json={
            "name": "global-new-hire",
            "event_type": "new_hire",
            "predicate": "true",
            "action_type": "start_workflow",
            "request_type": "onboarding",
            "static_inputs": static_inputs,
        },
    )
    assert rule.status_code == 201, rule.text

    event = client.post(
        f"/connectors/{connector.json()['id']}/webhook",
        headers={"X-Tenant-Key": "tenant-a", "X-API-Key": "tenant-a-webhook-key"},
        json={"type": "new_hire", "id": "tenant-a-new-hire"},
    )

    assert event.status_code == 201, event.text
    fired = event.json()["results"][0]["triggers_fired"]
    assert len(fired) == 1
    assert fired[0]["ok"] is (allowed_tenants is not None)
    with db.SessionLocal() as session:
        requests = session.query(db.OnboardingRequestRecord).all()
    assert bool(requests) is (allowed_tenants is not None)


def test_connectors_are_authenticated_tenant_scoped_and_stamp_webhook_events(
    fencing_client, monkeypatch,
):
    client, set_actor = fencing_client

    def admin(key):
        return Actor(
            f"admin-{key}",
            ("automation.operator", "automation.admin"),
            source="bearer",
            tenant_key=key,
        )

    set_actor(_tenant_actor("tenant-a"))
    assert client.get("/connectors").status_code == 403

    set_actor(admin("tenant-a"))
    with db.SessionLocal() as session:
        tenant = session.get(db.TenantRecord, "tenant-a")
        tenant.credential_ref = "TENANT_A"
        session.commit()
    monkeypatch.setenv("FLOWOPS_TENANT_TENANT_A_WEBHOOK_API_KEY", "tenant-a-test-key")
    payload = {
        "name": "Tenant A webhook",
        "connector_type": "generic",
        "config": {},
        "tenant_key": "tenant-a",
    }
    created = client.post("/connectors", json=payload)
    assert created.status_code == 201, created.text
    connector_id = created.json()["id"]

    delivered = client.post(
        f"/connectors/{connector_id}/webhook",
        json={"type": "alert", "id": "tenant-event", "tenant": "tenant-b"},
        headers={"X-Tenant-Key": "tenant-a", "X-API-Key": "tenant-a-test-key"},
    )
    assert delivered.status_code == 201, delivered.text
    session = db.SessionLocal()
    try:
        event = session.query(db.EventRecord).filter_by(external_id="tenant-event").one()
        assert event.tenant_key == "tenant-a"
    finally:
        session.close()

    set_actor(admin("tenant-b"))
    assert client.get("/connectors").json() == []
    assert client.put(f"/connectors/{connector_id}", json=payload).status_code == 404
    assert client.delete(f"/connectors/{connector_id}").status_code == 404
    cross_tenant = client.post("/connectors", json=payload)
    assert cross_tenant.status_code == 404

    set_actor(admin("tenant-a"))
    unscoped_update = {key: value for key, value in payload.items() if key != "tenant_key"}
    updated = client.put(f"/connectors/{connector_id}", json=unscoped_update)
    assert updated.status_code == 200, updated.text
    assert updated.json()["tenant_key"] == "tenant-a"
    assert client.delete(f"/connectors/{connector_id}").status_code == 200


def test_connector_create_uses_normalized_actor_tenant(fencing_client):
    client, set_actor = fencing_client
    set_actor(
        Actor(
            "admin-tenant-a",
            ("automation.operator", "automation.admin"),
            source="bearer",
            tenant_key=" tenant-a ",
        )
    )

    created = client.post(
        "/connectors",
        json={"name": "Tenant A source", "connector_type": "generic", "config": {}},
    )

    assert created.status_code == 201, created.text
    assert created.json()["tenant_key"] == "tenant-a"


def test_connector_local_and_unscoped_admin_list_all_tenants(fencing_client):
    client, set_actor = fencing_client
    connector_ids = set()
    for tenant_key in ("tenant-a", "tenant-b"):
        set_actor(
            Actor(
                f"admin-{tenant_key}",
                ("automation.operator", "automation.admin"),
                source="bearer",
                tenant_key=tenant_key,
            )
        )
        created = client.post(
            "/connectors",
            json={
                "name": f"{tenant_key} source",
                "connector_type": "generic",
                "config": {},
            },
        )
        assert created.status_code == 201, created.text
        connector_ids.add(created.json()["id"])

    for actor in (
        Actor("global-admin", ("automation.admin",), source="bearer"),
        _local_actor(),
    ):
        set_actor(actor)
        listed = client.get("/connectors")
        assert listed.status_code == 200, listed.text
        assert {connector["id"] for connector in listed.json()} == connector_ids


def test_blank_tenant_admin_cannot_list_connectors(fencing_client):
    client, set_actor = fencing_client
    set_actor(
        Actor(
            "blank-tenant-admin",
            ("automation.operator", "automation.admin"),
            source="bearer",
            tenant_key="   ",
        )
    )

    assert client.get("/connectors").status_code == 403


def test_tenant_connector_polling_passes_actor_scope(fencing_client, monkeypatch):
    from src.services import connectors

    client, set_actor = fencing_client
    set_actor(
        Actor(
            "admin-tenant-a",
            ("automation.operator", "automation.admin"),
            source="bearer",
            tenant_key="tenant-a",
        )
    )
    tenants = []
    monkeypatch.setattr(
        connectors,
        "poll_all_connectors",
        lambda **kwargs: tenants.append(kwargs.get("tenant_key")) or 2,
    )
    response = client.post("/connectors/poll")
    assert response.status_code == 200
    assert response.json() == {"ingested": 2}
    assert tenants == ["tenant-a"]


def test_manual_ticket_retry_metadata_and_tenant_fence(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    payload = {
        "requester_id": 7, "title": "VPN outage all users cannot work",
        "description": "Manual intake details", "requester_email": "requester@example.test",
    }
    headers = {"Idempotency-Key": "manual-test-1"}
    first = client.post("/tickets/manual", json=payload, headers=headers)
    assert first.status_code == 201, first.text
    ticket_id = first.json()["ticket_id"]
    assert int(ticket_id) < 0
    replay = client.post("/tickets/manual", json=payload, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json() == first.json()
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert client.post("/tickets/manual", json={**payload, "title": "Different title"}, headers=headers).status_code == 409
    assert client.post("/tickets/manual", json=payload).status_code == 422
    assert client.get("/tickets", params={"search": "VPN", "limit": 1}).json()[0]["ticket_id"] == ticket_id
    detail = client.get(f"/tickets/{ticket_id}").json()
    assert detail["description"] == payload["description"]
    assert detail["requester_email"] == payload["requester_email"]
    assert any(row["actor_subject"] == "ops-tenant-a" for row in detail["history"])
    assert client.get("/command-center/summary").json()["open_tickets"] == 1
    set_actor(_tenant_actor("tenant-b"))
    assert client.get(f"/tickets/{ticket_id}").status_code == 404
    assert client.get("/command-center/summary").json()["open_tickets"] == 0
    assert client.get("/tickets", params={"search": "VPN"}).json() == []


def test_filters_before_pagination_and_summary_not_page_limited(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    for i in range(5):
        response = client.post("/tickets", json={"id": 5000 + i, "userId": 1,
            "title": "VPN access" if i >= 2 else "Printer issue", "completed": False})
        assert response.status_code == 201, response.text
    page = client.get("/tickets", params={"search": "VPN", "limit": 1, "offset": 1}).json()
    assert [row["ticket_id"] for row in page] == ["5003"]
    assert client.get("/command-center/summary").json()["open_tickets"] == 5


def test_run_detail_and_console_approval_fenced(fencing_client):
    client, set_actor = fencing_client
    set_actor(Actor("admin-a", ("automation.admin",), source="bearer", tenant_key="tenant-a"))
    created = client.post("/onboarding-requests", json=ONBOARDING)
    assert created.status_code in (200, 201), created.text
    request_id = created.json()["id"]
    started = client.post(f"/onboarding-requests/{request_id}/run")
    assert started.status_code == 200, started.text
    run_id = started.json()["id"]
    detail = client.get(f"/workflow-runs/{run_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["checklist"]
    gated = next((item for item in detail.json()["checklist"]
                  if item["requires_approval"] and item["status"] == "pending"), None)
    assert gated is not None, detail.text
    path = f"/workflow-runs/{run_id}/steps/{gated['id']}/reject"
    set_actor(_tenant_actor("tenant-a"))
    assert client.post(path, json={"reason": "Not approved"}).status_code == 403
    set_actor(Actor("admin-b", ("automation.admin",), source="bearer", tenant_key="tenant-b"))
    assert client.get(f"/workflow-runs/{run_id}").status_code == 404
    assert client.post(path, json={"reason": "Not approved"}).status_code == 404
    set_actor(Actor("admin-a", ("automation.admin",), source="bearer", tenant_key="tenant-a"))
    headers = {"Idempotency-Key": "reject-console-1"}
    result = client.post(path, json={"reason": "Not approved"}, headers=headers)
    assert result.status_code == 200, result.text
    replay = client.post(path, json={"reason": "Not approved"}, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.headers["Idempotency-Replayed"] == "true"
    assert replay.json() == result.json()
    assert client.post(path, json={"reason": "Different reason"}, headers=headers).status_code == 409
    assert client.post(path, json={"reason": "Not approved"}).status_code == 409
    session = db.SessionLocal()
    try:
        assert session.get(db.ChecklistItemRecord, gated["id"]).status == "rejected"
        rows = session.query(db.ExecutionLogRecord).filter_by(action="onboarding.item.rejected", actor_subject="admin-a").all()
        assert len(rows) == 1
    finally:
        session.close()


def test_run_list_batches_related_queries(fencing_client):
    from sqlalchemy import event
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    for i in range(50):
        request = client.post("/onboarding-requests", json={**ONBOARDING, "employee_email": f"employee{i}@example.test"})
        assert request.status_code in (200, 201), request.text
        assert client.post(f"/onboarding-requests/{request.json()['id']}/run").status_code == 200
    queries = []
    tables = ("workflow_runs", "onboarding_requests", "checklist_items", "workflow_timers", "workflow_step_runs", "workflow_events")
    def collect(conn, cursor, statement, parameters, context, executemany):
        sql = statement.strip().lower()
        if sql.startswith("select") and any(f"from {table}" in sql for table in tables):
            queries.append(sql)
    event.listen(db.engine, "before_cursor_execute", collect)
    try:
        response = client.get("/workflow-runs", params={"limit": 50})
        assert response.status_code == 200, response.text
        assert len(response.json()) == 50
        assert len(queries) <= 6, queries
    finally:
        event.remove(db.engine, "before_cursor_execute", collect)


def test_definition_comparison_respects_global_admin(fencing_client):
    client, set_actor = fencing_client
    set_actor(_local_actor())
    base = {"key": "first", "step": "First step", "queue": "it-hardware", "requires_approval": False, "action": "none"}
    second = {"key": "second", "step": "Second step", "queue": "it-software", "requires_approval": False, "action": "none"}
    created = client.post("/workflow-definitions",
                          json={"key": "compare-test", "name": "Compare", "request_type": "onboarding", "steps": [base]})
    assert created.status_code == 200, created.text
    version = client.put("/workflow-definitions/compare-test", json={"steps": [{**base, "queue": "it-software"}, second]})
    assert version.status_code == 200, version.text
    result = client.get("/workflow-definitions/compare-test/diff", params={"from": 1, "to": 2})
    assert result.status_code == 200, result.text
    assert result.json()["added"] == ["second"]
    assert result.json()["changed"] == ["first"]
    assert result.json()["removed"] == []
    set_actor(_tenant_actor("tenant-a"))
    assert client.get("/workflow-definitions/compare-test/diff", params={"from": 1, "to": 2}).status_code == 403


def test_audit_filters_are_applied_with_tenant_scope(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    for i in range(3):
        assert client.post("/tickets", json={"id": 6000+i, "userId": 7, "title": "Printer issue", "completed": False}).status_code == 201
    filtered = client.get("/audit", params={"action": "ticket.created", "ticket_id": "6000", "limit": 1})
    assert filtered.status_code == 200, filtered.text
    assert len(filtered.json()) == 1
    assert filtered.json()[0]["ticket_id"] == "6000"
    set_actor(_tenant_actor("tenant-b"))
    assert client.get("/audit", params={"ticket_id": "6000"}).json() == []


def test_console_large_ticket_page_coverage(fencing_client):
    client, set_actor = fencing_client
    set_actor(_tenant_actor("tenant-a"))
    session = db.SessionLocal()
    try:
        session.add_all([
            db.TicketRecord(ticket_id=str(10000+i), requester_id=7,
                            title="Pagination test", status="open", priority="normal",
                            queue="it-hardware", category="hardware", tenant_key="tenant-a")
            for i in range(257)
        ])
        session.add(db.TicketRecord(ticket_id="19999", requester_id=7,
                                    title="Pagination test", status="open", priority="normal",
                                    queue="it-hardware", category="hardware", tenant_key="tenant-b"))
        session.commit()
    finally:
        session.close()
    identifiers = []
    for offset in range(0, 300, 50):
        result = client.get("/tickets", params={"search": "Pagination test", "limit": 50, "offset": offset})
        assert result.status_code == 200, result.text
        identifiers.extend(row["ticket_id"] for row in result.json())
    assert identifiers == [str(10000+i) for i in range(257)]
    assert client.get("/command-center/summary").json()["open_tickets"] == 257


def test_definition_preview_is_non_mutating_and_authorized(fencing_client):
    client, set_actor = fencing_client
    set_actor(_local_actor())
    step = {"key": "first", "step": "First step", "queue": "it-hardware",
            "requires_approval": False, "action": "none"}
    before = client.get("/workflow-definitions").json()
    preview = client.post("/workflow-definitions/validate",
                          json={"request_type": "onboarding", "steps": [step]})
    assert preview.status_code == 200, preview.text
    assert preview.json()["steps"][0]["key"] == "first"
    assert len(preview.json()["checksum"]) == 64
    invalid = client.post("/workflow-definitions/validate",
                          json={"request_type": "onboarding", "steps": [{**step, "depends_on": ["first"]}]})
    assert invalid.status_code == 422
    assert client.get("/workflow-definitions").json() == before
    set_actor(_tenant_actor("tenant-a"))
    assert client.post("/workflow-definitions/validate",
                       json={"request_type": "onboarding", "steps": [step]}).status_code == 403


def test_console_delivery_visibility_redacts_destination_and_fences_tenant(fencing_client):
    client, set_actor = fencing_client
    with db.SessionLocal() as session:
        for ticket_id, tenant in [("950001", "tenant-a"), ("950002", "tenant-b")]:
            session.add(db.TicketRecord(ticket_id=ticket_id, requester_id=7, title="Delivery fixture",
                                       status="open", priority="normal", tenant_key=tenant))
            session.add(db.NotificationOutboxRecord(ticket_id=ticket_id, url="https://example.test/secret",
                payload_json='{"private":"fixture"}', status="failed", attempts=3, last_error="private error"))
        session.commit()
    set_actor(_tenant_actor("tenant-a"))
    response = client.get("/command-center/deliveries", params={"state": "failed"})
    assert response.status_code == 200, response.text
    assert len(response.json()) == 1
    row = response.json()[0]
    assert row["ticket_id"] == "950001"
    assert set(row) == {"id", "ticket_id", "status", "attempts", "created_at"}
    assert client.get("/command-center/deliveries", params={"state": "pending"}).json() == []
    set_actor(_tenant_actor("tenant-b"))
    assert client.get("/command-center/deliveries").json()[0]["ticket_id"] == "950002"


def test_trigger_generated_ticket_detail_and_triage_keep_tenant_fence(fencing_client):
    client, set_actor = fencing_client
    ticket_id = "trig-" + "a" * 59
    with db.SessionLocal() as session:
        session.add(db.TicketRecord(ticket_id=ticket_id, requester_id=7, title="Synthetic VPN issue",
                                    status="open", priority="normal", tenant_key="tenant-a"))
        session.commit()

    reader = FlowOpsTools(client)
    set_actor(_tenant_actor("tenant-a"))
    assert reader.list_tickets()[0]["ticket_id"] == ticket_id
    assert reader.get_ticket(ticket_id)["ticket_id"] == ticket_id
    assert "summary" in reader.triage_ticket(ticket_id)
    set_actor(_tenant_actor("tenant-b"))
    assert reader.list_tickets() == []
    assert client.get(f"/tickets/{ticket_id}").status_code == 404
    assert client.post(f"/tickets/{ticket_id}/ai-triage").status_code == 404
    with pytest.raises(FlowOpsToolError, match="404"):
        reader.get_ticket(ticket_id)
    with pytest.raises(FlowOpsToolError, match="404"):
        reader.triage_ticket(ticket_id)
