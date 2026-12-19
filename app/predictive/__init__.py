"""Dataset owned predictive analytics module."""
from flask import Blueprint

predictive = Blueprint("predictive", __name__, url_prefix="/predictive")

from . import routes  # noqa: E402,F401
