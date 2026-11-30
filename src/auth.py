"""Authentication boundary for protected automation actions."""

import json
import os
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import jwt
import requests


@dataclass(frozen=True)
class Actor:
    subject: str
    roles: tuple[str, ...]
    source: str = "local"  # local | bearer | session
    tenant_key: str | None = None


_JWKS_LOCK = threading.Lock()
_JWKS_TTL = 300
_JWKS_REFRESH_INTERVAL = 30
_MAX_JWKS_BYTES = 256 * 1024
_MAX_BEARER_BYTES = 16384
_MAX_JWT_HEADER_DEPTH = 32


class AuthenticationError(ValueError):
    """Raised when a protected action has no valid bearer token."""


def _roles(claims: dict[str, Any]) -> tuple[str, ...]:
    # Entra application roles are an array; delegated scopes are a string.
    # Never treat dictionary keys or coerced numbers as granted permissions.
    if "roles" in claims:
        values = claims["roles"]
        if not isinstance(values, list) or any(
            not isinstance(value, str) or not value or value != value.strip() for value in values
        ):
            raise AuthenticationError("Invalid bearer roles claim.")
        return tuple(values)
    scopes = claims.get("scp", "")
    if not isinstance(scopes, str):
        raise AuthenticationError("Invalid bearer scope claim.")
    return tuple(scopes.split())


