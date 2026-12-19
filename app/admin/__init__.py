"""Administrator dashboard, account management, and audit log viewer."""
from flask import Blueprint

admin = Blueprint("admin", __name__, url_prefix="/admin")

from . import routes  # noqa: E402,F401
