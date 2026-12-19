"""Safe dataset file validation, parsing, and storage-path helpers."""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import pandas as pd
from xlrd.biffh import XLRDError

from flask import current_app


ALLOWED_EXTENSIONS = {"csv", "xlsx", "xls"}
MAX_ROWS = 100_000
MAX_COLUMNS = 200
MAX_XLSX_ENTRIES = 2_000
MAX_XLSX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
XLS_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
STORAGE_KEY_PATTERN = re.compile(r"[a-f0-9]{32}\.(?:csv|xlsx|xls)\Z")


class DatasetFileError(ValueError):
    """Raised when an uploaded dataset is invalid or unsafe to parse."""


def _validate_xlsx(payload: bytes) -> None:
    """Validate the bounded ZIP package shape before passing it to openpyxl."""
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_XLSX_ENTRIES:
                raise DatasetFileError("The Excel workbook contains too many internal files.")
            if sum(entry.file_size for entry in entries) > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise DatasetFileError("The Excel workbook expands beyond the allowed limit.")
            if any(entry.flag_bits & 0x1 for entry in entries):
                raise DatasetFileError("Encrypted Excel workbooks are not supported.")
            names = {entry.filename for entry in entries}
            if not {"[Content_Types].xml", "xl/workbook.xml"}.issubset(names):
                raise DatasetFileError("The file is not a valid .xlsx workbook.")
            if "xl/vbaProject.bin" in names:
                raise DatasetFileError("Macro-enabled workbooks are not supported.")
            if archive.testzip() is not None:
                raise DatasetFileError("The Excel workbook is corrupted.")
    except (OSError, RuntimeError, zipfile.BadZipFile) as error:
        raise DatasetFileError("The Excel workbook is invalid or corrupted.") from error


def _read_frame(payload: bytes, extension: str, row_limit: int) -> pd.DataFrame:
    """Parse tabular content without executing formulas or workbook content."""
    source = io.BytesIO(payload)
    if extension == "csv":
        if payload.startswith((b"PK\x03\x04", XLS_SIGNATURE)):
            raise DatasetFileError("The file content does not match the .csv extension.")
        frame = pd.read_csv(source, nrows=row_limit, encoding="utf-8-sig")
    else:
        engine = "openpyxl" if extension == "xlsx" else "xlrd"
        frame = pd.read_excel(
            source,
            nrows=row_limit,
            engine=engine,
        )

    if len(frame.columns) == 0:
        raise DatasetFileError("The dataset must contain a header row and at least one column.")
    if len(frame.columns) > MAX_COLUMNS:
        raise DatasetFileError(f"Datasets may contain no more than {MAX_COLUMNS} columns.")
    return frame


def validate_upload(uploaded_file) -> tuple[str, bytes, pd.DataFrame]:
    """Validate filename extension, byte size, file signature, and tabular data."""
    original_name = uploaded_file.filename or ""
    extension = Path(original_name).suffix.lower().lstrip(".")
    if extension not in ALLOWED_EXTENSIONS:
        raise DatasetFileError("Upload a CSV, XLSX, or XLS file.")

    max_bytes = current_app.config["MAX_DATASET_UPLOAD_BYTES"]
    payload = uploaded_file.stream.read(max_bytes + 1)
    if not payload:
        raise DatasetFileError("The selected file is empty.")
    if len(payload) > max_bytes:
        limit_mib = max_bytes / (1024 * 1024)
        raise DatasetFileError(f"The file exceeds the {limit_mib:g} MiB upload limit.")

    frame = parse_dataset_bytes(payload, extension)
    return extension, payload, frame


def parse_dataset_bytes(payload: bytes, extension: str) -> pd.DataFrame:
    """Validate content and parse a bounded, previously stored dataset."""
    if extension not in ALLOWED_EXTENSIONS:
        raise DatasetFileError("The stored file type is not supported.")
    if extension == "xlsx":
        if not payload.startswith(b"PK"):
            raise DatasetFileError("The file content does not match the .xlsx extension.")
        _validate_xlsx(payload)
    elif extension == "xls" and not payload.startswith(XLS_SIGNATURE):
        raise DatasetFileError("The file content does not match the .xls extension.")

    try:
        header = _read_frame(payload, extension, row_limit=0)
        if len(header.columns) > MAX_COLUMNS:
            raise DatasetFileError(f"Datasets may contain no more than {MAX_COLUMNS} columns.")
        frame = _read_frame(payload, extension, row_limit=MAX_ROWS + 1)
    except DatasetFileError:
        raise
    except (
        UnicodeDecodeError,
        pd.errors.EmptyDataError,
        pd.errors.ParserError,
        ValueError,
        OSError,
        XLRDError,
        zipfile.BadZipFile,
    ) as error:
        raise DatasetFileError(
            "The file could not be parsed as a valid CSV or Excel dataset."
        ) from error

    if len(frame) > MAX_ROWS:
        raise DatasetFileError(f"Datasets may contain no more than {MAX_ROWS:,} rows.")
    return frame


def storage_root() -> Path:
    """Return the resolved private storage directory."""
    return Path(current_app.config["DATASET_UPLOAD_FOLDER"]).resolve()


def dataset_path(storage_key: str) -> Path:
    """Resolve a generated storage key while rejecting paths and unknown names."""
    if not STORAGE_KEY_PATTERN.fullmatch(storage_key):
        raise FileNotFoundError("Invalid dataset storage key.")
    root = storage_root()
    path = (root / storage_key).resolve()
    if path.parent != root:
        raise FileNotFoundError("Invalid dataset storage path.")
    return path


def load_stored_dataset(storage_key: str, extension: str) -> tuple[bytes, pd.DataFrame]:
    """Read and revalidate a private dataset for profiling or cleaning."""
    path = dataset_path(storage_key)
    max_bytes = current_app.config["MAX_DATASET_UPLOAD_BYTES"]
    if path.stat().st_size > max_bytes:
        raise DatasetFileError("The stored file exceeds the configured size limit.")
    payload = path.read_bytes()
    return payload, parse_dataset_bytes(payload, extension)


def preview_frame(path: Path, extension: str) -> pd.DataFrame:
    """Read only the first 20 rows of a previously validated dataset."""
    max_bytes = current_app.config["MAX_DATASET_UPLOAD_BYTES"]
    if path.stat().st_size > max_bytes:
        raise DatasetFileError("The stored file exceeds the configured size limit.")
    payload = path.read_bytes()
    if extension == "xlsx":
        _validate_xlsx(payload)
    try:
        frame = _read_frame(payload, extension, row_limit=20)
    except DatasetFileError:
        raise
    except (
        UnicodeDecodeError,
        pd.errors.EmptyDataError,
        pd.errors.ParserError,
        ValueError,
        OSError,
        XLRDError,
        zipfile.BadZipFile,
    ) as error:
        raise DatasetFileError("The stored dataset is invalid or corrupted.") from error
    return frame.head(20)
