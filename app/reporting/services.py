"""Persistence and private artifact storage for generated reports."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app
from sqlalchemy import func, select
from werkzeug.utils import secure_filename

from database import db
from ..models import AnalysisHistory, Dataset, Report, Workspace
from ..services.audit import write_audit

_KEY = re.compile(r"^[0-9a-f]{32}\.(pdf|html|xlsx|csv)$")


def report_for_user(report_id: int, user_id: int) -> Report | None:
    return db.session.execute(select(Report).join(AnalysisHistory, Report.analysis_history_id == AnalysisHistory.id).join(Dataset, AnalysisHistory.dataset_id == Dataset.id).join(Workspace, Dataset.workspace_id == Workspace.id).where(Report.id == report_id, Report.created_by_id == user_id, Dataset.uploaded_by_id == user_id, Workspace.owner_id == user_id)).scalar_one_or_none()


def report_path(storage_key: str) -> Path:
    if not _KEY.fullmatch(storage_key or ""):
        raise ValueError("Invalid report storage key")
    root = Path(current_app.config["REPORT_STORAGE_FOLDER"]).resolve()
    path = (root / storage_key).resolve()
    if path.parent != root:
        raise ValueError("Invalid report storage key")
    return path


def save_report(user_id: int, dataset: Dataset, config: dict, bundle: dict, output_format: str, payload: bytes) -> Report:
    storage_key = uuid.uuid4().hex + "." + output_format
    path = report_path(storage_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as output:
        output.write(payload)
    try:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        analysis = AnalysisHistory(dataset_id=dataset.id, requested_by_id=user_id, analysis_type="report_generation", status="completed", parameters_json={"config": config, "format": output_format}, results_json={"rows": bundle["row_count"], "columns": bundle["columns"], "overview": bundle["overview"], "generated_at": bundle["generated_at"]}, started_at=now, completed_at=now)
        db.session.add(analysis); db.session.flush()
        report = Report(analysis_history_id=analysis.id, created_by_id=user_id, name=bundle["title"], report_type=bundle["report_type"], file_format=output_format, storage_key=storage_key, description=bundle["description"] or None)
        db.session.add(report); db.session.flush()
        # The generation event is written in the same transaction as the report.
        write_audit("report.generated", actor_id=user_id, entity_type="report",
                    entity_id=report.id, workspace_id=dataset.workspace_id,
                    details={"report_type": report.report_type, "file_format_out": output_format})
        db.session.commit()
        return report
    except Exception:
        db.session.rollback()
        path.unlink(missing_ok=True)
        raise


def display_filename(report: Report) -> str:
    return (secure_filename(report.name) or "report")[:120] + "." + report.file_format


def delete_report(report: Report) -> None:
    key = report.storage_key
    analysis = report.analysis
    report_id, actor_id = report.id, report.created_by_id
    workspace_id = analysis.dataset.workspace_id
    report_type, output_format = report.report_type, report.file_format
    db.session.delete(report)
    db.session.flush()
    remaining = db.session.scalar(select(func.count(Report.id)).where(Report.analysis_history_id == analysis.id))
    if analysis.analysis_type == "report_generation" and not remaining:
        db.session.delete(analysis)
    write_audit("report.deleted", actor_id=actor_id, entity_type="report", entity_id=report_id,
                workspace_id=workspace_id,
                details={"report_type": report_type, "file_format_out": output_format})
    db.session.commit()
    if key:
        try: report_path(key).unlink(missing_ok=True)
        except (OSError, ValueError): pass
