"""Safely create the IntelliMarket AI schema without dropping existing tables."""

import sys

from sqlalchemy import inspect
from sqlalchemy.exc import SQLAlchemyError

from app import create_app
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from database import db

MODEL_TABLES = (
    User.__table__,
    Workspace.__table__,
    Dataset.__table__,
    AnalysisHistory.__table__,
    Report.__table__,
    ActivityLog.__table__,
)


def main() -> int:
    """Create missing application tables and verify the resulting schema."""
    app = create_app()
    expected_tables = {table.name for table in MODEL_TABLES}

    try:
        with app.app_context():
            db.metadata.create_all(bind=db.engine, tables=list(MODEL_TABLES))
            existing_tables = set(inspect(db.engine).get_table_names())
    except SQLAlchemyError as error:
        original_error = getattr(error, "orig", None)
        print(
            "Database initialization failed "
            f"({type(original_error or error).__name__}); "
            "existing tables were not dropped."
        )
        return 1

    missing_tables = expected_tables - existing_tables
    if missing_tables:
        print(
            "Schema verification failed; missing tables: "
            + ", ".join(sorted(missing_tables))
        )
        return 1

    print("Schema initialized and verified:")
    for table_name in sorted(expected_tables):
        print(f"- {table_name}")
    print("No existing tables were dropped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
