# FlowOps monitoring and acceptance checks

Metrics are exposed by the protected global-admin /metrics endpoint. Configure
a private scraper with a properly scoped credential; do not publish the endpoint
or embed tokens in source control. HTTP counters/histograms are per API process.
Database-backed job, run, attempt, and outbox gauges are shared across replicas:
aggregate these with max (not sum) for a single database. Scheduler tick counters
are process-local and are not a substitute for worker liveness monitoring.

## Signals and initial alerts

- HTTP error ratio, request latency p95, and successful readiness checks.
- Queued and retry-scheduled jobs, failed workflow runs, and failed outbox deliveries.
- Monitor worker, scheduler, timers and outbox process health separately.
- Use a representative staging workload to establish alert thresholds. Start with
  the original 500 ms p95 API target only for the agreed core read workload;
  do not interpret it as a measured production service level.
- The local Docker Compose demo loads `monitoring/flowops-alerts.yml` in
  Prometheus. The Docker CI job checks the loaded alert group and a successful
  API metrics scrape. `FlowOpsMetricsUnavailable` warns after two minutes of
  failed or missing scrapes; it does not establish workflow health. Thresholds
  remain provisional, and protected staging requires an authenticated private
  scraper. No external alert receiver is configured by this change.

The [synthetic workflow canary](runbooks/workflow-canary.md) runs through an
isolated PostgreSQL demo API, scheduler and worker in Docker CI and in an
hourly scheduled workflow. Its JSON report records end-to-end completion or
failure. Scheduled CI is an isolated smoke signal, not liveness evidence for
a running staging or production stack.

## Recovery checks

Inspect job status and execution audit before retrying. A failed downstream
delivery does not prove that its external action did not execute. Use the
existing fenced retry mechanism and stable idempotency keys; do not manually
re-run an external integration until its actual state is reconciled.

## Acceptance coverage

The offline suite seeds 257 tenant-scoped tickets plus a foreign ticket,
checks all pages and database-backed dashboard totals, and verifies the
50-run query budget of at most six core SELECT queries. Browser CI exercises
ticket creation, filtering, workflow creation/start/approval, keyboard modal
behavior and mobile navigation using only simulated adapters. The PostgreSQL
CI stack validates migrations and durable retry behavior. These checks do
not establish production latency, full WCAG conformance or live integration
readiness.

Production workforce browser access is blocked until a real identity provider
and browser sign-in flow have been configured and independently tested.
Do not remove this release gate to enable a demo. Use the development-only
workforce setup for synthetic data.


## Release-validation evidence (November 27, 2026)

CI revision 08a61294e1fdce37b2a5d284c12b606a57d8d231 passed all eight
configured jobs (run 45938463991), with 495 offline tests passed, 22 skipped,
and 22 separate PostgreSQL tests passed. Vite 6.4.6 was built and npm audit
reported zero vulnerabilities at that revision.

The disposable PostgreSQL benchmark used 1,000 synthetic tickets and 50
workflow runs, 40 requests per endpoint per concurrency level. TestClient
measurements include the application and database but exclude WAN/TLS and
real integrations.

| Endpoint | Serial p95 ms | Concurrent (4) p95 ms | Concurrent requests/s |
| --- | ---: | ---: | ---: |
| Tickets | 6.97 | 39.37 | 163.09 |
| Workflow runs | 26.42 | 127.15 | 50.11 |
| Dashboard summary | 11.16 | 37.18 | 130.54 |

These are historical synthetic baseline measurements, not a production SLA.
The repeatable scripts run on disposable CI databases only. No new database
index was justified by these results.

Migration 0017 adds a revocation table containing only a hash of a session's
random CSRF token and its retention deadline. Logout records revocation and
the audit event atomically. Existing signed cookies remain accepted unless
revoked or expired. Revocation is retained for the maximum supported cookie
lifetime (24 hours); expired rows are pruned on subsequent logout. A rollback
that drops this table removes revocation history: before rollback, rotate
the session signing secret and require reauthentication. Never downgrade
a production database just to test this procedure.

