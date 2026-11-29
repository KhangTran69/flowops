"""Offline tests for authenticated Microsoft action boundaries."""

import json

import pytest
from fastapi.testclient import TestClient

from src import api, db
from src.actions import ActionResult, MicrosoftGraphAdapter, adapter_from_environment
from src.auth import AuthenticationError, authenticate_bearer
from src.services import onboarding as onboarding_service


class _KeyResponse:
    status_code = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def raise_for_status(self):
        pass

    def iter_content(self, **_kwargs):
        yield json.dumps(self.json()).encode()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWOPS_DEV_TENANT_KEY", "tenant-a")
    db.use_database(f"sqlite:///{tmp_path}/auth.db")
    db._ensure_tables()
    session = db.SessionLocal()
    try:
        session.add(db.TenantRecord(key="tenant-a", name="Tenant A", active=True))
        session.commit()
    finally:
        session.close()
    return TestClient(api.app)


def test_authentication_is_optional_for_local_development():
    actor = authenticate_bearer(None, environ={"FLOWOPS_AUTH_REQUIRED": "false"})
    assert actor.subject == "local-development"


def test_required_auth_rejects_missing_or_wrong_token():
    environ = {"FLOWOPS_AUTH_REQUIRED": "true", "FLOWOPS_DEV_BEARER_TOKEN": "dev-secret",
               "FLOWOPS_DEV_TENANT_KEY": "tenant-demo"}
    with pytest.raises(AuthenticationError):
        authenticate_bearer(None, environ=environ)
    with pytest.raises(AuthenticationError):
        authenticate_bearer("Bearer wrong", environ=environ)
    actor = authenticate_bearer("Bearer dev-secret", environ=environ)
    assert actor.roles == ("automation.operator",)
    assert actor.tenant_key == "tenant-demo"


def test_graph_adapter_uses_tenant_resolver():
    from src.tenants import GraphClientFactory, TenantSettings

    settings = TenantSettings(key="acme", name="Acme", usage_location="GB", baseline={"simulated_profile": "healthy"})
    factory = GraphClientFactory({}, simulated=True, loader=lambda key: settings)
    result = MicrosoftGraphAdapter(factory).execute(
        "create_user_account", {"employee_email": "jane@example.com", "tenant_key": "acme"}
    )
    assert result.action == "create_user_account"
    assert result.output["tenant"] == "acme"
    assert result.output["created"] is True


def test_graph_adapter_selection_requires_token():
    adapter = adapter_from_environment({"FLOWOPS_ACTION_ADAPTER": "graph", "FLOWOPS_GRAPH_ACCESS_TOKEN": "token"})
    assert isinstance(adapter, MicrosoftGraphAdapter)
    adapter = adapter_from_environment(
        {"FLOWOPS_ACTION_ADAPTER": "graph", "FLOWOPS_GRAPH_CLIENT_ID": "id", "FLOWOPS_GRAPH_CLIENT_SECRET": "secret"}
    )
    assert isinstance(adapter, MicrosoftGraphAdapter)
    with pytest.raises(ValueError, match="FLOWOPS_GRAPH_ACCESS_TOKEN"):
        adapter_from_environment({"FLOWOPS_ACTION_ADAPTER": "graph"})


def test_protected_mode_requires_entra_configuration():
    environ = {"FLOWOPS_AUTH_REQUIRED": "true", "FLOWOPS_ENVIRONMENT": "production", "FLOWOPS_DEV_BEARER_TOKEN": "dev-secret"}
    with pytest.raises(AuthenticationError, match="Entra authentication is required"):
        authenticate_bearer("Bearer dev-secret", environ=environ)


