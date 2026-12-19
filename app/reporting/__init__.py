"""Reporting and export center for owned workspace datasets."""

from flask import Blueprint

reporting = Blueprint("reporting", __name__, url_prefix="/reports")

from . import routes  # noqa: E402,F401
