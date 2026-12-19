"""Focused tests for schema registration, relationships, and password hashing."""

import unittest

from sqlalchemy import inspect

from app import create_app
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from config import Config
from database import db


class SQLiteTestConfig(Config):
    SECRET_KEY = "test-only-session-signing-key"
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}


class ModelSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        app = create_app(SQLiteTestConfig)
        self.app = app
        self.context = app.app_context()
        self.context.push()
        db.metadata.create_all(
            bind=db.engine,
            tables=[
                User.__table__,
                Workspace.__table__,
                Dataset.__table__,
                AnalysisHistory.__table__,
                Report.__table__,
                ActivityLog.__table__,
            ]
        )

    def tearDown(self) -> None:
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def test_only_expected_tables_are_registered(self) -> None:
        actual = set(inspect(db.engine).get_table_names())
        self.assertEqual(
            actual,
            {
                "users",
                "workspaces",
                "datasets",
                "analysis_histories",
                "reports",
                "activity_logs",
            },
        )

    def test_relationships_persist_and_password_is_hashed(self) -> None:
        user = User(email="user@example.com", username="test-user")
        user.set_password("not-stored-in-plain-text")
        workspace = Workspace(name="Marketing", slug="marketing", owner=user)
        dataset = Dataset(
            name="Campaign data",
            original_filename="campaign.csv",
            storage_key="datasets/campaign.csv",
            file_format="csv",
            workspace=workspace,
            uploaded_by=user,
        )
        analysis = AnalysisHistory(
            analysis_type="summary",
            dataset=dataset,
            requested_by=user,
        )
        report = Report(
            name="Campaign summary",
            report_type="summary",
            file_format="pdf",
            analysis=analysis,
            created_by=user,
        )
        log_entry = ActivityLog(
            action="report.created",
            user=user,
            workspace=workspace,
        )

        db.session.add_all([user, workspace, dataset, analysis, report, log_entry])
        db.session.commit()

        self.assertNotEqual(user.password_hash, "not-stored-in-plain-text")
        self.assertTrue(user.check_password("not-stored-in-plain-text"))
        self.assertFalse(user.check_password("wrong-password"))
        self.assertEqual(report.analysis.dataset.workspace.owner, user)
        self.assertEqual(log_entry.workspace, workspace)


if __name__ == "__main__":
    unittest.main()
