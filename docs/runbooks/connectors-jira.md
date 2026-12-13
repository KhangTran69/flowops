# Jira Cloud connector setup

Use an isolated project and a least-privilege integration account with read access to the intended issues. Set its timezone to UTC before incremental mode. Configure the exact HTTPS host in the tenant allowlist and the managed API-token environment reference (global: FLOWOPS_CONNECTOR_JIRA_API_TOKEN; tenant: FLOWOPS_TENANT_<KEY>_CONNECTOR_JIRA_API_TOKEN). Store the token only in the secret store. Set base_url, email, api_token_env and a project-scoped jql filter. Create disabled and review trigger predicates. For incremental mode follow [connector-delivery.md](connector-delivery.md); use a filter without ORDER BY.

Sandbox acceptance: verify matching and excluded projects, timestamp interpretation, paginated searches, equal-minute revisions, failed-page replay, credential revocation and rotation, and out-of-range responses. Compare observed revisions to provider records without logging tokens or raw PII. Confirm disable and restart behavior before enabling real triggers. CI uses mocked pages, not a live provider.

Provider reference: https://support.atlassian.com/jira-software-cloud/docs/jql-fields/

The offline expired-token regression exercises the actual Jira adapter through
mocked HTTP pages and the real disabled-window recovery endpoint: a provider
400 preserves the incomplete bounds, restart removes only the token, replay
keeps earlier revisions unique, and the next overlapping window accepts a
late revision and a revision at the previous exclusive upper boundary. This
is a reproducible contract test, not live Jira acceptance.
