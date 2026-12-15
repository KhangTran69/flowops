# Connector delivery and incident runbook

Scope: existing Jira, ServiceNow, Slack, Teams and generic connector
boundaries. These are implementation contracts, not live provider certification.

## Preconditions and setup

Use an isolated test tenant and separate provider credentials. Store secret
values in the server's secret store and use the managed environment names
required by the connector configuration. Approve only the tenant's intended
HTTPS provider hosts in FLOWOPS_CONNECTOR_ALLOWED_HOSTS_JSON. Keep an
outbound network policy that prevents access to private/internal destinations.
Do not enter credentials in connector JSON or log provider response bodies.

Jira and ServiceNow polling accepts at most 50 records and 2 MiB per page,
uses a 15-second request timeout and rejects redirects. Jira Cloud uses enhanced search continuation tokens and ServiceNow uses a
validated sys_id keyset scan. One page is processed per poll. The checkpoint
commits with successful ingestion; partial failures replay that page, with
stable fingerprints suppressing duplicates. Configuration changes reset the
scan. By default a completed scan starts over on the next poll; the opt-in incremental mode below restricts later scans. This preserves existing
first-seen object identity; it is not a change-data capture watermark and does
not guarantee every intermediate provider update. Before enabling real sources,
validate token expiration, JQL scope, ACL-limited pages and pagination in a
provider sandbox. First full scans can discover older records: review trigger
rules and use an isolated tenant before enabling. Never edit opaque tokens by
hand.

Slack requires a configured signing secret, validates the raw body and
five-minute replay window, and uses a stable delivery identity. Teams and
generic webhook sources must supply a stable string ID. Existing historical
fingerprints remain unchanged. Use the existing per-tenant webhook credential
and do not reuse IDs for unrelated deliveries.

## Incident response

1. Disable the affected connector using the existing admin API; preserve
   event and execution-log IDs and tenant scope.
2. Inspect connector.poll_failed and connector.event_failed entries, poll
   failure counts, last-polled time, and pending workflow/outbox jobs.
   Do not paste provider credentials or raw payloads into incident reports.
3. Verify provider reachability, configured hostname, credential validity,
   tenant status and response format in the isolated environment. Do not
   bypass redirect, size or tenant checks.
4. Re-enable only after the cause is resolved; confirm successful polling,
   then compare provider event IDs to persisted fingerprints. Reconcile
   uncertain external effects before any manual retry.
5. Escalate persistent backlog or lost provider events; current polling is
   bounded and supports resumable scans and opt-in timestamp watermarks. Database deduplication
   does not establish exactly-once external delivery.

PostgreSQL coordinates competing pollers with row locks; SQLite remains
the single-process local development path. CI uses fake providers and a
disposable database. Real-provider authentication, actual delivery latency,
pagination completeness and network egress controls require staging evidence.

## Opt-in observed revision tracking

Set boolean track_updates=true on a Jira or ServiceNow connector only after
reviewing trigger rules in an isolated tenant. The default remains the original
first-seen event identity. Revision mode emits issue_revision_observed or
incident_revision_observed instead, with deterministic hashed object/revision
identities. Jira uses the timezone-normalized updated timestamp; ServiceNow
uses sys_id, sys_mod_count and sys_updated_on. Replaying a page deduplicates
the same observed revision. Distinct observed revisions can trigger actions.
Rules matching all event types can also match these new types, so do not enable
blindly. Existing historical fingerprints are never rewritten.

This is snapshot-based update tracking, not change-data capture or a guaranteed
incremental high-watermark. Intermediate updates overwritten between polls,
deleted objects, ACL-filtered results and search-index delays may be missed.
Full scans repeat to detect later revisions. Provider sandbox verification,
including token expiry and update visibility, is still required. Connector
tenant and provider type cannot be changed in place; create a separately
reviewed connector instead.

Provider contracts:
https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-search/
https://www.servicenow.com/docs/r/xanadu/platform-administration/table-administration-and-data-management/r_GlobalDefaultFields.html

Configuration edits and deletion take the same connector row lock as polling
in PostgreSQL. A config change clears the checkpoint and failure backoff;
renaming or reordering JSON keys preserves the existing cursor. Re-enabling
an unchanged disabled connector preserves the cursor but resets backoff so
an operator can resume promptly. Disable/delete may wait for an in-flight
page transaction; after disable commits, no new poll claims that connector.
Previously committed events and their trigger effects are not retracted.
Update and delete audit entries identify the actor without storing cursor
contents or config values. Review existing rule effects before restarting.

## Expired or unusable continuation token

If a provider rejects a saved continuation token and normal retries cannot
recover, first disable the affected polling connector and inspect its rule
scope. With the authenticated administrator for that tenant, POST to
`/connectors/{connector_id}/restart-scan`. This operation is rejected while
the connector is enabled or if it is a webhook source. It locks the same
row as polling and clears the saved checkpoint and retry state, leaving the
connector disabled. It does not delete events, reset fingerprints or invoke
any external action. After reviewing the provider query and possible trigger
side effects, explicitly re-enable the connector using the existing API.
The next poll starts at the first page. Replayed historical identities are
deduplicated; previously unseen revisions may still trigger new actions.
Do not assume a restarted scan recovers deleted or overwritten revisions.
The audit records the administrator and connector ID, not the opaque token.

