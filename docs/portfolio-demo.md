# FlowOps portfolio demo

This is a five-minute walkthrough for showing the project in an interview or
portfolio review. The short path is `./scripts/demo_smoke.sh`: it checks urgent
routing, idempotent replay, and the dashboard at `FLOWOPS_DEMO_URL` (default
`http://127.0.0.1:8000`), then starts two local tenant-bound API processes over
its own temporary SQLite database. It generates separate development tokens
for Tenant A and Tenant B, verifies that Tenant B receives HTTP 404 for
Tenant A's ticket, and confirms Tenant A's response is unchanged afterward.
The tokens, processes, and temporary files are removed when the command exits.

From a clean checkout, install the dependencies and start the local API using
the [README setup instructions](../README.md#local-development). Then run:

```bash
./scripts/demo_smoke.sh
```

The tenant proof covers the direct ticket-read API boundary only; it is not a
complete authorization audit. Microsoft Graph and external provider behavior
remain simulated. The UI walkthrough below is an optional follow-on.

## Guided journey: a day in the life

With the **full compose stack** running (worker, scheduler, timers, and
outbox services, not a bare `uvicorn`), the seeded dataset supports a
six-stop guided journey with per-stop narration:

```bash
docker compose up -d --wait
docker compose exec app python -m scripts.seed_demo
FLOWOPS_DISPOSABLE_DEMO=1 ./scripts/demo_smoke.sh --journey
```

The stops, in order:

1. **A ticket arrives** — intake validates, classifies `network`/`urgent`,
   routes to `it-network`, and persists an execution log; the replayed
   request is served idempotently (`Idempotency-Replayed: true`).
2. **An event fires a trigger** — the journey rotates the seeded
   `demo-source` webhook secret, signs a new-hire event (HMAC over
   `timestamp.body`), and the durable job queue turns the delivery into an
   onboarding request pinned to `onboarding-dag`.
3. **A workflow run takes over** — the exact request ID from the successful
   signed receipt is checked for tenant and published definition, then started
   through the API; the scheduler enqueues ready steps as durable jobs.
4. **The human approval gate holds** — approval-required steps stay pending
   until the journey approves them; only then do the step jobs run.
5. **An SLA timer escalates** — the seeded paused run's first step breached
   its SLA about 90 seconds after seeding; the timers service logs
   `onboarding.step.overdue`, re-queues the step to `it-management`, and
   writes an escalation notification. The run itself stays paused, awaiting
   its operator.
6. **Analytics reflects the day** — the same tenant-scoped APIs used by React
   validate run status, completed approvals, SLA escalation and step statistics.
   The guided journey no longer depends on the Jinja analytics route.

The guided journey is limited to an explicitly disposable loopback stack.
It creates records, rotates the synthetic source credential and approves
workflow steps, so never point it at a deployed demo. Use the protected
read-only screenshot procedure below for an authorized deployed stack. The screenshots in `docs/assets/` are captured from a seeded
stack with `python scripts/capture_demo_screenshots.py` (set
`FLOWOPS_CONSOLE_URL` to a running command-center server to include the
complete React screenshot pack).

## Seeding the demo dataset

An empty database shows empty dashboards. Seed a plausible dataset first:

```bash
python -m scripts.seed_demo          # no-op if the demo data already exists
python -m scripts.seed_demo --reset --confirm-disposable-reset  # disposable database only
```

Both seed entry points require development mode with simulated action,
automation and AI adapters. A reset deletes all application rows across all
tenants; run it only against an explicitly disposable database with writers
stopped. A failed reset rolls back both deletion and reseeding together.
Prepare synthetic data in an isolated environment before configuring any
protected demo. Do not weaken the production configuration to run a seed.

The seed writes everything through the normal SQLAlchemy models (no schema
bypass), works on SQLite and PostgreSQL, and creates:

- the `demo` tenant, six employees, and three assigned laptop assets;
- 30 tickets routed by the real rule set (`src/routing.py`) across all six
  queues, with a mix of open/closed and urgent/high/normal priorities;
- one onboarding run mid-flight (two steps done, one approved and queued as a
  durable job) and one paused run awaiting approval, with a pending SLA timer;
- one exhausted (failed) workflow job and one dead-letter notification so the
  jobs and notifications pages show failure handling;
- two published workflow definitions matching the built-in DAG templates.

With the compose stack running, seed it inside the app container:

```bash
docker compose exec app python -m scripts.seed_demo
```

All adapters stay simulated; no external system is contacted. The
`docker-postgres` CI job runs the seed against the PostgreSQL stack and
asserts the key rows exist.

## Five-minute path

| Time | Show | What the viewer should notice |
| --- | --- | --- |
| 0:00–1:00 | Run `./scripts/demo_smoke.sh` | Routing, replay, dashboard, and tenant-boundary checks pass. |
| 1:00–1:30 | Open `/dashboard` | The app exposes run health and workflow activity. |
| 2:30–3:30 | Open `/ui/tickets` and the ticket detail | The saved record and its routing are visible to an operator. |
| 3:30–4:30 | Open `/ui/onboarding-requests` | Approval-gated checklist work stays pending until an operator acts. |
| 4:30–5:00 | Return to `/dashboard` | Explain which events are simulated and which state is persisted. |

The smoke command leaves the five-minute UI walkthrough below optional. It
does not run the onboarding approval, Microsoft Graph, or external providers.

## Optional UI walkthrough: start the API

From the project root:

```bash
source .venv/bin/activate
uvicorn src.api:app --reload
```

Keep that terminal running. Open these pages in a browser:

- <http://127.0.0.1:8000/> — API landing page
- <http://127.0.0.1:8000/docs> — interactive OpenAPI documentation
- <http://127.0.0.1:8000/dashboard> — workflow monitoring dashboard

## 2. Run the guided smoke test

In a second terminal:

```bash
./scripts/demo_smoke.sh
```

The script checks liveness, submits a deliberately urgent network ticket,
replays it with the same idempotency key, and checks the dashboard response.
It only talks to the local FlowOps server.

## 3. Explain the workflow

Use this ticket as the example:

```json
{
  "userId": 7,
  "id": 9001,
  "title": "VPN outage - all users cannot work",
  "completed": false
}
```

FlowOps validates the source payload, normalizes the field names, classifies it
as `network`, assigns `urgent`, routes it to `it-network`, persists it, and
writes an execution-log record. The dashboard reads those logs and displays
successes, failures, duration, queue/priority breakdowns, and estimated staff
time saved.

The second request uses the same `Idempotency-Key`. It returns the original
result without running the workflow again, which is the reliability behavior
to call out when discussing retries or webhook redelivery.

## 4. Show the approval gate

The onboarding flow demonstrates a human-in-the-loop boundary:

1. `POST /onboarding-requests` creates a checklist.
2. Approval-required items reject completion until approved.
3. `POST .../approve` records the approval.
4. `POST .../complete` advances the step.
5. The request becomes `completed` after every checklist item is complete.

This is intentionally simulated. No Microsoft account, mailbox, device, or
permission is changed by the demo.

## Interview talking points

- Boundary validation uses strict Pydantic types and rejects booleans where IDs
  are expected.
- Routing rules are pure functions, so they are easy to test and replace with
  a workflow-platform branch later.
- Every workflow action produces an execution log for observability.
- Webhook delivery retries with exponential backoff and reports failure rather
  than breaking ticket intake.
- SQLite keeps local setup simple; the same SQLAlchemy models support
  PostgreSQL through `FLOWOPS_DATABASE_URL`.
- Authentication is implemented at the API and gateway boundaries; real Entra
  acceptance and Microsoft 365 execution remain gated.

## Verification commands

```bash
pytest -q
python -m compileall -q src tests
```

For the optional PostgreSQL deployment:

```bash
docker compose up --build
curl http://127.0.0.1:8000/health
docker compose down
```

If port 8000 is already in use, run the stack on another host port:

```bash
FLOWOPS_APP_PORT=8001 docker compose up --build
curl http://127.0.0.1:8001/health
FLOWOPS_APP_PORT=8001 docker compose down
```

The same build, startup, health check, and PostgreSQL-backed ticket request
also run automatically in the `docker-postgres` GitHub Actions job. This keeps
the deployment path verifiable even when Docker Desktop is not installed on a
developer machine.


## 5. Walk through the operator UI

Open these pages:

- <http://127.0.0.1:8000/> — landing page with live counts and API status
- <http://127.0.0.1:8000/dashboard> — run health, routing bars, notification state
- <http://127.0.0.1:8000/ui/onboarding-requests> — onboarding list and checklist detail
- <http://127.0.0.1:8000/ui/notifications> — pending and dead-letter deliveries
- <http://127.0.0.1:8000/ui/workflow-jobs> — durable queue, job detail, retry/cancel
- <http://127.0.0.1:8000/ui/audit> — actor-attributed action history

The UI is server-rendered with Jinja2 and local CSS/vanilla JS. It works offline;
there are no CDN assets or build steps. Theme, pagination, and action buttons
are progressive enhancements; core content still renders without JavaScript.

## 6. Show the durable worker

Enqueue an onboarding action:

```bash
curl -X POST http://127.0.0.1:8000/onboarding-requests/1/items/2/jobs
```

Run one worker iteration locally:

```bash
python -m src.worker --once
```

Or with Docker Compose, the worker service processes jobs automatically. In the
UI, `/ui/workflow-jobs/{id}` shows the lease, attempts, payload, result, and
retry/cancel controls. A slow action heartbeats its lease; a takeover fences the
old owner. External actions remain at-least-once and receive a stable
`idempotency_key`.

## 7. Show operations and reliability

```bash
curl http://127.0.0.1:8000/ready
curl http://127.0.0.1:8000/metrics
curl -i http://127.0.0.1:8000/health   # includes X-Correlation-ID
alembic upgrade head
python scripts/load_smoke.py --requests 10 --concurrency 3
```

`/ready` checks the database; `/metrics` exposes request, job, and outbox
counters/gauges; Alembic owns the schema; the load smoke script is a correctness
check for concurrent intake/replay, not a benchmark.

## Talking points for reliability

- Idempotency reservations are fenced; stale owners cannot finalize or clean up
  a takeover.
- Workflow jobs and outbox deliveries use leases and conditional transitions.
- Retries use exponential backoff and dead-lettering; operators can requeue.
- Auth is optional locally, role-aware when enabled, and records the actor in
  the audit trail.
- Migrations run in the container entrypoint; the image runs as non-root.


## 8. Show the AI support agent

1. Create a ticket, then open `/ui/tickets` and select it.
2. Click **Run AI triage** or call:

```bash
curl -X POST http://127.0.0.1:8000/tickets/42/ai-triage
```

The response contains a deterministic summary, urgency signals, ranked
knowledge-base matches, and stable recommendation IDs. The ticket is unchanged.

3. Review the suggestions. Apply only the ones you approve:

```bash
curl -X POST http://127.0.0.1:8000/tickets/42/ai-recommendations/apply \
  -H 'Content-Type: application/json' \
  -d '{"recommendation_ids":["queue-reassign","priority-upgrade"]}'
```

Only queue and priority can change; status is never modified by AI. The UI
(`/ui/tickets/42?triage=1`) provides checkboxes and an Apply button.

4. Inspect `/execution-logs?actor=local-development` or `/ui/audit` for
`ai.summarize`, `ai.recommend`, and `ai.recommendation_applied` with actor and
correlation ID.

The simulated adapter is credential-free. The optional `LLMAIAdapter` is a
pluggable boundary and is not called by tests; no paid LLM key is required to
run the demo.


## 9. Explain the AI safety boundary

- Ticket text is redacted and truncated before provider calls; embedded
  instructions are treated as untrusted data.
- The model may propose only queue/priority changes, plus informational
  response/workflow suggestions. Status, title, and requester are immutable.
- Applying a suggestion requires an explicit operator recommendation-ID list.
- `tests/test_ai_eval.py` checks the deterministic simulated agent against a
  12-ticket golden set.
- `/metrics` tracks AI triage/apply/provider errors; `/ui/tickets/{id}?triage=1`
  shows the same summary and KB matches an operator would review.
- `python scripts/ai_smoke.py` optionally exercises a configured live
  Gemini/Groq/Ollama provider; it is not part of CI.


### Protected synthetic deployed screenshot acceptance

Only after the maintainer approves a dedicated synthetic demo and its real
Entra/gateway configuration, use an ephemeral browser to sign in as the
approved tenant-scoped operator. The definitions page is global-admin-only;
complete the separately authorized administrator capture in a fresh browser
context after the operator context is closed. Use distinct synthetic accounts
only, no real customer data, shared bearer token, or exported browser session.
Install Playwright and Chromium in the local reviewer environment.

```bash
FLOWOPS_DEMO_URL=https://approved-demo.example.invalid \
FLOWOPS_CONSOLE_URL=https://approved-console.example.invalid \
FLOWOPS_SCREENSHOT_AUTHORIZED_DEMO=1 \
FLOWOPS_SCREENSHOT_ADMIN_AUTHORIZED=1 \
FLOWOPS_SCREENSHOT_EXPECTED_TENANT=demo \
FLOWOPS_SCREENSHOT_REVISION=REPLACE_WITH_FULL_DEPLOYED_COMMIT_SHA \
FLOWOPS_SCREENSHOT_DIR=./evidence/deployed-demo \
FLOWOPS_SCREENSHOT_INTERACTIVE=1 \
python scripts/capture_demo_screenshots.py
```

Replace the placeholders with the separately authorized demo endpoints and
revision. The directory must be new/empty; the operator completes interactive
sign-in, never enters credentials into the script. The tool verifies the
gateway/API identity and tenant agree, denies forged admin reads (including
definitions) and the unreleased workforce browser route, and reads the unique
seeded paused approval fixture. It captures landing, dashboard, tickets,
React runs, approval journey and analytics in the operator context. It then
requires a different verified global administrator in a new context for the
definitions screenshot alone. Both contexts check the route and visible content. It does not start workflows or make changes.
A failed check produces no new accepted manifest; no page content, identity
subject or credential is logged. The manifest records hashes, the operator-supplied expected revision, and
matching packaged API and React build revision responses before and after
capture. A missing or mixed revision fails closed. The build marker is not
cryptographic image attestation: independently verify provider image digests
and review each screenshot for synthetic data before publishing. Local previews are not deployed evidence.

CI additionally exercises the complete React screenshot pack against a fresh loopback-only simulated database. That local artifact check is not deployed evidence.

Protected screenshot capture also probes the backend identity endpoint, console
identity endpoint and ticket read proxy from the fresh anonymous operator
context before interactive sign-in. The separately opened administrator
context must repeat the denial check before its own sign-in. A success,
unavailable probe or unexpected redirect fails the capture; proxy denials
must contain a failure envelope and no protected data. This verifies the
configured demo boundary only when the procedure is actually executed in an
authorized deployment. It is not independent identity-provider acceptance.
