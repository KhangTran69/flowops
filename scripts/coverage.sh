#!/usr/bin/env bash
# Coverage gate: fails under the committed floor (ROADMAP Phase 3).
# Raise the floor as coverage improves; never lower it to make a PR pass.
# T5.1 ratchet: 83 -> 84 -> 85 (85.29% on main @ 64b3f4d, 2026-11-29, after the
# untested-seam suite: pinned-webhook SSRF guards, workflow_control, CLI
# entrypoints, M365 simulator, ticket processor)
#             -> 86 (86.01% on chore/coverage-floor-86 off 64b3f4d, 2026-11-30,
# after the daemon/timer/reports seams: timers sync+fire, outbox dispatcher
# loop and retention sweeps, logging configure, reporting-view lifecycle)
#             -> 87 (87.69% on chore/coverage-floor-87 off ba78dd9, 2026-12-01,
# after connector webhook verification/parsing and event-source administration
# seams: Slack/Teams signatures, scope-change guards, secret rotation).
# Next: 88.
# Locally: PYTHON=/path/to/venv/bin/python ./scripts/coverage.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python}"
[ -z "${PYTHON_OVERRIDE+x}" ] && [ -x ".venv/bin/python" ] && PYTHON=".venv/bin/python"
"$PYTHON" -m pytest -q --cov=src --cov-report=term-missing --cov-fail-under=87 "$@"
