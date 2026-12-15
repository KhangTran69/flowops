"""Exercise a two-step DAG through the API and independently running demo worker."""

import json
import os
import time
import uuid
from datetime import datetime, timezone

import requests

BASE_URL = "http://127.0.0.1:8000"
POLL_TIMEOUT = 90
REQUIRED_ENV = {
    "FLOWOPS_DISPOSABLE_CANARY": "1",
    "FLOWOPS_ENVIRONMENT": "development",
    "FLOWOPS_AUTH_REQUIRED": "false",
    "FLOWOPS_UI_AUTH_REQUIRED": "false",
    "FLOWOPS_ACTION_ADAPTER": "simulated",
    "FLOWOPS_AI_ADAPTER": "simulated",
    "FLOWOPS_AUTOMATION_ADAPTER": "simulated",
}
STEPS = [
    {"key": "canary-root", "step": "Synthetic root", "queue": "synthetic", "action": "none",
     "requires_approval": False, "depends_on": []},
    {"key": "canary-dependent", "step": "Synthetic dependent", "queue": "synthetic", "action": "none",
     "requires_approval": False, "depends_on": ["canary-root"]},
]


class CanaryError(RuntimeError):
    pass


def validate_environment(environ):
    if any(environ.get(key) != value for key, value in REQUIRED_ENV.items()):
        raise CanaryError("Canary requires an explicitly disposable development stack with simulated adapters and development auth.")


def read_json(client, method, path, payload=None):
    with client.request(method, BASE_URL + path, json=payload, timeout=(2, 5), allow_redirects=False) as response:
        if not 200 <= response.status_code < 300:
            raise CanaryError(f"Canary API returned HTTP {response.status_code}.")
        result = response.json()
        if not isinstance(result, dict):
            raise CanaryError("Canary API returned an invalid response shape.")
        return result


def wait_for_completion(call, request_id, *, clock=time.monotonic, wait=time.sleep, timeout=POLL_TIMEOUT):
    deadline = clock() + timeout
    while clock() < deadline:
        run = call("GET", f"/onboarding-requests/{request_id}/run")
        if run.get("status") == "completed":
            return run
        if run.get("status") in {"failed", "cancelled", "paused"}:
            raise CanaryError("Synthetic run did not complete successfully.")
        wait(min(1.0, max(0.0, deadline - clock())))
    raise CanaryError("Synthetic workflow did not complete before its deadline.")


def verify_completion(call, run, request_id, run_id, key):
    if run.get("id") != run_id or run.get("request_id") != request_id or run.get("definition_key") != key:
        raise CanaryError("Synthetic workflow identity did not match its request.")
    request = call("GET", f"/onboarding-requests/{request_id}")
    if request.get("id") != request_id or request.get("definition_key") != key or request.get("definition_version") != 1:
        raise CanaryError("Synthetic request did not retain its pinned definition version.")
    checklist = run.get("checklist", [])
    if len(checklist) != 2 or {item["step_key"] for item in checklist} != {"canary-root", "canary-dependent"}:
        raise CanaryError("Synthetic checklist differs from its pinned definition.")
    if any(item["status"] != "completed" or item["requires_approval"] or item["action"] != "none" for item in checklist):
        raise CanaryError("Synthetic checklist did not reach its expected terminal state.")
    items_by_key = {item["step_key"]: item for item in checklist}
    if any(items_by_key[step["key"]].get("depends_on") != step["depends_on"] for step in STEPS):
        raise CanaryError("Synthetic checklist dependencies differ from its pinned definition.")
    item_ids = {item["id"] for item in checklist}
    steps = run.get("steps", [])
    if len(steps) != 2 or {step["checklist_item_id"] for step in steps} != item_ids:
        raise CanaryError("Synthetic step ledger is missing or duplicated.")
    job_ids = set()
    for step in steps:
        job_id = step.get("job_id")
        if step["status"] != "succeeded" or step["attempt"] != 1 or not isinstance(job_id, int) or job_id in job_ids:
            raise CanaryError("Synthetic step attempt was not successful and unique.")
        job_ids.add(job_id)
        job = call("GET", f"/workflow-jobs/{job_id}")
        payload = job.get("payload") or {}
        if (job.get("id") != job_id or job.get("status") != "succeeded" or job.get("attempts") != 1
                or job.get("job_type") != "onboarding.item.execute" or job.get("resource_id") != str(request_id)
                or job.get("lease_owner_token") is not None or job.get("lease_expires_at") is not None
                or payload.get("run_id") != run_id or payload.get("item_id") != step["checklist_item_id"]
                or payload.get("step_run_id") != step["id"]):
            raise CanaryError("Synthetic durable job reconciliation failed.")
    events = run.get("events", [])
    successes = [event for event in events if event["event_type"] == "workflow.step.succeeded"]
    completions = [event for event in events if event["event_type"] == "workflow.run.completed"]
    if len(successes) != 2 or len(completions) != 1:
        raise CanaryError("Synthetic completion events are missing or duplicated.")
    attempts_by_item = {step["checklist_item_id"]: step["id"] for step in steps}
    success_by_attempt = {event.get("step_run_id"): event for event in successes}
    if set(success_by_attempt) != set(attempts_by_item.values()):
        raise CanaryError("Synthetic completion events do not match the step attempts.")
    root = success_by_attempt[attempts_by_item[items_by_key["canary-root"]["id"]]]
    dependent = success_by_attempt[attempts_by_item[items_by_key["canary-dependent"]["id"]]]
    if not root["id"] < dependent["id"] < completions[0]["id"]:
        raise CanaryError("Synthetic completion events violate dependency order.")
    return sorted(job_ids)


def run_canary(call, report, *, wait=time.sleep):
    key = report["definition_key"]
    report["phase"] = "create-definition"
    call("POST", "/workflow-definitions", {
        "key": key, "name": "Disposable synthetic workflow",
        "request_type": "onboarding", "steps": STEPS,
    })
    report["phase"] = "publish-definition"
    call("POST", f"/workflow-definitions/{key}/publish", {"version": 1})
    report["phase"] = "create-request"
    request = call("POST", "/onboarding-requests", {
        "request_type": "onboarding", "employee_name": "Synthetic canary",
        "employee_email": f"{key}@example.test", "department": "Synthetic",
        "requester_id": 1, "definition_key": key, "definition_version": 1,
    })
    request_id = request["id"]
    report["request_id"] = request_id
    report["phase"] = "start-run"
    run = call("POST", f"/onboarding-requests/{request_id}/run")
    run_id = run["id"]
    report["run_id"] = run_id
    report["phase"] = "await-worker"
    finished = wait_for_completion(call, request_id, wait=wait)
    report["phase"] = "reconcile"
    report["job_ids"] = verify_completion(call, finished, request_id, run_id, key)
    report["phase"] = "complete"
    report["status"] = "passed"


def main():
    started = time.monotonic()
    report = {
        "definition_key": f"canary-{uuid.uuid4().hex}",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "environment": "disposable-demo-postgresql",
        "phase": "preflight", "status": "failed",
    }
    try:
        validate_environment(os.environ)
        with requests.Session() as client:
            client.trust_env = False  # fixed loopback; ignore inherited HTTP proxies and credentials
            run_canary(lambda method, path, payload=None: read_json(client, method, path, payload), report)
    except Exception as error:
        report["error_type"] = type(error).__name__
        if isinstance(error, CanaryError):
            report["error"] = str(error)
    finally:
        report["elapsed_seconds"] = round(time.monotonic() - started, 3)
        print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