## Opt-in incremental polling

After reviewing existing trigger rules, set `track_updates: true`,
`incremental_polling: true` and `provider_timezone: "UTC"` on a disabled Jira
or ServiceNow connector. Configure the provider integration account's actual
timezone to UTC and verify that in the provider sandbox before enabling it.
The field is an operator declaration, not independent proof of provider setup.
Jira JQL must be a filter without ORDER BY; FlowOps supplies its own ordering.

The first scan covers matching records older than a database-clock cutoff
(two-minute lag, rounded down to the minute). The scan keeps that cutoff
until every page has been ingested. The next scan queries only updates in a
new bounded window starting five minutes before the completed cutoff.
A provider failure or failed event leaves the previous checkpoint intact;
the same page and bounds are retried. ServiceNow uses sys_id keyset pages
inside the timestamp range and confirms exhaustion with an empty page.
A response with an out-of-range revision fails closed. Clock regression
does not move a completed watermark backwards. Disabling/re-enabling an
unchanged connector retains progress; configuration changes or an explicitly
authorized restart clear it and can cause a historical scan.

The fixed overlap accommodates limited index delay and timestamp ties, but
does not guarantee recovery of arbitrary late visibility, ACL omissions,
deleted objects or intermediate overwritten revisions. Compare sandbox
provider records and stored revision fingerprints before real operation.
Slack, Teams and generic connectors are inbound webhooks; their established
stable delivery identities are retained, and no polling cursor is applicable.
No provider credentials or live endpoint are used in CI.

## Signed workflow trigger receipt

For `/webhooks/triggers/{trigger_key}`, the signed event ID uniquely reserves
a delivery. Only the transaction inserting that delivery enqueues its job
and writes the receipt audit; a concurrent replay returns the original
delivery ID and status. If enqueue or audit fails, the transaction rolls
back and the same signed event can be retried. Scheduled delivery uses the
same reservation. This protects the intake transaction, not downstream
external exactly-once effects. Reconcile the delivery and its job before
retrying an uncertain provider action. Re-sign delayed retries with a current
timestamp and the same event ID; never generate a new ID just to retry.

Job failure, retry, cancellation and exhausted-lease recovery now update the
matching receipt in the same transaction, after fencing the job. A committed
successful receipt is never downgraded by a duplicate job. Cancelling a queued
job marks its logical receipt skipped; historical duplicate jobs for that
receipt cannot reopen it. A failed receipt can be retried using the existing
authorized job retry; a skipped receipt cannot. Reconcile the original HR
submission before creating any genuinely new event. Legacy mismatched job
identities do not mutate another receipt.

For an incomplete incremental window with an expired continuation token,
prefer `POST /connectors/{connector_id}/restart-window` after disabling the
connector. This keeps both the completed watermark and frozen upper bound,
clears only the page token and backoff, and requires the same administrator
and tenant scope as full restart. It does not enable the connector or
dispatch provider work. Re-enable only after reviewing rules and provider
access. The first page is replayed with the same window; observed revisions
are deduplicated.

Optional configuration `watermark_overlap_minutes` (5–1440, default 5) and
`watermark_lag_minutes` (2–60, default 2) permits a reviewed delay budget
for a provider sandbox. Values must be integers and incremental mode must be
enabled. Editing configuration still resets the historical scan checkpoint,
so review rule effects first. The bounds remain fixed across a failed first
fetch, failed later page, and operator restart of the same window. Larger
overlap increases replay volume and does not guarantee recovery of all
provider-side late visibility or deleted/overwritten records.

The PostgreSQL provider replay regression runs both real adapter parsers with
mocked HTTP and concurrent pollers. It checks exclusive polling ownership,
failed-page retention, frozen bounds, overlapping late revisions and one
durable notification per observed revision. This is offline CI coverage;
it does not execute provider HTTP or deliver the queued notifications.

Incremental checkpoint integrity: malformed persisted JSON, invalid continuation
types, inconsistent window bounds or a configuration digest mismatch are rejected
before polling. The stored checkpoint remains unchanged and the failure is logged
without revealing its contents. Status reports the invalid checkpoint; resuming
an unchanged disabled connector or restarting its window is rejected until an
administrator reviews the damage. Disable the source, preserve its recovery
evidence, review possible replay effects and use the existing explicit full-scan
restart only when authorized. Previously ingested revision fingerprints remain.
Provider pages with duplicate JSON members or non-finite constants also fail
before ingestion; a valid frozen checkpoint is retained for retry.

Provider and incremental checkpoint JSON also rejects numeric exponent
overflow (for example, a syntactically valid number that decodes to infinity),
including inside nested payloads. The original damaged checkpoint is retained
for explicit recovery; no provider page is ingested from that input.

New trigger notification envelopes contain `event_fingerprint` and a stable
`delivery_key` (SHA-256 of the rule ID and normalized event fingerprint). The
receiver should deduplicate on delivery_key. Both manual and worker leases
append redacted execution-log evidence keyed by the same correlation ID
before delivery and on fenced finalization. A claimed row with no matching
outcome is ambiguous, not proof of a failed external side effect. Existing
legacy envelopes are not rewritten. This is at-least-once delivery; receiver
acceptance of the key remains a separate integration requirement.
