# FlowOps

[![CI](https://github.com/KhangTran69/flowops/actions/workflows/ci.yml/badge.svg)](https://github.com/KhangTran69/flowops/actions/workflows/ci.yml)

FlowOps is an IT workflow automation platform. It receives support tickets and onboarding/offboarding requests, validates their data, classifies and routes them according to business rules, persists records, logs every workflow execution, and exposes a monitoring dashboard.

The Employee Onboarding and IT Asset Management module adds employee records, assigned-manager approvals, IT setup tasks, equipment assignments and history, role-scoped operator pages, and an n8n-ready transactional outbox. Start at `/workforce/ui`; see [the setup, security, API, n8n, and portfolio demo guide](docs/workforce.md).

> **MSP automation highlights:** [job alignment](docs/job-alignment.md) · [integrations guide](docs/integrations.md) · [Power Automate bridge](docs/bridges/power-automate.md) · [Make/Rewst/Zapier bridge](docs/bridges/make-rewst-zapier.md) · [RPA bridge](docs/rpa-bridge.md) · [MCP connectors](docs/mcp.md) · [AI agents](docs/ai-agents.md) · [automation library](docs/automation-library.md) · [security credentials](docs/runbooks/security-credentials.md) · [multi-tenant GDAP](docs/runbooks/multi-tenant-gdap.md) · [Power Automate artifacts](flows/power-automate/) · [Rewst blueprint](flows/rewst/) · [n8n workflows](flows/n8n/) · [SQL reports](sql/reporting_queries.sql) · [runbooks](docs/runbooks/).

> ⚠️ **This is a learning prototype, not a production ticketing system.** Sample data comes from [JSONPlaceholder](https://jsonplaceholder.typicode.com/), a free fake REST API. These are **simulated** tickets, not real IT support requests.

## Long-term vision

1. **Automated ticket management** — users submit IT issues; the system classifies tickets, assigns priority, routes them to the appropriate support queue, and sends notifications automatically.
2. **Employee onboarding and offboarding** — a manager submits a request; the system generates a checklist for accounts, equipment, software access, and approvals, then tracks completion.
3. **AI support agent** — an AI model summarizes ticket history, suggests solutions from a knowledge base, and recommends actions; sensitive actions always require human approval.
4. **Automation monitoring dashboard** — track successful and failed workflow runs, processing time, tickets handled automatically, and estimated staff time saved.

## Five-minute job-relevant demo

1. Start the API with `uvicorn src.api:app --reload`.
2. Submit a ticket or HR onboarding request through the API docs at `/docs`.
3. Show the idempotent request, approval gate, worker job, and audit event.
4. Open `/dashboard` and `/reports/summary` to show reliability and time-saved KPIs.
5. Compare the same workflow's [n8n export](flows/n8n/), [Power Automate build](flows/power-automate/), and [Rewst blueprint](flows/rewst/).

The platform-specific layer is deliberately thin. FlowOps owns validation,
tenant scoping, idempotency, auditability, and error semantics so a workflow
can move between automation tools without changing the safety model.

## Live demo

A public demo stack (deployed with [deploy/fly.toml](deploy/fly.toml), see
[deploy/README.md](deploy/README.md)) is planned for this release series;
the URL will be placed here when it is live.

Until then, everything below renders from a local seeded stack —
`docker compose up -d --wait && docker compose exec app python -m
scripts.seed_demo` — and the screenshots in
[docs/assets/](docs/assets/) were captured from exactly that stack by
[scripts/capture_demo_screenshots.py](scripts/capture_demo_screenshots.py):

| Screenshot | What it shows |
| --- | --- |
| [landing](docs/assets/landing.png) | `/` — live counts and API status |
| [dashboard](docs/assets/dashboard.png) | `/dashboard` — run health, routing mix, notification state |
| [tickets](docs/assets/tickets.png) | `/ui/tickets` — classified, routed, searchable ticket list |
| [approval-journey](docs/assets/approval-journey.png) | A paused onboarding run waiting on a human approval gate |
| [analytics](docs/assets/analytics.png) | `/ui/analytics` — runs by status, approvals, SLA timers, bottlenecks |
| [console-runs](docs/assets/console-runs.png) | React command center — workflow runs |
| [console-definitions](docs/assets/console-definitions.png) | React command center — versioned workflow definitions |

The sixty-second version: a ticket arrives and is classified and routed by
rule; an HR webhook fires a trigger that creates a versioned DAG run; a
durable worker executes steps while approval-gated steps wait for an
operator; a breached SLA re-queues a step to the escalation queue and
notifies; every one of those actions lands in the audit trail and the
analytics. Run it yourself with `FLOWOPS_DISPOSABLE_DEMO=1 ./scripts/demo_smoke.sh --journey`
(see [docs/portfolio-demo.md](docs/portfolio-demo.md)).

## What is implemented

| Milestone | Status | What it delivers |
|---|---|---|
| v0.1 Ticket Intake Processor (CLI) | ✅ | Fetch a JSONPlaceholder todo, validate strictly, normalize, save `data/ticket.json` |
| v0.2 Ticket Intake API | ✅ | `POST /tickets` with strict request validation, ticket store, GET endpoints |
| v0.3 Persistence + execution logs | ✅ | SQLAlchemy models (`sqlite` default, PostgreSQL via `FLOWOPS_DATABASE_URL`), every run logged |
| v0.4 Routing + notifications + webhooks | ✅ | Rule-based category/priority/queue routing, outbound webhook with retries, n8n-style bulk intake |
| v0.5 Onboarding workflows + idempotency | ✅ | Onboarding/offboarding checklists with approval gates, fenced `Idempotency-Key` support for tickets and onboarding, delivery retries |
| v1.0-preview Monitoring dashboard | ✅ | `/dashboard`: run success/failure, durations, queue/priority breakdowns, est. time saved |
| v1.0 Reliability: fenced idempotency | ✅ | Per-claim owner tokens prevent a stale request from finalizing or deleting a takeover reservation |
| v1.0 Reliability: dead-letter retries | ✅ | Exhausted outbox deliveries become `failed`; operators can inspect and requeue them |
| v1.0 UI: operator console | ✅ | Jinja2 templates, responsive dashboard, onboarding/outbox pages, theme toggle, inline actions |
| v1.0 Reliability: durable workflow jobs | ✅ | Leased worker queue with retries, dead-letter, operator retry/cancel |
| v1.0 Security: auth, roles, audit | ✅ | Optional bearer/Entra auth, role checks, webhook API key, actor attribution |
| v1.1 Secure operator console | ✅ | Signed session login, CSRF-protected UI actions, role-aware controls, login/logout audit |
| v1.1 Workflow DAG engine | ✅ | Step dependencies, blocked/cascade states, output piping, signed single-use ChatOps approvals |
| v1.2 Workflow orchestrator | ✅ | DB-backed run/step/event ledger, leased scheduler, parallel ready steps, pause/resume/cancel, DAG metrics |
| v1.3 Versioned definitions | ✅ | Immutable workflow versions, safe predicates, all/any joins, SLA timers, runtime migration |
| v0.6.1 Offboarding completion ledger | ✅ | Admin-only, claim-before-execute, idempotent replay, stale-claim takeover, ledger-backed offboarding |
| v1.0 Operations: readiness, metrics, migrations | ✅ | `/ready`, `/metrics`, correlation IDs, Alembic baseline, container migration entrypoint |
| v1.0 CI + Docker | ✅ | GitHub Actions runs pytest, a Docker Compose API + PostgreSQL smoke test, and PostgreSQL reliability tests |
| v0.6 Microsoft 365 actions | ✅ | Real Microsoft Graph client (OAuth2 client credentials, OData `$filter`, `@odata.nextLink`, 429 `Retry-After`) and Exchange Online PowerShell for steps Graph can't do. Tested offline; live use needs tenant credentials |
| v1.4 Multi-tenant (GDAP) | ✅ | Tenant registry, per-tenant credentials and licence/usage-location config, cross-tenant config-drift check |
| v1.4 PSA + AI integrations | ✅ | ConnectWise Manage client (conditions, PATCH, notes, time entries) with idempotent ticket sync; Claude provider; MCP server for AI agents |
| v1.5 RPA adapter | ✅ | First-class webhook adapter for UiPath/Automation Anywhere/Blue Prism-style bots with bot routing, idempotency propagation, and secret headers |
| v1.5 Operational analytics | ✅ | Tenant-scoped run analytics, step bottlenecks, SLA breach/risk reporting, and stale workflow heartbeat detection |
| v1.4 n8n + SQL reporting + runbooks | ✅ | Exported n8n workflows, SQL KPI views + PostgreSQL function, plain-English runbooks for non-technical staff |
| v0.7 AI support agent | ✅ | Simulated AI triage, KB search, suggest-only recommendations, human-approved apply gate |

## Technology stack

- Python 3.10+
- FastAPI + Uvicorn — API and server
- Pydantic — strict request validation
- SQLAlchemy 2.0 — persistence (SQLite locally, PostgreSQL-ready)
- `requests` — HTTP client (CLI fetch, webhook delivery)
- `pytest` + `httpx` — offline test suite
- `psycopg` — PostgreSQL driver for the optional container deployment

## Project structure

```text
flowops/
├── src/
│   ├── ticket_processor.py   # v0.1 CLI: fetch, validate, normalize, save
│   ├── api.py                # FastAPI app: intake, routing, onboarding, dashboard
│   ├── db.py                 # SQLAlchemy models, session management, logging helper
│   ├── routing.py            # pure classification/priority/queue rules
│   ├── notify.py             # webhook delivery with exponential-backoff retries
│   ├── onboarding.py         # checklist templates
│   ├── jobs.py               # durable workflow queue: enqueue, lease, retry, cancel
│   ├── worker.py             # leased worker process for onboarding actions
│   ├── outbox.py             # leased outbox claim/finalize helpers
│   ├── outbox_worker.py      # automatic notification dispatcher
│   ├── auth.py               # bearer/Entra auth and role helpers
│   ├── ui_session.py         # signed UI sessions, cookie flags, and CSRF helpers
│   ├── ai_agent.py           # simulated AI agent, KB search, OpenAI-compatible + Claude providers
│   ├── schemas.py / deps.py  # Pydantic models and shared auth/rate-limit dependencies
│   ├── actions.py            # action-adapter boundary: simulated, Graph, Power Automate, PowerShell, RPA dispatch
│   ├── idempotency.py        # fenced Idempotency-Key claim/replay/cleanup protocol (tickets + onboarding)
│   ├── workflow.py           # graph-to-rows bridge: apply_graph_transitions, output piping
│   ├── definitions.py        # versioned workflow definitions with checksums (v1.3)
│   ├── expressions.py        # hand-written safe predicate evaluator (no eval)
│   ├── chatops.py            # HMAC-signed single-use ChatOps approve/reject tokens (v1.1)
│   ├── triggers.py           # event-driven trigger scheduler + signed webhook verification (v1.4)
│   ├── connectors.py         # source connectors (Jira/ServiceNow/Slack/Teams/generic) + trigger rules (v1.4)
│   ├── analytics.py          # run analytics, step bottlenecks, SLA breach/risk reporting (v1.5)
│   ├── metrics.py            # in-process counters behind /metrics
│   ├── logging_config.py     # central logging setup for services
│   ├── m365_simulator.py     # simulated M365 provisioning for offline action demos
│   ├── workforce_worker.py   # workforce transactional outbox -> n8n / local simulator
│   ├── workforce_demo.py / demo_users.py  # synthetic workforce data + dev account hash helper
│   ├── routes/               # routers: operator UI, tenants/drift/PSA sync, reports,
│   │                         #   triggers, connectors, analytics, workforce
│   ├── graph.py              # Microsoft Graph client: client credentials, OData, paging, throttling
│   ├── graph_simulator.py    # in-memory Graph (httpx MockTransport) for demos and tests
│   ├── tenants.py            # multi-tenant settings, per-tenant Graph clients, drift check
│   ├── connectwise.py        # ConnectWise Manage client + idempotent ticket sync
│   ├── reports.py            # SQL reporting views and KPI queries
│   ├── mcp_server.py         # MCP server exposing FlowOps tools to Claude/AI agents
│   ├── rpa.py                # generic RPA webhook adapter with bot routing
│   ├── web.py                # Jinja2 rendering helpers
│   ├── templates/            # shared layout, landing, dashboard, operator pages
│   └── static/               # local CSS and vanilla JavaScript
├── migrations/               # Alembic migrations (0009: tenants + reporting views)
├── flows/n8n/                # exported n8n workflows calling FlowOps webhooks
├── flows/power-automate/     # Power Automate build guide and schemas
├── flows/rewst/              # Rewst workflow blueprint and migration notes
├── scripts/powershell/       # Exchange Online action script (JSON in/out, dry-run)
├── sql/reporting_queries.sql # hand-written KPI queries
├── docs/runbooks/            # plain-English runbooks for non-technical staff
├── docs/integrations.md      # Graph, PowerShell, ConnectWise, Claude, MCP, multi-tenant
├── tests/                    # offline test suite (test_*.py); PostgreSQL reliability tests opt in via env
├── data/                     # runtime artifacts (git-ignored): flowops.db, ticket.json
├── .github/workflows/ci.yml  # GitHub Actions: SQLite matrix, migrations, PostgreSQL smoke + reliability tests
├── Dockerfile                # Non-root API/worker image with migration entrypoint
├── docker-compose.yml        # API + worker + PostgreSQL demo stack
├── alembic.ini               # Migration configuration
├── docs/portfolio-demo.md    # Guided interview/portfolio walkthrough
├── docs/architecture.md      # Data flow and reliability boundaries
├── scripts/demo_smoke.sh     # Local end-to-end smoke test
├── scripts/load_smoke.py     # Small concurrent intake/replay smoke test
├── scripts/ai_smoke.py       # Opt-in live AI provider smoke check
├── .gitignore  .env.example  requirements.in  requirements.txt  README.md
```

## Installation and running (macOS)

```bash
cd flowops
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt   # pinned runtime + test dependencies

# CLI (v0.1)
python -m src.ticket_processor

# API
uvicorn src.api:app --reload        # http://127.0.0.1:8000
```

> **After pulling new commits, re-run `pip install -r requirements-dev.txt`.**
> The pinned files move weekly (Dependabot), and a stale local venv can fail
> test collection with import errors that do not exist in CI — CI installs
> the pinned files fresh on every run and is the authoritative signal.

Key URLs: `/` landing page · `/docs` interactive API docs · `/dashboard` monitoring.

### Dependency management

`requirements.in` and `requirements-dev.in` declare the direct dependencies.
`requirements.txt` and `requirements-dev.txt` are generated, fully pinned, and
are what CI, Docker, and Compose install. Never install from the `.in` files
and never edit the pinned `.txt` files by hand.

```bash
uv pip compile requirements.in     --universal --python-version 3.10 -o requirements.txt
uv pip compile requirements-dev.in --universal --python-version 3.10 -o requirements-dev.txt
```

Run both commands after changing a direct dependency. Dependabot updates the
pinned files weekly in one grouped pull request.

For the reviewer quick path, first start the local API using the
[local development setup](#local-development), then run
[`./scripts/demo_smoke.sh`](scripts/demo_smoke.sh). It checks urgent routing,
idempotent replay, and dashboard HTTP 200 at `FLOWOPS_DEMO_URL` (default
`http://127.0.0.1:8000`). It also starts two local tenant-bound API processes
over a temporary SQLite database and checks that Tenant B gets HTTP 404 for
Tenant A's ticket while Tenant A's read remains unchanged. The tenant check
covers this direct-read boundary, not a complete authorization audit; Microsoft
Graph and external provider behavior remain simulated. See the optional
[five-minute UI walkthrough](docs/portfolio-demo.md) for follow-on screens.

The local smoke command is:

```bash
./scripts/demo_smoke.sh
```

The high-level data flow and design boundaries are documented in
[`docs/architecture.md`](docs/architecture.md).

### PostgreSQL (optional)

```bash
export FLOWOPS_DATABASE_URL="postgresql+psycopg://user:password@localhost/flowops"
uvicorn src.api:app
```

Without this variable the app uses `sqlite:///data/flowops.db`. No dotenv dependency — plain environment variables (see `.env.example`).

### Docker Compose (optional)

The included compose file runs the API, a durable workflow worker, an
automatic outbox dispatcher, and PostgreSQL. The app entrypoint runs
`alembic upgrade head`; the workers wait for a healthy app. Services use
restart policies and stop grace periods; the image runs as the non-root
`flowops` user. The API is exposed at `http://127.0.0.1:8000`. Docker must be
installed locally for this command. The same build and smoke test also run in
the GitHub Actions `docker-postgres` job, and the `postgres-idempotency` job
runs the PostgreSQL reliability tests against a PostgreSQL service.

```bash
docker compose up --build
curl http://127.0.0.1:8000/health
docker compose down
```

The host port can be changed when port 8000 is already occupied:
`FLOWOPS_APP_PORT=8001 docker compose up --build`.

The database uses a named Docker volume so `docker compose down` stops the
services without deleting the stored PostgreSQL data. Use
`docker compose down -v` when you intentionally want to remove that volume.

## API overview

| Method & path | Purpose |
|---|---|
| `GET /health` | Liveness probe |
| `POST /tickets` | Validate, route, store a ticket. `201` new / `200` update. Supports `Idempotency-Key`: same-payload replays return the stored response with `Idempotency-Replayed: true`; changed payloads return `409`; active requests return `409`, while abandoned processing reservations can be reclaimed after a five-minute lease. Each claim carries an owner token, so a stale owner that was taken over cannot finalize or delete the new reservation and receives a retryable `409` |
| `GET /tickets`, `GET /tickets/{id}` | Read tickets (sorted by ID; unknown/non-numeric ID → 404) |
| `POST /webhooks/intake` | n8n-friendly intake: single ticket or bulk list; always `200` on success, `422` rejects the whole batch if any item is invalid |
| `POST /onboarding-requests` | Create onboarding/offboarding request → generates its checklist. Supports the same fenced `Idempotency-Key` protocol as `POST /tickets` |
| `GET /onboarding-requests[/{id}]` | Read requests with checklists |
| `GET /onboarding-requests/{id}/status` | Lightweight status summary (total steps, completed, pending approval) for polling |
| `POST .../items/{item}/approve` | Approve a step that requires sign-off (`409` if not approvable in current state) |
| `POST .../items/{item}/complete` | Complete a step (`409` unless approved-if-required). When all steps complete, the request flips to `completed` |
| `GET /notifications/pending` | List outbox deliveries awaiting a retry |
| `GET /notifications/failed` | List dead-letter deliveries that exhausted their retry budget |
| `POST /notifications/retry?limit=` | Retry pending deliveries once each; failures become `failed` at the configured attempt limit |
| `POST /notifications/{id}/requeue` | Return one `failed` delivery to `pending`; `409` unless still failed |
| `POST .../items/{item}/execute` | Synchronous onboarding action execution (kept for compatibility; optional auth) |
| `POST /offboarding-requests/{checklist_id}/steps/{step_key}/complete` | Admin-only, idempotent offboarding completion via the claim ledger |
| `POST .../items/{item}/jobs` | Enqueue a durable workflow job and return `202` |
| `GET /workflow-jobs?status=&limit=` | List durable jobs; `GET /workflow-jobs/{id}` for one |
| `POST /workflow-jobs/{id}/retry` | Return a failed job to the queue with a fresh attempt budget |
| `POST /workflow-jobs/{id}/cancel` | Cancel a queued or retry-scheduled job |
| `GET /execution-logs?status=&actor=&limit=` | Recent workflow runs, newest first |
| `GET /audit?limit=` | Actor-attributed execution rows |
| `POST /tickets/{id}/ai-triage` | Summarize a ticket, search the KB, and return suggestions (no mutation) |
| `POST /tickets/{id}/ai-recommendations/apply` | Operator-approved apply of queue/priority recommendations |
| `GET /knowledge-base?query=&category=` | List or search the simulated IT knowledge base |
| `GET /ui/tickets[/{id}]` | Operator ticket list/detail with an AI triage panel |
| `GET /ready` | Readiness probe including database connectivity |
| `GET /metrics` | Prometheus-style request, job, and outbox metrics |
| `GET /dashboard` | Server-rendered HTML monitoring dashboard |
| `GET /analytics/summary?days=&tenant=` | Read-only workflow outcomes, durations, approvals, and SLA summary |
| `GET /analytics/steps?days=&tenant=` | Read-only step duration and failure leaderboard |
| `GET /analytics/health?stuck_minutes=&tenant=` | Tenant-scoped active runs with stale scheduler heartbeats |
| `GET /ui/analytics` | Operator analytics and workflow-health page |
| `GET /ui/onboarding-requests[/{id}]` | Operator onboarding list/detail pages |
| `GET /ui/notifications` | Operator pending/dead-letter outbox page |
| `GET /ui/workflow-jobs` | Operator workflow queue page |

### Idempotency lease and fencing

`POST /tickets` and `POST /onboarding-requests` with an `Idempotency-Key` follow a small reservation protocol:

1. The key is claimed atomically before any ticket or onboarding work. The claim stores a unique owner token, a `processing` marker, and the lease start time.
2. A completed matching call replays its stored response; a changed payload returns `409`; a live processing reservation returns `409`.
3. If the owner crashes or takes longer than five minutes, a matching retry can take over the row. The takeover atomically rotates the owner token and refreshes the lease timestamp.
4. Completion is a conditional update (`key = ... AND owner_token = ... AND state = processing`) in the same transaction as the ticket/onboarding and execution-log writes. If ownership changed, all of those writes roll back and the request gets a retryable `409`; the new owner's reservation and response are untouched.
5. Error cleanup uses the same conditional delete, so a stale owner can remove only its own reservation.
6. Completed records are never reclaimed, regardless of age.
7. Each key is scoped to its resource type (`ticket` or `onboarding`). Reusing a ticket key for onboarding, or vice versa, returns `409`.

A healthy slow request keeps its token and may still finish after five minutes. The lease only enables recovery: once another request rotates the token, the old request is fenced. The lease is not a hard request timeout.

SQLite and PostgreSQL share the conditional update/delete logic. The claim uses each dialect's upsert; because `psycopg` reports `rowcount = -1` for `INSERT ... ON CONFLICT DO UPDATE`, PostgreSQL confirms ownership with `RETURNING owner_token`, while SQLite uses the affected row count.

Durable ticket, execution-log, and notification-outbox writes are fenced. Outbound webhook *delivery* is not transactional: a stale owner could have already sent a notification before losing its lease, even though its database writes are rolled back.

### Notification delivery lifecycle

A failed in-request webhook delivery is stored in `notification_outbox` as `pending` with its attempt count and last error.

- `pending` → `delivered` when a retry succeeds.
- `pending` → `failed` when a retry fails and the attempt count reaches `FLOWOPS_NOTIFICATION_MAX_ATTEMPTS` (default `5`, bounded `1`–`20`).
- `failed` → `pending` via `POST /notifications/{id}/requeue`, conditional on the row still being `failed`.
- `POST /notifications/retry` never selects `failed` rows; an operator must requeue them first.

Requeue preserves the attempt history and last error, so each requeue grants one more delivery attempt and a still-failing delivery returns to `failed`. The conditional transition prevents two operators from requeueing the same row twice. Delivery remains **at-least-once**: the outbox prevents silent loss, but receivers should deduplicate using the ticket ID or event data.

### AI support agent (v0.7)

The AI boundary is suggest-only by default:

- `POST /tickets/{id}/ai-triage` returns a structured summary, urgency signals,
  ranked knowledge-base matches, and recommendations. It never mutates the
  ticket.
- Recommendations are stable IDs such as `queue-reassign`, `priority-upgrade`,
  `reply-draft`, and `onboarding-checklist`. Only queue/priority are applicable.
- `POST /tickets/{id}/ai-recommendations/apply` requires an operator actor and
  an explicit list of recommendation IDs. It re-runs triage server-side and
  applies only those IDs; status is never changed by AI.
- The simulated adapter is deterministic and credential-free. `FLOWOPS_AI_ADAPTER`
  can select an OpenAI-compatible provider: `gemini`, `groq`, `openai`,
  `openrouter`, `ollama`, or generic `llm`. Set `FLOWOPS_AI_API_KEY` plus
  optional `FLOWOPS_AI_BASE_URL`, `FLOWOPS_AI_MODEL`, and `FLOWOPS_AI_TIMEOUT`.
  The built-in client calls `/chat/completions`; tests inject
  `httpx.MockTransport` and never touch the network. `ollama` runs locally and
  needs no key.
- Every triage and apply action writes `ai.summarize`, `ai.recommend`, or
  `ai.recommendation_applied` execution logs with actor, duration, and
  correlation ID.
- `/ui/tickets/{id}?triage=1` renders the summary, KB guidance, and approval
  checkboxes; the Apply button calls the approval endpoint.

AI safety guardrails:

- Ticket text is redacted (emails, phone numbers, tokens, credentialed URLs)
  and truncated before an LLM prompt. Ticket content is delimited as untrusted
  data with explicit instructions to ignore embedded instructions.
- LLM output is schema-validated: only known recommendation kinds are kept,
  queue/priority suggestions must use known values, confidence is clamped, and
  only queue/priority may be applicable. Status/title/requester changes are
  impossible through the apply endpoint.
- Provider failures return `503` and write an `ai.error` log with actor and
  correlation ID.
- `tests/test_ai_eval.py` runs a deterministic golden evaluation over 12
  synthetic tickets (top-1 KB accuracy threshold, queue/priority recall,
  workflow suggestions never applicable, no false positives on correct
  tickets).
- `/metrics` exposes `flowops_ai_triage_total`, `flowops_ai_apply_total`, and
  `flowops_ai_provider_errors_total`; the dashboard has an AI activity panel.
- `scripts/ai_smoke.py` is an opt-in live provider smoke check. It reads
  `FLOWOPS_AI_*` from the environment, never prints the key, and is not part of
  CI.

## How routing works

`src/routing.py` is a set of **pure functions** (the same shape as branch logic in Rewst or n8n):

- **Category** — keyword rules on the title (password, email, network, hardware, software, access, else `general`).
- **Priority** — `urgent` for outages/all-users impact, `high` for security terms or password issues, else `normal`.
- **Queue** — category → owning queue (e.g. password/access → `it-access-management`, hardware → `it-hardware`, fallback `it-service-desk`).

Example: `"VPN outage - all users cannot work"` → `network` / `urgent` / `it-network`.

Onboarding checklists: each step has an owning queue and an approval flag; approval-gated steps refuse completion until approved. On every workflow action a row is written to `execution_logs` (run id, action, status, duration, detail) — that log feeds the dashboard.

## Example session

```bash
curl -X POST http://127.0.0.1:8000/tickets -H 'Content-Type: application/json' \
  -d '{"userId":7,"id":42,"title":"VPN outage - all users cannot work","completed":false}'
# 201 → {"ticket_id":"42","requester_id":7,"status":"open","priority":"urgent","category":"network","queue":"it-network", ...}

curl -X POST http://127.0.0.1:8000/onboarding-requests -H 'Content-Type: application/json' \
  -d '{"request_type":"onboarding","employee_name":"Jane Doe","employee_email":"jane@example.com","department":"Sales","requester_id":3,"start_date":"2026-11-02"}'
# 201 → request with 4 checklist steps (2 requiring approval)
```

## Error handling

- **Intake validation** — strict Pydantic types (`StrictInt`/`StrictStr`/`StrictBool`, positive IDs, non-blank titles) → `422` with field details; wrong top-level structure rejected.
- **HTTP/network (CLI & webhooks)** — `raise_for_status()`, 10s CLI timeout, webhook deliveries retried 3× with exponential backoff (0.5s → 1s) and reported to the execution log instead of raising, so a flaky webhook never fails intake.
- **Workflow state** — invalid checklist transitions return `409` with a clear reason (e.g. completing an unapproved gated step).
- **Idempotency** — ticket and onboarding requests are atomically reserved before processing with a unique owner token. Concurrent duplicates receive `409` while the first request runs; completed same-payload retries replay the original response, while changed payloads return `409`. A key is scoped to its resource type, so reusing a ticket key for onboarding (or vice versa) also returns `409`. Processing reservations older than five minutes can be taken over atomically, which rotates the token and refreshes the lease. Completion and error cleanup are conditional on still owning that token: a stale owner cannot overwrite or delete the new reservation, its ticket/onboarding and execution-log writes roll back, and it receives a retryable `409`. Completed records are never reclaimed. Keep normal processing comfortably below the five-minute lease. Keys over 128 chars → `422`.
- **Notification outbox** — failed webhook deliveries are stored as `pending`. Retries are recorded on the row; when `attempts` reaches `FLOWOPS_NOTIFICATION_MAX_ATTEMPTS` (default `5`), the row becomes `failed` (dead-letter) and is excluded from automatic retries. `POST /notifications/{id}/requeue` uses a conditional update (`status = failed`) to return it to `pending`; attempt history and the last error are preserved. Delivery is at-least-once, so receivers should deduplicate.
- **Onboarding dates** — `start_date` must be both ISO-formatted and a real calendar date.
- `main()` (CLI) catches specific exception families only — no blanket `except`, no silent failures.

## Security considerations

- No credentials in code; `.env` git-ignored; no dotenv dependency.
- All input untrusted: strict type validation, ticket IDs must be numeric before any lookup (blocks path traversal), dashboard HTML output escaped (`html.escape`).
- **Authentication is optional in development** — local development defaults to no auth. Every non-development environment must enable `FLOWOPS_AUTH_REQUIRED=true` and `FLOWOPS_UI_AUTH_REQUIRED=true`, provide valid credentials and a 32-character `FLOWOPS_SESSION_SECRET`, and set `FLOWOPS_SESSION_COOKIE_SECURE=true`, or startup fails. The standard `docker-compose.yml` binds the app, gateway, webhook sink, Prometheus, and Grafana to `127.0.0.1` by default. Keep that binding for local development. The gateway also proxies Grafana and the local webhook sink, so place an authenticated reverse proxy or firewall in front before exposing it to an untrusted network; configure app auth, strong Grafana credentials, and webhook authentication as well. Offboarding completion is admin-only.
- Runtime artifacts (`data/*.json`, `data/tickets/`, `data/*.db`) git-ignored.

### Offboarding completion ledger

Offboarding is destructive, so it uses a dedicated admin-only ledger endpoint:
`POST /offboarding-requests/{checklist_id}/steps/{step_key}/complete`.

- The ledger row is **claimed before the side effect runs**, so concurrent
  callers cannot execute the same step twice.
- The first completion returns `201`; a replay returns `200` with
  `X-Offboarding-Replayed: true`.
- A fresh in-flight claim returns `409`; a claim older than the five-minute
  recovery window can be taken over with a new owner token.
- Unknown step keys return `422`; onboarding checklists, closed/abandoned
  checklists, and unapproved gated steps return `409`; missing checklists `404`.
- Executor failure removes the claim so the step can be retried.
- Every path writes an actor-attributed execution log. The operator UI uses
  the ledger endpoint for offboarding steps, and the dashboard shows
  offboarding progress.

## Workflow DAG and ChatOps approvals (v1.1)

Checklist templates can declare `depends_on` prerequisites. The default
`onboarding-standard`/`offboarding-standard` templates stay flat for backward
compatibility; opt into `onboarding-dag` or `offboarding-dag` with
`"template": "..."` when creating a request.

- Steps with unmet prerequisites start as `blocked`; completing all
  prerequisites promotes them to `pending` (or `approved` for gated steps).
- A failed, rejected, or cancelled prerequisite cascades dependents to
  `cascade_blocked`.
- Structured action outputs are persisted in `output_json` and passed to
  downstream actions as `context["prerequisite_outputs"]` and
  `context["upstream_outputs"]`.
- `POST /webhooks/actions/approve?token=...` and
  `POST /webhooks/actions/reject?token=...` accept HMAC-SHA256 tokens bound to
  request/item/action with a 24-hour TTL. Tokens are single-use
  (`chatops_token_uses`) and log actor `chatops:slack`, `chatops:teams`,
  `chatops:email`, or `chatops:webhook`.
- Set `FLOWOPS_CHATOPS_SECRET` to enable links. The operator detail page shows
  dependency badges, blocker state, step outputs, and ChatOps buttons.
- Tests: `tests/test_workflow_dag.py` (offline).

## Workflow orchestrator (v1.2)

`src/scheduler.py` adds a DB-backed orchestrator on top of the v1.1 DAG:

- `workflow_runs`, `workflow_step_runs`, and `workflow_events` are migration
  `0007_workflow_orchestrator`.
- Starting a run enqueues every ready non-gated step in parallel, bounded by
  `FLOWOPS_DAG_MAX_PARALLEL`.
- Gated steps are never auto-approved; operator/ChatOps approval makes them
  schedulable.
- Worker completion/failure advances the run immediately; polling is only a
  recovery path.
- Run leases (`FLOWOPS_DAG_LEASE_SECONDS`) fence scheduler ticks; stale leases
  can be taken over.
- `POST /onboarding-requests/{id}/run`, `GET .../run`,
  `POST /workflow-runs/{id}/pause|resume|cancel`, `GET /workflow-runs`.
- `python -m src.scheduler --once` or `--poll --interval 2`.
- `/ui/workflow-runs` and the onboarding detail page show run/step state,
  attempts, outputs, and pause/resume/cancel controls.
- `/metrics` exposes `flowops_dag_runs`, `flowops_dag_steps`, and
  `flowops_dag_scheduler_ticks_total`.

## Versioned workflows and SLA timers (v1.3)

Workflow definitions can be stored as immutable versions (migration `0008_workflow_definitions`):

- `POST /workflow-definitions`, `PUT /workflow-definitions/{key}`,
  `POST /workflow-definitions/{key}/publish`, `GET /workflow-definitions`.
- Requests pin `definition_key`/`definition_version` at creation; publishing a
  new version never mutates in-flight work.
- Steps support `join: all|any`, safe `when` predicates evaluated by
  `src/expressions.py`, and `sla_minutes`.
- False predicates mark a step `skipped`; unknown identifiers fail closed.
- `workflow_timers` plus `src/timers.py` fire leased, conditional SLA alarms,
  write `onboarding.step.overdue`, enqueue escalation notices, and can reassign
  the queue. Run `python -m src.timers --once` or `--poll`.
- `POST /onboarding-requests/{id}/definition` previews/applies a safe version
  migration while preserving completed outputs.
- Definition pages: `/ui/workflow-definitions`; request detail shows overdue/SLA
  badges and skip state.

## Operator UI

The HTML UI is server-rendered with Jinja2 templates and local CSS/vanilla JS
(no CDN, no build pipeline). `/` is the landing page; `/dashboard` shows run
health, routing bars, pending deliveries, and dead letters. Operator pages live
under `/ui/...`: onboarding list/detail with approve/complete/execute actions,
the notification outbox with retry/requeue buttons, the durable job queue with
job detail pages, and the actor audit trail. Lists support pagination/filter
controls, the theme toggle stores a preference, and layouts respect
`prefers-color-scheme`.

## Durable workflow jobs

Onboarding actions can run through a durable queue instead of only inside the
HTTP request:

- `POST /onboarding-requests/{id}/items/{item}/jobs` enqueues a job (202).
- A worker claims due jobs with a unique owner token and a 60-second lease.
- The worker heartbeats the lease while a slow action runs; a takeover stops
  the stale owner from finalizing. Actions receive a stable
  `idempotency_key` (`onboarding:{request_id}:{item_id}`), forwarded by the
  Graph/Power Automate adapters where supported.
- `python -m src.worker --once` processes one job; `python -m src.worker`
  polls continuously. The Compose stack runs the worker as a separate service.
- Failures retry with exponential backoff up to `max_attempts` (default 5),
  then become `failed` (dead-letter). `POST /workflow-jobs/{id}/retry` and
  `/cancel` are conditional operator transitions.
- The item update, execution log, audit row, and job completion commit in one
  transaction guarded by the lease token; a stale worker cannot finalize a
  takeover. Automatic external side effects remain at-least-once.

Outbox deliveries are also dispatched automatically: `python -m
src.outbox_worker` claims pending rows with a lease, delivers once, applies
backoff, and dead-letters at `FLOWOPS_NOTIFICATION_MAX_ATTEMPTS`. Manual
retry/requeue endpoints remain available.

## Authentication, roles, and audit

`src/auth.py` supports optional Entra JWT or a local development bearer token.
Set `FLOWOPS_AUTH_REQUIRED=true` to protect mutating routes; the default local
mode is unauthenticated for beginner-friendly development.

The browser console adds a separate signed-session layer. Set
`FLOWOPS_UI_AUTH_REQUIRED=true`, `FLOWOPS_AUTH_REQUIRED=true`, and a random
`FLOWOPS_SESSION_SECRET` with at least 32 characters; then
unauthenticated requests to protected browser pages redirect to `/login`. The
form accepts a development username/password account configured in
`FLOWOPS_DEMO_USERS`; see the
[workforce guide](docs/workforce.md) for local account setup. These accounts
are accepted only when `FLOWOPS_ENVIRONMENT=development`. Protected UI startup
also requires an auth source: Entra issuer, audience, and JWKS settings, or a
development-only `FLOWOPS_DEV_BEARER_TOKEN`. The token satisfies startup
configuration; the username/password form does not accept API bearer tokens or
Entra access tokens. Those credentials apply to API clients, not
browser-session login. The signed, HttpOnly, SameSite=Lax
cookie carries subject/roles and a per-session CSRF token. UI fetch actions
send `X-CSRF-Token`; cookie-authenticated mutations without it return `403`.
Bearer API clients remain CSRF-exempt. Set `FLOWOPS_SESSION_COOKIE_SECURE=true`
behind HTTPS. This development login is not Entra browser sign-in or a full
user-management system.

Operator routes require `automation.operator` or `automation.admin`. Webhook
routes require `X-API-Key` via `FLOWOPS_WEBHOOK_API_KEY` outside development.
For `/events`, that installation-wide key accepts only unscoped events.
Tenant-scoped event ingress must send `X-Tenant-Key` and the tenant-bound
`FLOWOPS_TENANT_<CREDENTIAL_REF>_WEBHOOK_API_KEY`; the tenant key is resolved
through the server's tenant registry and cannot be selected by the event body.
Per-connector webhook requests use the same tenant-bound identity and must
match the connector's tenant. Production startup requires the global key to
contain at least 32 characters; tenant keys must also contain at least 32
characters when used outside development.
Tenant `notify` rules require an explicit exact-host policy in
`FLOWOPS_TENANT_<CREDENTIAL_REF>_NOTIFY_ALLOWED_HOSTS` (comma-separated
hostnames). Destinations must use HTTPS on port 443, contain no credentials,
query, or fragment, resolve only to public addresses, and may not redirect.
Missing policies fail closed.
Configured workforce integration keys (`FLOWOPS_N8N_API_KEY` and
`FLOWOPS_AUTOMATION_CALLBACK_SECRET`) must also contain at least 32 characters
outside development. They may remain empty when the corresponding integration
is not used.
Tenant-bound actors are limited to their own tenant. Cross-tenant tenant
registry access, global reports, workflow definitions, event-source records,
and shared trigger routes require an unscoped global administrator. A
tenant-bound administrator can update only that tenant's registry entry.
Authenticated actions write `actor_subject` to execution logs; `GET /audit` and
`/execution-logs?actor=...` expose the trail, and `/ui/audit` renders it.
Local development is admin-equivalent; protected deployments can distinguish
operator and admin roles (requeue/cancel are admin-only). Missing auth
configuration fails fast at startup. `FLOWOPS_RATE_LIMIT_PER_MINUTE` enables a
small in-process limit for mutating requests; it is off by default and is not
a multi-process production limiter. `GET /auth/me` returns the resolved actor.
No real secrets or Microsoft tenant are included.

## Readiness, metrics, and migrations

- `GET /health` is liveness; `GET /ready` checks database connectivity.
- `GET /metrics` exposes request counters plus workflow-job and outbox gauges.
- In protected deployments, `/metrics` requires a global administrator; configure
  Prometheus with a mounted bearer-token file.
- Every response carries `X-Correlation-ID` (or echoes the caller's value).
- Alembic owns the schema: `alembic upgrade head`. The Docker entrypoint runs
  it before starting the app; the worker waits for a healthy app and skips
  migrations. The baseline is safe for existing databases: it creates missing
  tables and adds the additive fencing/scope/actor columns without dropping
  data. Docker runs as the non-root `flowops` user.

## Running the tests

```bash
pytest -q

python -m compileall -q src tests
```

Test counts are intentionally not pinned in this README — the suite grows
weekly and stale numbers mislead. Run `pytest -q` for the current count and
treat the [CI badge](https://github.com/KhangTran69/flowops/actions) as the
authoritative signal. Locally, expect roughly 500 passed with about 20 skips;
the skips are PostgreSQL-only tests.

The default suite is fully offline: mocked HTTP and temporary SQLite databases. The PostgreSQL reliability tests run when `FLOWOPS_TEST_POSTGRES_URL` points at a disposable database:

```bash
FLOWOPS_TEST_POSTGRES_URL="postgresql+psycopg://flowops:flowops@127.0.0.1:5432/flowops" \
  pytest -q tests/test_idempotency_postgres.py tests/test_outbox_postgres.py \
           tests/test_jobs_postgres.py tests/test_outbox_worker_postgres.py \
           tests/test_offboarding_postgres.py tests/test_ai_postgres.py
```

The CI `postgres-idempotency` job supplies a `postgres:16` service, runs
`alembic upgrade head`, and exercises the same idempotency, fencing,
dead-letter, requeue, and workflow-job assertions on every push and pull
request. The matrix also checks the SQLite migration path and the full suite.
`scripts/load_smoke.py` runs a small concurrent create/replay smoke test against
a live local API (not a benchmark).

## Roadmap status

> **What's next:** the working plan for future phases — release gates, API
> decomposition, console consolidation, and the public demo — lives in
> [`docs/ROADMAP.md`](docs/ROADMAP.md). This section records what has shipped.

- ✅ v0.1–v0.5 and the monitoring dashboard (see table above)
- ✅ v0.6 — Microsoft Graph + Exchange Online PowerShell behind the onboarding checklists (offline-tested; live demo needs tenant credentials)
- ✅ v1.4 — Multi-tenant/GDAP, ConnectWise Manage, Claude, MCP server, n8n workflows, SQL views, runbooks
- ✅ v0.7 — Simulated AI triage, KB search, and human-approved recommendations (optional pluggable LLM boundary)
- ✅ v1.0 foundation — Offline CI workflow and Docker Compose PostgreSQL demo
- ✅ v1.0 reliability — Fenced idempotency ownership with stale-takeover protection on SQLite and PostgreSQL
- ✅ v1.0 reliability — Onboarding idempotency and notification dead-letter/requeue workflow
- ✅ v1.0 UI — Server-rendered operator console with onboarding, outbox, and job pages
- ✅ v1.0 reliability — Durable leased workflow jobs with retries, dead-letter, and operator controls
- ✅ v1.0 security — Optional bearer/Entra auth, roles, webhook API key, and actor audit trail
- ✅ v1.0 operations — Readiness, metrics, correlation IDs, Alembic migrations, non-root container
- ✅ v1.0 reliability — Worker heartbeats, adapter idempotency keys, automatic outbox dispatcher
- ✅ v0.6.1 reliability — Admin-only, claim-first offboarding completion ledger
- ✅ v1.0 experience — Audit trail, job detail, pagination/filters, admin/rate-limit hardening
- ✅ v1.0 foundation — Guided portfolio demo and repeatable local smoke test
- ⬜ v1.0 — Public deployment and screenshots

## Performance

`python -m src.bench --requests 50` drives real workflows through the engine —
definition resolution, DAG scheduling, durable jobs, worker — on a throwaway
SQLite database, then prints throughput and p50/p95/p99 latency:

```text
requests        20
steps/request   4
engine slots    4 (single worker drains them)
completed       20
failed          0
wall            0.42s
throughput      47.92 workflows/s (191.67 steps/s)
latency p50     440.9 ms
latency p95     484.8 ms
latency p99     489.4 ms
```

Actions use the simulated adapter and nothing leaves the process, so these
numbers measure engine overhead, not network or provider time. The harness is a
regression tool: `tests/test_bench.py` runs it at small volume and fails if
workflows stop completing. Raise `--requests` to see how latency scales with
queue depth — with one worker draining the queue, throughput plateaus near 48
workflows/s while p50 grows linearly, which is exactly the signal to add workers
in `docker-compose.yml` rather than optimize Python.
