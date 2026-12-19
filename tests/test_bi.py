"""Business intelligence calculations, filters, routes, and report history."""

import io
import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd
from flask import g

from app import create_app
from app.bi.engine import (
    BIValidationError, apply_filters, build_analytics, build_charts,
    calculate_kpis, suggest_mapping, validate_mapping,
)
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from config import Config
from database import db


def sample_frame() -> pd.DataFrame:
    return pd.DataFrame({
        "Order Date": ["2025-01-01", "2025-01-15", "2025-02-01", "2025-03-01", "2025-04-01"],
        "Order ID": ["O1", "O2", "O3", "O4", "O5"],
        "Customer ID": ["A", "A", "B", "B", "B"],
        "Product": ["Widget", "Gizmo", "Widget", "Gizmo", "Widget"],
        "Category": ["X", "Y", "X", "Y", "X"],
        "Region": ["North", "South", "North", "South", "North"],
        "Quantity": [2, 1, 3, 2, 2],
        "Revenue": [100, 80, 150, 160, 100],
        "Profit": [40, 30, 60, 60, 40],
        "Cost": [60, 50, 90, 100, 60],
    })


class BITestConfig(Config):
    SECRET_KEY = "test-only-bi-secret"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    MAX_DATASET_UPLOAD_BYTES = 64 * 1024


class BIEngineTests(unittest.TestCase):
    def setUp(self):
        self.frame = sample_frame()
        self.mapping = validate_mapping(self.frame, suggest_mapping(self.frame))

    def test_kpis_calculate_from_selected_data(self):
        dates = pd.to_datetime(self.frame["Order Date"])
        kpis = calculate_kpis(self.frame, self.mapping, dates)
        self.assertEqual(kpis["total_revenue"], 590)
        self.assertEqual(kpis["total_profit"], 230)
        self.assertEqual(kpis["total_orders"], 5)
        self.assertEqual(kpis["total_customers"], 2)
        self.assertEqual(kpis["average_order_value"], 118)
        self.assertAlmostEqual(kpis["profit_margin"], 230 / 590 * 100, places=2)

    def test_date_and_dimension_filters_drive_kpis(self):
        filtered, dates = apply_filters(
            self.frame, self.mapping, date_from="2025-02-01", date_to="2025-03-01", region="North"
        )
        kpis = calculate_kpis(filtered, self.mapping, dates, date_from="2025-02-01", date_to="2025-03-01")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(kpis["total_revenue"], 150)
        self.assertEqual(kpis["total_orders"], 1)

    def test_invalid_date_or_unmapped_dimension_filter(self):
        with self.assertRaises(BIValidationError):
            apply_filters(self.frame, {"revenue": "Revenue"}, product="Widget")
        with self.assertRaises(BIValidationError):
            apply_filters(self.frame, self.mapping, date_from="not-a-date")
        with self.assertRaises(BIValidationError):
            validate_mapping(self.frame, {**self.mapping, "revenue": "not present"})

    def test_product_category_region_customer_aggregations_and_insights(self):
        dates = pd.to_datetime(self.frame["Order Date"])
        analytics = build_analytics(self.frame, self.mapping, dates)
        self.assertEqual(analytics["product"].iloc[0]["label"], "Widget")
        self.assertEqual(analytics["category"].iloc[0]["label"], "X")
        self.assertEqual(analytics["region"].iloc[0]["label"], "North")
        self.assertEqual(analytics["customer"].iloc[0]["label"], "B")
        self.assertTrue(any("Highest revenue product: Widget" in item for item in analytics["insights"]))
        self.assertTrue(any("Strongest monthly period" in item for item in analytics["insights"]))
        self.assertEqual(len(analytics["daily"]), 5)
        self.assertGreater(len(analytics["weekly"]), 0)

    def test_revenue_derives_from_quantity_and_price(self):
        frame = pd.DataFrame({"qty": [2, 3], "unit price": [10, 5]})
        mapping = validate_mapping(frame, {"quantity": "qty", "price": "unit price"})
        self.assertEqual(calculate_kpis(frame, mapping)["total_revenue"], 35)

    def test_empty_dataset_returns_safe_zero_metrics(self):
        frame = pd.DataFrame(columns=["Revenue", "Profit", "Order ID", "Customer ID"])
        mapping = {"revenue": "Revenue", "profit": "Profit", "order": "Order ID", "customer": "Customer ID"}
        kpis = calculate_kpis(frame, mapping)
        self.assertEqual(kpis["total_revenue"], 0)
        self.assertEqual(kpis["total_orders"], 0)
        self.assertIsNone(kpis["average_order_value"])

    def test_plotly_chart_data_generation(self):
        try:
            charts = build_charts(build_analytics(self.frame, self.mapping, pd.to_datetime(self.frame["Order Date"])), self.mapping)
        except RuntimeError as error:
            self.skipTest(str(error))
        self.assertIn("monthly", charts)
        self.assertIn("product", charts)
        self.assertIn("category", charts)
        self.assertIn("comparison", charts)
        self.assertIn("data", json.loads(charts["monthly"]))


class BIRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        config = type("TempBIConfig", (BITestConfig,), {"DATASET_UPLOAD_FOLDER": self.temp_dir.name})
        self.app = create_app(config)
        self.client = self.app.test_client()
        self.context = self.app.app_context(); self.context.push()
        db.metadata.create_all(bind=db.engine, tables=[User.__table__, Workspace.__table__, Dataset.__table__, AnalysisHistory.__table__, Report.__table__, ActivityLog.__table__])
        self.owner = self._user("owner")
        self.other = self._user("other")
        self.workspace = Workspace(owner_id=self.owner.id, name="Retail", slug="retail")
        db.session.add(self.workspace); db.session.flush()
        self.dataset = Dataset(workspace_id=self.workspace.id, uploaded_by_id=self.owner.id, name="Orders", original_filename="orders.csv", storage_key="b" * 32 + ".csv", file_format="csv", row_count=5)
        db.session.add(self.dataset); db.session.commit()
        sample_frame().to_csv(Path(self.temp_dir.name) / self.dataset.storage_key, index=False)
        self._login(self.client, self.owner)

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.context.pop(); self.temp_dir.cleanup()

    @staticmethod
    def _user(name):
        user = User(email=f"{name}@example.com", username=name)
        user.set_password("test-password")
        db.session.add(user); db.session.commit()
        return user

    @staticmethod
    def _login(client, user):
        with client.session_transaction() as session:
            session["_user_id"] = str(user.id); session["_fresh"] = True

    def _query(self):
        frame = sample_frame()
        mapping = suggest_mapping(frame)
        args = {"workspace_id": self.workspace.id, "dataset_id": self.dataset.id}
        args.update({f"column_{key}": value for key, value in mapping.items()})
        return args

    def test_dashboard_and_filtered_csv_export(self):
        response = self.client.get("/bi/", query_string=self._query())
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Executive dashboard", response.data)
        self.assertIn(b"590.00", response.data)
        args = self._query(); args["region"] = "North"
        export = self.client.get("/bi/export/csv", query_string=args)
        self.assertEqual(export.status_code, 200)
        self.assertIn(b"Widget", export.data)
        self.assertNotIn(b"Gizmo", export.data)

    def test_excel_export_and_invalid_mapping(self):
        args = self._query()
        self.assertEqual(self.client.get("/bi/export/xlsx", query_string=args).status_code, 200)
        args["column_revenue"] = "missing"
        self.assertEqual(self.client.get("/bi/", query_string=args).status_code, 400)

    def test_report_export_persists_history_and_regenerates(self):
        response = self.client.post(f"/bi/datasets/{self.dataset.id}/report", data=self._query())
        self.assertEqual(response.status_code, 200)
        self.assertIn("application/pdf", response.content_type)
        history = db.session.query(AnalysisHistory).one()
        self.assertEqual(history.results_json["kpis"]["total_revenue"], 590)
        self.assertEqual(db.session.query(Report).one().analysis_history_id, history.id)
        self.assertEqual(self.client.get("/bi/history").status_code, 200)
        self.assertEqual(self.client.get(f"/bi/history/{history.id}/pdf").status_code, 200)

    def test_authentication_and_dataset_ownership(self):
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get("/bi/").status_code, 302)
        g.pop("_login_user", None)
        other_client = self.app.test_client()
        self.assertEqual(other_client.post("/auth/login", data={"identifier": "other", "password": "test-password"}).status_code, 302)
        self.assertEqual(other_client.get("/bi/", query_string={"dataset_id": self.dataset.id}).status_code, 404)
        self.assertEqual(other_client.get("/bi/export/csv", query_string={"dataset_id": self.dataset.id}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