The console delivery list exposes resource identifiers, status, attempts and
creation timestamps; destinations, raw errors and payloads remain outside
this read-only view. Existing tenant scope is enforced before pagination.
It cannot trigger an external notification.

The focused browser accessibility checks cover labels, names, document
metadata and selected ARIA rules; the monitoring CI uses promtool to check
syntax and synthetic alert behavior. Neither substitutes for a full WCAG
2.2 AA audit or a live monitoring deployment. Production Entra/gateway
configuration, secure logout at the identity provider, workforce browser
sign-in, production backup/restore rehearsals and live connector verification
remain release gates.

Data-safety gate (ROADMAP 2b) evidence: the backup/restore rehearsal runs in
CI as a `docker-postgres` job step ("Backup-restore rehearsal") — dump of the
paused stack, restore into a clean `postgres:16-alpine`, migration 0016
roundtrip replayed on the restored copy, nine-table reconciliation, timings
uploaded as the `backup-restore-timings` artifact (first dated run
2026-11-28; measured window in `docs/runbooks/backup-restore.md`). A
rehearsal at production data volume remains part of the eventual production
deployment.


## Synthetic benchmark evidence format (roadmap 2d)

The disposable PostgreSQL CI benchmark retains the existing single-endpoint
40-request runs at concurrency 1 and 4, and adds 120 balanced mixed reads at
concurrency 8. Each record reports successful-request p50, p95, p99 and maximum
latency, status counts (including exception classes), total and successful
throughput, and whether the provisional 500 ms p95 target was observed. The
aggregate mixed throughput uses the complete mixed interval; per-endpoint
throughput uses the same interval to remain additive. Any non-200 response
fails the benchmark after evidence is written. The latency target is
observational in shared CI, not a hard production SLA or an alert threshold.

Set `FLOWOPS_BENCHMARK_REPORT` to a local output path to retain the JSON report.
CI uploads it as `postgres-console-benchmark` even if measured requests fail.
The report identifies its synthetic TestClient environment, database dialect,
fixture sizes and CI commit. It contains no connection strings, credentials,
response bodies or tenant data. The run is closed-loop: it does not model
real arrival rates, backlog drainage, external providers, HTTPS, or WAN
latency. A protected representative staging rehearsal and production alert
calibration remain open; do not close roadmap 2d from this artifact alone.


### Queue contention and recovery evidence

The same disposable PostgreSQL job now runs `python -m scripts.benchmark_queue`
before the API read benchmark. It uses 84 synthetic queue rows over four logical
arrival phases (12/48/24/0), with 4 or 8 concurrent claimers and bounded claim
budgets. Retryable and terminal failures and abandoned leases are injected
deterministically. Later phases advance logical time without sleeps; stale
owners are explicitly tested against the terminal completion fence.

The JSON artifact `benchmark-queue.json` records phase arrivals, backlog,
claim outcomes, successful/failed finalizations, observed p50/p95/p99
claim-and-finalize operation latency, throughput and invariant failures. The
hard gates are zero missing or unfinished jobs, zero duplicate finalizations,
zero unexpected errors, no attempt count over the configured budget and
backlog growth during overload followed by complete drainage. Terminal
injected failures are expected and counted, not hidden.

This measures PostgreSQL queue mechanics, not real worker execution, actual
scheduled arrival rates, wall-clock lease expiration, provider effects or
end-to-end staging latency. The logical phase clock intentionally avoids
network calls and timing-dependent sleeps. Representative staging and
credentialed integration evidence remain open.


### Paced wall-clock queue workload

