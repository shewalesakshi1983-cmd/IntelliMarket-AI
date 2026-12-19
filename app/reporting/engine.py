"""Report configuration, dataset calculations, and export serializers."""
from __future__ import annotations

import io
import json
from xml.sax.saxutils import escape as xml_escape
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_numeric_dtype

from ..eda.engine import column_statistics, correlation_analysis, dataset_overview, chart_json
from ..data_quality.engine import profile_dataframe
from ..data_quality.services import spreadsheet_safe_frame
from ..bi.engine import (BIValidationError, apply_filters, build_analytics,
                         build_charts, calculate_kpis, suggest_mapping,
                         validate_mapping)

REPORT_TYPES = {
    "dataset_overview": "Dataset Overview", "data_quality": "Data Quality",
    "eda": "Exploratory Data Analysis", "business_intelligence": "Business Intelligence",
    "sales_performance": "Sales Performance", "customer_analytics": "Customer Analytics",
    "sql_query_results": "SQL Query Results",
}
PRESETS = {
    "executive_summary": ("Executive Summary", "business_intelligence", ["overview", "metrics", "insights", "performance", "visualizations"]),
    "data_quality_summary": ("Data Quality Summary", "data_quality", ["overview", "quality", "statistics"]),
    "eda_summary": ("EDA Summary", "eda", ["overview", "quality", "statistics", "correlation", "visualizations"]),
    "sales_performance": ("Sales Performance", "sales_performance", ["overview", "metrics", "insights", "performance", "visualizations"]),
    "customer_analysis": ("Customer Analysis", "customer_analytics", ["overview", "metrics", "performance", "visualizations"]),
}
SECTIONS = {"overview", "quality", "statistics", "correlation", "metrics", "insights", "performance", "visualizations", "data_preview"}
METRICS = {"count", "missing", "unique", "sum", "mean", "median", "std", "min", "max"}


class ReportValidationError(ValueError):
    pass


