#!/usr/bin/env bash
set -euo pipefail
umask 077

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE_URL="${FLOWOPS_DEMO_URL:-http://127.0.0.1:8000}"
KEY="portfolio-demo-9001"
TENANT_A_PID=""
TENANT_B_PID=""
JOURNEY=0
for arg in "$@"; do
  case "$arg" in
    --journey) JOURNEY=1 ;;
    *) echo "Unknown argument: $arg" >&2; exit 2 ;;
  esac
done

# The original guided demo is a mutating, synthetic local rehearsal. Do not
# treat a remote deployment URL or a bearer token as authorization to write.
if ! python3 - "$BASE_URL" <<'PY'
import sys
from urllib.parse import urlsplit
try:
    value = sys.argv[1]
    parsed = urlsplit(value)
    valid = (
        value.isascii() and all(32 < ord(c) < 127 and c != chr(92) for c in value)
        and parsed.scheme in {"http", "https"} and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        and parsed.username is None and parsed.password is None
        and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment and parsed.port != 0
    )
    if not valid:
        raise ValueError("Not a loopback origin")
except ValueError:
    sys.exit(2)
PY
then
  echo "The mutating demo requires an explicit local loopback origin." >&2
  exit 2
fi
BASE_URL="${BASE_URL%/}"
if [[ "$JOURNEY" == 1 && "${FLOWOPS_DISPOSABLE_DEMO:-0}" != 1 ]]; then
  echo "The guided journey requires FLOWOPS_DISPOSABLE_DEMO=1 and a disposable synthetic stack." >&2
  exit 2
fi
TMP_DIR="$(mktemp -d)"

cleanup() {
  local pid
  for pid in "$TENANT_A_PID" "$TENANT_B_PID"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      wait "$pid" 2>/dev/null || true
    fi
  done
  rm -rf -- "$TMP_DIR"
}
trap cleanup EXIT

allocate_port() {
  python -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'
}

wait_ready() {
  local url="$1" pid="$2" label="$3" attempt
  for attempt in $(seq 1 50); do
    if curl --fail --silent "$url/ready" >/dev/null 2>&1; then
      return 0
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "${label} API exited before readiness." >&2
      return 1
    fi
    sleep 0.2
  done
  echo "Timed out waiting for ${label} API readiness." >&2
  return 1
}

# Optional local synthetic credentials. Keep them out of process arguments.
AUTH=()
if [[ -n "${FLOWOPS_DEMO_TOKEN:-}" ]]; then
  if [[ ! "$FLOWOPS_DEMO_TOKEN" =~ ^[A-Za-z0-9._~+/=-]+$ ]]; then
    echo "Invalid local demo bearer credential." >&2
    exit 2
  fi
  printf 'Authorization: Bearer %s\n' "$FLOWOPS_DEMO_TOKEN" > "${TMP_DIR}/auth.headers"
  AUTH=(-H "@${TMP_DIR}/auth.headers")
fi

api() {
  local method="$1" path="$2"; shift 2
  # ${AUTH[@]+...} guards the empty-array case on macOS bash 3.2 with set -u.
  curl --fail --silent --show-error --max-time 20 -X "$method" ${AUTH[@]+"${AUTH[@]}"} "$@" "${BASE_URL}${path}"
}

