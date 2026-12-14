"""Offline tests for the protected staging benchmark boundary."""
import httpx
import pytest

from scripts import benchmark_staging_console as staging


def settings(tmp_path):
    return {
        "FLOWOPS_STAGING_BENCHMARK_AUTHORIZED": "1",
        "FLOWOPS_STAGING_BENCHMARK_ORIGIN": "https://staging.example.test",
        "FLOWOPS_STAGING_BENCHMARK_TENANT": "benchmark-demo",
        "FLOWOPS_STAGING_BENCHMARK_DATABASE": "postgresql",
        "FLOWOPS_STAGING_BENCHMARK_REVISION": "a" * 40,
        "FLOWOPS_STAGING_BENCHMARK_BEARER": "synthetic",
        "FLOWOPS_STAGING_BENCHMARK_REPORT": str(tmp_path / "report.json"),
    }


@pytest.mark.parametrize(("key", "value"), [
    ("FLOWOPS_STAGING_BENCHMARK_AUTHORIZED", "0"),
    ("FLOWOPS_STAGING_BENCHMARK_ORIGIN", "http://staging.example.test"),
    ("FLOWOPS_STAGING_BENCHMARK_ORIGIN", "https://staging.example.test/other"),
    ("FLOWOPS_STAGING_BENCHMARK_TENANT", "customer"),
    ("FLOWOPS_STAGING_BENCHMARK_DATABASE", "sqlite"),
    ("FLOWOPS_STAGING_BENCHMARK_REVISION", "unknown"),
    ("FLOWOPS_STAGING_BENCHMARK_REQUESTS_PER_MINUTE", "0"),
    ("FLOWOPS_STAGING_BENCHMARK_REQUESTS_PER_MINUTE", "39"),
    ("FLOWOPS_STAGING_BENCHMARK_REQUESTS_PER_MINUTE", "100001"),
    ("FLOWOPS_STAGING_BENCHMARK_REQUESTS_PER_MINUTE", "bad"),
])
def test_staging_configuration_rejects_unapproved_scope(tmp_path, key, value):
    with pytest.raises(ValueError):
        staging.configuration({**settings(tmp_path), key: value})


def test_staging_preflight_and_read_workload_keep_only_aggregate_evidence():
    calls = []

    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        if request.url.path == "/command-center/session":
            return httpx.Response(200, json={"subject": "synthetic-private-subject", "role": "operator", "tenant_key": "benchmark-demo"})
        if request.url.path == "/tickets":
            return httpx.Response(200, json=[{"ticket_id": str(i), "title": "Benchmark VPN ticket"} for i in range(250)])
        if request.url.path == "/workflow-runs":
            return httpx.Response(200, json=[{"id": i + 1, "employee_name": f"Bench {i}"} for i in range(50)])
        assert request.url.path == "/command-center/summary"
        return httpx.Response(200, json={key: 0 for key in staging.SUMMARY_FIELDS})

    with httpx.Client(base_url="https://staging.example.test", transport=httpx.MockTransport(handler)) as client:
        report = staging.run(client, "benchmark-demo", "a" * 40, admission_budget=staging.AdmissionBudget(1000))
    assert report["fixtures"] == {"visible_synthetic_tickets_at_least": 250, "visible_synthetic_runs_at_least": 50}
    assert len(report["results"]) == 10
    assert all(not result["errors"] for result in report["results"])
    assert len(calls) == 363
    assert "synthetic-private-subject" not in str(report)


@pytest.mark.parametrize("identity", [
    {"subject": "example", "role": "admin", "tenant_key": "benchmark-demo"},
    {"subject": "example", "role": "operator", "tenant_key": "other"},
])
def test_staging_does_not_read_fixtures_for_wrong_identity(identity):
    def handler(request):
        assert request.url.path == "/command-center/session"
        return httpx.Response(200, json=identity)

    with httpx.Client(base_url="https://staging.example.test", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="identity"):
            staging.preflight(client, "benchmark-demo")


def test_staging_counts_malformed_success_as_failed_sample():
    with httpx.Client(base_url="https://staging.example.test",
                      transport=httpx.MockTransport(lambda request: httpx.Response(200, json={}))) as client:
        rows, elapsed = staging.measure(staging.ValidatedReads(client), [("/tickets", {})], 1)
    result = staging.summarize([(ms, status) for _, ms, status in rows], elapsed)
    assert result["errors"] == 1 and result["status_counts"] == {"exception:ValueError": 1}


def test_admission_budget_includes_preflight_and_waits_until_completed_batch_expires(monkeypatch):
    at = 0.0
    waits = []
    batches = []

    def wait(seconds):
        nonlocal at
        waits.append(seconds)
        at += seconds

    def sample(client, requests, concurrency):
        nonlocal at
        batches.append((len(requests), concurrency, at))
        at += 2.0
        return [(path, 25.0, "200") for path, _ in requests], 2.0

    monkeypatch.setattr(staging, "measure", sample)
    budget = staging.AdmissionBudget(100, clock=lambda: at, wait=wait)
    budget.before_batch(3)
    budget.completed(3)
    budget.measure(None, [("/tickets", {})] * 40, 4)
    budget.measure(None, [("/tickets", {})] * 40, 4)
    rows, elapsed = budget.measure(None, [("/tickets", {})] * 120, 8)
    assert len(rows) == 120
    assert all(ms == 25.0 for _, ms, _ in rows)
    assert batches == [(40, 4, 0.0), (40, 4, 2.0), (100, 8, 65.0), (20, 8, 128.0)]
    assert sum(waits) == 122.0
    assert elapsed == 126.0
    assert budget.waited_seconds == 122.0


def test_staging_admission_denials_are_retained_as_errors():
    with httpx.Client(base_url="https://staging.example.test",
                      transport=httpx.MockTransport(lambda request: httpx.Response(429))) as client:
        budget = staging.AdmissionBudget(100)
        rows, elapsed = budget.measure(staging.ValidatedReads(client), [("/tickets", {})], 1)
    result = staging.summarize([(ms, status) for _, ms, status in rows], elapsed)
    assert result["errors"] == 1 and result["status_counts"] == {"429": 1}
