# Durable monitoring alert handoff

The default public/demo configuration sends no external alerts. This opt-in
path uses the existing PostgreSQL architecture. Alertmanager is the producer,
a private FlowOps relay durably queues normalized alert occurrences, and a
separate private receiver commits an inbox receipt. A receipt means remote
custody, not a human reading a message or an external incident being opened.

## Configure isolated rehearsal

Provision two approved PostgreSQL databases (relay and receiver) and run the
packaged Alembic migrations through the established release procedure. The
protected FlowOps API must use the relay database for its custody metrics;
the remote receiver database must remain independent. Never
point a rehearsal at a production database. Both services must sit behind
private HTTPS gateways with network allowlists, bounded request time, rate
limits and certificate verification. Do not publish the private routes or use
the public FlowOps API as a receiver.

Set managed environment variables through the service secret manager:

| Service | Variables |
| --- | --- |
| Relay web and worker | FLOWOPS_DATABASE_URL, FLOWOPS_ALERT_MODE=relay, FLOWOPS_ALERT_SOURCE (unique stable deployment name), FLOWOPS_ALERT_INGRESS_TOKEN, FLOWOPS_ALERT_RECEIVER_URL, FLOWOPS_ALERT_EGRESS_TOKEN |
| Receiver | FLOWOPS_DATABASE_URL, FLOWOPS_ALERT_MODE=receiver, FLOWOPS_ALERT_RECEIPT_TOKEN |

The ingress and egress credentials must be distinct, at least 32 printable
ASCII characters and contain no whitespace. The receiver receipt token matches
the relay egress token. The destination is a fixed approved HTTPS URL ending
in /alerts/receipt on port 443; requests do not follow redirects or use ambient
HTTP proxies. Enforce egress restrictions at the network boundary. The worker
will not send an existing event to a different destination after a config
change. Rotate the credentials in a coordinated maintenance window while
preserving the same endpoint and ledger.

Start each private web service with
`uvicorn scripts.alert_gateway:create_app --factory --host 127.0.0.1 --port 8791`
(or another internal port behind the approved gateway). Run
`python -m scripts.alert_gateway worker` on the relay database. The worker
may have multiple replicas on PostgreSQL. Run database migrations before the
services; neither private service creates or migrates production tables.

An Alertmanager webhook receiver should use API v4, send_resolved=true,
max_alerts=0 and an authorization credentials_file for the relay ingress
token. Configure grouping so a batch never exceeds 100 alerts or 128 KiB.
Do not enable truncation: the relay refuses incomplete batches. An example
routing fragment is in monitoring/alertmanager/relay.example.yml. Replace
both placeholders with approved HTTPS endpoints; the independent on-call
route is required and must not point at the relay. A route named
FlowOpsAlertRelayAttention is deliberately excluded from the relay path to
avoid recursive escalation. Validate the final Alertmanager configuration
with its own amtool before activating it. Configure a separate liveness check
for relay/receiver/worker and Alertmanager; a stopped stack cannot report its
own failure.

## Recovery semantics

The canonical event stores only configured source, alert fingerprint, alert
name, severity, status, and occurrence timestamps. Firing end-time extensions
do not create new deliveries. Nanosecond timestamps are preserved and
normalized to UTC across supported Python versions. Resolved occurrences are distinct. Raw labels,
annotations and dashboard URLs are not forwarded. The unique event ID is a
digest of this canonical envelope; Alertmanager repeated delivery does not
create a second handoff. Each relay intake batch commits atomically before
returning 202. The receiver returns 200 only after committing the matching
immutable event; it returns the same identity on replay.

A claim consumes an attempt before network I/O. A lost or invalid
acknowledgment retries the same identity after a durable delay; a stale
worker cannot overwrite its replacement. Five abandoned or failed attempts,
a permanent rejection, corrupt stored envelope or changed destination lead
to an escalated row. An operator must reconcile remote custody, repair the
cause, then use `python -m scripts.alert_gateway list` and
`python -m scripts.alert_gateway requeue --event-id ID --actor OPERATOR --reconciled`.
This grants exactly one more attempt, never a new event identity. The command
requires authorized administrative shell/database access; the actor is
operator-attributed, not an independently authenticated browser identity.
Never delete receipt rows to replay an alert. No automated retention is
configured; size and retention require an approved reconciliation policy.

The main API's protected metrics exposes counts by status, not raw alert
payloads. Route the escalated-count alert via an independent on-call
mechanism. The receiver inbox is the durable endpoint; a further paging or
incident-management integration requires its own acceptance and receipt
contract.

## Acceptance

Run `pytest -q tests/test_alert_delivery.py tests/test_migrations.py` offline
and repeat the alert tests with FLOWOPS_TEST_POSTGRES_URL set to the dedicated
disposable PostgreSQL test database. The tests use no live network, prove
authorization, duplicate intake, lost acknowledgment after receiver commit,
lease takeover, concurrent receipt insertion, bounded retry and operator
requeue. Run the full CI gate (87% minimum) and Prometheus rule validation.

For protected acceptance, use isolated actual Alertmanager and two separate
databases. Trigger a synthetic warning and resolution, confirm each has one
sender row and one receiver row, interrupt the acknowledgment after receiver
commit, restore the worker, confirm the same receipt is replayed, then block
the receiver to exhaust the budget. Verify the independent escalation path,
reconcile and requeue. Restore both custody databases from approved backups
and verify event IDs and delivery state before resuming workers. Record exact
image revisions, timestamps, status counts and sanitized evidence; do not
capture secret values or raw alerts. No deployment or external delivery has
been authorized by the repository changes.

The Docker backup rehearsal now includes independent sender and receiver
PostgreSQL dumps and restores on the disposable server. It proves the
interrupted sender can recover the same receipt after both databases are
restored, without sending a real notification. Actual protected two-host
acceptance and independent human escalation remain separate.
