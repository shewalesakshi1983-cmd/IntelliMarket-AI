"""Authenticated exploratory data analysis."""

from flask import Blueprint

eda = Blueprint("eda", __name__, url_prefix="/eda")

from . import routes  # noqa: E402,F401
