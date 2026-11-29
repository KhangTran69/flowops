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

## Queue claim scope and MCP identifier follow-up

Main c2c29598652e901b2602fe4602fbbee1f39ae31d is an ancestor of the previous candidate e9edfcb54ed350bd229481e802ee1e7e18d1843c. That candidate passed all 12 CI jobs (run 46242403341). Its included heads for #97 (aeaaf4d), #99 (63f2dda) and #100 (d888b33) also passed all 12 CI jobs independently (runs 46242130478, 46241921972 and 46242001373). The earlier #97 browser failure at 42c5bd5 is superseded by its passing head.

New pins: #101 80a0f84d63288a2d606e698a01385abc129232bf limits PostgreSQL job claim locking to a single candidate and adds an interleaved-session regression; #102 6ab2edc23a87f9be712f5c2cb1d88be132ab0696 rejects malformed MCP ticket identifiers before HTTP dispatch and tests positive and negative numeric IDs. All four changed code/test paths matched main in the previous candidate before applying the respective PR blobs. Independent and combined CI for the new pins remain pending. The 84% coverage floor, dependency versions, benchmark acceptance criteria, and all release gates are unchanged. No production identity, provider sandbox, representative staging, manual accessibility or deployment evidence is inferred.

## Connector ingress operator fence (#103)

#101 at 80a0f84 passed all 12 CI jobs (46242657012). The subsequent #102 and combined f621a0e runs were still in progress at this checkpoint. New stacked draft #103 37ac69dd2a3b1c01356b89575c631589b835ed92 reloads the enabled connector and takes a PostgreSQL row lock after bounded body receipt, before provider verification and event ingestion. Two PostgreSQL cases commit a disable or deletion during body receipt and assert that no event is accepted. Both affected files matched #99's pinned head before applying #103. The #99/#103 review order and all external release gates remain in force; new consolidated validation is pending.

## Notification claim contention and JWT decoder recovery

The previous candidate 1367836a5d5501383c79128830c24915c68b3fe0 passed all 12 CI jobs (46243319207). Drafts #97, #99, #100, #101, #102 and #103 at their pinned heads each passed all 12 jobs independently; #103 run 46243246208 completed successfully. New pins: #104 4dc4f1986a8dbd4c6b3fd606f26fc73349c596ab selects one PostgreSQL notification claim at a time, preserving the ten-candidate abandoned-attempt scan budget; #105 6090d64ed08e489c5898335ba3477182587084df rejects malformed JWT decoder recursion and preserves successful authentication following a parser failure. #104 is independent; #105 depends on #100. Both sets of changed paths matched their respective bases in the previous candidate. The coverage floor, benchmark criteria and deployment restrictions remain unchanged. New independent and combined CI are required. No live provider, staging or manual accessibility evidence is inferred.

## Claim reload fencing and connector stored-state recovery

#105 at 18f565d99e45feabb42f044bd5a84ffb1fa5ae34 and the previous integration e4202c187bef22e152919295083d6d8b10b229d1 passed 12/12 CI jobs (46243812508 and 46243868930). Integration coverage was 84.56% (659 passed, 56 skipped); all 56 PostgreSQL reliability cases passed. Paced synthetic workload: 152/152 terminal, p95 3544.68 ms, drain 1.503 s. These results apply only to that candidate and do not replace historical 1367836 evidence or staging requirements.

New #106 a0353a34a3586825f986ec85d877e9b8494f35fa independently fences workflow and notification claims after commit/reload; integration retains #101 and #104 single-row lock changes. New #107 aa75f49db65c15d6e03c70b772be85c8697368e1 isolates corrupt connector configuration/counters and enables validated repair, stacked on #103 then #99. No schema or release gate changes. Independent and combined CI pending. Existing manual accessibility, real identity/provider and staging gates remain open.

## Dependency reconciliation and durable payload recovery

