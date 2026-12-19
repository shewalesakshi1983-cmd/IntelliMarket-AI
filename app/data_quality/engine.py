"""Bounded Pandas and NumPy data quality analysis and cleaning operations."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import (
    is_bool_dtype,
    is_datetime64_any_dtype,
    is_integer_dtype,
    is_numeric_dtype,
)


MISSING_STRATEGIES = {"none", "drop_rows", "mean", "median", "mode", "constant"}
CONVERSION_TYPES = {"none", "string", "integer", "float", "datetime", "boolean"}


class CleaningValidationError(ValueError):
    """Raised when selected cleaning operations cannot be applied safely."""


def _json_value(value: Any) -> Any:
    """Convert NumPy and Pandas scalars to template/JSON-friendly values."""
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _numeric_candidate(series: pd.Series) -> tuple[pd.Series | None, str | None]:
    """Infer numeric text or identify mixed numeric/text values."""
    if is_numeric_dtype(series.dtype) and not is_bool_dtype(series.dtype):
        return pd.to_numeric(series, errors="coerce"), None

    nonmissing = series.dropna()
    if nonmissing.empty or not (
        pd.api.types.is_object_dtype(series.dtype)
        or pd.api.types.is_string_dtype(series.dtype)
    ):
        return None, None

    numeric = pd.to_numeric(series, errors="coerce")
    parsed_count = int(numeric.notna().sum())
    if parsed_count == len(nonmissing):
        return numeric, "Numeric values are stored as text."
    if parsed_count:
        return numeric, "Mixed numeric and non-numeric values."
    return None, None


def _inference(series: pd.Series) -> tuple[str, str | None, pd.Series | None]:
    """Return inferred type, issue description, and numeric candidate."""
    dtype_name = str(series.dtype)
    numeric, numeric_issue = _numeric_candidate(series)
    if numeric is not None:
        if numeric_issue and numeric_issue.startswith("Mixed"):
            return "mixed", numeric_issue, numeric
        return "numeric", numeric_issue, numeric

    nonmissing = series.dropna()
    if (
        not nonmissing.empty
        and (
            pd.api.types.is_object_dtype(series.dtype)
            or pd.api.types.is_string_dtype(series.dtype)
        )
    ):
        dates = pd.to_datetime(series, errors="coerce", utc=True, format="mixed")
        parsed_count = int(dates.notna().sum())
        if parsed_count == len(nonmissing):
            return "datetime", "Date values are stored as text.", None
        if parsed_count:
            return "mixed", "Some values are not valid dates.", None

        python_types = {type(value) for value in nonmissing}
        if len(python_types) > 1:
            return dtype_name, "Mixed Python value types.", None

    if is_datetime64_any_dtype(series.dtype):
        return "datetime", None, None
    if is_bool_dtype(series.dtype):
        return "boolean", None, None
    if is_numeric_dtype(series.dtype):
        return "numeric", None, pd.to_numeric(series, errors="coerce")
    return dtype_name, None, None


def _finite_numeric_values(series: pd.Series) -> np.ndarray:
    """Return finite float values for stable descriptive statistics."""
    numeric = pd.to_numeric(series, errors="coerce")
    values = numeric.to_numpy(dtype=np.float64, na_value=np.nan)
    return values[np.isfinite(values)]


def profile_dataframe(frame: pd.DataFrame) -> dict[str, Any]:
    """Generate per-column completeness, type, statistics, and IQR outliers."""
    total_rows = len(frame)
    profiles: list[dict[str, Any]] = []

    for column in frame.columns:
        series = frame[column]
        missing_count = int(series.isna().sum())
        inferred_type, type_issue, numeric = _inference(series)
        finite_values = (
            _finite_numeric_values(numeric)
            if numeric is not None
            else np.array([], dtype=np.float64)
        )

        mean = median = standard_deviation = minimum = maximum = None
        outlier_count = outlier_percent = None
        if numeric is not None:
            if finite_values.size:
                mean = _json_value(float(np.mean(finite_values)))
                median = _json_value(float(np.median(finite_values)))
                standard_deviation = (
                    _json_value(float(np.std(finite_values, ddof=1)))
                    if finite_values.size > 1
                    else None
                )
                minimum = _json_value(float(np.min(finite_values)))
                maximum = _json_value(float(np.max(finite_values)))
                first_quartile, third_quartile = np.quantile(
                    finite_values,
                    [0.25, 0.75],
                )
                interquartile_range = third_quartile - first_quartile
                lower_bound = first_quartile - 1.5 * interquartile_range
                upper_bound = third_quartile + 1.5 * interquartile_range
                outlier_count = int(
                    np.count_nonzero(
                        (finite_values < lower_bound) | (finite_values > upper_bound)
                    )
                )
                outlier_percent = round(100 * outlier_count / finite_values.size, 2)
            else:
                outlier_count = 0
                outlier_percent = 0.0
        elif series.notna().any():
            text_values = series.dropna().astype(str)
            minimum = _json_value(text_values.min())
            maximum = _json_value(text_values.max())

        profiles.append(
            {
                "name": str(column),
                "dtype": str(series.dtype),
                "inferred_type": inferred_type,
                "type_issue": type_issue,
                "count": int(series.count()),
                "missing_count": missing_count,
                "missing_percent": (
                    round(100 * missing_count / total_rows, 2)
                    if total_rows
                    else 0.0
                ),
                "mean": mean,
                "median": median,
                "standard_deviation": standard_deviation,
                "minimum": minimum,
                "maximum": maximum,
                "unique_values": int(series.nunique(dropna=True)),
                "outlier_count": outlier_count,
                "outlier_percent": outlier_percent,
            }
        )

    total_cells = total_rows * len(frame.columns)
    duplicate_rows = int(frame.duplicated().sum())
    missing_values = int(frame.isna().sum().sum())
    missing_percent = round(100 * missing_values / total_cells, 2) if total_cells else 0.0
    completeness_percent = round(100.0 - missing_percent, 2) if total_cells else 100.0
    duplicate_percent = round(100 * duplicate_rows / total_rows, 2) if total_rows else 0.0
    uniqueness_percent = round(100.0 - duplicate_percent, 2) if total_rows else 100.0
    type_issue_columns = sum(1 for col in profiles if col["type_issue"] is not None)
    outlier_columns = sum(1 for col in profiles if (col["outlier_count"] or 0) > 0)
    total_outliers = sum(int(col["outlier_count"] or 0) for col in profiles)
    type_consistency_percent = (
        round(100 * (len(profiles) - type_issue_columns) / len(profiles), 2)
        if profiles
        else 100.0
    )
    quality_score = round(
        (completeness_percent + uniqueness_percent + type_consistency_percent) / 3,
        1,
    )

    return {
        "row_count": total_rows,
        "column_count": len(frame.columns),
        "total_cells": total_cells,
        "duplicate_rows": duplicate_rows,
        "duplicate_percent": duplicate_percent,
        "uniqueness_percent": uniqueness_percent,
        "missing_values": missing_values,
        "missing_percent": missing_percent,
        "completeness_percent": completeness_percent,
        "type_issue_columns": type_issue_columns,
        "type_consistency_percent": type_consistency_percent,
        "outlier_columns": outlier_columns,
        "total_outliers": total_outliers,
        "quality_score": quality_score,
        "columns": profiles,
    }


def compare_profiles(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Summarize before-and-after quality metrics and chart datasets."""
    rows_before = int(before["row_count"])
    rows_after = int(after["row_count"])
    rows_removed = max(0, rows_before - rows_after)

    missing_before = int(before["missing_values"])
    missing_after = int(after["missing_values"])
    missing_resolved = max(0, missing_before - missing_after)
    missing_reduction_percent = (
        round(100 * missing_resolved / missing_before, 1)
        if missing_before
        else 0.0
    )

    duplicates_before = int(before["duplicate_rows"])
    duplicates_after = int(after["duplicate_rows"])
    duplicates_removed = max(0, duplicates_before - duplicates_after)

    type_issues_before = int(before.get("type_issue_columns", 0))
    type_issues_after = int(after.get("type_issue_columns", 0))
    type_issues_resolved = max(0, type_issues_before - type_issues_after)

    quality_before = float(before.get("quality_score", 100.0))
    quality_after = float(after.get("quality_score", 100.0))
    quality_delta = round(quality_after - quality_before, 1)

    summary_points: list[str] = []
    if duplicates_removed:
        summary_points.append(f"Removed {duplicates_removed} duplicate row(s).")
    if rows_removed > duplicates_removed:
        summary_points.append(
            f"Removed {rows_removed - duplicates_removed} row(s) with missing values."
        )
    if missing_resolved:
        summary_points.append(
            f"Resolved {missing_resolved} missing value(s) ({missing_reduction_percent}% reduction)."
        )
    if type_issues_resolved:
        summary_points.append(
            f"Resolved type inconsistencies in {type_issues_resolved} column(s)."
        )
    if quality_delta > 0:
        summary_points.append(
            f"Overall data quality score improved from {quality_before}% to {quality_after}% (+{quality_delta} pts)."
        )
    elif not summary_points:
        summary_points.append(
            "Selected transformations applied without changing row, missing, or duplicate totals."
        )

    after_columns_by_name = {col["name"]: col for col in after["columns"]}
    column_labels = [col["name"] for col in before["columns"]]
    column_missing_before = [int(col["missing_count"]) for col in before["columns"]]
    column_missing_after = [
        int(after_columns_by_name.get(col["name"], {}).get("missing_count", 0))
        for col in before["columns"]
    ]

    return {
        "rows_before": rows_before,
        "rows_after": rows_after,
        "rows_removed": rows_removed,
        "row_change": rows_after - rows_before,
        "columns_before": int(before["column_count"]),
        "columns_after": int(after["column_count"]),
        "missing_before": missing_before,
        "missing_after": missing_after,
        "missing_resolved": missing_resolved,
        "missing_reduction_percent": missing_reduction_percent,
        "missing_percent_before": float(before.get("missing_percent", 0.0)),
        "missing_percent_after": float(after.get("missing_percent", 0.0)),
        "completeness_before": float(before.get("completeness_percent", 100.0)),
        "completeness_after": float(after.get("completeness_percent", 100.0)),
        "duplicates_before": duplicates_before,
        "duplicates_after": duplicates_after,
        "duplicates_removed": duplicates_removed,
        "type_issues_before": type_issues_before,
        "type_issues_after": type_issues_after,
        "type_issues_resolved": type_issues_resolved,
        "outliers_before": int(before.get("total_outliers", 0)),
        "outliers_after": int(after.get("total_outliers", 0)),
        "quality_score_before": quality_before,
        "quality_score_after": quality_after,
        "quality_score_delta": quality_delta,
        "summary_points": summary_points,
        "chart_data": {
            "overview": [
                {"label": "Rows", "before": rows_before, "after": rows_after},
                {"label": "Missing values", "before": missing_before, "after": missing_after},
                {"label": "Duplicate rows", "before": duplicates_before, "after": duplicates_after},
                {"label": "Type issues", "before": type_issues_before, "after": type_issues_after},
            ],
            "scores": [
                {"label": "Quality score", "before": quality_before, "after": quality_after},
                {
                    "label": "Completeness",
                    "before": float(before.get("completeness_percent", 100.0)),
                    "after": float(after.get("completeness_percent", 100.0)),
                },
                {
                    "label": "Uniqueness",
                    "before": float(before.get("uniqueness_percent", 100.0)),
                    "after": float(after.get("uniqueness_percent", 100.0)),
                },
            ],
            "columns": [
                {
                    "label": name,
                    "before": before_count,
                    "after": after_count,
                }
                for name, before_count, after_count in zip(
                    column_labels,
                    column_missing_before,
                    column_missing_after,
                )
            ],
        },
    }


