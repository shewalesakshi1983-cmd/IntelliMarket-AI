"""Private JSON model artifacts and AnalysisHistory-backed model registry."""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import current_app
from sqlalchemy import func, select

from database import db
from ..models import AnalysisHistory, Dataset, Workspace

_ARTIFACT_KEY = re.compile(r"^[0-9a-f]{32}\.json$")
TASK_TYPES = {"forecast": "predictive_forecast", "churn": "predictive_churn", "segmentation": "predictive_segmentation"}


def artifact_path(key: str) -> Path:
    if not _ARTIFACT_KEY.fullmatch(key or ""):
        raise ValueError("Invalid model artifact key")
    root = Path(current_app.config["PREDICTION_MODEL_STORAGE_FOLDER"]).resolve()
    path = (root / key).resolve()
    if path.parent != root:
        raise ValueError("Invalid model artifact key")
    return path


def save_model(user_id: int, dataset: Dataset, task: str, parameters: dict[str, Any], result: dict[str, Any]) -> AnalysisHistory:
    if task not in TASK_TYPES:
        raise ValueError("Unsupported prediction task")
    key = uuid.uuid4().hex + ".json"
    path = artifact_path(key); path.parent.mkdir(parents=True, exist_ok=True)
    version = int(db.session.scalar(select(func.count(AnalysisHistory.id)).where(AnalysisHistory.dataset_id == dataset.id, AnalysisHistory.requested_by_id == user_id, AnalysisHistory.analysis_type == TASK_TYPES[task])) or 0) + 1
    artifact = {"format_version": 1, "task": task, "algorithm": result.get("algorithm"), "version": version,
                "dataset_id": dataset.id, "feature_names": result.get("feature_names", []),
                "parameters": parameters, "model": result.get("artifacts", {})}
    if task == "forecast" and result.get("history"):
        artifact["model"].update({"forecast_origin": result["history"][-1]["date"], "history_length": len(result["history"])})
    try:
        with path.open("x", encoding="utf-8") as stream:
            json.dump(artifact, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        summary = {k: v for k, v in result.items() if k not in {"artifacts", "customer_predictions", "assignments", "history", "test", "forecast"}}
        summary["artifact_key"] = key
        summary["version"] = version
        row = AnalysisHistory(dataset_id=dataset.id, requested_by_id=user_id, analysis_type=TASK_TYPES[task], status="completed", parameters_json={**parameters, "task": task, "version": version}, results_json=summary, started_at=now, completed_at=now)
        db.session.add(row); db.session.commit(); return row
    except Exception:
        db.session.rollback(); path.unlink(missing_ok=True); raise


def load_model(row: AnalysisHistory, user_id: int) -> dict[str, Any]:
    if row.requested_by_id != user_id or row.analysis_type not in TASK_TYPES.values() or not row.results_json:
        raise FileNotFoundError("Model is unavailable")
    try:
        path = artifact_path(str(row.results_json.get("artifact_key", "")))
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        raise FileNotFoundError("Model artifact is unavailable or invalid") from error
    if artifact.get("dataset_id") != row.dataset_id or TASK_TYPES.get(artifact.get("task")) != row.analysis_type or artifact.get("format_version") != 1:
        raise FileNotFoundError("Model artifact metadata does not match its history record")
    return artifact
