"""Dataset-scoped AI Data Analyst Assistant."""
from flask import Blueprint

assistant = Blueprint("assistant", __name__, url_prefix="/assistant")

from . import routes  # noqa: E402,F401
