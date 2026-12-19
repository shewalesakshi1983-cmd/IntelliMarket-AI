"""Authenticated, workspace-owned data quality and cleaning routes."""

from __future__ import annotations

import hashlib
import io

import pandas as pd
from flask import (
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from itsdangerous import BadSignature, URLSafeTimedSerializer

from ..data_hub.access import owned_dataset, owned_workspace
from ..data_hub.files import DatasetFileError, load_stored_dataset
from ..models import Dataset
from . import data_quality
from .engine import (
    CleaningValidationError,
    clean_dataframe,
    compare_profiles,
    profile_dataframe,
)
from .forms import CleaningForm
from .services import (
    dataset_lineage_and_history,
    export_dataframe,
    list_accessible_datasets,
    safe_download_filename,
    save_cleaned_dataset_version,
)


PREVIEW_TOKEN_SALT = "intellimarket-data-quality-preview-v1"
PREVIEW_TOKEN_MAX_AGE_SECONDS = 30 * 60
ALLOWED_EXPORT_FORMATS = {"csv", "xlsx"}


def _load_source(dataset_id: int) -> tuple[Dataset, bytes, pd.DataFrame]:
    """Authorize and securely parse an owned source dataset."""
    dataset = owned_dataset(dataset_id, current_user.id)
    try:
        payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
    except FileNotFoundError:
        abort(404)
    except (OSError, DatasetFileError):
        flash("The source dataset is unavailable or invalid.", "error")
        abort(404)
    return dataset, payload, frame


def _set_column_choices(form: CleaningForm, frame: pd.DataFrame) -> None:
    form.columns.choices = [(str(column), str(column)) for column in frame.columns]


def _form_options(form: CleaningForm) -> dict[str, object]:
    return {
        "columns": list(form.columns.data or []),
        "remove_duplicates": bool(form.remove_duplicates.data),
        "missing_strategy": form.missing_strategy.data,
        "fill_value": form.fill_value.data or "",
        "conversion_type": form.conversion_type.data,
        "output_format": form.output_format.data,
    }


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        current_app.config["SECRET_KEY"],
        salt=PREVIEW_TOKEN_SALT,
    )


def _apply_options(frame: pd.DataFrame, options: dict[str, object]) -> pd.DataFrame:
    return clean_dataframe(
        frame,
        columns=options["columns"],
        remove_duplicates=options["remove_duplicates"],
        missing_strategy=options["missing_strategy"],
        fill_value=options["fill_value"],
        conversion_type=options["conversion_type"],
    )


def _preview_rows(frame: pd.DataFrame) -> tuple[list[str], list[list[str]]]:
    limited = frame.head(20).astype(object).where(pd.notna(frame.head(20)), "")
    return (
        [str(column) for column in limited.columns],
        [[str(value) for value in row] for row in limited.values.tolist()],
    )


def _render_profile(dataset: Dataset, frame: pd.DataFrame, form: CleaningForm, status: int = 200):
    _set_column_choices(form, frame)
    preview_columns, preview_rows = _preview_rows(frame)
    lineage = dataset_lineage_and_history(dataset, current_user.id)
    return (
        render_template(
            "data_quality/profile.html",
            dataset=dataset,
            workspace=dataset.workspace,
            profile=profile_dataframe(frame),
            preview_columns=preview_columns,
            preview_rows=preview_rows,
            lineage=lineage,
            form=form,
        ),
        status,
    )


@data_quality.get("/data-quality")
@login_required
def index():
    """Dataset selection page across the authenticated user's owned workspaces."""
    raw_workspace_id = request.args.get("workspace_id", "").strip()
    workspace_id: int | None = None
    if raw_workspace_id:
        try:
            workspace_id = int(raw_workspace_id)
        except ValueError:
            abort(400)
        owned_workspace(workspace_id, current_user.id)

    search = request.args.get("q", "").strip()
    kind = request.args.get("kind", "all").strip().lower()
    if kind not in {"all", "original", "cleaned"}:
        abort(400)

    workspaces, datasets = list_accessible_datasets(
        current_user.id,
        workspace_id=workspace_id,
        search=search,
        kind=kind,
    )
    return render_template(
        "data_quality/select.html",
        workspaces=workspaces,
        datasets=datasets,
        selected_workspace_id=workspace_id,
        search=search,
        kind=kind,
    )


