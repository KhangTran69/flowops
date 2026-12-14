"""Read-only HTTPS benchmark for an explicitly authorized synthetic staging tenant."""
import json
import os
import re
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from scripts.benchmark_console import CORE_READ_TARGET_MS, measure, summarize

SUMMARY_FIELDS = ("open_tickets", "urgent_tickets", "pending_approvals",
                  "active_runs", "overdue_steps", "recorded_closed_today")


def configuration(env):
    if env.get("FLOWOPS_STAGING_BENCHMARK_AUTHORIZED") != "1":
        raise ValueError("Explicit authorization for synthetic staging is required.")
    origin = env.get("FLOWOPS_STAGING_BENCHMARK_ORIGIN", "")
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
        or parsed.password is not None or parsed.path not in ("", "/")
        or parsed.query or parsed.fragment or parsed.port == 0
        or any(c.isspace() for c in origin)
    ):
        raise ValueError("Expected a fixed HTTPS staging origin.")
    tenant = env.get("FLOWOPS_STAGING_BENCHMARK_TENANT", "")
    if not re.fullmatch(r"benchmark-[a-zA-Z0-9_.-]{1,54}", tenant):
        raise ValueError("Expected a dedicated benchmark tenant.")
    if env.get("FLOWOPS_STAGING_BENCHMARK_DATABASE") != "postgresql":
        raise ValueError("Operator confirmation of PostgreSQL staging is required.")
    revision = env.get("FLOWOPS_STAGING_BENCHMARK_REVISION", "")
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("Expected the full deployed revision.")
    credential = env.get("FLOWOPS_STAGING_BENCHMARK_BEARER", "")
    if not credential or not credential.isascii() or any(c.isspace() for c in credential):
        raise ValueError("A scoped operator bearer credential is required.")
    output = env.get("FLOWOPS_STAGING_BENCHMARK_REPORT", "")
    if not output or Path(output).exists():
        raise ValueError("Specify a new report path.")
    try:
        budget = int(env.get("FLOWOPS_STAGING_BENCHMARK_REQUESTS_PER_MINUTE", "100"))
    except ValueError:
        raise ValueError("Invalid staging admission budget.") from None
    if not 40 <= budget <= 100000:
        raise ValueError("Staging admission budget must be between 40 and 100000.")
    return origin.rstrip("/"), tenant, revision, credential, Path(output), budget


class AdmissionBudget:
    """Conservative rolling-window budget for one dedicated operator credential.

    Requests are recorded at batch completion, so a slow batch cannot expire
    its own admission reservation before its requests reach the server.
    """

    def __init__(self, limit, *, clock=time.monotonic, wait=time.sleep):
        if not 40 <= limit <= 100000:
            raise ValueError("Invalid staging admission budget.")
        self.limit = limit
        self.clock = clock
        self.wait = wait
        self.history = deque()
        self.used = 0
        self.waited_seconds = 0.0

    def before_batch(self, count):
        if not 1 <= count <= self.limit:
            raise ValueError("Batch exceeds the staging admission budget.")
        while True:
            at = self.clock()
            while self.history and at - self.history[0][0] >= 61:
                _, expired = self.history.popleft()
                self.used -= expired
            if self.used + count <= self.limit:
                return
            delay = max(0.0, 61 - (at - self.history[0][0]))
            self.wait(delay)
            self.waited_seconds += delay

    def completed(self, count):
        self.history.append((self.clock(), count))
        self.used += count

    def measure(self, client, requests, concurrency):
        rows = []
        elapsed = 0.0
        initial_wait = self.waited_seconds
        for offset in range(0, len(requests), self.limit):
            batch = requests[offset:offset + self.limit]
            self.before_batch(len(batch))
            samples, duration = measure(client, batch, concurrency)
            self.completed(len(batch))
            rows.extend(samples)
            elapsed += duration
        return rows, elapsed + self.waited_seconds - initial_wait


def read_json(client, path, params=None):
    response = client.get(path, params=params)
    if response.status_code != 200:
        raise ValueError("A protected staging read failed.")
    return response.json()


