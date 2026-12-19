"""Reproducible forecasting, churn classification, and RFM segmentation."""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_numeric_dtype, is_bool_dtype


class PredictiveValidationError(ValueError):
    """Dataset or prediction configuration is incompatible with the task."""


def _column(frame: pd.DataFrame, name: str) -> str:
    if not name or name not in {str(c) for c in frame.columns}:
        raise PredictiveValidationError("Choose a column that exists in the selected dataset.")
    return next(c for c in frame.columns if str(c) == name)


def _number(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)


def _metrics(actual: np.ndarray, predicted: np.ndarray) -> dict[str, float | None]:
    errors = predicted - actual
    mae = float(np.mean(np.abs(errors)))
    rmse = float(np.sqrt(np.mean(errors ** 2)))
    mape = float(np.mean(np.abs(errors[actual != 0] / actual[actual != 0])) * 100) if len(actual) and np.all(actual != 0) else None
    return {"mae": round(mae, 6), "rmse": round(rmse, 6), "mape_percent": round(mape, 4) if mape is not None else None}


def forecast_sales(frame: pd.DataFrame, date_column: str, value_column: str, horizon: int = 30, test_fraction: float = .2) -> dict[str, Any]:
    date_col, value_col = _column(frame, date_column), _column(frame, value_column)
    if not 1 <= int(horizon) <= 90:
        raise PredictiveValidationError("Forecast horizon must be between 1 and 90 days.")
    if not is_numeric_dtype(frame[value_col].dtype) or is_bool_dtype(frame[value_col].dtype):
        raise PredictiveValidationError("The forecast target must be numeric. Convert or select a numeric sales column first.")
    dates = pd.to_datetime(frame[date_col], errors="coerce", utc=True).dt.tz_localize(None)
    values = _number(frame[value_col])
    work = pd.DataFrame({"date": dates, "actual": values}).dropna()
    if work.empty:
        raise PredictiveValidationError("No rows have both a valid date and numeric target value.")
    daily = work.groupby(work["date"].dt.floor("D"))["actual"].sum().sort_index()
    if len(daily) < 8:
        raise PredictiveValidationError("At least 8 distinct dated periods are required for a time-based train/test forecast.")
    full_index = pd.date_range(daily.index.min(), daily.index.max(), freq="D")
    if len(full_index) > 10000:
        raise PredictiveValidationError("The date range exceeds 10,000 days; aggregate the dataset by a shorter period first.")
    series = daily.reindex(full_index, fill_value=0.0).astype(float)
    split = int(len(series) * (1 - test_fraction))
    split = min(max(split, 5), len(series) - 2)
    train, test = series.iloc[:split], series.iloc[split:]

    def design(start: int, stop: int) -> np.ndarray:
        x = np.arange(start, stop, dtype=float)
        return np.column_stack((np.ones(len(x)), x))
    coefficients, *_ = np.linalg.lstsq(design(0, split), train.to_numpy(), rcond=None)
    test_pred = design(split, len(series)) @ coefficients
    scores = _metrics(test.to_numpy(), test_pred)
    train_fit = design(0, split) @ coefficients
    residual = train.to_numpy() - train_fit
    dof = max(split - 2, 1)
    sigma = float(np.sqrt(np.sum(residual ** 2) / dof))
    future_x = design(len(series), len(series) + int(horizon))
    future_values = future_x @ coefficients
    # OLS prediction intervals are supported by the fitted linear trend and residual variance.
    xtx_inv = np.linalg.pinv(design(0, split).T @ design(0, split))
    prediction_se = sigma * np.sqrt(1 + np.einsum("ij,jk,ik->i", future_x, xtx_inv, future_x))
    future_dates = pd.date_range(series.index[-1] + pd.Timedelta(days=1), periods=int(horizon), freq="D")
    return {"task": "forecast", "algorithm": "OLS linear time trend", "date_column": str(date_col), "target_column": str(value_col),
            "horizon": int(horizon), "history": [{"date": d.date().isoformat(), "actual": float(v)} for d, v in series.items()],
            "test": [{"date": d.date().isoformat(), "actual": float(a), "predicted": float(p)} for d, a, p in zip(test.index, test.to_numpy(), test_pred)],
            "forecast": [{"date": d.date().isoformat(), "predicted": float(p), "lower": float(p - 1.96*s), "upper": float(p + 1.96*s)} for d, p, s in zip(future_dates, future_values, prediction_se)],
            "metrics": scores, "training_rows": int(split), "test_rows": int(len(test)), "interval_method": "Approximate 95% OLS prediction interval using training residual variance", "coefficients": coefficients.tolist(), "sigma": sigma,
            "feature_names":["intercept","day_index"],"artifacts":{"coefficients":coefficients.tolist(),"sigma":sigma,"training_observations":int(split)}}


