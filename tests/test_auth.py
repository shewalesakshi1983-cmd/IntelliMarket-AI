"""Authentication route tests using an isolated in-memory SQLite database."""

import unittest

from app import create_app
from app.models import ActivityLog, User
from config import Config
from database import db


class AuthTestConfig(Config):
    SECRET_KEY = "test-only-session-signing-key"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}


class AuthenticationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = create_app(AuthTestConfig)
        self.client = self.app.test_client()
        self.context = self.app.app_context()
        self.context.push()
        db.metadata.create_all(bind=db.engine, tables=[User.__table__, ActivityLog.__table__])

    def tearDown(self) -> None:
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def test_registration_hashes_password_and_rejects_duplicate(self) -> None:
        response = self.client.post(
            "/auth/register",
            data={
                "username": "market-user",
                "email": "market@example.com",
                "password": "a-very-long-test-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        user = db.session.query(User).one()
        self.assertTrue(user.check_password("a-very-long-test-password"))
        self.assertNotEqual(user.password_hash, "a-very-long-test-password")

        response = self.client.post(
            "/auth/register",
            data={
                "username": "market-user",
                "email": "another@example.com",
                "password": "another-long-test-password",
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(db.session.query(User).count(), 1)

    def test_login_dashboard_and_logout(self) -> None:
        user = User(username="market-user", email="market@example.com")
        user.set_password("a-very-long-test-password")
        db.session.add(user)
        db.session.commit()

        self.assertEqual(self.client.get("/dashboard").status_code, 302)
        response = self.client.post(
            "/auth/login",
            data={
                "identifier": "MARKET-USER",
                "password": "a-very-long-test-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/dashboard")
        self.assertEqual(self.client.get("/dashboard").status_code, 200)
        self.assertTrue(db.session.query(ActivityLog).filter_by(action="auth.login", user_id=user.id).first())

        response = self.client.post("/auth/logout")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(db.session.query(ActivityLog).filter_by(action="auth.logout", user_id=user.id).first())
        self.assertEqual(self.client.get("/dashboard").status_code, 302)

    def test_csrf_protects_auth_post_requests(self) -> None:
        self.app.config["WTF_CSRF_ENABLED"] = True
        response = self.client.post(
            "/auth/login",
            data={"identifier": "nobody", "password": "a-very-long-password"},
        )
        self.assertEqual(response.status_code, 400)

    def test_registration_requires_fields_and_enforces_password_length(self) -> None:
        response = self.client.post(
            "/auth/register",
            data={"username": "", "email": "invalid", "password": "short"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(db.session.query(User).count(), 0)

    def test_safe_redirect_rejects_external_next_url(self) -> None:
        user = User(username="market-user", email="market@example.com")
        user.set_password("a-very-long-test-password")
        db.session.add(user)
        db.session.commit()
        response = self.client.post(
            "/auth/login?next=https://example.invalid",
            data={
                "identifier": "market-user",
                "password": "a-very-long-test-password",
            },
        )
        self.assertEqual(response.location, "/dashboard")


if __name__ == "__main__":
    unittest.main()
