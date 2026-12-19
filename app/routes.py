"""Main page and health-check routes."""

from flask import Blueprint, current_app, jsonify, render_template
from flask_login import current_user, login_required
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from database import db

main = Blueprint("main", __name__)


@main.get("/")
def home():
    """Render the application home page."""
    return render_template("index.html")


@main.get("/health")
def health_check():
    """Report that the Flask application is responding."""
    return jsonify(status="ok")


@main.get("/dashboard")
@login_required
def dashboard():
    """Render the authenticated user's dashboard."""
    return render_template("dashboard.html")


@main.get("/db-health")
def database_health_check():
    """Check database connectivity without exposing connection details."""
    try:
        db.session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.error("Database connectivity check failed.")
        return jsonify(status="error", database="unavailable"), 503

    return jsonify(status="ok", database="connected")