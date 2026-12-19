"""Workspace owned EDA pages and report downloads."""

from __future__ import annotations

import io
import json

import pandas as pd
from flask import abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required

from ..data_hub.access import owned_dataset
from ..data_hub.files import DatasetFileError, load_stored_dataset
from . import eda
from .engine import (
    EDAValidationError,
    chart_json,
    column_statistics,
    correlation_analysis,
    dataset_overview,
    report_html,
    report_pdf,
    validate_column,
)


def _load(dataset_id: int) -> tuple[object, pd.DataFrame]:
    dataset = owned_dataset(dataset_id, current_user.id)
    try:
        _payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
    except FileNotFoundError:
        abort(404)
    except (OSError, DatasetFileError):
        abort(404, description="The dataset is unavailable or invalid.")
    return dataset, frame


def _render(dataset_id: int, page: str):
    dataset, frame = _load(dataset_id)
    overview = dataset_overview(frame)
    context = {"dataset": dataset, "frame": frame, "overview": overview, "page": page}
    if page == "statistics":
        requested = request.args.get("column", "")
        if requested:
            try:
                context["statistics"] = column_statistics(frame, requested)
            except EDAValidationError as error:
                flash(str(error), "error")
        context["columns"] = [str(c) for c in frame.columns]
    elif page == "correlation":
        labels, matrix, findings = correlation_analysis(frame)
        context.update(labels=labels, matrix=json.dumps(matrix), findings=findings)
    elif page == "visualization":
        context.update(columns=[str(c) for c in frame.columns], chart_json=None)
        if request.args.get("chart"):
            try:
                filters = request.args.getlist("filter_value")
                filter_col = request.args.get("filter_column", "")
                if filter_col and filters:
                    col = validate_column(frame, filter_col)
                    frame = frame[frame[col].astype("string").isin(filters)]
                context["chart_json"] = chart_json(
                    frame, request.args.get("chart", "histogram"),
                    request.args.get("x", ""), request.args.get("y", ""),
                    request.args.get("color", ""),
                )
                context["chart"] = request.args.get("chart")
            except (EDAValidationError, RuntimeError) as error:
                flash(str(error), "error")
    elif page == "report":
        context["report_url_html"] = url_for("eda.export_report", dataset_id=dataset.id, file_format="html")
        context["report_url_pdf"] = url_for("eda.export_report", dataset_id=dataset.id, file_format="pdf")
    return render_template("eda/page.html", **context)


@eda.get("/")
@login_required
def index():
    from sqlalchemy import select
    from ..models import Dataset, Workspace
    from database import db
    datasets = db.session.execute(
        select(Dataset).join(Workspace, Dataset.workspace_id == Workspace.id).where(
            Dataset.uploaded_by_id == current_user.id, Workspace.owner_id == current_user.id
        ).order_by(Dataset.created_at.desc(), Dataset.id.desc())
    ).scalars().all()
    return render_template("eda/index.html", datasets=datasets)


@eda.get("/datasets/<int:dataset_id>")
@login_required
def overview(dataset_id: int):
    return _render(dataset_id, "overview")


@eda.get("/datasets/<int:dataset_id>/statistics")
@login_required
def statistics(dataset_id: int):
    return _render(dataset_id, "statistics")


@eda.get("/datasets/<int:dataset_id>/visualization")
@login_required
def visualization(dataset_id: int):
    return _render(dataset_id, "visualization")


@eda.get("/datasets/<int:dataset_id>/correlation")
@login_required
def correlation(dataset_id: int):
    return _render(dataset_id, "correlation")


@eda.get("/datasets/<int:dataset_id>/report")
@login_required
def report(dataset_id: int):
    return _render(dataset_id, "report")


@eda.get("/datasets/<int:dataset_id>/export/<string:file_format>")
@login_required
def export_report(dataset_id: int, file_format: str):
    dataset, frame = _load(dataset_id)
    if file_format not in {"html", "pdf"}:
        abort(400)
    document = report_html(dataset.name, frame)
    if file_format == "html":
        payload, mimetype = document.encode("utf-8"), "text/html; charset=utf-8"
    else:
        payload, mimetype = report_pdf(document, frame), "application/pdf"
    return send_file(io.BytesIO(payload), mimetype=mimetype, as_attachment=True,
                     download_name=f"eda-report-{dataset.id}.{file_format}")
