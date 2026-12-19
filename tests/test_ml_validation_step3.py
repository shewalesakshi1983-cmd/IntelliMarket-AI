"""Step 3 ML validation tests (synthetic data only).

These exercise the predictive engine with disposable synthetic datasets and assert
real behaviors: forecast metric/interval correctness, classification metric fields and
ranges, train/test split sizes, missing-value handling, constant/small inputs, invalid
targets, categorical-feature rejection, seed reproducibility, and segmentation edge cases.
No pre-existing data is touched.
"""
import unittest

import numpy as np
import pandas as pd

from app.predictive.engine import (
    PredictiveValidationError, forecast_sales, train_churn, prepare_churn_features,
    segment_customers, forecast_saved, _metrics,
)


class ForecastValidationTests(unittest.TestCase):
    def _frame(self, n=60, kind="trend"):
        dates = pd.date_range("2026-01-01", periods=n)
        if kind == "trend":
            values = 100 + np.arange(n) * 5
        elif kind == "seasonal":
            t = np.arange(n)
            values = 100 + 20 * np.sin(2 * np.pi * t / 12) + t
        else:
            values = np.full(n, 7.0)
        return pd.DataFrame({"date": dates, "sales": values.astype(float)})

    def test_forecast_shape_and_intervals(self):
        r = forecast_sales(self._frame(), "date", "sales", 10)
        self.assertEqual(len(r["forecast"]), 10)
        # history is the full reindexed series; test is a holdout subset of it
        self.assertEqual(len(r["history"]), 60)
        self.assertEqual(len(r["test"]), 12)
        self.assertLessEqual(len(r["test"]), len(r["history"]))
        for row in r["forecast"]:
            self.assertLessEqual(row["lower"], row["predicted"])
            self.assertLessEqual(row["predicted"], row["upper"])
        self.assertIn("mae", r["metrics"])
        self.assertIn("rmse", r["metrics"])
        self.assertIsNotNone(r["metrics"]["mae"])

    def test_forecast_rejects_insufficient_history(self):
        short = pd.DataFrame({"date": pd.date_range("2026-01-01", periods=7), "v": range(7)})
        with self.assertRaises(PredictiveValidationError):
            forecast_sales(short, "date", "v", 3)

    def test_forecast_rejects_non_numeric_target(self):
        frame = pd.DataFrame({"date": pd.date_range("2026-01-01", periods=20), "v": ["a"] * 20})
        with self.assertRaises(PredictiveValidationError):
            forecast_sales(frame, "date", "v", 3)

    def test_forecast_rejects_missing_column(self):
        frame = self._frame(20)
        with self.assertRaises(PredictiveValidationError):
            forecast_sales(frame, "date", "does_not_exist", 3)

    def test_forecast_mape_none_when_zero_actual(self):
        metrics = _metrics(np.array([0.0, 10.0, 20.0]), np.array([1.0, 11.0, 19.0]))
        self.assertIsNone(metrics["mape_percent"])
        self.assertGreater(metrics["mae"], 0)

    def test_forecast_missing_values_dropped(self):
        frame = self._frame(30)
        frame.loc[5, "sales"] = np.nan
        frame.loc[10, "sales"] = np.nan
        r = forecast_sales(frame, "date", "sales", 5)
        self.assertEqual(len(r["forecast"]), 5)
        # history reindexed to full daily range (NaNs dropped before aggregation)
        self.assertEqual(len(r["history"]), 30)

    def test_forecast_constant_target_ok(self):
        r = forecast_sales(self._frame(20, kind="constant"), "date", "sales", 3)
        self.assertEqual(len(r["forecast"]), 3)

    def test_saved_forecast_roundtrip(self):
        r = forecast_sales(self._frame(40), "date", "sales", 7)
        artifact = {
            "algorithm": r["algorithm"],
            "parameters": {"horizon": 7},
            "model": {
                "coefficients": r["coefficients"],
                "sigma": r["sigma"],
                "forecast_origin": r["history"][-1]["date"],
                "history_length": len(r["history"]),
                "training_observations": r["training_rows"],
            },
        }
        r2 = forecast_saved(artifact, 5)
        self.assertEqual(len(r2["forecast"]), 5)
        self.assertEqual(r2["algorithm"], r["algorithm"])


