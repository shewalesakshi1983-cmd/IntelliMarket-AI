"""Business intelligence dashboards for owned workspace datasets."""

from flask import Blueprint

bi = Blueprint("bi", __name__, url_prefix="/bi")

from . import routes  # noqa: E402,F401
