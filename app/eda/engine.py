"""Read-only dataset summaries, statistics, charts, and report exports."""

from __future__ import annotations

import html
import json
import math
import re
from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_bool_dtype, is_numeric_dtype


class EDAValidationError(ValueError):
    """An EDA selection is unavailable or not valid for the requested analysis."""


def validate_column(frame: pd.DataFrame, column: str) -> str:
    """Resolve an exact, user selected column name or raise a safe validation error."""
    lookup = {str(item): item for item in frame.columns}
    if not column or column not in lookup:
        raise EDAValidationError("Select a column in this dataset.")
    return lookup[column]


def _json_value(value: Any) -> Any:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (np.integer, np.floating, np.bool_)):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (pd.Timestamp,)):
        return value.isoformat()
    return value


def dataset_overview(frame: pd.DataFrame) -> dict[str, Any]:
    numeric = [str(c) for c in frame.columns if is_numeric_dtype(frame[c].dtype) and not is_bool_dtype(frame[c].dtype)]
    categorical = [str(c) for c in frame.columns if str(c) not in numeric]
    missing = frame.isna().sum()
    return {
        "rows": len(frame), "columns": len(frame.columns),
        "numerical_columns": numeric, "categorical_columns": categorical,
        "memory_bytes": int(frame.memory_usage(index=True, deep=True).sum()),
        "missing_values": int(missing.sum()), "duplicate_rows": int(frame.duplicated().sum()),
        "missing_by_column": [{"column": str(c), "missing": int(n), "percent": round(n / len(frame) * 100, 2) if len(frame) else 0.0} for c, n in missing.items()],
    }


def column_statistics(frame: pd.DataFrame, column: str) -> dict[str, Any]:
    name = validate_column(frame, column)
    series = frame[name]
    mode = series.mode(dropna=True)
    result: dict[str, Any] = {
        "column": str(name), "dtype": str(series.dtype), "count": int(series.count()),
        "missing": int(series.isna().sum()), "unique": int(series.nunique(dropna=True)),
        "mode": [_json_value(value) for value in mode.head(20).tolist()],
    }
    if is_numeric_dtype(series.dtype) and not is_bool_dtype(series.dtype):
        values = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
        result.update({"mean": _json_value(values.mean()), "median": _json_value(values.median()),
                       "std": _json_value(values.std()), "variance": _json_value(values.var()),
                       "min": _json_value(values.min()), "max": _json_value(values.max())})
    else:
        counts = series.astype("string").fillna("(missing)").value_counts(dropna=False).head(50)
        result["frequency"] = [{"value": str(k), "count": int(v)} for k, v in counts.items()]
    return result


def correlation_analysis(frame: pd.DataFrame) -> tuple[list[str], list[list[float | None]], list[dict[str, Any]]]:
    cols = [c for c in frame.columns if is_numeric_dtype(frame[c].dtype) and not is_bool_dtype(frame[c].dtype)]
    matrix = frame[cols].corr(numeric_only=True) if cols else pd.DataFrame()
    values = [[_json_value(value) for value in row] for row in matrix.to_numpy().tolist()]
    findings = []
    for i, left in enumerate(cols):
        for j in range(i + 1, len(cols)):
            right = cols[j]
            corr = matrix.iloc[i, j]
            if pd.notna(corr):
                findings.append({"left": str(left), "right": str(right), "correlation": round(float(corr), 4)})
    findings.sort(key=lambda item: abs(item["correlation"]), reverse=True)
    return [str(c) for c in cols], values, findings[:10]


