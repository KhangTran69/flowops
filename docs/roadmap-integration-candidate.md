# Roadmap integration candidate — November 29, 2026

This isolated branch is for validation, not a replacement for individual PR
review or authorization to merge or deploy.

| PR | Pinned head |
| --- | --- |
| 88 (includes React 79, 80, 83, 85) | 6acef8fe6b121cd19f6f35addac000ede3aaac51 |
| 81 | 3ff08790dfcd89c7d0c0938e2609a7bf3ff69ed2 |
| 82 | 7ef36eade2cbd61fa6a3d185c8415322dc8d9dc2 |
| 87 | 1ac04ca08b80a68a005409e37ea415762582dbeb |
| 91 | dbb515815b0b6db02da4210715444a4a45f3034f |
| 84 | 139924691fbde1f2fe0016c9e02e81b4dc554cb6 |
| 89 | a0a1fad6f20557b475dd2f1f7fb69d747275bb0c |
| 90 | 9e411c961000831f179270f4011be11e72cb33e4 |

Shared recovery #86 is included in #89's selected script. CI retains the
workforce and connector PostgreSQL modules, all existing PostgreSQL tests,
both queue benchmarks, API benchmark, evidence artifacts, browser and
monitoring gates. The combined job test module retains both console contract
and lease-fencing tests. Review individual changes before integrating; any
newer head requires reconciliation and new combined validation.

Review #86, #81, #82, #84, #87, #89, #90 and #91 independently; preserve
React #79/#80 → #83 → #85 → #88. Real Entra browser identity, provider
sandbox and watermark validation, representative staging and manual WCAG
remain release gates. No deployment is authorized by this branch.

The first combined run reproduced a missing local-only workforce browser
fixture flag. The follow-up restores the same flag used by #88 in browser CI
only; production workforce access is unchanged. It also includes the latest
account-configuration invalidation and notification attempt-budget changes.

The outbox chaos drill retains recovery and terminal-state assertions but now
counts both the abandoned and recovery claims. Only one successful simulated
send is observed; no exactly-once external effect is inferred.

Follow-up: protected operator workforce denial, focus navigation and active
retry lease guard, plus opt-in connector observed revision identities. Full
provider CDC and live workforce identity remain gated.

## Shared admission follow-up (#92)
Pinned head: c2cbefb4ed9fbbe209a9e7d4cad960bcf05f0369. Migration 0018 adds the PostgreSQL quota table.
The combined candidate preserves notification lease alerts alongside the
new admission alert and includes both PostgreSQL test modules. Review #92
before final release; old workers must be drained before any migration
rollback. Production browser identity remains disabled. The previously
validated combined head 70f28c7 passed 12/12 with 37 PostgreSQL tests.

Protected release preflight now rejects absent, disabled or invalid rate
limits before invoking migrations. Shared admission remains a prerequisite
for protected deployment, not approval to expose the service publicly.

## Workforce dispatch and coverage follow-up

The candidate includes #88 at 6acef8fe6b121cd19f6f35addac000ede3aaac51: an expired or replaced workforce
claim cannot enter the external dispatch path or overwrite a newer owner
through a preflight terminal update. A live n8n claim must have enough time
remaining for the configured HTTP timeout. Cancellation after the last
check and remote processing after a timeout remain uncertain external effects.
Offline regressions cover expired and nearly expired ownership and stale
preflight completion. The 84% coverage floor from merged #93 is retained.
The current integration branch remains divergent from main; this change is
an additive reconciliation, not a complete merge or a validated release.

Draft #95 (dfcf744758d857b8296a5e19bd7b9b4981b001ba) adds an explicit disposable reset confirmation,
atomic reset/reseed and development/simulated-adapter guards for both seed
utilities. The previous #88 head was merged into its stacked base while the
new dispatch correction was being prepared; draft #96 carries that correction
for review. Neither new head has been independently validated yet.

## Quota boundary follow-up

#92 now includes 0dd2004fd3cf0d3e48d2c6795e324298e67fa19f: quota ownership is acquired before sampling database
clock time. Added PostgreSQL regressions for a minute rollover, backwards
clock, lock ownership at sampling and retryable admission failure. The new
locking read adds a round trip; no throughput claim is made. CI is pending.

Draft #97 (d10765788aa1057aab3d5665ecb2e908a6273a8a) adds keyboard focus entry/return for workforce request and
asset history panels and full-width action forms on mobile. Its browser
journey includes keyboard activation and narrow-screen overflow checks.
Manual accessibility evaluation and new CI are still pending. #95 at dfcf744
and #96 at 6acef8f independently passed all 12 CI jobs; the historical
combined 71d5e4b push also completed successfully (run 46202555239).

## Reconciled main and operator recovery follow-up

Main at 13fd8c7bc3300f58821fdfd9cbef95b48be811c6 includes #89 and the previous #90 head (75cffb4).
Recursive tree comparison found 13 overlapping main changes; their differing
lines were reconciled by the existing candidate's React, shared admission and
CI additions. The integration-only commit records main as a second parent;
no pull request is merged and no deployment is authorized.

#97 at bdd002c passed 12/12 (46203241481); combined 6062069 passed
12/12 (46203249345); #92 at 0dd2004 passed 12/12 (46202889575).
New pinned changes: #98 debbd88 (Vercel automatic Git deployment policy),
#99 d7a46db (connector edit/checkpoint serialization), #96 47bb217
(PostgreSQL worker cancellation and timeout regression tests). These new
heads require independent and consolidated CI. Existing Vercel failures
are external quota statuses, not GitHub CI outcomes. The Vercel configuration
root and project settings remain unverified; no required check is removed.

Review order: merged #89 and #90 are prerequisites; #98, #95, #92 and #99
are independently reviewable, subject to resolving their current base
conflicts and retesting. Reconcile #94 analytics into the remaining React
stack; review #96 and #97 on the existing triggers/KB base before moving the
stack to main. Confirm CI for each actual resulting head before release.
Real identity, provider sandboxes, representative staging and manual WCAG
remain gates. The isolated candidate is not evidence that all individual
PRs can yet merge without conflicts.

## Identity, recovery and operator lifecycle follow-up

Main 74a3a12485ae552bf552bbc1ad75afea2e92bc6b includes merged #98; its three changed Vercel files match this
candidate exactly. #98 at 7e3c6a0, #96 at 47bb217, #92 at 9b56f87 and the
previous combined 094a6e4 each passed all 12 CI jobs. The latter passed
47 PostgreSQL tests and drained all 152 paced synthetic jobs. These are
historical, not new staging measurements.

New pins: #100 8f193a9 (bounded JWKS retrieval and rotation), #96 520f041
(callback-first delivery finalization, timeout and DB-finalization fault
injection), #99 c33142e (disabled connector scan restart), #97 a8aaa4b
(accessible request errors and synthetic offboarding lifecycle). The workforce
route combines callback fencing with existing shared rate-limit enforcement.
The OpenAPI snapshot includes the intentional connector restart endpoint;
CI must independently verify the generated snapshot. Production identity,
provider sandboxes, staging, manual WCAG and Vercel project root verification
remain required. No external deployment was authorized.

#96 follow-up d74f792a722119d8c472d2cc8c9a3a3f9a1bc0e7 distinguishes cancellation-first from
callback-first transaction order: a committed provider report remains
DELIVERED even when the parent request is subsequently cancelled. The
first run reproduced the prior assertion mismatch; the new head needs CI.
