"""Reusable, ownership-checked SQL execution history result loading."""

from __future__ import annotations

import pandas as pd
from sqlalchemy import select

from database import db
from ..data_hub.files import DatasetFileError, load_stored_dataset
from ..models import AnalysisHistory, Dataset, Workspace
from .engine import MAX_QUERY_CELLS, MAX_QUERY_TABLES, SQLStudioError, create_readonly_catalog, execute_all_for_export, table_name


def query_history_frame(run_id: int, user_id: int) -> tuple[AnalysisHistory, Dataset, pd.DataFrame, bool]:
    """Re-execute an owned successful SQL run against its saved dataset selection."""
    record = db.session.execute(
        select(AnalysisHistory).where(
            AnalysisHistory.id == run_id,
            AnalysisHistory.requested_by_id == user_id,
            AnalysisHistory.analysis_type == "sql_execution",
            AnalysisHistory.status == "completed",
        )
    ).scalar_one_or_none()
    if record is None:
        raise SQLStudioError("The SQL execution is unavailable.")
    parameters = record.parameters_json or {}
    try:
        workspace_id = int(parameters.get("workspace_id", 0))
        identifiers = list(dict.fromkeys(int(item) for item in parameters.get("table_ids", [])))
    except (TypeError, ValueError) as error:
        raise SQLStudioError("The saved SQL run has invalid table metadata.") from error
    if not identifiers or len(identifiers) > MAX_QUERY_TABLES:
        raise SQLStudioError("The SQL run has no available dataset tables.")
    statement = (
        select(Dataset)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(
            Dataset.id.in_(identifiers), Dataset.workspace_id == workspace_id,
            Dataset.uploaded_by_id == user_id, Workspace.owner_id == user_id,
        )
    )
    accessible = {item.id: item for item in db.session.execute(statement).scalars().all()}
    if set(identifiers) - set(accessible):
        raise SQLStudioError("The SQL run refers to a dataset you can no longer access.")
    anchor = accessible.get(record.dataset_id)
    if anchor is None:
        raise SQLStudioError("The SQL run's source dataset is unavailable.")
    frames: dict[str, pd.DataFrame] = {}
    cells = 0
    for dataset_id in identifiers:
        item = accessible[dataset_id]
        try:
            _payload, frame = load_stored_dataset(item.storage_key, item.file_format)
        except (OSError, DatasetFileError) as error:
            raise SQLStudioError(f"Dataset '{item.name}' is unavailable or invalid.") from error
        cells += len(frame) * len(frame.columns)
        if cells > MAX_QUERY_CELLS:
            raise SQLStudioError("The saved SQL run exceeds the current in-memory result limit.")
        frames[table_name(item.id, item.name)] = frame
    connection = create_readonly_catalog(frames)
    try:
        names, rows, truncated = execute_all_for_export(
            connection, str(parameters.get("sql", "")), parameters.get("parameters") or {}
        )
    finally:
        connection.close()
    return record, anchor, pd.DataFrame(rows, columns=names), truncated
