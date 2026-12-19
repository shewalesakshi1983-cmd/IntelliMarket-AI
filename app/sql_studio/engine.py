"""Read-only SQLite query sandbox for workspace-owned uploaded datasets."""

from __future__ import annotations

import math
import json
import re
import sqlite3
import time
from datetime import date, datetime
from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_bool_dtype, is_datetime64_any_dtype, is_numeric_dtype

MAX_QUERY_LENGTH = 10_000
MAX_PARAMETERS = 50
MAX_RESULT_ROWS = 5_000
PAGE_SIZE = 100
MAX_QUERY_TABLES = 20
MAX_QUERY_CELLS = 750_000
MAX_RESULT_PAGE_BYTES = 8 * 1024 * 1024
MAX_EXPORT_BYTES = 32 * 1024 * 1024
QUERY_TIMEOUT_SECONDS = 3.0
TABLE_NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,100}\Z")
PARAMETER_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,62}\Z")
WRITE_ACTIONS = {
    getattr(sqlite3, name) for name in (
        "SQLITE_INSERT", "SQLITE_UPDATE", "SQLITE_DELETE", "SQLITE_CREATE_INDEX",
        "SQLITE_CREATE_TABLE", "SQLITE_CREATE_TEMP_INDEX", "SQLITE_CREATE_TEMP_TABLE",
        "SQLITE_CREATE_TEMP_TRIGGER", "SQLITE_CREATE_TEMP_VIEW", "SQLITE_CREATE_TRIGGER",
        "SQLITE_CREATE_VIEW", "SQLITE_DROP_INDEX", "SQLITE_DROP_TABLE",
        "SQLITE_DROP_TEMP_INDEX", "SQLITE_DROP_TEMP_TABLE", "SQLITE_DROP_TEMP_TRIGGER",
        "SQLITE_DROP_TEMP_VIEW", "SQLITE_DROP_TRIGGER", "SQLITE_DROP_VIEW",
        "SQLITE_ALTER_TABLE", "SQLITE_ATTACH", "SQLITE_DETACH", "SQLITE_PRAGMA",
        "SQLITE_TRANSACTION", "SQLITE_SAVEPOINT", "SQLITE_REINDEX", "SQLITE_ANALYZE",
    ) if hasattr(sqlite3, name)
}


class SQLStudioError(ValueError):
    """A safe, user-correctable SQL Studio validation or execution error."""


def table_name(dataset_id: int, dataset_name: str) -> str:
    """Return a stable, SQL-safe identifier without trusting a dataset label."""
    suffix = re.sub(r"[^a-z0-9]+", "_", dataset_name.lower()).strip("_")[:48] or "data"
    return f"dataset_{int(dataset_id)}_{suffix}"


def _quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def sql_column_names(frame: pd.DataFrame) -> list[str]:
    """Return the exact SQLite column names, uniquifying duplicate labels safely."""
    normalized: list[str] = []
    seen: dict[str, int] = {}
    for index, column in enumerate(str(value) for value in frame.columns):
        base = column or f"column_{index + 1}"
        seen[base] = seen.get(base, 0) + 1
        normalized.append(base if seen[base] == 1 else f"{base}__{seen[base]}")
    return normalized


def _sql_type(series: pd.Series) -> str:
    if is_bool_dtype(series.dtype) or pd.api.types.is_integer_dtype(series.dtype):
        return "INTEGER"
    if is_numeric_dtype(series.dtype):
        return "REAL"
    if is_datetime64_any_dtype(series.dtype):
        return "TEXT"
    return "TEXT"


def _sqlite_value(value: Any) -> Any:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return value.isoformat()
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bytes)):
        return value
    return str(value)