def chart_json(frame: pd.DataFrame, chart_type: str, x: str, y: str = "", color: str = "") -> str:
    """Build a Plotly chart JSON after validating all selections and chart constraints."""
    try:
        import plotly.express as px
    except ImportError as error:
        raise RuntimeError("Plotly is required. Install project dependencies and retry.") from error
    x_col = validate_column(frame, x)
    y_col = validate_column(frame, y) if y else None
    color_col = validate_column(frame, color) if color else None
    if chart_type not in {"histogram", "box", "bar", "pie", "scatter"}:
        raise EDAValidationError("Select a supported chart type.")
    if chart_type in {"histogram", "box"} and (not is_numeric_dtype(frame[x_col].dtype) or is_bool_dtype(frame[x_col].dtype)):
        raise EDAValidationError("Choose a numerical column for this chart.")
    if chart_type == "scatter" and (y_col is None or not is_numeric_dtype(frame[x_col].dtype) or not is_numeric_dtype(frame[y_col].dtype)):
        raise EDAValidationError("Scatter plots require two numerical columns.")
    if chart_type == "bar" and y_col is not None and not is_numeric_dtype(frame[y_col].dtype):
        raise EDAValidationError("Grouped comparisons require a numerical value column.")
    if chart_type == "pie" and y_col is not None:
        raise EDAValidationError("Pie charts use a category column and its frequency.")
    if chart_type == "histogram":
        fig = px.histogram(frame, x=x_col, color=color_col, title=f"Distribution of {x_col}")
    elif chart_type == "box":
        fig = px.box(frame, x=color_col, y=x_col, points="outliers", title=f"{x_col} distribution")
    elif chart_type == "scatter":
        fig = px.scatter(frame, x=x_col, y=y_col, color=color_col, title=f"{y_col} vs {x_col}")
    elif chart_type == "pie":
        counts = frame[x_col].astype("string").fillna("(missing)").value_counts().head(20)
        fig = px.pie(names=counts.index.astype(str), values=counts.values, title=f"Frequency of {x_col}")
    elif y_col:
        group_columns = [x_col] + ([color_col] if color_col and color_col not in {x_col, y_col} else [])
        grouped = frame.groupby(group_columns, dropna=False, observed=False)[y_col].mean().reset_index()
        fig = px.bar(grouped, x=x_col, y=y_col, color=color_col if color_col in grouped.columns and color_col != x_col else None, title=f"Average {y_col} by {x_col}")
    else:
        counts = frame[x_col].astype("string").fillna("(missing)").value_counts().head(50).rename_axis(str(x_col)).reset_index(name="count")
        fig = px.bar(counts, x=x_col, y="count", title=f"Frequency of {x_col}")
    fig.update_layout(autosize=True, margin={"l": 40, "r": 20, "t": 60, "b": 60})
    fig.update_xaxes(title_text=str(x_col))
    if chart_type != "pie":
        fig.update_yaxes(title_text=str(y_col) if y_col else "Count")
    return fig.to_json()


