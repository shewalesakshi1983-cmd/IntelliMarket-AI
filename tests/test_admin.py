"""Isolated Admin RBAC, account safety, audit, and CSRF coverage."""
import unittest

from flask import g

from app import create_app
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from config import Config
from database import db


class AdminConfig(Config):
    SECRET_KEY = "test-admin-key"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app(AdminConfig)
        self.client = self.app.test_client()
        self.ctx = self.app.app_context(); self.ctx.push()
        db.metadata.create_all(bind=db.engine, tables=[User.__table__, Workspace.__table__, Dataset.__table__,
            AnalysisHistory.__table__, Report.__table__, ActivityLog.__table__])
        self.admin = self._user("admin", role="admin")
        self.user = self._user("regular")

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.ctx.pop()

    @staticmethod
    def _user(name, role="user"):
        user = User(username=name, email=f"{name}@example.com", role=role)
        user.set_password("test-password")
        db.session.add(user); db.session.commit()
        return user

    def _login(self, user):
        with self.client.session_transaction() as session:
            session["_user_id"] = str(user.id); session["_fresh"] = True

    def test_admin_allowed_regular_user_denied_and_mutations_protected(self):
        anonymous = self.app.test_client()
        response = anonymous.get("/admin/")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(db.session.query(ActivityLog).filter_by(action="security.admin_unauthenticated").first())
        g.pop("_login_user", None)
        self._login(self.admin)
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertEqual(self.client.get("/admin/users").status_code, 200)
        self.assertEqual(self.client.get(f"/admin/users/{self.user.id}").status_code, 200)
        self.assertEqual(self.client.get("/admin/audit").status_code, 200)
        self.assertEqual(self.client.get("/admin/security").status_code, 200)
        g.pop("_login_user", None)
        self._login(self.user)
        self.assertEqual(self.client.get("/admin/").status_code, 403)
        self.assertEqual(self.client.post(f"/admin/users/{self.admin.id}/role", data={"role":"user"}).status_code, 403)
        db.session.refresh(self.admin)
        self.assertEqual(self.admin.role, "admin")
        self.assertTrue(db.session.query(ActivityLog).filter_by(action="security.admin_denied").first())

    def test_every_admin_endpoint_rejects_regular_users(self):
        from flask import g
        self._login(self.user)
        requests = [
            ("GET", "/admin/", None), ("GET", "/admin/users", None),
            ("GET", f"/admin/users/{self.admin.id}", None), ("POST", f"/admin/users/{self.admin.id}/status", {"operation":"deactivate"}),
            ("POST", f"/admin/users/{self.admin.id}/role", {"role":"user"}),
            ("GET", "/admin/audit", None), ("GET", "/admin/security", None),
        ]
        for method, path, data in requests:
            g.pop("_login_user", None)
            response = self.client.open(path, method=method, data=data)
            self.assertEqual(response.status_code, 403, f"{method} {path} escaped admin authorization")
        db.session.refresh(self.admin)
        self.assertTrue(self.admin.is_active)
        self.assertEqual(self.admin.role, "admin")

    def test_role_updates_are_audited_and_public_registration_cannot_choose_admin(self):
        self._login(self.admin)
        response = self.client.post(f"/admin/users/{self.user.id}/role", data={"role":"admin"})
        self.assertEqual(response.status_code, 302)
        db.session.refresh(self.user)
        self.assertEqual(self.user.role, "admin")
        event = db.session.query(ActivityLog).filter_by(action="admin.role_changed").one()
        self.assertEqual(event.details_json["previous_role"], "user")
        g.pop("_login_user", None)
        anon = self.app.test_client()
        response = anon.post("/auth/register", data={"username":"public","email":"public@example.com",
            "password":"long-enough-password","role":"admin"})
        self.assertEqual(response.status_code, 302)
        created = db.session.query(User).filter_by(username="public").one()
        self.assertEqual(created.role, "user")
        self.assertTrue(db.session.query(ActivityLog).filter_by(action="auth.registration", user_id=created.id).one())

    def test_last_active_admin_and_self_access_are_protected(self):
        self._login(self.admin)
        status = self.client.post(f"/admin/users/{self.admin.id}/status", data={"operation":"deactivate"})
        self.assertEqual(status.status_code, 302)
        db.session.refresh(self.admin); self.assertTrue(self.admin.is_active)
        role = self.client.post(f"/admin/users/{self.admin.id}/role", data={"role":"user"})
        self.assertEqual(role.status_code, 302)
        db.session.refresh(self.admin); self.assertEqual(self.admin.role, "admin")
        deactivate_other = self.client.post(f"/admin/users/{self.user.id}/status", data={"operation":"deactivate"})
        self.assertEqual(deactivate_other.status_code, 302)
        db.session.refresh(self.user); self.assertFalse(self.user.is_active)

    def test_failed_authentication_is_audited_without_raw_identifier(self):
        response = self.client.post("/auth/login", data={"identifier":"private@example.com","password":"wrong"})
        self.assertEqual(response.status_code, 401)
        event = db.session.query(ActivityLog).filter_by(action="auth.login_failed").one()
        details = event.details_json
        self.assertNotIn("private@example.com", str(details))
        self.assertNotIn("password", str(details).lower())
        self.assertIn("account_fingerprint", details)

    def test_login_attempts_are_rate_limited(self):
        for _ in range(10):
            response = self.client.post("/auth/login", data={"identifier":"guess@example.com","password":"wrong"})
            self.assertEqual(response.status_code, 401)
        response = self.client.post("/auth/login", data={"identifier":"guess@example.com","password":"wrong"})
        self.assertEqual(response.status_code, 429)
        self.assertTrue(db.session.query(ActivityLog).filter_by(action="security.login_rate_limited").first())

    def test_csrf_blocks_admin_mutation(self):
        self.app.config["WTF_CSRF_ENABLED"] = True
        self._login(self.admin)
        response = self.client.post(f"/admin/users/{self.user.id}/status", data={"operation":"deactivate"})
        self.assertEqual(response.status_code, 400)

    def test_inactive_session_is_rejected_by_user_loader(self):
        self._login(self.user)
        self.user.is_active = False; db.session.commit()
        g.pop("_login_user", None)
        self.assertEqual(self.client.get("/dashboard").status_code, 302)

    def test_first_admin_bootstrap_is_cli_only_and_one_time(self):
        self.admin.role = "user"; db.session.commit()
        result = self.app.test_cli_runner().invoke(args=["admin-promote-first", self.admin.email])
        self.assertEqual(result.exit_code, 0, result.output)
        db.session.refresh(self.admin); self.assertEqual(self.admin.role, "admin")
        blocked = self.app.test_cli_runner().invoke(args=["admin-promote-first", self.user.email])
        self.assertNotEqual(blocked.exit_code, 0)
        db.session.refresh(self.user); self.assertEqual(self.user.role, "user")


if __name__ == "__main__": unittest.main()
