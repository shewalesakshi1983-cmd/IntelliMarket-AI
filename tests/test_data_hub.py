"""Dataset Data Hub tests using isolated SQLite and temporary file storage."""

import io
import tempfile
import unittest
from pathlib import Path

import pandas as pd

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


class DataHubTestConfig(Config):
    SECRET_KEY = "test-only-data-hub-signing-key"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    MAX_DATASET_UPLOAD_BYTES = 64 * 1024
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024


class DataHubTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        config = type(
            "TemporaryDataHubConfig",
            (DataHubTestConfig,),
            {"DATASET_UPLOAD_FOLDER": self.temp_dir.name},
        )
        self.app = create_app(config)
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
        self.workspace = self._create_workspace(self.owner, "Sales workspace")
        self.other_user = self._create_user("other")
        self.other_workspace = self._create_workspace(
            self.other_user,
            "Other workspace",
        )
        self._login(self.owner)

    def tearDown(self) -> None:
        db.session.remove()
        db.drop_all()
        self.context.pop()
        self.temp_dir.cleanup()

    def _create_user(self, username: str) -> User:
        user = User(email=f"{username}@example.com", username=username)
        user.set_password("test-password-not-used-for-auth")
        db.session.add(user)
        db.session.commit()
        return user

    def _create_workspace(self, owner: User, name: str) -> Workspace:
        workspace = Workspace(
            owner_id=owner.id,
            name=name,
            slug=name.lower().replace(" ", "-"),
        )
        db.session.add(workspace)
        db.session.commit()
        return workspace

    def _login(self, user: User) -> None:
        with self.client.session_transaction() as browser_session:
            browser_session["_user_id"] = str(user.id)
            browser_session["_fresh"] = True

    def _upload(self, filename: str, content: bytes, name: str = "Test dataset"):
        return self.client.post(
            f"/workspaces/{self.workspace.id}/datasets/upload",
            data={
                "name": name,
                "file": (io.BytesIO(content), filename),
            },
            content_type="multipart/form-data",
        )

    def _csv_bytes(self, rows: int = 3) -> bytes:
        frame = pd.DataFrame(
            {
                "region": [f"region-{index}" for index in range(rows)],
                "sales": [index * 10 for index in range(rows)],
            }
        )
        return frame.to_csv(index=False).encode("utf-8")

    def _xlsx_bytes(self) -> bytes:
        buffer = io.BytesIO()
        pd.DataFrame({"product": ["A", "B"], "quantity": [2, 5]}).to_excel(
            buffer,
            index=False,
        )
        return buffer.getvalue()

    def test_csv_upload_uses_generated_filename_and_safe_display_name(self) -> None:
        response = self._upload("../../outside.csv", self._csv_bytes(), "Regional sales")
        self.assertEqual(response.status_code, 302)

        dataset = db.session.query(Dataset).one()
        self.assertEqual(dataset.name, "Regional sales")
        self.assertEqual(dataset.file_format, "csv")
        self.assertEqual(dataset.row_count, 3)
        self.assertEqual(dataset.file_size_bytes, len(self._csv_bytes()))
        self.assertEqual(dataset.original_filename, "outside.csv")
        self.assertRegex(dataset.storage_key, r"^[a-f0-9]{32}\.csv$")
        stored_path = Path(self.temp_dir.name) / dataset.storage_key
        self.assertTrue(stored_path.is_file())
        self.assertEqual(dataset.workspace_id, self.workspace.id)
        self.assertEqual(dataset.uploaded_by_id, self.owner.id)
        event = db.session.query(ActivityLog).filter_by(action="dataset.uploaded", entity_id=str(dataset.id)).one()
        self.assertEqual(event.details_json["row_count"], 3)
        self.assertNotIn("Regional sales", str(event.details_json))

    def test_xlsx_upload_and_preview_first_twenty_rows(self) -> None:
        response = self._upload("sales.xlsx", self._xlsx_bytes(), "Excel sales")
        self.assertEqual(response.status_code, 302)
        dataset = db.session.query(Dataset).one()
        self.assertEqual(dataset.file_format, "xlsx")
        self.assertEqual(dataset.row_count, 2)

        response = self.client.get(f"/datasets/{dataset.id}/preview")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"product", response.data)
        self.assertIn(b"quantity", response.data)
        self.assertIn(b"first 20 shown", response.data)

    def test_preview_displays_at_most_twenty_rows(self) -> None:
        response = self._upload("many.csv", self._csv_bytes(25), "Many rows")
        self.assertEqual(response.status_code, 302)
        dataset = db.session.query(Dataset).one()

        response = self.client.get(f"/datasets/{dataset.id}/preview")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"region-19", response.data)
        self.assertNotIn(b"region-20", response.data)

    def test_invalid_extension_and_content_are_rejected(self) -> None:
        response = self._upload("program.exe", self._csv_bytes())
        self.assertEqual(response.status_code, 400)
        response = self._upload("fake.xlsx", b"not an Excel workbook")
        self.assertEqual(response.status_code, 400)
        response = self._upload("fake.xls", self._csv_bytes())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(db.session.query(Dataset).count(), 0)
        self.assertEqual(list(Path(self.temp_dir.name).glob("*")), [])

    def test_upload_size_limit_is_enforced(self) -> None:
        content = b"column\n" + b"x" * (70 * 1024)
        response = self._upload("large.csv", content)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(db.session.query(Dataset).count(), 0)

    def test_dataset_search_and_file_type_filter(self) -> None:
        self.assertEqual(self._upload("sales.csv", self._csv_bytes(), "Monthly sales").status_code, 302)
        self.assertEqual(self._upload("inventory.xlsx", self._xlsx_bytes(), "Stock table").status_code, 302)

        response = self.client.get(
            f"/workspaces/{self.workspace.id}/datasets?q=Monthly&file_type=csv"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Monthly sales", response.data)
        self.assertNotIn(b"Stock table", response.data)

    def test_download_and_delete_owned_dataset(self) -> None:
        self.assertEqual(self._upload("sales.csv", self._csv_bytes()).status_code, 302)
        dataset = db.session.query(Dataset).one()
        stored_path = Path(self.temp_dir.name) / dataset.storage_key

        response = self.client.get(f"/datasets/{dataset.id}/download")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self._csv_bytes())
        response.close()

        response = self.client.post(f"/datasets/{dataset.id}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.session.get(Dataset, dataset.id))
        self.assertTrue(db.session.query(ActivityLog).filter_by(action="dataset.deleted", entity_id=str(dataset.id)).first())
        self.assertFalse(stored_path.exists())

    def test_foreign_workspace_and_dataset_operations_are_denied(self) -> None:
        response = self.client.post(
            f"/workspaces/{self.other_workspace.id}/datasets/upload",
            data={
                "name": "Unauthorized",
                "file": (io.BytesIO(self._csv_bytes()), "private.csv"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 404)

        foreign_dataset = Dataset(
            workspace_id=self.other_workspace.id,
            uploaded_by_id=self.other_user.id,
            name="Private dataset",
            original_filename="private.csv",
            storage_key="a" * 32 + ".csv",
            file_format="csv",
            file_size_bytes=10,
        )
        db.session.add(foreign_dataset)
        db.session.commit()
        foreign_path = Path(self.temp_dir.name) / foreign_dataset.storage_key
        foreign_path.write_bytes(b"secret,data\n1,2\n")

        for method, path in (
            ("get", f"/datasets/{foreign_dataset.id}/preview"),
            ("get", f"/datasets/{foreign_dataset.id}/download"),
            ("post", f"/datasets/{foreign_dataset.id}/delete"),
        ):
            with self.subTest(method=method, path=path):
                response = getattr(self.client, method)(path)
                self.assertEqual(response.status_code, 404)
        self.assertIsNotNone(db.session.get(Dataset, foreign_dataset.id))
        self.assertTrue(foreign_path.exists())

    def test_unauthenticated_upload_is_redirected_to_login(self) -> None:
        with self.client.session_transaction() as browser_session:
            browser_session.clear()
        response = self.client.get(f"/workspaces/{self.workspace.id}/datasets")
        self.assertEqual(response.status_code, 302)


if __name__ == "__main__":
    unittest.main()