def _script_json(value: Any) -> str:
    """Serialize data for inline script context, escaping HTML-significant chars."""
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def report_html(name: str, frame: pd.DataFrame) -> str:
    overview = dataset_overview(frame)
    stats = [column_statistics(frame, str(c)) for c in frame.columns]
    _, _, findings = correlation_analysis(frame)
    def table(headers: list[str], rows: list[list[Any]]) -> str:
        head = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
        body = "".join("<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in row) + "</tr>" for row in rows)
        return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
    stats_rows = [[s["column"], s["dtype"], s["count"], s["missing"], s.get("mean", "—"), s.get("median", "—"), s.get("mode", [])] for s in stats]
    missing_rows = [[x["column"], x["missing"], f'{x["percent"]}%'] for x in overview["missing_by_column"]]
    corr_rows = [[f["left"], f["right"], f["correlation"]] for f in findings]
    numeric_columns, correlation_values, _ = correlation_analysis(frame)
    visualizations = ""
    scripts = ""
    if numeric_columns:
        first_numeric = frame[numeric_columns[0]].replace([np.inf, -np.inf], np.nan).dropna().tolist()
        visualizations += '<h2>Important visualizations</h2><div id="eda-distribution" style="width:100%;height:380px"></div>'
        column_label = str(numeric_columns[0])
        scripts += "Plotly.newPlot('eda-distribution',[{x:" + _script_json([_json_value(v) for v in first_numeric]) + ",type:'histogram',hovertemplate:'Value: %{x}<br>Count: %{y}<extra></extra>'}],{title:" + _script_json(f"Distribution of {column_label}") + ",xaxis:{title:" + _script_json(column_label) + "},yaxis:{title:'Count'},autosize:true},{responsive:true,displaylogo:false});"
    if len(numeric_columns) > 1:
        visualizations += '<div id="eda-correlation" style="width:100%;height:440px"></div>'
        safe_columns = _script_json(numeric_columns)
        scripts += "Plotly.newPlot('eda-correlation',[{x:" + safe_columns + ",y:" + safe_columns + ",z:" + json.dumps(correlation_values) + ",type:'heatmap',zmin:-1,zmax:1,colorscale:'RdBu',reversescale:true,hovertemplate:'%{y} × %{x}: %{z:.3f}<extra></extra>'}],{title:'Feature correlation',autosize:true},{responsive:true,displaylogo:false});"
    visualization_markup = ("<script src=\"https://cdn.plot.ly/plotly-2.35.2.min.js\"></script>" + visualizations + "<script>" + scripts + "</script>") if visualizations else "<h2>Important visualizations</h2><p>No numerical columns are available to chart.</p>"
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>EDA report: {html.escape(name)}</title>
    <style>body{{font:15px Arial,sans-serif;color:#17243a;margin:36px}}h1,h2{{color:#176c5b}}table{{border-collapse:collapse;width:100%;margin:12px 0 24px}}td,th{{border:1px solid #ccd5df;padding:7px;text-align:left}}th{{background:#edf4f5}}.metrics{{display:flex;gap:24px;flex-wrap:wrap}}</style></head><body>
    <h1>Exploratory Data Analysis Report</h1><p>{html.escape(name)}</p><h2>Dataset overview</h2><div class="metrics">Rows: {overview['rows']} · Columns: {overview['columns']} · Memory: {overview['memory_bytes']} bytes · Duplicates: {overview['duplicate_rows']} · Missing: {overview['missing_values']}</div>
    <p>Numerical: {html.escape(', '.join(overview['numerical_columns']) or 'None')}<br>Categorical: {html.escape(', '.join(overview['categorical_columns']) or 'None')}</p>
    <h2>Statistical summary</h2>{table(['Column','Type','Count','Missing','Mean','Median','Mode'], stats_rows)}<h2>Missing-value analysis</h2>{table(['Column','Missing','Percent'], missing_rows)}<h2>Duplicate analysis</h2><p>{overview['duplicate_rows']} duplicate rows found.</p><h2>Correlation findings</h2>{table(['Feature','Feature','Correlation'], corr_rows) if corr_rows else '<p>No numerical feature pairs available.</p>'}{visualization_markup}</body></html>"""


def report_pdf(document: str, frame: pd.DataFrame | None = None) -> bytes:
    """Create a compact PDF report with vector distribution and correlation charts."""
    text = re.sub(r"<style.*?</style>|<script.*?</script>|<[^>]+>", " ", document, flags=re.I | re.S)
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    words = text.split()
    lines, line = [], ""
    for word in words:
        word = word.encode("ascii", "replace").decode("ascii")
        if len(line) + len(word) + 1 > 88:
            lines.append(line); line = ""
        line += (" " if line else "") + word
    if line: lines.append(line)
    pages = [lines[i:i+48] for i in range(0, max(len(lines), 1), 48)]
    numeric = []
    if frame is not None:
        numeric = [c for c in frame.columns if is_numeric_dtype(frame[c].dtype) and not is_bool_dtype(frame[c].dtype)]
    if numeric:
        pages.append([])
    objects: list[bytes] = []
    def add(value: bytes) -> int:
        objects.append(value); return len(objects)
    catalog_id = add(b"")
    pages_id = add(b"")
    font_id = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids = []
    for page_index, page in enumerate(pages):
        commands = ["BT /F1 10 Tf 48 790 Td 13 TL"]
        for s in page:
            safe_line = s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.append(f"({safe_line}) Tj T*")
        commands.append("ET")
        if page_index == len(pages) - 1 and numeric:
            series = pd.to_numeric(frame[numeric[0]], errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
            commands.extend(["BT /F1 15 Tf 48 790 Td (Important visualizations) Tj ET", "BT /F1 11 Tf 48 760 Td (Distribution: " + str(numeric[0]).encode("ascii", "replace").decode("ascii").replace("(", "\\(").replace(")", "\\)") + ") Tj ET"])
            if not series.empty:
                counts, _edges = np.histogram(series.to_numpy(dtype=float), bins=min(10, max(1, int(series.nunique()))))
                top = max(int(counts.max()), 1)
                for index, count in enumerate(counts):
                    x = 58 + index * (450 / max(len(counts), 1))
                    width = 380 / max(len(counts), 1)
                    height = 130 * int(count) / top
                    commands.append(f"0.15 0.65 0.52 rg {x:.2f} 585 {width:.2f} {height:.2f} re f")
                commands.extend(["0 0 0 RG 48 585 m 535 585 l S", "BT /F1 9 Tf 48 565 Td (Value bins) Tj ET", "BT /F1 9 Tf 48 735 Td (Count) Tj ET"])
            if len(numeric) > 1:
                selected = numeric[:12]
                corr = frame[selected].corr(numeric_only=True).to_numpy()
                commands.append("BT /F1 11 Tf 48 530 Td (Feature correlation) Tj ET")
                cell = min(30.0, 360.0 / len(selected))
                for row in range(len(selected)):
                    for col in range(len(selected)):
                        value = corr[row, col]
                        value = float(value) if np.isfinite(value) else 0.0
                        red = 1.0 if value >= 0 else 1.0 + value
                        green = 1.0 - abs(value)
                        blue = 1.0 if value < 0 else 1.0 - value
                        px, py = 115 + col * cell, 500 - (row + 1) * cell
                        commands.append(f"{red:.3f} {green:.3f} {blue:.3f} rg {px:.2f} {py:.2f} {cell-1:.2f} {cell-1:.2f} re f")
                        commands.append(f"BT /F1 6 Tf {px+2:.2f} {py+cell/2:.2f} Td ({value:.2f}) Tj ET")
                commands.append("BT /F1 8 Tf 48 470 Td (Red = positive, blue = negative) Tj ET")
        stream = "\n".join(commands).encode("latin-1", "replace")
        content_id = add(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
        page_id = add(f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 842] /Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {content_id} 0 R >>".encode())
        page_ids.append(page_id)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode()
    objects[pages_id - 1] = (f"<< /Type /Pages /Count {len(page_ids)} /Kids [" + " ".join(f"{i} 0 R" for i in page_ids) + "] >>").encode()
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output)); output.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(output); output.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]: output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(offsets)} /Root {catalog_id} 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return bytes(output)
