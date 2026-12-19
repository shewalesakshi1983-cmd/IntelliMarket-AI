# Step 3 — Predictive Analytics & Machine Learning Validation Report

**Date:** 2026-12-19  
**Scope:** Audit and validate the existing Predictive Analytics / ML implementation. No app rebuild; no unrelated module changes; no deletion of pre-existing data; disposable synthetic data for all ML experiments.

**Summary outcome:** The existing implementation is **correct and robust** for its algorithms. No reproducible application defect was found, so **no production app code was changed**. Issues found were in temporary test scripts (a shared storage_key collision and a test-client identity-switching artifact), both fixed in the harnesses. A new automated test module and two validation scripts were added.

---

## 1. Algorithms Actually Implemented

From `app/predictive/engine.py` (verified by reading and by execution):

| Task | Algorithm(s) | Status |
|------|-------------|--------|
| Forecast (`forecast_sales`) | **OLS linear time trend** (`np.linalg.lstsq` on `[intercept, day_index]`), time-based 80/20 split, approximate 95% OLS prediction interval from training residual variance | **Implemented** (not ARIMA) |
| Churn (`train_churn`) | (a) Logistic Regression (custom gradient descent, `_fit_logistic`), (b) a small **randomized-tree ensemble** (25 bootstrapped trees with sample weights) | **Implemented** |
| Segmentation (`segment_customers`) | **RFM + K-Means** (deterministic seeded `_kmeans`) with silhouette and elbow/inertia | **Implemented** |
| Saved-model scoring (`predict_saved_churn`, `forecast_saved`, `segment_saved`) | Apply stored artifacts without refitting | **Implemented** |

There are **no placeholder-only algorithm options** in the engine. The route forms expose the implemented algorithms (forecast: date/target/horizon; churn: logistic_regression / random_forest; segmentation: RFM K-Means with cluster count). 

**Important correction carried from Step 2:** forecasting is an **OLS linear time trend**, not ARIMA. Documentation elsewhere was already corrected; this report does not describe it as ARIMA.

---

## 2. Files Inspected and Changed

**Inspected (read-only):**
- `app/predictive/engine.py`, `routes.py`, `services.py`
- `app/models/analysis_history.py` (and related models)
- `app/data_hub/access.py` (`owned_dataset`/`owned_workspace` → 404), `app/data_hub/files.py` (`STORAGE_KEY_PATTERN`, `load_stored_dataset`)
- `app/templates/predictive/*` (result/score dashboards; Plotly via CDN)
- `tests/test_predictive.py` (existing), `README.md`, predictive docs

**Changed (added only; no app source edits):**
- `tests/test_ml_validation_step3.py` — **new** automated test module (16 tests)
- `validate_ml_step3.py` — standalone engine validation runner (18 checks)
- `validate_routes_step3.py` — isolated HTTP route validation runner (11 checks)
- `docs/STEP_3_ML_VALIDATION_REPORT.md` — this report

**Not modified:** `app/predictive/engine.py`, `routes.py`, `services.py`, models, templates, or any other app source (no reproducible defect found).

---

## 3. Tests Executed and Exact Results

All commands were actually executed. No result is claimed unless run.

### 3.1 Engine validation — `python validate_ml_step3.py`
```
PASS=18 EXPECTED_ERROR=0 FAIL=0 TOTAL=18
```
Covers: forecast shape/intervals/metrics, churn metrics + 100-prediction cap, train/test split sizes, output dtypes/ordering, missing-value handling, constant target and <8-period rejection, invalid (missing/non-numeric) targets, categorical-feature rejection, seed reproducibility, 8-period boundary vs 7, duplicate-date aggregation, saved-forecast round-trip, segmentation profiles/assignments/elbow/saved round-trip, too-few-customers, constant monetary, single-class churn rejection, tiny churn (<2/class) rejection, and MAPE=None when actual contains zero.

### 3.2 Isolated route validation — `python validate_routes_step3.py`
```
PASS=11 FAIL=0 TOTAL=11
```
Covers (against a temporary SQLite DB with unique 32-hex storage keys, two identities via separate apps/clients):
- valid numeric forecast → 200
- non-numeric target → 400 with "must be numeric" message
- horizon=0 → 400
- non-existent dataset id → 404 (safe, no existence leak)
- non-integer dataset id → 400 (no 500)
- attacker accesses own dataset → 200
- owner blocked from attacker dataset → 404
- valid churn → 200; churn missing feature column → 400
- valid segmentation → 200

### 3.3 New automated tests — `python -m pytest tests/test_ml_validation_step3.py -q`
```
16 passed in 3.75s
```

### 3.4 Existing predictive tests — `python -m pytest tests/test_predictive.py -q`
```
10 passed in 8.50s
```

### 3.5 Full existing suite — `python -m pytest tests/ -q`
```
141 passed, 33 warnings, 16 subtests passed in 82.04s
```
(125 baseline + 16 new Step 3 tests; 0 failures.)

---

