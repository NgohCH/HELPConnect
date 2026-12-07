# HELPConnect development package

HELPConnect coordinates campus service cases. This repository includes the integrated Windows application, PostgreSQL migrations, synthetic tests, rollout plans and two standalone previews. The previews use in-memory fixtures and open directly in a browser.

## Public development boundaries

Use fictional people, cases and events. Use local fixtures or test doubles for identity and integrations. Keep live Entra, Google, Keycloak and other sign-in providers disconnected. Use synthetic adapters for email, HELPInsights, Person Registry, event management and venue coordination during public development. Keep university records, credentials, environment files and database exports outside this repository. Transfer the completed development work to HELP University's private repository before connecting live services.

## Start the local database on Windows

With Docker Desktop running in Linux container mode, open PowerShell in this directory and run:

```powershell
if (-not (Test-Path -LiteralPath .env) -or
    -not (Select-String -LiteralPath .env -Pattern '^HELPCONNECT_DB_PASSWORD=.+$' -Quiet)) {
    $helpconnectPassword = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    "`nHELPCONNECT_DB_PASSWORD=$helpconnectPassword" | Add-Content -LiteralPath .env -Encoding ascii
}
docker --host npipe:////./pipe/docker_engine compose up -d --wait db
docker --host npipe:////./pipe/docker_engine compose exec -T db psql -U helpconnect_dev -d helpconnect_dev -v ON_ERROR_STOP=1 -c "SELECT 1;"
```

The database listens at `127.0.0.1:55432`. Both the local database name and development user are `helpconnect_dev`. Use the password in the local `.env` file. The named volume preserves data when you run `docker --host npipe:////./pipe/docker_engine compose down`. Keep the existing `.env` with its volume. The PostgreSQL image applies initial credentials when it creates a new database directory.

If another service owns port 55432, set `$env:HELPCONNECT_DB_PORT = '55433'` before running Compose. The database still binds to loopback.

The separate `compose.dev.yml` file runs the HTTP liveness scaffold and requires no database credentials.

## Run the application and tests

With Python and Docker Desktop running in Linux container mode, use the disposable synthetic pilot for application development. The pilot runs all migrations, creates synthetic fixtures and opens two loopback HTTP listeners. It talks to its own PostgreSQL 16 container through Docker. Compose provides a separate PostgreSQL endpoint for local SQL development.

```powershell
python -B scripts/run_local_pilot.py --engineer-demo
```

Open the printed `/pilot` link, choose a workspace and select its synthetic test identity. Ctrl+C stops the pilot and removes its database. Node.js and Windows Chrome are required for the browser regression.

```powershell
python -B scripts/run_required_tests.py tests
python -B scripts/run_local_pilot.py --verify
python -B integration_tests/browser/browser.py
```

See the [synthetic pilot guide](docs/LOCAL_SYNTHETIC_PILOT.md) for named engineer handover and durable retry, and the [test and release plan](docs/TEST_AND_RELEASE_PLAN.md) for the full PostgreSQL suite.

Run the quality suite with `python -B scripts/run_required_tests.py quality_tests` in Linux. It exercises the POSIX shell runner.

## Development scope

- [Campus coordination and PR plan](docs/campus-coordination-pr-plan.md)
- [Staged requirements and activation](docs/staged-requirements-and-activation.md)
- [Campus coordination preview](preview/HELPConnect-campus-coordination-preview.html)
- [Agent dashboard preview](preview/HELPConnect-dashboard-preview.html)

The plans include manual Event tickets and their delivery checklist before the event-system trigger. The Project Owner controls activation at each stage. The previews demonstrate selected workflows and contain sample data.

See the [Windows import and continuation record](docs/WINDOWS_IMPORT.md) for source provenance, pending acceptance and work package order.
