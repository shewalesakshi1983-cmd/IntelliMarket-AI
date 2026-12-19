"""Authenticated natural-language data analysis and saved conversations."""
from __future__ import annotations

from datetime import datetime, timezone

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from database import db
from ..data_hub.access import owned_dataset, owned_workspace
from ..data_hub.files import DatasetFileError, load_stored_dataset
from ..models import AnalysisHistory, Dataset, Workspace
from . import assistant
from .engine import AssistantAnalysisError, dataset_context
from .services import (ANALYSIS_TYPE, accessible_conversation, add_exchange,
                       analyze_with_provider, new_conversation)
from .provider import provider_status


def _scope():
    workspaces = list(db.session.execute(select(Workspace).where(Workspace.owner_id == current_user.id).order_by(Workspace.name)).scalars())
    datasets = list(db.session.execute(select(Dataset).join(Workspace).where(Dataset.uploaded_by_id == current_user.id, Workspace.owner_id == current_user.id).order_by(Dataset.name)).scalars())
    return workspaces, datasets


def _load_dataset(dataset_id: int):
    dataset = owned_dataset(dataset_id, current_user.id)
    workspace = owned_workspace(dataset.workspace_id, current_user.id)
    try:
        _payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
    except (OSError, DatasetFileError) as error:
        raise AssistantAnalysisError("The selected dataset file is unavailable or invalid.") from error
    return workspace, dataset, frame


def _conversation_page(row: AnalysisHistory):
    workspaces, datasets = _scope()
    try:
        workspace, dataset, frame = _load_dataset(row.dataset_id)
        context = dataset_context(frame, dataset.name)
        load_error = None
    except AssistantAnalysisError as error:
        workspace = row.dataset.workspace; dataset = row.dataset; context = None; load_error = str(error)
    results = row.results_json or {}
    history = list(db.session.execute(
        select(AnalysisHistory).join(Dataset, AnalysisHistory.dataset_id == Dataset.id)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(AnalysisHistory.analysis_type == ANALYSIS_TYPE,
               AnalysisHistory.requested_by_id == current_user.id,
               Dataset.uploaded_by_id == current_user.id,
               Workspace.owner_id == current_user.id)
        .order_by(AnalysisHistory.updated_at.desc(), AnalysisHistory.id.desc()).limit(20)
    ).scalars())
    return render_template("assistant/chat.html", conversation=row, messages=results.get("messages", []), context=context,
                           workspaces=workspaces, datasets=datasets, history=history,
                           provider=provider_status(), load_error=load_error)


@assistant.get("/")
@login_required
def index():
    workspaces, datasets = _scope()
    history = list(db.session.execute(
        select(AnalysisHistory).join(Dataset, AnalysisHistory.dataset_id == Dataset.id)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(AnalysisHistory.analysis_type == ANALYSIS_TYPE,
               AnalysisHistory.requested_by_id == current_user.id,
               Dataset.uploaded_by_id == current_user.id,
               Workspace.owner_id == current_user.id)
        .order_by(AnalysisHistory.updated_at.desc(), AnalysisHistory.id.desc()).limit(20)
    ).scalars())
    conversation_id = request.args.get("conversation_id", type=int)
    if conversation_id:
        row = accessible_conversation(conversation_id, current_user.id)
        if row is None: abort(404)
        return _conversation_page(row)
    return render_template("assistant/chat.html", conversation=None, messages=[], context=None,
                           workspaces=workspaces, datasets=datasets, history=history,
                           provider=provider_status(), load_error=None)


@assistant.get("/history")
@login_required
def history():
    _workspaces, _datasets = _scope()
    rows = list(db.session.execute(
        select(AnalysisHistory).join(Dataset, AnalysisHistory.dataset_id == Dataset.id)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(AnalysisHistory.analysis_type == ANALYSIS_TYPE,
               AnalysisHistory.requested_by_id == current_user.id,
               Dataset.uploaded_by_id == current_user.id,
               Workspace.owner_id == current_user.id)
        .order_by(AnalysisHistory.updated_at.desc(), AnalysisHistory.id.desc())
    ).scalars())
    return render_template("assistant/history.html", conversations=rows)


@assistant.post("/new")
@login_required
def start():
    workspace_id = request.form.get("workspace_id", type=int)
    dataset_id = request.form.get("dataset_id", type=int)
    if not workspace_id or not dataset_id: abort(400, description="Select a workspace and dataset.")
    workspace = owned_workspace(workspace_id, current_user.id)
    dataset = owned_dataset(dataset_id, current_user.id)
    if dataset.workspace_id != workspace.id: abort(404)
    row = new_conversation(dataset, current_user.id, workspace)
    return redirect(url_for("assistant.index", conversation_id=row.id))


@assistant.post("/<int:conversation_id>/ask")
@login_required
def ask(conversation_id: int):
    row = accessible_conversation(conversation_id, current_user.id)
    if row is None: abort(404)
    question = request.form.get("question", "").strip()
    try:
        _workspace, dataset, frame = _load_dataset(row.dataset_id)
        response = analyze_with_provider(
            frame, dataset.name, question,
            (row.results_json or {}).get("context", {}),
        )
    except AssistantAnalysisError as error:
        response = {"answer": str(error), "dataset": row.dataset.name, "chart": None,
                    "facts": [], "clarification": True,
                    "context": (row.results_json or {}).get("context", {}),
                    "mode": "local",
                    "provider_message": "Local Analytical Fallback used for this response.",
                    "explanation": None}
    if not question or len(question) > 1000:
        response["answer"] = "Enter a question of at most 1,000 characters."
        response["clarification"] = True
    add_exchange(row, question[:1000], response)
    return redirect(url_for("assistant.index", conversation_id=row.id))


@assistant.post("/<int:conversation_id>/save")
@login_required
def save(conversation_id: int):
    row = accessible_conversation(conversation_id, current_user.id)
    if row is None: abort(404)
    parameters = dict(row.parameters_json or {}); parameters["saved"] = True
    row.parameters_json = parameters; row.status = "completed"
    db.session.commit(); flash("Conversation saved.", "success")
    return redirect(url_for("assistant.index", conversation_id=row.id))


@assistant.post("/<int:conversation_id>/clear")
@login_required
def clear(conversation_id: int):
    row = accessible_conversation(conversation_id, current_user.id)
    if row is None: abort(404)
    row.results_json = {"messages": [], "context": {}}
    row.status = "active"
    row.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.session.commit(); flash("Conversation cleared. Dataset context remains selected.", "success")
    return redirect(url_for("assistant.index", conversation_id=row.id))
