"""Generated report model."""

from __future__ import annotations

from sqlalchemy import ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import db

from .base import TimestampMixin, TABLE_OPTIONS


class Report(TimestampMixin, db.Model):
    """A generated report associated with an analysis."""

    __tablename__ = "reports"
    __table_args__ = (
        Index("ix_reports_analysis_created", "analysis_history_id", "created_at"),
        Index("ix_reports_created_by", "created_by_id"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_history_id: Mapped[int] = mapped_column(
        ForeignKey("analysis_histories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_by_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    report_type: Mapped[str] = mapped_column(String(60), nullable=False)
    file_format: Mapped[str] = mapped_column(String(20), nullable=False)
    storage_key: Mapped[str | None] = mapped_column(String(1024))
    description: Mapped[str | None] = mapped_column(Text())

    analysis: Mapped[AnalysisHistory] = relationship(back_populates="reports")
    created_by: Mapped[User] = relationship(back_populates="reports")
