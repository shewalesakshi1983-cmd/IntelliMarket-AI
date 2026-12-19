"""Verify MySQL configuration and connectivity without exposing credentials."""

import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app import create_app
from database import db


def main() -> int:
    app = create_app()
    uri = app.config["SQLALCHEMY_DATABASE_URI"]
    expected = {
        "drivername": "mysql+pymysql",
        "host": "localhost",
        "port": 3306,
        "database": "intellimarket_db",
    }

    for key, value in expected.items():
        if getattr(uri, key) != value:
            print(f"Configuration check failed: {key} is not configured as expected.")
            return 1

    if not uri.password:
        print("Configuration check failed: DB_PASSWORD is empty or missing in .env.")
        return 1

    try:
        with app.app_context():
            with db.engine.connect() as connection:
                result = connection.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError as error:
        original_error = getattr(error, "orig", None)
        error_code = (
            original_error.args[0]
            if original_error is not None
            and getattr(original_error, "args", None)
            and isinstance(original_error.args[0], int)
            else None
        )
        if error_code == 1045:
            detail = "MySQL rejected the credentials (access denied)."
        elif error_code in {2002, 2003}:
            detail = "MySQL could not be reached at the configured host and port."
        elif error_code == 1049:
            detail = "The configured database does not exist or is inaccessible."
        else:
            detail = f"Connection failed ({type(original_error or error).__name__})."
        print(detail)
        return 1

    if result != 1:
        print("Connectivity check failed: SELECT 1 returned an unexpected result.")
        return 1

    print("Configuration checks passed: mysql+pymysql, localhost:3306, intellimarket_db.")
    print("Connectivity check passed: SELECT 1 returned 1.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
