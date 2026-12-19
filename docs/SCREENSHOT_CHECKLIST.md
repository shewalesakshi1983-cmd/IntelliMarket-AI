# Screenshot Checklist

This checklist documents what to capture for a real, local or staging run. **No screenshots are included in this repository, and none should be invented.** A screenshot is evidence only after it comes from an actual browser session with known test data.

Use a dedicated test account and a workspace containing synthetic or non-sensitive data. Do not capture real customer, employee, or financial records. Do not capture `.env`, API keys, session cookies, database credentials, or connection strings.

## Capture setup

- Use current Chromium, Edge, or Firefox with network enabled. Bootstrap 5.3.3 and Plotly 2.35.2 load from CDNs, so offline captures may show missing assets.
- Capture at 1440px wide for desktop and 390px wide for a mobile check on key pages. Use 100% zoom unless a responsive test specifically requires another setting.
- Use a consistent test dataset with known columns: a date column, a numeric revenue/measure column, a categorical dimension such as product or category, and a customer identifier if testing customer-level behavior.
- Seed at least one workspace, one source dataset, one cleaned derived dataset, one report, one predictive run, one Smart Insights run, one saved SQL query, one assistant conversation, and one admin account where relevant.
- Wait for Plotly charts to finish rendering before capturing. Capture the visible page and, where useful, a full-page capture.
- Record the route, account role, dataset fixture, browser/viewport, capture date, and whether charts rendered next to each image.
- If images are added to the repository, place them under a deliberate folder such as `docs/screenshots/` and reference them from the relevant page. Confirm that any folder and files are appropriate to commit; this checklist does not add or commit images.

## Core and account screens

| Screen | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| Public home | `GET /` | Hero, navigation, primary call to action, footer or status notes | Logged-out state; no authenticated-only links; responsive header |
| Registration | `GET /auth/register` | Form fields, validation errors, successful redirect or login state | Password is not displayed; CSRF token present in form markup; no role escalation by posting `role=admin` |
| Login | `GET /auth/login` | Form, invalid-credentials message, rate-limited message when triggered | Active/inactive account behavior; no password or credential leakage |
| Dashboard | `GET /dashboard` | Workspace/analysis/report summary, navigation, role-dependent admin link | Requires login; admin link only for persisted admin role |
| Logout | `POST /auth/logout` | Redirect to login or public home; no authenticated data | CSRF-protected mutation; no GET logout link reliance |

## Workspaces

| Screen | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| Workspace list | `GET /workspaces/` | Workspace cards/list, create action, ownership scope | Only the current user's workspaces; empty state |
| Create workspace | `GET /workspaces/new` and submit | Form, validation errors, success redirect | Required name/slug behavior; owner set server-side |
| Workspace detail | `GET /workspaces/<id>` | Workspace metadata, contained datasets, available actions | Owner-only access; foreign workspace returns not found/forbidden |
| Edit workspace | `GET /workspaces/<id>/edit` | Prefilled form, validation errors, success | Owner-only access; unchanged values remain sensible |
| Delete workspace | `GET /workspaces/<id>/delete` | Confirmation page, cancel path | Destructive action is explicit; capture only before confirming deletion |

## Data Hub and data quality

| Screen | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| Dataset list | `GET /workspaces/<id>/datasets` | Upload form, dataset rows, format/size/row metadata, download/delete actions | Ownership and workspace scope; invalid extension/size errors; generated storage names are not exposed as client filenames |
| Dataset preview | `GET /datasets/<id>/preview` | First-20-rows preview, column/schema context, owner/workspace context | Bounded preview; no raw path leakage; foreign dataset access denied |
| Data quality index | `GET /data-quality` | Dataset selection and profiling entry point | Only owned/accessible datasets |
| Profile and clean | `GET /datasets/<id>/quality` | Profile results, column selection, missing-value strategy, conversion type, preview | Supported conversion/missing options; preview is tied to the owned source |
| Apply cleaning | `POST /datasets/<id>/quality/apply` | Derived dataset result/redirect, confirmation that source is preserved | New derived dataset row/private file; original bytes unchanged; audit entry |
| Derived dataset | Open the new dataset from the list or detail | Derived rows, lineage/audit context, original-versus-derived distinction | Source remains available; derived version is clearly identified |
| Data quality export | `GET /datasets/<id>/quality/export/csv` or `/xlsx` | Download behavior, or a page/flash if the download is intercepted | CSV/Excel only; formula-neutralized spreadsheet output where applicable; oversized export handled |

