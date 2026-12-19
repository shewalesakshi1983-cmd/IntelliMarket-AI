"""Reusable data quality, versioning, export, and audit services."""

from __future__ import annotations

import io
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from flask import current_app
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.utils import secure_filename

from database import db

from ..data_hub.files import dataset_path, storage_root
from ..models import ActivityLog, Dataset, Workspace
from .engine import CleaningValidationError, dataframe_schema


def list_accessible_datasets(
    user_id: int,
    *,
    workspace_id: int | None = None,
    search: str = "",
    kind: str = "all",
) -> tuple[list[Workspace], list[Dataset]]:
    """Return owned workspaces and accessible datasets matching optional filters."""
    workspaces_stmt = (
        select(Workspace)
        .where(Workspace.owner_id == user_id)
        .order_by(Workspace.name.asc(), Workspace.id.asc())
    )
    owned_workspaces = list(db.session.execute(workspaces_stmt).scalars().all())

    datasets_stmt = (
        select(Dataset)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(
            Workspace.owner_id == user_id,
            Dataset.uploaded_by_id == user_id,
        )
    )
    if workspace_id is not None:
        datasets_stmt = datasets_stmt.where(Dataset.workspace_id == workspace_id)
    if search:
        datasets_stmt = datasets_stmt.where(
            or_(
                Dataset.name.ilike(f"%{search}%"),
                Dataset.original_filename.ilike(f"%{search}%"),
            )
        )
    datasets_stmt = datasets_stmt.order_by(Dataset.created_at.desc(), Dataset.id.desc())
    datasets = list(db.session.execute(datasets_stmt).scalars().all())

    if kind == "original":
        datasets = [
            item
            for item in datasets
            if not (item.metadata_json or {}).get("derived_from_dataset_id")
        ]
    elif kind == "cleaned":
        datasets = [
            item
            for item in datasets
            if bool((item.metadata_json or {}).get("derived_from_dataset_id"))
        ]

    return owned_workspaces, datasets


