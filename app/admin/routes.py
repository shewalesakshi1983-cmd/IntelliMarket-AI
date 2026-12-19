"""Role-protected administration pages and account actions."""
from __future__ import annotations

from datetime import datetime, timedelta

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import func, select

from database import db
from ..models import ActivityLog, Dataset, Report, User, Workspace
from ..services.audit import write_audit
from . import admin
from .security import admin_required


def _user_or_404(user_id: int, *, lock: bool = False) -> User:
    statement = select(User).where(User.id == user_id)
    if lock:
        statement = statement.with_for_update()
    user = db.session.execute(statement).scalar_one_or_none()
    if user is None:
        abort(404)
    return user


def _active_admin_count(*, lock: bool = False) -> int:
    statement = select(User.id).where(User.role == "admin", User.is_active.is_(True))
    if lock:
        statement = statement.with_for_update()
    return len(db.session.execute(statement).scalars().all())


@admin.get("/")
@admin_required
def dashboard():
    counts = {
        "users": db.session.scalar(select(func.count(User.id))) or 0,
        "active_users": db.session.scalar(select(func.count(User.id)).where(User.is_active.is_(True))) or 0,
        "inactive_users": db.session.scalar(select(func.count(User.id)).where(User.is_active.is_(False))) or 0,
        "workspaces": db.session.scalar(select(func.count(Workspace.id))) or 0,
        "datasets": db.session.scalar(select(func.count(Dataset.id))) or 0,
        "reports": db.session.scalar(select(func.count(Report.id))) or 0,
    }
    recent = db.session.execute(select(ActivityLog).order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc()).limit(25)).scalars().all()
    security = db.session.execute(select(ActivityLog).where(
        ActivityLog.action.like("auth.%") | ActivityLog.action.like("security.%") | ActivityLog.action.like("admin.%")
    ).order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc()).limit(15)).scalars().all()
    return render_template("admin/dashboard.html", counts=counts, recent=recent, security=security)


@admin.get("/users")
@admin_required
def users():
    query = request.args.get("q", "").strip()[:120]
    role = request.args.get("role", "")
    status = request.args.get("status", "")
    page = request.args.get("page", 1, type=int)
    if role not in {"", "admin", "user"} or status not in {"", "active", "inactive"}:
        abort(400)
    page = max(1, page or 1)
    statement = select(User)
    count_statement = select(func.count(User.id))
    if query:
        condition = User.username.ilike(f"%{query}%") | User.email.ilike(f"%{query}%")
        statement = statement.where(condition); count_statement = count_statement.where(condition)
    if role:
        statement = statement.where(User.role == role); count_statement = count_statement.where(User.role == role)
    if status:
        active = status == "active"
        statement = statement.where(User.is_active.is_(active)); count_statement = count_statement.where(User.is_active.is_(active))
    total = db.session.scalar(count_statement) or 0
    items = db.session.execute(statement.order_by(User.created_at.desc(), User.id.desc()).offset((page-1)*25).limit(25)).scalars().all()
    return render_template("admin/users.html", users=items, query=query, role=role, status=status,
                           page=page, pages=max(1, (total+24)//25), total=total)


@admin.get("/users/<int:user_id>")
@admin_required
def user_detail(user_id: int):
    user = _user_or_404(user_id)
    activity = db.session.execute(select(ActivityLog).where(ActivityLog.user_id == user_id)
                                  .order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc()).limit(100)).scalars().all()
    return render_template("admin/user_detail.html", user=user, activity=activity)


@admin.post("/users/<int:user_id>/status")
@admin_required
def change_status(user_id: int):
    user = _user_or_404(user_id, lock=True)
    operation = request.form.get("operation", "")
    if operation not in {"activate", "deactivate"}:
        abort(400)
    new_status = operation == "activate"
    if user.is_active == new_status:
        flash("Account status is already set that way.", "info")
        return redirect(url_for("admin.user_detail", user_id=user.id))
    # Explicitly prevent self-lockout and loss of the last active administrator.
    from flask_login import current_user
    if not new_status and user.is_admin and _active_admin_count(lock=True) <= 1:
        flash("The last active administrator cannot be deactivated.", "error")
        return redirect(url_for("admin.user_detail", user_id=user.id))
    if not new_status and user.id == current_user.id:
        flash("You cannot deactivate your own administrator account.", "error")
        return redirect(url_for("admin.user_detail", user_id=user.id))
    previous = user.is_active
    user.is_active = new_status
    write_audit("admin.account_activated" if new_status else "admin.account_deactivated",
                actor_id=current_user.id, entity_type="user", entity_id=user.id,
                details={"is_active": new_status, "previous_is_active": previous,
                         "target_user_id": user.id})
    db.session.commit()
    flash("Account activated." if new_status else "Account deactivated.", "success")
    return redirect(url_for("admin.user_detail", user_id=user.id))


@admin.post("/users/<int:user_id>/role")
@admin_required
def change_role(user_id: int):
    from flask_login import current_user
    user = _user_or_404(user_id, lock=True)
    new_role = request.form.get("role", "")
    if new_role not in {"admin", "user"}:
        abort(400)
    if user.role == new_role:
        flash("Account already has that role.", "info")
        return redirect(url_for("admin.user_detail", user_id=user.id))
    if user.is_active and user.role == "admin" and new_role != "admin" and _active_admin_count(lock=True) <= 1:
        flash("The last active administrator cannot be demoted.", "error")
        return redirect(url_for("admin.user_detail", user_id=user.id))
    if user.id == current_user.id and new_role != "admin":
        flash("You cannot remove your own administrator access.", "error")
        return redirect(url_for("admin.user_detail", user_id=user.id))
    previous = user.role
    user.role = new_role
    write_audit("admin.role_changed", actor_id=current_user.id, entity_type="user", entity_id=user.id,
                details={"role": new_role, "previous_role": previous, "target_user_id": user.id})
    db.session.commit()
    flash("User role updated.", "success")
    return redirect(url_for("admin.user_detail", user_id=user.id))


def _filtered_logs(security_only: bool = False):
    action = request.args.get("action", "").strip()[:100]
    date_from = request.args.get("from", "")
    date_to = request.args.get("to", "")
    page = max(1, request.args.get("page", 1, type=int) or 1)
    statement = select(ActivityLog)
    if security_only:
        statement = statement.where(ActivityLog.action.like("auth.%") | ActivityLog.action.like("security.%") | ActivityLog.action.like("admin.%"))
    if action:
        statement = statement.where(ActivityLog.action == action)
    try:
        if date_from:
            start = datetime.strptime(date_from, "%Y-%m-%d")
            statement = statement.where(ActivityLog.created_at >= start)
        if date_to:
            end = datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=1)
            statement = statement.where(ActivityLog.created_at < end)
    except ValueError:
        abort(400)
    total_statement = select(func.count()).select_from(statement.order_by(None).subquery())
    total = db.session.scalar(total_statement) or 0
    items = db.session.execute(statement.order_by(ActivityLog.created_at.desc(), ActivityLog.id.desc()).offset((page-1)*50).limit(50)).scalars().all()
    return items, {"action": action, "from": date_from, "to": date_to,
                   "page": page, "pages": max(1, (total+49)//50), "total": total}


@admin.get("/audit")
@admin_required
def audit_logs():
    items, filters = _filtered_logs()
    return render_template("admin/audit.html", logs=items, filters=filters, heading="Audit log", security_only=False)


@admin.get("/security")
@admin_required
def security_events():
    items, filters = _filtered_logs(security_only=True)
    return render_template("admin/audit.html", logs=items, filters=filters, heading="Security events", security_only=True)