@data_quality.route("/datasets/<int:dataset_id>/quality", methods=["GET", "POST"])
@login_required
def profile_dataset(dataset_id: int):
    """Profile all columns and produce a signed, non-persistent cleaning preview."""
    dataset, payload, frame = _load_source(dataset_id)
    form = CleaningForm()
    _set_column_choices(form, frame)
    if not form.validate_on_submit():
        return _render_profile(dataset, frame, form, 400 if form.is_submitted() else 200)

    options = _form_options(form)
    try:
        cleaned = _apply_options(frame, options)
    except CleaningValidationError as error:
        flash(str(error), "error")
        return _render_profile(dataset, frame, form, 400)

    before_profile = profile_dataframe(frame)
    after_profile = profile_dataframe(cleaned)
    comparison = compare_profiles(before_profile, after_profile)

    token = _serializer().dumps(
        {
            "dataset_id": dataset.id,
            "source_sha256": hashlib.sha256(payload).hexdigest(),
            "options": options,
        }
    )
    before_columns, before_rows = _preview_rows(frame)
    after_columns, after_rows = _preview_rows(cleaned)
    return render_template(
        "data_quality/preview.html",
        dataset=dataset,
        workspace=dataset.workspace,
        form=form,
        options=options,
        preview_token=token,
        before=before_profile,
        after=after_profile,
        comparison=comparison,
        before_columns=before_columns,
        before_rows=before_rows,
        after_columns=after_columns,
        after_rows=after_rows,
    )


@data_quality.post("/datasets/<int:dataset_id>/quality/apply")
@login_required
def apply_cleaning(dataset_id: int):
    """Revalidate a preview token and save the cleaned result as a new dataset version."""
    dataset, payload, frame = _load_source(dataset_id)
    form = CleaningForm()
    _set_column_choices(form, frame)
    if not form.validate_on_submit():
        flash("The cleaning request is invalid. Preview the changes again.", "error")
        return redirect(url_for("data_quality.profile_dataset", dataset_id=dataset.id))

    options = _form_options(form)
    try:
        claims = _serializer().loads(
            form.preview_token.data or "",
            max_age=PREVIEW_TOKEN_MAX_AGE_SECONDS,
        )
    except BadSignature:
        flash("The preview expired or is invalid. Preview the changes again.", "error")
        return redirect(url_for("data_quality.profile_dataset", dataset_id=dataset.id))

    if (
        claims.get("dataset_id") != dataset.id
        or claims.get("source_sha256") != hashlib.sha256(payload).hexdigest()
        or claims.get("options") != options
    ):
        flash("The source or cleaning options changed. Preview the changes again.", "error")
        return redirect(url_for("data_quality.profile_dataset", dataset_id=dataset.id))

    try:
        cleaned = _apply_options(frame, options)
        before_profile = profile_dataframe(frame)
        after_profile = profile_dataframe(cleaned)
        comparison = compare_profiles(before_profile, after_profile)
        cleaned_dataset = save_cleaned_dataset_version(
            dataset,
            cleaned,
            user_id=current_user.id,
            options=options,
            before_profile=before_profile,
            after_profile=after_profile,
            comparison=comparison,
        )
    except CleaningValidationError as error:
        flash(str(error), "error")
        return redirect(url_for("data_quality.profile_dataset", dataset_id=dataset.id))

    flash("Cleaned dataset version saved. The original dataset was preserved.", "success")
    return redirect(
        url_for("data_quality.profile_dataset", dataset_id=cleaned_dataset.id)
    )


@data_quality.get("/datasets/<int:dataset_id>/quality/export/<string:file_format>")
@login_required
def export_dataset(dataset_id: int, file_format: str):
    """Export an owned dataset (original or cleaned version) as CSV or Excel (.xlsx)."""
    normalized_format = file_format.strip().lower()
    if normalized_format not in ALLOWED_EXPORT_FORMATS:
        abort(400)

    dataset, _payload, frame = _load_source(dataset_id)
    try:
        exported_bytes = export_dataframe(frame, normalized_format, spreadsheet_safe=True)
    except (CleaningValidationError, ValueError, OSError):
        flash("The dataset could not be exported in the requested format.", "error")
        return redirect(url_for("data_quality.profile_dataset", dataset_id=dataset.id))

    if len(exported_bytes) > current_app.config["MAX_DATASET_UPLOAD_BYTES"]:
        flash("The exported file exceeds the configured size limit.", "error")
        return redirect(url_for("data_quality.profile_dataset", dataset_id=dataset.id))

    mimetype = (
        "text/csv; charset=utf-8"
        if normalized_format == "csv"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return send_file(
        io.BytesIO(exported_bytes),
        mimetype=mimetype,
        as_attachment=True,
        download_name=safe_download_filename(dataset, normalized_format),
    )