def create_readonly_catalog(tables: dict[str, pd.DataFrame]) -> sqlite3.Connection:
    """Build an isolated in-memory database from only already-authorized frames."""
    if len(tables) > MAX_QUERY_TABLES:
        raise SQLStudioError(f"Select no more than {MAX_QUERY_TABLES} datasets for one query.")
    cell_count = sum(len(frame) * len(frame.columns) for frame in tables.values())
    if cell_count > MAX_QUERY_CELLS:
        raise SQLStudioError(
            "The selected datasets exceed the SQL Studio in-memory limit. Select fewer or smaller tables."
        )
    connection = sqlite3.connect(":memory:", check_same_thread=False)
    connection.row_factory = sqlite3.Row
    if hasattr(connection, "setlimit"):
        if hasattr(sqlite3, "SQLITE_LIMIT_LENGTH"):
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 20 * 1024 * 1024)
        if hasattr(sqlite3, "SQLITE_LIMIT_SQL_LENGTH"):
            connection.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_QUERY_LENGTH + 2_000)
        if hasattr(sqlite3, "SQLITE_LIMIT_COLUMN"):
            connection.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 500)
    try:
        for name, frame in tables.items():
            if not TABLE_NAME_PATTERN.fullmatch(name):
                raise SQLStudioError("A catalog table name is invalid.")
            normalized_columns = sql_column_names(frame)
            definitions = ", ".join(
                f"{_quote_identifier(column)} {_sql_type(frame.iloc[:, index])}"
                for index, column in enumerate(normalized_columns)
            )
            connection.execute(f"CREATE TABLE {_quote_identifier(name)} ({definitions})")
            if normalized_columns and not frame.empty:
                placeholders = ",".join("?" for _ in normalized_columns)
                insert = f"INSERT INTO {_quote_identifier(name)} VALUES ({placeholders})"
                records = (
                    tuple(_sqlite_value(value) for value in row)
                    for row in frame.itertuples(index=False, name=None)
                )
                connection.executemany(insert, records)
        connection.commit()
        connection.execute("PRAGMA query_only=ON")
        connection.set_authorizer(_read_only_authorizer)
        return connection
    except Exception:
        connection.close()
        raise


def _read_only_authorizer(action: int, arg1: str | None, arg2: str | None, _db: str | None, _trigger: str | None) -> int:
    if action in WRITE_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == getattr(sqlite3, "SQLITE_FUNCTION", -1):
        function = (arg2 or arg1 or "").lower()
        if function in {"load_extension", "readfile", "writefile", "fts3_tokenizer", "randomblob", "zeroblob", "printf"}:
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _statement_without_final_semicolon(sql: str) -> str:
    """Require exactly one SELECT/WITH statement, ignoring quoted/commented semicolons."""
    if not isinstance(sql, str) or not sql.strip():
        raise SQLStudioError("Write a SELECT query before executing.")
    if len(sql) > MAX_QUERY_LENGTH:
        raise SQLStudioError(f"Queries may not exceed {MAX_QUERY_LENGTH:,} characters.")
    semicolons: list[int] = []
    quote: str | None = None
    bracket = False
    line_comment = False
    block_comment = False
    i = 0
    while i < len(sql):
        char = sql[i]
        nxt = sql[i + 1] if i + 1 < len(sql) else ""
        if line_comment:
            if char in "\r\n":
                line_comment = False
        elif block_comment:
            if char == "*" and nxt == "/":
                block_comment = False; i += 1
        elif quote:
            if char == quote:
                if nxt == quote and quote in {"'", '"', '`'}:
                    i += 1
                else:
                    quote = None
        elif bracket:
            if char == "]":
                bracket = False
        elif char == "-" and nxt == "-":
            line_comment = True; i += 1
        elif char == "/" and nxt == "*":
            block_comment = True; i += 1
        elif char in {"'", '"', '`'}:
            quote = char
        elif char == "[":
            bracket = True
        elif char == ";":
            semicolons.append(i)
        i += 1
    if quote or bracket or block_comment:
        raise SQLStudioError("The query contains an unterminated quote or comment.")
    tail = re.sub(r"/\*.*?\*/|--[^\r\n]*", " ", sql[semicolons[0] + 1:], flags=re.S) if semicolons else ""
    if len(semicolons) > 1 or (semicolons and tail.strip()):
        raise SQLStudioError("Only one SQL statement is allowed per execution.")
    if semicolons:
        sql = sql[:semicolons[0]]
    uncommented = re.sub(r"/\*.*?\*/|--[^\r\n]*", " ", sql, flags=re.S)
    if not re.match(r"\s*(?:SELECT|WITH)\b", uncommented, flags=re.I):
        raise SQLStudioError("Only read-only SELECT queries (including SELECT CTEs) are supported.")
    return sql.strip()


