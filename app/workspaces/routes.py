"""Authenticated workspace CRUD routes."""

from __future__ import annotations

import re
import unicodedata

from flask import abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from database import db

from ..models import Workspace
from ..services.audit import write_audit
from . import workspaces
from .forms import WorkspaceForm


def _slugify(value: str) -> str:
    """Normalize a workspace name into a URL-friendly ASCII slug."""
    normalized = unicodedata.normalize("NFKD", value)
    ascii_name = normalized.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")


def _owned_workspace(workspace_id: int) -> Workspace:
    """Return a workspace owned by the active user, hiding other owners' data."""
    statement = select(Workspace).where(
        Workspace.id == workspace_id,
        Workspace.owner_id == current_user.id,
    )
    workspace = db.session.execute(statement).scalar_one_or_none()
    if workspace is None:
        abort(404)
    return workspace


def _unique_slug(name: str, owner_id: int, exclude_id: int | None = None) -> str:
    """Choose an unused slug within one user's workspaces."""
    base = _slugify(name) or "workspace"
    base = base[:140]
    suffix = 1

    while True:
        candidate = base if suffix == 1 else f"{base[: 139 - len(str(suffix))]}-{suffix}"
        statement = select(Workspace.id).where(
            Workspace.owner_id == owner_id,
            Workspace.slug == candidate,
        )
        if exclude_id is not None:
            statement = statement.where(Workspace.id != exclude_id)
        if db.session.execute(statement).first() is None:
            return candidate
        suffix += 1


@workspaces.get("/")
@login_required
def list_workspaces():
    """List only the active user's workspaces, optionally searching by name."""
    search = request.args.get("q", "").strip()
    statement = select(Workspace).where(Workspace.owner_id == current_user.id)
    if search:
        statement = statement.where(Workspace.name.ilike(f"%{search}%"))
    statement = statement.order_by(Workspace.updated_at.desc(), Workspace.id.desc())
    items = db.session.execute(statement).scalars().all()
    return render_template("workspaces/list.html", workspaces=items, search=search)


@workspaces.route("/new", methods=["GET", "POST"])
@login_required
def create_workspace():
    """Create a workspace owned by the active user."""
    form = WorkspaceForm()
    if form.validate_on_submit():
        name = form.name.data.strip()
        if not name:
            form.name.errors.append("Enter a workspace name.")
            return render_template("workspaces/form.html", form=form, heading="New workspace")

        description = (form.description.data or "").strip() or None
        for _ in range(5):
            slug = _unique_slug(name, current_user.id)
            workspace = Workspace(
                owner_id=current_user.id,
                name=name,
                slug=slug,
                description=description,
            )
            db.session.add(workspace)
            try:
                db.session.flush()
                write_audit("workspace.created", actor_id=current_user.id,
                            entity_type="workspace", entity_id=workspace.id, workspace_id=workspace.id)
                db.session.commit()
            except IntegrityError:
                db.session.rollback()
                collision = db.session.execute(
                    select(Workspace.id).where(
                        Workspace.owner_id == current_user.id,
                        Workspace.slug == slug,
                    )
                ).first()
                if collision:
                    continue
                current_app.logger.error("Workspace creation failed.")
                flash("The workspace could not be created. Please try again.", "error")
                return render_template(
                    "workspaces/form.html",
                    form=form,
                    heading="New workspace",
                ), 500
            except SQLAlchemyError:
                db.session.rollback()
                current_app.logger.error("Workspace creation failed.")
                flash("The workspace could not be created. Please try again.", "error")
                return render_template(
                    "workspaces/form.html",
                    form=form,
                    heading="New workspace",
                ), 500

            flash("Workspace created.", "success")
            return redirect(url_for("workspaces.workspace_detail", workspace_id=workspace.id))

        flash("A workspace with that name is being created. Please try again.", "error")
        return render_template("workspaces/form.html", form=form, heading="New workspace"), 409

    return render_template("workspaces/form.html", form=form, heading="New workspace")


@workspaces.get("/<int:workspace_id>")
@login_required
def workspace_detail(workspace_id: int):
    """Show one of the active user's workspaces."""
    workspace = _owned_workspace(workspace_id)
    return render_template("workspaces/detail.html", workspace=workspace)


@workspaces.route("/<int:workspace_id>/edit", methods=["GET", "POST"])
@login_required
def edit_workspace(workspace_id: int):
    """Edit a workspace only when owned by the active user."""
    workspace = _owned_workspace(workspace_id)
    form = WorkspaceForm(obj=workspace)
    if form.validate_on_submit():
        name = form.name.data.strip()
        if not name:
            form.name.errors.append("Enter a workspace name.")
            return render_template(
                "workspaces/form.html",
                form=form,
                heading="Edit workspace",
            )

        if name != workspace.name:
            workspace.slug = _unique_slug(name, current_user.id, exclude_id=workspace.id)
        workspace.name = name
        workspace.description = (form.description.data or "").strip() or None

        try:
            write_audit("workspace.updated", actor_id=current_user.id,
                        entity_type="workspace", entity_id=workspace.id, workspace_id=workspace.id)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            current_app.logger.error("Workspace update failed.")
            flash("The workspace could not be updated because its name conflicts.", "error")
            return render_template(
                "workspaces/form.html",
                form=form,
                heading="Edit workspace",
            ), 409
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.error("Workspace update failed.")
            flash("The workspace could not be updated. Please try again.", "error")
            return render_template(
                "workspaces/form.html",
                form=form,
                heading="Edit workspace",
            ), 500

        flash("Workspace updated.", "success")
        return redirect(url_for("workspaces.workspace_detail", workspace_id=workspace.id))

    return render_template("workspaces/form.html", form=form, heading="Edit workspace")


@workspaces.route("/<int:workspace_id>/delete", methods=["GET", "POST"])
@login_required
def delete_workspace(workspace_id: int):
    """Confirm and delete an owned workspace without cascading its data."""
    workspace = _owned_workspace(workspace_id)
    if request.method == "GET":
        return render_template("workspaces/delete.html", workspace=workspace)

    workspace_id = workspace.id
    db.session.delete(workspace)
    try:
        write_audit("workspace.deleted", actor_id=current_user.id,
                    entity_type="workspace", entity_id=workspace_id)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        current_app.logger.warning("Workspace deletion blocked by related records.")
        flash(
            "This workspace cannot be deleted while it contains related data.",
            "error",
        )
        return redirect(
            url_for("workspaces.workspace_detail", workspace_id=workspace_id)
        ), 409
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.error("Workspace deletion failed.")
        flash("The workspace could not be deleted. Please try again.", "error")
        return redirect(
            url_for("workspaces.workspace_detail", workspace_id=workspace_id)
        ), 500

    flash("Workspace deleted.", "success")
    return redirect(url_for("workspaces.list_workspaces"))
