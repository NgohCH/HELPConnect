#!/bin/sh
# Guarded unattended development runner: no network actions, pushes, merges, or deployment.
set -eu
case "${1:-}" in
  --check)
    sh scripts/preflight.sh
    sh scripts/test_local.sh
    ;;
  --ticket-gate)
    if [ "$#" -ne 2 ]; then echo "Usage: sh scripts/run_unattended.sh --ticket-gate T-NNN" >&2; exit 2; fi
    python3 scripts/ticket_gate.py "$2"
    ;;
  --plan)
    cat docs/GITHUB_AND_AUTONOMOUS_RUN.md
    ;;
  *)
    echo 'Usage: sh scripts/run_unattended.sh --check | --plan | --ticket-gate T-NNN'
    echo 'This safe runner executes available local checks only; agent orchestration requires a separately approved CLI/runtime.'
    exit 2
    ;;
esac