# poll_for <description> <max-seconds> <command...> — retry a check every 2 s
# until it succeeds or the deadline passes. Workflow steps progress on the
# stack's own 2 s scheduler/worker/timer intervals.
poll_for() {
  local desc="$1" max="$2"; shift 2
  local deadline=$(( $(date +%s) + max ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if "$@" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  echo "Timed out after ${max}s waiting for ${desc}." >&2
  return 1
}

echo "Checking ${BASE_URL}/health"
health="$(curl --fail --silent --show-error "${BASE_URL}/health")"
[[ "$health" == *'"status":"ok"'* ]]
echo "  ok: ${health}"

echo "Submitting and replaying an urgent network ticket"
payload='{"userId":7,"id":9001,"title":"VPN outage - all users cannot work","completed":false}'
api POST "/tickets" \
  -D "${TMP_DIR}/first.headers" \
  -H 'Content-Type: application/json' \
  -H "Idempotency-Key: ${KEY}" \
  -d "$payload" > "${TMP_DIR}/first.json"
grep -q '"priority":"urgent"' "${TMP_DIR}/first.json"
grep -q '"queue":"it-network"' "${TMP_DIR}/first.json"
echo "  routing: urgent / it-network"

api POST "/tickets" \
  -D "${TMP_DIR}/replay.headers" \
  -H 'Content-Type: application/json' \
  -H "Idempotency-Key: ${KEY}" \
  -d "$payload" > "${TMP_DIR}/replay.json"
grep -qi '^idempotency-replayed: true' "${TMP_DIR}/replay.headers"
echo "  replay: idempotency-replayed: true"

dashboard_status="$(curl --fail --silent --show-error -o /dev/null -w '%{http_code}' "${BASE_URL}/dashboard")"
[[ "$dashboard_status" == 200 ]]
echo "Dashboard check: HTTP ${dashboard_status}"

if [[ "$JOURNEY" == 0 ]]; then
  port_a="$(allocate_port)"
  port_b="$(allocate_port)"
  while [[ "$port_a" == "$port_b" ]]; do port_b="$(allocate_port)"; done
  token_a="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
  token_b="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
  printf 'Authorization: Bearer %s\n' "$token_a" > "${TMP_DIR}/tenant-a.headers"
  printf 'Authorization: Bearer %s\n' "$token_b" > "${TMP_DIR}/tenant-b.headers"
  db_url="sqlite:///${TMP_DIR}/tenant-demo.db"

  (
    cd "$ROOT"
    FLOWOPS_ENVIRONMENT=development FLOWOPS_AUTH_REQUIRED=true FLOWOPS_UI_AUTH_REQUIRED=false \
    FLOWOPS_DATABASE_URL="$db_url" FLOWOPS_DEV_BEARER_TOKEN="$token_a" \
    FLOWOPS_DEV_TENANT_KEY=tenant-a uvicorn src.api:app --host 127.0.0.1 --port "$port_a"
  ) >"${TMP_DIR}/tenant-a.log" 2>&1 &
  TENANT_A_PID=$!
  (
    cd "$ROOT"
    FLOWOPS_ENVIRONMENT=development FLOWOPS_AUTH_REQUIRED=true FLOWOPS_UI_AUTH_REQUIRED=false \
    FLOWOPS_DATABASE_URL="$db_url" FLOWOPS_DEV_BEARER_TOKEN="$token_b" \
    FLOWOPS_DEV_TENANT_KEY=tenant-b uvicorn src.api:app --host 127.0.0.1 --port "$port_b"
  ) >"${TMP_DIR}/tenant-b.log" 2>&1 &
  TENANT_B_PID=$!
  url_a="http://127.0.0.1:${port_a}"
  url_b="http://127.0.0.1:${port_b}"
  wait_ready "$url_a" "$TENANT_A_PID" "Tenant A"
  wait_ready "$url_b" "$TENANT_B_PID" "Tenant B"

  tenant_payload='{"userId":77,"id":91001,"title":"Tenant A demo ticket","completed":false}'
  curl --fail --silent --show-error -H 'Content-Type: application/json' \
    -H "@${TMP_DIR}/tenant-a.headers" -d "$tenant_payload" \
    "${url_a}/tickets" > "${TMP_DIR}/tenant-ticket.json"
  ticket_id="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["ticket_id"])' "${TMP_DIR}/tenant-ticket.json")"
  curl --fail --silent --show-error -H "@${TMP_DIR}/tenant-a.headers" \
    "${url_a}/tickets/${ticket_id}" > "${TMP_DIR}/tenant-before.json"
  tenant_b_status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
    -H "@${TMP_DIR}/tenant-b.headers" "${url_b}/tickets/${ticket_id}")"
  [[ "$tenant_b_status" == 404 ]]
  curl --fail --silent --show-error -H "@${TMP_DIR}/tenant-a.headers" \
    "${url_a}/tickets/${ticket_id}" > "${TMP_DIR}/tenant-after.json"
  cmp -s "${TMP_DIR}/tenant-before.json" "${TMP_DIR}/tenant-after.json"
  echo "Tenant boundary: Tenant B HTTP ${tenant_b_status} for Tenant A ticket ${ticket_id}; Tenant A read unchanged."
  echo "FlowOps demo passed."
  exit 0
fi

# ---------------------------------------------------------------------------
# Guided journey (--journey): a day in the life of the FlowOps demo stack.
#
# Requires a FULL stack (app + worker + scheduler + timers + outbox), e.g.
#   docker compose up -d --wait
#   docker compose exec app python -m scripts.seed_demo
#   ./scripts/demo_smoke.sh --journey
# Every stop narrates what an operator would see; the matching prose lives
# in docs/portfolio-demo.md.

TS="$(date +%s)"
JOURNEY_REQUEST_ID=""
JOURNEY_DELIVERY_ID=""
PAUSED_REQUEST_ID=""

find_request_id() {
  local employee="$1"
  api GET "/onboarding-requests" | python3 -c '
import json, sys
name = sys.argv[1]
for request in json.load(sys.stdin):
    if request.get("employee_name") == name:
        print(request["id"])
        break
else:
    sys.exit(1)
' "$employee"
}

triggered_request_id() {
  api GET "/triggers/demo-new-hire/deliveries" | python3 -c '
import json, sys
delivery_id = int(sys.argv[1])
for receipt in json.load(sys.stdin):
    if receipt["id"] == delivery_id and receipt["event_id"] == "journey-" + sys.argv[2] and receipt["status"] == "succeeded":
        request_id = str(receipt["request_id"])
        if request_id.isdecimal() and int(request_id) > 0:
            print(request_id)
            sys.exit(0)
sys.exit(1)
' "$JOURNEY_DELIVERY_ID" "$TS"
}

request_item_field() {
  local request_id="$1" step_key="$2" field="$3"
  api GET "/onboarding-requests/${request_id}" | python3 -c '
import json, sys
for item in json.load(sys.stdin)["checklist"]:
    if item["step_key"] == sys.argv[2]:
        print(item[sys.argv[3]])
        break
' "$request_id" "$step_key" "$field"
}

journey_item_id() {
  local step_key="$1"
  api GET "/onboarding-requests/${JOURNEY_REQUEST_ID}" | python3 -c '
import json, sys
for item in json.load(sys.stdin)["checklist"]:
    if item["step_key"] == sys.argv[1]:
        print(item["id"])
        break
' "$step_key"
}

journey_step_completed() {
  [[ "$(request_item_field "$JOURNEY_REQUEST_ID" "$1" status)" == "completed" ]]
}

paused_step_requeued() {
  [[ "$(request_item_field "$PAUSED_REQUEST_ID" create_user_account queue)" == "it-management" ]]
}

overdue_log_present() {
  api GET "/execution-logs?limit=200" | grep -q 'onboarding.step.overdue'
}

stop_trigger() {
  local secret signature body webhook_ts
  echo
  echo "== Stop 2 of 6: an event fires a trigger =="
  echo "   The seeded HR webhook source rotates its secret (the API shows a"
  echo "   secret exactly once), the journey signs a new-hire event with it,"
  echo "   and the durable job queue turns the delivery into an onboarding"
  echo "   request pinned to the onboarding-dag definition."
  secret="$(api POST "/event-sources/demo-source/rotate-secret" | python3 -c 'import json,sys; print(json.load(sys.stdin)["secret"])')"
  body="$(python3 - "$TS" <<'PY'
import json, sys
print(json.dumps({
    "event_id": f"journey-{sys.argv[1]}",
    "name": f"Journey Newhire {sys.argv[1]}",
    "email": f"journey.newhire.{sys.argv[1]}@example.test",
    "department": "Support",
    "requester_id": 9,
}))
PY
)"
  webhook_ts="$(date +%s)"
  signature="$(printf '%s' "$secret" | python3 -c '
import hashlib, hmac, sys
secret = sys.stdin.buffer.read()
ts, body = sys.argv[1:]
print("sha256=" + hmac.new(secret, f"{ts}.".encode() + body.encode(), hashlib.sha256).hexdigest())
' "$webhook_ts" "$body")"
  unset secret
  printf 'X-FlowOps-Signature: %s\n' "$signature" > "${TMP_DIR}/signature.headers"
  JOURNEY_DELIVERY_ID="$(api POST "/webhooks/triggers/demo-new-hire" \
    -H 'Content-Type: application/json' \
    -H "X-FlowOps-Timestamp: ${webhook_ts}" \
    -H "@${TMP_DIR}/signature.headers" \
    -d "$body" | python3 -c 'import json,sys; r=json.load(sys.stdin); assert r["status"] == "queued"; print(r["delivery_id"])' )"
  echo "   delivery accepted and queued (event journey-${TS})"
  poll_for "the triggered onboarding request" 60 triggered_request_id
  JOURNEY_REQUEST_ID="$(triggered_request_id)"
  api GET "/onboarding-requests/${JOURNEY_REQUEST_ID}" | python3 -c '
import json, sys
request = json.load(sys.stdin)
assert request["employee_name"] == "Journey Newhire " + sys.argv[1]
assert request["tenant_key"] == "demo" and request["definition_key"] == "onboarding-dag"
assert request["definition_version"] == 1
' "$TS"
  echo "   worker processed the delivery -> pinned tenant request ${JOURNEY_REQUEST_ID}"
}

