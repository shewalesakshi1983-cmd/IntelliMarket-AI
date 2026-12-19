"""User account model."""

from __future__ import annotations

from flask_login import UserMixin
from sqlalchemy import Boolean, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from database import db

from .base import TimestampMixin, TABLE_OPTIONS


class User(UserMixin, TimestampMixin, db.Model):
    """An authenticated IntelliMarket user; only password hashes are stored."""

    __tablename__ = "users"
    __table_args__ = TABLE_OPTIONS

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(
        String(320),
        nullable=False,
        unique=True,
        index=True,
    )
    username: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
        unique=True,
        index=True,
    )
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("1"),
    )
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="user", server_default=text("'user'")
    )

    @property
    def is_admin(self) -> bool:
        """Whether this account has the persisted administrator role."""
        return self.role == "admin"

    workspaces: Mapped[list[Workspace]] = relationship(back_populates="owner")
    uploaded_datasets: Mapped[list[Dataset]] = relationship(back_populates="uploaded_by")
    analyses: Mapped[list[AnalysisHistory]] = relationship(back_populates="requested_by")
    reports: Mapped[list[Report]] = relationship(back_populates="created_by")
    activity_logs: Mapped[list[ActivityLog]] = relationship(back_populates="user")

    def set_password(self, password: str) -> None:
        """Hash a non-empty password for storage."""
        if not password:
            raise ValueError("Password must not be empty.")
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        """Check a candidate password against the stored hash."""
        return check_password_hash(self.password_hash, password)
