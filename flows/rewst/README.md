# Rewst implementation blueprint

FlowOps is the durable API and audit boundary; Rewst is the visual
orchestration layer. This blueprint shows how the same automation maps to
Rewst blocks without pretending that a customer-specific Rewst export can be
portable between environments.

## New-starter workflow

| Rewst block | Configuration |
|---|---|
| Trigger: webhook | Receive the HR payload and require `request_id`, email, department, and tenant |
| Jinja transform | Normalize HR field names into the FlowOps onboarding schema |
| HTTP request | `POST /onboarding-requests` with `Idempotency-Key: rewst-hr-{{ request_id }}` |
| Branch | Stop and raise an incident if FlowOps returns a non-2xx response |
| Approval | Route privileged access steps to a human approval block |
| Subworkflow | Call the Graph/Exchange action subworkflow only after approval |
| PSA action | Create or update the ConnectWise ticket using the external link |
| Teams notification | Send the request ID, tenant, and result summary |
| Error handler | Capture the Rewst job ID and FlowOps correlation ID, then notify the on-call queue |

## Required reliability settings

- Make `request_id` the idempotency identity; never use a timestamp.
- Keep Graph, Exchange Online, and ConnectWise credentials in Rewst credential
  objects, not workflow variables or ticket notes.
- Add explicit branches for `401/403`, `404`, `409`, `429`, and `5xx`.
- Retry only transient failures and let FlowOps dead-letter permanent failures.
- Pass `tenant_key` through every subworkflow and validate it against the
  tenant registry before performing a write.
- Log the Rewst job ID alongside FlowOps' correlation ID.

## Migration approach

1. Start with the [`n8n`](../n8n/) exports as the functional reference.
2. Recreate the intake, onboarding, and nightly drift/error digest as Rewst
   subworkflows.
3. Keep business rules and idempotency in FlowOps so n8n, Power Automate, and
   Rewst behave consistently.
4. Run both platforms in shadow mode against simulated adapters.
5. Cut over one tenant at a time and retain the old workflow until the
   reliability and KPI reports match.

This separation is useful in an MSP: the platform-specific workflow can change
without duplicating the safety, audit, and multi-tenant rules in every tool.
The accompanying [`manifest.json`](manifest.json) is a sanitized,
import-oriented reference manifest. Rewst exports are workspace-specific, so
the native package must be exported from the configured Rewst workspace after
credentials and tenant variables are bound.


## Signed HR trigger bridge

The shared [signed bridge contract](../../docs/bridges/signed-trigger.md) supplies an
authenticated intake path, stable event identity, durable receipt and explicit
recovery behavior. Configure a dedicated tenant-scoped source and a published
definition in an isolated simulated environment first. The bridge creates a
request pinned to that definition; a separately authorized operator starts its
workflow and handles approvals. A queued receipt is not workflow completion.

The `signed-hr-trigger.json` reference invokes the included executable signing
runner from a trusted Rewst integration environment. Bind credential objects
and the approved runner; route its exit status as described. Do not pretend
this reference manifest is a native Rewst workspace export.

For a managed HTTP action, use the separate private runner adapter described in
the shared bridge contract. Bind the fixed HTTPS runner URL and distinct ingress
credential; map the original HR event ID and shared JSON fields without shell
interpolation. Branch on 200 (validated receipt), 409 (reconcile), 503
(uncertain), and input/authentication failures. Keep automatic retry disabled
until a reconciled same-event retry is appropriate. The reference JSON documents
this mapping; it is not an imported or executed native workflow.

### Workflow builder task definition

The [builder fields](signed-hr-trigger.builder.json) specify the disabled Core Webhook trigger and Core HTTP
Request task. Configure POST only, a managed distinct producer secret in the
Secret key setting, and reject missing or incorrect x-rewst-secret values.
The trigger returns a Rewst intake acknowledgment, not a FlowOps receipt;
check the workflow result independently. The native request context places
the original input at CTX.body. The [input condition](event-valid.jinja)
rejects malformed envelopes before submission and forwards the complete body
without dropping unexpected fields; the bridge still validates field values.
The [receipt condition](receipt-accepted.jinja) is executable
Jinja for the normalized HTTP task result. Use a restricted organization and
an authenticated producer through the approved ingress integration. Bind a
managed credential, disable redirects and automatic retry, hide task input
and output containing HR data or credentials, and verify the actual result
shape in the isolated workspace before enabling the transition. Route any
failed task or false condition to stop/reconcile; do not start a second
workflow or issue a new event ID on failure. Export the native bundle from
that workspace only after the shared acceptance checks pass.

References: https://docs.rewst.help/documentation/automations/actions-in-rewst/core-actions
and https://docs.rewst.help/documentation/automations/workflows/task-transitions.