def _labels(series: pd.Series) -> np.ndarray:
    mapping = {"1": 1, "true": 1, "yes": 1, "y": 1, "churn": 1, "churned": 1, "lost": 1,
               "inactive": 1, "0": 0, "false": 0, "no": 0, "n": 0, "retained": 0, "active": 0, "not churned": 0}
    vals = []
    for item in series:
        if pd.isna(item):
            vals.append(np.nan); continue
        key = str(item).strip().lower()
        if key not in mapping:
            raise PredictiveValidationError("Churn target must use recognizable binary values (0/1, yes/no, active/churned, or similar).")
        vals.append(mapping[key])
    return np.asarray(vals, dtype=float)


def prepare_churn_features(frame: pd.DataFrame, customer_column: str, target_column: str, feature_columns: list[str] | None = None) -> tuple[pd.DataFrame, np.ndarray, list[Any]]:
    customer_col, target_col = _column(frame, customer_column), _column(frame, target_column)
    labels = _labels(frame[target_col])
    customer = frame[customer_col]
    valid = customer.notna() & np.isfinite(labels)
    if int(valid.sum()) == 0:
        raise PredictiveValidationError("No rows have both a customer identifier and a valid churn label.")
    numeric = [str(c) for c in frame.columns if is_numeric_dtype(frame[c].dtype) and not is_bool_dtype(frame[c].dtype) and str(c) not in {str(target_col)}]
    requested = feature_columns if feature_columns is not None else numeric
    if set(requested) - set(map(str, frame.columns)):
        raise PredictiveValidationError("One or more selected feature columns are not in the dataset.")
    requested = [str(c) for c in requested]
    for name in requested:
        col = _column(frame, name)
        if name == str(customer_col) or name == str(target_col):
            raise PredictiveValidationError("Customer ID and churn target cannot be selected as model features.")
        if not is_numeric_dtype(frame[col].dtype) or is_bool_dtype(frame[col].dtype):
            raise PredictiveValidationError(f"Feature '{name}' must be numeric. Categorical encoding is not inferred automatically.")
    working = frame.loc[valid].copy()
    working["__label"] = labels[valid]
    working["__customer"] = working[customer_col].astype(str)
    for name in requested:
        working[name] = _number(working[name])
    grouped = working.groupby("__customer", sort=True)
    feature_parts = []
    for name in requested:
        part = grouped[name].agg(["mean", "sum", "max"]).fillna(0)
        part.columns = [f"{name}__{stat}" for stat in part.columns]
        feature_parts.append(part)
    # Transaction volume is a useful baseline feature when the source is transactional.
    count = grouped.size().rename("transaction_count").to_frame()
    x = pd.concat([count, *feature_parts], axis=1).astype(float)
    # Each customer's observed positive churn label is the customer-level target.
    y = grouped["__label"].max().astype(int).to_numpy()
    ids = x.index.tolist()
    if len(ids) < 8 or len(np.unique(y)) != 2 or min(np.bincount(y, minlength=2)) < 2:
        raise PredictiveValidationError("At least 8 customers and 2 examples of each churn class are required.")
    if not x.shape[1]:
        raise PredictiveValidationError("No usable numeric features were found.")
    return x, y, ids


def _sigmoid(x):
    return 1 / (1 + np.exp(-np.clip(x, -35, 35)))


