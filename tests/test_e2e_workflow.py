"""Synthetic end-to-end exercise across the integrated user workflow."""
import io
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

import pandas as pd
from flask import g

from app import create_app
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from app.sql_studio.engine import table_name
from config import Config
from database import db


class HiddenInputParser(HTMLParser):
    def __init__(self):
        super().__init__(); self.values = {}

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and values.get("name"):
            self.values[values["name"]] = values.get("value", "")


class E2EConfig(Config):
    SECRET_KEY = "test-only-e2e-secret-key"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}


class IntegratedUserWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        cfg = type("TemporaryE2EConfig", (E2EConfig,), {
            "DATASET_UPLOAD_FOLDER": str(root / "datasets"),
            "REPORT_STORAGE_FOLDER": str(root / "reports"),
            "PREDICTION_MODEL_STORAGE_FOLDER": str(root / "models"),
            "MAX_DATASET_UPLOAD_BYTES": 2 * 1024 * 1024,
            "MAX_CONTENT_LENGTH": 3 * 1024 * 1024,
        })
        self.app = create_app(cfg)
        self.client = self.app.test_client()
        self.ctx = self.app.app_context(); self.ctx.push()
        db.metadata.create_all(bind=db.engine, tables=[User.__table__, Workspace.__table__, Dataset.__table__,
            AnalysisHistory.__table__, Report.__table__, ActivityLog.__table__])

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.ctx.pop(); self.temp.cleanup()

    @staticmethod
    def _synthetic_csv():
        count = 42
        revenue = [float(100 + 4 * i) for i in range(count)]
        revenue[-1] = 1600.0  # synthetic outlier for anomaly and alert checks
        frame = pd.DataFrame({
            "Order Date": pd.date_range("2025-01-01", periods=count).strftime("%Y-%m-%d"),
            "Order ID": [f"ORD-{i:03d}" for i in range(count)],
            "Customer ID": [f"C-{i % 9:02d}" for i in range(count)],
            "Product": ["Widget" if i % 2 == 0 else "Gadget" for i in range(count)],
            "Category": ["Hardware" if i % 2 == 0 else "Accessories" for i in range(count)],
            "Region": ["North" if i % 3 else "South" for i in range(count)],
            "Quantity": [1 + (i % 4) for i in range(count)],
            "Price": [float(30 + (i % 5)) for i in range(count)],
            "Revenue": revenue,
            "Profit": [None if i == 0 else float(revenue[i] * .2) for i in range(count)],
            "Churn": [int(i % 2) for i in range(count)],
        })
        buffer = io.StringIO(); frame.to_csv(buffer, index=False)
        return frame, buffer.getvalue().encode("utf-8")

    def test_register_to_analysis_report_and_activity_history(self):
        # Registration does not accept a caller-supplied administrator role.
        response = self.client.post("/auth/register", data={
            "username": "e2e-user", "email": "e2e@example.com",
            "password": "synthetic-e2e-password", "role": "admin",
        })
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        user = db.session.query(User).filter_by(username="e2e-user").one()
        self.assertEqual(user.role, "user")
        g.pop("_login_user", None)
        self.assertEqual(self.client.post("/auth/login", data={
            "identifier": "e2e-user", "password": "synthetic-e2e-password",
        }).status_code, 302)

        response = self.client.post("/workspaces/new", data={"name":"Synthetic Sales", "description":"E2E fixture"})
        self.assertEqual(response.status_code, 302)
        workspace = db.session.query(Workspace).filter_by(owner_id=user.id).one()
        source_frame, csv_bytes = self._synthetic_csv()
        response = self.client.post(f"/workspaces/{workspace.id}/datasets/upload", data={
            "name":"Daily sales", "file":(io.BytesIO(csv_bytes), "daily-sales.csv"),
        }, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        original = db.session.query(Dataset).filter_by(workspace_id=workspace.id).one()
        source_path = Path(self.app.config["DATASET_UPLOAD_FOLDER"]) / original.storage_key
        original_bytes = source_path.read_bytes()
        self.assertEqual(self.client.get(f"/datasets/{original.id}/preview").status_code, 200)
        self.assertEqual(self.client.get(f"/datasets/{original.id}/quality").status_code, 200)

        # Preview then apply a cleaning operation. The source file remains byte-for-byte unchanged.
        options = {"columns":["Profit"], "missing_strategy":"median", "fill_value":"",
                   "conversion_type":"none", "output_format":"csv", "preview":"Preview changes"}
        preview = self.client.post(f"/datasets/{original.id}/quality", data=options)
        self.assertEqual(preview.status_code, 200, preview.get_data(as_text=True))
        parser = HiddenInputParser(); parser.feed(preview.get_data(as_text=True))
        apply_data = {"preview_token":parser.values["preview_token"], "columns":["Profit"],
                      "missing_strategy":"median", "fill_value":"", "conversion_type":"none", "output_format":"csv"}
        cleaned_response = self.client.post(f"/datasets/{original.id}/quality/apply", data=apply_data)
        self.assertEqual(cleaned_response.status_code, 302)
        cleaned = db.session.query(Dataset).filter(Dataset.id != original.id).one()
        self.assertEqual(source_path.read_bytes(), original_bytes)
        self.assertEqual(self.client.get(f"/datasets/{cleaned.id}/quality").status_code, 200)
        cleaning_log = db.session.query(ActivityLog).filter_by(action="dataset.cleaned", entity_id=str(cleaned.id)).one()
        self.assertNotIn("Synthetic", str(cleaning_log.details_json))

        # EDA and BI pages and generated Plotly specifications.
        eda = self.client.get(f"/eda/datasets/{original.id}/visualization?chart=scatter&x=Quantity&y=Revenue")
        self.assertEqual(eda.status_code, 200)
        self.assertIn(b"Plotly.newPlot", eda.data)
        bi = self.client.get("/bi/", query_string={"workspace_id":workspace.id,"dataset_id":original.id})
        self.assertEqual(bi.status_code, 200, bi.get_data(as_text=True))
        self.assertIn(b"Executive dashboard", bi.data)

        # Read-only SQL uses the uploaded dataset as its only accessible table.
        table = table_name(original.id, original.name)
        sql_response = self.client.post("/sql/execute", data={
            "workspace_id":workspace.id, "table_selection_present":"1", "table_ids":[str(original.id)],
            "sql":f'SELECT SUM("Revenue") AS revenue_total FROM "{table}"', "parameters":"{}",
        })
        self.assertEqual(sql_response.status_code, 302, sql_response.get_data(as_text=True))
        sql_run = db.session.query(AnalysisHistory).filter_by(analysis_type="sql_execution",status="completed").one()
        sql_result = self.client.get(sql_response.location)
        self.assertEqual(sql_result.status_code, 200)
        self.assertIn(b"SUM", sql_result.data)

        # Report generation persists metadata and an actual downloadable PDF.
        report_response = self.client.post("/reports/builder", data={
            "workspace_id":workspace.id, "dataset_id":original.id, "report_type":"eda",
            "title":"Synthetic E2E report", "description":"Synthetic data only",
            "columns":list(source_frame.columns), "sections":["overview","statistics","correlation"],
            "metrics":["count","mean"], "action":"generate", "format":"pdf",
        })
        self.assertEqual(report_response.status_code, 302, report_response.get_data(as_text=True))
        report = db.session.query(Report).one()
        pdf = self.client.get(f"/reports/{report.id}/download")
        self.assertEqual(pdf.status_code, 200); self.assertTrue(pdf.data.startswith(b"%PDF"))

        # Forecast route saves a model run; the assistant calculates from the same data;
        # Smart Insights flags the synthetic revenue outlier and exposes its run history.
        forecast = self.client.post("/predictive/forecast", data={
            "dataset_id":original.id, "date_column":"Order Date", "target_column":"Revenue", "horizon":"4",
        })
        self.assertEqual(forecast.status_code, 200, forecast.get_data(as_text=True))
        self.assertIn(b"Future forecast", forecast.data)
        assistant_start = self.client.post("/assistant/new", data={"workspace_id":workspace.id,"dataset_id":original.id})
        self.assertEqual(assistant_start.status_code, 302)
        conversation = db.session.query(AnalysisHistory).filter_by(analysis_type="ai_data_analyst").one()
        self.assertEqual(self.client.post(f"/assistant/{conversation.id}/ask", data={"question":"What is the total revenue?"}).status_code, 302)
        db.session.refresh(conversation)
        self.assertIn("Calculated fact", conversation.results_json["messages"][-1]["content"])
        smart = self.client.post("/smart-insights/workspace", data={
            "workspace_id":workspace.id,"dataset_id":original.id,"methods":["iqr","zscore"],
            "threshold":"3","iqr_multiplier":"1.5","rolling_window":"8",
        })
        self.assertEqual(smart.status_code, 302, smart.get_data(as_text=True))
        smart_run = db.session.query(AnalysisHistory).filter_by(analysis_type="smart_insights").one()
        self.assertGreater(smart_run.results_json["summary"]["anomalies"], 0)
        self.assertEqual(self.client.get(smart.location).status_code, 200)

        # Confirm the shared activity trail links the integrated operations.
        actions = set(db.session.execute(db.select(ActivityLog.action)).scalars())
        self.assertTrue({"auth.registration","auth.login","workspace.created","dataset.uploaded",
                         "report.generated","dataset.cleaned"}.issubset(actions))
        self.assertEqual(self.client.get("/assistant/history").status_code, 200)
        self.assertEqual(self.client.get("/predictive/history").status_code, 200)
        self.assertEqual(self.client.get("/reports/history").status_code, 200)


if __name__ == "__main__":
    unittest.main()