def parse_parameters(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    """Parse named bind parameters from a small JSON object of primitive values."""
    if raw in (None, ""):
        return {}
    try:
        values = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError) as error:
        raise SQLStudioError("Query parameters must be valid JSON, such as {\"region\": \"West\"}.") from error
    if not isinstance(values, dict) or len(values) > MAX_PARAMETERS:
        raise SQLStudioError(f"Query parameters must be a JSON object with no more than {MAX_PARAMETERS} values.")
    result: dict[str, Any] = {}
    for key, value in values.items():
        if not isinstance(key, str) or not PARAMETER_NAME_PATTERN.fullmatch(key) or key.startswith("_studio_"):
            raise SQLStudioError("Parameter names must be simple identifiers and must not start with _studio_.")
        if not (value is None or isinstance(value, (str, int, float, bool))):
            raise SQLStudioError("Query parameter values must be strings, numbers, booleans, or null.")
        if isinstance(value, float) and not math.isfinite(value):
            raise SQLStudioError("Numeric query parameters must be finite values.")
        if isinstance(value, str) and len(value) > 2_000:
            raise SQLStudioError("Text query parameters may not exceed 2,000 characters.")
        result[key] = value
    return result


def validate_query(sql: str, parameters: dict[str, Any] | None = None) -> str:
    statement = _statement_without_final_semicolon(sql)
    if parameters:
        reserved = {key for key in parameters if key.startswith("_studio_")}
        if reserved:
            raise SQLStudioError("Parameter names beginning with _studio_ are reserved.")
    return statement


def _infer_result_type(values: list[Any]) -> str:
    observed = {type(value) for value in values if value is not None}
    if not observed:
        return "UNKNOWN (no non-null sample)"
    if observed <= {int, bool}:
        return "INTEGER"
    if observed <= {int, float, bool}:
        return "REAL"
    if observed == {bytes}:
        return "BLOB"
    if observed == {str}:
        return "TEXT"
    return "MIXED"