def _fit_logistic(x: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    mean = x.mean(axis=0); scale = x.std(axis=0); scale[scale == 0] = 1
    z = (x - mean) / scale
    weights = np.where(y == 1, len(y) / max(2 * (y == 1).sum(), 1), len(y) / max(2 * (y == 0).sum(), 1))
    beta = np.zeros(z.shape[1] + 1)
    design = np.column_stack((np.ones(len(z)), z))
    rate = .08 / max(float(np.linalg.norm(design, ord=2) ** 2 / len(y)), 1)
    for _ in range(1200):
        p = _sigmoid(design @ beta)
        grad = design.T @ (weights * (p - y)) / len(y)
        grad[1:] += .005 * beta[1:]
        beta -= rate * grad
    return {"mean": mean.tolist(), "scale": scale.tolist(), "beta": beta.tolist(), "threshold": .5}


def _predict_logistic(model: dict, x: np.ndarray) -> np.ndarray:
    z = (x - np.asarray(model["mean"])) / np.asarray(model["scale"])
    return _sigmoid(np.column_stack((np.ones(len(z)), z)) @ np.asarray(model["beta"]))


def _gini(y: np.ndarray, weights: np.ndarray) -> float:
    if not len(y) or weights.sum() <= 0: return 0.0
    p = np.bincount(y, weights=weights, minlength=2) / weights.sum()
    return float(1 - np.sum(p*p))


def _train_tree(x: np.ndarray, y: np.ndarray, names: list[str], rng: np.random.Generator, depth: int = 0, sample_weights: np.ndarray | None = None, importances: np.ndarray | None = None) -> dict:
    if sample_weights is None: sample_weights = np.ones(len(y))
    positive = float(np.sum(sample_weights * y) / max(sample_weights.sum(), 1e-12))
    node = {"leaf": positive}
    if depth >= 4 or len(y) < 6 or len(np.unique(y)) < 2: return node
    parent = _gini(y, sample_weights)
    candidates = rng.choice(x.shape[1], size=max(1, int(np.sqrt(x.shape[1]))), replace=False)
    best = (0.0, None, None)
    for j in candidates:
        values = np.unique(np.quantile(x[:, j], [.2, .4, .6, .8]))
        for threshold in values:
            left = x[:, j] <= threshold
            if left.sum() < 2 or (~left).sum() < 2: continue
            wl, wr = sample_weights[left], sample_weights[~left]
            gain = parent - (wl.sum()*_gini(y[left], wl) + wr.sum()*_gini(y[~left], wr))/sample_weights.sum()
            if gain > best[0]: best = (float(gain), int(j), float(threshold))
    gain, j, threshold = best
    if j is None or gain <= 1e-10: return node
    mask = x[:, j] <= threshold
    if importances is not None: importances[j] += gain * sample_weights.sum()/max(sample_weights.sum(),1)
    return {"feature": j, "threshold": threshold,
            "left": _train_tree(x[mask], y[mask], names, rng, depth+1, sample_weights[mask], importances),
            "right": _train_tree(x[~mask], y[~mask], names, rng, depth+1, sample_weights[~mask], importances)}


def _tree_probability(node: dict, row: np.ndarray) -> float:
    while "feature" in node:
        node = node["left"] if row[node["feature"]] <= node["threshold"] else node["right"]
    return float(node["leaf"])


def _roc_auc(y: np.ndarray, scores: np.ndarray) -> float | None:
    pos, neg = y == 1, y == 0
    if not pos.any() or not neg.any(): return None
    ranks = pd.Series(scores).rank(method="average").to_numpy()
    auc = (ranks[pos].sum() - pos.sum()*(pos.sum()+1)/2) / (pos.sum()*neg.sum())
    return float(auc)


def _classification_metrics(y: np.ndarray, p: np.ndarray) -> dict[str, Any]:
    pred = (p >= .5).astype(int)
    tp = int(np.sum((y == 1)&(pred == 1))); fp = int(np.sum((y == 0)&(pred == 1)))
    fn = int(np.sum((y == 1)&(pred == 0))); tn = int(np.sum((y == 0)&(pred == 0)))
    precision = tp/(tp+fp) if tp+fp else 0.0; recall = tp/(tp+fn) if tp+fn else 0.0
    return {"precision": round(precision, 4), "recall": round(recall, 4), "f1": round(2*precision*recall/(precision+recall), 4) if precision+recall else 0.0,
            "roc_auc": round(_roc_auc(y, p), 4) if _roc_auc(y, p) is not None else None,
            "accuracy": round(float(np.mean(y == pred)), 4), "confusion_matrix": [[tn, fp], [fn, tp]], "threshold": .5}


def train_churn(frame: pd.DataFrame, customer_column: str, target_column: str, feature_columns: list[str] | None = None, algorithms: list[str] | None = None, seed: int = 42) -> dict[str, Any]:
    x_frame, y, customer_ids = prepare_churn_features(frame, customer_column, target_column, feature_columns)
    algorithms = algorithms or ["logistic_regression", "random_forest"]
    if set(algorithms) - {"logistic_regression", "random_forest"} or not algorithms:
        raise PredictiveValidationError("Choose Logistic Regression, Random Forest, or both.")
    rng = np.random.default_rng(int(seed)); y = np.asarray(y, dtype=int); x = x_frame.to_numpy(dtype=float)
    # Stratified seeded split keeps both classes represented for evaluation.
    train_indices, test_indices = [], []
    for label in (0, 1):
        indices = np.flatnonzero(y == label); rng.shuffle(indices)
        n_train = min(len(indices)-1, max(1, int(round(.8*len(indices)))))
        train_indices.extend(indices[:n_train]); test_indices.extend(indices[n_train:])
    train_indices, test_indices = np.array(train_indices), np.array(test_indices)
    rng.shuffle(train_indices); rng.shuffle(test_indices)
    model_results = {}; artifacts = {}; predictions = {}
    for algorithm in algorithms:
        if algorithm == "logistic_regression":
            model = _fit_logistic(x[train_indices], y[train_indices])
            test_p = _predict_logistic(model, x[test_indices]); all_p = _predict_logistic(model, x)
            importance = np.abs(np.asarray(model["beta"])[1:])
        else:
            class_counts = np.bincount(y[train_indices], minlength=2)
            sample_weights = np.array([len(train_indices)/(2*class_counts[c]) for c in y[train_indices]])
            trees=[]; importance=np.zeros(x.shape[1])
            for _ in range(25):
                boot = rng.integers(0, len(train_indices), size=len(train_indices))
                trees.append(_train_tree(x[train_indices][boot], y[train_indices][boot], list(x_frame.columns), rng, sample_weights=sample_weights[boot], importances=importance))
            model = {"trees": trees}
            test_p = np.mean([[_tree_probability(t,row) for row in x[test_indices]] for t in trees], axis=0)
            all_p = np.mean([[_tree_probability(t,row) for row in x] for t in trees], axis=0)
        feature_order = np.argsort(importance)[::-1][:min(12, len(importance))]
        model_results[algorithm] = {"metrics": _classification_metrics(y[test_indices], test_p), "feature_importance": [{"feature": str(x_frame.columns[i]), "importance": round(float(importance[i]), 6)} for i in feature_order], "test_rows": int(len(test_indices))}
        artifacts[algorithm] = model
        predictions[algorithm] = all_p
    best = max(model_results, key=lambda k: (model_results[k]["metrics"]["f1"], model_results[k]["metrics"]["roc_auc"] or 0))
    positive_share = float(y.mean())
    return {"task":"churn", "algorithm":best, "models":model_results, "feature_names":list(map(str,x_frame.columns)), "customer_column":customer_column,
            "target_column":target_column, "customer_count":len(customer_ids), "positive_count":int(y.sum()), "positive_rate":round(positive_share,4),
            "insights":[f"Historical labeled churn rate in the selected data: {positive_share:.1%}.", f"{int(y.sum())} of {len(y)} customer records are labeled positive for churn."],
            "customer_predictions":[{"customer":str(customer_ids[i]), "churn_probability":round(float(predictions[best][i]),4), "predicted_churn":bool(predictions[best][i]>=.5)} for i in np.argsort(predictions[best])[::-1][:100]],
            "artifacts":{"models":artifacts}, "seed":int(seed), "split":"stratified 80/20 customer split"}


def predict_saved_churn(artifact: dict[str, Any], frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Apply a stored classifier to a compatible dataset without retraining."""
    params=artifact.get("parameters",{}); customer_col=_column(frame,params.get("customer_column",""))
    raw_features=params.get("raw_features",[])
    customer=frame[customer_col]; valid=customer.notna()
    work=frame.loc[valid].copy(); work["__customer"]=work[customer_col].astype(str)
    grouped=work.groupby("__customer",sort=True); pieces=[grouped.size().rename("transaction_count").to_frame()]
    for name in raw_features:
        col=_column(frame,name)
        if not is_numeric_dtype(frame[col].dtype) or is_bool_dtype(frame[col].dtype):
            raise PredictiveValidationError(f"Saved feature '{name}' is not numeric in the selected dataset.")
        work[name]=_number(work[name]); grouped=work.groupby("__customer",sort=True)
        part=grouped[name].agg(["mean","sum","max"]).fillna(0); part.columns=[f"{name}__{stat}" for stat in part.columns]; pieces.append(part)
    xframe=pd.concat(pieces,axis=1).astype(float)
    if xframe.empty: raise PredictiveValidationError("No customers with IDs are available to score.")
    if list(xframe.columns)!=artifact.get("feature_names"):
        raise PredictiveValidationError("Selected dataset features do not match this saved model.")
    model_name=artifact.get("algorithm"); model=artifact.get("model",{}).get("models",{}).get(model_name)
    if model is None: raise PredictiveValidationError("Saved classifier artifact is incomplete.")
    x=xframe.to_numpy()
    if model_name=="logistic_regression": probabilities=_predict_logistic(model,x)
    elif model_name=="random_forest": probabilities=np.mean([[_tree_probability(tree,row) for row in x] for tree in model["trees"]],axis=0)
    else: raise PredictiveValidationError("Saved classifier type is not supported.")
    return [{"customer":str(customer_id),"churn_probability":float(probability),"predicted_churn":bool(probability>=.5)} for customer_id,probability in zip(xframe.index,probabilities)]


def forecast_saved(artifact: dict[str, Any], horizon: int | None = None) -> dict[str, Any]:
    """Forecast with stored OLS parameters without fitting the model again."""
    params=artifact.get("parameters",{}); model=artifact.get("model",{})
    steps=int(horizon or params.get("horizon",30))
    if not 1<=steps<=90: raise PredictiveValidationError("Forecast horizon must be between 1 and 90 days.")
    coef=np.asarray(model.get("coefficients",[]),dtype=float)
    origin=pd.to_datetime(model.get("forecast_origin"),errors="coerce")
    n=int(model.get("history_length",0)); train_n=int(model.get("training_observations",0)); sigma=float(model.get("sigma",0))
    if len(coef)!=2 or pd.isna(origin) or n<2 or train_n<3: raise PredictiveValidationError("Saved forecast model metadata is incomplete.")
    x=np.column_stack((np.ones(steps),np.arange(n,n+steps,dtype=float))); pred=x@coef
    train_x=np.column_stack((np.ones(train_n),np.arange(train_n,dtype=float))); inverse=np.linalg.pinv(train_x.T@train_x)
    se=sigma*np.sqrt(1+np.einsum("ij,jk,ik->i",x,inverse,x))
    dates=pd.date_range(origin.normalize()+pd.Timedelta(days=1),periods=steps)
    return {"task":"forecast","algorithm":artifact.get("algorithm"),"forecast":[{"date":d.date().isoformat(),"predicted":float(p),"lower":float(p-1.96*s),"upper":float(p+1.96*s)} for d,p,s in zip(dates,pred,se)],"history":[],"test":[],"metrics":None,"interval_method":"Approximate 95% OLS prediction interval using stored training residual variance"}


def segment_saved(artifact: dict[str, Any], frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Assign customers to stored RFM centers without refitting clustering."""
    params=artifact.get("parameters",{}); customer_col=_column(frame,params.get("customer_column","")); date_col=_column(frame,params.get("date_column","")); money_col=_column(frame,params.get("monetary_column",""))
    if not is_numeric_dtype(frame[money_col].dtype): raise PredictiveValidationError("Monetary value column must be numeric for this saved model.")
    dates=pd.to_datetime(frame[date_col],errors="coerce",utc=True).dt.tz_localize(None); amount=_number(frame[money_col]); valid=frame[customer_col].notna()&dates.notna()&amount.notna()
    work=pd.DataFrame({"customer":frame.loc[valid,customer_col].astype(str),"date":dates[valid],"money":amount[valid]})
    order=params.get("order_column","")
    if order:
        order_col=_column(frame,order); order_values=frame.loc[valid,order_col].astype("string"); work["order"]=order_values.where(order_values.notna(),frame.index[valid].astype(str)).to_numpy()
    grouped=work.groupby("customer"); agg=grouped.agg(last_date=("date","max"),monetary=("money","sum"))
    if agg.empty: raise PredictiveValidationError("No customers have compatible RFM values in the selected dataset.")
    agg["frequency"]=grouped["order"].nunique() if order else grouped.size(); end=work.date.max().normalize()
    agg["recency"]=(end-agg.last_date.dt.normalize()).dt.days.astype(float)
    features=agg[["recency","frequency","monetary"]].fillna(0); model=artifact.get("model",{})
    mean=np.asarray(model.get("mean",[]),dtype=float); scale=np.asarray(model.get("scale",[]),dtype=float); centers=np.asarray(model.get("centers",[]),dtype=float)
    if centers.ndim!=2 or centers.shape[1]!=3 or len(mean)!=3 or len(scale)!=3: raise PredictiveValidationError("Saved segmentation model metadata is incomplete.")
    z=(features.to_numpy()-mean)/scale; labels=((z[:,None,:]-centers[None,:,:])**2).sum(axis=2).argmin(axis=1); names={int(k):v for k,v in model.get("segment_names",{}).items()}
    return [{"customer":str(customer),"segment":names.get(int(label),f"Segment {label+1}")} for customer,label in zip(features.index,labels)]


def _kmeans(x: np.ndarray, k: int, seed: int, iterations: int = 100) -> tuple[np.ndarray, np.ndarray, float]:
    rng=np.random.default_rng(seed); centers=x[rng.choice(len(x), size=k, replace=False)].copy()
    for _ in range(iterations):
        distances=((x[:,None,:]-centers[None,:,:])**2).sum(axis=2)
        labels=distances.argmin(axis=1); new=centers.copy(); empty=[]
        for i in range(k):
            if np.any(labels==i): new[i]=x[labels==i].mean(axis=0)
            else: empty.append(i)
        if empty:
            nearest=np.min(distances,axis=1)
            for cluster in empty:
                candidate=int(np.argmax(nearest)); new[cluster]=x[candidate]; nearest[candidate]=-1
        if not empty and np.allclose(new, centers): centers=new; break
        centers=new
    labels=((x[:,None,:]-centers[None,:,:])**2).sum(axis=2).argmin(axis=1)
    inertia=float(((x-centers[labels])**2).sum())
    return labels, centers, inertia


def _silhouette(x: np.ndarray, labels: np.ndarray) -> float | None:
    unique=np.unique(labels)
    if len(unique)<2 or len(unique)>=len(x): return None
    if len(x)>1000:
        rng=np.random.default_rng(42); sample=np.sort(rng.choice(len(x),1000,replace=False)); x=x[sample]; labels=labels[sample]
    dist=np.sqrt(((x[:,None,:]-x[None,:,:])**2).sum(axis=2)); scores=[]
    for i,label in enumerate(labels):
        same=np.flatnonzero(labels==label); same=same[same!=i]
        a=float(dist[i,same].mean()) if len(same) else 0
        b=min(float(dist[i,labels==other].mean()) for other in unique if other!=label)
        scores.append((b-a)/max(a,b) if max(a,b)>0 else 0)
    return float(np.mean(scores))


def segment_customers(frame: pd.DataFrame, customer_column: str, date_column: str, monetary_column: str, order_column: str = "", clusters: int = 4, seed: int = 42) -> dict[str, Any]:
    customer_col,date_col,money_col=_column(frame,customer_column),_column(frame,date_column),_column(frame,monetary_column)
    if not is_numeric_dtype(frame[money_col].dtype) or is_bool_dtype(frame[money_col].dtype): raise PredictiveValidationError("Monetary value column must be numeric.")
    if not 2 <= int(clusters) <= 10: raise PredictiveValidationError("Choose between 2 and 10 customer segments.")
    dates=pd.to_datetime(frame[date_col],errors="coerce",utc=True).dt.tz_localize(None)
    amount=_number(frame[money_col]); valid=frame[customer_col].notna() & dates.notna() & amount.notna()
    work=pd.DataFrame({"customer":frame.loc[valid,customer_col].astype(str),"date":dates[valid],"money":amount[valid]})
    if order_column:
        order_col=_column(frame,order_column); order_values=frame.loc[valid,order_col].astype("string"); work["order"]=order_values.where(order_values.notna(),frame.index[valid].astype(str)).to_numpy()
    if work.empty: raise PredictiveValidationError("No rows have a valid customer, date, and monetary value.")
    maxdate=work.date.max().normalize()
    grouped=work.groupby("customer")
    agg=grouped.agg(last_date=("date","max"), monetary=("money","sum"))
    agg["frequency"] = grouped["order"].nunique() if order_column else grouped.size()
    agg["recency"]=((maxdate-agg.last_date.dt.normalize()).dt.days).astype(float)
    if len(agg)<max(6,int(clusters)): raise PredictiveValidationError(f"At least {max(6,int(clusters))} valid customers are required.")
    features=agg[["recency","frequency","monetary"]].replace([np.inf,-np.inf],np.nan).fillna(0)
    mean=features.mean().to_numpy(); scale=features.std(ddof=0).to_numpy().copy(); scale[scale==0]=1
    z=(features.to_numpy()-mean)/scale
    if np.unique(z, axis=0).shape[0] < int(clusters):
        raise PredictiveValidationError("The selected data has fewer distinct RFM profiles than the requested cluster count.")
    labels,centers,inertia=_kmeans(z,int(clusters),int(seed))
    profiles=[]; names_by_cluster={}
    for i in range(int(clusters)):
        part=agg.iloc[np.flatnonzero(labels==i)]
        if part.empty: continue
        med=part[["recency","frequency","monetary"]].median()
        r,f,m=med["recency"],med["frequency"],med["monetary"]
        if m>=agg.monetary.median() and f>=agg.frequency.median() and r<=agg.recency.median(): name="Champions"
        elif m>=agg.monetary.median() and r>agg.recency.median(): name="At-risk high-value"
        elif f<=agg.frequency.median(): name="New or low-frequency"
        else: name="Steady customers"
        names_by_cluster[i]=name
        profiles.append({"cluster":i,"segment":name,"customers":int(len(part)),"median_recency_days":float(r),"median_frequency":float(f),"median_monetary":float(m)})
    max_k=min(8,len(agg)-1); elbow=[]
    for k in range(2,max_k+1):
        _lab,_cen,loss=_kmeans(z,k,int(seed)+k); elbow.append({"clusters":k,"inertia":loss})
    distribution=[{"segment":p["segment"],"customers":p["customers"]} for p in profiles]
    assignments=[{"customer":str(customer),"segment":names_by_cluster[int(label)]} for customer,label in zip(agg.index,labels) if int(label) in names_by_cluster]
    return {"task":"segmentation","algorithm":"RFM K-Means","cluster_count":int(clusters),"customer_count":len(agg),"profiles":profiles,
            "distribution":distribution,"silhouette":_silhouette(z,labels),"elbow":elbow,"inertia":inertia,
            "assignments":assignments[:1000],"feature_names":["recency","frequency","monetary"],
            "insights":[f"The highest median-spend segment is {max(profiles,key=lambda p:p['median_monetary'])['segment']} (median monetary value {max(p['median_monetary'] for p in profiles):,.2f})." if profiles else "No segment profiles available.", f"Segmentation covers {len(agg)} customers from rows with valid customer, date, and monetary values."],
            "artifacts":{"centers":centers.tolist(),"mean":mean.tolist(),"scale":scale.tolist(),"segment_names":names_by_cluster,"cluster_count":int(clusters)},"seed":int(seed)}
