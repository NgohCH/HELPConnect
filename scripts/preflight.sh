#!/bin/sh
set -eu
printf '%s\n' 'HELP service development preflight'
command -v python3 >/dev/null 2>&1 || { echo 'BLOCKED: Python 3 missing'; exit 1; }
python3 --version
if command -v docker >/dev/null 2>&1; then
  docker --version
  if docker compose version >/dev/null 2>&1; then docker compose version; else echo 'WARN: Docker Compose plugin missing'; fi
else
  echo 'WARN: Docker unavailable; container checks NOT RUN'
fi
if command -v git >/dev/null 2>&1; then git --version; else echo 'WARN: Git missing'; fi
if [ -f .env ]; then echo 'Found local .env (excluded from Git)'; else echo 'NOTE: .env not present; see the README for local Compose database credentials'; fi
printf '%s\n' 'Preflight complete; warnings must be addressed before relevant release gates.'
