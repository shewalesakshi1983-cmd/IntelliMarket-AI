"""Dataset model."""

from __future__ import annotations

from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import db

from .base import TimestampMixin, TABLE_OPTIONS


class Dataset(TimestampMixin, db.Model):
    """A dataset file and its metadata within a workspace."""

    __tablename__ = "datasets"
    __table_args__ = (
        Index("ix_datasets_workspace_created", "workspace_id", "created_at"),
        Index("ix_datasets_uploaded_by", "uploaded_by_id"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    workspace_id: Mapped[int] = mapped_column(
        ForeignKey("workspaces.id", ondelete="RESTRICT"),
        nullable=False,
    )
    uploaded_by_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text())
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    file_format: Mapped[str] = mapped_column(String(40), nullable=False)
    file_size_bytes: Mapped[int | None] = mapped_column(BigInteger())
    row_count: Mapped[int | None] = mapped_column(BigInteger())
    schema_json: Mapped[dict[str, Any] | None] = mapped_column(JSON())
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON())

    workspace: Mapped[Workspace] = relationship(back_populates="datasets")
    uploaded_by: Mapped[User] = relationship(back_populates="uploaded_datasets")
    analyses: Mapped[list[AnalysisHistory]] = relationship(back_populates="dataset")
