"""Server-side administrator authorization and first-admin CLI bootstrap."""
from __future__ import annotations

from functools import wraps

import click
from flask import abort, current_app
from flask_login import current_user, login_required
from sqlalchemy import func, select

from database import db
from ..models import User
from ..services.audit import write_audit


def admin_required(view):
    """Require both a valid login and the persisted administrator role."""
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            write_audit("security.admin_denied", actor_id=current_user.id,
                        entity_type="route", entity_id=request_endpoint())
            db.session.commit()
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def request_endpoint() -> str:
    from flask import request
    return request.endpoint or "unknown"


def register_cli(app) -> None:
    """Register an OS-operator-only, one-time first administrator bootstrap."""
    @app.cli.command("admin-promote-first")
    @click.argument("email")
    def admin_promote_first(email: str):
        """Promote an existing account only when no administrator exists yet."""
        active_admins = db.session.scalar(select(func.count(User.id)).where(
            User.role == "admin", User.is_active.is_(True))) or 0
        if active_admins:
            raise click.ClickException("An active administrator already exists; use the admin UI.")
        target = db.session.execute(select(User).where(func.lower(User.email) == email.strip().lower())).scalar_one_or_none()
        if target is None or not target.is_active:
            raise click.ClickException("Choose an existing active account.")
        target.role = "admin"
        write_audit("admin.bootstrap", actor_id=None, entity_type="user", entity_id=target.id,
                    details={"role": "admin", "target_user_id": target.id})
        db.session.commit()
        click.echo(f"Administrator role granted to user ID {target.id}.")
