"""Workspace-scoped SQL Studio, dataset explorer, saved query, and history routes."""

from __future__ import annotations

import io
import json
import re
from datetime import datetime, timezone

import pandas as pd
from flask import abort, current_app, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user, login_required
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from database import db
from ..data_hub.access import owned_dataset, owned_workspace
from ..data_hub.files import DatasetFileError, load_stored_dataset
from ..data_quality.services import export_dataframe
from ..models import AnalysisHistory, Dataset, Workspace
from . import sql_studio
from .engine import (
    MAX_QUERY_CELLS,
    MAX_QUERY_TABLES,
    MAX_RESULT_ROWS,
    PAGE_SIZE,
    SQLStudioError,
    create_readonly_catalog,
    execute_all_for_export,
    execute_readonly,
    parse_parameters,
    sql_column_names,
    table_name,
    validate_query,
)
from .services import query_history_frame

EXECUTION_TYPE = "sql_execution"
SAVED_TYPE = "sql_saved_query"
MAX_EXPORT_ROWS = MAX_RESULT_ROWS


def _owned_datasets(workspace_id: int) -> list[Dataset]:
    owned_workspace(workspace_id, current_user.id)
    statement = (
        select(Dataset)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(
            Dataset.workspace_id == workspace_id,
            Dataset.uploaded_by_id == current_user.id,
            Workspace.owner_id == current_user.id,
        )
        .order_by(Dataset.name.asc(), Dataset.id.asc())
    )
    return list(db.session.execute(statement).scalars().all())


def _workspace_ids(source, datasets: list[Dataset]) -> list[int]:
    submitted = source.getlist("table_ids") if hasattr(source, "getlist") else source.get("table_ids", [])
    if isinstance(submitted, str):
        submitted = [submitted]
    if not submitted:
        if source.get("table_selection_present") == "1":
            raise SQLStudioError("Select at least one dataset table to query.")
        if len(datasets) > MAX_QUERY_TABLES:
            raise SQLStudioError(f"Select up to {MAX_QUERY_TABLES} tables in the database explorer.")
        return [item.id for item in datasets]
    try:
        identifiers = list(dict.fromkeys(int(value) for value in submitted))
    except (TypeError, ValueError) as error:
        raise SQLStudioError("The selected table list is invalid.") from error
    if not identifiers:
        raise SQLStudioError("Select at least one dataset table to query.")
    if len(identifiers) > MAX_QUERY_TABLES:
        raise SQLStudioError(f"Select no more than {MAX_QUERY_TABLES} datasets for one query.")
    allowed = {item.id for item in datasets}
    if set(identifiers) - allowed:
        abort(404)
    return identifiers


def _load_catalog(workspace_id: int, identifiers: list[int]) -> tuple[dict[str, pd.DataFrame], dict[str, Dataset]]:
    datasets = _owned_datasets(workspace_id)
    allowed = {item.id: item for item in datasets}
    if set(identifiers) - set(allowed):
        abort(404)
    selected = [allowed[identifier] for identifier in identifiers]
    if len(selected) > MAX_QUERY_TABLES:
        raise SQLStudioError(f"Select no more than {MAX_QUERY_TABLES} datasets for one query.")
    estimated_cells = 0
    for dataset in selected:
        columns = len((dataset.schema_json or {}).get("columns", []))
        estimated_cells += (dataset.row_count or 0) * columns
    if estimated_cells > MAX_QUERY_CELLS:
        raise SQLStudioError(
            "The selected datasets exceed the SQL Studio in-memory limit. Select fewer or smaller tables."
        )
    frames: dict[str, pd.DataFrame] = {}
    lookup: dict[str, Dataset] = {}
    for dataset in selected:
        try:
            _payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
        except FileNotFoundError:
            abort(404)
        except (OSError, DatasetFileError) as error:
            raise SQLStudioError(f"Dataset '{dataset.name}' is unavailable or invalid.") from error
        name = table_name(dataset.id, dataset.name)
        frames[name] = frame
        lookup[name] = dataset
    return frames, lookup


def _selected_tables(source, workspace_id: int) -> tuple[list[int], list[Dataset]]:
    datasets = _owned_datasets(workspace_id)
    identifiers = _workspace_ids(source, datasets)
    return identifiers, datasets


def _query_records(workspace_id: int, analysis_type: str, limit: int = 30) -> list[AnalysisHistory]:
    records = db.session.execute(
        select(AnalysisHistory)
        .where(
            AnalysisHistory.requested_by_id == current_user.id,
            AnalysisHistory.analysis_type == analysis_type,
        )
        .order_by(AnalysisHistory.created_at.desc(), AnalysisHistory.id.desc())
        .limit(limit * 5)
    ).scalars().all()
    return [item for item in records if (item.parameters_json or {}).get("workspace_id") == workspace_id][:limit]


