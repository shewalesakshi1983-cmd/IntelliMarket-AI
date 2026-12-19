"""Smart insights and anomaly detection."""

from flask import Blueprint

smart_insights = Blueprint("smart_insights", __name__, url_prefix="/smart-insights")

from . import routes  # noqa: E402,F401
