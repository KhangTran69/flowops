# FlowOps Command Center

Internal React operator console for the FastAPI backend. All console API calls
use the Express allowlist; the backend remains the authority for authentication,
role enforcement, tenant isolation and audit attribution.

## Local development (simulated integrations)

Use Node.js 22 and a running local FlowOps backend. The .env file is loaded by
Node, and Vite forwards /api to the loopback proxy.

```bash
cd command-center
npm ci
cp .env.example .env
# Set FLOWOPS_API_URL to your local backend.
# Explicit local demo only: FLOWOPS_COMMAND_CENTER_DEV=true
# Set FLOWOPS_API_TOKEN to the configured development token (or a dummy
# value if using the intentionally unprotected local backend).
npm run dev
```

Open the Vite address printed by npm. Do not expose the demo proxy or Vite
development server to untrusted networks. The demo proxy always binds to
127.0.0.1 and never accepts identity or role headers. DEV_USER_ROLE is an exact
local display/allowlist role, not an identity provider. Protected backend
credentials still determine actual backend access.

## Protected production configuration (release gate)

Production mode disables the demo credential and will fail closed without
a verified per-user identity. Set FLOWOPS_API_URL to the authenticated
backend, enable FLOWOPS_AUTH_REQUIRED and the existing Entra configuration,
and configure secure signed-session cookies if browser sessions are used.
Use HTTPS and a private trusted upstream connection.

The trusted gateway must supply each caller's own Authorization bearer
credential, or route existing backend login/session traffic on the same
origin so the signed flowops_ui_session cookie is available to the console.
The console itself does not implement an Entra interactive login flow.
A gateway must strip any client-supplied identity headers; the console ignores
X-User-Role, X-User-Email and X-Actor-Email and obtains the actor from
GET /command-center/session. Do not inject a shared service/admin bearer
token. The API checks the same caller again on every forwarded operation.
No production workforce browser release is authorized by this change.

```bash
npm ci
npm run build
node --test server/*.test.mjs
NODE_ENV=production npm start
```

Default proxy bind: 127.0.0.1:8787. HOST can be explicitly set in protected mode.
PORT overrides the port. SERVE_STATIC=true serves the build in non-production.
FLOWOPS_API_TOKEN is used only in explicitly enabled local demo mode.
Do not store credentials in committed files.

### Browser request boundary

