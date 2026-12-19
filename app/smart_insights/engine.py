"""Dataset-backed business insights and statistical anomaly detection."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from pandas.api.types import is_bool_dtype, is_numeric_dtype
from plotly.utils import PlotlyJSONEncoder

from ..bi.engine import suggest_mapping
from ..data_quality.engine import profile_dataframe


class InsightsValidationError(ValueError):
    """Invalid data or detection configuration."""


METHODS = {"zscore", "iqr", "isolation_forest", "rolling"}


def severity_for(deviation_percent: float | None, *, score: float | None = None) -> str:
    """Classify statistical deviation magnitude, not business impact."""
    magnitude = abs(float(deviation_percent or 0))
    if score is not None and score >= 0.8 or magnitude >= 100:
        return "critical"
    if magnitude >= 50:
        return "high"
    if magnitude >= 20:
        return "medium"
    return "low"


def _clean(value: Any) -> Any:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (np.integer, np.floating)):
        value = value.item()
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _anomaly(metric: str, observed: float, baseline: float, method: str,
             label: str = "", score: float | None = None) -> dict[str, Any]:
    deviation = observed - baseline
    percent = deviation / abs(baseline) * 100 if baseline else None
    direction = "increase" if deviation > 0 else "decrease" if deviation < 0 else "deviation"
    return {
        "metric": metric, "label": label, "observed": round(float(observed), 4),
        "baseline": round(float(baseline), 4), "deviation": round(float(deviation), 4),
        "deviation_percent": round(float(percent), 2) if percent is not None else None,
        "method": method, "severity": severity_for(percent, score=score),
        "explanation": f"{label + ': ' if label else ''}{metric} showed an unusual {direction} against the calculated baseline.",
        "interpretation": "Statistical anomaly; this is not confirmation of a business problem.",
        "detected_at": datetime.now(timezone.utc).isoformat(),
    }


def detect_zscore(values: pd.Series | list[float], threshold: float = 3.0, metric: str = "Value") -> list[dict[str, Any]]:
    """Flag values whose absolute population z-score exceeds threshold."""
    arr = pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) < 3 or threshold < 1 or threshold > 10:
        return []
    mean, sd = float(arr.mean()), float(arr.std())
    if sd == 0:
        return []
    return [_anomaly(metric, v, mean, "z-score") for v in arr if abs((v-mean)/sd) > threshold]


def detect_iqr(values: pd.Series | list[float], multiplier: float = 1.5, metric: str = "Value") -> list[dict[str, Any]]:
    """Flag values outside Tukey IQR fences."""
    arr = pd.to_numeric(pd.Series(values), errors="coerce").to_numpy(dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) < 4 or not 0.5 <= multiplier <= 5:
        return []
    q1, q3 = np.quantile(arr, [.25, .75]); spread = q3-q1
    if spread <= 0:
        return []
    low, high = q1-multiplier*spread, q3+multiplier*spread
    median = float(np.median(arr))
    return [_anomaly(metric, v, median, "IQR") for v in arr if v < low or v > high]


def _path_length(point: np.ndarray, tree: tuple[int, float, Any], depth: int = 0) -> float:
    if tree is None or depth >= 16:
        return float(depth)
    feature, split, (left, right, size) = tree
    if size <= 1 or feature < 0:
        return depth + _expected_path(size)
    return _path_length(point, left if point[feature] < split else right, depth + 1)


def _expected_path(n: int) -> float:
    if n <= 1: return 0.0
    return 2 * (math.log(n-1) + 0.5772156649) - 2*(n-1)/n


def detect_isolation_forest(values: pd.DataFrame | np.ndarray, contamination: float = .02,
                            random_state: int = 42, metric: str = "Value") -> list[dict[str, Any]]:
    """Small deterministic Isolation Forest implementation using NumPy only."""
    x = np.asarray(values, dtype=float)
    if x.ndim == 1: x = x.reshape(-1, 1)
    x = x[np.isfinite(x).all(axis=1)]
    if len(x) < 8 or not .005 <= contamination <= .2: return []
    rng = np.random.default_rng(random_state); sample_size = min(256, len(x)); trees_n = 80
    max_depth = int(math.ceil(math.log2(sample_size)))
    def build(points: np.ndarray, depth: int = 0):
        if depth >= max_depth or len(points) <= 1: return (-1, 0.0, (None, None, len(points)))
        eligible = np.flatnonzero(np.ptp(points, axis=0) > 0)
        if not len(eligible): return (-1, 0.0, (None, None, len(points)))
        f = int(rng.choice(eligible)); lo, hi = float(points[:,f].min()), float(points[:,f].max())
        split = float(rng.uniform(lo, hi)); mask = points[:,f] < split
        if mask.all() or (~mask).all(): return (-1, 0.0, (None, None, len(points)))
        return (f, split, (build(points[mask], depth+1), build(points[~mask], depth+1), len(points)))
    forest = [build(x[rng.choice(len(x), sample_size, replace=False)]) for _ in range(trees_n)]
    norm = max(_expected_path(sample_size), 1e-9)
    scores = np.array([2 ** (-np.mean([_path_length(row, tree) for tree in forest])/norm) for row in x])
    count = max(1, int(math.ceil(len(x)*contamination)))
    chosen = np.argsort(scores)[-count:]
    center = float(np.median(x[:,0]))
    return [_anomaly(metric, float(x[i,0]), center, "Isolation Forest", score=float(scores[i])) for i in chosen if scores[i] >= np.quantile(scores, 1-contamination)]


def detect_rolling(series: pd.Series, window: int = 8, threshold: float = 3.0,
                   metric: str = "Revenue") -> list[dict[str, Any]]:
    """Detect period deviations against prior same-weekday observations, controlling for weekly seasonality."""
    if not 3 <= window <= 52 or not 1 <= threshold <= 10: return []
    values = pd.to_numeric(series, errors="coerce").replace([np.inf,-np.inf],np.nan)
    if isinstance(values.index, pd.DatetimeIndex):
        values = values.sort_index()
        results=[]
        for pos, (date, observed) in enumerate(values.items()):
            prev = values.iloc[:pos]
            baseline_values = prev[prev.index.day_of_week == date.day_of_week].tail(window).dropna()
            if len(baseline_values) < 3 or pd.isna(observed): continue
            baseline=float(baseline_values.mean()); sd=float(baseline_values.std(ddof=0))
            if (sd > 0 and abs(float(observed)-baseline)/sd >= threshold) or (sd == 0 and float(observed) != baseline):
                item=_anomaly(metric,float(observed),baseline,"rolling same-weekday average")
                item["period"]=date.isoformat(); results.append(item)
        return results
    arr=values.dropna().to_numpy(dtype=float); results=[]
    for i in range(window, len(arr)):
        prior=arr[max(0,i-window):i]; sd=float(prior.std())
        if len(prior)>=3 and sd and abs(arr[i]-prior.mean())/sd>=threshold:
            results.append(_anomaly(metric,float(arr[i]),float(prior.mean()),"rolling average"))
    return results


def analyze_frame(frame: pd.DataFrame, dataset_name: str, methods: list[str] | None = None,
                  threshold: float = 3.0, iqr_multiplier: float = 1.5,
                  rolling_window: int = 8) -> dict[str, Any]:
    """Calculate insight summaries and privacy-preserving anomalies from a frame."""
    if frame.empty or not len(frame.columns): raise InsightsValidationError("The selected dataset has no analyzable rows or columns.")
    if frame.shape[1] > 200 or len(frame) > 100000: raise InsightsValidationError("Dataset exceeds the supported analysis bounds.")
    methods = methods or ["zscore", "iqr", "rolling"]
    if not set(methods).issubset(METHODS) or not methods: raise InsightsValidationError("Select one or more supported detection methods.")
    if not math.isfinite(float(threshold)) or not math.isfinite(float(iqr_multiplier)) or not 1 <= threshold <= 10 or not .5 <= iqr_multiplier <= 5 or not 3 <= rolling_window <= 52:
        raise InsightsValidationError("Detection threshold is outside the supported range.")
    timestamp=datetime.now(timezone.utc).isoformat(); mapping=suggest_mapping(frame)
    numeric=[c for c in frame.columns if is_numeric_dtype(frame[c].dtype) and not is_bool_dtype(frame[c].dtype)]
    insights=[]; anomalies=[]
    def add(title, desc, evidence, significance):
        insights.append({"title":title,"description":desc,"evidence":evidence,"dataset":dataset_name,"detected_at":timestamp,"significance":significance})
    quality=profile_dataframe(frame)
    missing=int(frame.isna().sum().sum()); duplicate=int(frame.duplicated().sum())
    add("Data quality overview", f"The dataset contains {missing:,} missing cells and {duplicate:,} duplicate rows.", {"rows":len(frame),"columns":len(frame.columns),"missing_cells":missing,"duplicate_rows":duplicate,"quality_score":quality.get("quality_score")}, "Data gaps or duplicates may affect downstream analysis; verify before acting.")
    # Revenue mapping is accepted only when matched to a known business metric header or derived from quantity × price.
    names={str(c).strip().lower():c for c in frame.columns}
    revenue_col=next((names[n] for n in ("revenue","sales","total sales","amount","net sales","total amount") if n in names),None)
    revenue=pd.to_numeric(frame[revenue_col],errors="coerce") if revenue_col is not None else None
    if revenue is None and "quantity" in mapping and "price" in mapping:
        revenue=pd.to_numeric(frame[mapping["quantity"]],errors="coerce")*pd.to_numeric(frame[mapping["price"]],errors="coerce")
    if revenue is not None:
        valid=revenue.replace([np.inf,-np.inf],np.nan).dropna()
        if len(valid):
            add("Revenue summary",f"Calculated revenue totals {valid.sum():,.2f} across {len(valid):,} valid rows.",{"total_revenue":round(float(valid.sum()),2),"average_transaction":round(float(valid.mean()),2),"valid_rows":len(valid)},"Use this trend to monitor sales movement; it does not explain the cause of changes.")
            if "date" in mapping:
                dates=pd.to_datetime(frame[mapping["date"]],errors="coerce",utc=True).dt.tz_localize(None)
                table=pd.DataFrame({"date":dates,"revenue":revenue}).dropna().set_index("date").sort_index().resample("D").sum()
                if len(table)>=14:
                    weekly=table.resample("W").sum().revenue
                    if len(weekly)>=2:
                        cur,prev=float(weekly.iloc[-1]),float(weekly.iloc[-2]); pct=(cur-prev)/abs(prev)*100 if prev else None
                        add("Recent revenue movement",f"Most recent weekly revenue was {cur:,.2f}; the preceding week was {prev:,.2f}.",{"latest_week":round(cur,2),"previous_week":round(prev,2),"change_percent":round(pct,2) if pct is not None else None},"A sustained change may warrant reviewing demand, pricing, or data coverage.")
                    if "rolling" in methods: anomalies += detect_rolling(table.revenue,rolling_window,threshold,"Daily revenue")
                for method in methods:
                    if method=="zscore": anomalies += detect_zscore(valid,threshold,"Transaction revenue")
                    elif method=="iqr": anomalies += detect_iqr(valid,iqr_multiplier,"Transaction revenue")
                    elif method=="isolation_forest": anomalies += detect_isolation_forest(valid.to_numpy(),metric="Transaction revenue")
    # Dimension rankings, with customer labels suppressed entirely.
    for dim,title in (("product","Product performance"),("category","Category performance"),("region","Regional performance"),("customer","Customer purchase pattern")):
        col=mapping.get(dim)
        if col is None or revenue is None: continue
        grouped=pd.DataFrame({"label":frame[col].astype("string").fillna("(missing)"),"value":revenue}).dropna().groupby("label").value.sum().sort_values(ascending=False)
        if grouped.empty: continue
        customer=dim=="customer"; top_value=float(grouped.iloc[0]); bottom_value=float(grouped.iloc[-1])
        add(title, f"{len(grouped):,} {dim} groups were compared. Highest aggregate revenue was {top_value:,.2f}; lowest was {bottom_value:,.2f}." if not customer else f"{len(grouped):,} customers were compared. Average aggregate purchase value was {float(grouped.mean()):,.2f}; highest customer aggregate was {top_value:,.2f}.",
            {"group_count":len(grouped),"highest_revenue":round(top_value,2),"lowest_revenue":round(bottom_value,2),**({"highest_group":str(grouped.index[0]),"lowest_group":str(grouped.index[-1])} if not customer else {})},
            "This identifies relative performance in the selected data; review group size and time coverage before making decisions.")
        if dim == "customer" and len(grouped)>=8:
            # Detect unusual customer totals without retaining or rendering customer identifiers.
            if "iqr" in methods:
                anomalies += [_anomaly("Customer aggregate purchases",item["observed"],float(grouped.median()),"IQR") for item in detect_iqr(grouped,iqr_multiplier,"Customer aggregate purchases")]
            if "zscore" in methods:
                anomalies += [_anomaly("Customer aggregate purchases",item["observed"],float(grouped.mean()),"z-score") for item in detect_zscore(grouped,threshold,"Customer aggregate purchases")]
            if "isolation_forest" in methods:
                anomalies += detect_isolation_forest(grouped.to_numpy(),metric="Customer aggregate purchases")
        elif dim != "customer" and "iqr" in methods and len(grouped)>=4:
            dimension_anomalies=detect_iqr(grouped,iqr_multiplier,f"{dim.title()} revenue")
            anomalies += [_anomaly(f"{dim.title()} revenue",item["observed"],float(grouped.median()),"IQR",item["label"]) for item in dimension_anomalies]
    if "profit" in mapping:
        p=pd.to_numeric(frame[mapping["profit"]],errors="coerce").dropna()
        if len(p): add("Profitability pattern",f"Total profit is {p.sum():,.2f}; average profit per valid row is {p.mean():,.2f}.",{"total_profit":round(float(p.sum()),2),"average_profit":round(float(p.mean()),2),"valid_rows":len(p)},"Compare profitability with revenue and costs to identify margin pressure.")
    # Analyze standalone numeric fields only when no revenue mapping exists.
    if revenue is None:
        for col in numeric[:8]:
            vals=pd.to_numeric(frame[col],errors="coerce").dropna()
            if not vals.empty:
                for method in methods:
                    if method=="zscore": anomalies += detect_zscore(vals,threshold,str(col))
                    elif method=="iqr": anomalies += detect_iqr(vals,iqr_multiplier,str(col))
                    elif method=="isolation_forest": anomalies += detect_isolation_forest(vals.to_numpy(),metric=str(col))
    for item in anomalies:
        item.update({"dataset":dataset_name,"dataset_reference":dataset_name})
    charts=make_charts(anomalies, frame, revenue, mapping)
    return {"dataset":dataset_name,"detected_at":timestamp,"insights":insights,"anomalies":anomalies[:250],"summary":{"insights":len(insights),"anomalies":len(anomalies),"missing_cells":missing,"duplicate_rows":duplicate},"charts":charts}


def make_charts(anomalies: list[dict[str, Any]], frame: pd.DataFrame, revenue: pd.Series | None, mapping: dict[str,str]) -> dict[str,str]:
    """Return responsive-ready Plotly JSON, not executable code."""
    out={}
    if revenue is not None:
        fig=go.Figure(go.Histogram(x=pd.to_numeric(revenue,errors="coerce").dropna(),name="Transaction revenue"))
        fig.update_layout(title="Transaction value distribution",xaxis_title="Revenue",yaxis_title="Transactions",template="plotly_dark",autosize=True)
        out["distribution"]=json.dumps(fig,cls=PlotlyJSONEncoder)
    sev={s:sum(1 for a in anomalies if a["severity"]==s) for s in ("critical","high","medium","low")}
    fig=go.Figure(go.Bar(x=list(sev),y=list(sev.values()),marker_color=["#e0565b","#f39b55","#e5c85b","#27b996"],name="Anomalies"))
    fig.update_layout(title="Anomaly severity distribution",xaxis_title="Severity",yaxis_title="Detected events",template="plotly_dark",autosize=True)
    out["severity"]=json.dumps(fig,cls=PlotlyJSONEncoder)
    if anomalies:
        fig=go.Figure(go.Scatter(x=list(range(1,len(anomalies)+1)),y=[a["observed"] for a in anomalies],mode="markers",text=[a["metric"] for a in anomalies],name="Observed values"))
        fig.add_scatter(x=list(range(1,len(anomalies)+1)),y=[a["baseline"] for a in anomalies],mode="lines",name="Baseline")
        fig.update_layout(title="Observed values vs calculated baseline",xaxis_title="Anomaly",yaxis_title="Value",template="plotly_dark",autosize=True)
        out["comparison"]=json.dumps(fig,cls=PlotlyJSONEncoder)
        dated=[a for a in anomalies if a.get("period")]
        if dated:
            dated.sort(key=lambda a:a["period"])
            fig=go.Figure()
            fig.add_trace(go.Scatter(x=[a["period"] for a in dated],y=[a["observed"] for a in dated],mode="lines+markers",name="Observed"))
            fig.add_trace(go.Scatter(x=[a["period"] for a in dated],y=[a["baseline"] for a in dated],mode="lines",name="Expected baseline"))
            fig.update_layout(title="Anomaly timeline",xaxis_title="Date",yaxis_title="Revenue",template="plotly_dark",autosize=True,hovermode="x unified")
            out["timeline"]=json.dumps(fig,cls=PlotlyJSONEncoder)
    return out