`python -m scripts.benchmark_queue_arrivals` extends the existing logical-time
queue benchmark without replacing its evidence. Four concurrent claimers
process synthetic work with a fixed 150 ms service delay while a producer
targets 4/s for two seconds, 48/s for two seconds, and 12/s for four seconds.
Actual arrival rates, backlog, expected retries and terminal failures,
abandoned leases, end-to-end and claim/finalize latency percentiles, throughput
and drain time are written to `benchmark-queue-arrivals.json`. CI gates
missing/duplicate results, unexpected errors, over-budget attempts, nonzero
final backlog, failure injection, stale owner finalization, and backlog growth;
the synthetic p95 ceiling is 25 s and drain deadline 40 s. These intentionally
loose ceilings are regression safeguards, not customer-facing SLOs. No provider
or real workflow adapter is executed. Representative production staging,
real provider latency, distributed hosts and larger sustained tests remain open.


## Full migration-chain rehearsal (roadmap 2d)

The PostgreSQL CI job creates a separate empty disposable database named
`flowops_migration_rehearsal`, upgrades each revision from 0001 to the
current single head, and inserts synthetic records at the relevant revision
boundaries: 1,000 tickets, 50 onboarding requests/checklists, 50 runs and
their step attempts/events, and 50 legacy workforce employees/requests/tasks.
The final check compares every inserted column for every fixture and confirms
legacy workforce tenant fields remain unassigned. A second upgrade to head
must leave the records unchanged.

The `migration-rehearsal` JSON artifact records the revision sequence,
per-revision and total migration durations, fixture counts and reconciliation
outcome. A failed upgrade or comparison fails CI. The script refuses a
nonempty database, a non-loopback endpoint, a different database name or
missing disposable/development opt-in. It never downgrades or deletes data.

The 0001 baseline is metadata-driven; it creates many current tables early.
This validates the actual migration chain and representative synthetic
records, not reconstruction of every historical schema, production data
volume or a protected staging migration. Existing manual-ticket rollback
and backup/restore evidence remain required and unchanged.

The protected synthetic screenshot procedure in [portfolio-demo.md](portfolio-demo.md)
provides a repeatable browser identity/tenant check, forged-admin denial,
workforce-gate denial and complete page capture. Execute it only against an
explicitly authorized synthetic deployment with the real gateway configured.
An operator-supplied revision and successful page capture do not prove
Entra configuration, identity-provider logout or manual accessibility
acceptance; attach those separately before lifting any release gate.


## Verified integration evidence — 2026-12-13

- Review-only integration PR #144, revision `577ac6fcd0d3f10d2d2a8e13cd223d9498485b9b`: [CI run 49079839236](https://github.com/KhangTran69/flowops/actions/runs/49079839236) passed all 14 jobs. Coverage job: 927 passed, 94 skipped, 88.10% application coverage (87% minimum). PRs #141 and #143 also passed their corrected CI runs.
- PR #145, revision `60b7604122310273b09eea6039beb4571f6f301c`: [CI run 49080091624](https://github.com/KhangTran69/flowops/actions/runs/49080091624) passed for the private HTTP bridge adapter. Native Power Automate and Rewst workspace execution/export remain unverified.
- PRs #146 and #147 add protected screenshot role separation, a linked demo journey and provider-specific connector regressions. Do not treat draft implementation as accepted production evidence.
- The local React retirement rehearsal is opt-in, development-only, and requires simulated adapters. It does not retire workforce legacy routes or authorize production retirement. The current release gates remain in force until the corresponding protected browser, provider, accessibility and staging evidence is collected.

- Corrected PRs #148 (`a97aa0a`, [CI 49092269233](https://github.com/KhangTran69/flowops/actions/runs/49092269233)) and #149 (`b4b854e`, [CI 49092286094](https://github.com/KhangTran69/flowops/actions/runs/49092286094)) passed all 14 jobs. #149 coverage: 951 passed, 94 skipped, 88.14%.
- PR #150 (`01b27c8`, [CI 49092410472](https://github.com/KhangTran69/flowops/actions/runs/49092410472)) passed all 14 jobs: 963 passed, 94 skipped, 88.14%. Its strict event and receipt parsing rejects ambiguous JSON and classifies malformed replay results as uncertain.
- The subsequent review-only integration includes #151 (ServiceNow adapter/polling checkpoint regression), #152 (local workforce retirement and rollback), #153 (Power Automate WDL authoring candidate and Rewst task/receipt expression), and #154 (anonymous protected-read preflight). Combined CI and external acceptance are separate requirements. The native authoring files are not verified workspace exports; the workforce rehearsal does not enable production browser access.

