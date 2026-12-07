#!/bin/sh
set -eu
printf 'HELP platform setup preflight (local tools only; no secrets):\n'
for tool in git python3 docker curl; do
 if command -v "$tool" >/dev/null 2>&1; then printf 'FOUND %s\n' "$tool"; else printf 'MISSING %s\n' "$tool"; fi
done
if command -v docker >/dev/null 2>&1; then
 if docker compose version >/dev/null 2>&1; then echo 'FOUND docker compose'; else echo 'MISSING docker compose'; fi
fi
printf 'NOTE: configuration, credentials, provider connectivity, backups and production readiness NOT VERIFIED.\n'
