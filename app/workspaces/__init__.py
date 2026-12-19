"""Workspace management routes and forms."""

from flask import Blueprint

workspaces = Blueprint("workspaces", __name__, url_prefix="/workspaces")

from . import routes  # noqa: E402,F401
