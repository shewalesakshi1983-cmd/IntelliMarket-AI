"""Workspace-scoped dataset upload, preview, download, and deletion routes."""

from __future__ import annotations

import os
import uuid

import pandas as pd
from flask import abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.utils import secure_filename

from database import db

from ..models import Dataset, Workspace
from ..services.audit import write_audit
from . import data_hub
from .access import owned_dataset, owned_workspace
from .files import (
    ALLOWED_EXTENSIONS,
    DatasetFileError,
    dataset_path,
    preview_frame,
    storage_root,
    validate_upload,
)
from .forms import DatasetUploadForm


def _render_dataset_list(
    workspace: Workspace,
    form: DatasetUploadForm,
    search: str = "",
    file_type: str = "",
):
    """Render a workspace's owned datasets with the current filters."""
    statement = select(Dataset).where(
        Dataset.workspace_id == workspace.id,
        Dataset.uploaded_by_id == current_user.id,
    )
    if search:
        statement = statement.where(
            or_(
                Dataset.name.ilike(f"%{search}%"),
                Dataset.original_filename.ilike(f"%{search}%"),
            )
        )
    if file_type:
        statement = statement.where(Dataset.file_format == file_type)
    statement = statement.order_by(Dataset.created_at.desc(), Dataset.id.desc())
    datasets = db.session.execute(statement).scalars().all()
    return render_template(
        "data_hub/list.html",
        workspace=workspace,
        datasets=datasets,
        form=form,
        search=search,
        file_type=file_type,
        file_types=sorted(ALLOWED_EXTENSIONS),
    )


def _log_storage_error(message: str) -> None:
    """Log a fixed message without exposing submitted paths or file contents."""
    current_app.logger.error(message)


@data_hub.get("/workspaces/<int:workspace_id>/datasets")
@login_required
def workspace_datasets(workspace_id: int):
    """List and search datasets belonging to an owned workspace."""
    workspace = owned_workspace(workspace_id, current_user.id)
    search = request.args.get("q", "").strip()
    file_type = request.args.get("file_type", "").strip().lower()
    if file_type and file_type not in ALLOWED_EXTENSIONS:
        abort(400)
    return _render_dataset_list(
        workspace,
        DatasetUploadForm(),
        search=search,
        file_type=file_type,
    )


@data_hub.post("/workspaces/<int:workspace_id>/datasets/upload")
@login_required
def upload_dataset(workspace_id: int):
    """Validate and save an uploaded CSV or Excel file to a user's workspace."""
    workspace = owned_workspace(workspace_id, current_user.id)
    form = DatasetUploadForm()
    if not form.validate_on_submit():
        return _render_dataset_list(workspace, form), 400

    name = form.name.data.strip()
    if not name:
        form.name.errors.append("Enter a dataset name.")
        return _render_dataset_list(workspace, form), 400

    uploaded_file = form.file.data
    try:
        extension, payload, frame = validate_upload(uploaded_file)
    except DatasetFileError as error:
        flash(str(error), "error")
        return _render_dataset_list(workspace, form), 400

    safe_original_name = secure_filename(uploaded_file.filename or "")
    safe_original_name = safe_original_name[:255] or f"dataset.{extension}"
    storage_key = f"{uuid.uuid4().hex}.{extension}"
    root = storage_root()
    path = root / storage_key

    try:
        root.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stored_file:
            stored_file.write(payload)
    except OSError:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            _log_storage_error("Incomplete dataset upload cleanup failed.")
        _log_storage_error("Dataset file could not be stored.")
        flash("The file could not be stored. Please try again.", "error")
        return _render_dataset_list(workspace, form), 500

    schema = {
        "columns": [
            {"name": str(column), "dtype": str(dtype)}
            for column, dtype in zip(frame.columns, frame.dtypes)
        ]
    }
    dataset = Dataset(
        workspace_id=workspace.id,
        uploaded_by_id=current_user.id,
        name=name,
        original_filename=safe_original_name,
        storage_key=storage_key,
        file_format=extension,
        file_size_bytes=len(payload),
        row_count=len(frame),
        schema_json=schema,
    )
    db.session.add(dataset)
    try:
        db.session.flush()
        write_audit("dataset.uploaded", actor_id=current_user.id,
                    entity_type="dataset", entity_id=dataset.id, workspace_id=workspace.id,
                    details={"file_format": extension, "row_count": len(frame), "file_size_bytes": len(payload)})
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        try:
            path.unlink(missing_ok=True)
        except OSError:
            _log_storage_error("Uncommitted dataset file cleanup failed.")
        _log_storage_error("Dataset metadata could not be saved.")
        flash("The dataset could not be saved. Please try again.", "error")
        return _render_dataset_list(workspace, form), 500

    flash("Dataset uploaded successfully.", "success")
    return redirect(url_for("data_hub.workspace_datasets", workspace_id=workspace.id))