def execute_readonly(
    connection: sqlite3.Connection,
    sql: str,
    parameters: dict[str, Any] | None = None,
    *,
    page: int = 1,
) -> dict[str, Any]:
    """Execute a single bound read query with a deadline, row cap, and page window."""
    statement = validate_query(sql, parameters)
    if page < 1:
        raise SQLStudioError("Page numbers start at 1.")
    values = dict(parameters or {})
    started = time.perf_counter()
    deadline = time.monotonic() + QUERY_TIMEOUT_SECONDS
    connection.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 2_000)
    try:
        try:
            count_cursor = connection.execute(
                f"SELECT COUNT(*) AS _studio_count FROM ({statement}) AS _studio_result_count",
                values,
            )
            total_rows = int(count_cursor.fetchone()[0])
            count_cursor.close()
        except sqlite3.OperationalError as error:
            if "interrupted" in str(error).lower():
                raise SQLStudioError("Query timed out. Narrow the query or use a smaller date range.") from error
            raise SQLStudioError(_friendly_sql_error(str(error))) from error
        returned_rows = min(total_rows, MAX_RESULT_ROWS)
        if (page - 1) * PAGE_SIZE >= max(returned_rows, 1):
            page = max(1, (returned_rows + PAGE_SIZE - 1) // PAGE_SIZE)
        cursor = connection.execute(
            f"SELECT * FROM ({statement}) AS _studio_page_result LIMIT :_studio_page_limit OFFSET :_studio_page_offset",
            {**values, "_studio_page_limit": PAGE_SIZE, "_studio_page_offset": (page - 1) * PAGE_SIZE},
        )
        names = [item[0] for item in cursor.description or []]
        rows = []
        page_bytes = 0
        page_bytes_truncated = False
        while len(rows) < PAGE_SIZE:
            row = cursor.fetchone()
            if row is None:
                break
            row_bytes = sum(
                len(value) if isinstance(value, bytes) else len(value.encode("utf-8")) if isinstance(value, str) else 16
                for value in tuple(row) if value is not None
            )
            if rows and page_bytes + row_bytes > MAX_RESULT_PAGE_BYTES:
                page_bytes_truncated = True
                break
            rows.append(row)
            page_bytes += row_bytes
        cursor.close()
        columns = [
            {"name": name, "type": _infer_result_type([row[index] for row in rows])}
            for index, name in enumerate(names)
        ]
        serialized = [[("(binary value)" if isinstance(value, bytes) else value) for value in tuple(row)] for row in rows]
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        return {
            "columns": columns, "rows": serialized, "total_rows": returned_rows,
            "truncated": total_rows > MAX_RESULT_ROWS, "page_bytes_truncated": page_bytes_truncated, "page": page,
            "page_size": PAGE_SIZE, "total_pages": max(1, (returned_rows + PAGE_SIZE - 1) // PAGE_SIZE),
            "duration_ms": duration_ms,
        }
    except sqlite3.OperationalError as error:
        if "interrupted" in str(error).lower():
            raise SQLStudioError("Query timed out. Narrow the query or use a smaller date range.") from error
        if "not authorized" in str(error).lower() or "readonly" in str(error).lower():
            raise SQLStudioError("This SQL operation is not permitted. Use a read-only SELECT query.") from error
        raise SQLStudioError(_friendly_sql_error(str(error))) from error
    except sqlite3.Error as error:
        raise SQLStudioError(_friendly_sql_error(str(error))) from error
    finally:
        connection.set_progress_handler(None, 0)


def execute_all_for_export(connection: sqlite3.Connection, sql: str, parameters: dict[str, Any] | None = None) -> tuple[list[str], list[tuple[Any, ...]], bool]:
    """Return at most the export cap plus a truncation indicator."""
    statement = validate_query(sql, parameters)
    deadline = time.monotonic() + QUERY_TIMEOUT_SECONDS
    connection.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 2_000)
    try:
        cursor = connection.execute(
            f"SELECT * FROM ({statement}) AS _studio_export_result LIMIT :_studio_export_limit",
            {**(parameters or {}), "_studio_export_limit": MAX_RESULT_ROWS + 1},
        )
        names = [item[0] for item in cursor.description or []]
        rows = []
        estimated_bytes = 0
        byte_truncated = False
        while len(rows) < MAX_RESULT_ROWS + 1:
            row = cursor.fetchone()
            if row is None:
                break
            row_bytes = sum(
                len(value) if isinstance(value, bytes) else len(value.encode("utf-8")) if isinstance(value, str) else 16
                for value in tuple(row) if value is not None
            )
            if rows and estimated_bytes + row_bytes > MAX_EXPORT_BYTES:
                byte_truncated = True
                break
            rows.append(row)
            estimated_bytes += row_bytes
        cursor.close()
        truncated = len(rows) > MAX_RESULT_ROWS or byte_truncated
        return names, [tuple("(binary value)" if isinstance(value, bytes) else value for value in row) for row in rows[:MAX_RESULT_ROWS]], truncated
    except sqlite3.OperationalError as error:
        if "interrupted" in str(error).lower():
            raise SQLStudioError("Query timed out while preparing the export.") from error
        raise SQLStudioError(_friendly_sql_error(str(error))) from error
    except sqlite3.Error as error:
        raise SQLStudioError(_friendly_sql_error(str(error))) from error
    finally:
        connection.set_progress_handler(None, 0)


def _friendly_sql_error(message: str) -> str:
    lower = message.lower()
    if "not authorized" in lower or "readonly" in lower:
        return "This SQL operation is not permitted. Use a read-only SELECT query."
    if "no such table" in lower:
        return f"{message}. Check that the table is selected in the database explorer."
    if "no such column" in lower:
        return f"{message}. Check the table schema and quote column names that contain spaces."
    if "binding parameter" in lower or "incorrect number of bindings" in lower:
        return f"{message}. Use named parameters such as :region and provide matching JSON values."
    if "syntax error" in lower or "incomplete input" in lower:
        return f"{message}. Check SQL clause order, commas, aliases, and balanced parentheses."
    return message[:500]
