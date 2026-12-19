"""Production startup and liveness checks without touching configured MySQL."""

import unittest
from unittest.mock import patch

from sqlalchemy.engine import URL

from app import create_app
from config import ProductionConfig


class MissingDatabaseConfig(ProductionConfig):
    SECRET_KEY = "isolated-test-secret-with-at-least-32-characters"
    SQLALCHEMY_DATABASE_URI = URL.create(
        "mysql+pymysql", username=None, password=None, host=None, database=None
    )


class HealthConfig:
    SECRET_KEY = "isolated-health-test-secret"
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}


class ProductionConfigurationTests(unittest.TestCase):
    def test_production_fails_closed_without_database_credentials(self):
        missing = {name: "" for name in ("DB_USER", "DB_PASSWORD", "DB_HOST", "DB_NAME")}
        with patch.dict("os.environ", missing):
            with self.assertRaisesRegex(RuntimeError, "DB_USER"):
                create_app(MissingDatabaseConfig)

    def test_health_endpoints_work_with_isolated_sqlite(self):
        app = create_app(HealthConfig)
        client = app.test_client()
        response = client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"status": "ok"})
        response = client.get("/db-health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"status": "ok", "database": "connected"})


if __name__ == "__main__":
    unittest.main()
