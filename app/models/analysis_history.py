"""Analysis execution history model."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, JSON, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import db

from .base import TimestampMixin, TABLE_OPTIONS


class AnalysisHistory(TimestampMixin, db.Model):
    """A user's analysis run against a dataset, including parameters and results."""

    __tablename__ = "analysis_histories"
    __table_args__ = (
        Index("ix_analysis_histories_dataset_created", "dataset_id", "created_at"),
        Index("ix_analysis_histories_requested_by", "requested_by_id"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_id: Mapped[int] = mapped_column(
        ForeignKey("datasets.id", ondelete="RESTRICT"),
        nullable=False,
    )
    requested_by_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    analysis_type: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
    )
    parameters_json: Mapped[dict[str, Any] | None] = mapped_column(JSON())
    results_json: Mapped[dict[str, Any] | None] = mapped_column(JSON())
    error_message: Mapped[str | None] = mapped_column(Text())
    started_at: Mapped[datetime | None] = mapped_column(DateTime())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime())

    dataset: Mapped[Dataset] = relationship(back_populates="analyses")
    requested_by: Mapped[User] = relationship(back_populates="analyses")
    reports: Mapped[list[Report]] = relationship(back_populates="analysis")