class ChurnValidationTests(unittest.TestCase):
    def _frame(self, n=120):
        return pd.DataFrame({
            "customer": [f"c{i}" for i in range(n)],
            "churn": [i % 3 == 0 for i in range(n)],
            "spend": [float(i % 50) for i in range(n)],
            "visits": [float(i % 7) for i in range(n)],
        })

    def test_churn_metrics_fields_and_ranges(self):
        r = train_churn(self._frame(), "customer", "churn", ["spend", "visits"], seed=42)
        self.assertEqual(set(r["models"]), {"logistic_regression", "random_forest"})
        for alg, model in r["models"].items():
            met = model["metrics"]
            for key in ("accuracy", "precision", "recall", "f1", "roc_auc", "confusion_matrix"):
                self.assertIn(key, met, (alg, key))
            self.assertEqual(len(met["confusion_matrix"]), 2)
            for key in ("accuracy", "precision", "recall", "f1"):
                self.assertGreaterEqual(met[key], 0.0)
                self.assertLessEqual(met[key], 1.0)
            if met["roc_auc"] is not None:
                self.assertGreaterEqual(met["roc_auc"], 0.0)
                self.assertLessEqual(met["roc_auc"], 1.0)
        self.assertLessEqual(len(r["customer_predictions"]), 100)

    def test_churn_rejects_single_class(self):
        frame = pd.DataFrame({"customer": [f"c{i}" for i in range(40)],
                             "churn": [0] * 40, "x": [float(i) for i in range(40)]})
        with self.assertRaises(PredictiveValidationError):
            train_churn(frame, "customer", "churn", ["x"])

    def test_churn_rejects_too_few_customers(self):
        frame = pd.DataFrame({"customer": [f"c{i}" for i in range(8)],
                             "churn": [0, 0, 0, 0, 0, 0, 0, 1], "x": [float(i) for i in range(8)]})
        with self.assertRaises(PredictiveValidationError):
            train_churn(frame, "customer", "churn", ["x"])

    def test_churn_rejects_categorical_feature(self):
        frame = pd.DataFrame({
            "customer": [f"c{i}" for i in range(60)],
            "churn": [i % 2 for i in range(60)],
            "spend": [float(i) for i in range(60)],
            "region": ["North" if i % 2 else "South" for i in range(60)],
        })
        with self.assertRaises(PredictiveValidationError):
            prepare_churn_features(frame, "customer", "churn", ["spend", "region"])
        # default uses numeric features only
        x, y, ids = prepare_churn_features(frame, "customer", "churn")
        self.assertIn("spend__mean", list(x.columns))
        self.assertNotIn("region__mean", list(x.columns))

    def test_churn_reproducible_with_seed(self):
        frame = self._frame(120)
        r1 = train_churn(frame, "customer", "churn", ["spend", "visits"], seed=7)
        r2 = train_churn(frame, "customer", "churn", ["spend", "visits"], seed=7)
        self.assertEqual(r1["algorithm"], r2["algorithm"])
        self.assertEqual(r1["models"]["logistic_regression"]["metrics"],
                         r2["models"]["logistic_regression"]["metrics"])


class SegmentationValidationTests(unittest.TestCase):
    def _frame(self, customers=30):
        rows = []
        for c in range(customers):
            for t in range(2 + (c % 4)):
                rows.append({"customer": f"c{c}",
                             "date": pd.Timestamp("2026-01-01") - pd.Timedelta(days=(c * 3) % 60),
                             "amount": float((c + 1) * (t + 1)),
                             "order": f"{c}-{t}"})
        return pd.DataFrame(rows)

    def test_segmentation_profiles_and_assignments(self):
        frame = self._frame(30)
        r = segment_customers(frame, "customer", "date", "amount", "order", 4, 5)
        self.assertEqual(r["customer_count"], 30)
        self.assertEqual(sum(p["customers"] for p in r["profiles"]), 30)
        self.assertEqual(len(r["assignments"]), 30)
        if r["silhouette"] is not None:
            self.assertGreaterEqual(r["silhouette"], -1.0)
            self.assertLessEqual(r["silhouette"], 1.0)
        self.assertTrue(r["elbow"])

    def test_segmentation_too_few_customers(self):
        frame = pd.DataFrame({"customer": ["a", "b", "c"],
                             "date": pd.date_range("2026-01-01", periods=3),
                             "amount": [1.0, 2.0, 3.0]})
        with self.assertRaises(PredictiveValidationError):
            segment_customers(frame, "customer", "date", "amount", clusters=3)

    def test_segmentation_constant_monetary(self):
        rows = []
        for c in range(10):
            for t in range(3):
                rows.append({"customer": f"c{c}",
                             "date": pd.Timestamp("2026-01-01") - pd.Timedelta(days=c * 5),
                             "amount": 100.0, "order": f"{c}-{t}"})
        frame = pd.DataFrame(rows)
        r = segment_customers(frame, "customer", "date", "amount", "order", 3, 1)
        self.assertEqual(r["customer_count"], 10)


if __name__ == "__main__":
    unittest.main()
