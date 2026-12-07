#!/bin/sh
# Fail-closed POSIX runner. A failing test MUST propagate even with logs.
set -eu
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir -p .evidence-local
if python3 "$script_dir/run_required_tests.py" tests > .evidence-local/unit.log 2>&1; then
  cat .evidence-local/unit.log
else
  rc=$?
  cat .evidence-local/unit.log
  printf 'FAIL: unit tests exit=%s\n' "$rc" >&2
  exit "$rc"
fi
python3 -m compileall -q app tests scripts
python3 "$script_dir/run_required_tests.py" quality_tests
python3 scripts/check_skill_evidence.py --schema-only
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
 docker compose -f compose.dev.yml config >/dev/null
 # Keep legacy scaffold separate from true readiness.
 if command -v curl >/dev/null 2>&1 && curl -fsS --max-time 2 http://127.0.0.1:8080/health/live >/dev/null 2>&1; then
   curl -fsS --max-time 3 http://127.0.0.1:8080/health/live > .evidence-local/liveness.json
 else
   echo 'NOT_RUN: live HTTP scaffold health; service not started' > .evidence-local/health.not-run
 fi
else
 echo 'NOT_RUN: Docker/Compose unavailable' > .evidence-local/docker.not-run
fi
printf '%s\n' 'Local scaffold checks complete; full release tests still NOT_RUN.'