## EDA and Business Intelligence

| Screen | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| EDA index | `GET /eda/` | Accessible dataset list and entry points | Ownership scope; empty state |
| EDA overview | `GET /eda/datasets/<id>` | Row/column counts, types, missing/duplicate summary, report/export links | Values calculated from the selected dataset, not hardcoded |
| EDA statistics | `GET /eda/datasets/<id>/statistics` | Summary statistics table | Count/mean/median/min/max/mode behavior; missing handling |
| EDA visualization | `GET /eda/datasets/<id>/visualization?chart=...` | Render Plotly chart with axes/legend | Chart renders with network enabled; invalid chart selection handled |
| EDA correlation | `GET /eda/datasets/<id>/correlation` | Correlation findings/heatmap | At least two numeric columns; clear no-pair state |
| EDA report | `GET /eda/datasets/<id>/report` and `/export/html` or `/export/pdf` | Report view/links, or downloaded HTML/PDF | HTML/PDF only; report reflects selected dataset |
| BI dashboard | `GET /bi/?workspace_id=...&dataset_id=...` | KPIs, filters, dimension/metric mapping, charts, insights | Calculated KPIs from data; invalid mapping/filter state; mobile layout |
| BI filtered export | `GET /bi/export/csv` or `/xlsx` | Download behavior | Only CSV/XLSX; filtered result matches dashboard |
| BI report PDF | `POST /bi/datasets/<id>/report` | PDF download or regeneration flow | PDF reflects saved filters/results; history entry |
| BI history | `GET /bi/history` | Prior BI report records and PDF regeneration | Ownership scope; filter/history behavior |
| BI history PDF | `GET /bi/history/<id>/pdf` | Downloaded/regenerated PDF | Correct report/dataset; ownership enforced |

## SQL Analytics Studio

| Screen | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| SQL workspace | `GET /sql/` | Workspace/dataset selection, saved queries, history, limits explanation | Only authorized datasets; read-only guidance |
| Dataset explorer | `GET /sql/explorer/<workspace_id>/<dataset_id>` | Table/schema/column preview | Bounded catalog built from authorized frames |
| Execute query | `POST /sql/execute` | Result grid, row count, paging, duration, truncation notice | Single `SELECT`/`WITH`; bound parameters; 5,000-row cap; 100-row pages; 3-second timeout; write attempt denied |
| Query error | Submit a write, invalid SQL, or unsupported function | Friendly error and no raw internals | Read-only authorizer denies writes/dangerous functions; error is actionable |
| Run detail | `GET /sql/runs/<id>` | Prior run results, saved selection, rerun/export actions | Ownership scope; re-execution uses current data |
| Run export | `GET /sql/runs/<id>/export/<format>` | Download behavior and truncation notice | Export cap and byte truncation handled; CSV/XLSX behavior as implemented |
| Saved query | `GET /sql/saved/<id>` | Saved SQL, name/description, favorite state, edit/delete actions | Ownership scope; favorite toggle; edit validation |

## Reporting and exports

| Screen | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| Reporting dashboard | `GET /reports/` | Dataset choices, reusable templates, scheduler status note | No claim that scheduled reports exist |
| Report builder | `GET /reports/builder` and submit | Configuration, preview, format choice, generated report | PDF/XLSX/CSV/HTML support; preview/generation behavior |
| Report history | `GET /reports/history` | Report records, type/format filters, download/view/delete actions | Ownership scope; empty/filter states |
| Report detail | `GET /reports/<id>` | Metadata, analysis linkage, download/view actions | Ownership scope; HTML view only when an HTML artifact exists |
| Report download | `GET /reports/<id>/download` | Downloaded artifact or response behavior | Correct format/mimetype; missing artifact handled |

## Predictive Analytics

