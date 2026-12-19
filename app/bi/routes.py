"""Authenticated BI dashboard, filtered exports, and persisted report history."""

from __future__ import annotations

import io
import json
from datetime import date

import pandas as pd
from flask import abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from database import db
from ..data_hub.access import owned_dataset, owned_workspace
from ..data_hub.files import DatasetFileError, load_stored_dataset
from ..data_quality.services import export_dataframe
from ..eda.engine import report_html, report_pdf
from ..models import AnalysisHistory, Dataset, Report, Workspace
from . import bi
from .engine import (
    BIValidationError,
    MAPPING_KEYS,
    apply_filters,
    build_analytics,
    build_charts,
    calculate_kpis,
    serializable_results,
    suggest_mapping,
    validate_mapping,
)

FILTER_KEYS = ("date_from", "date_to", "product", "category", "region", "customer")
CHART_LABELS = {
    "monthly": "Monthly revenue", "weekly": "Weekly sales", "daily": "Daily revenue",
    "comparison": "Revenue and profit", "product": "Product performance",
    "category": "Category performance", "region": "Regional performance",
    "customer": "Customer purchases",
}


def _list_owned(workspace_id: int | None = None) -> tuple[list[Workspace], list[Dataset]]:
    workspaces = db.session.execute(
        select(Workspace).where(Workspace.owner_id == current_user.id).order_by(Workspace.name, Workspace.id)
    ).scalars().all()
    statement = select(Dataset).join(Workspace, Dataset.workspace_id == Workspace.id).where(
        Dataset.uploaded_by_id == current_user.id, Workspace.owner_id == current_user.id
    )
    if workspace_id is not None:
        statement = statement.where(Dataset.workspace_id == workspace_id)
    datasets = db.session.execute(statement.order_by(Dataset.created_at.desc(), Dataset.id.desc())).scalars().all()
    return list(workspaces), list(datasets)


def _load_frame(dataset_id: int) -> tuple[Dataset, pd.DataFrame]:
    dataset = owned_dataset(dataset_id, current_user.id)
    try:
        _payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
    except FileNotFoundError:
        abort(404)
    except (OSError, DatasetFileError):
        abort(404, description="The dataset is unavailable or invalid.")
    return dataset, frame


def _mapping_from(source, frame: pd.DataFrame, *, use_suggestions: bool) -> dict[str, str]:
    if use_suggestions:
        mapping = suggest_mapping(frame)
    else:
        mapping = {key: str(source.get(f"column_{key}", "") or "").strip() for key in MAPPING_KEYS}
    return validate_mapping(frame, mapping)


def _filters_from(source) -> dict[str, str]:
    return {key: str(source.get(key, "") or "").strip() for key in FILTER_KEYS}


def _options(frame: pd.DataFrame, mapping: dict[str, str], key: str) -> list[str]:
    if key not in mapping:
        return []
    return frame[mapping[key]].dropna().astype(str).value_counts().head(250).index.tolist()


def _dashboard_context(dataset: Dataset, source, *, use_suggestions: bool = False) -> dict:
    _dataset, frame = _load_frame(dataset.id)
    workspaces, datasets = _list_owned()
    mapping = _mapping_from(source, frame, use_suggestions=use_suggestions)
    filters = _filters_from(source)
    filtered, dates = apply_filters(frame, mapping, **filters)
    kpis = calculate_kpis(filtered, mapping, dates, date_from=filters["date_from"], date_to=filters["date_to"])
    analytics = build_analytics(filtered, mapping, dates)
    charts: dict[str, str] = {}
    chart_error = None
    try:
        charts = build_charts(analytics, mapping)
    except RuntimeError as error:
        chart_error = str(error)
    column_options = {key: [str(column) for column in frame.columns] for key in MAPPING_KEYS}
    filter_options = {key: _options(frame, mapping, key) for key in DIMENSION_KEYS}
    date_values = pd.to_datetime(frame[mapping["date"]], errors="coerce") if "date" in mapping else pd.Series(dtype="datetime64[ns]")
    min_date = date_values.min().date().isoformat() if not date_values.empty and pd.notna(date_values.min()) else ""
    max_date = date_values.max().date().isoformat() if not date_values.empty and pd.notna(date_values.max()) else ""
    export_args = {"workspace_id": dataset.workspace_id, "dataset_id": dataset.id}
    export_args.update({f"column_{key}": mapping.get(key, "") for key in MAPPING_KEYS})
    export_args.update(filters)
    return {
        "dataset": dataset, "workspace": dataset.workspace, "workspaces": workspaces,
        "datasets": datasets, "mapping": mapping, "filters": filters, "kpis": kpis,
        "analytics": analytics, "charts": charts, "chart_labels": CHART_LABELS,
        "chart_error": chart_error, "column_options": column_options,
        "filter_options": filter_options, "min_date": min_date, "max_date": max_date,
        "filtered_rows": len(filtered), "export_args": export_args,
    }


