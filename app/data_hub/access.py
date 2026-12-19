"""Shared ownership checks for workspace datasets."""

from flask import abort
from sqlalchemy import select

from database import db

from ..models import Dataset, Workspace


def owned_workspace(workspace_id: int, user_id: int) -> Workspace:
    """Return a workspace owned by the given user or raise 404."""
    statement = select(Workspace).where(
        Workspace.id == workspace_id,
        Workspace.owner_id == user_id,
    )
    workspace = db.session.execute(statement).scalar_one_or_none()
    if workspace is None:
        abort(404)
    return workspace


def owned_dataset(dataset_id: int, user_id: int) -> Dataset:
    """Return a dataset uploaded by the user into their owned workspace."""
    statement = (
        select(Dataset)
        .join(Workspace, Dataset.workspace_id == Workspace.id)
        .where(
            Dataset.id == dataset_id,
            Dataset.uploaded_by_id == user_id,
            Workspace.owner_id == user_id,
        )
    )
    dataset = db.session.execute(statement).scalar_one_or_none()
    if dataset is None:
        abort(404)
    return dataset
