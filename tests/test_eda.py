"""EDA engine, access control, visualization, and report coverage."""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from app import create_app
from app.eda.engine import (
    EDAValidationError, chart_json, column_statistics, correlation_analysis,
    dataset_overview, report_html, report_pdf,
)
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from config import Config
from database import db


class EDATestConfig(Config):
    SECRET_KEY = "test-only-eda-signing-key"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    MAX_DATASET_UPLOAD_BYTES = 64 * 1024


class EDAEngineTests(unittest.TestCase):
    def setUp(self):
        self.frame = pd.DataFrame({"sales": [1.0, 2.0, 3.0, np.nan], "region": ["N", "S", "N", "S"], "units": [2, 4, 6, 8]})

    def test_dataset_summary_and_empty_dataset(self):
        result = dataset_overview(self.frame)
        self.assertEqual((result["rows"], result["columns"]), (4, 3))
        self.assertEqual(result["missing_values"], 1)
        self.assertEqual(result["numerical_columns"], ["sales", "units"])
        empty = dataset_overview(pd.DataFrame())
        self.assertEqual(empty["rows"], 0)
        self.assertEqual(empty["missing_values"], 0)

    def test_numerical_statistics(self):
        result = column_statistics(self.frame, "units")
        self.assertEqual(result["mean"], 5)
        self.assertEqual(result["median"], 5)
        self.assertEqual(result["min"], 2)
        self.assertEqual(result["max"], 8)
        self.assertAlmostEqual(result["variance"], 20 / 3)

    def test_categorical_analysis(self):
        result = column_statistics(self.frame, "region")
        self.assertEqual(result["unique"], 2)
        self.assertEqual(result["frequency"][0], {"value": "N", "count": 2})

    def test_invalid_column_selection(self):
        with self.assertRaises(EDAValidationError):
            column_statistics(self.frame, "unknown")

    def test_correlation_calculations(self):
        labels, matrix, findings = correlation_analysis(self.frame)
        self.assertEqual(labels, ["sales", "units"])
        self.assertAlmostEqual(matrix[0][1], 1.0)
        self.assertAlmostEqual(findings[0]["correlation"], 1.0)

    def test_visualization_data_generation(self):
        try:
            payload = chart_json(self.frame, "scatter", "sales", "units")
        except RuntimeError as error:
            self.skipTest(str(error))
        chart = json.loads(payload)
        self.assertIn("data", chart)
        self.assertIn("layout", chart)
        with self.assertRaises(EDAValidationError):
            chart_json(self.frame, "scatter", "region", "units")

    def test_report_generation_and_pdf_export(self):
        document = report_html("Retail", self.frame)
        self.assertIn("Statistical summary", document)
        self.assertIn("Correlation findings", document)
        self.assertIn("Important visualizations", document)
        self.assertTrue(report_pdf(document, self.frame).startswith(b"%PDF-1.4"))

    def test_html_report_serializes_untrusted_column_labels_for_javascript(self):
        label = "Revenue\\\\');alert(1);//</script><script>alert(2)"
        malicious = pd.DataFrame({label: [1.0, 2.0], "Other numeric": [3.0, 4.0]})
        document = report_html("Synthetic", malicious)
        self.assertNotIn("</script><script>alert(2)", document)
        self.assertIn("\\u003c/script\\u003e", document)


class EDARouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        config = type("EDAConfig", (EDATestConfig,), {"DATASET_UPLOAD_FOLDER": self.temp_dir.name})
        self.app = create_app(config)
        self.client = self.app.test_client()
        self.context = self.app.app_context()
        self.context.push()
        db.metadata.create_all(bind=db.engine, tables=[User.__table__, Workspace.__table__, Dataset.__table__, AnalysisHistory.__table__, Report.__table__, ActivityLog.__table__])
        self.owner = User(email="eda@example.com", username="eda")
        self.owner.set_password("test-password")
        self.other = User(email="other@example.com", username="other")
        self.other.set_password("test-password")
        db.session.add_all([self.owner, self.other]); db.session.flush()
        self.workspace = Workspace(owner_id=self.owner.id, name="Research", slug="research")
        db.session.add(self.workspace); db.session.flush()
        self.dataset = Dataset(workspace_id=self.workspace.id, uploaded_by_id=self.owner.id, name="Market", original_filename="market.csv", storage_key="a" * 32 + ".csv", file_format="csv", row_count=3)
        db.session.add(self.dataset); db.session.commit()
        (Path(self.temp_dir.name) / self.dataset.storage_key).write_text("sales,region\n1,N\n2,S\n3,N\n", encoding="utf-8")
        with self.client.session_transaction() as session:
            session["_user_id"] = str(self.owner.id); session["_fresh"] = True

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.context.pop(); self.temp_dir.cleanup()

    def test_authenticated_overview_and_report_exports(self):
        self.assertEqual(self.client.get(f"/eda/datasets/{self.dataset.id}").status_code, 200)
        self.assertEqual(self.client.get(f"/eda/datasets/{self.dataset.id}/statistics?column=bad").status_code, 200)
        for ext, mime in (("html", "text/html"), ("pdf", "application/pdf")):
            response = self.client.get(f"/eda/datasets/{self.dataset.id}/export/{ext}")
            self.assertEqual(response.status_code, 200)
            self.assertIn(mime, response.content_type)

    def test_authentication_and_foreign_dataset_access(self):
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(self.client.get(f"/eda/datasets/{self.dataset.id}").status_code, 302)
        other_client = self.app.test_client()
        login = other_client.post("/auth/login", data={"identifier": "other", "password": "test-password"})
        self.assertEqual(login.status_code, 302)
        self.assertEqual(other_client.get(f"/eda/datasets/{self.dataset.id}").status_code, 404)


if __name__ == "__main__":
    unittest.main()