def _render_studio(
    workspace_id: int | None = None,
    *,
    sql: str = "",
    parameters_text: str = "{}",
    selected_ids: list[int] | None = None,
    error: str | None = None,
    result: dict | None = None,
    saved_query: AnalysisHistory | None = None,
    history_record: AnalysisHistory | None = None,
):
    workspaces_statement = select(Workspace).where(Workspace.owner_id == current_user.id).order_by(Workspace.name)
    workspaces = list(db.session.execute(workspaces_statement).scalars().all())
    selected_workspace = None
    datasets: list[Dataset] = []
    saved_queries: list[AnalysisHistory] = []
    history: list[AnalysisHistory] = []
    table_schemas: list[dict] = []
    if workspace_id is None and workspaces:
        workspace_id = workspaces[0].id
    if workspace_id is not None:
        selected_workspace = owned_workspace(workspace_id, current_user.id)
        datasets = _owned_datasets(workspace_id)
        saved_queries = _query_records(workspace_id, SAVED_TYPE)
        history = _query_records(workspace_id, EXECUTION_TYPE)
        for dataset in datasets:
            schema = (dataset.schema_json or {}).get("columns", [])
            table_schemas.append({
                "dataset": dataset,
                "table": table_name(dataset.id, dataset.name),
                "columns": schema,
            })
        if selected_ids is None:
            selected_ids = [item.id for item in datasets] if len(datasets) <= MAX_QUERY_TABLES else []
    exportable_tables = {item.id for item in datasets}
    selected_ids = [item for item in (selected_ids or []) if item in exportable_tables]
    return render_template(
        "sql_studio/workspace.html", workspaces=workspaces, workspace=selected_workspace,
        datasets=datasets, table_schemas=table_schemas, selected_ids=selected_ids,
        query_sql=sql, parameters_text=parameters_text, error=error, result=result,
        saved_queries=saved_queries, history=history, saved_query=saved_query,
        history_record=history_record, page_size=PAGE_SIZE, max_tables=MAX_QUERY_TABLES,
        max_cells=MAX_QUERY_CELLS, max_result_rows=MAX_RESULT_ROWS,
    )


def _parse_workspace_id(source) -> int:
    try:
        return int(source.get("workspace_id", ""))
    except (ValueError, TypeError):
        abort(400, description="Select a workspace.")


