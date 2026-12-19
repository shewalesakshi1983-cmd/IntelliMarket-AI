# Interview Guide

This guide explains the current IntelliMarket AI codebase from the source and is intended for interview preparation, code review, or onboarding. It separates what is implemented in the source from what has been verified by tests or live infrastructure.

**Status legend**

- **Implemented:** present in the current source and described from code.
- **Test-verified:** covered by the recorded automated suite. The latest full run was `Ran 125 tests ... OK`.
- **Pending / not verified:** no live browser, live MySQL 8 connection, live LLM provider call, or production deployment was performed for this documentation review.

Do not describe a pending item as verified. Do not claim a live screenshot, live database connection, or live provider response that was not actually observed.

## 1. Project at a glance

IntelliMarket AI is a Flask application for user-scoped datasets, data quality, exploratory analysis, business reporting, predictive analytics, SQL analysis over authorized uploaded files, and an AI data analyst. The default application database is MySQL through PyMySQL; automated tests use isolated SQLite and mocked provider transport.

Stack from `requirements.txt` and the templates:

- Python 3.10+ (modern type syntax such as `str | None`)
- Flask 3, Flask-Login, Flask-WTF, Flask-SQLAlchemy/SQLAlchemy 2
- MySQL 8 with PyMySQL in normal deployments
- Pandas/NumPy for data preparation and calculations
- Plotly for charts, loaded from a CDN in pages that render figures
- Bootstrap 5.3.3 from a CDN
- OpenPyXL, `xlrd`, ReportLab, and `defusedxml` for file handling/security
- Waitress for optional production serving via `requirements-prod.txt`

The application has thirteen blueprints: `main`, `auth`, `workspaces`, `data_hub`, `data_quality`, `eda`, `bi`, `sql_studio`, `reporting`, `predictive`, `assistant`, `smart_insights`, and `admin`. `app.create_app()` registers them in `app/__init__.py:98-110`.

`app/modules/` exists only as an empty placeholder package. Active features live in the blueprint folders listed by the Developer Guide.

## 2. Request and application lifecycle

`create_app()` in `app/__init__.py:38` selects `ProductionConfig` only when `APP_ENV=production`; otherwise it uses `Config`. It loads configuration, requires `SECRET_KEY`, runs production fail-closed checks, initializes SQLAlchemy/Flask-Login/CSRF, registers blueprints, registers the `admin-promote-first` CLI, and adds:

- an anonymous admin probe audit in `before_request`
- a `413` handler for oversized requests