def preflight(client, tenant):
    identity = read_json(client, "/command-center/session")
    if (
        not isinstance(identity, dict) or identity.get("role") != "operator"
        or identity.get("tenant_key") != tenant or not identity.get("subject")
    ):
        raise ValueError("Staging identity is not the expected scoped operator.")
    tickets = read_json(client, "/tickets", {"tenant": tenant, "search": "Benchmark VPN ticket", "limit": 500})
    runs = read_json(client, "/workflow-runs", {"tenant": tenant, "limit": 200})
    if not isinstance(tickets, list) or not isinstance(runs, list):
        raise ValueError("Unexpected staging fixture response.")
    ticket_ids = {row["ticket_id"] for row in tickets if isinstance(row, dict)
                  and isinstance(row.get("ticket_id"), str) and row.get("title") == "Benchmark VPN ticket"}
    run_ids = {row["id"] for row in runs if isinstance(row, dict)
               and type(row.get("id")) is int and row["id"] > 0
               and isinstance(row.get("employee_name"), str) and re.fullmatch(r"Bench [0-9]+", row["employee_name"])}
    if len(ticket_ids) < 250 or len(run_ids) < 50:
        raise ValueError("The scoped tenant lacks the representative synthetic fixtures.")
    # Do not retain or report individual IDs, subjects, or bodies.
    return {"visible_synthetic_tickets_at_least": len(ticket_ids), "visible_synthetic_runs_at_least": len(run_ids)}


class ValidatedReads:
    """Count malformed success responses as failures, without returning their contents."""
    def __init__(self, client):
        self.client = client

    def get(self, path, params):
        response = self.client.get(path, params=params)
        if response.status_code == 200:
            value = response.json()
            if path == "/command-center/summary":
                valid = isinstance(value, dict) and all(type(value.get(key)) is int and value[key] >= 0 for key in SUMMARY_FIELDS)
            else:
                key = "ticket_id" if path == "/tickets" else "id"
                valid = isinstance(value, list) and all(isinstance(row, dict) and key in row for row in value)
            if not valid:
                raise ValueError("Malformed staging response.")
        return response


def run(client, tenant, revision, *, admission_budget):
    admission_budget.before_batch(3)
    fixtures = preflight(client, tenant)
    admission_budget.completed(3)
    reads = ValidatedReads(client)
    endpoints = [("/tickets", {"tenant": tenant, "search": "Benchmark VPN ticket", "limit": 50}),
                 ("/workflow-runs", {"tenant": tenant, "limit": 50}), ("/command-center/summary", {})]
    results = []
    for path, params in endpoints:
        for concurrency in (1, 4):
            rows, elapsed = admission_budget.measure(reads, [(path, params)] * 40, concurrency)
            results.append({"scenario": "single_endpoint", "endpoint": path, "concurrency": concurrency,
                            **summarize([(ms, status) for _, ms, status in rows], elapsed)})
    rows, elapsed = admission_budget.measure(reads, endpoints * 40, 8)
    for path in ("all", *(path for path, _ in endpoints)):
        results.append({"scenario": "mixed_read", "endpoint": path, "concurrency": 8,
                        **summarize([(ms, status) for endpoint, ms, status in rows if path in ("all", endpoint)], elapsed)})
    return {"schema_version": 1, "environment": "authorized_synthetic_https_staging",
            "database_operator_declared": "postgresql", "revision_operator_supplied": revision,
            "captured_at_utc": datetime.now(timezone.utc).isoformat(), "fixtures": fixtures,
            "provisional_core_read_p95_ms": CORE_READ_TARGET_MS, "results": results,
            "admission_budget_requests_per_minute": admission_budget.limit,
            "admission_pacing_seconds": round(admission_budget.waited_seconds, 3),
            "limitations": ["Not independent revision or database attestation", "Read workload only; no queue or migration acceptance"]}


def main():
    try:
        origin, tenant, revision, credential, output, budget = configuration(os.environ)
        with httpx.Client(base_url=origin, headers={"Authorization": "Bearer " + credential},
                          follow_redirects=False, trust_env=False, timeout=15) as client:
            report = run(client, tenant, revision, admission_budget=AdmissionBudget(budget))
        with output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2)
            stream.write("\n")
    except (ValueError, OSError, httpx.HTTPError):
        print("Staging benchmark failed; verify authorization, identity, fixtures and connectivity.", file=sys.stderr)
        return 2
    if any(row["errors"] or not row["within_provisional_p95_target"] for row in report["results"]):
        print("Staging benchmark exceeded the provisional target or recorded failed reads.", file=sys.stderr)
        return 1
    print("Staging read benchmark completed; independent acceptance remains required.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