DIMENSION_KEYS = ("product", "category", "region", "customer")


@bi.get("/")
@login_required
def dashboard():
    raw_workspace_id = request.args.get("workspace_id", "").strip()
    workspace_id = None
    if raw_workspace_id:
        try:
            workspace_id = int(raw_workspace_id)
        except ValueError:
            abort(400)
        owned_workspace(workspace_id, current_user.id)
    workspaces, datasets = _list_owned(workspace_id)
    raw_dataset_id = request.args.get("dataset_id", "").strip()
    dataset = None
    if raw_dataset_id:
        try:
            dataset = owned_dataset(int(raw_dataset_id), current_user.id)
        except ValueError:
            abort(400)
        if workspace_id is not None and dataset.workspace_id != workspace_id:
            abort(404)
    elif datasets:
        dataset = datasets[0]
    if dataset is None:
        return render_template("bi/dashboard.html", dataset=None, workspaces=workspaces, datasets=datasets)
    try:
        context = _dashboard_context(dataset, request.args, use_suggestions=not any(f"column_{k}" in request.args for k in MAPPING_KEYS))
    except BIValidationError as error:
        flash(str(error), "error")
        _dataset, frame = _load_frame(dataset.id)
        suggestions = suggest_mapping(frame)
        columns = [str(column) for column in frame.columns]
        selected_mapping = {key: str(request.args.get(f"column_{key}", suggestions.get(key, "")) or "") for key in MAPPING_KEYS}
        return render_template("bi/dashboard.html", dataset=dataset, workspaces=workspaces, datasets=datasets, mapping=selected_mapping, column_options={key: columns for key in MAPPING_KEYS}, filter_options={key: _options(frame, suggestions, key) for key in DIMENSION_KEYS}, filters=_filters_from(request.args), kpis=None, analytics=None, charts={}, chart_labels=CHART_LABELS, chart_error=None, invalid_mapping=True, mapping_error=str(error)), 400
    return render_template("bi/dashboard.html", **context)


def _build_report(dataset: Dataset, source) -> tuple[bytes, dict, dict]:
    _dataset, frame = _load_frame(dataset.id)
    mapping = _mapping_from(source, frame, use_suggestions=not any(f"column_{k}" in source for k in MAPPING_KEYS))
    filters = _filters_from(source)
    filtered, dates = apply_filters(frame, mapping, **filters)
    kpis = calculate_kpis(filtered, mapping, dates, date_from=filters["date_from"], date_to=filters["date_to"])
    analytics = build_analytics(filtered, mapping, dates)
    document = report_html(dataset.name, filtered)
    kpi_html = "<h2>Business KPIs</h2><table><thead><tr><th>Metric</th><th>Value</th></tr></thead><tbody>"
    for label, key in (("Total revenue", "total_revenue"), ("Total profit", "total_profit"), ("Total orders", "total_orders"), ("Total customers", "total_customers"), ("Average order value", "average_order_value"), ("Profit margin (%)", "profit_margin"), ("Revenue growth (%)", "revenue_growth"), ("Sales growth (%)", "sales_growth")):
        value = kpis[key]
        kpi_html += f"<tr><td>{label}</td><td>{'Not available' if value is None else value}</td></tr>"
    kpi_html += "</tbody></table><h2>Business insights</h2><ul>" + "".join(f"<li>{insight}</li>" for insight in analytics["insights"]) + "</ul>"
    document = document.replace("</body>", kpi_html + "</body>")
    params = {"mapping": mapping, "filters": filters}
    results = serializable_results(kpis, analytics["insights"])
    return report_pdf(document, filtered), params, results


