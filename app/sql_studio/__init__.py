"""Read-only SQL workspaces over datasets a user owns."""

from flask import Blueprint

sql_studio = Blueprint("sql_studio", __name__, url_prefix="/sql")

from . import routes  # noqa: E402,F401
