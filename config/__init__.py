"""Environment-based application configuration."""

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL

load_dotenv(Path(__file__).resolve().parents[1] / ".env")


class Config:
    """Base settings shared by application environments."""

    SECRET_KEY = os.environ.get("SECRET_KEY")
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    PERMANENT_SESSION_LIFETIME = timedelta(minutes=30)
    SESSION_REFRESH_EACH_REQUEST = False
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    MAX_DATASET_UPLOAD_BYTES = 16 * 1024 * 1024
    MAX_CONTENT_LENGTH = MAX_DATASET_UPLOAD_BYTES + 1024 * 1024
    DATASET_UPLOAD_FOLDER = str(
        Path(__file__).resolve().parents[1] / "uploads" / "datasets"
    )
    REPORT_STORAGE_FOLDER = str(
        Path(__file__).resolve().parents[1] / "reports" / "generated"
    )
    PREDICTION_MODEL_STORAGE_FOLDER = str(
        Path(__file__).resolve().parents[1] / "models" / "trained"
    )
    DEBUG = os.environ.get("FLASK_DEBUG", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
    SQLALCHEMY_DATABASE_URI = URL.create(
        "mysql+pymysql",
        username=os.environ.get("DB_USER", "root"),
        password=os.environ.get("DB_PASSWORD", ""),
        host=os.environ.get("DB_HOST", "localhost"),
        port=int(os.environ.get("DB_PORT", "3306")),
        database=os.environ.get("DB_NAME", "intellimarket_db"),
    )
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_recycle": 1800,
        "pool_size": 5,
        "max_overflow": 10,
        "pool_timeout": 30,
    }
    SQLALCHEMY_TRACK_MODIFICATIONS = False


class ProductionConfig(Config):
    """Production settings with fail-closed database and browser security."""

    APP_ENV = "production"
    IS_PRODUCTION = True
    DEBUG = False
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True
    WTF_CSRF_ENABLED = True
    PREFERRED_URL_SCHEME = "https"
    TESTING = os.environ.get("FLASK_TESTING", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