def _history_record(dataset_id: int, workspace_id: int, *, sql: str, parameters: dict, table_ids: list[int], status: str, result: dict | None, error: str | None, duration_ms: float | None) -> AnalysisHistory:
    record = AnalysisHistory(
        dataset_id=dataset_id,
        requested_by_id=current_user.id,
        analysis_type=EXECUTION_TYPE,
        status=status,
        parameters_json={
            "workspace_id": workspace_id, "sql": sql,
            "parameters": parameters, "table_ids": table_ids,
        },
        results_json={
            "columns": (result or {}).get("columns", []),
            "total_rows": (result or {}).get("total_rows", 0),
            "truncated": (result or {}).get("truncated", False),
            "duration_ms": duration_ms,
        },
        error_message=error,
        started_at=datetime.now(timezone.utc).replace(tzinfo=None),
        completed_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db.session.add(record)
    db.session.commit()
    return record


@sql_studio.get("/")
@login_required
def studio():
    raw_workspace = request.args.get("workspace_id", "").strip()
    workspace_id = None
    if raw_workspace:
        try:
            workspace_id = int(raw_workspace)
        except ValueError:
            abort(400)
    if workspace_id is not None:
        owned_workspace(workspace_id, current_user.id)
    return _render_studio(workspace_id)


@sql_studio.get("/explorer/<int:workspace_id>/<int:dataset_id>")
@login_required
def explore_dataset(workspace_id: int, dataset_id: int):
    owned_workspace(workspace_id, current_user.id)
    dataset = owned_dataset(dataset_id, current_user.id)
    if dataset.workspace_id != workspace_id:
        abort(404)
    try:
        _payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
    except FileNotFoundError:
        abort(404)
    except (OSError, DatasetFileError):
        abort(404)
    schema = []
    sql_names = sql_column_names(frame)
    for original, sql_name, dtype in zip(frame.columns, sql_names, frame.dtypes):
        schema.append({"name": str(original), "sql_name": sql_name, "data_type": str(dtype)})
    columns = [str(column) for column in frame.columns]
    display_frame = frame.head(20).astype(object).where(pd.notna(frame.head(20)), "")
    rows = [[str(value) for value in row] for row in display_frame.values.tolist()]
    return render_template(
        "sql_studio/table.html", workspace=dataset.workspace, dataset=dataset,
        table=table_name(dataset.id, dataset.name), schema=schema,
        columns=columns, rows=rows,
    )


@sql_studio.post("/execute")
@login_required
def execute_query():
    workspace_id = _parse_workspace_id(request.form)
    workspace = owned_workspace(workspace_id, current_user.id)
    sql = request.form.get("sql", "")
    parameters_text = request.form.get("parameters", "{}")
    try:
        identifiers, datasets = _selected_tables(request.form, workspace_id)
        if not identifiers:
            raise SQLStudioError("Select at least one dataset table in the explorer.")
        parameters = parse_parameters(parameters_text)
        validate_query(sql, parameters)
        frames, _lookup = _load_catalog(workspace_id, identifiers)
        connection = create_readonly_catalog(frames)
        try:
            result = execute_readonly(connection, sql, parameters)
        finally:
            connection.close()
        anchor_id = identifiers[0]
        record = _history_record(
            anchor_id, workspace_id, sql=sql, parameters=parameters,
            table_ids=identifiers, status="completed", result=result,
            error=None, duration_ms=result["duration_ms"],
        )
        return redirect(url_for("sql_studio.execution_result", run_id=record.id))
    except SQLStudioError as error:
        error_text = str(error)
        # Execution attempts are retained when a workspace contains a dataset to anchor them.
        available = _owned_datasets(workspace_id)
        if available:
            try:
                safe_parameters = parse_parameters(parameters_text)
            except SQLStudioError:
                safe_parameters = {}
            try:
                identifiers_for_log = _workspace_ids(request.form, available)
            except SQLStudioError:
                identifiers_for_log = []
            _history_record(
                identifiers_for_log[0] if identifiers_for_log else available[0].id,
                workspace_id, sql=sql[:10_000], parameters=safe_parameters,
                table_ids=identifiers_for_log, status="failed", result=None,
                error=error_text, duration_ms=None,
            )
        selected = []
        try:
            selected = _workspace_ids(request.form, _owned_datasets(workspace_id))
        except SQLStudioError:
            pass
        return _render_studio(workspace.id, sql=sql[:10_000], parameters_text=parameters_text[:5_000], selected_ids=selected, error=error_text), 400
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.error("SQL execution history could not be saved.")
        return _render_studio(workspace.id, sql=sql[:10_000], parameters_text=parameters_text, error="The query result could not be saved to history."), 500


def _owned_record(run_id: int, analysis_type: str) -> AnalysisHistory:
    record = db.session.execute(
        select(AnalysisHistory).where(
            AnalysisHistory.id == run_id,
            AnalysisHistory.requested_by_id == current_user.id,
            AnalysisHistory.analysis_type == analysis_type,
        )
    ).scalar_one_or_none()
    if record is None:
        abort(404)
    return record


def _execute_record(record: AnalysisHistory, page: int) -> dict:
    parameters = record.parameters_json or {}
    workspace_id = int(parameters.get("workspace_id", 0))
    owned_workspace(workspace_id, current_user.id)
    datasets = _owned_datasets(workspace_id)
    identifiers = [int(item) for item in parameters.get("table_ids", [])]
    if not identifiers:
        raise SQLStudioError("This query has no available tables selected.")
    frames, _lookup = _load_catalog(workspace_id, identifiers)
    connection = create_readonly_catalog(frames)
    try:
        result = execute_readonly(
            connection,
            str(parameters.get("sql", "")),
            parameters.get("parameters") or {},
            page=page,
        )
    finally:
        connection.close()
    return result


@sql_studio.get("/runs/<int:run_id>")
@login_required
def execution_result(run_id: int):
    record = _owned_record(run_id, EXECUTION_TYPE)
    params = record.parameters_json or {}
    workspace_id = int(params.get("workspace_id", 0))
    try:
        owned_workspace(workspace_id, current_user.id)
        result = _execute_record(record, int(request.args.get("page", "1"))) if record.status == "completed" else None
        error = record.error_message
    except (SQLStudioError, ValueError) as issue:
        result = None
        error = str(issue)
    return _render_studio(
        workspace_id, sql=params.get("sql", ""),
        parameters_text=json.dumps(params.get("parameters") or {}, indent=2),
        selected_ids=params.get("table_ids", []), error=error,
        result=result, history_record=record,
    )


@sql_studio.get("/runs/<int:run_id>/export/<string:file_format>")
@login_required
def export_query_result(run_id: int, file_format: str):
    if file_format not in {"csv", "xlsx"}:
        abort(400)
    record = _owned_record(run_id, EXECUTION_TYPE)
    if record.status != "completed":
        abort(409, description="Only successful query results can be exported.")
    try:
        _record, _dataset, frame, truncated = query_history_frame(run_id, current_user.id)
    except SQLStudioError as error:
        abort(404, description=str(error))
    payload = export_dataframe(frame, file_format, spreadsheet_safe=True)
    mimetype = "text/csv; charset=utf-8" if file_format == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    filename = f"sql-results-{run_id}.{file_format}"
    response = send_file(io.BytesIO(payload), mimetype=mimetype, as_attachment=True, download_name=filename)
    if truncated:
        response.headers["X-Results-Truncated"] = "true"
    return response


@sql_studio.post("/saved")
@login_required
def save_query():
    workspace_id = _parse_workspace_id(request.form)
    workspace = owned_workspace(workspace_id, current_user.id)
    sql = request.form.get("sql", "")[:10_000]
    name = request.form.get("name", "").strip()[:120]
    description = request.form.get("description", "").strip()[:2_000]
    try:
        if not name:
            raise SQLStudioError("Enter a name for the saved query.")
        ids, datasets = _selected_tables(request.form, workspace_id)
        if not ids:
            raise SQLStudioError("Select at least one dataset table for this query.")
        parsed_params = parse_parameters(request.form.get("parameters", "{}"))
        statement = validate_query(sql, parsed_params)
        record = AnalysisHistory(
            dataset_id=ids[0], requested_by_id=current_user.id,
            analysis_type=SAVED_TYPE, status="saved",
            parameters_json={"workspace_id": workspace_id, "table_ids": ids, "sql": statement, "parameters": parsed_params},
            results_json={"name": name, "description": description, "favorite": False},
        )
        db.session.add(record)
        db.session.commit()
        flash("Query saved.", "success")
        return redirect(url_for("sql_studio.studio", workspace_id=workspace.id))
    except SQLStudioError as error:
        return _render_studio(workspace.id, sql=sql, parameters_text=request.form.get("parameters", "{}"), error=str(error)), 400
    except SQLAlchemyError:
        db.session.rollback()
        return _render_studio(workspace.id, sql=sql, error="The saved query could not be stored."), 500


@sql_studio.get("/saved/<int:query_id>")
@login_required
def open_saved_query(query_id: int):
    record = _owned_record(query_id, SAVED_TYPE)
    params = record.parameters_json or {}
    workspace_id = int(params.get("workspace_id", 0))
    owned_workspace(workspace_id, current_user.id)
    return _render_studio(
        workspace_id, sql=params.get("sql", ""),
        parameters_text=json.dumps(params.get("parameters") or {}, indent=2),
        selected_ids=params.get("table_ids", []), saved_query=record,
    )


@sql_studio.post("/saved/<int:query_id>/edit")
@login_required
def edit_saved_query(query_id: int):
    record = _owned_record(query_id, SAVED_TYPE)
    params = record.parameters_json or {}
    workspace_id = int(params.get("workspace_id", 0))
    owned_workspace(workspace_id, current_user.id)
    try:
        name = request.form.get("name", "").strip()
        if not name:
            raise SQLStudioError("Enter a name for the saved query.")
        statement = validate_query(request.form.get("sql", ""), parse_parameters(request.form.get("parameters", "{}")))
        table_ids = [int(value) for value in request.form.getlist("table_ids")]
        if not table_ids:
            raise SQLStudioError("Select at least one dataset table for this query.")
        _frames, _lookup = _load_catalog(workspace_id, table_ids)
        old_results = record.results_json or {}
        record.dataset_id = table_ids[0]
        record.parameters_json = {"workspace_id": workspace_id, "table_ids": table_ids, "sql": statement, "parameters": parse_parameters(request.form.get("parameters", "{}"))}
        record.results_json = {"name": name[:120], "description": request.form.get("description", "").strip()[:2_000], "favorite": bool(old_results.get("favorite"))}
        db.session.commit()
        flash("Saved query updated.", "success")
    except SQLStudioError as error:
        db.session.rollback()
        flash(str(error), "error")
    except SQLAlchemyError:
        db.session.rollback()
        flash("The saved query could not be updated.", "error")
    return redirect(url_for("sql_studio.studio", workspace_id=workspace_id))


@sql_studio.post("/saved/<int:query_id>/favorite")
@login_required
def favorite_query(query_id: int):
    record = _owned_record(query_id, SAVED_TYPE)
    owned_workspace(int((record.parameters_json or {}).get("workspace_id", 0)), current_user.id)
    values = record.results_json or {}
    record.results_json = {**values, "favorite": not bool(values.get("favorite"))}
    db.session.commit()
    return redirect(url_for("sql_studio.studio", workspace_id=(record.parameters_json or {}).get("workspace_id")))


@sql_studio.post("/saved/<int:query_id>/delete")
@login_required
def delete_saved_query(query_id: int):
    record = _owned_record(query_id, SAVED_TYPE)
    workspace_id = int((record.parameters_json or {}).get("workspace_id", 0))
    owned_workspace(workspace_id, current_user.id)
    db.session.delete(record)
    db.session.commit()
    flash("Saved query deleted.", "success")
    return redirect(url_for("sql_studio.studio", workspace_id=workspace_id))