def _convert_column(series: pd.Series, target_type: str, column_name: str) -> pd.Series:
    """Convert one column strictly, rejecting values that cannot be represented."""
    try:
        if target_type == "string":
            return series.astype("string")
        if target_type == "integer":
            numeric = pd.to_numeric(series, errors="raise")
            nonmissing = numeric.dropna()
            if ((nonmissing % 1) != 0).any():
                raise ValueError
            return numeric.astype("Int64")
        if target_type == "float":
            return pd.to_numeric(series, errors="raise").astype("Float64")
        if target_type == "datetime":
            return pd.to_datetime(series, errors="raise", utc=True, format="mixed")
        if target_type == "boolean":
            normalized = series.astype("string").str.strip().str.lower()
            true_values = {"true", "1", "yes", "y"}
            false_values = {"false", "0", "no", "n"}
            valid = normalized.isin(true_values | false_values) | normalized.isna()
            if not valid.all():
                raise ValueError
            return normalized.map(
                lambda value: (
                    pd.NA
                    if pd.isna(value)
                    else True
                    if value in true_values
                    else False
                )
            ).astype("boolean")
    except (TypeError, ValueError, OverflowError) as error:
        raise CleaningValidationError(
            f"Column '{column_name}' cannot safely be converted to {target_type}."
        ) from error
    raise CleaningValidationError("Select a supported conversion type.")