POST /api/flowops requires application/json and X-FlowOps-Request: 1.
The proxy does not enable cross-origin requests. Session CSRF tokens are
obtained from the verified backend session, not caller-supplied headers.
Only the signed FlowOps cookie (or the caller's bearer) is forwarded.
The proxy rejects path traversal, refuses redirects, and applies an explicit
method/path allowlist. Network and identity verification failures are denied.

## API contracts

- Upstream POST /tickets keeps its existing positive ID and requester ID
  payload. POST /tickets/manual accepts a known numeric requester ID, title,
  description and optional contact email, and requires Idempotency-Key.
  Negative numeric ticket IDs are server-assigned and reserved for manual
  tickets; the contact email is descriptive, not an identity mapping.
- GET /tickets supports search, status, priority, queue, category, limit,
  offset and existing tenant enforcement. The console pages through matches.
- GET /tickets/{id} includes stored timestamps, resolution note, manual
  metadata, and up to 50 authorized ticket history events.
- GET /workflow-runs/{id} returns logical checklist items and separate
  execution attempts. Progress counts successful checklist completions.
- GET /workflow-definitions/{key}/diff?from=&to= compares immutable versions;
  definition operations remain global-admin-only.
- Request detail exposes POST /onboarding-requests/{id}/definition to authorized
  operators for a pinned request. Preview lists additions, removals, changes
  and current statuses. Applying requires confirmation and the original pinned
  version; a conflicting migration returns 409 and requires a new preview.
  Backend tenant, publication and execution-ledger checks still apply. A preview
  is informational and does not reserve a workflow or authorize its execution.
- POST /workflow-runs/{id}/steps/{item_id}/approve or /reject requires an
  administrator, a pending approval, an active run, and a reason.
- GET /command-center/summary provides tenant-scoped totals independent of
  list pagination. Recorded closures use the stored closed_at value and UTC
  day boundaries, rather than guessing from status.
- Typed frontend contracts live in src/lib/contracts.ts. The FastAPI
  OpenAPI schema is the authoritative contract.

## Validation

CI runs the Python test matrix, SQLite migration check, PostgreSQL integration
and reliability tests, npm ci, the TypeScript/Vite build, proxy syntax check,
and Node proxy security regressions. Browser keyboard/focus tests and the
actual production identity gateway must be validated before a release.
The backend's HTTP latency histogram is process-local; a multi-replica
deployment needs external scraping/aggregation.

## Operator-console parity (plan of record)

The React console is the operator console; the Jinja `/ui/*` pages are frozen
(no new features) and will be retired after parity lands. `/dashboard` and
the landing page stay server-rendered — they are monitoring surfaces, not
operator surfaces.

Coverage today (React pages: Approvals, Audit, Dashboard, Definitions,
DefinitionDetail, Deliveries, JobDetail, Jobs, Requests, RequestDetail,
Runs, RunDetail, Tickets, TicketDetail). Still Jinja-only, in port order by
operator value:

- [x] **Workflow jobs** (`/ui/workflow-jobs`, job detail) — queue health,
  retry/cancel controls, attempt history
  — ported 2026-11-28 (`/jobs`, `/jobs/:id`; typed `WorkflowJob` contract +
  runtime validation + browser-smoke journey incl. cancel; additive
  `payload`/`result`/lease fields on `WorkflowJobOut` so the console sees
  what the Jinja detail shows)
- [x] **Notifications / outbox** (`/ui/notifications`) — pending + dead-letter
  tables, requeue/retry actions
  — ported 2026-11-28 (Deliveries upgraded to the real `/notifications/
  pending|failed` APIs with destination/error columns, `Retry pending`
  operator action, and per-row admin `Requeue` with confirm; typed
  `NotificationDelivery` contract + runtime validation + browser-smoke
  journey seeding real dead-letter/pending fixtures)
- [x] **Analytics** (`/ui/analytics`) — summary cards, step bottlenecks,
  tenant/window filters
- [x] **Triggers** (`/ui/triggers`, trigger detail) — source metadata, trigger creation/update,
  delivery history and non-executing mapping preview. Secret creation/rotation remains in backend administration.
- [x] **Knowledge base** (`/ui/knowledge-base`) — read-only search and category filtering
- [ ] **Workforce module** (`/workforce/ui`) — local synthetic port covers overview,
  employees, requests/approvals, task list, asset assignment/history, simulated automation,
  reminders and audit. Task editing and simulated recovery are implemented; real-provider retry controls remain gated.
  Production browser release remains gated until real role/identity validation.

Every port must, in the same PR:

1. add the typed contract to `src/lib/contracts.ts` and runtime response
   validation (incompatible payloads are rejected, not rendered);
2. add a browser-smoke journey step covering the page's primary action;
3. keep the backend contract unchanged — the Jinja pages and the React
   console consume the same API, so this is a client swap, not a redesign.

Retirement rule: once the checklist is empty, hide `/ui/*` behind a feature
flag for one release, then delete the Jinja templates and their routes.
Apply the additive Alembic manual-ticket migration in a non-production
representative database first. No production deployment is part of this branch.


### Local workforce preview

Only set `FLOWOPS_COMMAND_CENTER_WORKFORCE_DEV=true` together with the existing
explicit loopback development proxy, local simulated backend, and
`DEV_USER_ROLE=admin`. Use synthetic records only. The proxy denies all
workforce paths in production, including when the flag is set. The new React
surface intentionally does not proxy integration callbacks, live delivery
retries or credential management. The existing backend continues to enforce
roles, manager ownership, tenant scope and state transitions. This local
journey is not evidence of production workforce role parity; the production
browser release gate remains open.

Workforce preview now supports task assignment, due dates, completion notes and status, draft employee changes, employee status, asset return notes and inventory status. Provisioning completion is restricted to automation outcomes; simulation requires the simulated adapter. Production browser access and real delivery retries remain disabled.

Workforce lifecycle follow-up adds employee profile edits and approval comments; existing role and tenant boundaries still apply. The API rejects cross-tenant draft transfers, serializes workforce state changes and rejects conflicting provider callbacks. Abandoned outbox claims consume the retry budget; live HTTP redirects are not accepted. A real provider-backed browser session remains a release prerequisite.

Protected browser tests now verify workforce proxy and route denial for the
signed synthetic operator. Workforce section navigation moves focus to the
new section heading; production identity remains gated. Manual keyboard and
screen-reader checks are still required. Failed automation retries must not
replace an active delivery lease.

Workforce request details and asset history move keyboard focus to their
heading and restore focus to the opening control when closed. The mobile
record layout stacks action forms at full available width. The synthetic
browser journey checks these keyboard interactions, a narrow-screen asset
history and page overflow. Manual screen-reader, zoom, and keyboard review
remain necessary; this does not release the production workforce browser.

The request creation dialog now uses typed fields and inline, focused error
feedback rather than a native alert; failed submissions retain their values
and idempotency key. The synthetic browser smoke exercises an invalid form,
offboarding creation, keyboard navigation and start/pause/resume/cancel of
its workflow run. This does not execute or validate live offboarding actions.

Local automation recovery now displays the next attempt and delivered
timestamps and exposes a confirmed retry for failed simulated delivery or
overdue callbacks. The proxy allows only the separate simulated recovery
endpoint, whose backend independently requires development mode, the simulated
adapter, appropriate workforce role and tenant scope, an eligible request and
no active lease. The unrestricted API retry route is not proxied. The browser
journey plants a failed synthetic event, retries it and completes simulated
provisioning. Protected-browser and API tests retain denial outside this
scope. Real provider recovery and production role parity remain gated.

Connector checkpoint parity: the trigger page now includes a redacted,
paginated status view and keyboard-operable recovery action for disabled
incremental sources. The proxy and API both require a global administrator.
The browser cannot read raw config or continuation tokens, enable sources,
poll providers, or invoke full-scan restart. Replaying an incomplete window
retains its watermark and event fingerprints. Production provider operation
still requires sandbox acceptance.


### Local legacy operator UI retirement rehearsal

Set `FLOWOPS_LEGACY_UI_REHEARSAL=1` on the development backend with all three adapters simulated. The backend rejects legacy `/ui` routes and points retained landing/dashboard operator links at the loopback React console (`FLOWOPS_LEGACY_UI_CONSOLE_ORIGIN`, default `http://127.0.0.1:8787`). The API, authentication, dashboard and separate workforce legacy routes remain available. Unset the flag to restore the default UI. The isolated browser job exercises React under this configuration. This is not a production cutover: actual retirement requires protected role parity, manual accessibility acceptance, staging validation and explicit approval.

For the isolated administrator preview, additionally set
`FLOWOPS_LEGACY_WORKFORCE_UI_REHEARSAL=1` alongside
`FLOWOPS_COMMAND_CENTER_DEV=true`, `FLOWOPS_COMMAND_CENTER_WORKFORCE_DEV=true`
and `DEV_USER_ROLE=admin` on the local backend and console. This hides
`/workforce/ui` and its subpaths, links retained navigation to React, and
keeps workforce API authorization unchanged. The isolated Chromium journey
runs with both legacy operator surfaces disabled. Unset only the workforce
flag to restore the workforce templates without restoring other legacy
operator routes. Production configuration is rejected; protected workforce
browser identity and manual accessibility acceptance are still required.

Workforce mutation forms have distinct accessible names, announce the busy
state, and focus an inline failure summary without clearing entered values.
The synthetic browser journey checks backend validation rejection and a
corrected retry. This is automated regression evidence, not a manual WCAG
audit or production workforce release.

Migration previews reject duplicate or contradictory step changes. Refreshing a
request after migration preserves its focused success announcement; a changed
pinned version invalidates an outstanding preview. Request-start and migration
controls require a verified administrator or operator session; the backend
continues to enforce the actual actor and tenant permissions.

The local workforce task list now exposes the existing server-side status,
assignee and overdue filters, resetting pagination on a filter change. The
automation page shows errors from the latest 100 audit entries, matching the
legacy page's bounded audit lookup. Recovery and request actions use the
shared keyboard-operable confirmation dialog; uncertain responses require
reviewing the refreshed record. Production workforce access is still gated.

Request detail parity follow-up adds the typed checklist (dependency join,
conditions, SLA, output), action-attempt history and the existing operator
pre-run approval endpoint. The React UI deliberately leaves manual execute,
completion and ChatOps links unported until their concurrency and role
semantics are reconciled. Failed runs are terminal in the backend. Both consoles now avoid presenting
resume or cancel controls for a failed run; React links to job review instead. Production workforce access and retirement gates remain unchanged.

The proxy attaches a fixed pre-run-only constraint to checklist approvals.
The API checks it under the same request lock as automatic run creation;
legacy direct API callers retain their existing transition semantics. The
browser cannot opt out of this guard.

The workforce request detail now renders the employee context, manager decision,
setup progress and task assignee/required fields semantically rather than as
raw approval JSON. Asset status filtering uses the existing authorized API and
resets pagination. The synthetic browser journey exercises these read paths.