stop_workflow_run() {
  echo
  echo "== Stop 3 of 6: a workflow run takes over =="
  echo "   Start the exact request created by the signed receipt; the"
  echo "   scheduler resolves its published DAG and enqueues ready steps."
  [[ -n "$JOURNEY_REQUEST_ID" ]]
  api POST "/onboarding-requests/${JOURNEY_REQUEST_ID}/run" >/dev/null
  echo "   DAG run started for request ${JOURNEY_REQUEST_ID}"
  poll_for "run steps to appear (scheduler tick)" 60 \
    api GET "/onboarding-requests/${JOURNEY_REQUEST_ID}/run"
  echo "   scheduler is orchestrating the run"
}

stop_approval() {
  echo
  echo "== Stop 4 of 6: the human approval gate holds =="
  echo "   Approval-required steps stay pending until an operator approves"
  echo "   them; a step whose prerequisites are still blocked refuses early"
  echo "   approval (409), so the journey approves in DAG order."
  local item_id
  item_id="$(journey_item_id create_user_account)"
  api POST "/onboarding-requests/${JOURNEY_REQUEST_ID}/items/${item_id}/approve" >/dev/null
  echo "   approved 'Create user account'"
  poll_for "step create_user_account to complete" 90 journey_step_completed create_user_account
  item_id="$(journey_item_id grant_licenses)"
  api POST "/onboarding-requests/${JOURNEY_REQUEST_ID}/items/${item_id}/approve" >/dev/null
  echo "   approved 'Grant software licenses' (unblocked by the first completion)"
  poll_for "step grant_licenses to complete" 90 journey_step_completed grant_licenses
  echo "   both gated steps completed only after approval"
}