@bi.get("/export/<string:file_format>")
@login_required
def export_filtered(file_format: str):
    if file_format not in {"csv", "xlsx"}:
        abort(400)
    try:
        dataset_id = int(request.args.get("dataset_id", ""))
    except ValueError:
        abort(400)
    dataset, frame = _load_frame(dataset_id)
    try:
        mapping = _mapping_from(request.args, frame, use_suggestions=not any(f"column_{k}" in request.args for k in MAPPING_KEYS))
        filters = _filters_from(request.args)
        filtered, _dates = apply_filters(frame, mapping, **filters)
        payload = export_dataframe(filtered, file_format, spreadsheet_safe=True)
    except BIValidationError as error:
        abort(400, description=str(error))
    mimetype = "text/csv; charset=utf-8" if file_format == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    return send_file(io.BytesIO(payload), mimetype=mimetype, as_attachment=True, download_name=f"{dataset.name[:80]}-filtered.{file_format}")


@bi.post("/datasets/<int:dataset_id>/report")
@login_required
def generate_report(dataset_id: int):
    dataset = owned_dataset(dataset_id, current_user.id)
    try:
        pdf_bytes, params, results = _build_report(dataset, request.form)
    except BIValidationError as error:
        flash(str(error), "error")
        return redirect(url_for("bi.dashboard", dataset_id=dataset.id))
    history = AnalysisHistory(
        dataset_id=dataset.id, requested_by_id=current_user.id,
        analysis_type="business_intelligence", status="completed",
        parameters_json=params, results_json=results,
    )
    db.session.add(history)
    try:
        db.session.flush()
        db.session.add(Report(
            analysis_history_id=history.id, created_by_id=current_user.id,
            name=f"{dataset.name} BI report", report_type="business_intelligence",
            file_format="pdf", storage_key=None,
            description="PDF generated from the saved filters and BI results; can be regenerated from report history.",
        ))
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        flash("The report history could not be saved.", "error")
        return redirect(url_for("bi.dashboard", dataset_id=dataset.id)), 500
    return send_file(io.BytesIO(pdf_bytes), mimetype="application/pdf", as_attachment=True, download_name=f"{dataset.name[:80]}-bi-report.pdf")


@bi.get("/history")
@login_required
def report_history():
    records = db.session.execute(
        select(AnalysisHistory).join(Dataset, AnalysisHistory.dataset_id == Dataset.id)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(AnalysisHistory.requested_by_id == current_user.id,
               AnalysisHistory.analysis_type == "business_intelligence",
               Dataset.uploaded_by_id == current_user.id, Workspace.owner_id == current_user.id)
        .order_by(AnalysisHistory.created_at.desc(), AnalysisHistory.id.desc())
    ).scalars().all()
    return render_template("bi/history.html", records=records)


@bi.get("/history/<int:analysis_id>/pdf")
@login_required
def regenerate_report(analysis_id: int):
    record = db.session.execute(
        select(AnalysisHistory).where(AnalysisHistory.id == analysis_id,
                                      AnalysisHistory.requested_by_id == current_user.id,
                                      AnalysisHistory.analysis_type == "business_intelligence")
    ).scalar_one_or_none()
    if record is None:
        abort(404)
    dataset, _frame = _load_frame(record.dataset_id)
    params = record.parameters_json or {}
    report_source = {f"column_{key}": value for key, value in params.get("mapping", {}).items()}
    report_source.update(params.get("filters", {}))
    pdf_bytes, _params, _results = _build_report(dataset, report_source)
    return send_file(io.BytesIO(pdf_bytes), mimetype="application/pdf", as_attachment=True, download_name=f"{dataset.name[:80]}-bi-report-{record.id}.pdf")
