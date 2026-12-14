"""Verify the live, disposable Compose monitoring stack without credentials."""

import json
import time
from urllib.error import URLError
from urllib.request import urlopen

EXPECTED_ALERTS = {
    "FlowOpsMetricsUnavailable",
    "FlowOpsHighHttpErrorRate",
    "FlowOpsHighCoreReadLatency",
    "FlowOpsFailedNotificationDelivery",
    "FlowOpsExpiredNotificationLease",
    "FlowOpsSharedAdmissionUnavailable",
}
BASE_URL = "http://127.0.0.1:9090"


def read_data(path: str) -> dict:
    with urlopen(BASE_URL + path, timeout=3) as response:
        result = json.load(response)
    if result.get("status") != "success":
        raise ValueError("Prometheus API did not return success")
    return result["data"]


def check() -> None:
    groups = read_data("/api/v1/rules")["groups"]
    rules = [
        rule
        for group in groups
        if group["name"] == "flowops-console"
        for rule in group["rules"]
    ]
    names = {rule["name"] for rule in rules if rule["type"] == "alerting" and rule["health"] == "ok"}
    if not EXPECTED_ALERTS <= names:
        raise ValueError("Expected healthy alert rules not loaded: " + ", ".join(sorted(EXPECTED_ALERTS - names)))
    targets = read_data("/api/v1/targets")["activeTargets"]
    if not any(target["labels"].get("job") == "flowops-app" and target["health"] == "up" for target in targets):
        raise ValueError("FlowOps metrics target has not been scraped successfully")


def main() -> None:
    deadline = time.monotonic() + 45
    while True:
        try:
            check()
            print("Prometheus: expected alert rules loaded and FlowOps target healthy")
            return
        except (URLError, TimeoutError, ValueError, KeyError) as error:
            if time.monotonic() >= deadline:
                raise SystemExit(f"Monitoring verification failed: {error}") from None
            time.sleep(1)


if __name__ == "__main__":
    main()
