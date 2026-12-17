# FlowOps — Long-Term Improvement Plan

This is the working roadmap for evolving FlowOps from a feature-complete local
prototype into a deployable, portfolio-grade automation platform. It extends
the merged `improvement/roadmap-*` PR series (#51, #52) and the open release
validation line (#53); it does not replace them.

**Status of this document:** proposed 2026-11-27 against `main` @ `057c745`.
Review it whenever a release gate opens or closes; update the checkboxes as
work lands. It is the source of truth for *what is next*; the
[README](../README.md) documents *what exists*, and
[architecture](architecture.md) documents *how it works*.

---

## Combined candidate reconciliation — 2026-12-17

- `main` now contains merged #163 at `9619e13c46e45bfb947026bf49fbafc4f33b4a95`; its tree is identical to the previously validated #163 revision. The integration preserves the complete #172 ancestry.
- [PR #172 CI 49488218988](https://github.com/KhangTran69/flowops/actions/runs/49488218988) at `e033651127bd96754b74afab463bdef45378c7f3`: 12/14 jobs passed; 1,127 regression tests passed, 117 skipped, 88.44% application coverage. PostgreSQL reliability tests separately passed 147 with one skipped. The browser and disposable PostgreSQL benchmark steps failed.
- The responsive browser assertion now checks the visible record at desktop and mobile widths. PostgreSQL benchmark data is created in a dedicated database and migrated from empty, separate from ORM-resetting test fixtures. These corrections preserve the workload, coverage floor, browser journeys and migration checks. Candidate CI remains required.
- Dependabot #173 CI 49661064859 failed dependency installation on Python 3.10 after discarding universal lock markers (including the coverage fallback). The integration carries its four intended version updates while preserving the existing Python 3.10 and cross-platform pins. Full dependency installation and validation remain required.
- No independent review or external acceptance is established by these historical results. Manual accessibility, protected Entra, representative staging, live connectors and native bridges, independent external alert custody and the public demo remain gated.

The first corrected integration [#174, CI 50009651740](https://github.com/KhangTran69/flowops/actions/runs/50009651740) at `00a08f6266dad67796b886534fbb50078f3df38a` passed 13/14 jobs, including all four Python versions, 1,127 passed (117 skipped), 88.44% application coverage, PostgreSQL reliability and disposable benchmarks, and isolated/protected synthetic browser journeys. The new sole failure was npm audit on transitive semver 6.3.1 (GHSA-rfgr-cjwv-66j6). The lock is advanced to the patched 6.3.2 within both existing Babel dependency ranges, leaving the moderate advisory gate in place. Exact-revision CI must confirm the update.

## Verified main baseline — 2026-12-15

- Integration [PR #162](https://github.com/KhangTran69/flowops/pull/162) at
  `90546a4` passed all 14 CI jobs in
  [run 49224232224](https://github.com/KhangTran69/flowops/actions/runs/49224232224).
  The merged `main` revision `fe2e4e9` independently passed all 14 jobs in
  [run 49258639650](https://github.com/KhangTran69/flowops/actions/runs/49258639650):
  1017 passed, 96 skipped, 88.22% application coverage (87% floor).
  Protected environment acceptance and external release gates remain open.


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

The follow-up candidate adds workforce task filtering, recent automation-error
visibility and accessible action confirmation, plus rejection of exponent-overflow
JSON in provider pages and incremental checkpoints. Its browser and offline
regressions require CI; this does not release workforce browser access.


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


- The durable alert candidate adds migration 0019, a private authenticated
  Alertmanager intake and receiver inbox, a persisted bounded retry budget,
  fenced concurrent claims, immutable event IDs, strict acknowledgment checks,
  explicit operator requeue and a separate escalation signal. Offline and
  PostgreSQL tests exercise lost acknowledgment, duplicate receipt, stale owner,
  interruption, retry exhaustion and recovery; CI evidence remains pending.
  Actual protected alert delivery, independent on-call escalation and production
  deployment remain gated. See [durable alerts](runbooks/durable-alerts.md).


The guided demo mutation path now rejects non-loopback origins before network
access and requires an explicit disposable-stack opt-in for the six-stop
journey. Local bearer and signing credentials are no longer passed as command
arguments. This is a release safety improvement; deployed demo acceptance
remains open.


The deployment candidate now packages API and React build revision metadata,
requires a valid packaged marker before protected Fly migrations, and checks
both served revisions before and after protected screenshot capture. CI
checks markers against the actual checkout. This is build verification, not
independent provider image attestation or deployed acceptance.

The request-detail parity candidate adds typed checklist and action-attempt
history and pre-run approval using the existing operator API. Run control
visibility now matches the backend's actual terminal-state semantics. Browser and proxy regressions require CI. The proxy's fixed pre-run constraint is checked under the request lock so it
cannot become an alternate run-time approval path. Manual execution,
completion and ChatOps parity remain open, along with production workforce
identity and retirement acceptance.

Trigger notification reconciliation now carries a stable receiver dedupe
key and original normalized fingerprint. Claim and fenced completion audit
records share that key; interrupted claims remain visible without an invented
outcome. SQLite and PostgreSQL takeover regressions are added; actual provider
receipt acceptance remains pending.

The local workforce detail port now includes employee email, department and
start date, readable approval evidence, setup progress, task ownership and
asset-status filtering. Synthetic browser assertions are added; the protected
workforce browser gate remains in force.

The Docker backup rehearsal now includes a distinct synthetic sender/receiver
custody restore, preserving an abandoned lease and committed receipt through
separate pg_dump/restore operations and reconciling the original event after
takeover. This is an added CI scenario, not a measured acceptance result.

## Verified integration evidence — 2026-12-14

- [PR #155, CI 49093163225](https://github.com/KhangTran69/flowops/actions/runs/49093163225) at `93c14c4`, [#156, CI 49093341333](https://github.com/KhangTran69/flowops/actions/runs/49093341333) at `92643f8`, and [#157, CI 49093439571](https://github.com/KhangTran69/flowops/actions/runs/49093439571) at `c559fb7` each passed all 14 jobs. The last coverage job recorded 999 passed, 94 skipped, 88.18% application coverage. These establish offline regression and isolated browser evidence, not protected staging or manual WCAG acceptance.
- [PR #158, CI 49223482278](https://github.com/KhangTran69/flowops/actions/runs/49223482278) at `7c12fca` passed all 14 jobs (1004 passed, 94 skipped, 88.21%). Generated trigger ticket identifiers now use the same path-safe lookup contract in REST and MCP; tenant denial is retained. MCP exposes read-only redacted connector checkpoints and trigger receipt metadata with the existing global-administrator authorization.
- The next integration incorporates #159 (pre-migration rejection of local console rehearsals), #160 (admission-budget pacing of the protected staging benchmark), and #161 (real Jira/ServiceNow adapter regression with competing PostgreSQL pollers and durable notification deduplication). Their exact combined revision still requires CI. These changes do not enable a production browser preview, change server rate limits or establish live provider acceptance.

The remaining external release gates and human approval requirements are unchanged. The coverage floor remains 87%; no deployment or merge is authorized by this evidence.

## Verified integration evidence — 2026-12-13

- Review-only integration PR #144, revision `577ac6fcd0d3f10d2d2a8e13cd223d9498485b9b`: [CI run 49079839236](https://github.com/KhangTran69/flowops/actions/runs/49079839236) passed all 14 jobs. Coverage job: 927 passed, 94 skipped, 88.10% application coverage (87% minimum). PRs #141 and #143 also passed their corrected CI runs.
- PR #145, revision `60b7604122310273b09eea6039beb4571f6f301c`: [CI run 49080091624](https://github.com/KhangTran69/flowops/actions/runs/49080091624) passed for the private HTTP bridge adapter. Native Power Automate and Rewst workspace execution/export remain unverified.
- PRs #146 and #147 add protected screenshot role separation, a linked demo journey and provider-specific connector regressions. Do not treat draft implementation as accepted production evidence.
- The local React retirement rehearsal is opt-in, development-only, and requires simulated adapters. It does not retire workforce legacy routes or authorize production retirement. The current release gates remain in force until the corresponding protected browser, provider, accessibility and staging evidence is collected.

- Corrected PRs #148 (`a97aa0a`, [CI 49092269233](https://github.com/KhangTran69/flowops/actions/runs/49092269233)) and #149 (`b4b854e`, [CI 49092286094](https://github.com/KhangTran69/flowops/actions/runs/49092286094)) passed all 14 jobs. #149 coverage: 951 passed, 94 skipped, 88.14%.
- PR #150 (`01b27c8`, [CI 49092410472](https://github.com/KhangTran69/flowops/actions/runs/49092410472)) passed all 14 jobs: 963 passed, 94 skipped, 88.14%. Its strict event and receipt parsing rejects ambiguous JSON and classifies malformed replay results as uncertain.
- The subsequent review-only integration includes #151 (ServiceNow adapter/polling checkpoint regression), #152 (local workforce retirement and rollback), #153 (Power Automate WDL authoring candidate and Rewst task/receipt expression), and #154 (anonymous protected-read preflight). Combined CI and external acceptance are separate requirements. The native authoring files are not verified workspace exports; the workforce rehearsal does not enable production browser access.

External acceptance requires approved Entra identities and gateway configuration, scoped provider sandboxes, native workflow workspaces, manual keyboard/screen-reader review and representative protected PostgreSQL staging measurements. Hosting, public access and deployment require separate approval. None of the above candidate CI results establish those outcomes.


## Where the project stands (verified 2026-11-27)

- `main` is green across all six CI jobs (Python 3.10–3.13 matrix,
  Docker/Postgres, PostgreSQL reliability, command-center build, Chromium
  browser smoke, monitoring-rule tests). Local suite: **459 passed, 21
  skipped** (the skips are PostgreSQL-only tests).
- Milestones v0.1 → v1.5 are done at simulated-integration level: tickets,
  routing, onboarding/offboarding, versioned DAGs with predicates/joins/SLA
  timers, durable leased jobs, multi-tenant (GDAP-style) fencing, event
  triggers + connectors, workforce module, operational analytics, an
  observability stack, and a React **command center** behind an allowlist
  proxy.
- Alembic owns the schema (16 migrations); Dependabot groups weekly bumps;
  security hardening has been continuous (#34–#46: tenant fencing, webhook
  SSRF controls, secret redaction, trigger scheduler leases).
- PR #53 (release validation: durable session revocation, concurrency,
  accessibility, delivery visibility) is green and mergeable at the time of
  writing.

### The honest gaps

Evidence-based; each one is addressed by a phase below.

| # | Gap | Evidence |
|---|-----|----------|
| 1 | **Five release gates are open** and block any real deployment: production identity provider/gateway, workforce browser sign-in, backup/restore rehearsal, full WCAG audit, live (credentialed) connectors. Staging latency + migration validation are also pending. | PR #51–#53 bodies; `docs/console-monitoring.md`; `command-center/README.md` ("No production workforce browser release is authorized") |
| 2 | **Two parallel operator UIs are drifting.** 23 Jinja templates vs 11 React pages. Analytics, triggers, workflow jobs, notifications, knowledge base, and the whole workforce module exist only in Jinja; the Jinja console is kept "while validating React parity" with no parity checklist. | `src/templates/` vs `command-center/src/pages/`; `command-center/README.md` |
| 3 | **`src/api.py` is a 3,158-line monolith** with a ~1,430-line onboarding/offboarding section. Router extraction stopped at tickets/AI/monitoring. It is the highest-conflict file in the repo for parallel bot/IDE work. | `grep -c "@app." src/api.py` → 53 app-level routes; section banners at lines 289–2860 |
| 4 | ~~Offboarding DAG parity~~ **resolved during planning**: the ledger already consults the graph resolver (`workflow.missing_prerequisites` + skipped guard) and `offboarding-dag` is selectable; only the docs and edge-order tests were missing (now added). | `tests/test_offboarding.py::test_dag_ledger_rejects_out_of_order_completion` |
| 5 | **Docs actively mislead.** README claims "321 passed" (real: 459), its project-structure section omits 16 shipped modules (`analytics.py`, `connectors.py`, `triggers.py`, `idempotency.py`, `workforce_worker.py`, …), and `docs/dev-notes/HANDOFF_PROMPT.md` still says "no migration framework yet" and "the API has no auth yet". Anyone (human or IDE agent) starting from the handoff prompt gets a wrong model of the system. | `grep` counts vs suite output; `docs/dev-notes/HANDOFF_PROMPT.md` |
| 6 | **Documented reliability limits have no scheduled owner**: at-least-once webhook delivery outside the reservation transaction, wall-clock lease staleness, in-process rate limiting that is not multi-process safe. | `docs/dev-notes/HANDOFF_PROMPT.md` "Known reliability limits"; README auth section |
| 7 | **Monitoring exists but is not operated.** Alert rules ship with provisional thresholds and are "not installed or activated"; alert thresholds have never seen a representative workload. | `docs/console-monitoring.md`; `monitoring/flowops-alerts.yml` |
| 8 | **Connector polling state is shallow.** Per-connector cursors store a batch count, not a real incremental cursor, and there are no per-source setup runbooks. | `src/connectors.py` (`cursor_json` = `{"last_batch": N}`) |

---

## Guiding principles (unchanged from the repo's own guardrails)

1. Offline, deterministic tests; no test ever touches the network.
2. Additive schema only; Alembic owns migrations; old databases keep opening.
3. Existing API contracts are sacred; new fields are additive and nullable.
4. Fail closed on unknown identifiers, tenants, and credentials.
5. Sensitive actions stay behind explicit human approval gates.
6. No new frameworks without an explicit decision recorded in this file.
7. Keep it interview-readable: small modules, plain-English runbooks.

---

## Phase 0 — Stabilize the baseline (immediate, ≤ 1 week)

Small, unglamorous, unblocks everything else.

- [x] Merge PR #53 once its consolidated CI is green (it is the current
      release-validation head; later phases assume its session-revocation and
      accessibility work). — merged 2026-11-27.
- [x] **Docs debt sweep** (closes gap 5):
  - Refresh README "Running the tests" count policy: stop pinning counts in
    prose — link the CI badge and say "the suite is fully offline; PostgreSQL
    tests opt in via `FLOWOPS_TEST_POSTGRES_URL`".
  - Add the 16 missing modules to the README project-structure tree.
  - Rewrite `docs/dev-notes/HANDOFF_PROMPT.md` against current reality
    (Alembic exists, auth exists, 459+ tests, dual UI, workforce module,
    command center). It is the entry point for IDE agents; a wrong handoff
    prompt causes duplicate/conflicting work — this repo has already paid
    that cost (PR #12 was closed as a superseded parallel rewrite).
  - Extend `AGENTS.md` to describe both run modes (Base44 sandbox and local
    venv) and point contributors at this roadmap.
- [x] **Environment refresh procedure**: add a one-liner to the README dev
      setup — after pulling, reinstall pinned deps
      (`pip install -r requirements-dev.txt`). Rationale: a stale local venv
      (`mcp` 1.30 vs pinned 2.3.0) currently breaks test collection for two
      files while CI stays green, which looks like a repo bug but isn't.
- [x] Adopt a lightweight **contribution protocol** for the concurrent IDE/bot
      workflows that already exist here: one PR per concern, rebase on `main`
      before opening, roadmap checkbox updates belong in the PR body. — now in
      `AGENTS.md`.

**Definition of done:** PR #53 merged; every doc claim about tests, auth, and
migrations matches the code; a fresh clone + README instructions produce a
green suite on the first try.

---

## Phase 1 — Consolidate the platform (1–3 weeks)

One API, one workflow engine, one operator console trajectory.

### 1a. Finish the API decomposition (closes gap 3)

- [x] Extract `src/routes/monitoring.py` (#56), `src/routes/ai.py` (#57), and
      `src/routes/onboarding.py` (#58) from `src/api.py`, following the
      existing router pattern. `src/api.py`: 3,158 -> 1,177 lines.
- [x] Guardrail: byte-identical OpenAPI. `scripts/dump_openapi.py` dumps the
      spec; CI diffs it against the committed `tests/openapi_snapshot.json`
      on every matrix leg. The command-center `contracts.ts` and runtime
      validators (#51/#52 work) prove the frontend still agrees.
      Intentional API changes regenerate the snapshot in the same PR.
- [x] Extract the remaining tickets/intake section as `src/routes/tickets.py`
      (#60), consolidating the tenant access/scoping helpers into
      `src/deps.py` and moving `AI_ADAPTER` beside its only consumer.
      `src/api.py`: 3,158 -> 605 lines — app assembly, middleware,
      idempotency aliases, service routes, and the durable-jobs section.
      Lesson from #56/#58/#60, applied going forward: after moving code,
      tests that monkeypatch module attributes must repoint at the module
      that now owns the callable — including `original = api.X` attribute
      reads and PostgreSQL-only variants that only CI exercises (the
      postgres outbox test missed exactly this until CI caught it).

### 1b. Offboarding DAG parity (closes gap 4) — verified, docs corrected

Found already implemented during execution: the ledger consults
`workflow.missing_prerequisites` and rejects skipped steps, and
`offboarding-dag` is registered in `TEMPLATES`. What was missing is now done:

- [x] Edge-order tests on the ledger: out-of-order completion returns 409
      naming the blocker and leaves no ledger row; a skipped step returns 409
      (`tests/test_offboarding.py`).
- [x] Stale "flat template on purpose" caveat removed from
      `docs/architecture.md` and the `src/onboarding.py` comment; flat
      templates remain the defaults for backward compatibility.
- [x] Optional deepening: ledger replay after a runtime definition migration,
      and PostgreSQL variants of the two new tests. Verified on merged
      main at `fe2e4e9` by the PostgreSQL reliability job in
      [CI 49258639650](https://github.com/KhangTran69/flowops/actions/runs/49258639650).

### 1c. One operator console (closes gap 2, sets up Phase 2)

Decide the trajectory explicitly: **the React command center is the operator
console; the Jinja console is frozen and then retired.**

- [x] Write the parity checklist into `command-center/README.md` — pages
      missing today: analytics, triggers (+ connector webhook surface),
      workflow jobs, notifications/outbox, knowledge base, workforce module.
      Each port = typed contract in `contracts.ts` + runtime response
      validation + a browser-smoke journey step (the patterns #51–#53 already
      established).
- [ ] Port in that order (operator value × frequency): workflow jobs →
      notifications → analytics → triggers → knowledge base → workforce.
- [x] Keep `/dashboard` (public monitoring) and `/` (landing) server-rendered;
      they are not operator surfaces.
- [ ] Only after parity + browser tests pass: hide Jinja `/ui/*` routes behind
      a flag for one release, then remove them. Never two live consoles.

**Definition of done:** OpenAPI diff green in CI; offboarding DAG selectable
with parity tests; command-center covers every operator page with typed
contracts; a documented flag flips the Jinja console off.

---

## Phase 2 — Open the release gates (2–4 weeks, partly external)

These are the project's *own* declared gates (PR #51–#53, console-monitoring).
"Deployment-ready" means every box here is checked with evidence, not vibes.

### 2a. Production identity (gate 1, the hardest)

- [ ] Configure a real Entra app registration (interactive browser sign-in or
      gateway-issued per-user tokens; the console deliberately does not
      implement its own login flow).
- [x] Verify the gateway strips client-supplied identity headers
      (`X-User-Role`, `X-User-Email`, `X-Actor-Email`) — there is already a
      security regression suite in `command-center/server/*.test.mjs`; extend
      it to prove strip-before-forward with a fake upstream.
      — done 2026-11-28: `docker/nginx/default.conf` empties the three
      headers on the app location and
      `command-center/server/gateway.test.mjs` proves strip-before-forward
      by running the real config under nginx with a fake upstream.
- [ ] Lift the workforce browser release gate (`docs/console-monitoring.md`)
      only after an independently tested sign-in journey exists in the
      browser-smoke suite against a protected backend.

### 2b. Data safety rehearsal (gate 2)

- [x] Script a backup/restore rehearsal: `pg_dump`/restore into a clean
      stack, `alembic upgrade head` replay, row-count + spot-check
      reconciliation, measure the window. Document as
      `docs/runbooks/backup-restore.md` with the actual commands and timings.
      — done 2026-11-28: `scripts/backup_restore_rehearsal.sh` (writers
      paused for a deterministic dump, restore with `ON_ERROR_STOP=1`,
      9-table reconciliation + verbatim fixture spot checks, per-stage wall
      time; both failure gates proven red on planted violations) runs as a
      "Backup-restore rehearsal" CI step with a timings artifact; measured
      window 5.9 s at demo scale (2026-11-28).
- [x] Run the manual-ticket migration (0016) on a restored copy before ever
      running it on "real" data — the command-center README already requires
      this; make the rehearsal the proof.
      — done 2026-11-28: the rehearsal runs
      `scripts/check_manual_ticket_migration.py` (0016 down/up roundtrip)
      against the restored, explicitly-disposable copy; verified
      `MIGRATION_ROUNDTRIP: PASS` on 2026-11-28.

### 2c. Accessibility audit (gate 3)

- [ ] CI already runs axe-core checks; add a manual pass (keyboard-only,
      screen reader) over the top five command-center flows, file findings as
      issues, fix, and record the audit date + tool versions in
      `docs/console-monitoring.md`.

### 2d. Representative performance + migration validation (gate 4)

- [ ] Use `python -m src.bench` and `scripts/benchmark_console.py` against a
      Postgres-backed staging stack (not SQLite) with the acceptance workload
      (#52: 250+ tickets, 50 runs). Record real p95 numbers and set alert
      thresholds from them — this is what `docs/console-monitoring.md` says
      the provisional thresholds are waiting for.
- [ ] Rehearse the full migration chain (0001 → head) on a
      representative-size database; record duration.

### 2e. Live connectors (gate 5, optional by design)

- [ ] Keep simulated adapters as the default. Wire one real integration
      end-to-end (Microsoft Graph is the natural first: credentials +
      tenant + one onboarding action) behind `.env`, with the tenant-scoped
      webhook keys already supported.
- [ ] Write per-source setup runbooks (`docs/runbooks/connectors-<source>.md`)
      and add real incremental cursors where the source supports them
      (closes gap 8: Jira `updated>=`, ServiceNow `sys_updated_on`, Slack
      `ts` high-water marks — replacing the batch-count cursor).

### 2f. Operate the monitoring (closes gap 7)

- [ ] Install the Prometheus + Grafana stack from `docker/` with the shipped
      alert rules; replace provisional thresholds with the staging-measured
      ones from 2d.
- [ ] Add one synthetic canary (workflow run per hour) so "silence" is
      distinguishable from "healthy".

**Definition of done:** each gate has a dated evidence artifact (test output,
rehearsal log, audit report, measured thresholds) linked from
`docs/console-monitoring.md`, and the "not authorized" caveats in
`command-center/README.md` are updated by the PR that lifts each gate.

---

## Phase 3 — Reliability depth (ongoing, behind the gates)

Scheduled owners for the documented limits (gap 6), in priority order:

- [ ] **Multi-process rate limiting — decision recorded 2026-11-28: deferred
      until a multi-replica deployment exists.** The limiter is off by
      default (`FLOWOPS_RATE_LIMIT_PER_MINUTE` unset) and single-process by
      design; Phase 2's staging deployment is the earliest point where the
      limitation becomes real. Implement then: a DB-backed token bucket
      (no new infra — SQLAlchemy + conditional updates, same fencing pattern
      as jobs), keeping the in-process path for single-process dev.
- [ ] **Delivery reconciliation ledger.** At-least-once webhook delivery is
      fine, but make duplicates *visible*: record delivery attempts keyed by
      event fingerprint (the `events.fingerprint` column already exists) so
      operators can query "what did we actually send?" and receivers get a
      documented dedupe key per event type. Sequencing note: land this with
      the Phase 2e live-connector work, where real delivery traffic first
      makes duplicate visibility matter.
- [ ] **Clock-skew-tolerant leases.** Documented limit: wall-clock takeover.
      Evaluate DB-time (`now()`) lease comparisons for Postgres and
      monotonic-heartbeat staleness for the worker; if adopted, note it as
      the one place SQLite/Postgres semantics intentionally differ.
- [x] **Chaos drills.** `tests/test_chaos_drills.py`: takeover storm (eight
      concurrent claimers, exactly one winner, recovery completes at
      attempts == 2), scheduler killed mid-tick (lease takeover enqueues each
      ready step exactly once), outbox worker killed mid-delivery (claimed
      row is skipped until its lease expires, then delivered exactly once).
      Gate held: a simulated crash never loses a committed side effect and
      never double-fires a lease.
- [x] **Coverage instrumentation.** `pytest-cov` added to
      `requirements-dev.in`; floor measured from the real baseline and
      enforced by the CI `coverage` job plus `scripts/coverage.sh`:
      **87%** (original baseline 83.6% on 2026-11-28; subsequently raised). Raise the floor as coverage
      improves; never lower it to make a PR pass. The 14 `pragma: no cover`
      markers are still unaudited — review them when touching those files.

---

## Phase 4 — Product surface (portfolio value; overlaps Phase 2)

The README's last unchecked roadmap item is "v1.0 — Public deployment and
screenshots". This phase is that item, made concrete:

- [ ] **Deploy a public demo**: small VPS/Fly/Render instance, Postgres,
      `FLOWOPS_AUTH_REQUIRED=true`, seeded demo tenant, read-only demo
      credentials, simulated adapters. HTTPS + the gateway pattern from 2a.
      *Decision recorded 2026-11-28: Fly.io is the primary target (one app
      with `[processes]` groups fits the worker/scheduler/timers/outbox
      topology; `deploy/fly.toml` + `deploy/README.md`), Render is the
      fallback. Follow-up decision: Fly runs with container-start migrations
      disabled (six machines would race alembic) — moving "migrations as
      release step" into the release pipeline properly is still open.*
- [ ] **Screenshot pack** for the README/portfolio: landing, dashboard,
      command center (runs/definitions/analytics), an approval journey, and
      the analytics page — generated from the deployed demo, stored in-tree
      or linked.
- [ ] **Guided demo script**: extend `scripts/demo_smoke.sh` into a
      "day in the life" offline journey — ticket in → trigger fires →
      workflow runs → approval gate → SLA timer escalates → analytics shows
      the result — with narration matching `docs/portfolio-demo.md`.
- [ ] **MCP surface expansion**: cover workflow definitions, runs, and
      trigger read paths in `src/mcp_server.py` (read-only first,
      `FLOWOPS_MCP_ALLOW_WRITES` already gates the rest), so "AI agent
      operates the platform" is demonstrable live, not just documented.
- [ ] **Automation-library growth**: one new exported flow per bridge
      (n8n / Power Automate / Rewst) that exercises triggers → workflow,
      proving the "move workflows between tools" pitch in the README.

---

## Explicit non-goals

- No Celery/Kafka/Redis/Terraform/Kubernetes — the durable-jobs + leases +
  outbox pattern is the architecture; new infrastructure needs a written
  decision here first.
- No rewrite of the workflow engine, expressions evaluator, or scheduler —
  they are tested, hardened, and documented.
- No production tenant data, no real PII in seeds, no credentialed CI.
- No second workflow engine in the React console; it is a client for the
  FastAPI boundary, full stop.

## Risk register

| Risk | Mitigation |
|------|------------|
| Concurrent IDE/bot work produces parallel rewrites (it already happened once) | This file is the single plan of record; PR bodies must tick its boxes; handoff prompt kept accurate (Phase 0) |
| `src/api.py` monolith causes merge conflicts between parallel efforts | Phase 1a decomposition first; OpenAPI-diff CI guard |
| Jinja/React consoles drift silently | Parity checklist lives in `command-center/README.md`; one console trajectory decided in 1c |
| Local venv drift masquerading as repo bugs | Phase 0 pinned-install refresh note; CI remains the authority |
| Release gates lifted without evidence | Each gate needs a dated artifact linked from `docs/console-monitoring.md` |
| Docs rot (already at 459-vs-321) | Counts removed from prose; structure section reviewed at each phase boundary |

## Sequencing summary

```
Phase 0  ──►  Phase 1a (API split) ──►  Phase 1b/1c (engine parity, one console)
   │                                            │
   └──►  docs debt (same week)                 ▼
                                    Phase 2 gates (identity → data safety →
                                    a11y → performance → connectors → monitoring)
                                                 │
                                                 ▼
                              Phase 3 reliability depth (ongoing)
                                                 │
                                                 ▼
                              Phase 4 public demo + screenshots (after 2a/2b)
```

Phases 3 and 4 can interleave with Phase 2 once 1c lands; nothing in Phase 4
ships publicly before the identity and backup gates (2a, 2b) are closed.
