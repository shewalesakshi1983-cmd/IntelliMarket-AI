"""Workspace CRUD and ownership tests using isolated SQLite storage."""

import unittest

from app import create_app
from app.models import (
    ActivityLog,
    AnalysisHistory,
    Dataset,
    Report,
    User,
    Workspace,
)
from config import Config
from database import db


class WorkspaceTestConfig(Config):
    SECRET_KEY = "test-only-workspace-signing-key"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}


class WorkspaceManagementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = create_app(WorkspaceTestConfig)
        self.client = self.app.test_client()
        self.context = self.app.app_context()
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
            ],
        )
        self.owner = self._create_user("owner")
        self.other_user = self._create_user("other")
        self._login(self.owner)

    def tearDown(self) -> None:
        db.session.remove()
        db.drop_all()
        self.context.pop()

    def _create_user(self, username: str) -> User:
        user = User(email=f"{username}@example.com", username=username)
        user.set_password("test-password-not-used-for-auth")
        db.session.add(user)
        db.session.commit()
        return user

    def _login(self, user: User) -> None:
        with self.client.session_transaction() as browser_session:
            browser_session["_user_id"] = str(user.id)
            browser_session["_fresh"] = True

    def _create_workspace(
        self,
        owner: User,
        name: str = "Market Research",
        slug: str = "market-research",
        description: str | None = "Research projects",
    ) -> Workspace:
        workspace = Workspace(
            owner_id=owner.id,
            name=name,
            slug=slug,
            description=description,
        )
        db.session.add(workspace)
        db.session.commit()
        return workspace

    def test_create_generates_owner_scoped_unique_slug(self) -> None:
        self._create_workspace(self.owner, slug="market-research")
        response = self.client.post(
            "/workspaces/new",
            data={"name": "Market Research", "description": "New description"},
        )
        self.assertEqual(response.status_code, 302)
        created = db.session.query(Workspace).filter_by(owner_id=self.owner.id).order_by(
            Workspace.id.desc()
        ).first()
        self.assertEqual(created.slug, "market-research-2")
        self.assertEqual(created.description, "New description")
        event = db.session.query(ActivityLog).filter_by(action="workspace.created", entity_id=str(created.id)).one()
        self.assertEqual(event.user_id, self.owner.id)

        other_workspace = self._create_workspace(
            self.other_user,
            slug="market-research",
        )
        self.assertEqual(other_workspace.slug, "market-research")

    def test_list_search_and_detail_are_owner_scoped(self) -> None:
        own = self._create_workspace(self.owner, name="Retail Trends")
        other = self._create_workspace(
            self.other_user,
            name="Retail Secret",
            slug="retail-secret",
        )

        response = self.client.get("/workspaces/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Retail Trends", response.data)
        self.assertNotIn(b"Retail Secret", response.data)

        response = self.client.get("/workspaces/?q=trends")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Retail Trends", response.data)
        self.assertNotIn(b"Retail Secret", response.data)

        response = self.client.get(f"/workspaces/{own.id}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(f"/workspaces/{other.id}").status_code, 404)

    def test_edit_updates_workspace_and_regenerates_slug(self) -> None:
        workspace = self._create_workspace(self.owner)
        response = self.client.post(
            f"/workspaces/{workspace.id}/edit",
            data={"name": "Updated Planning", "description": "Updated details"},
        )
        self.assertEqual(response.status_code, 302)
        db.session.refresh(workspace)
        self.assertEqual(workspace.name, "Updated Planning")
        self.assertEqual(workspace.slug, "updated-planning")
        self.assertEqual(workspace.description, "Updated details")

    def test_delete_requires_confirmation_and_removes_owned_workspace(self) -> None:
        workspace = self._create_workspace(self.owner)
        response = self.client.get(f"/workspaces/{workspace.id}/delete")
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(db.session.get(Workspace, workspace.id))

        response = self.client.post(f"/workspaces/{workspace.id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.session.get(Workspace, workspace.id))

    def test_workspace_with_dataset_cannot_be_deleted(self) -> None:
        workspace = self._create_workspace(self.owner)
        dataset = Dataset(
            workspace_id=workspace.id,
            uploaded_by_id=self.owner.id,
            name="Campaign data",
            original_filename="campaign.csv",
            storage_key="datasets/campaign.csv",
            file_format="csv",
        )
        db.session.add(dataset)
        db.session.commit()

        response = self.client.post(f"/workspaces/{workspace.id}/delete")
        self.assertEqual(response.status_code, 409)
        self.assertIsNotNone(db.session.get(Workspace, workspace.id))
        self.assertIsNotNone(db.session.get(Dataset, dataset.id))

    def test_other_user_cannot_edit_or_delete_workspace(self) -> None:
        workspace = self._create_workspace(self.other_user)
        response = self.client.post(
            f"/workspaces/{workspace.id}/edit",
            data={"name": "Hijacked", "description": "Not allowed"},
        )
        self.assertEqual(response.status_code, 404)
        response = self.client.post(f"/workspaces/{workspace.id}/delete")
        self.assertEqual(response.status_code, 404)
        db.session.refresh(workspace)
        self.assertEqual(workspace.name, "Market Research")

    def test_workspace_routes_require_authentication(self) -> None:
        with self.client.session_transaction() as browser_session:
            browser_session.clear()
        for path in (
            "/workspaces/",
            "/workspaces/new",
            "/workspaces/1",
            "/workspaces/1/edit",
            "/workspaces/1/delete",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 302)

    def test_blank_workspace_name_is_rejected(self) -> None:
        response = self.client.post(
            "/workspaces/new",
            data={"name": "   ", "description": ""},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(db.session.query(Workspace).count(), 0)


if __name__ == "__main__":
    unittest.main()