def _identity_subject(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 256:
        raise AuthenticationError("Invalid identity subject.")
    return value


def _identity_tenant(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 64:
        raise AuthenticationError("Invalid identity tenant.")
    return value


def _validate_entra_urls(issuer: str, jwks_url: str) -> None:
    for label, value in (("issuer", issuer), ("JWKS URL", jwks_url)):
        try:
            parsed = urlsplit(value)
            valid = (parsed.scheme == "https" and bool(parsed.hostname)
                     and parsed.username is None and parsed.password is None
                     and not parsed.fragment and not parsed.query
                     and not any(char.isspace() for char in value))
        except ValueError:
            valid = False
        if not valid:
            raise AuthenticationError(f"Entra {label} must be a trusted HTTPS URL.")


def _read_signing_keys(url: str) -> list[dict[str, Any]]:
    with requests.get(url, timeout=5, allow_redirects=False, stream=True) as response:
        response.raise_for_status()
        if not 200 <= response.status_code < 300:
            raise ValueError("Signing key response was not successful.")
        body = bytearray()
        for chunk in response.iter_content(chunk_size=16384):
            if len(body) + len(chunk) > _MAX_JWKS_BYTES:
                raise ValueError("Signing key response exceeds size limit.")
            body.extend(chunk)
        payload = json.loads(body)
    keys = payload["keys"]
    if not isinstance(keys, list) or not 1 <= len(keys) <= 100 or not all(isinstance(item, dict) for item in keys):
        raise ValueError("Malformed signing key set.")
    return keys


def _signing_keys(url: str, kid: str) -> list[dict[str, Any]]:
    # One bounded refresh per configured endpoint and process, even if many
    # callers submit unknown key IDs. Known cached keys expire normally.
    with _JWKS_LOCK:
        cache = _authenticate_jwt.__dict__.setdefault("cache", {})
        now = time.monotonic()
        keys, expires, retry_after = cache.get(url, (None, 0, 0))
        fresh = keys is not None and now < expires
        if fresh and any(item.get("kid") == kid for item in keys):
            return keys
        if now < retry_after:
            if fresh:
                return keys
            raise AuthenticationError("Unable to retrieve Entra signing keys.")
        cache[url] = (keys, expires, now + _JWKS_REFRESH_INTERVAL)
        try:
            keys = _read_signing_keys(url)
        except (requests.RequestException, KeyError, TypeError, ValueError, RecursionError) as error:
            # A slow failed refresh must not consume its own retry cooldown.
            # Preserve the original expiry; an outage never extends key trust.
            cache[url] = (keys, expires, time.monotonic() + _JWKS_REFRESH_INTERVAL)
            raise AuthenticationError("Unable to retrieve Entra signing keys.") from error
        now = time.monotonic()
        cache[url] = (keys, now + _JWKS_TTL, now + _JWKS_REFRESH_INTERVAL)
        return keys


def _authenticate_jwt(token: str, values: dict[str, str]) -> Actor:
    issuer = values.get("FLOWOPS_ENTRA_ISSUER")
    audience = values.get("FLOWOPS_ENTRA_AUDIENCE")
    jwks_url = values.get("FLOWOPS_ENTRA_JWKS_URL")
    required_role = values.get("FLOWOPS_ENTRA_REQUIRED_ROLE", "automation.operator")
    if not issuer or not audience or not jwks_url:
        raise AuthenticationError("Entra issuer, audience, and JWKS URL are required.")

    _validate_entra_urls(issuer, jwks_url)
    try:
        header = jwt.get_unverified_header(token)
        # Keep header validation bounded independently of the JSON decoder's
        # platform-specific recursion limit. No provider lookup for this input.
        pending = [(header, 0)]
        while pending:
            value, depth = pending.pop()
            if depth > _MAX_JWT_HEADER_DEPTH:
                raise ValueError("Signing header nesting exceeds limit.")
            if isinstance(value, dict):
                pending.extend((item, depth + 1) for item in value.values())
            elif isinstance(value, list):
                pending.extend((item, depth + 1) for item in value)
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid or len(kid) > 256 or header.get("alg") != "RS256":
            raise ValueError("Missing key identifier or unsupported algorithm.")
        keys = _signing_keys(jwks_url, kid)
        matches = [item for item in keys if item.get("kid") == kid]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous signing key.")
        key_data = matches[0]
        if key_data.get("kty") != "RSA" or key_data.get("use", "sig") != "sig" or key_data.get("alg", "RS256") != "RS256":
            raise ValueError("Unexpected signing key type or purpose.")
        if "key_ops" in key_data:
            operations = key_data["key_ops"]
            if not isinstance(operations, list) or "verify" not in operations:
                raise ValueError("Signing key does not permit verification.")
        key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(key_data))
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=audience,
            issuer=issuer,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except AuthenticationError:
        raise
    except (jwt.PyJWTError, StopIteration, TypeError, ValueError, OverflowError, RecursionError) as error:
        raise AuthenticationError("Entra bearer token was rejected.") from error

    for name in ("exp", "iat", "nbf"):
        if name in claims and type(claims[name]) is not int:
            raise AuthenticationError("Invalid bearer time claim.")
    roles = _roles(claims)
    if required_role and required_role not in roles:
        raise AuthenticationError("Bearer token lacks the required automation role.")
    tenant_keys = [_identity_tenant(claims[key]) for key in ("flowops_tenant_key", "tenant_key") if key in claims]
    if len(set(tenant_keys)) > 1:
        raise AuthenticationError("Conflicting bearer tenant claims.")
    return Actor(subject=_identity_subject(claims["sub"]), roles=roles,
                 tenant_key=tenant_keys[0] if tenant_keys else None)


def validate_auth_configuration(
    environ: dict[str, str] | None = None,
) -> None:
    """Fail fast when protected mode lacks a usable credential source."""
    values = environ if environ is not None else os.environ
    environment = values.get("FLOWOPS_ENVIRONMENT", "development").lower()
    auth_required = values.get("FLOWOPS_AUTH_REQUIRED", "false").lower() == "true"
    if environment != "development" and not auth_required:
        raise AuthenticationError(
            "FLOWOPS_AUTH_REQUIRED=true is mandatory outside development."
        )
    if not auth_required:
        return
    if values.get("FLOWOPS_ENTRA_ISSUER"):
        if not values.get("FLOWOPS_ENTRA_AUDIENCE") or not values.get(
            "FLOWOPS_ENTRA_JWKS_URL"
        ):
            raise AuthenticationError(
                "Entra issuer, audience, and JWKS URL must all be configured."
            )
        _validate_entra_urls(values["FLOWOPS_ENTRA_ISSUER"], values["FLOWOPS_ENTRA_JWKS_URL"])
        return
    if environment == "development" and values.get("FLOWOPS_DEV_BEARER_TOKEN"):
        return
    raise AuthenticationError(
        "Protected mode requires Entra configuration or a development bearer token."
    )


def authenticate_bearer(
    authorization: str | None, *, environ: dict[str, str] | None = None
) -> Actor:
    """Validate Entra JWTs in protected mode, with an explicit local fallback."""
    values = environ if environ is not None else os.environ
    environment = values.get("FLOWOPS_ENVIRONMENT", "development").lower()
    if values.get("FLOWOPS_AUTH_REQUIRED", "false").lower() != "true":
        if environment != "development":
            raise AuthenticationError("Authentication is mandatory outside development.")
        return Actor(
            subject="local-development",
            roles=("automation.operator", "automation.admin"),
        )
    if not authorization or not authorization.startswith("Bearer "):
        raise AuthenticationError("Bearer authentication is required.")
    token = authorization.removeprefix("Bearer ")
    if not token or len(token) > _MAX_BEARER_BYTES or not token.isascii() or any(char.isspace() for char in token):
        raise AuthenticationError("Malformed bearer token.")
    if values.get("FLOWOPS_ENTRA_ISSUER"):
        return _authenticate_jwt(token, values)
    expected = values.get("FLOWOPS_DEV_BEARER_TOKEN")
    if (
        environment == "development"
        and expected
        and secrets.compare_digest(token.encode(), expected.encode())
    ):
        return Actor(subject="configured-bearer", roles=("automation.operator",),
                     tenant_key=values.get("FLOWOPS_DEV_TENANT_KEY") or None)
    raise AuthenticationError("Entra authentication is required in protected mode.")
