# HELPConnect development package

HELPConnect coordinates campus requests, incidents, planned work and events. This package contains the current development plans, two standalone UI previews and a local PostgreSQL service for Windows development. The integrated application and its database migrations are pending import from the Windows checkout. The HTML previews use in-memory fixtures and can be opened directly in a browser.

## Public development boundaries

Use fictional people, cases and events. Use local fixtures or test doubles for identity and integrations. Keep live Entra, Google, Keycloak and other sign-in providers disconnected. Use synthetic adapters for email, HELPInsights, Person Registry, event management and venue coordination during public development. Keep university records, credentials, environment files and database exports outside this repository. Transfer the completed development work to HELP University's private repository before connecting live services.

## Start the local database on Windows

With Docker Desktop running in Linux container mode, open PowerShell in this directory and run:

```powershell
if (-not (Test-Path -LiteralPath .env)) {
    $helpconnectPassword = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    "HELPCONNECT_DB_PASSWORD=$helpconnectPassword" | Set-Content -LiteralPath .env -Encoding ascii
}
docker compose up -d --wait db
docker compose exec -T db psql -U helpconnect_dev -d helpconnect_dev -v ON_ERROR_STOP=1 -c "SELECT 1;"
```

The database listens at `127.0.0.1:55432`. Both the local database name and development user are `helpconnect_dev`. Use the password in the local `.env` file. The named volume preserves data when you run `docker compose down`. Keep the existing `.env` with its volume. The PostgreSQL image applies initial credentials when it creates a new database directory.

Run the imported application's own migrations and synthetic seed procedure once its source is available. The local database starts empty apart from the standard PostgreSQL objects.

## Development scope

- [Campus coordination and PR plan](docs/campus-coordination-pr-plan.md)
- [Staged requirements and activation](docs/staged-requirements-and-activation.md)
- [Campus coordination preview](preview/HELPConnect-campus-coordination-preview.html)
- [Agent dashboard preview](preview/HELPConnect-dashboard-preview.html)

The plans include manual Event tickets and their delivery checklist before the event-system trigger. The Project Owner controls activation at each stage. The previews demonstrate selected workflows and contain sample data.
