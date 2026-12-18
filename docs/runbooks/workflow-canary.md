# Synthetic workflow canary

The disposable demo canary creates and publishes a two-step definition with
synthetic data, starts a single run through the existing API, and observes
the separately running durable worker. It fails if the run does not complete
within 90 seconds, if either step or job is missing/duplicated, if ownership
was not cleared, or if completion events are missing. It also reconciles the
request's pinned definition version and checklist dependencies, verifies one
success event per actual step attempt, and requires root success before
dependent success before run completion. Equal event counts alone are
insufficient. All adapters must be simulated. No production tenants, provider credentials or real user data are
used.

The Docker PostgreSQL CI job exercises this on every revision after existing
demo and backup checks. The separate Synthetic workflow canary workflow
schedules one isolated run at minute 17 of each UTC hour and supports manual
dispatch. GitHub Actions may delay or omit scheduled runs; missing or failed
runs are not evidence of health. Inspect the Actions outcome and
workflow-canary JSON artifact (phase, elapsed time, synthetic identifiers and
result). The schedule only operates after this workflow is on the default
branch.

For a manual run, use a fresh isolated development Compose project with
simulated adapters on all services, no external credentials, and its normal
loopback API. Run inside the app container:

```sh
docker compose exec -T -e FLOWOPS_DISPOSABLE_CANARY=1 app python -m scripts.workflow_canary
```

The script refuses protected authentication, nondevelopment environment,
missing opt-in or nonsimulated adapter configuration. Its HTTP destination is
fixed to loopback, redirects are rejected, and inherited proxies are ignored.
It leaves synthetic records for investigation; only use a disposable stack.
Do not set the opt-in on a protected or shared environment.

On failure, inspect the report phase, then the corresponding synthetic run,
job attempts, worker/scheduler health and execution events. Do not retry a real
provider action or alter approval gates to make the canary pass.

This is a periodic isolated smoke test and prerequisite for the roadmap 2f
canary. A real staging canary needs a separately authorized isolated tenant,
verified identity and network configuration, bounded retention and alerting
on missing completions in the actual running environment. Those gates remain
open; CI success is not deployment authorization.