External acceptance requires approved Entra identities and gateway configuration, scoped provider sandboxes, native workflow workspaces, manual keyboard/screen-reader review and representative protected PostgreSQL staging measurements. Hosting, public access and deployment require separate approval. None of the above candidate CI results establish those outcomes.

### Authorized protected staging read benchmark

`python -m scripts.benchmark_staging_console` measures real HTTPS API reads
with the existing closed-loop benchmark scenarios and provisional 500 ms p95
budget. It never seeds or changes remote data. Before running it, obtain
explicit authorization for a PostgreSQL-backed synthetic staging tenant,
seed at least 250 tickets titled Benchmark VPN ticket and 50 workflow runs
with synthetic employee names Bench 0 through Bench 49 using the approved
staging fixture procedure. Set FLOWOPS_STAGING_BENCHMARK_AUTHORIZED=1,
FLOWOPS_STAGING_BENCHMARK_ORIGIN, FLOWOPS_STAGING_BENCHMARK_TENANT (a dedicated
benchmark-* key), FLOWOPS_STAGING_BENCHMARK_DATABASE=postgresql,
FLOWOPS_STAGING_BENCHMARK_REVISION and a new FLOWOPS_STAGING_BENCHMARK_REPORT
path. Supply FLOWOPS_STAGING_BENCHMARK_BEARER from the approved secret store
for a scoped operator, never a global administrator. The tool verifies identity
and visible fixture counts before sending the bounded workload, never follows
redirects, reports no subject or row bodies, and exits nonzero for failed
reads or a provisional latency budget miss. The deployed revision and database
engine are operator declarations; verify them separately. Queue, migration,
manual accessibility and production threshold acceptance remain distinct.

The protected read workload has 363 requests including preflight. Use a
separate benchmark operator credential and set
`FLOWOPS_STAGING_BENCHMARK_REQUESTS_PER_MINUTE` to a reviewed budget no higher
than its effective staging admission limit (default 100, below the shipped
120/minute candidate). The runner budgets batches over a conservative
61-second rolling window and preserves the requested concurrency within each
batch. It includes deliberate waiting in throughput elapsed time, excludes
that waiting from individual HTTP latency, and reports pacing separately.
A 429 or any failed read still fails the benchmark; no rate limit is changed
or bypassed. Shared traffic or stricter gateway quotas may still cause failure.

## Verified integration evidence — 2026-12-14

