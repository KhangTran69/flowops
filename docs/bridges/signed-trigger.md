# Signed HR trigger bridge

Scope: a dedicated administrator-configured FlowOps webhook trigger for an
isolated tenant and a published onboarding definition. Use simulated adapters
until the real-provider gates have been independently accepted.

1. Create a tenant-scoped event source and rotate its secret through the
   existing administrator API. Store the signing credential in the bridge
   secret store; do not use it as the inbound HR authentication credential.
2. Configure trigger key `bridge-new-hire`, schedule kind `webhook`, target
   `onboarding_request`, and an approved published definition. Map:
   `employee_name` to `$event.data.name`, `employee_email` to
   `$event.data.email`, `department` to `$event.data.department`, and a fixed
   authorized numeric requester_id. The source determines tenant scope.
3. The authenticated producer sends the [shared event schema](../../flows/signed-hr-event.schema.json).
   Event IDs identify the original HR submission, not the bridge or attempt.
   No tenant, target URL, approval flag or requester identity is taken from
   input. An example uses synthetic data only:

   ```json
   {"event_id":"hr-demo-001","data":{"name":"Synthetic Hire","email":"hire@example.test","department":"IT"}}
   ```

4. n8n: import the inactive v2 Crypto workflow, bind distinct ingress and
   signing credentials, replace the fixed placeholder endpoint, and confirm
   redirect rejection and HTTPS validation. Do not store payloads or secrets in
   execution logs. Crypto node documentation:
   https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.crypto/
5. Power Automate and Rewst: bind an approved signing-runner integration with
   `FLOWOPS_BRIDGE_TRIGGER_URL` and `FLOWOPS_BRIDGE_TRIGGER_SECRET` set in its
   secret environment. Run `python -m scripts.bridge_trigger` with JSON stdin.
   The script prints only a receipt or a sanitized error. Local HTTP requires
   explicit loopback opt-in. Never pass secrets or HR JSON via command-line
   arguments. Use the reference workflow and export the native artifact from
   the configured workspace after acceptance; no native package is fabricated.
6. A 202 from the n8n bridge or runner exit 0 means FlowOps accepted or
   recognized a receipt. Confirm delivery status and created request via the
   authenticated operator views. Starting the workflow and completing
   approval-gated steps remain explicit authorized actions.
7. For uncertain delivery, inspect the receipt and job, then retry the same
   event ID with a fresh timestamp if appropriate. Exit 75 marks a transient
   or uncertain result; exit 2 is a stop/reconciliation condition. Never retry
   a failed/skipped receipt by inventing a new event ID. Do not log raw
   response bodies, signatures or secrets.

Sandbox acceptance: authenticated ingress rejects missing credentials;
same submission twice creates one delivery and request; different submission
IDs create separate requests; incorrect/expired signatures fail; redirect,
timeout, failed receipt and malformed input are not reported as accepted;
the resulting request is scoped to the source tenant and retains its
published definition and approval gates. Capture sanitized IDs, status,
platform/version and date; independently test each actual imported flow.
Offline tests validate the HTTP and flow logic, not native platform execution.

Run the complete offline bridge acceptance journey with
`pytest -q tests/test_triggers.py -k signed_bridge_journey`. It uses the same
runner signing/receipt code as the platform reference, the real FastAPI
webhook handler, committed database receipt, durable worker, tenant-scoped
operator start, and explicit human approval before the simulated action.
The test also rejects a bad signing credential, checks replay before and
after execution, and denies a cross-tenant workflow start. It does not run
an imported cloud-platform workflow or a real identity provider.

For ticket targets, new request identifiers derive from the complete
trigger/event identity and fit the existing 64-character ticket key.
Receipts already committed with historical ticket identifiers continue
returning those stored identifiers. Do not infer an external submission ID
from the ticket ID; use the original signed receipt to reconcile delivery.

Ticket listing now preserves numeric upstream order and then sorts opaque IDs
lexically, with deterministic pagination across SQLite and PostgreSQL and no
integer cast or overflow for 64-digit IDs. The concurrent ticket-target test
also exercises this operator read path.

### Private HTTP execution adapter

For platforms that cannot run a Python subprocess, the same signing runner
is available as a separate authenticated HTTP application. It is not mounted
on the main FlowOps API and is not enabled in Compose. Configure a dedicated
runner with the existing fixed trigger URL/signing credential and a distinct
managed `FLOWOPS_BRIDGE_INGRESS_TOKEN` (at least 32 characters). Start a
local rehearsal with:

```bash
uvicorn scripts.bridge_http:create_app --factory --host 127.0.0.1 --port 8790
```

The authorized platform sends the shared JSON schema to `POST /bridge/hr`
with its own bearer credential and application/json. For any remote access,
place the runner behind an approved private HTTPS gateway with restricted
network access and request rate limits. Bind the credential in the platform's
secret store, suppress request/response payload logging, and never expose the
signing credential to the platform. Use one fixed runner configuration per
source; the HTTP body cannot choose a destination or tenant.

HTTP 200 contains only the validated receipt. 401, 413, 415 and 422 mean
stop and correct authentication/input. 409 means operator reconciliation;
503 means an uncertain or transient delivery requiring reconciliation before
retrying with the same event ID. Do not enable blanket automatic retries.
The adapter does not start or approve a workflow. Offline tests use mocked
upstream transport and verify authentication, signature, replay, bounded input,
redirect rejection and uncertain outcomes. Native platform export, import,
credential binding and actual execution remain separate acceptance steps.

The HTTP adapter and command-line runner reject duplicate JSON object members
(including nested HR fields) and text that cannot be encoded as UTF-8 before
sending the event. A malformed upstream receipt, including duplicate fields
or a non-string replay status, is an uncertain result requiring reconciliation;
it must never be interpreted as a successful delivery or silently retried.

A new receipt contains only queued status and its positive delivery ID; a
replay contains its actual delivery status. The runner rejects non-finite
JSON and contradictory queued receipts as uncertain. The offline acceptance
journey also simulates a lost acknowledgment after FlowOps has committed the
receipt, then reconciles by replaying the identical event ID before running
the workflow. It must create exactly one durable job and request. Rewst's
native authoring preflight also rejects event IDs outside the shared ASCII
identity alphabet. Native execution still requires workspace acceptance.

The managed HTTP runner emits a normalized receipt with exactly the expected
fields. The Power Automate authoring response now retains the validated
replay delivery status instead of projecting it away, and its parser rejects
unexpected members. Rewst's receipt transition likewise rejects unknown
members. These are offline authoring improvements; the actual native exports
and workspace receipt behavior still require external acceptance.
