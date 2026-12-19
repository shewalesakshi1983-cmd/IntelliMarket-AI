"""Deterministic natural-language analysis over validated Pandas operations."""
from __future__ import annotations

import json
import re
from typing import Any

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from pandas.api.types import is_bool_dtype, is_numeric_dtype

from ..bi.engine import suggest_mapping
from ..eda.engine import (column_statistics, correlation_analysis,
                          dataset_overview, validate_column)
from .provider import provider_status


class AssistantAnalysisError(ValueError):
    """A question cannot be safely answered from the selected dataset."""


def _has(question: str, phrases: tuple[str, ...] | list[str]) -> bool:
    return any(re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", question) for term in phrases)


def _mapping(frame: pd.DataFrame) -> dict[str, str]:
    mapping = suggest_mapping(frame)
    # BI's general-purpose mapper may fall back to an arbitrary numeric field as revenue.
    # The assistant deliberately requires a recognized sales header or quantity × price.
    revenue_aliases = {"revenue", "total revenue", "sales", "total sales", "amount", "net sales", "total amount", "sales amount", "net revenue"}
    revenue_col = next((str(c) for c in frame.columns if re.sub(r"[^a-z0-9]+", " ", str(c).lower()).strip() in revenue_aliases and is_numeric_dtype(frame[c].dtype)), None)
    if revenue_col:
        mapping["revenue"] = revenue_col
    elif not {"quantity", "price"}.issubset(mapping):
        mapping.pop("revenue", None)
    return mapping


def dataset_context(frame: pd.DataFrame, dataset_name: str) -> dict[str, Any]:
    """Provide schema and non-identifying quality/statistical context for the UI."""
    overview = dataset_overview(frame)
    schema = []
    for column in frame.columns:
        series = frame[column]
        schema.append({"name": str(column), "dtype": str(series.dtype), "kind": "numeric" if is_numeric_dtype(series.dtype) and not is_bool_dtype(series.dtype) else "categorical", "missing": int(series.isna().sum()), "unique": int(series.nunique(dropna=True))})
    summaries=[]
    for column in frame.columns:
        if is_numeric_dtype(frame[column].dtype) and not is_bool_dtype(frame[column].dtype):
            stats=column_statistics(frame,str(column))
            summaries.append({"column":str(column),"count":stats["count"],"mean":stats.get("mean"),"median":stats.get("median"),"minimum":stats.get("min"),"maximum":stats.get("max")})
    return {"dataset": dataset_name, "rows": len(frame), "columns": schema, "numeric_summary":summaries[:12], "missing_values": overview["missing_values"], "duplicate_rows": overview["duplicate_rows"], "memory_bytes": overview["memory_bytes"]}


def _mentioned_column(frame: pd.DataFrame, question: str) -> str | None:
    folded = question.casefold()
    candidates = sorted((str(c) for c in frame.columns), key=len, reverse=True)
    for name in candidates:
        pattern = rf"(?<![\w]){re.escape(name.casefold())}(?![\w])"
        if re.search(pattern, folded):
            return validate_column(frame, name)
    return None


def _mentioned_columns(frame: pd.DataFrame, question: str) -> list[str]:
    folded=question.casefold(); result=[]
    for name in sorted((str(c) for c in frame.columns),key=len,reverse=True):
        if re.search(rf"(?<![\w]){re.escape(name.casefold())}(?![\w])",folded): result.append(validate_column(frame,name))
    return list(dict.fromkeys(result))


def _dimension(frame: pd.DataFrame, mapping: dict[str, str], question: str, previous: dict) -> tuple[str | None, str | None]:
    for key in ("product", "category", "region", "customer"):
        aliases = {"product":("product","products"),"category":("category","categories"),"region":("region","regions"),"customer":("customer","customers","client","clients")}[key]
        if any(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", question.casefold()) for alias in aliases):
            if key not in mapping:
                return key, None
            return key, mapping[key]
    if previous.get("last_dimension") in {"product", "category", "region", "customer"} and re.search(r"\b(and|also|them|those|what about|by)\b", question.casefold()):
        key = previous["last_dimension"]
        return key, mapping.get(key)
    return None, None


def _phrase_filter(frame: pd.DataFrame, question: str) -> tuple[pd.DataFrame, str | None]:
    match = re.search(r"\b(?:in|from|for|where|about)\s+(.+?)(?:[?.!,]|$)", question, re.I)
    if not match:
        match=re.search(r"\b(?:region|category|product|customer)\s+(?:is|=)\s+(.+?)(?:[?.!,]|$)",question,re.I)
    if not match:
        return frame, None
    phrase = match.group(1).strip().casefold()
    matches = []
    for column in frame.columns:
        if is_numeric_dtype(frame[column].dtype):
            continue
        unique = frame[column].dropna().astype(str).unique()
        if len(unique) > 500:
            continue
        for value in unique:
            value = str(value).strip()
            if len(value) < 2:
                continue
            if re.search(rf"(?<![\w]){re.escape(value.casefold())}(?![\w])", phrase):
                matches.append((column, value))
    # A mention that matches values in multiple columns is ambiguous, so do not filter.
    unique_matches = list(dict.fromkeys(matches))
    if not unique_matches:
        return frame, None
    if len(unique_matches) > 1:
        return frame, "I found multiple matching filter values. Please name one exact category, region, product, or customer value."
    column, value = unique_matches[0]
    filtered = frame.loc[frame[column].astype("string").eq(value).fillna(False)].copy()
    return filtered, f"Applied exact filter {column} = {value}."


def _numeric_filter(frame: pd.DataFrame, question: str) -> tuple[pd.DataFrame, str | None]:
    column=_mentioned_column(frame,question)
    if column is None or not is_numeric_dtype(frame[column].dtype): return frame,None
    match=re.search(r"(greater than|more than|above|over|at least|>=|>|less than|below|under|at most|<=|<)\s*\$?([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)",question,re.I)
    if not match: return frame,None
    token=match.group(1).lower(); value=float(match.group(2).replace(",","")); values=_number(frame[column])
    if token in {"greater than","more than","above","over",">"}: mask=values.gt(value)
    elif token in {"at least",">="}: mask=values.ge(value)
    elif token in {"less than","below","under","<"}: mask=values.lt(value)
    else: mask=values.le(value)
    return frame.loc[mask.fillna(False)].copy(),f"Applied numeric filter {column} {token} {value:g}."


def _number(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)


def _plot_json(fig) -> str:
    fig.update_layout(autosize=True, margin={"l": 48, "r": 24, "t": 60, "b": 60}, hovermode="closest")
    return fig.to_json()


def _histogram(frame: pd.DataFrame, column: str) -> str:
    values=_number(frame[column]).dropna().to_numpy(dtype=float)
    if not len(values): return None
    counts,edges=np.histogram(values,bins=min(40,max(1,int(np.sqrt(len(values))))) )
    fig=go.Figure(go.Bar(x=((edges[:-1]+edges[1:])/2).tolist(),y=counts.tolist(),width=np.diff(edges).tolist(),hovertemplate="Range midpoint: %{x}<br>Rows: %{y}<extra></extra>"))
    fig.update_layout(title=f"Distribution of {column}",xaxis_title=str(column),yaxis_title="Rows")
    return _plot_json(fig)


def _ask(answer: str, dataset_name: str, context: dict, *, clarification: bool = True) -> dict[str, Any]:
    return {"answer": answer, "dataset": dataset_name, "chart": None, "intent": "clarification", "context": context, "clarification": clarification, "facts": []}


def answer_question(frame: pd.DataFrame, dataset_name: str, question: str, previous_context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Classify a natural-language question and calculate a grounded answer locally."""
    question = str(question or "").strip()
    previous = previous_context or {}
    if not question or len(question) > 1000:
        raise AssistantAnalysisError("Enter a question of at most 1,000 characters.")
    if frame.empty or not len(frame.columns):
        return _ask("This dataset is empty or has no usable columns. Select another dataset or upload valid data.", dataset_name, previous)
    # Raw SQL is never accepted or executed by the assistant.
    if re.match(r"^(select|with|insert|update|delete|drop|alter|create|truncate|exec|execute)\b", question, re.I):
        return _ask("I don't execute SQL from chat. Ask a natural-language question and I will use validated Pandas analysis on this dataset.", dataset_name, previous)
    q = question.casefold()
    overview = dataset_overview(frame)
    mapping = _mapping(frame)
    filtered, filter_note = _phrase_filter(frame, question)
    if filter_note and filter_note.startswith("I found multiple"):
        return _ask(filter_note, dataset_name, previous)
    data = filtered
    overview = dataset_overview(data)
    numeric_filtered, numeric_note = _numeric_filter(data,question)
    if numeric_note:
        data=numeric_filtered
    if numeric_note:
        filter_note=(filter_note+" "+numeric_note) if filter_note else numeric_note
        overview=dataset_overview(data)
    dimension, dimension_col = _dimension(data, mapping, q, previous)
    contextual_ranking = previous.get("last_intent") == "ranking" and bool(re.search(r"\b(and|also|what about|those|them|chart|graph|again)\b", q))
    if dimension is None and contextual_ranking:
        dimension = previous.get("last_dimension")
        dimension_col = mapping.get(dimension) if dimension else None
    mentioned = _mentioned_column(data, question)
    answer = ""
    intent = ""
    chart = None
    facts: list[dict[str, Any]] = []
    next_context = dict(previous)
    if _has(q,("missing", "null", "empty values", "data quality")):
        intent = "missing_values"
        count = int(data.isna().sum().sum())
        by_col = data.isna().sum().sort_values(ascending=False)
        details = [f"{str(col)}: {int(value)}" for col, value in by_col.items() if value]
        answer = f"Calculated fact: {count:,} missing cells across {len(data):,} filtered rows."
        if details: answer += " Missing by column: " + "; ".join(details[:12]) + "."
        else: answer += " No missing cells were found in the filtered rows."
        if count:
            values = by_col[by_col > 0].sort_values(ascending=True)
            fig = px.bar(x=values.values, y=values.index.astype(str), orientation="h", title="Missing values by column", labels={"x":"Missing cells","y":"Column"})
            chart = _plot_json(fig)
        facts = [{"label":"Missing cells","value":count},{"label":"Rows analyzed","value":len(data)}]
    elif _has(q,("summarize", "summary", "important findings", "overview", "describe dataset")):
        intent = "summary"
        numeric = overview["numerical_columns"]
        answer = f"Dataset overview: {len(data):,} rows and {len(data.columns):,} columns; {len(numeric)} numeric columns; {overview['missing_values']:,} missing cells; {overview['duplicate_rows']:,} duplicate rows."
        if numeric:
            summaries=[]
            for col in numeric[:5]:
                stat=column_statistics(data,col)
                if stat.get("mean") is not None: summaries.append(f"{col}: mean {stat['mean']:,.3g}, median {stat['median']:,.3g}")
            if summaries: answer += " Numeric summary: " + "; ".join(summaries) + "."
        if mapping.get("revenue"):
            total=_number(data[mapping["revenue"]]).sum(min_count=1)
            if pd.notna(total): answer += f" Sum of {mapping['revenue']} is {total:,.2f}."
        facts = [{"label":"Rows","value":len(data)},{"label":"Columns","value":len(data.columns)},{"label":"Missing cells","value":overview["missing_values"]},{"label":"Duplicate rows","value":overview["duplicate_rows"]}]
        next_context.update({"last_intent":intent})
    elif not _has(q,("scatter",)) and _has(q,("correlation", "correlated", "relationship between")):
        intent="correlation"
        labels,matrix,findings=correlation_analysis(data)
        if len(labels)<2: return _ask("Correlation analysis requires at least two numeric columns. Available numeric columns: " + (", ".join(labels) or "none") + ".",dataset_name,previous)
        answer="Calculated correlations (Pearson): " + "; ".join(f"{item['left']} and {item['right']}: {item['correlation']:.3f}" for item in findings[:5]) + "." if findings else "No valid numeric feature pairs were available."
        fig=go.Figure(go.Heatmap(x=labels,y=labels,z=matrix,zmin=-1,zmax=1,colorscale="RdBu",reversescale=True,hovertemplate="%{y} × %{x}: %{z:.3f}<extra></extra>")); fig.update_layout(title="Feature correlation matrix",xaxis_title="Feature",yaxis_title="Feature"); chart=_plot_json(fig)
        next_context.update({"last_intent":intent})
    elif _has(q,("scatter", "relationship between")) and len([c for c in _mentioned_columns(data,question) if is_numeric_dtype(data[c].dtype)]) >= 2:
        intent="relationship"
        selected=[c for c in _mentioned_columns(data,question) if is_numeric_dtype(data[c].dtype)][:2]
        sample=data.loc[:,selected].dropna()
        if len(sample)>2000: sample=sample.sample(2000,random_state=42)
        fig=px.scatter(sample,x=selected[0],y=selected[1],title=f"{selected[1]} vs {selected[0]}",hover_data=list(selected))
        corr=float(data[selected[0]].corr(data[selected[1]])) if data[selected[0]].notna().sum()>1 and data[selected[1]].notna().sum()>1 else np.nan
        answer=f"Calculated relationship for {selected[0]} and {selected[1]} using {len(data):,} selected rows. Pearson correlation: {corr:.3f}." if pd.notna(corr) else f"A scatter plot was generated for {selected[0]} and {selected[1]}; correlation is unavailable from these values."
        chart=_plot_json(fig); facts=[{"label":"Pearson correlation","value":float(corr) if pd.notna(corr) else None}]
        next_context.update({"last_intent":intent,"last_columns":list(map(str,selected))})
    elif _has(q,("trend", "over time", "monthly", "by month", "month over month", "weekly", "by week", "daily", "by day", "last month", "this month")) or (previous.get("last_intent")=="trend" and _has(q,("last month", "this month", "what about", "and"))):
        intent="trend"
        date_col=mapping.get("date")
        if not date_col and mentioned is not None:
            parsed=pd.to_datetime(data[mentioned],errors="coerce",utc=True)
            if parsed.notna().mean() >= .8: date_col=str(mentioned)
        if not date_col:
            date_candidates=[str(c) for c in data.columns if re.search(r"date|time",str(c),re.I)]
            return _ask("I cannot identify a date column for a time trend. Available date-like columns: " + (", ".join(date_candidates) or "none; please clarify the date column") + ".",dataset_name,previous)
        metric_col=mentioned if mentioned is not None and is_numeric_dtype(data[mentioned].dtype) else mapping.get("revenue")
        if not metric_col:
            return _ask("I found date column '"+str(date_col)+"' but no clearly identified sales or revenue column. Please name the numeric measure to trend.",dataset_name,previous)
        dates=pd.to_datetime(data[date_col],errors="coerce",utc=True).dt.tz_localize(None)
        vals=_number(data[metric_col]); valid=dates.notna()&vals.notna()
        work=pd.DataFrame({"date":dates[valid],"value":vals[valid]})
        if work.empty: return _ask("No rows have both a valid date and numeric measure for the trend.",dataset_name,previous)
        freq="D" if _has(q,("daily",)) else "W" if _has(q,("weekly",)) else "M"
        if _has(q,("last month",)):
            end=work.date.max().normalize(); start=end-pd.Timedelta(days=29); work=work.loc[work.date.ge(start)]
        work["period"]=work["date"].dt.to_period(freq).dt.start_time
        grouped=work.groupby("period",as_index=False)["value"].sum().sort_values("period")
        direction="increased" if len(grouped)>1 and grouped.iloc[-1].value>grouped.iloc[0].value else "decreased" if len(grouped)>1 and grouped.iloc[-1].value<grouped.iloc[0].value else "was unchanged or has only one period"
        answer=f"Calculated {freq}-period trend for {metric_col} across {len(grouped)} periods: {direction} from {grouped.iloc[0].value:,.2f} to {grouped.iloc[-1].value:,.2f}. This describes the selected rows, not a forecast."
        fig=px.line(grouped,x="period",y="value",markers=True,title=f"{freq}-period {metric_col} trend",labels={"period":"Period","value":str(metric_col)}); chart=_plot_json(fig)
        facts=[{"label":"Periods","value":len(grouped)},{"label":"First period total","value":float(grouped.iloc[0].value)},{"label":"Last period total","value":float(grouped.iloc[-1].value)}]
        next_context.update({"last_intent":intent,"last_column":str(metric_col)})
    elif _has(q,("how many", "number of", "count of")) and _has(q,("customer", "customers", "row", "record", "order")):
        intent="count"
        if _has(q,("customer","customers")) and mapping.get("customer"):
            value=int(data[mapping["customer"]].nunique(dropna=True)); label="unique customers"
        elif _has(q,("order","orders")) and mapping.get("order"):
            value=int(data[mapping["order"]].nunique(dropna=True)); label="unique orders"
        elif _has(q,("row","rows","record","records")):
            value=len(data); label="rows"
        elif _has(q,("customer","customers")):
            return _ask("I couldn't identify a customer identifier column. Available columns: "+", ".join(map(str,data.columns))+".",dataset_name,previous)
        else:
            return _ask("I couldn't identify an order identifier column. Available columns: "+", ".join(map(str,data.columns))+".",dataset_name,previous)
        answer=f"Calculated fact: {value:,} {label} in the selected rows."
        facts=[{"label":label,"value":value}]
        next_context.update({"last_intent":intent,"last_dimension":"customer" if label=="unique customers" else None})
    elif _has(q,("compare", "comparison")) and len([c for c in _mentioned_columns(data,question) if is_numeric_dtype(data[c].dtype)])>=2:
        intent="column_comparison"
        selected=[c for c in _mentioned_columns(data,question) if is_numeric_dtype(data[c].dtype)][:4]
        summaries=[]
        for c in selected:
            values=_number(data[c]); total=values.sum(min_count=1); mean=values.mean()
            summaries.append({"column":str(c),"sum":float(total) if pd.notna(total) else None,"mean":float(mean) if pd.notna(mean) else None})
        answer="Calculated comparison of named numeric columns (sum and mean): " + "; ".join(f"{x['column']} sum {x['sum']:,.2f}, mean {x['mean']:,.2f}" if x["mean"] is not None else f"{x['column']} has no valid numeric values" for x in summaries) + "."
        plot_rows=[x for x in summaries if x["sum"] is not None]
        fig=go.Figure([go.Bar(name="Sum",x=[x["column"] for x in plot_rows],y=[x["sum"] for x in plot_rows]),go.Bar(name="Mean",x=[x["column"] for x in plot_rows],y=[x["mean"] for x in plot_rows])]); fig.update_layout(barmode="group",title="Numeric column comparison",xaxis_title="Column",yaxis_title="Value"); chart=_plot_json(fig)
        facts=summaries
        next_context.update({"last_intent":intent,"last_columns":[x["column"] for x in summaries]})
    elif not contextual_ranking and dimension is not None and any(re.search(rf"\bby\s+{re.escape(alias)}\b",q) for alias in ({"product":("product","products"),"category":("category","categories"),"region":("region","regions"),"customer":("customer","customers","client","clients")}[dimension])):
        intent="group_comparison"
        if not dimension_col: return _ask(f"I couldn't identify a {dimension} column in this dataset.",dataset_name,previous)
        value_col=mentioned if mentioned is not None and is_numeric_dtype(data[mentioned].dtype) else mapping.get("profit") if _has(q,("profit",)) else mapping.get("revenue")
        if not value_col: return _ask("Name a numeric measure to group by " + dimension + ".",dataset_name,previous)
        grouped=pd.DataFrame({"group":data[dimension_col].astype("string").fillna("(missing)"),"value":_number(data[value_col])}).dropna(subset=["value"]).groupby("group",as_index=False).agg(total=("value","sum"),average=("value","mean"),records=("value","size")).sort_values("total",ascending=False).head(20)
        if grouped.empty: return _ask("No valid numeric values were available for that grouping.",dataset_name,previous)
        answer=f"Calculated {value_col} grouped by {dimension}: {len(grouped)} groups. Highest total is {grouped.iloc[0]['group']} ({grouped.iloc[0]['total']:,.2f}); lowest shown is {grouped.iloc[-1]['group']} ({grouped.iloc[-1]['total']:,.2f})."
        if dimension=="category" and _has(q,("share","proportion")) and len(grouped)<=8:
            chart=_plot_json(px.pie(grouped,names="group",values="total",title=f"{value_col} share by category",hole=.3))
        else:
            chart=_plot_json(px.bar(grouped,x="group",y="total",title=f"{value_col} by {dimension}",hover_data=["average","records"],labels={"group":dimension.title(),"total":str(value_col).title()}))
        facts=[{"label":"Highest group","value":str(grouped.iloc[0]["group"])},{"label":"Highest total","value":float(grouped.iloc[0]["total"])}]
        next_context.update({"last_intent":intent,"last_dimension":dimension,"last_metric":str(value_col)})
    elif _has(q,("compare", "comparison")) and dimension is not None:
        intent="comparison"
        if not dimension_col: return _ask(f"I couldn't identify a {dimension} column in this dataset.",dataset_name,previous)
        value_col=mentioned if mentioned is not None and is_numeric_dtype(data[mentioned].dtype) else mapping.get("profit") if _has(q,("profit",)) else mapping.get("revenue")
        if not value_col: return _ask("Name a numeric measure to compare across " + dimension + ".",dataset_name,previous)
        work=pd.DataFrame({"group":data[dimension_col].astype("string").fillna("(missing)"),"value":_number(data[value_col])}).dropna(subset=["value"])
        summary=work.groupby("group",as_index=False).agg(total=("value","sum"),average=("value","mean"),records=("value","size")).sort_values("total",ascending=False).head(20)
        if summary.empty: return _ask("No valid values were available for this comparison.",dataset_name,previous)
        answer=f"Calculated comparison of {value_col} by {dimension} across {len(summary)} groups. Highest total: {summary.iloc[0]['group']} ({summary.iloc[0]['total']:,.2f}); lowest shown: {summary.iloc[-1]['group']} ({summary.iloc[-1]['total']:,.2f})."
        fig=px.bar(summary,x="group",y="total",title=f"{value_col} comparison by {dimension}",hover_data=["average","records"],labels={"group":dimension.title(),"total":str(value_col).title()}); chart=_plot_json(fig)
        facts=[{"label":"Highest group","value":str(summary.iloc[0]["group"])},{"label":"Highest total","value":float(summary.iloc[0]["total"])}]
        next_context.update({"last_intent":intent,"last_dimension":dimension,"last_metric":str(value_col)})
    elif contextual_ranking or _has(q,("highest", "top", "best", "largest", "most sales", "lowest", "worst", "bottom", "least")):
        intent="ranking"
        if dimension is None:
            return _ask("Which dimension should I rank? Available mapped dimensions: " + (", ".join(key for key in ("product","category","region","customer") if key in mapping) or "none detected") + ".",dataset_name,previous)
        if dimension_col is None:
            return _ask(f"I couldn't identify a {dimension} column. Dataset columns are: " + ", ".join(map(str,data.columns)) + ". Please clarify which column represents that dimension.",dataset_name,previous)
        value_col=mentioned if mentioned is not None and is_numeric_dtype(data[mentioned].dtype) else mapping.get("profit") if _has(q,("profit",)) else mapping.get("revenue")
        if value_col is None and _has(q,("count", "most frequent")):
            summary=data[dimension_col].astype("string").fillna("(missing)").value_counts().head(10).rename_axis("label").reset_index(name="records")
            ycol="records"
        elif value_col is None:
            return _ask(f"I found the {dimension} column '{dimension_col}' but no unambiguous numeric sales measure. Name a numeric measure or map a revenue column in the dataset.",dataset_name,previous)
        else:
            numeric=_number(data[value_col]); summary=pd.DataFrame({"label":data[dimension_col].astype("string").fillna("(missing)"),"value":numeric}).dropna(subset=["value"]).groupby("label",as_index=False)["value"].sum(); ycol="value"
            summary=summary.sort_values(ycol,ascending=_has(q,("lowest","worst","bottom","least"))).head(10)
        if summary.empty: return _ask("No valid values were available for this ranking.",dataset_name,previous)
        first=summary.iloc[0]; direction="lowest" if _has(q,("lowest","worst","bottom","least")) else "highest"
        answer=f"Calculated fact: {first['label']} has the {direction} {dimension} {('record count' if ycol=='records' else str(value_col))} in the selected rows ({first[ycol]:,.2f})."
        if dimension=="category" and _has(q,("share","proportion")) and ycol!="records" and len(summary)<=8:
            fig=px.pie(summary,names="label",values=ycol,title=f"{ycol.title()} share by category",hole=.3)
        else:
            fig=px.bar(summary,x="label",y=ycol,title=f"Top {dimension} by {ycol}",labels={"label":dimension.title(),ycol:ycol.title()},hover_data=[ycol])
        chart=_plot_json(fig)
        facts=[{"label":str(first["label"]),"value":float(first[ycol])}]
        next_context.update({"last_intent":intent,"last_dimension":dimension,"last_metric":str(value_col) if ycol!="records" else "records"})
    elif _has(q,("total revenue", "total sales", "sum of revenue", "sum sales", "total profit", "average order value", "how much revenue")):
        intent="business_metric"
        if _has(q,("profit",)):
            col=mapping.get("profit")
            if col: value=_number(data[col]).sum(min_count=1)
            elif mapping.get("revenue") and mapping.get("cost"):
                value=(_number(data[mapping["revenue"]])-_number(data[mapping["cost"]])).sum(min_count=1); col="revenue minus cost"
            else: return _ask("A profit column or both revenue and cost columns are required to calculate profit.",dataset_name,previous)
        elif _has(q,("average order value",)):
            rev=mapping.get("revenue"); order=mapping.get("order")
            if not rev or not order: return _ask("Average order value needs a recognized revenue column and order identifier. Available columns: "+", ".join(map(str,data.columns))+".",dataset_name,previous)
            total=_number(data[rev]).sum(min_count=1); count=data[order].nunique(dropna=True); value=total/count if count else np.nan; col="average order value"
        else:
            if mapping.get("revenue"): value=_number(data[mapping["revenue"]]).sum(min_count=1); col=mapping["revenue"]
            elif {"quantity","price"}.issubset(mapping): value=(_number(data[mapping["quantity"]])*_number(data[mapping["price"]])).sum(min_count=1); col="quantity × price"
            else: return _ask("I couldn't identify a revenue or sales column. Available numeric columns: "+(", ".join(dataset_overview(data)["numerical_columns"]) or "none")+". Please clarify the sales measure.",dataset_name,previous)
        if pd.isna(value): return _ask("No valid numeric values were available for that calculation.",dataset_name,previous)
        answer=f"Calculated fact: {col} = {value:,.2f} across {len(data):,} filtered rows."
        facts=[{"label":str(col),"value":float(value)},{"label":"Rows analyzed","value":len(data)}]
        next_context.update({"last_intent":intent,"last_column":str(col)})
    elif _has(q,("mean", "average", "median", "mode", "standard deviation", "variance", "minimum", "maximum", "min of", "max of", "distribution", "histogram", "how many unique", "unique values")):
        intent="column_statistics"
        if mentioned is None:
            if previous.get("last_column") and _has(q,("and", "it", "that column")): mentioned=previous["last_column"]
            else: return _ask("Which dataset column should I summarize? Available columns: "+", ".join(map(str,data.columns))+".",dataset_name,previous)
        stats=column_statistics(data,str(mentioned))
        if "frequency" in stats:
            top=stats["frequency"][:10]
            answer=f"Calculated categorical summary for {mentioned}: {stats['unique']:,} unique values, {stats['count']:,} non-missing values. Most frequent: "+("; ".join(f"{item['value']} ({item['count']})" for item in top[:5])+"." if top else "none.")
            if _has(q,("distribution", "histogram")):
                fig=px.bar(x=[item["value"] for item in top],y=[item["count"] for item in top],title=f"Frequency distribution of {mentioned}",labels={"x":str(mentioned),"y":"Records"}); chart=_plot_json(fig)
        else:
            answer=f"Calculated statistics for {mentioned}: count {stats['count']:,}, mean {stats['mean'] if stats['mean'] is not None else 'unavailable'}, median {stats['median'] if stats['median'] is not None else 'unavailable'}, mode {', '.join(map(str,stats.get('mode',[]))) or 'unavailable'}, standard deviation {stats['std'] if stats['std'] is not None else 'unavailable'}, variance {stats.get('variance','unavailable')}, minimum {stats['min'] if stats['min'] is not None else 'unavailable'}, maximum {stats['max'] if stats['max'] is not None else 'unavailable'}."
            if _has(q,("distribution", "histogram")):
                chart=_histogram(data,str(mentioned))
        facts=[{"label":key,"value":stats.get(key)} for key in ("count","unique","mean","median","std","min","max") if key in stats]
        next_context.update({"last_intent":intent,"last_column":str(mentioned)})
    elif previous.get("last_intent") and re.search(r"\b(again|chart|graph|visualize|compare|trend|those|them)\b",q):
        # Reuse only the last understood intent; the current question still must name a compatible dimension.
        if previous.get("last_intent")=="trend":
            return answer_question(frame,dataset_name,"show monthly trend",previous)
        if previous.get("last_intent")=="ranking" and dimension:
            return answer_question(frame,dataset_name,"which " + dimension + " has highest sales",previous)
        return _ask("I have the previous analysis context, but need a specific column or dimension for that follow-up. Available columns: "+", ".join(map(str,data.columns))+".",dataset_name,previous)
    else:
        return _ask("I couldn't map that question to a safe calculation on this dataset. Try asking for a total/average of a named column, a top product/category/region/customer, a time trend, missing values, a correlation, or a dataset summary. Available columns: "+", ".join(map(str,data.columns))+".",dataset_name,previous)
    if filter_note: answer = filter_note + " " + answer
    if intent != "clarification": next_context.update({"last_intent":intent,"last_question":question})
    return {"answer":answer,"dataset":dataset_name,"chart":chart,"intent":intent,"context":next_context,"clarification":False,"facts":facts}
