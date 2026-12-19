"""Workspace model."""

from __future__ import annotations

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import db

from .base import TimestampMixin, TABLE_OPTIONS


class Workspace(TimestampMixin, db.Model):
    """A user's workspace and the parent scope for datasets."""

    __tablename__ = "workspaces"
    __table_args__ = (
        UniqueConstraint("owner_id", "slug", name="uq_workspaces_owner_slug"),
        Index("ix_workspaces_owner_created", "owner_id", "created_at"),
        TABLE_OPTIONS,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(140), nullable=False)
    description: Mapped[str | None] = mapped_column(Text())

    owner: Mapped[User] = relationship(back_populates="workspaces")
    datasets: Mapped[list[Dataset]] = relationship(back_populates="workspace")
    activity_logs: Mapped[list[ActivityLog]] = relationship(back_populates="workspace")
