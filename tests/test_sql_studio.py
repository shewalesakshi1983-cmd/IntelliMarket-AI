"""SQL Studio safety, query execution, saved queries, and export tests."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

import pandas as pd
from flask import g

from app import create_app
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from app.sql_studio.engine import (
    MAX_RESULT_ROWS,
    PAGE_SIZE,
    SQLStudioError,
    create_readonly_catalog,
    execute_readonly,
    parse_parameters,
    table_name,
)
from config import Config
from database import db


class SQLStudioTestConfig(Config):
    SECRET_KEY = "test-only-sql-studio-secret"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    MAX_DATASET_UPLOAD_BYTES = 128 * 1024


class SQLStudioEngineTests(unittest.TestCase):
    def setUp(self):
        self.connection = create_readonly_catalog({
            "orders": pd.DataFrame({"region": ["North", "South", "North"], "order_id": [1, 2, 3], "revenue": [100, 80, 140]}),
            "customers": pd.DataFrame({"region": ["North", "South"], "customer": ["A", "B"]}),
        })

    def tearDown(self):
        self.connection.close()

    def test_select_join_aggregation_and_parameters(self):
        result = execute_readonly(
            self.connection,
            "SELECT c.customer, SUM(o.revenue) AS total FROM orders o INNER JOIN customers c ON o.region=c.region WHERE c.region=:region GROUP BY c.customer HAVING SUM(o.revenue)>:minimum ORDER BY total DESC LIMIT 10",
            {"region": "North", "minimum": 50},
        )
        self.assertEqual(result["total_rows"], 1)
        self.assertEqual(result["rows"], [["A", 240]])
        self.assertEqual(result["columns"][1]["type"], "INTEGER")
        self.assertGreaterEqual(result["duration_ms"], 0)

    def test_invalid_write_and_multiple_statements_are_rejected(self):
        for sql in (
            "INSERT INTO orders VALUES ('East', 4, 5)",
            "UPDATE orders SET revenue=0",
            "DELETE FROM orders",
            "DROP TABLE orders",
            "ALTER TABLE orders ADD COLUMN bad TEXT",
            "TRUNCATE TABLE orders",
            "SELECT 1; SELECT 2",
            "SELECT 1; DROP TABLE orders",
        ):
            with self.subTest(sql=sql), self.assertRaises(SQLStudioError):
                execute_readonly(self.connection, sql)
        self.assertEqual(execute_readonly(self.connection, "SELECT COUNT(*) AS n FROM orders")["rows"], [[3]])

    def test_invalid_sql_and_missing_tables_have_helpful_errors(self):
        with self.assertRaisesRegex(SQLStudioError, "clause order"):
            execute_readonly(self.connection, "SELECT FROM")
        with self.assertRaisesRegex(SQLStudioError, "selected in the database explorer"):
            execute_readonly(self.connection, "SELECT * FROM secret")

    def test_result_pagination_and_limit(self):
        self.connection.close()
        many = pd.DataFrame({"value": list(range(PAGE_SIZE * 2 + 3))})
        self.connection = create_readonly_catalog({"numbers": many})
        first = execute_readonly(self.connection, "SELECT value FROM numbers ORDER BY value")
        second = execute_readonly(self.connection, "SELECT value FROM numbers ORDER BY value", page=2)
        self.assertEqual(first["total_rows"], PAGE_SIZE * 2 + 3)
        self.assertEqual(len(first["rows"]), PAGE_SIZE)
        self.assertEqual(second["rows"][0][0], PAGE_SIZE)
        self.assertEqual(second["total_pages"], 3)
        self.connection.close()
        self.connection = create_readonly_catalog({"numbers": pd.DataFrame({"value": list(range(MAX_RESULT_ROWS + 5))})})
        capped = execute_readonly(self.connection, "SELECT value FROM numbers")
        self.assertEqual(capped["total_rows"], MAX_RESULT_ROWS)
        self.assertTrue(capped["truncated"])

    def test_parameter_values_are_not_interpolated(self):
        value = "North' OR 1=1 --"
        result = execute_readonly(self.connection, "SELECT region FROM orders WHERE region=:region", {"region": value})
        self.assertEqual(result["total_rows"], 0)
        self.assertEqual(execute_readonly(self.connection, "SELECT 1; -- trailing note")["rows"], [[1]])
        with self.assertRaisesRegex(SQLStudioError, "not permitted"):
            execute_readonly(self.connection, "SELECT randomblob(1000)")
        with self.assertRaises(SQLStudioError):
            parse_parameters('{"_studio_page_limit": 999}')


class SQLStudioRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        config = type("TempSQLStudioConfig", (SQLStudioTestConfig,), {"DATASET_UPLOAD_FOLDER": self.temp_dir.name})
        self.app = create_app(config)
        self.client = self.app.test_client()
        self.context = self.app.app_context(); self.context.push()
        db.metadata.create_all(bind=db.engine, tables=[User.__table__, Workspace.__table__, Dataset.__table__, AnalysisHistory.__table__, Report.__table__, ActivityLog.__table__])
        self.owner = self._create_user("owner")
        self.other = self._create_user("other")
        self.workspace = self._create_workspace(self.owner, "Retail")
        self.other_workspace = self._create_workspace(self.other, "Private")
        self.dataset = self._create_dataset(self.workspace, self.owner, "Orders", pd.DataFrame({"region": ["North", "South", "North"], "order_id": [1, 2, 3], "revenue": [100, 80, 140]}), "orders.csv")
        self.customers = self._create_dataset(self.workspace, self.owner, "Customers", pd.DataFrame({"region": ["North", "South"], "customer": ["A", "B"]}), "customers.csv")
        self.foreign = self._create_dataset(self.other_workspace, self.other, "Private data", pd.DataFrame({"secret": ["private"]}), "secret.csv")
        self._login(self.client, self.owner)

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.context.pop(); self.temp_dir.cleanup()

    @staticmethod
    def _create_user(name):
        user = User(email=f"{name}@example.com", username=name)
        user.set_password("test-password")
        db.session.add(user); db.session.commit()
        return user

    @staticmethod
    def _create_workspace(owner, name):
        workspace = Workspace(owner_id=owner.id, name=name, slug=name.lower())
        db.session.add(workspace); db.session.commit()
        return workspace

    def _create_dataset(self, workspace, owner, name, frame, filename):
        import uuid
        extension = filename.rsplit(".", 1)[-1]
        storage_key = uuid.uuid4().hex + "." + extension
        payload_path = Path(self.temp_dir.name) / storage_key
        frame.to_csv(payload_path, index=False)
        dataset = Dataset(workspace_id=workspace.id, uploaded_by_id=owner.id, name=name,
                          original_filename=filename, storage_key=storage_key,
                          file_format=extension, file_size_bytes=payload_path.stat().st_size,
                          row_count=len(frame),
                          schema_json={"columns": [{"name": str(column), "dtype": str(dtype)} for column, dtype in zip(frame.columns, frame.dtypes)]})
        db.session.add(dataset); db.session.commit()
        return dataset

    @staticmethod
    def _login(client, user):
        with client.session_transaction() as session:
            session["_user_id"] = str(user.id); session["_fresh"] = True

    def _query_form(self, sql):
        return {
            "workspace_id": str(self.workspace.id),
            "table_selection_present": "1",
            "table_ids": [str(self.dataset.id), str(self.customers.id)],
            "sql": sql,
            "parameters": "{}",
        }

    def test_studio_schema_preview_and_application_tables_are_hidden(self):
        page = self.client.get(f"/sql/?workspace_id={self.workspace.id}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Database explorer", page.data)
        self.assertNotIn(b"password_hash", page.data)
        preview = self.client.get(f"/sql/explorer/{self.workspace.id}/{self.dataset.id}")
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b"Primary key", preview.data)
        self.assertIn(b"No primary or foreign keys are inferred", preview.data)
        self.assertEqual(self.client.get(f"/sql/explorer/{self.workspace.id}/{self.foreign.id}").status_code, 404)

    def test_query_execution_history_and_csv_excel_exports(self):
        orders = table_name(self.dataset.id, self.dataset.name)
        customers = table_name(self.customers.id, self.customers.name)
        sql = f"SELECT c.customer, SUM(o.revenue) AS total FROM {orders} o INNER JOIN {customers} c ON o.region=c.region GROUP BY c.customer ORDER BY total DESC"
        response = self.client.post("/sql/execute", data=self._query_form(sql))
        self.assertEqual(response.status_code, 302)
        run = db.session.query(AnalysisHistory).filter_by(analysis_type="sql_execution").one()
        result_page = self.client.get(response.location)
        self.assertEqual(result_page.status_code, 200)
        self.assertIn(b"240", result_page.data)
        self.assertEqual(run.status, "completed")
        for extension, mime in (("csv", "text/csv"), ("xlsx", "spreadsheetml.sheet")):
            exported = self.client.get(f"/sql/runs/{run.id}/export/{extension}")
            self.assertEqual(exported.status_code, 200)
            self.assertIn(mime, exported.content_type)

    def test_failed_query_is_saved_to_history_and_shown(self):
        response = self.client.post("/sql/execute", data=self._query_form("DELETE FROM anything"))
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Only read-only SELECT", response.data)
        record = db.session.query(AnalysisHistory).filter_by(analysis_type="sql_execution").one()
        self.assertEqual(record.status, "failed")
        self.assertEqual(self.client.get(f"/sql/runs/{record.id}").status_code, 200)

    def test_save_edit_favorite_delete_and_foreign_query_ownership(self):
        sql = f"SELECT * FROM {table_name(self.dataset.id, self.dataset.name)} LIMIT 10"
        data = {**self._query_form(sql), "name": "Recent orders", "description": "A saved select"}
        response = self.client.post("/sql/saved", data=data)
        self.assertEqual(response.status_code, 302)
        saved = db.session.query(AnalysisHistory).filter_by(analysis_type="sql_saved_query").one()
        self.assertEqual((saved.results_json or {})["name"], "Recent orders")
        self.assertEqual(self.client.get(f"/sql/saved/{saved.id}").status_code, 200)
        self.assertEqual(self.client.post(f"/sql/saved/{saved.id}/favorite").status_code, 302)
        db.session.refresh(saved)
        self.assertTrue(saved.results_json["favorite"])
        update = {**self._query_form(sql), "name": "Renamed", "description": "Updated"}
        self.assertEqual(self.client.post(f"/sql/saved/{saved.id}/edit", data=update).status_code, 302)
        db.session.refresh(saved)
        self.assertEqual(saved.results_json["name"], "Renamed")
        g.pop("_login_user", None)
        other_client = self.app.test_client()
        self.assertEqual(other_client.post("/auth/login", data={"identifier": "other", "password": "test-password"}).status_code, 302)
        self.assertEqual(other_client.get(f"/sql/saved/{saved.id}").status_code, 404)
        self.assertEqual(other_client.post(f"/sql/saved/{saved.id}/delete").status_code, 404)
        g.pop("_login_user", None)
        self.assertEqual(self.client.post(f"/sql/saved/{saved.id}/delete").status_code, 302)
        self.assertIsNone(db.session.get(AnalysisHistory, saved.id))

    def test_unauthenticated_workspace_and_table_access(self):
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get("/sql/").status_code, 302)
        self.assertEqual(anonymous.post("/sql/execute", data={}).status_code, 302)
        g.pop("_login_user", None)
        self.assertEqual(self.client.get(f"/sql/?workspace_id={self.other_workspace.id}").status_code, 404)
        form = self._query_form("SELECT 1")
        form["table_ids"] = str(self.foreign.id)
        self.assertEqual(self.client.post("/sql/execute", data=form).status_code, 404)


if __name__ == "__main__":
    unittest.main()