The 0aaad01 candidate passed all 12 jobs (46244446184), with 84.62% coverage, 667 passing offline tests, 60 PostgreSQL tests, 152/152 paced jobs terminalized, p95 3507.9 ms, drain 1.502 s, zero backlog and 8.6 s disposable recovery rehearsal. #107's prior independent benchmark failed with seven unfinished jobs. Its new head 97d87414e9ff8bbebcfc22748b4ae4f5e659abe9 incorporates #101 through shared dependency base 62f975a, retaining the original three-file review diff. #108 75e4182ba6aca1adc44d31efb5bac6d3640dc2d6 adds defensive durable payload decoding, auditable terminalization and safe recovery identifiers. Combined tree preserves #101/#104/#106 claim corrections and the #107 connector changes. New head CI pending; no production evidence inferred.

## Finite scheduler sweeps and operator recovery views

#108 (75e4182) and f93de31 passed 12/12 CI jobs (46245046885 and 46245188864). Combined coverage 84.79%, 678 offline passes, 71 PostgreSQL passes, paced workload 152/152 terminal, p95 3557.29 ms, drain 1.554 s, zero backlog, and disposable backup/restore 11.0 s (integrity and injected rollback passed). #107 remains green on shared dependency base 62f975a.

#109 226785aa93c8fe0fde5007634ee81f27bd69193e bounds periodic workflow sweeps to one visit per running ID, skips contended PostgreSQL rows and retains detached result snapshots; explicit event/operator ticks retain their existing lock semantics. #110 32a6e80e06e2dfb0e27f1c7d3170a3e6d1d79a2e reuses #108's defensive decoder for job payload/result views. Both stack on #108 and preserve prior combined lease regressions. New independent and combined CI pending. No coverage floor, security gate, schema or production access changes.

#111 dcf7d63e4ee908f8c5a8a7df5304324200c50bcc adds linked-step recovery for corrupt or mismatched scheduled job envelopes, stacked on #109. Tests exercise malformed payloads, mismatched peer identifiers and abandoned attempts against SQLite and PostgreSQL. The new candidate preserves #110's operator views and all earlier claim protections. CI required before release review.

## Trigger delivery terminal consistency and persisted graph boundaries

#111 dcf7d63 and combined 11417f0 passed 12/12 CI jobs (46246119250, 46246167577); intermediate 2dd9ddc also passed 12/12 (46245972140). 11417f0 measured 84.83% coverage, 686 offline passes, 80 PostgreSQL passes, 152/152 terminal paced jobs, p95 3568.85 ms, drain 1.557 s, zero backlog, and 8.4 s disposable recovery. Intermediate recovery was 9.2 s. These are historical non-production observations.

#112 e9867712ce438955e8c0063bafb18bac1c2fc016 binds trigger job execution to recorded delivery identity and payload and reconciles terminal failure; #113 a07ff705a314fbb8688af1dd293f51f7ae73fa7c rejects corrupt persisted graph gates before dispatch and fails the affected run with audit evidence. Both stack on #111; unchanged candidate file hashes matched their base before applying the disjoint diffs. New CI required. Ambiguous recovery, scale and external gates remain open.

#112 follow-up 0015e5353fa2766eecb0531e4830c0b5860a2be1 clears disposable trigger fixtures after each PostgreSQL test; the previous run correctly refused to benchmark a nonempty queue. #114 0ab09dd6b52be30cfedb251121d14598ff50290d quarantines active step ledgers with conflicting, missing or terminal job links; no guessed ownership or step-history rewrite. Stacked on #113. New independent and combined validation required; representative scheduler scale remains an open gate.

#115 45a669d9e3dacbede0110fc8e8fd71ee833bf532 bounds the periodic sweep ID query to 100-row keyset pages through a per-cycle high-water mark and avoids retaining result snapshots in daemon mode. Two synthetic database regressions exercise 33 waiting workflows, seven-row test pages, insertion during the sweep and later connector progress. It does not establish representative production sweep duration or resource capacity. Stacked on #114; fresh CI required.