Production checks in `app/__init__.py:60-92` require a 32+ character `SECRET_KEY`, non-placeholder `DB_USER`, `DB_PASSWORD`, `DB_HOST`, and `DB_NAME`, debug off, secure session cookies, and CSRF enabled. The configured database URL is built in `config/__init__.py:48-55` from `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, and `DB_PASSWORD` using `mysql+pymysql`.

A normal request flows through Flask, the global CSRF protector, a blueprint route, an ownership check, a service/engine calculation, SQLAlchemy for metadata, and private file storage for dataset/report/model bytes. `app/routes.py:13-41` defines `/`, `/health`, `/dashboard`, and `/db-health`; `/health` is liveness and `/db-health` executes `SELECT 1`.

`run.py:8-14` refuses Flask's development server when `IS_PRODUCTION` is true. `init_db.py:22-52` creates missing tables with `create_all` for the six models and verifies they exist; it is not a migration runner and does not alter existing tables.

## 3. Data model

Six mapped entities are exported from `app/models/__init__.py`. Table names and important constraints:

| Model | Table | Key columns and constraints |
| --- | --- | --- |
| `User` | `users` | `id` PK; `email` String(320) unique/index; `username` String(80) unique/index; `password_hash` String(255); `is_active` Boolean default true/server default `1`; `role` String(16) default `user`/server default `user`; timestamps. Relationships to workspaces, uploaded datasets, analyses, reports, and activity logs. |
| `Workspace` | `workspaces` | `id` PK; `owner_id` FK to `users.id` `ON DELETE RESTRICT`; `name` String(120); `slug` String(140); nullable `description`; unique `(owner_id, slug)`; index `(owner_id, created_at)`; timestamps. |
| `Dataset` | `datasets` | `id` PK; `workspace_id` FK to `workspaces.id` `ON DELETE RESTRICT`; `uploaded_by_id` FK to `users.id` `ON DELETE RESTRICT`; `name` String(160); nullable `description`; `original_filename` String(255); `storage_key` String(1024); `file_format` String(40); nullable BigInteger `file_size_bytes`/`row_count`; nullable JSON `schema_json`/`metadata_json`; timestamps; indexes `(workspace_id, created_at)` and `(uploaded_by_id)`. |
| `AnalysisHistory` | `analysis_histories` | `id` PK; `dataset_id` FK to `datasets.id` `ON DELETE RESTRICT`; `requested_by_id` FK to `users.id` `ON DELETE RESTRICT`; `analysis_type` String(80); `status` String(32) default `pending`/server default `pending`; nullable JSON `parameters_json`/`results_json`; nullable `error_message`; nullable `started_at`/`completed_at`; timestamps; indexes `(dataset_id, created_at)` and `(requested_by_id)`. |
| `Report` | `reports` | `id` PK; `analysis_history_id` FK to `analysis_histories.id` `ON DELETE RESTRICT`; `created_by_id` FK to `users.id` `ON DELETE RESTRICT`; `name` String(160); `report_type` String(60); `file_format` String(20); nullable `storage_key` String(1024); nullable `description`; timestamps; indexes `(analysis_history_id, created_at)` and `(created_by_id)`. |
| `ActivityLog` | `activity_logs` | `id` PK; nullable `user_id` FK to `users.id` `ON DELETE SET NULL`; nullable `workspace_id` FK to `workspaces.id` `ON DELETE SET NULL`; `action` String(100); nullable `entity_type` String(80)/`entity_id` String(64); nullable JSON `details_json`; `created_at` server default current timestamp; indexes `(workspace_id, created_at)` and `(user_id, created_at)`. |

All timestamp-bearing entities except `ActivityLog` use `TimestampMixin` (`app/models/base.py:11-24`): `created_at` and `updated_at` are non-null server defaults, with `onupdate` on `updated_at`. `ActivityLog` has only `created_at`. Tables use InnoDB and `utf8mb4` through `TABLE_OPTIONS`.

Relationships:

- A user owns many workspaces, uploaded datasets, analyses, reports, and activity logs.
- A workspace contains many datasets and has many activity logs.
- A dataset belongs to one workspace and one uploader and is referenced by many analysis histories.
- An analysis history belongs to one dataset and one requester and produces many reports.
- A report belongs to one analysis history and one creator.
- Activity-log user/workspace references are nullable and use `SET NULL`; workspace/dataset/history/report ownership references use `RESTRICT`.

The role column is part of the current `User` model. Existing databases that predate it need the reviewed manual migration `migrations/2026_12_17_add_user_role.sql`, which adds `role VARCHAR(16) NOT NULL DEFAULT 'user'` and removes selected legacy keys from `dataset.cleaned` audit JSON. A fresh schema from the current models already includes the column, so the `ADD COLUMN` migration must not be reapplied there. There is no migration runner; `init_db.py` only creates missing tables.

## 4. Module map

| Module | Source | Responsibility and safety notes |
| --- | --- | --- |
| Auth | `app/auth/` | Registration/login/logout, Flask-Login loader, HMAC-fingerprinted DB-backed login throttling, auth audit events, inactive-user rejection. `app/auth/user_loader.py:13` rejects inactive users. |
| Workspaces | `app/workspaces/` | Owner-scoped CRUD, forms, unique owner/slug, delete. Routes in `app/workspaces/routes.py:59-192`. |
| Data Hub | `app/data_hub/` | Upload validation, private generated keys, preview/download/delete, ownership helpers. `app/data_hub/files.py` enforces 16 MiB request/dataset size, 100,000 rows, 200 columns, Excel ZIP entry/uncompressed limits, and a 32-hex-character storage key pattern. |
| Data Quality | `app/data_quality/` | Profiling, cleaning preview/apply, conversions (`none`, `string`, `integer`, `float`, `datetime`, `boolean`), missing strategies (`drop_rows`, `mean`, `median`, `mode`, `constant`), derived dataset versions, lineage/audit, CSV/XLSX export. Cleaning works on a copy and creates a new dataset row. |
| EDA | `app/eda/` | Overview, statistics, visualization, correlation, HTML/PDF reports/exports. Routes in `app/eda/routes.py:76-120`; only HTML/PDF export. |
| BI | `app/bi/` | Column mapping, filters, calculated KPIs/aggregations, charts, CSV/XLSX filtered export, PDF report/history. Routes in `app/bi/routes.py:120-242`; exports are CSV/XLSX, report generation is PDF. |
| SQL Studio | `app/sql_studio/` | In-memory SQLite catalog from authorized frames, single read-only `SELECT`/`WITH`, bound parameters, authorizer, paging/history/saved queries/exports. |
| Reporting | `app/reporting/` | Report configuration, PDF/XLSX/CSV/HTML generation, saved metadata, ownership-scoped download/view/delete. |
| Predictive | `app/predictive/` | Forecast, churn classification with accuracy/confusion matrix, RFM K-Means segmentation and scoring, saved model JSON artifacts, history. |
| Assistant | `app/assistant/` | Deterministic Pandas intent handling, optional bounded LLM explanation, conversation persistence as `AnalysisHistory`, follow-up context, charts. |
| Smart Insights | `app/smart_insights/` | Business insights, z-score/IQR/isolation-forest/rolling anomaly detection, severity, alert history, comparison, charts. |
| Admin/security/audit | `app/admin/` | Admin-required decorator, one-time first-admin CLI, user status/role actions, dashboard, audit/security views. `app/admin/security.py:16-52`. |

## 5. AI Assistant boundary

`app/assistant/services.py:18-93` always calls `answer_question()` first. The local engine (`app/assistant/engine.py:152-385`) handles supported intents such as missing values, summary, correlation, relationship/scatter, time trend, counts, column comparison, group comparison, ranking, business metrics, and column statistics. It returns a calculated answer, facts, optional Plotly JSON, and follow-up context. Raw SQL is rejected with a clarification.

If a provider is configured, `analyze_with_provider()` sends a bounded request to `app/assistant/provider.py:127-204`:

- The question, schema (up to 80 columns), verified answer/facts, and safe follow-up keys are eligible for transmission.
- Customer/client mentions or a customer dimension keep the exchange local.
- `_redact_provider_text()` removes email, SSN-like, card-number-like, secret-like, and named sensitive-column values; it declines transmission when a sensitive column has too many distinct values.
- The model receives instructions not to recalculate, add facts, infer causes, or invent numbers. The response must be a JSON object with a single `explanation` string of at most 600 characters and no digits.
- The local answer remains authoritative. Provider errors/timeouts return the local result with a retry status.

Provider settings come from environment variables only: `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` or `OPENAI_API_KEY`, `LLM_BASE_URL` (full Chat Completions endpoint), and `LLM_TIMEOUT_SECONDS` (default 15, max 60). `provider_status()` reports configuration readiness without an API call. The key is not returned in status output. HTTP is allowed only for HTTPS or localhost loopback; remote endpoints must use HTTPS.

Conversation persistence uses the existing `AnalysisHistory` table with `analysis_type="ai_data_analyst"` (`app/assistant/services.py:15`, `134-180`). Saving sets a `saved` parameter; history keeps the last 40 messages and context.

## 6. SQL Studio sandbox

`app/sql_studio/engine.py` is an intentional exception to normal MySQL persistence: it builds a temporary in-memory SQLite catalog from already-authorized Pandas frames and executes read-only SQL there.

Actual limits and controls:

- Query length: 10,000 characters; parameters: max 50 primitive values; text parameter values max 2,000 characters.
- Result rows: max 5,000; page size 100; page byte cap 8 MiB; export cap 32 MiB; export reads 5,001 rows to detect truncation.
- Catalog: max 20 tables and 750,000 total cells; SQLite length limit 20 MiB, SQL length just over the query cap, 500 columns.
- Execution timeout: 3 seconds via a SQLite progress handler.
- Exactly one `SELECT` or `WITH` statement is allowed; writes, DDL, `ATTACH`, `DETACH`, PRAGMA, transaction control, and other dangerous actions are denied by a SQLite authorizer. `load_extension`, `readfile`, `writefile`, `fts3_tokenizer`, `randomblob`, `zeroblob`, and `printf` are denied.
- Parameters are named bind parameters from a small JSON object; reserved `_studio_` keys are rejected.
- Results are paged and exported with truncation indicators. Errors are sanitized into friendly messages.

Saved queries are `AnalysisHistory` rows with `analysis_type="sql_saved_query"`; executions use `analysis_type="sql_execution"`. History can re-execute a saved selection and export results. This is not arbitrary MySQL schema browsing.

## 7. Other calculations and safety

- Data Hub: 16 MiB dataset upload cap (17 MiB whole-request cap), 100,000 rows, 200 columns, Excel package limits, content/signature checks, generated `uuid4().hex` storage keys, path resolution confined to the configured root, and deletion via a temporary tombstone name.
- Data quality: cleaning operates on a copy; the original dataset file is not overwritten. A new `Dataset` row and private file are created. Supported conversions and missing strategies are validated before calculation.
- EDA/BI: calculations load and revalidate the stored dataset; BI supports mapping, date/dimension filters, KPIs, charts, CSV/XLSX filtered exports, and PDF report history.
- Reporting: PDF via ReportLab, XLSX via OpenPyXL, CSV via pandas, and self-contained HTML via Jinja. Spreadsheet exports use formula-neutralization helpers where applicable.
- Predictive: forecasting uses a fitted coefficient model; churn produces accuracy and a confusion matrix at a 0.5 threshold; segmentation uses a deterministic K-Means implementation on RFM features and persists model JSON artifacts. Scoring uses saved artifacts and validates feature compatibility.
- Smart Insights: methods are `zscore`, `iqr`, `isolation_forest`, and `rolling`; severities are `critical`, `high`, `medium`, and `low`; alerts are coalesced by key and can be marked read. The engine labels results as statistical anomalies, not confirmed business problems.
- Admin: `admin_required` requires login and `role == "admin"`, audits denials, and protects the last active admin/self actions. The CLI promotes only when no active administrator exists and writes an audit event.
- Audit: `app/services/audit.py` writes restricted metadata. The migration removes legacy source/cleaned dataset names and cleaning options from `dataset.cleaned` audit JSON.

## 8. Verification boundaries

The recorded full run is:

```text
Ran 125 tests in 94.832s
OK
```

Additional checks completed in this review:

- `python -m compileall -q app config tests run.py` passed.
- `python -m pip check` reported no broken requirements.
- The suite uses isolated SQLite databases, temporary storage, synthetic data, and mocked LLM transport. `tests/test_e2e_workflow.py` exercises registration/login/workspace/upload/clean/EDA/BI/SQL/report/forecast/assistant/Smart Insights and checks that the source file remains byte-for-byte unchanged.
- `tests/test_production_config.py` checks fail-closed production configuration and health endpoints without touching configured MySQL.

Not verified in this review:

- Live MySQL 8 connectivity, migrations against a real schema, or MySQL DDL compilation. The current suite does not include a live MySQL or MySQL DDL test.
- Real browser rendering, responsive layout, screenshots, or visual regression.
- A real LLM provider call or live external endpoint.
- Production deployment, TLS proxy behavior, backups, monitoring, or storage permissions.

`python test_db.py` is an explicit MySQL connectivity script. It delegates to `tests/test_database_connection.py`, which asserts the built-in target `localhost:3306/intellimarket_db`, requires a non-empty `DB_PASSWORD`, and is not part of `unittest discover`. Do not present it as evidence of a verified production database.

## 9. Interview question bank

### Fundamentals and architecture

1. **What is IntelliMarket AI, and what is it not?**  
   Implemented: a Flask, user-scoped dataset/BI/ML analyst. Not: a general chat agent, a freeform SQL generator, a scheduled-report system, or a verified production deployment.

2. **Walk through a request from browser to result.**  
   Flask app factory and CSRF -> route -> ownership/session checks -> service/engine -> SQLAlchemy metadata and private file storage -> rendered page or download. SQL Studio is the exception: it builds an in-memory SQLite catalog from authorized frames.

3. **Why use an application factory?**  
   `app/__init__.py:38` creates configurable app instances, which supports isolated test configs, production selection, extension initialization, blueprint registration, and CLI registration.

4. **What are the six models, and what are their table names?**  
   `User`/`users`, `Workspace`/`workspaces`, `Dataset`/`datasets`, `AnalysisHistory`/`analysis_histories`, `Report`/`reports`, `ActivityLog`/`activity_logs`.

5. **Which deletes are restricted, and which are nullable/SET NULL?**  
   Workspace owner, dataset workspace/uploader, analysis dataset/requester, report analysis/creator use `RESTRICT`. Activity-log user/workspace are nullable with `SET NULL`.

6. **How does a fresh database differ from an existing one?**  
   `init_db.py` creates missing tables only. Fresh schemas include `role`. Existing databases predating the role column need the reviewed manual migration; do not rerun the `ADD COLUMN` part.

### Auth, workspaces, and data hub

7. **How are users and sessions protected?**  
   Flask-Login, password hashes, server-side role checks, CSRF protection, secure/HttpOnly/SameSite cookie settings, inactive-user rejection, and DB-backed login throttling with fingerprinted audit metadata.

8. **How is workspace/dataset ownership enforced?**  
   Routes use ownership helpers and scoped queries. A foreign workspace/dataset should not be accessible; test coverage includes ownership and mutation protection.

9. **What upload limits and storage rules apply?**  
   16 MiB, 100,000 rows, 200 columns, Excel ZIP/uncompressed caps, extension/signature validation, 32-hex storage keys, private root confinement, and preview limited to 20 rows.

10. **Why are generated storage keys used instead of client filenames?**  
    To avoid path traversal/unsafe names and to keep private artifact references stable. Original display names remain metadata only.

### Data quality, EDA, and BI

11. **How does cleaning preserve the source?**  
    It calculates on a copy, validates options, writes a new derived dataset row/private file, and leaves the original file untouched. The E2E test compares source bytes before and after.

12. **What cleaning options are supported?**  
    Conversions: none/string/integer/float/datetime/boolean. Missing strategies: drop rows, mean, median, mode, constant (constant requires a fill value). Numeric mean/median require numeric columns.

13. **How do EDA and BI differ?**  
    EDA provides overview/statistics/visualization/correlation/HTML-PDF reports. BI adds dataset mapping, filters, calculated KPIs/aggregations, charts, CSV/XLSX filtered exports, and PDF report history.

14. **How are calculated values kept honest?**  
    Engines load and revalidate the selected stored dataset and calculate from the DataFrame. The E2E workflow checks dashboard/calculation behavior with synthetic data.

### SQL Studio

15. **Why does SQL Studio use SQLite instead of MySQL?**  
    It operates on temporary in-memory catalogs built from already-authorized uploaded frames, avoiding arbitrary application-schema access and providing a contained read-only sandbox.

16. **What is rejected in SQL Studio?**  
    Anything other than a single `SELECT`/`WITH`; writes/DDL/transaction/pragma/attach/detach actions; dangerous functions; reserved parameters; multiple statements; oversized queries/catalogs/results/exports; and queries exceeding the 3-second deadline.

17. **How are results paged and truncated?**  
    100-row pages, 5,000-row cap, 8 MiB page cap, 32 MiB export cap, and truncation flags when the cap is exceeded.

### AI Assistant and LLM

18. **Does the LLM calculate the answer?**  
    No. The deterministic Pandas engine calculates first; the model can only return a short explanation of the verified local result, with no digits allowed in that explanation.

19. **What data can reach the provider?**  
    Bounded question, up to 80 schema columns, verified answer/facts, and safe follow-up keys. Customer-level queries stay local. Sensitive personal values are redacted, and high-cardinality sensitive fields cause a local fallback.

20. **How are provider errors handled?**  
    The local answer remains visible with a retry/fallback message. Transport details are not exposed. `provider_status()` does not perform a network health request.

21. **What environment variables configure the provider?**  
    `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`/`OPENAI_API_KEY`, `LLM_BASE_URL`, and `LLM_TIMEOUT_SECONDS` (15 default, 60 max). Remote endpoints must be HTTPS; loopback HTTP is allowed.

### Predictive and Smart Insights

22. **What models/calculations are implemented?**  
    Forecast coefficients, churn classification with accuracy/confusion matrix, deterministic K-Means RFM segmentation/scoring, and z-score/IQR/isolation-forest/rolling anomaly detection with severity and alerts.

23. **Are model outputs guarantees?**  
    No. Forecasts, churn probabilities, segments, and statistical anomalies are outputs to validate against domain/operational context. The UI/engine labels them as model/statistical results, not confirmed business facts.

24. **How are saved models scoped?**  
    Model artifacts are persisted per owned analysis/history and loaded through owned paths; scoring validates feature compatibility and handles missing/incomplete artifacts.

### Admin, security, and testing

25. **How is the first administrator bootstrapped?**  
    Only through the `admin-promote-first` CLI, which refuses when an active administrator exists and writes an audit event. Registration cannot set the admin role.

26. **What does the test suite prove?**  
    125 tests pass across unit, route, production-config, provider-mock, model, and synthetic E2E coverage using isolated SQLite and temporary storage. It proves source behavior under those conditions, not live MySQL/browser/LLM/production behavior.

27. **What does the test suite not prove?**  
    Live MySQL connectivity/migrations, real browser rendering/responsiveness, real LLM connectivity, production deployment, backups, monitoring, or performance under production load.

28. **Why do tests use SQLite?**  
    Isolated, fast, temporary databases avoid requiring a live MySQL service and make ownership/route/E2E behavior reproducible. This is why MySQL-specific behavior remains a separate verification gap.

29. **What would you check before calling this production-ready?**  
    A reviewed migration/back-up plan, staging MySQL smoke tests, real browser/responsive/accessibility checks, a real provider contract test if the LLM is enabled, TLS/proxy/session-cookie validation, storage permissions/backup/restore, monitoring/alerting, and load/failure testing.

30. **How would you add a feature without weakening boundaries?**  
    Put calculations in an engine/service that accepts a DataFrame and validated options, persist only necessary metadata through existing models, enforce ownership in the route, derive rather than mutate source data, add a focused test with isolated SQLite, and update verification status rather than claiming live/infra coverage.

## 10. Suggested demo and code-reading path

1. Start with `app/__init__.py:38` and `config/__init__.py:13` to explain configuration and production fail-closed behavior.
2. Read `app/models/` for the six entities, constraints, and relationships.
3. Follow one upload: `data_hub` validation/storage -> data quality profile/clean -> derived dataset.
4. Follow one analysis: EDA/BI calculation -> `AnalysisHistory` -> optional PDF report.
5. Open `sql_studio/engine.py` for the read-only sandbox and limits.
6. Open `assistant/engine.py`, then `assistant/services.py`, then `assistant/provider.py` to explain the local-first/LLM-explains boundary.
7. Open `admin/security.py` for authorization/CLI and `services/audit.py` for restricted audit metadata.
8. Finish with `tests/test_e2e_workflow.py` and `tests/test_production_config.py` to separate behavior verification from infrastructure gaps.