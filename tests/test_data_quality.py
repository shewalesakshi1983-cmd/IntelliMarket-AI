"""Data quality engine and cleaning workflow tests with isolated storage."""

import io
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import pandas as pd
from flask import g

from app import create_app
from app.data_quality.engine import (
    CleaningValidationError,
    clean_dataframe,
    compare_profiles,
    profile_dataframe,
)
from app.data_quality.services import export_dataframe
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


class QualityTestConfig(Config):
    SECRET_KEY = "test-only-quality-signing-key"
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    SQLALCHEMY_ENGINE_OPTIONS = {}
    MAX_DATASET_UPLOAD_BYTES = 64 * 1024
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024


class HiddenInputParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.inputs: dict[str, str] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "input":
            return
        attributes = dict(attrs)
        name = attributes.get("name")
        value = attributes.get("value")
        if name and value is not None:
            self.inputs[name] = value


class DataQualityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        config = type(
            "TemporaryQualityConfig",
            (QualityTestConfig,),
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
        self.workspace = self._create_workspace(self.owner, "Quality workspace")
        self.other_user = self._create_user("other")
        self.other_workspace = self._create_workspace(
            self.other_user,
            "Private workspace",
        )
        self._login(self.owner)

    def tearDown(self) -> None:
        db.session.remove()
        db.drop_all()
        self.context.pop()
        self.temp_dir.cleanup()

    def test_spreadsheet_exports_neutralize_formula_text(self) -> None:
        from openpyxl import load_workbook
        frame = pd.DataFrame({"=header": ["=1+1", " +SUM(A1:A2)", "normal", -4]})
        csv_payload = export_dataframe(frame, "csv", spreadsheet_safe=True).decode("utf-8")
        self.assertIn("'=1+1", csv_payload)
        self.assertIn("' +SUM(A1:A2)", csv_payload)
        self.assertIn("-4", csv_payload)
        xlsx_payload = export_dataframe(frame, "xlsx")
        workbook = load_workbook(io.BytesIO(xlsx_payload), data_only=False)
        sheet = workbook.active
        self.assertEqual(sheet["A1"].data_type, "s")
        self.assertEqual(sheet["A1"].value, "=header")
        self.assertEqual(sheet["A2"].data_type, "s")
        self.assertEqual(sheet["A2"].value, "=1+1")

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

    def _store_dataset(
        self,
        frame: pd.DataFrame,
        owner: User | None = None,
        workspace: Workspace | None = None,
        extension: str = "csv",
    ) -> tuple[Dataset, bytes]:
        owner = owner or self.owner
        workspace = workspace or self.workspace
        if extension == "csv":
            payload = frame.to_csv(index=False).encode("utf-8")
        else:
            buffer = io.BytesIO()
            frame.to_excel(buffer, index=False, engine="openpyxl")
            payload = buffer.getvalue()
        storage_key = f"{len(db.session.query(Dataset).all()) + 1:032x}.{extension}"
        (Path(self.temp_dir.name) / storage_key).write_bytes(payload)
        dataset = Dataset(
            workspace_id=workspace.id,
            uploaded_by_id=owner.id,
            name="Source dataset",
            original_filename=f"source.{extension}",
            storage_key=storage_key,
            file_format=extension,
            file_size_bytes=len(payload),
            row_count=len(frame),
        )
        db.session.add(dataset)
        db.session.commit()
        return dataset, payload

    def _preview_and_apply(
        self,
        dataset: Dataset,
        options: dict[str, object],
    ):
        response = self.client.post(
            f"/datasets/{dataset.id}/quality",
            data={**options, "preview": "Preview changes"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"REVIEW BEFORE APPLYING", response.data)

        parser = HiddenInputParser()
        parser.feed(response.get_data(as_text=True))
        post_data = {
            "preview_token": parser.inputs["preview_token"],
            "missing_strategy": str(options.get("missing_strategy", "none")),
            "fill_value": str(options.get("fill_value", "")),
            "conversion_type": str(options.get("conversion_type", "none")),
            "output_format": str(options.get("output_format", "csv")),
        }
        for column in options.get("columns", []):
            post_data.setdefault("columns", []).append(column)
        if options.get("remove_duplicates"):
            post_data["remove_duplicates"] = "y"
        return self.client.post(
            f"/datasets/{dataset.id}/quality/apply",
            data=post_data,
        )

    def test_profile_missing_percentages_and_text_numeric_type_issue(self) -> None:
        profile = profile_dataframe(
            pd.DataFrame(
                {
                    "amount": [1.0, np.nan, 3.0, 3.0],
                    "text_number": ["1", "invalid", "2", None],
                }
            )
        )
        amount = next(column for column in profile["columns"] if column["name"] == "amount")
        text_number = next(
            column for column in profile["columns"] if column["name"] == "text_number"
        )
        self.assertEqual(amount["missing_count"], 1)
        self.assertEqual(amount["missing_percent"], 25.0)
        self.assertEqual(text_number["inferred_type"], "mixed")
        self.assertIn("numeric", text_number["type_issue"])

    def test_duplicate_detection_and_removal(self) -> None:
        frame = pd.DataFrame({"value": [1, 1, 2]})
        self.assertEqual(profile_dataframe(frame)["duplicate_rows"], 1)
        cleaned = clean_dataframe(
            frame,
            columns=[],
            remove_duplicates=True,
            missing_strategy="none",
            fill_value="",
            conversion_type="none",
        )
        self.assertEqual(len(cleaned), 2)

    def test_missing_value_median_fill_and_selected_columns(self) -> None:
        frame = pd.DataFrame({"value": [1.0, np.nan, 3.0], "note": ["a", None, "c"]})
        cleaned = clean_dataframe(
            frame,
            columns=["value"],
            remove_duplicates=False,
            missing_strategy="median",
            fill_value="",
            conversion_type="none",
        )
        self.assertEqual(cleaned["value"].tolist(), [1.0, 2.0, 3.0])
        self.assertTrue(cleaned["note"].isna().iloc[1])

    def test_safe_type_conversion_and_invalid_integer_rejection(self) -> None:
        converted = clean_dataframe(
            pd.DataFrame({"value": ["1", "2"]}),
            columns=["value"],
            remove_duplicates=False,
            missing_strategy="none",
            fill_value="",
            conversion_type="integer",
        )
        self.assertEqual(str(converted["value"].dtype), "Int64")
        with self.assertRaises(CleaningValidationError):
            clean_dataframe(
                pd.DataFrame({"value": ["1", "2.5"]}),
                columns=["value"],
                remove_duplicates=False,
                missing_strategy="none",
                fill_value="",
                conversion_type="integer",
            )

    def test_iqr_outlier_detection(self) -> None:
        profile = profile_dataframe(
            pd.DataFrame({"amount": [10, 10, 10, 10, 1000]})
        )
        amount = profile["columns"][0]
        self.assertEqual(amount["outlier_count"], 1)
        self.assertEqual(amount["outlier_percent"], 20.0)

    def test_cleaned_csv_is_new_dataset_and_source_is_unchanged(self) -> None:
        dataset, original_payload = self._store_dataset(
            pd.DataFrame({"amount": [10.0, np.nan, 100.0, 100.0]})
        )
        response = self._preview_and_apply(
            dataset,
            {
                "columns": ["amount"],
                "remove_duplicates": "y",
                "missing_strategy": "median",
                "fill_value": "",
                "conversion_type": "none",
                "output_format": "csv",
            },
        )
        self.assertEqual(response.status_code, 302)

        db.session.refresh(dataset)
        self.assertEqual(
            (Path(self.temp_dir.name) / dataset.storage_key).read_bytes(),
            original_payload,
        )
        copies = db.session.query(Dataset).filter(
            Dataset.metadata_json.is_not(None)
        ).all()
        cleaned_dataset = next(
            item for item in copies if item.metadata_json.get("derived_from_dataset_id") == dataset.id
        )
        self.assertEqual(cleaned_dataset.file_format, "csv")
        cleaned_frame = pd.read_csv(Path(self.temp_dir.name) / cleaned_dataset.storage_key)
        self.assertEqual(cleaned_frame["amount"].tolist(), [10.0, 100.0])

    def test_cleaned_excel_export(self) -> None:
        dataset, _ = self._store_dataset(pd.DataFrame({"name": ["A", "A"]}))
        response = self._preview_and_apply(
            dataset,
            {
                "columns": ["name"],
                "remove_duplicates": "y",
                "missing_strategy": "none",
                "fill_value": "",
                "conversion_type": "none",
                "output_format": "xlsx",
            },
        )
        self.assertEqual(response.status_code, 302)
        cleaned_dataset = (
            db.session.query(Dataset)
            .filter(Dataset.metadata_json.is_not(None))
            .one()
        )
        self.assertEqual(cleaned_dataset.file_format, "xlsx")
        cleaned_frame = pd.read_excel(Path(self.temp_dir.name) / cleaned_dataset.storage_key)
        self.assertEqual(cleaned_frame["name"].tolist(), ["A"])

    def test_cleaning_preview_is_required_and_bound_to_owned_source(self) -> None:
        dataset, _ = self._store_dataset(pd.DataFrame({"value": [1, 1]}))
        direct_apply = self.client.post(
            f"/datasets/{dataset.id}/quality/apply",
            data={
                "columns": ["value"],
                "remove_duplicates": "y",
                "missing_strategy": "none",
                "conversion_type": "none",
                "output_format": "csv",
            },
        )
        self.assertEqual(direct_apply.status_code, 302)
        self.assertEqual(db.session.query(Dataset).count(), 1)

        foreign_dataset, _ = self._store_dataset(
            pd.DataFrame({"value": [1]}),
            owner=self.other_user,
            workspace=self.other_workspace,
        )
        self.assertEqual(
            self.client.get(f"/datasets/{foreign_dataset.id}/quality").status_code,
            404,
        )

    def test_column_statistics(self) -> None:
        profile = profile_dataframe(pd.DataFrame({"amount": [10, 20, 30]}))
        amount = profile["columns"][0]
        self.assertEqual(amount["count"], 3)
        self.assertEqual(amount["mean"], 20.0)
        self.assertEqual(amount["median"], 20.0)
        self.assertEqual(amount["standard_deviation"], 10.0)
        self.assertEqual(amount["minimum"], 10.0)
        self.assertEqual(amount["maximum"], 30.0)
        self.assertEqual(amount["unique_values"], 3)
        self.assertEqual(amount["inferred_type"], "numeric")
        self.assertEqual(amount["missing_percent"], 0.0)

    def test_all_missing_value_strategies_and_column_selection(self) -> None:
        frame = pd.DataFrame(
            {
                "value": [1.0, np.nan, 3.0, 3.0],
                "label": ["red", None, "red", "blue"],
            }
        )
        mean_filled = clean_dataframe(
            pd.DataFrame({"value": [1.0, np.nan, 3.0], "label": ["red", None, "blue"]}),
            columns=["value"],
            remove_duplicates=False,
            missing_strategy="mean",
            fill_value="",
            conversion_type="none",
        )
        self.assertEqual(mean_filled["value"].tolist(), [1.0, 2.0, 3.0])
        self.assertTrue(pd.isna(mean_filled["label"].iloc[1]))

        mode_filled = clean_dataframe(
            frame,
            columns=["label"],
            remove_duplicates=False,
            missing_strategy="mode",
            fill_value="",
            conversion_type="none",
        )
        self.assertEqual(mode_filled["label"].tolist(), ["red", "red", "red", "blue"])

        constant_filled = clean_dataframe(
            frame,
            columns=["label"],
            remove_duplicates=False,
            missing_strategy="constant",
            fill_value="unknown",
            conversion_type="none",
        )
        self.assertEqual(constant_filled["label"].iloc[1], "unknown")

        dropped = clean_dataframe(
            frame,
            columns=["value"],
            remove_duplicates=False,
            missing_strategy="drop_rows",
            fill_value="",
            conversion_type="none",
        )
        self.assertEqual(dropped["value"].tolist(), [1.0, 3.0, 3.0])
        self.assertEqual(len(dropped), 3)

        integer_mean = clean_dataframe(
            pd.DataFrame({"value": pd.Series([1, pd.NA, 2], dtype="Int64")}),
            columns=["value"],
            remove_duplicates=False,
            missing_strategy="mean",
            fill_value="",
            conversion_type="none",
        )
        self.assertEqual(integer_mean["value"].tolist(), [1.0, 1.5, 2.0])

        with self.assertRaises(CleaningValidationError):
            clean_dataframe(
                frame,
                columns=["label"],
                remove_duplicates=False,
                missing_strategy="mean",
                fill_value="",
                conversion_type="none",
            )
        with self.assertRaises(CleaningValidationError):
            clean_dataframe(
                frame,
                columns=["label"],
                remove_duplicates=False,
                missing_strategy="constant",
                fill_value="",
                conversion_type="none",
            )
        with self.assertRaises(CleaningValidationError):
            clean_dataframe(
                frame,
                columns=["missing"],
                remove_duplicates=True,
                missing_strategy="none",
                fill_value="",
                conversion_type="none",
            )

    def test_boolean_and_datetime_conversion_reject_invalid_values(self) -> None:
        converted = clean_dataframe(
            pd.DataFrame(
                {
                    "flag": ["yes", "no", None],
                    "when": ["2024-01-02", "2024-03-04", None],
                }
            ),
            columns=["flag", "when"],
            remove_duplicates=False,
            missing_strategy="none",
            fill_value="",
            conversion_type="none",
        )
        flags = clean_dataframe(
            converted[["flag"]],
            columns=["flag"],
            remove_duplicates=False,
            missing_strategy="none",
            fill_value="",
            conversion_type="boolean",
        )
        dates = clean_dataframe(
            converted[["when"]],
            columns=["when"],
            remove_duplicates=False,
            missing_strategy="none",
            fill_value="",
            conversion_type="datetime",
        )
        self.assertEqual(str(flags["flag"].dtype), "boolean")
        self.assertEqual(flags["flag"].tolist()[:2], [True, False])
        self.assertTrue(pd.isna(flags["flag"].iloc[2]))
        self.assertTrue(is_datetime(dates["when"].dtype))
        self.assertTrue(pd.isna(dates["when"].iloc[2]))

        with self.assertRaises(CleaningValidationError):
            clean_dataframe(
                pd.DataFrame({"flag": ["yes", "maybe"]}),
                columns=["flag"],
                remove_duplicates=False,
                missing_strategy="none",
                fill_value="",
                conversion_type="boolean",
            )
        with self.assertRaises(CleaningValidationError):
            clean_dataframe(
                pd.DataFrame({"when": ["2024-01-02", "not-a-date"]}),
                columns=["when"],
                remove_duplicates=False,
                missing_strategy="none",
                fill_value="",
                conversion_type="datetime",
            )

    def test_before_and_after_comparison_summarizes_cleaning(self) -> None:
        before = profile_dataframe(pd.DataFrame({"value": [1, 1, None]}))
        cleaned = clean_dataframe(
            pd.DataFrame({"value": [1.0, 1.0, np.nan]}),
            columns=["value"],
            remove_duplicates=True,
            missing_strategy="drop_rows",
            fill_value="",
            conversion_type="none",
        )
        after = profile_dataframe(cleaned)
        comparison = compare_profiles(before, after)
        self.assertEqual(comparison["rows_before"], 3)
        self.assertEqual(comparison["rows_after"], 1)
        self.assertGreaterEqual(comparison["missing_resolved"], 1)
        self.assertEqual(comparison["duplicates_removed"], 1)
        self.assertTrue(comparison["summary_points"])
        self.assertIn("overview", comparison["chart_data"])

    def test_csv_and_excel_profiles_previews_and_exports_keep_original(self) -> None:
        csv_dataset, csv_payload = self._store_dataset(
            pd.DataFrame({"amount": [10, 20, 20]}),
            extension="csv",
        )
        csv_dataset.name = "Sales extract"
        db.session.commit()
        excel_dataset, excel_payload = self._store_dataset(
            pd.DataFrame({"region": ["North", "South"]}),
            extension="xlsx",
        )

        csv_page = self.client.get(f"/datasets/{csv_dataset.id}/quality")
        self.assertEqual(csv_page.status_code, 200)
        self.assertIn(b"Sales extract", csv_page.data)
        self.assertIn(b"Std. dev.", csv_page.data)
        self.assertIn(b"Export CSV", csv_page.data)
        self.assertIn(b"Export Excel", csv_page.data)
        self.assertIn(b"Dataset preview", csv_page.data)
        self.assertIn(b"10", csv_page.data)

        excel_page = self.client.get(f"/datasets/{excel_dataset.id}/quality")
        self.assertEqual(excel_page.status_code, 200)
        self.assertIn(b"region", excel_page.data)
        self.assertIn(b"North", excel_page.data)

        csv_export = self.client.get(f"/datasets/{csv_dataset.id}/quality/export/csv")
        self.assertEqual(csv_export.status_code, 200)
        self.assertEqual(csv_export.mimetype, "text/csv")
        self.assertEqual(pd.read_csv(io.BytesIO(csv_export.data))["amount"].tolist(), [10, 20, 20])

        excel_export = self.client.get(
            f"/datasets/{csv_dataset.id}/quality/export/xlsx"
        )
        self.assertEqual(excel_export.status_code, 200)
        self.assertIn("spreadsheetml", excel_export.mimetype)
        exported_frame = pd.read_excel(io.BytesIO(excel_export.data))
        self.assertEqual(exported_frame["amount"].tolist(), [10, 20, 20])
        self.assertEqual(
            (Path(self.temp_dir.name) / csv_dataset.storage_key).read_bytes(),
            csv_payload,
        )
        self.assertEqual(
            (Path(self.temp_dir.name) / excel_dataset.storage_key).read_bytes(),
            excel_payload,
        )
        self.assertEqual(
            self.client.get(f"/datasets/{csv_dataset.id}/quality/export/xls").status_code,
            400,
        )

    def test_selection_page_lists_only_owned_datasets(self) -> None:
        owned, _ = self._store_dataset(pd.DataFrame({"sku": ["A"]}))
        owned.name = "Owned catalog"
        foreign, _ = self._store_dataset(
            pd.DataFrame({"sku": ["B"]}),
            owner=self.other_user,
            workspace=self.other_workspace,
        )
        foreign.name = "Secret catalog"
        db.session.commit()

        page = self.client.get("/data-quality")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Choose a dataset", page.data)
        self.assertIn(b"Owned catalog", page.data)
        self.assertNotIn(b"Secret catalog", page.data)

        filtered = self.client.get(
            f"/data-quality?workspace_id={self.workspace.id}&kind=original&q=Owned"
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertIn(b"Owned catalog", filtered.data)
        self.assertEqual(
            self.client.get(
                f"/data-quality?workspace_id={self.other_workspace.id}"
            ).status_code,
            404,
        )
        self.assertEqual(self.client.get("/data-quality?kind=draft").status_code, 400)

    def test_unauthenticated_and_foreign_export_are_denied(self) -> None:
        dataset, _ = self._store_dataset(pd.DataFrame({"value": [1]}))
        foreign, _ = self._store_dataset(
            pd.DataFrame({"value": [2]}),
            owner=self.other_user,
            workspace=self.other_workspace,
        )
        self.assertEqual(
            self.client.get(f"/datasets/{foreign.id}/quality/export/csv").status_code,
            404,
        )
        self.assertEqual(
            self.client.get(f"/datasets/{foreign.id}/quality/export/xlsx").status_code,
            404,
        )

        anonymous_client = self.app.test_client()
        g.pop("_login_user", None)
        for path in (
            "/data-quality",
            f"/datasets/{dataset.id}/quality",
            f"/datasets/{dataset.id}/quality/export/csv",
        ):
            response = anonymous_client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn("/auth/login", response.headers["Location"])


def is_datetime(dtype) -> bool:
    return pd.api.types.is_datetime64_any_dtype(dtype)


if __name__ == "__main__":
    unittest.main()