- [PR #155, CI 49093163225](https://github.com/KhangTran69/flowops/actions/runs/49093163225) at `93c14c4`, [#156, CI 49093341333](https://github.com/KhangTran69/flowops/actions/runs/49093341333) at `92643f8`, and [#157, CI 49093439571](https://github.com/KhangTran69/flowops/actions/runs/49093439571) at `c559fb7` each passed all 14 jobs. The last coverage job recorded 999 passed, 94 skipped, 88.18% application coverage. These establish offline regression and isolated browser evidence, not protected staging or manual WCAG acceptance.
- [PR #158, CI 49223482278](https://github.com/KhangTran69/flowops/actions/runs/49223482278) at `7c12fca` passed all 14 jobs (1004 passed, 94 skipped, 88.21%). Generated trigger ticket identifiers now use the same path-safe lookup contract in REST and MCP; tenant denial is retained. MCP exposes read-only redacted connector checkpoints and trigger receipt metadata with the existing global-administrator authorization.
- The next integration incorporates #159 (pre-migration rejection of local console rehearsals), #160 (admission-budget pacing of the protected staging benchmark), and #161 (real Jira/ServiceNow adapter regression with competing PostgreSQL pollers and durable notification deduplication). Their exact combined revision still requires CI. These changes do not enable a production browser preview, change server rate limits or establish live provider acceptance.

The remaining external release gates and human approval requirements are unchanged. The coverage floor remains 87%; no deployment or merge is authorized by this evidence.

## Verified merged baseline — 2026-12-15

Merged main `fe2e4e9` passed all 14 CI jobs in
[run 49258639650](https://github.com/KhangTran69/flowops/actions/runs/49258639650)
with 1017 passed, 96 skipped and 88.22% application coverage.
The integrated provider replay and protected-release safeguards are included.
This is offline/isolated validation; the protected Entra, manual WCAG,
representative staging and native/live provider acceptance requirements remain open.

## Verified migration preview and candidate integration — 2026-12-15

- [PR #163](https://github.com/KhangTran69/flowops/pull/163), exact revision
  `12dff35b6f1af26c132f7729a01931ca01b1f3b9`, passed 14/14 CI jobs in
  [run 49480681226](https://github.com/KhangTran69/flowops/actions/runs/49480681226):
  1,024 passed, 96 skipped, 88.22% application coverage (87% minimum).
- The combined review candidate incorporates #164 React migration controls,
  #165 native authoring preflight, #167 checkpoint integrity, and #166 canary
  reconciliation. Earlier #164 runs failed on the missing additive OpenAPI
  migration precondition; the corrected snapshot includes it. The combined
  candidate still requires its own terminal CI evidence. Concurrent #169 adds
  a protected synthetic signed-session migration journey with missing-CSRF and
  cross-tenant denial. The combined branch also preserves focus on migration
  success, invalidates stale previews and rejects contradictory step changes.
  This is not real Entra or manual accessibility acceptance.
- Candidate recovery improvements compare every public table and sequence
  metadata before migration replay, and add monitoring rules and regression
  fixtures for a partial scrape outage and failed workflow jobs. These are
  proposed synthetic safeguards, not protected staging acceptance or evidence
  of durable external alert delivery. No release gate is lifted.


- Corrected [PR #164](https://github.com/KhangTran69/flowops/pull/164), revision
  `70117c3491521279a64dce80b29362b1a3665d77`, passed all 14 jobs in
  [CI 49481553873](https://github.com/KhangTran69/flowops/actions/runs/49481553873):
  1,024 passed, 96 skipped, 88.22% application coverage. This confirms the
  additive migration OpenAPI correction, not combined acceptance. At the
  evidence check, #168 run 49483015867 at b68d9db was still queued.
- Follow-up #170 adds local workforce error visibility, task filters and
  keyboard confirmation; strict finite JSON and consistent receipt checks
  across bridge authoring artifacts; a lost-acknowledgment replay regression;
  same-session release migration locking and target verification; and
  fixed-label receipt/callback monitoring with recovery tests. These changes
  require terminal CI and independent review. Real workspace export, protected
  Entra, manual WCAG, representative staging, durable external alert receipt,
  and public deployment are not established by these changes.

Current trigger receipt gauges use database aggregation rather than loading
all receipt rows. Workforce attention metrics use the database clock and
active request ownership; the existing global-admin metrics boundary is
unchanged. Prometheus uses max across replicas for shared state, warns on
persistent failed receipts or active workforce failures/overdue callbacks,
and clears alerts after the state is reconciled. These rules do not deliver
alerts to an external durable receiver or authorize production monitoring.

The opt-in [durable alert relay](runbooks/durable-alerts.md) persists custody
before acknowledging Alertmanager and requires an exact receiver receipt before
marking delivery complete. The `FlowOpsAlertRelayAttention` rule must route to
an independent on-call channel, never the relay it monitors. The standard demo
still does not configure external delivery. CI tests are proposed evidence;
protected remote acceptance and human escalation remain open.
