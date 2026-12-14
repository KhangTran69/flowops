# Work ownership and overdue timer signals

The protected global-admin metrics endpoint exports database-wide gauges
`flowops_expired_work_leases{kind="workflow_job|scheduler_run|workforce_delivery"}`
and `flowops_overdue_sla_timers`. It retains
`flowops_notification_expired_leases` for notification delivery.
The values use the shared database clock and contain no tenant, resource,
payload or credential identifiers. Scrape privately; aggregate replicas
with max, not sum, for a single database.

The provisional alert rules require a nonzero value for five minutes.
A transient expired owner can be normal during automatic takeover; a
persistent signal merits investigation. Verify the corresponding worker,
scheduler or timers service is running, then inspect the affected job,
run, workforce automation event or SLA timer through existing authorized
operator views. Check the attempt budget and ownership before considering
a retry. Reconcile real provider outcomes with their stable event IDs:
an expired lease does not prove that an external action was not performed.
Do not clear ownership tokens, reset attempts or bypass approval gates.

The PostgreSQL regressions plant active, expired and recovered states with
skewed host clocks. The offline Prometheus rules tests verify persistence,
recovery and aggregation across API replicas. They do not establish
protected staging liveness, external alert delivery or calibrated thresholds.