@data_hub.get("/datasets/<int:dataset_id>/preview")
@login_required
def preview_dataset(dataset_id: int):
    """Display the first 20 rows of an owned dataset."""
    dataset = owned_dataset(dataset_id, current_user.id)
    try:
        path = dataset_path(dataset.storage_key)
        frame = preview_frame(path, dataset.file_format)
    except FileNotFoundError:
        abort(404)
    except (OSError, DatasetFileError):
        flash("The stored dataset is unavailable or invalid.", "error")
        return redirect(
            url_for("data_hub.workspace_datasets", workspace_id=dataset.workspace_id)
        )

    frame = frame.astype(object).where(pd.notna(frame), "")
    columns = [str(column) for column in frame.columns]
    rows = [[str(value) for value in row] for row in frame.values.tolist()]
    return render_template(
        "data_hub/preview.html",
        dataset=dataset,
        workspace=dataset.workspace,
        columns=columns,
        rows=rows,
    )


@data_hub.get("/datasets/<int:dataset_id>/download")
@login_required
def download_dataset(dataset_id: int):
    """Download a privately stored dataset only if the user owns it."""
    dataset = owned_dataset(dataset_id, current_user.id)
    try:
        path = dataset_path(dataset.storage_key)
    except FileNotFoundError:
        abort(404)
    if not path.is_file():
        abort(404)

    download_name = secure_filename(dataset.original_filename) or f"dataset.{dataset.file_format}"
    return send_file(path, as_attachment=True, download_name=download_name)


@data_hub.post("/datasets/<int:dataset_id>/delete")
@login_required
def delete_dataset(dataset_id: int):
    """Delete an owned dataset and its private file without cascading data."""
    dataset = owned_dataset(dataset_id, current_user.id)
    try:
        path = dataset_path(dataset.storage_key)
    except FileNotFoundError:
        abort(404)

    workspace_id = dataset.workspace_id
    tombstone = path.with_name(f".{uuid.uuid4().hex}.deleting")
    moved_file = False
    try:
        if path.exists():
            os.replace(path, tombstone)
            moved_file = True
        db.session.delete(dataset)
        write_audit("dataset.deleted", actor_id=current_user.id,
                    entity_type="dataset", entity_id=dataset.id, workspace_id=workspace_id,
                    details={"file_format": dataset.file_format, "row_count": dataset.row_count})
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        if moved_file:
            try:
                os.replace(tombstone, path)
            except OSError:
                _log_storage_error("Dataset file restoration failed after database error.")
        _log_storage_error("Dataset metadata could not be deleted.")
        flash("The dataset could not be deleted. Please try again.", "error")
        return redirect(
            url_for("data_hub.workspace_datasets", workspace_id=workspace_id)
        ), 500
    except OSError:
        db.session.rollback()
        _log_storage_error("Dataset file could not be moved for deletion.")
        flash("The dataset file could not be deleted. Please try again.", "error")
        return redirect(
            url_for("data_hub.workspace_datasets", workspace_id=workspace_id)
        ), 500

    if moved_file:
        try:
            tombstone.unlink()
        except OSError:
            _log_storage_error("Deleted dataset file cleanup is pending.")
            flash("Dataset removed; private file cleanup is pending.", "warning")
            return redirect(
                url_for("data_hub.workspace_datasets", workspace_id=workspace_id)
            )

    flash("Dataset deleted.", "success")
    return redirect(url_for("data_hub.workspace_datasets", workspace_id=workspace_id))