def _constant_for_series(series: pd.Series, value: str, column_name: str) -> Any:
    """Coerce a fill constant to the selected column's existing data type."""
    try:
        if is_bool_dtype(series.dtype):
            normalized = value.strip().lower()
            if normalized in {"true", "1", "yes", "y"}:
                return True
            if normalized in {"false", "0", "no", "n"}:
                return False
            raise ValueError
        if is_datetime64_any_dtype(series.dtype):
            return pd.to_datetime(value, errors="raise", utc=True)
        if is_numeric_dtype(series.dtype):
            parsed = pd.to_numeric(value, errors="raise")
            if is_integer_dtype(series.dtype):
                if (float(parsed) % 1) != 0:
                    raise ValueError
                return int(parsed)
            return parsed
    except (TypeError, ValueError, OverflowError) as error:
        raise CleaningValidationError(
            f"The fill value is incompatible with column '{column_name}'."
        ) from error
    return value


def clean_dataframe(
    frame: pd.DataFrame,
    *,
    columns: list[str],
    remove_duplicates: bool,
    missing_strategy: str,
    fill_value: str,
    conversion_type: str,
) -> pd.DataFrame:
    """Apply validated, selected cleaning operations and return a new frame."""
    if missing_strategy not in MISSING_STRATEGIES:
        raise CleaningValidationError("Select a supported missing-value strategy.")
    if conversion_type not in CONVERSION_TYPES:
        raise CleaningValidationError("Select a supported conversion type.")
    column_lookup = {str(column): column for column in frame.columns}
    selected_names = list(dict.fromkeys(columns)) if columns else list(column_lookup)
    unknown_columns = set(selected_names) - set(column_lookup)
    if unknown_columns:
        raise CleaningValidationError("One or more selected columns are unavailable.")
    selected_columns = [column_lookup[name] for name in selected_names]
    cleaned = frame.copy()

    if conversion_type != "none":
        for column_name, column in zip(selected_names, selected_columns):
            cleaned[column] = _convert_column(
                cleaned[column],
                conversion_type,
                column_name,
            )

    if missing_strategy == "drop_rows":
        cleaned = cleaned.dropna(subset=selected_columns)
    elif missing_strategy in {"mean", "median", "mode", "constant"}:
        if missing_strategy == "constant" and not fill_value:
            raise CleaningValidationError("Enter a fill value for the constant strategy.")
        for column_name, column in zip(selected_names, selected_columns):
            series = cleaned[column]
            if not series.isna().any():
                continue
            if missing_strategy in {"mean", "median"}:
                if not is_numeric_dtype(series.dtype) or is_bool_dtype(series.dtype):
                    raise CleaningValidationError(
                        f"Column '{column_name}' must be numeric for {missing_strategy} filling."
                    )
                finite_values = _finite_numeric_values(series)
                if finite_values.size == 0:
                    raise CleaningValidationError(
                        f"Column '{column_name}' has no numeric values to calculate a fill value."
                    )
                fill = (
                    float(np.mean(finite_values))
                    if missing_strategy == "mean"
                    else float(np.median(finite_values))
                )
                if is_integer_dtype(series.dtype):
                    if (fill % 1) != 0:
                        series = series.astype("Float64")
                    else:
                        fill = int(fill)
            elif missing_strategy == "mode":
                modes = series.mode(dropna=True)
                if modes.empty:
                    raise CleaningValidationError(
                        f"Column '{column_name}' has no value to use as its mode."
                    )
                fill = modes.iloc[0]
            else:
                fill = _constant_for_series(series, fill_value, column_name)
            try:
                cleaned[column] = series.fillna(fill)
            except (TypeError, ValueError, OverflowError) as error:
                raise CleaningValidationError(
                    f"The fill value is incompatible with column '{column_name}'."
                ) from error

    if remove_duplicates:
        cleaned = cleaned.drop_duplicates(subset=selected_columns, keep="first")

    return cleaned.reset_index(drop=True)


def dataframe_schema(frame: pd.DataFrame) -> dict[str, Any]:
    """Describe output columns for the existing Dataset metadata field."""
    return {
        "columns": [
            {"name": str(column), "dtype": str(dtype)}
            for column, dtype in zip(frame.columns, frame.dtypes)
        ]
    }
