"""Dataset-driven KPI, sales aggregation, insight, and chart calculations."""

from __future__ import annotations

import json
import math
from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_bool_dtype, is_numeric_dtype

from ..eda.engine import EDAValidationError, validate_column


DIMENSIONS = ("product", "category", "region", "customer")
MAPPING_KEYS = ("revenue", "profit", "order", "customer", "product", "category", "region", "date", "quantity", "price", "cost")


class BIValidationError(ValueError):
    """The selected dataset columns or filter values are invalid for BI analysis."""


def suggest_mapping(frame: pd.DataFrame) -> dict[str, str]:
    """Suggest semantic columns by header names and data types; users can override these."""
    aliases = {
        "revenue": ("revenue", "sales", "total sales", "amount", "net sales", "total amount"),
        "profit": ("profit", "gross profit", "net profit", "income"),
        "order": ("order id", "order_id", "order number", "invoice", "transaction id"),
        "customer": ("customer id", "customer_id", "customer", "client", "buyer"),
        "product": ("product", "product name", "item", "sku"),
        "category": ("category", "product category", "department", "class"),
        "region": ("region", "territory", "state", "country", "market", "location"),
        "date": ("date", "order date", "sales date", "transaction date", "created at"),
        "quantity": ("quantity", "qty", "units", "unit sold", "units sold"),
        "price": ("price", "unit price", "selling price"),
        "cost": ("cost", "total cost", "expenses"),
    }
    names = {str(column).strip().lower(): str(column) for column in frame.columns}
    result: dict[str, str] = {}
    for key, candidates in aliases.items():
        match = next((names[alias] for alias in candidates if alias in names), None)
        if match is not None:
            result[key] = match
    numeric = [str(c) for c in frame.columns if is_numeric_dtype(frame[c].dtype) and not is_bool_dtype(frame[c].dtype)]
    if "revenue" not in result and numeric:
        result["revenue"] = numeric[0]
    return result


def validate_mapping(frame: pd.DataFrame, mapping: dict[str, str]) -> dict[str, str]:
    """Validate every non-empty requested column and required numeric types."""
    clean: dict[str, str] = {}
    for key in MAPPING_KEYS:
        value = str(mapping.get(key, "") or "").strip()
        if value:
            try:
                clean[key] = validate_column(frame, value)
            except EDAValidationError as error:
                raise BIValidationError(f"The selected {key} column is not available.") from error
    for key in ("revenue", "profit", "quantity", "price", "cost"):
        if key in clean and not frame.empty and (not is_numeric_dtype(frame[clean[key]].dtype) or is_bool_dtype(frame[clean[key]].dtype)):
            raise BIValidationError(f"Choose a numerical column for {key}.")
    if "revenue" not in clean and not {"quantity", "price"}.issubset(clean):
        raise BIValidationError("Map a revenue column, or map both quantity and price.")
    if "profit" not in clean and not {"revenue", "cost"}.issubset(clean):
        # Profit is optional; revenue dashboards still work without it.
        pass
    return clean


def _number(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)


def _dates(frame: pd.DataFrame, mapping: dict[str, str]) -> pd.Series | None:
    if "date" not in mapping:
        return None
    return pd.to_datetime(frame[mapping["date"]], errors="coerce", utc=True).dt.tz_localize(None)


def _growth(current: float, previous: float) -> float | None:
    if previous == 0:
        return 0.0 if current == 0 else None
    return round((current - previous) / abs(previous) * 100, 2)


def _sum_or_zero(series: pd.Series) -> float:
    value = series.sum(min_count=1)
    return 0.0 if pd.isna(value) else float(value)


