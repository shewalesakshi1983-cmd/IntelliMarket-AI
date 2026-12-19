"""Flask application package and factory."""

import os

from flask import Flask, request
from flask_login import LoginManager, current_user
from flask_wtf.csrf import CSRFProtect
from werkzeug.exceptions import RequestEntityTooLarge

from config import Config, ProductionConfig
from database import db

from . import models
from .auth import auth as auth_blueprint
from .auth.user_loader import load_user
from .routes import main as main_blueprint
from .workspaces import workspaces as workspaces_blueprint
from .data_hub import data_hub as data_hub_blueprint
from .data_quality import data_quality as data_quality_blueprint
from .eda import eda as eda_blueprint
from .bi import bi as bi_blueprint
from .sql_studio import sql_studio as sql_studio_blueprint
from .reporting import reporting as reporting_blueprint
from .predictive import predictive as predictive_blueprint
from .assistant import assistant as assistant_blueprint
from .smart_insights import smart_insights as smart_insights_blueprint
from .admin import admin as admin_blueprint
from .admin.security import register_cli as register_admin_cli
from .services.audit import write_audit

login_manager = LoginManager()
login_manager.login_view = "auth.login"
login_manager.login_message = "Please log in to access that page."
login_manager.login_message_category = "info"
csrf = CSRFProtect()


def create_app(config_object: type[Config] | None = None) -> Flask:
    """Create and configure a Flask application instance."""
    if config_object is None:
        config_object = (
            ProductionConfig
            if os.environ.get("APP_ENV", "").strip().lower() == "production"
            else Config
        )
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config.from_object(config_object)
    app.logger.setLevel(app.config.get("LOG_LEVEL", "INFO"))
    # Keep browser sessions bounded; existing HttpOnly/SameSite/Secure cookie policy applies.
    from datetime import timedelta
    app.config.setdefault("PERMANENT_SESSION_LIFETIME", timedelta(minutes=30))
    app.config.setdefault("SESSION_REFRESH_EACH_REQUEST", False)
    app.config.setdefault("REMEMBER_COOKIE_HTTPONLY", True)
    app.config.setdefault("REMEMBER_COOKIE_SAMESITE", "Lax")
    app.config.setdefault("REMEMBER_COOKIE_SECURE", app.config.get("SESSION_COOKIE_SECURE", False))
    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY must be configured before starting the application.")
    if app.config.get("IS_PRODUCTION"):
        database_uri = app.config.get("SQLALCHEMY_DATABASE_URI")
        required_environment = tuple(
            os.environ.get(name, "").strip()
            for name in ("DB_USER", "DB_PASSWORD", "DB_HOST", "DB_NAME")
        )
        required_values = (
            str(app.config.get("SECRET_KEY") or ""),
            *required_environment,
            str(database_uri.username or ""),
            str(database_uri.password or ""),
            str(database_uri.host or ""),
            str(database_uri.database or ""),
        )
        placeholder_markers = ("replace_with", "change_me", "changeme", "your_")
        has_placeholder = any(
            marker in value.lower()
            for value in required_values
            for marker in placeholder_markers
        )
        if (not all(required_environment) or not all(required_values[5:])
                or len(required_values[0]) < 32 or has_placeholder):
            raise RuntimeError(
                "Production requires a 32-character SECRET_KEY and non-placeholder "
                "DB_USER, DB_PASSWORD, DB_HOST, and DB_NAME values."
            )
        if (app.config.get("DEBUG") or not app.config.get("SESSION_COOKIE_SECURE")
                or not app.config.get("WTF_CSRF_ENABLED")):
            raise RuntimeError(
                "Production requires DEBUG off, secure session cookies, and CSRF enabled."
            )

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)
    login_manager.user_loader(load_user)
    app.register_blueprint(main_blueprint)
    app.register_blueprint(auth_blueprint)
    app.register_blueprint(workspaces_blueprint)
    app.register_blueprint(data_hub_blueprint)
    app.register_blueprint(data_quality_blueprint)
    app.register_blueprint(eda_blueprint)
    app.register_blueprint(bi_blueprint)
    app.register_blueprint(sql_studio_blueprint)
    app.register_blueprint(reporting_blueprint)
    app.register_blueprint(predictive_blueprint)
    app.register_blueprint(assistant_blueprint)
    app.register_blueprint(smart_insights_blueprint)
    app.register_blueprint(admin_blueprint)
    register_admin_cli(app)

    @app.before_request
    def record_anonymous_admin_probe():
        if request.blueprint == "admin" and not current_user.is_authenticated:
            write_audit("security.admin_unauthenticated", entity_type="route",
                        entity_id=request.endpoint or "unknown")
            db.session.commit()

    @app.errorhandler(RequestEntityTooLarge)
    def handle_oversized_request(error: RequestEntityTooLarge):
        return (
            "The upload request exceeds the configured size limit.",
            413,
        )

    return app
