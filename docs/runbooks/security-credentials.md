# Security and credentials runbook

## Storage and rotation

Do not store raw credentials in database config JSON or source control. Tenant
rows store a `credential_ref`; runtime settings resolve names such as
`FLOWOPS_TENANT_<REF>_GRAPH_CLIENT_SECRET` from the environment/secret manager.
Rotate Graph, ConnectWise, MCP, webhook, and RPA secrets by updating the
secret store and restarting workers as needed. Verify the old credential is
revoked after a successful smoke test.

## Least privilege

Use the smallest Microsoft Graph scopes, tenant-specific ConnectWise keys,
dedicated webhook secrets, and a dedicated MCP bearer token. Keep
`FLOWOPS_MCP_ALLOW_WRITES=false` unless an explicitly reviewed agent needs
write tools.

## Authentication and audit

Local demos default to simulated adapters and disabled auth. Production-like
deployments should set `FLOWOPS_AUTH_REQUIRED=true` and
`FLOWOPS_UI_AUTH_REQUIRED=true`, configure Entra/bearer validation, and use
secure session cookies. Every operator action should retain actor attribution,
correlation ID, and an audit/execution log entry.

## Entra signing-key rotation and outage response

Pin the operator-approved HTTPS issuer, resource audience and signing-key
endpoint; verify the configured tenant and role mapping with a real test
registration before enabling protected browser access. The bearer verifier
accepts only RS256 with a bounded key identifier and integer JWT time claims.
The signing-key response is bounded to 256 KiB and 100 keys, redirects are
rejected, and the process caches keys for at most five minutes. An unknown
key ID can trigger a refresh no more than once every 30 seconds per process;
expired keys are not accepted during an outage. Failed refreshes start their
cooldown when the attempt finishes, without extending the original key expiry.
Signing keys with declared operations must permit verification. Known keys can remain valid
until cache expiry; this is not immediate provider-side revocation.

On rotation failure verify issuer/audience and TLS, inspect provider health
and the approved JWKS endpoint, and allow the bounded refresh interval.
Do not disable signature checks or substitute development credentials.
Offline RSA fixtures test rotation and failure behavior but do not establish
live Entra authentication. The browser issuer remains development-only.