def apply_filters(
    frame: pd.DataFrame,
    mapping: dict[str, str],
    *,
    date_from: str = "",
    date_to: str = "",
    product: str = "",
    category: str = "",
    region: str = "",
    customer: str = "",
) -> tuple[pd.DataFrame, pd.Series | None]:
    """Return a filtered copy and aligned parsed dates without mutating the source frame."""
    dates = _dates(frame, mapping)
    if (date_from or date_to) and dates is None:
        raise BIValidationError("Map a date column before using the date range filter.")
    mask = pd.Series(True, index=frame.index)
    if dates is not None and (date_from or date_to):
        try:
            if date_from:
                lower = pd.Timestamp(date_from)
                mask &= dates.ge(lower)
            if date_to:
                upper = pd.Timestamp(date_to) + pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
                mask &= dates.le(upper)
        except (ValueError, TypeError) as error:
            raise BIValidationError("Enter a valid date range.") from error
        if date_from and date_to and pd.Timestamp(date_from) > pd.Timestamp(date_to):
            raise BIValidationError("The start date must not be after the end date.")
    filter_values = {"product": product, "category": category, "region": region, "customer": customer}
    for dimension, value in filter_values.items():
        if value:
            if dimension not in mapping:
                raise BIValidationError(f"Map a {dimension} column before applying its filter.")
            mask &= frame[mapping[dimension]].astype("string").eq(value).fillna(False)
    filtered = frame.loc[mask].copy()
    return filtered, dates.loc[mask] if dates is not None else None


def _metric_values(frame: pd.DataFrame, mapping: dict[str, str]) -> tuple[pd.Series, pd.Series | None, pd.Series | None]:
    revenue = _number(frame[mapping["revenue"]]) if "revenue" in mapping else _number(frame[mapping["quantity"]]) * _number(frame[mapping["price"]])
    profit = _number(frame[mapping["profit"]]) if "profit" in mapping else (revenue - _number(frame[mapping["cost"]]) if "cost" in mapping else None)
    quantity = _number(frame[mapping["quantity"]]) if "quantity" in mapping else None
    return revenue, profit, quantity


def calculate_kpis(
    frame: pd.DataFrame,
    mapping: dict[str, str],
    dates: pd.Series | None = None,
    *,
    date_from: str = "",
    date_to: str = "",
) -> dict[str, Any]:
    """Compute requested executive metrics from selected rows and configured columns."""
    if frame.columns.size:
        mapping = validate_mapping(frame, mapping)
    revenue_series, profit_series, quantity = _metric_values(frame, mapping)
    revenue = float(revenue_series.sum(min_count=1)) if len(revenue_series) else 0.0
    revenue = revenue if math.isfinite(revenue) else 0.0
    profit = float(profit_series.sum(min_count=1)) if profit_series is not None and len(profit_series) else None
    if profit is not None and not math.isfinite(profit):
        profit = None
    order_count = int(frame[mapping["order"]].nunique(dropna=True)) if "order" in mapping else len(frame)
    customer_count = int(frame[mapping["customer"]].nunique(dropna=True)) if "customer" in mapping else None
    units = float(quantity.sum(min_count=1)) if quantity is not None and len(quantity) else None
    if units is not None and not math.isfinite(units):
        units = None
    margin = round(profit / revenue * 100, 2) if profit is not None and revenue else None
    aov = round(revenue / order_count, 2) if order_count else None

    revenue_growth = sales_growth = None
    if dates is not None and dates.notna().any():
        valid_dates = dates.dropna()
        end = pd.Timestamp(date_to).normalize() if date_to else valid_dates.max().normalize()
        start = pd.Timestamp(date_from).normalize() if date_from else valid_dates.min().normalize()
        period_days = max(1, int((end - start).days + 1))
        if not date_from and not date_to and period_days > 30:
            period_days = 30
            start = end - pd.Timedelta(days=period_days - 1)
        previous_start = start - pd.Timedelta(days=period_days)
        previous_end = start - pd.Timedelta(nanoseconds=1)
        current_mask = dates.ge(start) & dates.lt(end + pd.Timedelta(days=1))
        previous_mask = dates.ge(previous_start) & dates.le(previous_end)
        current_revenue = _sum_or_zero(revenue_series.loc[current_mask])
        previous_revenue = _sum_or_zero(revenue_series.loc[previous_mask])
        revenue_growth = _growth(current_revenue, previous_revenue)
        if quantity is not None:
            current_sales = _sum_or_zero(quantity.loc[current_mask])
            previous_sales = _sum_or_zero(quantity.loc[previous_mask])
        else:
            current_sales = float(frame.loc[current_mask, mapping["order"]].nunique()) if "order" in mapping else int(current_mask.sum())
            previous_sales = float(frame.loc[previous_mask, mapping["order"]].nunique()) if "order" in mapping else int(previous_mask.sum())
        sales_growth = _growth(current_sales, previous_sales)
    return {
        "total_revenue": round(revenue, 2), "total_profit": round(profit, 2) if profit is not None else None,
        "total_orders": order_count, "total_customers": customer_count,
        "average_order_value": aov, "profit_margin": margin,
        "revenue_growth": revenue_growth, "sales_growth": sales_growth,
    }


