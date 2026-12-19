"""Dataset quality profiling and cleaning."""

from flask import Blueprint

data_quality = Blueprint("data_quality", __name__)

from . import routes  # noqa: E402,F401
