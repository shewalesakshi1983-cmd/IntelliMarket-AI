# IntelliMarket AI

**An integrated, dataset-scoped business intelligence and machine-learning platform.** IntelliMarket AI brings secure data workspaces, data quality, exploratory analysis, business reporting, predictive analytics, and explainable local data analysis into one Flask application.

> **Project status:** the current automated suite passed **125 tests**. The synthetic end-to-end workflow and provider integration are tested with isolated databases and mocked network responses. A live MySQL deployment, a real browser session, and a live LLM connection have **not** been verified. See [Verification status](#verification-status) before presenting this as deployment-ready.

## Problem statement

Teams often move between spreadsheets, ad hoc scripts, dashboards, and analysis tools to answer basic business questions. That makes data ownership, repeatable cleaning, analysis history, and security difficult to maintain. IntelliMarket AI provides one application for working with user-uploaded datasets and producing traceable, calculated results.

## Objectives

- Keep each user's workspaces, datasets, reports, and analysis history scoped to that user.
- Make common data preparation and analysis tasks accessible through a responsive web UI.
- Calculate displayed metrics from selected data rather than sample or hardcoded values.
- Keep source datasets intact when producing cleaned versions.
- Use clear local calculations as the source of truth for analytical results.

## Real-world use cases

- Review completeness, duplicates, types, and outliers in sales or operations spreadsheets.
- Compare sales, categories, products, regions, and customers in a dataset-backed BI view.
- Explore distributions, correlations, and feature relationships before modelling.
- Run read-only SQL against a temporary catalog built from datasets a user owns.
- Generate and retain PDF, Excel, CSV, and HTML analysis reports.
- Produce sales forecasts, churn classifications, customer segments, and statistical anomaly reviews.
- Ask natural-language questions and receive calculated results with an optional LLM explanation.

## Features

| Module | Implemented capability |
| --- | --- |
| Authentication | Registration, login/logout, password hashing, CSRF-protected forms, login throttling, and active-account checks. |
| Workspaces | Owner-scoped create, list, view, edit, and delete operations. |
| Data Integration Hub | Bounded CSV/XLS/XLSX uploads, private generated storage keys, preview, download, and delete. |
| Data Quality | Profiling, cleaning preview, supported conversions and missing-value strategies, derived dataset versions, lineage, and safe exports. |
| EDA | Dataset overview, univariate statistics, distributions, correlation analysis, Plotly charts, and HTML/PDF exports. |
| Business Intelligence | Dataset-derived KPIs, date/dimension filters, sales analytics, charts, CSV/Excel exports, and report history. |
| SQL Analytics Studio | Read-only `SELECT`/`WITH` queries against an isolated in-memory SQLite catalog of authorized uploaded datasets; saved queries and history. |
| Reporting & Export | Configurable reports and templates with PDF, Excel, CSV, and HTML output, ownership-scoped history, download, and deletion. |
| Predictive Analytics | Time-series forecast, churn classification, RFM/K-Means-style segmentation, evaluation, history, and private model artifacts. |
| AI Data Analyst | Deterministic Pandas question handling, follow-up context, charts, saved conversations, and optional grounded LLM explanations. |
| Smart Insights | Calculated business observations, statistical anomaly methods, severity levels, alert history, and Plotly charts. |
| Admin, Security & Audit | Admin-only dashboard, account search/actions, role protections, security events, and audit views. |

Details and diagrams are in [Architecture](docs/ARCHITECTURE.md), the [Developer Guide](docs/DEVELOPER_GUIDE.md), and the [Interview Guide](docs/INTERVIEW_GUIDE.md). The [Screenshot Checklist](docs/SCREENSHOT_CHECKLIST.md) identifies portfolio images to capture; no fake screenshots are included.

## Technology stack

- Python 3.10+ (the source uses modern Python type syntax)
- Flask 3, Flask-Login, Flask-WTF, Flask-SQLAlchemy / SQLAlchemy 2
- MySQL 8 with PyMySQL as the configured application database driver
- Pandas and NumPy for data preparation, statistics, analytics, and custom ML routines
- Plotly for interactive charts
- Bootstrap 5.3 templates for the responsive UI
- OpenPyXL, `xlrd`, and ReportLab for Excel and PDF handling
- Python `unittest` for automated tests
- Waitress as the optional production WSGI server (`requirements-prod.txt`)
- Python standard-library `urllib` for the optional OpenAI-compatible provider transport

## Architecture overview

The app factory in `app/__init__.py` registers feature blueprints, initializes SQLAlchemy, Flask-Login, and CSRF protection, and selects production configuration when `APP_ENV=production`. Feature routes delegate to engine/service modules. The six ORM models represent users, workspaces, datasets, analysis history, reports, and activity logs. Dataset files and generated artifacts are stored separately from relational metadata.

```mermaid
flowchart LR
    Browser[Browser / Bootstrap UI] --> Flask[Flask app factory]
    Flask --> Auth[Login and CSRF]
    Flask --> Routes[Feature blueprints]
    Routes --> Services[Feature services]
    Services --> Engines[Pandas / NumPy / Plotly engines]
    Services --> ORM[SQLAlchemy ORM]
    ORM --> MySQL[(MySQL 8)]
    Services --> Files[(Private uploads and report/model artifacts)]
    Services -. optional HTTPS explanation request .-> LLM[OpenAI-compatible LLM]
    Engines --> Charts[Plotly JSON / report exports]
    Charts --> Browser
```

See [Architecture documentation](docs/ARCHITECTURE.md) for request, relationship, cleaning, and AI flow diagrams.

## Project layout

```text
app/                  Flask blueprints, engines, services, ORM models, templates
  admin/              Admin routes and authorization
  assistant/          Local analysis, provider, persistence, routes
  auth/               Registration, login, logout, user loader
  bi/                 Business intelligence calculations and routes
  data_hub/           Upload validation, storage, ownership checks
  data_quality/       Data profiling, cleaning, derived versions, exports
  eda/                Summary statistics, charts, report exporters
  models/             Six SQLAlchemy models and shared timestamp/table options
  predictive/         Forecasting, churn, segmentation, model persistence
  reporting/          Report builder, serializers, persistence and routes
  smart_insights/     Insight/anomaly calculations and alert routes
  sql_studio/         Read-only SQLite catalog, query execution and history
  templates/          Jinja pages, including Bootstrap-based screens
config/               Environment configuration and ProductionConfig
database/             Shared SQLAlchemy extension
docs/                 Architecture, developer, and screenshot documentation
migrations/           Operator-reviewed SQL migration(s)
tests/                Isolated unit, route, provider-mock, and synthetic E2E tests
uploads/               Runtime private dataset storage (gitignored)
reports/               Runtime report storage (gitignored)
run.py                 Development entry point and production-server guard
init_db.py             Create missing ORM tables; does not alter existing tables
requirements.txt       Core application dependencies
requirements-prod.txt  Core dependencies plus Waitress
```

## Installation and local setup

The steps below assume Windows PowerShell from the project root. Use an equivalent virtual-environment activation command on other platforms.

1. Install Python 3.10 or newer and MySQL 8. Create a dedicated application database and database user (see [MySQL setup](#mysql-setup-and-migration)).
2. Create and activate a virtual environment; install the core dependencies:

   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   python -m pip install --upgrade pip
   pip install -r requirements.txt
   ```

3. Create a local environment file and configure it:

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```

   For local development set `APP_ENV=development`; replace the database placeholders with a dedicated MySQL account and replace the secret-key placeholder. Keep `FLASK_DEBUG=0` unless debugging locally. `SESSION_COOKIE_SECURE=0` is appropriate only for local plain-HTTP development; use `1` behind HTTPS.

   Generate a strong signing key locally (do not commit the generated value):

   ```powershell
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

4. For a new empty database, create the current ORM tables:

   ```powershell
   python init_db.py
   ```

   This calls SQLAlchemy `create_all` for missing tables; it is **not** a schema-upgrade system. For an existing database, follow the manual migration procedure below before deployment.

5. Start the development server:

   ```powershell
   python run.py
   ```

   Open `http://127.0.0.1:5000`. `python run.py` deliberately refuses to run when `APP_ENV=production`.

## MySQL setup and migration

Use a dedicated database account rather than the MySQL root account. In a MySQL administrative session, create the database and grant only the privileges this app needs:

```sql
CREATE DATABASE intellimarket_db
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'intellimarket_app'@'localhost' IDENTIFIED BY 'SET_A_PRIVATE_PASSWORD';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES
  ON intellimarket_db.* TO 'intellimarket_app'@'localhost';
```

Replace the example password locally. Do not commit it or paste it into documentation. Set `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and `DB_PASSWORD` in `.env`.

The current SQL file, [`migrations/2026_12_17_add_user_role.sql`](migrations/2026_12_17_add_user_role.sql), adds the Admin role column and removes selected legacy cleaning details from audit JSON. **Do not run it automatically.** Back up first, review it, and apply it once to an existing schema that predates the role column. For example, in PowerShell:

```powershell
mysqldump --single-transaction --routines --triggers --events `
  --host=YOUR_DB_HOST --user=YOUR_DB_USER --password `
  --database=YOUR_DB_NAME `
  > .\intellimarket-before-migration.sql
mysql --host=YOUR_DB_HOST --user=YOUR_DB_USER --password `
  --database=YOUR_DB_NAME
```

`--password` prompts interactively. At the MySQL prompt, run `source C:/absolute/path/to/project/migrations/2026_12_17_add_user_role.sql;` and then `exit`. Confirm the role column and migration effects in staging before applying to production. Keep the backup private and outside the repository.

After creating an account through registration, bootstrap the first active administrator with the operator-only command:

```powershell
flask --app run:create_app admin-promote-first admin@example.com
```

The command refuses promotion if an active administrator already exists and writes an audit event. A fresh database initialized from the current ORM models already includes the role column; do not apply the `ADD COLUMN role` migration to that fresh schema.

## Production startup

1. Set `APP_ENV=production`, a random `SECRET_KEY` of at least 32 characters, explicit non-placeholder database environment variables, `FLASK_DEBUG=0`, and `SESSION_COOKIE_SECURE=1`.
2. Install production dependencies:

   ```powershell
   pip install -r requirements-prod.txt
   ```

3. Put Waitress behind a TLS-terminating reverse proxy and configure trusted forwarded headers at the deployment boundary. Bind the app to loopback when the proxy is on the same host:

   ```powershell
   waitress-serve --listen=127.0.0.1:8080 --call run:create_app
   ```

The production app factory rejects missing/placeholder DB settings, short signing keys, debug mode, insecure session cookies, and disabled CSRF. Configure the reverse proxy, firewall, backups, monitoring, storage permissions, and secret delivery for the actual hosting environment.

## AI provider configuration

The Assistant always calculates its answer locally first. An optional configured provider receives a bounded question, selected dataset schema, safe follow-up metadata, and local aggregate results; it adds a short explanation only. Raw dataset rows and charts are not sent. Customer-level queries remain local. The user interface labels provider configuration and per-answer mode, and local results remain available after provider errors.

Supported providers are `openai` and `openai_compatible` Chat Completions endpoints. Configure environment variables (the root `.env` is loaded for local development):

```text
LLM_PROVIDER=openai
LLM_MODEL=gpt-4o-mini
LLM_API_KEY=YOUR_PRIVATE_PROVIDER_KEY
LLM_BASE_URL=https://api.openai.com/v1/chat/completions
LLM_TIMEOUT_SECONDS=15
```

`OPENAI_API_KEY` is accepted as an alternate key variable. The API key is read from the process environment, is not included in Flask config or status output, and must never be committed. Remote endpoints must use HTTPS. The configured status means settings are present; connectivity is attempted only when an explanation is requested.

## Testing and health checks

Run the automated suite from the repository root:

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest tests/ -q
python -m compileall -q app config tests run.py
python -m pip check
```

`requirements-dev.txt` extends the runtime `requirements.txt` with `pytest` (the suite runner) and `playwright` (the standalone browser script). The suite itself is `unittest`-style and is collected by pytest; `pytest-playwright` is not used. To run the browser checks, install the Chromium browser once and run the script:

```powershell
python -m playwright install chromium
python playwright_tests.py
```

The latest full suite recorded **125 passing tests**. It uses isolated SQLite databases and mocked provider responses; it does not exercise the configured production MySQL server or make a live LLM call. The synthetic cross-module workflow is `tests/test_e2e_workflow.py`.

- `GET /health` is an app liveness check.
- `GET /db-health` executes `SELECT 1` and reports database connectivity without returning connection details.

`python test_db.py` is an explicit MySQL connectivity script. It delegates to a check that asserts the built-in `localhost:3306/intellimarket_db` target and requires a non-empty password, so it is not a generic configured-database check; run it intentionally only after configuring that safe development or staging target. It was not part of the reported test run.

## Security features

- Flask-Login authentication and server-side role authorization.
- Global Flask-WTF CSRF protection for forms and mutation routes.
- Secure, HttpOnly, SameSite session settings; production requires secure cookies and HTTPS deployment.
- Ownership-scoped workspace, dataset, report, model, and conversation queries.
- Bounded CSV/XLS/XLSX parsing; generated storage names; path validation; private file folders.
- Data cleaning creates derived datasets, preserving the source.
- SQL Studio exposes a read-only SQLite catalog built only from the user's selected owned datasets; its authorizer blocks writes and dangerous functions, with timeouts and row/resource limits.
- Password hashes only; audit metadata is intentionally restricted and login attempts are rate-limited.
- LLM key stays in environment variables; requests use HTTPS, timeouts, size limits, personal-value redaction, and local fallback.

## Verification status

| Area | Status |
| --- | --- |
| Automated suite | **Verified:** 125 tests passed in the latest full run. |
| Python syntax and installed dependency consistency | **Verified:** compile check and `pip check` passed. |
| Synthetic multi-module user workflow | **Verified through Flask test client** with synthetic data and isolated SQLite. |
| ORM/MySQL compatibility | **Not verified by the current suite:** no live MySQL 8 connection, migration, or MySQL DDL compilation check was run. The automated tests use isolated SQLite. |
| Browser and responsive layout | **Pending:** browser automation host was unavailable; no real screenshots or visual browser verification are claimed. |
| LLM provider | Mocked request/response and fallback paths are tested; **no live provider connection was performed**. |
| Production deployment | **Pending:** configure secrets, staging MySQL, reviewed migration where applicable, TLS proxy, storage, and live smoke checks. |

## Known limitations and future enhancements

- The AI Assistant uses deterministic local intent handling for supported question patterns. The optional LLM adds a constrained explanation; it is not a general-purpose chat agent or a freeform SQL generator.
- Only OpenAI-compatible Chat Completions transport is implemented. No live provider credentials or endpoint have been tested.
- SQL Studio queries an in-memory SQLite catalog made from authorized uploaded files; it does not browse or query arbitrary MySQL schemas.
- Forecasting, churn classification, clustering, and anomaly detection are implemented in project code with NumPy/Pandas routines. Validate models and business conclusions against domain data before operational use.
- Scheduled reports/background jobs and a live-browser screenshot set are not currently implemented/verified.
- Browser assets such as Bootstrap and Plotly are loaded from CDNs, so offline UI operation is not established.
- Future work could add supported provider adapters, optional queued report jobs, stronger production observability, browser automation, database migration tooling, and richer ML validation after deployment needs are defined.

## License

No license file is currently present. Add an appropriate license before accepting external contributions or publishing the repository for reuse.
