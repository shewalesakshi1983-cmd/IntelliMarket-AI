"""Dataset upload and integration routes."""

from flask import Blueprint

data_hub = Blueprint("data_hub", __name__)

from . import routes  # noqa: E402,F401