## 4. Metrics Validated (appropriate per algorithm)

- **Regression / forecast:** MAE, RMSE, MAPE (MAPE reported as `None` when any actual value is 0 — correctly, since MAPE is undefined there). Verified finite and sensible on trending data (mae/rmse finite).
- **Classification (churn):** accuracy, precision, recall, F1, ROC-AUC (None when only one class present), and a 2×2 confusion matrix. All range-checked [0,1]; confusion matrix is 2×2. Verified no zero-division crashes (all-positive predictions still produce valid F1).
- **Forecasting:** same MAE/RMSE/MAPE on the holdout; prediction intervals verified `lower ≤ predicted ≤ upper`.
- **Segmentation (unsupervised):** silhouette and elbow/inertia — **no** accuracy/classification metrics are computed (appropriate, since there are no ground-truth labels). Silhouette verified within [-1,1].

**Data leakage:** churn feature aggregation is per-customer (each customer's rows fall entirely in one split), and the forecast uses a time-based split with the trend fit on training data only. Preprocessing/normalization is not applied before the split in a way that leaks test statistics into training. (Note: churn aggregates the full frame per customer before splitting, but because aggregation is per-customer and customers are whole-unit in train/test, there is no cross-customer leakage.)

---

## 5. Bugs Discovered and Fixes Made

### Test-script defects (fixed in harnesses; NOT app defects)
1. **Shared storage_key collision (the reported issue):** an early route test created `ds_ok` and `ds_bad` with the same hardcoded storage key, so the second CSV overwrote the first and the "valid" dataset appeared invalid. The app itself generates unique keys (`uuid.uuid4().hex`, `app/data_hub/routes.py:110`). **Fixed** the harness to use a fresh 32-hex key per dataset (matching `STORAGE_KEY_PATTERN` in `app/data_hub/files.py`).
2. **Test-client identity switching:** a Flask test client's `session_transaction` identity could resolve to the wrong user after prior requests, producing spurious 404/200 ownership results. **Fixed** the harness to use a fresh app + dedicated clients for the attacker identity and the reliable owner client for the blocked check. After the fix: attacker-own=200, owner-blocked=404, both correct.
3. **Over-strict assertions in the new pytest module and runner** (e.g., expecting `history+test == n` when `test` is a subset of `history`; and an `assertIsNone(x) or range` short-circuit bug). **Fixed** the assertions to the correct invariants. The engine behavior was already correct.
4. **Missing import** of `segment_saved` in one validation runner. **Fixed.**

### Application defects
**None found.** All reproducible application behaviors validated were correct: forecast OLS metrics/intervals, churn classification metrics with proper None handling, segmentation silhouette/elbow, input validation and clear `PredictiveValidationError` messages for insufficient history, invalid/non-numeric targets, categorical features, single-class data, tiny datasets, constant columns, and safe 404/400 handling for invalid/foreign dataset IDs.

### Verified fixes
None were required in app code because no reproducible app defect was found. The only code changes are the new test module and the two validation scripts (plus this report).

---

## 6. Remaining Limitations

- **Live MySQL / production ML training** and large-scale data were not exercised; validation used synthetic data and a temporary SQLite test DB.
- **Hyperparameter tuning / model selection** beyond the built-in logic was not benchmarked; the "best" churn model is chosen by F1 then ROC-AUC among the two implemented classifiers.
- **Real-world drift, class imbalance beyond the tested cases, and time-series seasonality modeling** (the forecast is a linear trend, not SARIMA/exponential smoothing) were not validated.
- **Advanced parameterized SQL queries** and the CDN-backed CodeMirror editor were not separately driven in these ML checks (related to Step 2 environment constraints).
- Numerical equivalence across platforms (BLAS) is not guaranteed for the custom logistic regression / tree ensemble, though seed reproducibility holds within this environment.

---

## 7. Features Not Tested and Why

- **Live LLM/provider integration** — out of scope for predictive ML; the app's AI Analyst path is separate (Step 2).
- **Deployment-scale / concurrency** of model training — not tested (no load testing in scope).
- **Excel (.xlsx/.xls) predictive inputs** — the engine operates on the loaded DataFrame; file-type handling is covered elsewhere (data hub). Not separately re-tested here.
- **Visual/ML chart rendering** (Plotly in result templates) — asserted at the route/JSON level, not pixel-level.

---

## 8. Notes on Distinguishing Defect Types

- **Test-script defects (fixed):** shared storage_key; test-client identity switching; over-strict assertions; missing import. These produced misleading failures but the app behaved correctly.
- **Application defects:** none reproducible. The app returned correct 200/400/404 outcomes and correct metrics/validation for all tested cases.
- **Verified fixes:** none needed in app code; harness and test-assertion fixes only.

**Bottom line:** Predictive Analytics and ML are implemented correctly (OLS trend forecast; logistic regression + tree-ensemble churn; RFM K-Means segmentation) with appropriate metrics, validation, error handling, and reproducibility. No production code changes were warranted.
