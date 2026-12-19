# Developer Guide

This guide maps the current codebase so contributors can extend the existing modules instead of duplicating them.

## Application structure

`app.create_app()` in `app/__init__.py` is the application factory. It loads the selected config class, checks production invariants, initializes the shared SQLAlchemy extension, Flask-Login, and global CSRF protection, and registers feature blueprints. With `APP_ENV=production`, the factory selects `ProductionConfig`; `run.py` refuses to start Flask's development server in that mode.

### Source folders

| Path | Responsibility |
| --- | --- |
| `app/auth/` | Registration/login forms and routes, Flask-Login user loading, HMAC-fingerprinted login throttling and auth audit events. |
| `app/workspaces/` | Workspace forms, owner-scoped CRUD routes, and unique owner-scoped slugs. |
| `app/data_hub/` | Dataset ownership accessors, upload forms/routes, content/size validation, private storage paths, and preview parsing. |
| `app/data_quality/` | Data profiling, cleaning, preview confirmation, derived-version persistence, lineage, audit summaries, CSV/XLSX export helpers. |
| `app/eda/` | Dataset summary/statistics, column validation, Plotly chart serialization, correlation analysis, HTML/PDF EDA reports. |
| `app/bi/` | Column mapping, dataset filters, calculated KPIs and aggregations, Plotly charts, BI export/history routes. |
| `app/sql_studio/` | Converts selected authorized frames into a temporary in-memory SQLite catalog; validates read-only SQL; result paging, history, saved queries, and exports. |
| `app/reporting/` | Report configuration validation, report calculation/export, saved `Report` metadata, artifact ownership and downloads. |
| `app/predictive/` | Forecast, churn, and segmentation calculations; owned artifact persistence/loading and history. |
| `app/assistant/` | Local natural-language analysis (`engine.py`), provider transport (`provider.py`), safe orchestration/conversation persistence (`services.py`), and routes. |
| `app/smart_insights/` | Calculated business observations, statistical anomaly detection, alert state, comparison, and charts. |
| `app/admin/` | Admin-required route decorator, one-time first-admin CLI, user management, dashboard, audit/security event views. |
| `app/services/audit.py` | Shared activity-log writer with deliberately restricted audit metadata. |
| `app/models/` | SQLAlchemy ORM entities, timestamp mixin, MySQL table defaults, and relationships. |
| `app/templates/` | Jinja pages and shared Bootstrap navigation. Feature-specific pages are in subfolders matching blueprints. |
| `config/` | `.env` loading, base config, production fail-closed checks and MySQL URL. |
| `database/` | The shared SQLAlchemy extension imported by models and services. |
| `migrations/` | Manual SQL migration(s); no migration runner is configured. |
| `tests/` | `unittest` coverage, isolated SQLite app configs, synthetic cross-module workflow, mocked LLM boundary. |

`app/modules/` is currently only a placeholder package; active features are implemented in the blueprint directories above.

## Blueprint map

| Blueprint | Prefix / key routes |
| --- | --- |
| `main` | `/`, `/dashboard`, `/health`, `/db-health` |
| `auth` | `/auth/register`, `/auth/login`, `/auth/logout` |
| `workspaces` | `/workspaces/`, `/workspaces/new`, `/<id>`, `/<id>/edit`, `/<id>/delete` |
| `data_hub` | Workspace-scoped dataset upload, list, preview, download, and delete endpoints. |
| `data_quality` | `/data-quality`, dataset profile/clean, derived export and history routes. |
| `eda` | `/eda/`, `/eda/datasets/<id>`, statistics, visualization, correlation, report/export. |
| `bi` | BI dashboard, filtered exports, and report-history endpoints. |
| `sql_studio` | `/sql/`, explorer, query execution, run results/exports, saved query endpoints. |
| `reporting` | `/reports/`, builder, history, report detail/view/download/delete. |
| `predictive` | `/predictive/`, forecast, churn, segmentation, model history and detail. |
| `assistant` | `/assistant/`, new conversation, ask, save, clear, history. |
| `smart_insights` | Dashboard, scan workspace, run detail, anomaly detail, alerts, history, compare. |
| `admin` | Admin dashboard, user search/detail/actions, audit and security events. |

For the actual registrations, see `app/__init__.py`; route implementation is in each folder's `routes.py`.

## ORM models and persistence

There are six mapped entities, defined and exported from `app/models/`:

- `User`: unique email and username, password hash, active flag, persisted `user`/`admin` role, and relationships to owned/account activity.
- `Workspace`: owner FK, name/slug, and workspace datasets/activity. Owner/slug is unique.
- `Dataset`: workspace and uploader FKs, display/file metadata, schema/metadata JSON. Original dataset bytes live in private file storage.
- `AnalysisHistory`: dataset and requesting-user FKs plus analysis type/status, parameters/results JSON and timestamps. Assistant threads and BI/query/predictive history are stored as `AnalysisHistory` rows; generated reports are separate `Report` rows linked to an analysis.
- `Report`: analysis-history and creator FKs plus report type/format/storage key metadata. Report bytes live in private storage.
- `ActivityLog`: nullable user/workspace FKs, action/entity/details JSON and timestamp.

The model declarations use InnoDB and `utf8mb4` table options for MySQL. Some FKs use restrictive deletes; activity actor/workspace references use `SET NULL`. Existing-database changes must be applied manually using the SQL under `migrations/`. `init_db.py` creates missing tables only and is not a migration mechanism.

## Service and data-flow conventions

1. Routes require authentication where user data is involved and use ownership helpers (`owned_dataset`, `owned_workspace`, or ownership-scoped history queries).
2. File operations resolve generated storage keys under configured private roots; do not use client filenames as storage paths.
3. Engines accept DataFrames and validate columns/options before calculating. Keep calculations independent of Flask when possible.
4. Persistence services store metadata/history and use the existing ORM models. Avoid adding tables for transient analysis.
5. Templates render user content with Jinja autoescaping; Plotly JSON should be embedded with JSON-safe serialization.
6. Exports that can be opened in spreadsheet software use formula-neutralization helpers.
7. Preserve source data. Cleaning should make a derived dataset version and leave the original file untouched.

### SQL Studio boundary

The app's configured MySQL is used for app metadata, not for SQL Studio user queries. SQL Studio assembles a temporary SQLite in-memory catalog from Pandas frames that were already authorized for the current user. It accepts read-only statements, uses parameter binding, installs a SQLite authorizer, and applies time/result/resource limits. Do not describe it as arbitrary MySQL database browsing.

### AI Assistant boundary

`answer_question()` in `app/assistant/engine.py` does supported natural-language intent handling and returns actual Pandas-calculated answers, facts, context, and optional chart JSON. `analyze_with_provider()` calls this first. When configured, `provider.py` sends bounded question/schema/aggregate context over HTTPS for a short explanation; it does not execute SQL or calculate metrics. Customer-level questions and unsafe-to-redact personal data stay local. Errors use the local result and a friendly retry status.

Provider environment variables: `LLM_PROVIDER` (`openai` or `openai_compatible`), `LLM_API_KEY` or `OPENAI_API_KEY`, `LLM_MODEL`, optional full Chat Completions endpoint `LLM_BASE_URL`, and `LLM_TIMEOUT_SECONDS`. The status endpoint/UI reports configuration readiness without performing an API health request.

## Configuration and data locations

`config/__init__.py` loads the root `.env` (when present) and constructs a `mysql+pymysql` SQLAlchemy URL from `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and `DB_PASSWORD`. It sets upload size limits and defaults runtime storage to `uploads/datasets`, `reports/generated`, and `models/trained`. The `.gitignore` excludes those private runtime directories, `.env`, and local SQLite database files.

Do not print `.env`, check API key values into source control, or pass credentials in command arguments. Use the placeholder-only `.env.example` as a template.

## Running and testing

Development:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
# Configure .env for APP_ENV=development and local MySQL.
python init_db.py
python run.py
```

Tests and static checks:

```powershell
python -m unittest discover -v
python -m compileall -q app config tests run.py
python -m pip check
```

The E2E test builds synthetic sales data and uses temporary storage/SQLite. LLM tests mock the HTTP transport. `python test_db.py` is a separate, explicit live-MySQL connectivity check; it asserts `localhost:3306/intellimarket_db` and requires a non-empty password, so it is not a generic configured-database check or a safe default unit-test command.

Production installs `requirements-prod.txt` and launches Waitress behind HTTPS. Consult the root README for the operator-reviewed migration and deployment steps.

## Current verification limits

- The latest complete automated suite recorded 125 passing tests.
- Browser visual/responsive verification and portfolio screenshots are pending because browser automation was unavailable in the recorded pre-deployment check.
- No live MySQL connection or migration was run, and the current automated suite does not include a MySQL DDL compilation check.
- Provider calls are mocked. A real LLM API connection has not been tested.
- The local assistant only handles supported question patterns; the provider adds an explanation rather than replacing the local analysis engine.