stop_sla() {
  echo
  echo "== Stop 5 of 6: an SLA timer escalates =="
  echo "   The seeded paused run's first step breached its SLA about 90 s"
  echo "   after seeding; the timers service logged the breach, re-queued the"
  echo "   step to the escalation queue, and wrote an escalation notification."
  poll_for "the overdue escalation log entry" 180 overdue_log_present
  echo "   execution log records onboarding.step.overdue"
  PAUSED_REQUEST_ID="$(find_request_id "Marcus Webb")"
  poll_for "the breached step to move to it-management" 30 paused_step_requeued
  echo "   step re-queued to the escalation queue (it-management)"
  echo "   request ${PAUSED_REQUEST_ID} itself is still paused awaiting approval"
}

stop_analytics() {
  echo
  echo "== Stop 6 of 6: analytics reflects the day =="
  api GET "/analytics/summary?tenant=demo" | python3 -c '
import json, sys
data = json.load(sys.stdin)
assert data["window"]["tenant_key"] == "demo"
assert data["runs"]["total"] >= 3 and data["runs"]["by_status"].get("paused", 0) >= 1
assert data["approvals"]["by_status"].get("completed", 0) >= 2
assert data["sla"]["by_status"].get("fired", 0) >= 1 or data["sla"]["breached"] >= 1
'
  api GET "/analytics/steps?tenant=demo" | python3 -c 'import json,sys; assert isinstance(json.load(sys.stdin), list)'
  echo "   React analytics API confirms tenant runs, approvals, SLA timers and step statistics."
}

echo
echo "== Stop 1 of 6: a ticket arrives =="
echo "   (shown above) intake validated the payload, classified it as"
echo "   network/urgent, routed it to it-network, and persisted an"
echo "   execution log; the replayed request was served idempotently."

stop_trigger
stop_workflow_run
stop_approval
stop_sla
stop_analytics

echo
echo "FlowOps guided journey passed."