def _group(frame: pd.DataFrame, mapping: dict[str, str], dimension: str) -> pd.DataFrame:
    if dimension not in mapping:
        return pd.DataFrame(columns=["label", "revenue", "profit", "orders", "customers"])
    revenue, profit, _ = _metric_values(frame, mapping)
    work = pd.DataFrame({"label": frame[mapping[dimension]].astype("string").fillna("(missing)"), "revenue": revenue})
    if profit is not None:
        work["profit"] = profit
    if "order" in mapping:
        work["orders"] = frame[mapping["order"]]
    if "customer" in mapping:
        work["customers"] = frame[mapping["customer"]]
    aggregation: dict[str, Any] = {"revenue": "sum"}
    if "profit" in work:
        aggregation["profit"] = "sum"
    if "orders" in work:
        aggregation["orders"] = "nunique"
    if "customers" in work:
        aggregation["customers"] = "nunique"
    grouped = work.groupby("label", dropna=False).agg(aggregation).reset_index()
    if "orders" not in grouped:
        grouped["orders"] = work.groupby("label").size().values
    return grouped.sort_values("revenue", ascending=False, kind="stable").reset_index(drop=True)


def _period_table(frame: pd.DataFrame, mapping: dict[str, str], dates: pd.Series | None, frequency: str) -> pd.DataFrame:
    if dates is None or "date" not in mapping:
        return pd.DataFrame(columns=["period", "revenue", "profit"])
    revenue, profit, _ = _metric_values(frame, mapping)
    work = pd.DataFrame({"period": dates, "revenue": revenue})
    if profit is not None:
        work["profit"] = profit
    work = work.dropna(subset=["period"])
    if work.empty:
        return pd.DataFrame(columns=["period", "revenue", "profit"])
    grouper = work["period"].dt.to_period(frequency).dt.start_time
    result = work.groupby(grouper).sum(numeric_only=True).reset_index(names="period")
    return result.sort_values("period")


def build_analytics(frame: pd.DataFrame, mapping: dict[str, str], dates: pd.Series | None) -> dict[str, Any]:
    """Build grouped business analytics and evidence-based insights."""
    revenue, profit, _quantity = _metric_values(frame, mapping)
    analytics: dict[str, Any] = {}
    for dimension in DIMENSIONS:
        analytics[dimension] = _group(frame, mapping, dimension)
    analytics["monthly"] = _period_table(frame, mapping, dates, "M")
    analytics["weekly"] = _period_table(frame, mapping, dates, "W-SUN")
    analytics["daily"] = _period_table(frame, mapping, dates, "D")
    if "revenue" in mapping or {"quantity", "price"}.issubset(mapping):
        valid = pd.DataFrame({"revenue": revenue, "profit": profit if profit is not None else np.nan})
        analytics["comparison"] = valid.sum(numeric_only=True).to_dict()
    else:
        analytics["comparison"] = {}
    insights: list[str] = []
    for dimension, label in (("product", "product"), ("category", "category"), ("region", "region")):
        table = analytics[dimension]
        if not table.empty:
            best = table.iloc[0]
            insights.append(f"Highest revenue {label}: {best['label']} ({best['revenue']:,.2f}).")
    products = analytics["product"]
    if len(products) > 1:
        worst = products.sort_values("revenue", ascending=True).iloc[0]
        insights.append(f"Lowest revenue product: {worst['label']} ({worst['revenue']:,.2f}); review its performance in context.")
    monthly = analytics["monthly"]
    if not monthly.empty:
        peak = monthly.loc[monthly["revenue"].idxmax()]
        insights.append(f"Strongest monthly period in the filtered data: {peak['period']:%b %Y} ({peak['revenue']:,.2f} revenue).")
        if len(monthly) > 1:
            change = _growth(float(monthly.iloc[-1]["revenue"]), float(monthly.iloc[-2]["revenue"]))
            if change is not None:
                insights.append(f"Revenue changed {change:+.2f}% between the last two available months.")
    if profit is not None and not frame.empty:
        total_revenue = _sum_or_zero(revenue)
        total_profit = _sum_or_zero(profit)
        if total_revenue:
            insights.append(f"Filtered profit margin is {total_profit / total_revenue * 100:.2f}%.")
        least_profitable = analytics["product"].sort_values("profit", ascending=True).iloc[0] if "profit" in analytics["product"] and not analytics["product"].empty else None
        if least_profitable is not None:
            insights.append(f"Lowest aggregate profit product: {least_profitable['label']} ({least_profitable['profit']:,.2f}).")
    if not insights:
        insights.append("No business insights can be derived from the current filters and column mappings.")
    analytics["insights"] = insights
    return analytics


