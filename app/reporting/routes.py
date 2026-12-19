"""Authenticated report builder, history, and artifact endpoints."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
from flask import abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from database import db
from ..data_hub.access import owned_dataset, owned_workspace
from ..data_hub.files import DatasetFileError, load_stored_dataset
from ..models import AnalysisHistory, Dataset, Report, Workspace
from ..sql_studio.services import query_history_frame
from ..sql_studio.engine import SQLStudioError
from . import reporting
from .engine import PRESETS, REPORT_TYPES, ReportValidationError, build_report, export_report
from .services import delete_report, display_filename, report_for_user, report_path, save_report


def _scope():
    workspaces = list(db.session.execute(select(Workspace).where(Workspace.owner_id == current_user.id).order_by(Workspace.name)).scalars())
    datasets = list(db.session.execute(select(Dataset).join(Workspace).where(Dataset.uploaded_by_id == current_user.id, Workspace.owner_id == current_user.id).order_by(Dataset.name)).scalars())
    return workspaces, datasets


def _dataset(workspace_id: int, dataset_id: int):
    workspace = owned_workspace(workspace_id, current_user.id)
    dataset = owned_dataset(dataset_id, current_user.id)
    if dataset.workspace_id != workspace.id: abort(404)
    try: _payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
    except (OSError, DatasetFileError): abort(404, description="The dataset is unavailable or invalid.")
    return workspace, dataset, frame


def _config(form):
    return {"report_type": form.get("report_type", "dataset_overview"), "title": form.get("title", ""), "description": form.get("description", ""), "columns": form.getlist("columns"), "metrics": form.getlist("metrics"), "sections": form.getlist("sections"), "date_column": form.get("date_column", ""), "date_from": form.get("date_from", ""), "date_to": form.get("date_to", ""), "filter_column": form.get("filter_column", ""), "filter_value": form.get("filter_value", ""), **{f"filter_{k}": form.get(f"filter_{k}", "") for k in ("product", "category", "region", "customer")}, **{f"mapping_{k}": form.get(f"mapping_{k}", "") for k in ("revenue", "profit", "order", "customer", "product", "category", "region", "date", "quantity", "price", "cost")}}


def _context(workspaces, datasets, selected_workspace=None, selected_dataset=None, frame=None, config=None, error=None):
    runs = []
    if selected_dataset is not None:
        runs = list(db.session.execute(select(AnalysisHistory).where(AnalysisHistory.dataset_id == selected_dataset.id, AnalysisHistory.requested_by_id == current_user.id, AnalysisHistory.analysis_type == "sql_execution", AnalysisHistory.status == "completed").order_by(AnalysisHistory.created_at.desc()).limit(50)).scalars())
    return {"workspaces": workspaces, "datasets": datasets, "selected_workspace": selected_workspace, "selected_dataset": selected_dataset, "columns": list(map(str, frame.columns)) if frame is not None else [], "config": config or {}, "report_types": REPORT_TYPES, "presets": PRESETS, "sql_runs": runs, "error": error}


@reporting.get("/")
@login_required
def dashboard():
    workspaces, datasets = _scope()
    reports = list(db.session.execute(select(Report).where(Report.created_by_id == current_user.id).order_by(Report.created_at.desc()).limit(8)).scalars())
    return render_template("reporting/dashboard.html", datasets=datasets, reports=reports, presets=PRESETS, scheduling_available=False)


@reporting.route("/builder", methods=["GET", "POST"])
@login_required
def builder():
    workspaces, datasets = _scope()
    if request.method == "GET":
        ws_id = request.args.get("workspace_id", type=int); ds_id = request.args.get("dataset_id", type=int)
        if ws_id and ds_id:
            ws, ds, frame = _dataset(ws_id, ds_id)
            return render_template("reporting/builder.html", **_context(workspaces, datasets, ws, ds, frame))
        return render_template("reporting/builder.html", **_context(workspaces, datasets))
    try:
        ws, ds, frame = _dataset(int(request.form.get("workspace_id", "0")), int(request.form.get("dataset_id", "0")))
        config = _config(request.form)
        run_id = request.form.get("sql_run_id", type=int)
        truncated = False
        if config["report_type"] == "sql_query_results":
            if not run_id: raise ReportValidationError("Choose a successful SQL Studio run.")
            _run, anchor, frame, truncated = query_history_frame(run_id, current_user.id)
            if anchor.id != ds.id: raise ReportValidationError("The selected SQL run and dataset must match.")
            config["columns"] = list(map(str, frame.columns))
        bundle = build_report(frame, ds, ws, config, sql_truncated=truncated)
        if request.form.get("action") == "generate":
            output_format = request.form.get("format", "pdf")
            payload = export_report(bundle, output_format)
            report = save_report(current_user.id, ds, {**config, "sql_run_id": run_id}, bundle, output_format, payload)
            flash("Report generated and saved.", "success")
            return redirect(url_for("reporting.detail", report_id=report.id))
        return render_template("reporting/preview.html", report=bundle, config=config, workspace=ws, dataset=ds, formats=("pdf", "xlsx", "csv", "html"), sql_run_id=run_id)
    except (ValueError, TypeError, ReportValidationError, SQLStudioError) as error:
        return render_template("reporting/builder.html", **_context(workspaces, datasets, error=str(error))), 400


@reporting.get("/history")
@login_required
def history():
    statement = select(Report).where(Report.created_by_id == current_user.id)
    query = request.args.get("q", "").strip(); kind = request.args.get("type", "").strip(); fmt = request.args.get("format", "").strip()
    if query: statement = statement.where(Report.name.ilike(f"%{query}%"))
    if kind in REPORT_TYPES: statement = statement.where(Report.report_type == kind)
    if fmt in {"pdf", "xlsx", "csv", "html"}: statement = statement.where(Report.file_format == fmt)
    reports = list(db.session.execute(statement.order_by(Report.created_at.desc())).scalars())
    return render_template("reporting/history.html", reports=reports, query=query, kind=kind, fmt=fmt, report_types=REPORT_TYPES)


@reporting.get("/<int:report_id>")
@login_required
def detail(report_id):
    report = report_for_user(report_id, current_user.id)
    if report is None: abort(404)
    analysis = report.analysis
    dataset = analysis.dataset
    return render_template("reporting/detail.html", report=report, analysis=analysis, dataset=dataset, legacy=not bool(report.storage_key))


@reporting.get("/<int:report_id>/download")
@login_required
def download(report_id):
    report = report_for_user(report_id, current_user.id)
    if report is None: abort(404)
    if not report.storage_key: abort(404, description="This older report has no archived file. Recreate it from its source module.")
    try: path = report_path(report.storage_key)
    except ValueError: abort(404)
    if not path.is_file(): abort(404)
    return send_file(path, as_attachment=True, download_name=display_filename(report), mimetype={"pdf":"application/pdf", "html":"text/html", "xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "csv":"text/csv"}.get(report.file_format, "application/octet-stream"))


@reporting.get("/<int:report_id>/view")
@login_required
def view(report_id):
    report = report_for_user(report_id, current_user.id)
    if report is None: abort(404)
    if not report.storage_key or report.file_format != "html": abort(404)
    try: path = report_path(report.storage_key)
    except ValueError: abort(404)
    if not path.is_file(): abort(404)
    return send_file(path, mimetype="text/html")


@reporting.route("/<int:report_id>/delete", methods=["GET", "POST"])
@login_required
def delete(report_id):
    report = report_for_user(report_id, current_user.id)
    if report is None: abort(404)
    if request.method == "POST":
        delete_report(report); flash("Report deleted.", "success"); return redirect(url_for("reporting.history"))
    return render_template("reporting/delete.html", report=report)
