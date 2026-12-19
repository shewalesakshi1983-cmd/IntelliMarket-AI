"""Report engine format, configuration, and access-control coverage."""
import io
import tempfile
import unittest
from pathlib import Path

import pandas as pd
from flask import g

from app import create_app
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from app.reporting.engine import ReportValidationError, build_report, export_report
from config import Config
from database import db


class ReportingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        cfg = type("TestConfig", (Config,), {"DATASET_UPLOAD_FOLDER": self.temp.name, "REPORT_STORAGE_FOLDER": str(Path(self.temp.name) / "reports"), "TESTING": True, "WTF_CSRF_ENABLED": False, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SQLALCHEMY_ENGINE_OPTIONS": {}})
        self.app = create_app(cfg); self.client = self.app.test_client(); self.context = self.app.app_context(); self.context.push()
        db.metadata.create_all(bind=db.engine, tables=[User.__table__, Workspace.__table__, Dataset.__table__, AnalysisHistory.__table__, Report.__table__, ActivityLog.__table__])
        self.user = User(email="report@example.com", username="report"); self.user.set_password("test-password")
        self.other = User(email="other-report@example.com", username="other-report"); self.other.set_password("test-password")
        db.session.add_all([self.user, self.other]); db.session.flush()
        self.workspace = Workspace(owner_id=self.user.id, name="Store", slug="store"); db.session.add(self.workspace); db.session.flush()
        self.dataset = Dataset(workspace_id=self.workspace.id, uploaded_by_id=self.user.id, name="Sales", original_filename="sales.csv", storage_key="b"*32+".csv", file_format="csv", row_count=3)
        db.session.add(self.dataset); db.session.commit()
        (Path(self.temp.name) / self.dataset.storage_key).write_text("date,revenue,profit,product,category,customer\n2026-01-01,20,5,A,Food,C1\n2026-01-02,30,8,B,Home,C2\n2026-01-03,10,2,A,Food,C1\n", encoding="utf-8")
        with self.client.session_transaction() as s: s["_user_id"] = str(self.user.id); s["_fresh"] = True

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.context.pop(); self.temp.cleanup()

    def bundle(self):
        frame = pd.read_csv(Path(self.temp.name) / self.dataset.storage_key)
        return build_report(frame, self.dataset, self.workspace, {"report_type":"business_intelligence", "columns":list(frame.columns), "sections":["overview","metrics","insights","performance","visualizations"]})

    def test_data_calculation_and_export_formats(self):
        report = self.bundle()
        self.assertEqual(report["kpis"]["total_revenue"], 60)
        self.assertEqual(report["kpis"]["total_orders"], 3)
        pdf = export_report(report, "pdf"); self.assertTrue(pdf.startswith(b"%PDF"))
        xlsx = export_report(report, "xlsx"); self.assertTrue(xlsx.startswith(b"PK"))
        csv = export_report(report, "csv"); self.assertIn(b"revenue", csv)
        html = export_report(report, "html"); self.assertIn(b"Sales", html); self.assertIn(b"Business metrics", html)

    def test_invalid_columns_and_filter_configuration(self):
        frame = pd.DataFrame({"a": [1]})
        with self.assertRaises(ReportValidationError):
            build_report(frame, self.dataset, self.workspace, {"columns":["intruder"]})
        with self.assertRaises(ReportValidationError):
            build_report(frame, self.dataset, self.workspace, {"date_from":"2026-01-01"})

    def test_builder_saves_history_and_downloads_owned_artifact(self):
        response = self.client.post("/reports/builder", data={"workspace_id":self.workspace.id,"dataset_id":self.dataset.id,"report_type":"eda","title":"Review","columns":["date","revenue","profit","product","category","customer"],"sections":["overview","statistics","correlation"],"metrics":["count","mean"],"action":"generate","format":"pdf"})
        self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
        report = db.session.query(Report).one(); self.assertEqual(report.name, "Review")
        event = db.session.query(ActivityLog).filter_by(action="report.generated", entity_id=str(report.id)).one()
        self.assertEqual(event.details_json["report_type"], "eda")
        self.assertEqual(self.client.get(f"/reports/{report.id}/download").status_code, 200)
        other = self.app.test_client()
        with other.session_transaction() as s: s["_user_id"] = str(self.other.id); s["_fresh"] = True
        g.pop("_login_user", None)
        self.assertEqual(other.get(f"/reports/{report.id}/download").status_code, 404)
        self.assertEqual(other.get(f"/reports/{report.id}").status_code, 404)

    def test_report_delete_confirmation_and_removes_owned_history(self):
        report = self.bundle(); from app.reporting.engine import export_report
        from app.reporting.services import save_report
        saved = save_report(self.user.id, self.dataset, {}, report, "html", export_report(report, "html"))
        page = self.client.get(f"/reports/{saved.id}/delete"); self.assertEqual(page.status_code, 200)
        response = self.client.post(f"/reports/{saved.id}/delete"); self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.session.get(Report, saved.id))
        self.assertTrue(db.session.query(ActivityLog).filter_by(action="report.deleted", entity_id=str(saved.id)).first())


if __name__ == "__main__": unittest.main()