| Screen | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| Predictive dashboard | `GET /predictive/` | Forecast/churn/segmentation entry points, history, model state | Ownership scope; clear unsupported-data states |
| Forecast | `GET/POST /predictive/forecast` | Form, forecast chart, history row, validation errors | Horizon/date/target validation; model output labeled as forecast, not observed fact |
| Churn | `GET/POST /predictive/churn` | Form, evaluation metrics/confusion matrix, scoring chart, history | Train/score distinction; threshold behavior; no guarantee language |
| Segmentation | `GET/POST /predictive/segmentation` | RFM profiles, cluster chart, assignments, history | Cluster count/feature validation; segment labels are model output |
| Predictive history | `GET /predictive/history` | Prior run records and model artifacts | Ownership scope; rerun/detail links |
| Saved model detail | `GET /predictive/models/<id>` | Model metadata, training/selection context, scoring actions | Ownership scope; artifact availability; stale/missing model handling |
| Saved model scoring | `POST /predictive/models/<id>` | Scoring result, probability/segment chart, table | Saved model applied to selected data; no retraining unless the route says so |

## AI Data Analyst

| Screen | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| Assistant chat | `GET /assistant/` | Provider/local badge, conversation, question form, answer, chart, follow-up controls | Local calculation remains authoritative; customer-level queries stay local; provider errors keep the local answer |
| Ask / follow-up | `POST /assistant/<id>/ask` | Answer with calculated fact, chart, mode/provider message, clarification when needed | No SQL execution from chat; bounded question/schema/aggregate context only; no raw rows/charts sent |
| Save conversation | `POST /assistant/<id>/save` | Saved confirmation and history entry | Saved status persists; ownership enforced |
| Clear conversation | `POST /assistant/<id>/clear` | Confirmation/result and emptied conversation | Destructive action is explicit; ownership enforced |
| Assistant history | `GET /assistant/history` | Conversation list, open/save/clear actions | Only the current user's conversations |

## Smart Insights

| Screen / action | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| Insights dashboard | `GET /smart-insights/` | Method selection, run/alerts summary, navigation | Ownership scope; supported methods only |
| Run scan | `GET/POST /smart-insights/workspace` | Parameters, anomaly/insight results, severity distribution, charts, alerts | z-score/IQR/isolation-forest/rolling limits; duplicate alert handling; statistical caveat |
| Run detail | `GET /smart-insights/runs/<id>` | Run metadata, anomalies, charts, alert entries | Ownership scope; anomaly index bounds |
| Anomaly detail | `GET /smart-insights/runs/<id>/anomalies/<index>` | Single anomaly, observed/baseline, method, severity, interpretation | Out-of-range index handled; no confirmation of business cause |
| Alerts | `GET/POST /smart-insights/alerts` | Alert list, severity/date filters, mark-read action | Duplicate alerts coalesced; read state persists; ownership scope |
| Compare | `GET /smart-insights/compare` | Comparison view/results | Same run/ownership rules; clear empty state |
| History | `GET /smart-insights/history` | Prior runs and detail links | Ownership scope |

## Admin, security, and health

| Screen / action | Route / action | What to capture | Checks |
| --- | --- | --- | --- |
| Admin dashboard | `GET /admin/` | Counts, user/action summaries, navigation | Admin-only; regular user gets 403/redirect, not data |
| User search/list | `GET /admin/users` | Search results, user rows, status/role actions | Admin-only; protected self/last-active-admin rules; no password hashes |
| User detail | `GET /admin/users/<id>` | Account details, status/role controls, audit context | Admin-only; self/last-admin protections; no secrets |
| Audit view | `GET /admin/audit` | Audit events and metadata | Restricted audit fields only; no raw credentials or unnecessary personal data |
| Security events | `GET /admin/security` | Security events such as denied admin access/login throttling | Event details are useful without secrets; ownership/admin rules |
| Health checks | `GET /health`, `GET /db-health` | JSON status responses | Liveness versus database connectivity; no connection details returned |

## Capture rules and redaction

- Do not capture real production data, production credentials, API keys, session cookies, or database connection strings.
- If a screen accidentally shows personal data, stop and retake with synthetic data rather than publishing the image.
- Do not claim a screenshot proves mobile responsiveness, performance, accessibility, or live MySQL/LLM behavior unless the capture and environment actually demonstrate it.
- Label each image with its route, account role, fixture, viewport, and date. Prefer captions that state what is visible rather than unverified outcomes.
- Keep images out of the repository unless the project explicitly decides to publish them. If committed, use synthetic fixtures and review the images for hidden metadata or visible identifiers.