def _figure_json(fig) -> str:
    fig.update_layout(autosize=True, margin={"l": 48, "r": 24, "t": 60, "b": 60}, hovermode="x unified", legend_title_text="Series")
    return fig.to_json()


def build_charts(analytics: dict[str, Any], mapping: dict[str, str]) -> dict[str, str]:
    """Serialize responsive Plotly figures for dashboard charts."""
    try:
        import plotly.express as px
        import plotly.graph_objects as go
    except ImportError as error:
        raise RuntimeError("Plotly is required. Install project dependencies and retry.") from error
    charts: dict[str, str] = {}
    monthly = analytics["monthly"]
    if not monthly.empty:
        fig = px.line(monthly, x="period", y="revenue", markers=True, title="Monthly revenue")
        fig.update_xaxes(title="Month"); fig.update_yaxes(title="Revenue")
        charts["monthly"] = _figure_json(fig)
    weekly = analytics["weekly"]
    if not weekly.empty:
        fig = px.line(weekly, x="period", y="revenue", markers=True, title="Weekly sales trend")
        fig.update_xaxes(title="Week starting"); fig.update_yaxes(title="Revenue")
        charts["weekly"] = _figure_json(fig)
    daily = analytics["daily"]
    if not daily.empty:
        fig = px.area(daily, x="period", y="revenue", title="Daily revenue")
        fig.update_xaxes(title="Date"); fig.update_yaxes(title="Revenue")
        charts["daily"] = _figure_json(fig)
    comparison = analytics["comparison"]
    if comparison:
        fields = [key for key in ("revenue", "profit") if key in comparison and pd.notna(comparison[key])]
        if len(fields) == 2:
            fig = go.Figure([go.Bar(x=["Filtered total"] * len(fields), y=[comparison[field] for field in fields], name=field.title(), hovertemplate="%{fullData.name}: %{y:,.2f}<extra></extra>") for field in fields])
            fig.update_layout(barmode="group", title="Revenue and profit comparison", xaxis_title="Measure", yaxis_title="Amount")
            charts["comparison"] = _figure_json(fig)
    for dimension, title in (("product", "Product revenue"), ("category", "Category revenue"), ("region", "Regional revenue"), ("customer", "Customer purchases")):
        table = analytics[dimension]
        if table.empty:
            continue
        top = table.head(10)
        if dimension == "category" and len(top) <= 6:
            fig = px.pie(top, names="label", values="revenue", title=title, hole=.32)
        else:
            metric = "orders" if dimension == "customer" and "orders" in top else "revenue"
            fig = px.bar(top, x="label", y=metric, title=title, hover_data=[c for c in ("revenue", "profit", "orders", "customers") if c in top])
            fig.update_xaxes(title=dimension.title()); fig.update_yaxes(title=metric.title())
        charts[dimension] = _figure_json(fig)
    return charts


def serializable_results(kpis: dict[str, Any], insights: list[str]) -> dict[str, Any]:
    """Clean values for SQLAlchemy JSON columns."""
    return {"kpis": {k: (None if v is None or (isinstance(v, float) and not math.isfinite(v)) else v) for k, v in kpis.items()}, "insights": list(insights)}