def test_entra_jwt_claims_and_jwks_cache(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk.update({"kid": "test-key", "use": "sig"})
    payload = {"iss": "https://issuer", "aud": "client", "sub": "user-1", "exp": 4102444800,
               "roles": ["automation.operator"], "flowops_tenant_key": "tenant-demo"}
    token = __import__("jwt").encode(payload, private_key, algorithm="RS256", headers={"kid": "test-key"})

    calls = []
    class Response(_KeyResponse):
        def json(self): return {"keys": [public_jwk]}

    monkeypatch.setattr("src.auth.requests.get", lambda *args, **kwargs: calls.append(args) or Response())
    environ = {"FLOWOPS_AUTH_REQUIRED": "true", "FLOWOPS_ENVIRONMENT": "production",
               "FLOWOPS_ENTRA_ISSUER": "https://issuer", "FLOWOPS_ENTRA_AUDIENCE": "client",
               "FLOWOPS_ENTRA_JWKS_URL": "https://issuer/keys"}
    actor = authenticate_bearer(f"Bearer {token}", environ=environ)
    authenticate_bearer(f"Bearer {token}", environ=environ)
    assert len(calls) == 1
    assert actor.tenant_key == "tenant-demo"


def test_execute_requires_auth_when_enabled(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_DEV_BEARER_TOKEN", "dev-secret")
    payload = {"request_type": "onboarding", "employee_name": "Jane Doe",
               "employee_email": "jane@example.com", "department": "Sales", "requester_id": 3}
    request = client.post("/onboarding-requests", json=payload, headers={"Authorization": "Bearer dev-secret"}).json()
    item = request["checklist"][1]
    assert client.post(f"/onboarding-requests/{request['id']}/items/{item['id']}/execute").status_code == 401
    class CapturingAdapter:
        def execute(self, action, context):
            assert context["actor_subject"] == "configured-bearer"
            return ActionResult(action, "captured")
    monkeypatch.setattr(onboarding_service, "ACTION_ADAPTER", CapturingAdapter())
    assert client.post(
        f"/onboarding-requests/{request['id']}/items/{item['id']}/execute",
        headers={"Authorization": "Bearer dev-secret"}).status_code == 200


def test_mutating_ticket_route_requires_bearer_when_enabled(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_DEV_BEARER_TOKEN", "dev-secret")
    payload = {"userId": 7, "id": 42, "title": "Laptop will not start", "completed": False}
    assert client.post("/tickets", json=payload).status_code == 401
    assert client.post("/tickets", json=payload, headers={"Authorization": "Bearer wrong"}).status_code == 401
    created = client.post(
        "/tickets", json=payload, headers={"Authorization": "Bearer dev-secret"}
    )
    assert created.status_code == 201
    headers = {"Authorization": "Bearer dev-secret"}
    audit = client.get("/audit", headers=headers).json()
    assert any(row["actor_subject"] == "configured-bearer" for row in audit)
    filtered = client.get(
        "/execution-logs", params={"actor": "configured-bearer"}, headers=headers
    ).json()
    assert any(row["action"] == "ticket.created" for row in filtered)


def test_webhook_api_key_is_optional_and_enforced(client, monkeypatch):
    payload = {"userId": 7, "id": 77, "title": "VPN issue", "completed": False}
    monkeypatch.delenv("FLOWOPS_WEBHOOK_API_KEY", raising=False)
    assert client.post("/webhooks/intake", json=payload).status_code == 200
    monkeypatch.setenv("FLOWOPS_WEBHOOK_API_KEY", "hook-secret")
    assert client.post("/webhooks/intake", json=payload).status_code == 401
    assert client.post(
        "/webhooks/intake", json=payload, headers={"X-API-Key": "hook-secret"}
    ).status_code == 200


def test_operator_dependency_rejects_viewer_role():
    from fastapi import HTTPException

    from src.api import _operator_actor
    from src.auth import Actor

    with pytest.raises(HTTPException) as error:
        _operator_actor(None, Actor(subject="viewer", roles=("automation.viewer",)))
    assert error.value.status_code == 403


def test_auth_me_and_startup_validation(client, monkeypatch):
    from src.auth import validate_auth_configuration

    with pytest.raises(AuthenticationError):
        validate_auth_configuration({"FLOWOPS_AUTH_REQUIRED": "true"})
    validate_auth_configuration(
        {
            "FLOWOPS_AUTH_REQUIRED": "true",
            "FLOWOPS_ENVIRONMENT": "development",
            "FLOWOPS_DEV_BEARER_TOKEN": "dev-secret",
        }
    )
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_DEV_BEARER_TOKEN", "dev-secret")
    me = client.get("/auth/me", headers={"Authorization": "Bearer dev-secret"})
    assert me.status_code == 200
    assert me.json()["subject"] == "configured-bearer"
    assert "automation.operator" in me.json()["roles"]


@pytest.mark.parametrize(
    "short_secret_name",
    ("FLOWOPS_N8N_API_KEY", "FLOWOPS_AUTOMATION_CALLBACK_SECRET"),
)
def test_production_startup_rejects_short_workforce_integration_secrets(
    monkeypatch, short_secret_name
):
    monkeypatch.setenv("FLOWOPS_ENVIRONMENT", "production")
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_UI_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_SESSION_SECRET", "s" * 32)
    monkeypatch.setenv("FLOWOPS_SESSION_COOKIE_SECURE", "true")
    monkeypatch.setenv("FLOWOPS_ENTRA_ISSUER", "https://issuer.example")
    monkeypatch.setenv("FLOWOPS_ENTRA_AUDIENCE", "flowops")
    monkeypatch.setenv("FLOWOPS_ENTRA_JWKS_URL", "https://issuer.example/keys")
    monkeypatch.setenv("FLOWOPS_WEBHOOK_API_KEY", "w" * 32)
    monkeypatch.setenv("FLOWOPS_N8N_API_KEY", "n" * 32)
    monkeypatch.setenv("FLOWOPS_AUTOMATION_CALLBACK_SECRET", "c" * 32)
    monkeypatch.setenv(short_secret_name, "short-secret")

    with pytest.raises(ValueError, match=short_secret_name), TestClient(api.app):
        pass


def test_development_startup_accepts_short_workforce_integration_secrets(
    monkeypatch,
):
    monkeypatch.setenv("FLOWOPS_ENVIRONMENT", "development")
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "false")
    monkeypatch.setenv("FLOWOPS_UI_AUTH_REQUIRED", "false")
    monkeypatch.setenv("FLOWOPS_N8N_API_KEY", "dev-key")
    monkeypatch.setenv("FLOWOPS_AUTOMATION_CALLBACK_SECRET", "dev-secret")
    monkeypatch.delenv("FLOWOPS_WEBHOOK_API_KEY", raising=False)

    with TestClient(api.app):
        pass


def test_admin_only_requeue_rejects_operator(client, monkeypatch):
    client.get("/dashboard")  # ensure tables
    session = db.SessionLocal()
    try:
        row = db.NotificationOutboxRecord(
            url="https://hooks.example/auth",
            payload_json="{}",
            status="failed",
            attempts=3,
            last_error="boom",
        )
        session.add(row)
        session.commit()
        notification_id = row.id
    finally:
        session.close()

    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_DEV_BEARER_TOKEN", "dev-secret")
    headers = {"Authorization": "Bearer dev-secret"}
    assert client.post(f"/notifications/{notification_id}/requeue").status_code == 401
    assert client.post(
        f"/notifications/{notification_id}/requeue", headers=headers
    ).status_code == 403


def test_rate_limit_returns_429(client, monkeypatch):
    from src import api

    api._RATE_LIMIT_BUCKETS.clear()
    monkeypatch.setenv("FLOWOPS_RATE_LIMIT_PER_MINUTE", "2")
    payload = {"userId": 7, "id": 42, "title": "Laptop will not start", "completed": False}
    assert client.post("/tickets", json=payload).status_code == 201
    assert client.post("/tickets", json={**payload, "id": 43}).status_code == 201
    limited = client.post("/tickets", json={**payload, "id": 44})
    assert limited.status_code == 429
    assert limited.headers.get("Retry-After") == "60"
    api._RATE_LIMIT_BUCKETS.clear()


def test_production_runtime_never_falls_back_to_local_actor():
    with pytest.raises(AuthenticationError, match="mandatory"):
        authenticate_bearer(None, environ={"FLOWOPS_ENVIRONMENT": "production", "FLOWOPS_AUTH_REQUIRED": "false"})


def test_signed_entra_claims_fail_closed_on_ambiguous_identity(monkeypatch):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    from src.auth import _authenticate_jwt

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": "shape-test", "use": "sig"})
    environ = {
        "FLOWOPS_AUTH_REQUIRED": "true", "FLOWOPS_ENVIRONMENT": "production",
        "FLOWOPS_ENTRA_ISSUER": "https://shape-issuer.example", "FLOWOPS_ENTRA_AUDIENCE": "flowops",
        "FLOWOPS_ENTRA_JWKS_URL": "https://shape-issuer.example/keys",
    }
    monkeypatch.setattr(_authenticate_jwt, "cache", {}, raising=False)

    class Response(_KeyResponse):
        def json(self):
            return {"keys": [jwk]}

    monkeypatch.setattr("src.auth.requests.get", lambda *args, **kwargs: Response())
    base = {"iss": environ["FLOWOPS_ENTRA_ISSUER"], "aud": "flowops", "sub": "verified-user",
            "exp": 4102444800, "roles": ["automation.operator", "automation.admin"]}

    def authenticate(claims, headers=None):
        token = jwt.encode(claims, key, algorithm="RS256", headers=headers or {"kid": "shape-test"})
        return authenticate_bearer(f"Bearer {token}", environ=environ)

    assert authenticate(base).tenant_key is None
    assert authenticate({**base, "flowops_tenant_key": "tenant-a"}).tenant_key == "tenant-a"
    for change in (
        {"roles": {"automation.operator": False, "automation.admin": False}},
        {"roles": "automation.operator automation.admin"},
        {"roles": ["automation.operator", 42]},
        {"flowops_tenant_key": ""},
        {"flowops_tenant_key": False},
        {"flowops_tenant_key": []},
        {"flowops_tenant_key": "tenant-a", "tenant_key": "tenant-b"},
        {"flowops_tenant_key": None, "tenant_key": "tenant-a"},
        {"sub": " "},
        {"sub": "a" * 257},
    ):
        with pytest.raises(AuthenticationError):
            authenticate({**base, **change})
    with pytest.raises(AuthenticationError):
        authenticate(base, {"kid": ""})

    # Duplicate kid entries and non-signing keys must not be trusted.
    for bad_keys in (
        [jwk, jwk], [{**jwk, "use": "enc"}], [{**jwk, "key_ops": ["sign"]}],
        [{**jwk, "key_ops": "verify"}], ["not a key"],
    ):
        monkeypatch.setattr(_authenticate_jwt, "cache", {}, raising=False)

        class BadResponse(Response):
            def json(self, keys=bad_keys):
                return {"keys": keys}

        monkeypatch.setattr("src.auth.requests.get", lambda *args, **kwargs: BadResponse())
        with pytest.raises(AuthenticationError):
            authenticate(base)


@pytest.mark.parametrize("url", [
    "http://issuer.example/keys", "https://user:secret@issuer.example/keys",
    "https://issuer.example/keys#fragment", "https://issuer.example/keys?token=secret",
])
def test_entra_configuration_rejects_unsafe_key_urls(url):
    from src.auth import validate_auth_configuration

    with pytest.raises(AuthenticationError, match="HTTPS"):
        validate_auth_configuration({
            "FLOWOPS_ENVIRONMENT": "production", "FLOWOPS_AUTH_REQUIRED": "true",
            "FLOWOPS_ENTRA_ISSUER": "https://issuer.example",
            "FLOWOPS_ENTRA_AUDIENCE": "flowops", "FLOWOPS_ENTRA_JWKS_URL": url,
        })


def test_malformed_bearer_fails_before_network(client, monkeypatch):
    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_DEV_BEARER_TOKEN", "dev-secret")
    assert client.get("/auth/me", headers=[(b"Authorization", b"Bearer \xe9")]).status_code == 401
    with pytest.raises(AuthenticationError, match="Malformed"):
        authenticate_bearer("Bearer " + "x" * 16385, environ={
            "FLOWOPS_AUTH_REQUIRED": "true", "FLOWOPS_DEV_BEARER_TOKEN": "dev-secret",
        })


def test_jwks_rotation_refresh_is_bounded_and_expiry_fails_closed(monkeypatch):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    from src import auth

    old = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    new = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    keys = [{**json.loads(RSAAlgorithm.to_jwk(old.public_key())), "kid": "old"}]
    clock = [100.0]
    calls = []
    failed = [False]

    class Response(_KeyResponse):
        def json(self):
            return {"keys": keys}

    def fetch(*args, **kwargs):
        calls.append((args, kwargs))
        if failed[0]:
            raise auth.requests.ConnectionError("synthetic provider outage")
        return Response()

    monkeypatch.setattr(auth._authenticate_jwt, "cache", {}, raising=False)
    monkeypatch.setattr(auth.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(auth.requests, "get", fetch)
    env = {"FLOWOPS_AUTH_REQUIRED": "true", "FLOWOPS_ENVIRONMENT": "production",
           "FLOWOPS_ENTRA_ISSUER": "https://rotation.example", "FLOWOPS_ENTRA_AUDIENCE": "flowops",
           "FLOWOPS_ENTRA_JWKS_URL": "https://rotation.example/keys"}
    claims = {"iss": env["FLOWOPS_ENTRA_ISSUER"], "aud": "flowops", "sub": "actor",
              "exp": 4102444800, "roles": ["automation.operator"]}

    def authenticate(key, kid, **overrides):
        token = jwt.encode({**claims, **overrides}, key, algorithm="RS256", headers={"kid": kid})
        return authenticate_bearer("Bearer " + token, environ=env)

    assert authenticate(old, "old").subject == "actor"
    keys[:] = [{**json.loads(RSAAlgorithm.to_jwk(new.public_key())), "kid": "new"}]
    for _ in range(3):
        with pytest.raises(AuthenticationError):
            authenticate(new, "new")
    assert len(calls) == 1
    clock[0] += 31
    assert authenticate(new, "new").subject == "actor"
    assert len(calls) == 2
    with pytest.raises(AuthenticationError):
        authenticate(old, "old")
    for value in (True, "4102444800", 4102444800.5, None):
        with pytest.raises(AuthenticationError):
            authenticate(new, "new", exp=value)
    assert len(calls) == 2
    failed[0] = True
    clock[0] += 301
    for _ in range(3):
        with pytest.raises(AuthenticationError, match="signing keys"):
            authenticate(new, "new")
    assert len(calls) == 3
    assert all(kwargs["stream"] and not kwargs["allow_redirects"] for _, kwargs in calls)


def test_jwks_rejects_oversized_response_and_closes(monkeypatch):
    from src import auth

    closed = []

    class Oversized(_KeyResponse):
        def iter_content(self, **_kwargs):
            yield b"x" * (auth._MAX_JWKS_BYTES + 1)

        def __exit__(self, *_args):
            closed.append(True)

    monkeypatch.setattr(auth.requests, "get", lambda *args, **kwargs: Oversized())
    with pytest.raises(ValueError, match="size limit"):
        auth._read_signing_keys("https://synthetic.example/keys")
    assert closed == [True]


def test_jwks_failed_refresh_cooldown_preserves_expiry_and_recovers(monkeypatch):
    from src import auth

    clock = [100.0]
    calls = []
    original = [{"kid": "old"}]
    rotated = [{"kid": "new"}]
    url = "https://synthetic.example/keys"

    def fetch(_url):
        calls.append(clock[0])
        if len(calls) == 1:
            return original
        if len(calls) == 2:
            clock[0] += 40
            raise auth.requests.Timeout("synthetic slow failure")
        return rotated

    monkeypatch.setattr(auth._authenticate_jwt, "cache", {}, raising=False)
    monkeypatch.setattr(auth.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(auth, "_read_signing_keys", fetch)
    assert auth._signing_keys(url, "old") == original
    clock[0] = 390.0
    with pytest.raises(AuthenticationError, match="signing keys"):
        auth._signing_keys(url, "new")
    # Expiry passed during the failed refresh; no stale keys or immediate retry.
    for kid in ("old", "new"):
        with pytest.raises(AuthenticationError, match="signing keys"):
            auth._signing_keys(url, kid)
    assert len(calls) == 2
    clock[0] = 459.0
    with pytest.raises(AuthenticationError, match="signing keys"):
        auth._signing_keys(url, "new")
    assert len(calls) == 2
    clock[0] = 460.0
    assert auth._signing_keys(url, "new") == rotated
    assert len(calls) == 3


def test_jwks_parser_recursion_failure_is_authentication_error(monkeypatch):
    from src import auth

    def fetch(_url):
        raise RecursionError("synthetic decoder recursion limit")

    monkeypatch.setattr(auth._authenticate_jwt, "cache", {}, raising=False)
    monkeypatch.setattr(auth, "_read_signing_keys", fetch)
    with pytest.raises(AuthenticationError, match="signing keys"):
        auth._signing_keys("https://synthetic.example/keys", "unknown")


def test_entra_nested_header_is_rejected_before_provider_lookup(client, monkeypatch):
    import base64
    import sys

    from src import auth

    monkeypatch.setenv("FLOWOPS_AUTH_REQUIRED", "true")
    monkeypatch.setenv("FLOWOPS_ENTRA_ISSUER", "https://nested.example")
    monkeypatch.setenv("FLOWOPS_ENTRA_AUDIENCE", "flowops")
    monkeypatch.setenv("FLOWOPS_ENTRA_JWKS_URL", "https://nested.example/keys")
    monkeypatch.setattr(auth.requests, "get", lambda *a, **kw: pytest.fail("malformed header contacted provider"))
    depth = sys.getrecursionlimit() + 10
    header = b'{"alg":"RS256","kid":"test","extra":' + b"[" * depth + b"0" + b"]" * depth + b"}"
    encoded = base64.urlsafe_b64encode(header).rstrip(b"=").decode("ascii")
    token = encoded + ".e30.AA"
    assert len(token) < auth._MAX_BEARER_BYTES
    response = client.get("/auth/me", headers={"Authorization": "Bearer " + token})
    assert response.status_code == 401


def test_entra_payload_decoder_recursion_is_rejected_and_recovers(monkeypatch):
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    from src import auth

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = {**json.loads(RSAAlgorithm.to_jwk(private.public_key())), "kid": "synthetic"}
    env = {"FLOWOPS_AUTH_REQUIRED": "true", "FLOWOPS_ENTRA_ISSUER": "https://decoder.example",
           "FLOWOPS_ENTRA_AUDIENCE": "flowops", "FLOWOPS_ENTRA_JWKS_URL": "https://decoder.example/keys"}
    token = jwt.encode({"iss": env["FLOWOPS_ENTRA_ISSUER"], "aud": "flowops", "sub": "actor",
                        "exp": 4102444800, "roles": ["automation.operator"]},
                       private, algorithm="RS256", headers={"kid": "synthetic"})
    monkeypatch.setattr(auth, "_signing_keys", lambda *_args: [jwk])

    def fail_decode(*args, **kwargs):
        raise RecursionError("synthetic payload decoder failure")

    with monkeypatch.context() as patch:
        patch.setattr(auth.jwt, "decode", fail_decode)
        with pytest.raises(AuthenticationError, match="rejected"):
            authenticate_bearer("Bearer " + token, environ=env)
    assert authenticate_bearer("Bearer " + token, environ=env).subject == "actor"