def build_report(frame: pd.DataFrame, dataset, workspace, config: dict[str, Any], *, sql_truncated: bool = False) -> dict[str, Any]:
    """Validate user choices and calculate all report content from the selected frame."""
    if frame is None or not len(frame.columns):
        raise ReportValidationError("The selected dataset has no columns to report.")
    kind = str(config.get("report_type", "dataset_overview"))
    if kind not in REPORT_TYPES:
        raise ReportValidationError("Select a supported report type.")
    selected_columns = config.get("columns", frame.columns.tolist())
    columns = list(dict.fromkeys(str(c) for c in selected_columns))
    if not columns or set(columns) - set(map(str, frame.columns)):
        raise ReportValidationError("One or more selected columns are not available in this dataset.")
    metrics = list(dict.fromkeys(config.get("metrics") or ["count", "missing", "unique", "mean", "sum"]))
    if set(metrics) - METRICS:
        raise ReportValidationError("Select supported statistical metrics.")
    sections = list(dict.fromkeys(config.get("sections") or ["overview", "statistics", "visualizations"]))
    if set(sections) - SECTIONS:
        raise ReportValidationError("Select supported report sections.")
    data = frame.loc[:, columns].copy()
    mapping = {}
    charts, analytics, kpis = {}, {}, {}
    if kind in {"business_intelligence", "sales_performance", "customer_analytics"}:
        mapping_input = {key: str(config.get("mapping_" + key, "") or "") for key in ("revenue", "profit", "order", "customer", "product", "category", "region", "date", "quantity", "price", "cost")}
        mapping = validate_mapping(frame, {k: v for k, v in mapping_input.items() if v}) if any(mapping_input.values()) else suggest_mapping(frame)
        mapping = validate_mapping(frame, mapping)
        try:
            data, dates = apply_filters(frame, mapping, date_from=str(config.get("date_from", "")), date_to=str(config.get("date_to", "")), product=str(config.get("filter_product", "")), category=str(config.get("filter_category", "")), region=str(config.get("filter_region", "")), customer=str(config.get("filter_customer", "")))
        except BIValidationError as error:
            raise ReportValidationError(str(error)) from error
        # Report column selections affect detail exports while mapped fields remain available for calculations.
        data = data.loc[:, columns].copy()
        kpis = calculate_kpis(frame.loc[data.index], mapping, dates.loc[data.index] if dates is not None else None, date_from=str(config.get("date_from", "")), date_to=str(config.get("date_to", "")))
        analytics = build_analytics(frame.loc[data.index], mapping, dates.loc[data.index] if dates is not None else None)
        charts = build_charts(analytics, mapping)
    else:
        date_col, start, end = str(config.get("date_column", "") or ""), str(config.get("date_from", "")), str(config.get("date_to", ""))
        if date_col and date_col not in frame.columns:
            raise ReportValidationError("The selected date column is not available.")
        if start or end:
            if not date_col:
                raise ReportValidationError("Select a date column before filtering by date.")
            dates = pd.to_datetime(frame[date_col], errors="coerce", utc=True).dt.tz_localize(None)
            try:
                mask = pd.Series(True, index=frame.index)
                if start: mask &= dates.ge(pd.Timestamp(start))
                if end: mask &= dates.lt(pd.Timestamp(end) + pd.Timedelta(days=1))
                if start and end and pd.Timestamp(start) > pd.Timestamp(end): raise ValueError()
            except (ValueError, TypeError) as error:
                raise ReportValidationError("Enter a valid date range.") from error
            data = data.loc[mask]
        filter_col, filter_val = str(config.get("filter_column", "") or ""), str(config.get("filter_value", "") or "")
        if filter_val:
            if filter_col not in data.columns:
                raise ReportValidationError("Select a valid filter column.")
            data = data.loc[data[filter_col].astype("string").eq(filter_val).fillna(False)]
    overview = dataset_overview(data)
    stats = [column_statistics(data, c) for c in columns]
    nums, corr_matrix, correlations = correlation_analysis(data)
    if kind not in {"business_intelligence", "sales_performance", "customer_analytics", "sql_query_results"}:
        for col in nums[:2]:
            charts[f"distribution_{len(charts)+1}"] = chart_json(data, "histogram", col)
        if len(nums) > 1:
            try:
                import plotly.graph_objects as go
                heatmap = go.Figure(data=go.Heatmap(x=nums, y=nums, z=corr_matrix, zmin=-1, zmax=1, colorscale="RdBu", reversescale=True, hovertemplate="%{y} × %{x}: %{z:.3f}<extra></extra>"))
                heatmap.update_layout(title="Feature correlation", xaxis_title="Feature", yaxis_title="Feature", autosize=True)
                charts["correlation"] = heatmap.to_json()
            except ImportError:
                pass
    quality = profile_dataframe(data)
    tables = {k: v.replace({np.nan: None}) for k, v in analytics.items() if isinstance(v, pd.DataFrame)}
    if nums:
        values = pd.to_numeric(data[nums[0]], errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
        if not values.empty:
            bins = min(10, max(1, int(values.nunique())))
            tables["distribution"] = values.value_counts(bins=bins, sort=False).rename_axis("range").reset_index(name="count")
    metric_rows = []
    for stat in stats:
        row = {"column": stat["column"], "dtype": stat["dtype"]}
        for metric in metrics:
            row[metric] = stat.get(metric, "—")
        metric_rows.append(row)
    title = (str(config.get("title", "")).strip() or REPORT_TYPES[kind])[:160]
    description = str(config.get("description", "")).strip()[:4000]
    return {"title": title, "description": description, "report_type": kind,
            "report_label": REPORT_TYPES[kind], "workspace": workspace.name,
            "dataset": dataset.name, "filename": dataset.original_filename,
            "dataset_id": dataset.id, "workspace_id": workspace.id,
            "generated_at": datetime.now(timezone.utc).isoformat(), "sections": sections,
            "columns": columns, "metrics": metrics, "overview": overview,
            "statistics": metric_rows, "raw_statistics": stats, "quality": quality,
            "correlation": {"columns": nums, "matrix": corr_matrix, "findings": correlations},
            "kpis": kpis, "analytics": analytics,
            "tables": tables,
            "insights": analytics.get("insights", []), "charts": charts,
            "_data": data,
            "preview": data.head(100).replace({np.nan: None}).to_dict(orient="records"),
            "row_count": len(data), "sql_truncated": bool(sql_truncated)}


def report_html(bundle: dict[str, Any]) -> str:
    """Render a self-contained safe HTML report; Jinja autoescape handles all content."""
    from flask import render_template
    return render_template("reporting/document.html", report=bundle)


def export_report(bundle: dict[str, Any], output_format: str) -> bytes:
    """Render HTML, CSV, XLSX (OpenPyXL), or PDF (ReportLab) artifacts."""
    if output_format == "html":
        return report_html(bundle).encode("utf-8")
    if output_format == "csv":
        frame = bundle.get("_data", pd.DataFrame(bundle["preview"]))
        header = f"# {bundle['title']} | {bundle['dataset']} | generated {bundle['generated_at']}\n"
        return (header + spreadsheet_safe_frame(frame).to_csv(index=False)).encode("utf-8")
    if output_format == "xlsx":
        out = io.BytesIO()
        with pd.ExcelWriter(out, engine="openpyxl") as writer:
            spreadsheet_safe_frame(pd.DataFrame([{"Title": bundle["title"], "Report type": bundle["report_label"], "Workspace": bundle["workspace"], "Dataset": bundle["dataset"], "Generated at": bundle["generated_at"], "Rows": bundle["row_count"], "Columns": len(bundle["columns"])}])).to_excel(writer, sheet_name="Summary", index=False)
            spreadsheet_safe_frame(pd.DataFrame(bundle["statistics"])).to_excel(writer, sheet_name="Statistics", index=False)
            spreadsheet_safe_frame(pd.DataFrame(bundle["quality"].get("columns", []))).to_excel(writer, sheet_name="Quality detail", index=False)
            spreadsheet_safe_frame(pd.DataFrame(bundle["overview"]["missing_by_column"])).to_excel(writer, sheet_name="Missing values", index=False)
            if bundle["correlation"]["columns"]:
                spreadsheet_safe_frame(pd.DataFrame(bundle["correlation"]["matrix"], index=bundle["correlation"]["columns"], columns=bundle["correlation"]["columns"])).to_excel(writer, sheet_name="Correlation")
            export_frame = bundle.get("_data", pd.DataFrame(bundle["preview"])).copy()
            for column in export_frame.columns:
                if isinstance(export_frame[column].dtype, pd.DatetimeTZDtype):
                    export_frame[column] = export_frame[column].dt.tz_convert("UTC").dt.tz_localize(None)
            spreadsheet_safe_frame(export_frame).to_excel(writer, sheet_name="Filtered data", index=False)
        return out.getvalue()
    if output_format == "pdf":
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
        from reportlab.graphics.shapes import Drawing
        from reportlab.graphics.charts.barcharts import VerticalBarChart
        out = io.BytesIO(); doc = SimpleDocTemplate(out, pagesize=landscape(A4), rightMargin=15*mm, leftMargin=15*mm)
        styles = getSampleStyleSheet(); story = [Paragraph(xml_escape(bundle["title"]), styles["Title"]), Paragraph(xml_escape(f"{bundle['report_label']} · {bundle['dataset']} · {bundle['workspace']}"), styles["Normal"]), Paragraph(xml_escape(f"Generated: {bundle['generated_at']} · Filtered rows: {bundle['row_count']}"), styles["Normal"]), Spacer(1, 12)]
        if bundle["description"]: story.append(Paragraph(xml_escape(bundle["description"]), styles["BodyText"]))
        story += [Paragraph("Dataset overview", styles["Heading2"]), Paragraph(f"{bundle['overview']['rows']} rows · {bundle['overview']['columns']} columns · {bundle['overview']['missing_values']} missing cells · {bundle['overview']['duplicate_rows']} duplicate rows", styles["BodyText"])]
        for section, title, rows in (("statistics", "Statistical summary", bundle["statistics"]), ("quality", "Data quality profile", bundle["quality"].get("columns", [])), ("quality", "Missing values", bundle["overview"]["missing_by_column"]), ("correlation", "Strongest correlations", bundle["correlation"]["findings"])):
            if section in bundle["sections"] and rows:
                story.append(Paragraph(title, styles["Heading2"])); keys = list(rows[0].keys()); body = [[str(k) for k in keys]] + [[str(row.get(k, ""))[:140] for k in keys] for row in rows[:35]]
                table = Table(body, repeatRows=1); table.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#176c5b")), ("TEXTCOLOR", (0,0), (-1,0), colors.white), ("GRID", (0,0), (-1,-1), .3, colors.grey), ("FONTSIZE", (0,0), (-1,-1), 7), ("VALIGN", (0,0), (-1,-1), "TOP")])); story += [table, Spacer(1, 8)]
        if "metrics" in bundle["sections"] and bundle["kpis"]:
            story.append(Paragraph("Business metrics", styles["Heading2"])); story.append(Paragraph(" · ".join(f"{k.replace('_',' ').title()}: {v if v is not None else 'Unavailable'}" for k,v in bundle["kpis"].items()), styles["BodyText"]))
        if "insights" in bundle["sections"]:
            story.append(Paragraph("Insights", styles["Heading2"])); story.extend(Paragraph("&#8226; " + xml_escape(item), styles["BodyText"]) for item in bundle["insights"])
        if "visualizations" in bundle["sections"]:
            for table_key, chart_title in (("monthly", "Monthly revenue"), ("product", "Product revenue"), ("category", "Category revenue"), ("region", "Regional revenue"), ("distribution", "Numeric distribution")):
                frame = bundle["tables"].get(table_key)
                metric_column = "count" if table_key == "distribution" else "revenue"
                if frame is None or frame.empty or metric_column not in frame.columns:
                    continue
                graph = frame.head(10)
                drawing = Drawing(720, 220)
                chart = VerticalBarChart(); chart.x = 48; chart.y = 34; chart.width = 640; chart.height = 155
                chart.data = [pd.to_numeric(graph[metric_column], errors="coerce").fillna(0).tolist()]
                label_column = "range" if table_key == "distribution" else "period" if "period" in graph else "label"
                chart.categoryAxis.categoryNames = [str(value)[:18] for value in graph[label_column].tolist()]
                chart.categoryAxis.labels.angle = 30; chart.categoryAxis.labels.fontSize = 7
                chart.valueAxis.valueMin = 0; chart.valueAxis.labels.fontSize = 7
                chart.bars[0].fillColor = colors.HexColor("#176c5b"); drawing.add(chart)
                story.append(Paragraph(chart_title, styles["Heading3"])); story.append(drawing)
        if "data_preview" in bundle["sections"] and bundle["preview"]:
            story.append(PageBreak()); story.append(Paragraph("Data preview (first 100 rows)", styles["Heading2"])); keys=list(bundle["preview"][0].keys()); table=Table([[str(k)[:40] for k in keys]]+[[str(row.get(k,""))[:50] for k in keys] for row in bundle["preview"][:30]], repeatRows=1); table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#176c5b")),("TEXTCOLOR",(0,0),(-1,0),colors.white),("GRID",(0,0),(-1,-1),.3,colors.grey),("FONTSIZE",(0,0),(-1,-1),6)])); story.append(table)
        doc.build(story); return out.getvalue()
    raise ReportValidationError("Choose PDF, Excel, CSV, or HTML.")
