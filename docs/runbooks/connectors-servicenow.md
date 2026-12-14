# ServiceNow connector setup

Use a non-production instance and an integration account restricted to reading the intended incident records and revision fields. Set the provider account timezone to UTC. Allowlist the instance HTTPS host for the tenant. Use managed username_env and password_env references (FLOWOPS_CONNECTOR_SERVICENOW_USERNAME and FLOWOPS_CONNECTOR_SERVICENOW_PASSWORD, or their FLOWOPS_TENANT_<KEY>_CONNECTOR_ equivalents). Store credentials in the secret store, not connector config. Create disabled with instance_url and the two references. Follow [connector-delivery.md](connector-delivery.md) for opt-in incremental mode.

Sandbox acceptance: verify sys_id ordering, sys_updated_on UTC values, sys_mod_count visibility, actual ACL filtering, short and empty pages, timestamp ties, page replay and credential failure. Compare stored revision identities and expected incident records. Do not interpret an ACL-limited result as evidence of completeness. CI uses mocked pages.

Provider reference: https://www.servicenow.com/docs/r/api-reference/rest-api-explorer/c_RESTAPI.html

The offline adapter also accepts both linked reference objects and raw
reference values for assigned_to, including empty assignments, without
breaking incremental pages. Verify actual reference/ACL behavior in the
approved instance. Table API reference:
https://www.servicenow.com/docs/r/api-reference/rest-apis/c_TableAPI.html