def spreadsheet_safe_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Copy a frame with formula-like text neutralized for spreadsheet software."""
    def neutralize(value):
        if isinstance(value, str) and re.match(r"^\s*[=+@-]", value):
            return "'" + value
        return value
    safe = frame.copy()
    safe.columns = [neutralize(value) for value in safe.columns]
    safe.index = safe.index.map(neutralize)
    for column in safe.columns:
        if pd.api.types.is_object_dtype(safe[column].dtype) or pd.api.types.is_string_dtype(safe[column].dtype):
            safe[column] = safe[column].map(neutralize)
    return safe


def export_dataframe(frame: pd.DataFrame, output_format: str, *, spreadsheet_safe: bool = False) -> bytes:
    """Serialize a DataFrame into CSV or Excel (.xlsx) bytes."""
    if output_format == "csv":
        exported = spreadsheet_safe_frame(frame) if spreadsheet_safe else frame
        return exported.to_csv(index=False).encode("utf-8")
    if output_format == "xlsx":
        excel_frame = frame.copy()
        for column in excel_frame.columns:
            if isinstance(excel_frame[column].dtype, pd.DatetimeTZDtype):
                excel_frame[column] = (
                    excel_frame[column].dt.tz_convert("UTC").dt.tz_localize(None)
                )
        buffer = io.BytesIO()
        excel_frame.to_excel(buffer, index=False, engine="openpyxl")
        # Keep formula-looking input as text without altering its literal value.
        from openpyxl import load_workbook
        buffer.seek(0)
        workbook = load_workbook(buffer)
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.data_type == "f":
                        cell.data_type = "s"
        safe_buffer = io.BytesIO(); workbook.save(safe_buffer)
        return safe_buffer.getvalue()
    raise CleaningValidationError("Select CSV or Excel as the output format.")


def safe_download_filename(dataset: Dataset, output_format: str) -> str:
    """Build a sanitized download filename for the requested export format."""
    stem = Path(secure_filename(dataset.original_filename or "")).stem or "dataset"
    return f"{stem[:220]}.{output_format}"


def _root_dataset_id(source: Dataset) -> int:
    metadata = source.metadata_json or {}
    root_id = metadata.get("root_dataset_id") or metadata.get("derived_from_dataset_id")
    if isinstance(root_id, int):
        return root_id
    return source.id


def _next_version_number(workspace_id: int, user_id: int, root_id: int) -> int:
    """Calculate the next sequential version number within a dataset lineage."""
    statement = select(Dataset).where(
        Dataset.workspace_id == workspace_id,
        Dataset.uploaded_by_id == user_id,
    )
    existing = db.session.execute(statement).scalars().all()
    max_version = 0
    for item in existing:
        meta = item.metadata_json or {}
        item_root = meta.get("root_dataset_id") or meta.get("derived_from_dataset_id")
        if item_root == root_id or meta.get("derived_from_dataset_id") == root_id:
            version = meta.get("version")
            if isinstance(version, int) and version > max_version:
                max_version = version
            else:
                max_version = max(max_version, 1)
    return max_version + 1


def _compact_profile_summary(profile: dict[str, Any]) -> dict[str, Any]:
    """Extract compact summary numbers safe to persist in JSON metadata."""
    return {
        "row_count": profile["row_count"],
        "column_count": profile["column_count"],
        "missing_values": profile["missing_values"],
        "missing_percent": profile.get("missing_percent", 0.0),
        "duplicate_rows": profile["duplicate_rows"],
        "duplicate_percent": profile.get("duplicate_percent", 0.0),
        "completeness_percent": profile.get("completeness_percent", 100.0),
        "type_issue_columns": profile.get("type_issue_columns", 0),
        "total_outliers": profile.get("total_outliers", 0),
        "quality_score": profile.get("quality_score", 100.0),
    }


def save_cleaned_dataset_version(
    source: Dataset,
    cleaned_frame: pd.DataFrame,
    *,
    user_id: int,
    options: dict[str, Any],
    before_profile: dict[str, Any],
    after_profile: dict[str, Any],
    comparison: dict[str, Any],
) -> Dataset:
    """Persist a cleaned dataset copy as a new version and log the operation."""
    extension = str(options["output_format"])
    try:
        payload = export_dataframe(cleaned_frame, extension)
    except (ValueError, OSError) as error:
        raise CleaningValidationError("The cleaned dataset could not be exported.") from error

    if len(payload) > current_app.config["MAX_DATASET_UPLOAD_BYTES"]:
        raise CleaningValidationError(
            "The cleaned export exceeds the configured file size limit."
        )

    root_id = _root_dataset_id(source)
    version = _next_version_number(source.workspace_id, user_id, root_id)

    storage_key = f"{uuid.uuid4().hex}.{extension}"
    root = storage_root()
    path = dataset_path(storage_key)
    try:
        root.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stored_file:
            stored_file.write(payload)
    except OSError as error:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            current_app.logger.error("Incomplete cleaned-file cleanup failed.")
        raise CleaningValidationError(
            "The cleaned dataset file could not be stored."
        ) from error

    source_stem = Path(secure_filename(source.original_filename)).stem or "dataset"
    if source_stem.endswith("_cleaned"):
        source_stem = source_stem[:-8] or "dataset"
    original_filename = f"{source_stem[:220]}_v{version}_cleaned.{extension}"

    base_name = source.name
    if " (cleaned" in base_name:
        base_name = base_name.split(" (cleaned", 1)[0]
    version_label = f" (cleaned v{version})"
    cleaned_name = f"{base_name[: 160 - len(version_label)]}{version_label}"

    options_metadata = {
        "columns": list(options["columns"]),
        "remove_duplicates": bool(options["remove_duplicates"]),
        "missing_strategy": str(options["missing_strategy"]),
        "fill_value": str(options["fill_value"]) if options["missing_strategy"] == "constant" else "",
        "conversion_type": str(options["conversion_type"]),
        "output_format": extension,
    }
    comparison_metadata = {
        "before": _compact_profile_summary(before_profile),
        "after": _compact_profile_summary(after_profile),
        "rows_removed": comparison["rows_removed"],
        "missing_resolved": comparison["missing_resolved"],
        "duplicates_removed": comparison["duplicates_removed"],
        "type_issues_resolved": comparison["type_issues_resolved"],
        "quality_score_delta": comparison["quality_score_delta"],
        "summary_points": comparison["summary_points"],
        "chart_data": comparison["chart_data"],
    }
    applied_at = datetime.now(timezone.utc).isoformat()

    cleaned_dataset = Dataset(
        workspace_id=source.workspace_id,
        uploaded_by_id=user_id,
        name=cleaned_name,
        description=f"Cleaned version v{version} of dataset #{source.id}; original preserved.",
        original_filename=original_filename,
        storage_key=storage_key,
        file_format=extension,
        file_size_bytes=len(payload),
        row_count=len(cleaned_frame),
        schema_json=dataframe_schema(cleaned_frame),
        metadata_json={
            "derived_from_dataset_id": source.id,
            "root_dataset_id": root_id,
            "version": version,
            "is_cleaned": True,
            "applied_at": applied_at,
            "cleaning_options": options_metadata,
            "comparison": comparison_metadata,
        },
    )
    db.session.add(cleaned_dataset)
    try:
        db.session.flush()
        audit_entry = ActivityLog(
            user_id=user_id,
            workspace_id=source.workspace_id,
            action="dataset.cleaned",
            entity_type="dataset",
            entity_id=str(cleaned_dataset.id),
            details_json={
                "source_dataset_id": source.id,
                "cleaned_dataset_id": cleaned_dataset.id,
                "root_dataset_id": root_id,
                "version": version,
                "cleaning_operation_count": len(options_metadata),
                "rows_before": before_profile["row_count"],
                "rows_after": after_profile["row_count"],
                "missing_before": before_profile["missing_values"],
                "missing_after": after_profile["missing_values"],
                "duplicates_before": before_profile["duplicate_rows"],
                "duplicates_after": after_profile["duplicate_rows"],
            },
        )
        db.session.add(audit_entry)
        db.session.commit()
    except SQLAlchemyError as error:
        db.session.rollback()
        try:
            path.unlink(missing_ok=True)
        except OSError:
            current_app.logger.error("Uncommitted cleaned-file cleanup failed.")
        current_app.logger.error("Cleaned dataset metadata could not be saved.")
        raise CleaningValidationError(
            "The cleaned dataset could not be saved."
        ) from error
    return cleaned_dataset


def dataset_lineage_and_history(dataset: Dataset, user_id: int) -> dict[str, Any]:
    """Return source/derived dataset versions and cleaning audit logs for an owned dataset."""
    meta = dataset.metadata_json or {}
    parent_id = meta.get("derived_from_dataset_id")
    root_id = _root_dataset_id(dataset)

    parent_dataset = None
    if isinstance(parent_id, int):
        parent_stmt = (
            select(Dataset)
            .join(Workspace, Dataset.workspace_id == Workspace.id)
            .where(
                Dataset.id == parent_id,
                Dataset.uploaded_by_id == user_id,
                Workspace.owner_id == user_id,
            )
        )
        parent_dataset = db.session.execute(parent_stmt).scalar_one_or_none()

    all_workspace_datasets_stmt = (
        select(Dataset)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(
            Dataset.workspace_id == dataset.workspace_id,
            Dataset.uploaded_by_id == user_id,
            Workspace.owner_id == user_id,
        )
        .order_by(Dataset.created_at.asc(), Dataset.id.asc())
    )
    workspace_datasets = list(db.session.execute(all_workspace_datasets_stmt).scalars().all())
    versions = []
    lineage_ids: set[int] = {dataset.id, root_id}
    if isinstance(parent_id, int):
        lineage_ids.add(parent_id)

    for item in workspace_datasets:
        item_meta = item.metadata_json or {}
        item_root = item_meta.get("root_dataset_id")
        item_parent = item_meta.get("derived_from_dataset_id")
        if (
            item.id == root_id
            or item_root == root_id
            or item_parent == dataset.id
            or item_parent == root_id
        ):
            versions.append(item)
            lineage_ids.add(item.id)

    logs_stmt = (
        select(ActivityLog)
        .where(
            ActivityLog.workspace_id == dataset.workspace_id,
            ActivityLog.user_id == user_id,
            ActivityLog.action == "dataset.cleaned",
        )
        .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc())
    )
    all_logs = db.session.execute(logs_stmt).scalars().all()
    cleaning_logs = [
        log
        for log in all_logs
        if (log.details_json or {}).get("source_dataset_id") in lineage_ids
        or (log.details_json or {}).get("cleaned_dataset_id") in lineage_ids
        or (log.details_json or {}).get("root_dataset_id") == root_id
    ]

    return {
        "parent_dataset": parent_dataset,
        "versions": versions,
        "cleaning_logs": cleaning_logs,
        "stored_comparison": meta.get("comparison"),
        "stored_options": meta.get("cleaning_options"),
        "version_number": meta.get("version"),
    }
