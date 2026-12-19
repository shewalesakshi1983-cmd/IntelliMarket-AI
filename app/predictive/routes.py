"""Authenticated predictive analytics pages and dataset-scoped training."""
from __future__ import annotations

import hashlib
import hmac
import json

import pandas as pd
import plotly.graph_objects as go
from flask import abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from database import db
from ..data_hub.access import owned_dataset, owned_workspace
from ..data_hub.files import DatasetFileError, load_stored_dataset
from ..models import AnalysisHistory, Dataset, Workspace
from . import predictive
from .engine import (PredictiveValidationError, forecast_sales, train_churn,
                     segment_customers, forecast_saved, predict_saved_churn,
                     segment_saved)
from .services import TASK_TYPES, load_model, save_model


def _scope():
    workspaces = list(db.session.execute(select(Workspace).where(Workspace.owner_id == current_user.id).order_by(Workspace.name)).scalars())
    datasets = list(db.session.execute(select(Dataset).join(Workspace).where(Dataset.uploaded_by_id == current_user.id, Workspace.owner_id == current_user.id).order_by(Dataset.name)).scalars())
    return workspaces, datasets


def _load(dataset_id: int):
    dataset = owned_dataset(dataset_id, current_user.id)
    workspace = owned_workspace(dataset.workspace_id, current_user.id)
    try:
        _payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
    except (OSError, DatasetFileError):
        raise PredictiveValidationError("The selected dataset is unavailable or invalid.")
    if frame.empty:
        raise PredictiveValidationError("The selected dataset has no rows. Upload or select a non-empty dataset.")
    if len(frame.columns) < 1:
        raise PredictiveValidationError("The selected dataset has no usable columns.")
    return workspace, dataset, frame


def _columns(frame):
    numeric = [str(c) for c in frame.columns if pd.api.types.is_numeric_dtype(frame[c].dtype) and not pd.api.types.is_bool_dtype(frame[c].dtype)]
    dates = [str(c) for c in frame.columns if pd.api.types.is_datetime64_any_dtype(frame[c].dtype) or any(token in str(c).lower() for token in ("date", "time"))]
    categorical = [str(c) for c in frame.columns if str(c) not in numeric]
    return {"all_columns": list(map(str, frame.columns)), "numeric_columns": numeric, "date_columns": dates, "categorical_columns": categorical}


def _chart(result):
    task = result["task"]
    if task == "forecast":
        test = result["test"]; hist = result["history"]
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=[x["date"] for x in hist], y=[x["actual"] for x in hist], mode="lines", name="Historical actual"))
        fig.add_trace(go.Scatter(x=[x["date"] for x in test], y=[x["predicted"] for x in test], mode="lines+markers", name="Test predictions"))
        future = result["forecast"]
        fig.add_trace(go.Scatter(x=[x["date"] for x in future], y=[x["upper"] for x in future], mode="lines", line={"width":0}, showlegend=False, hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=[x["date"] for x in future], y=[x["lower"] for x in future], mode="lines", line={"width":0}, fill="tonexty", fillcolor="rgba(23,108,91,.18)", name="Approx. 95% prediction interval", hoverinfo="skip"))
        fig.add_trace(go.Scatter(x=[x["date"] for x in future], y=[x["predicted"] for x in future], mode="lines+markers", name="Forecast"))
        fig.update_layout(title="Historical sales, holdout evaluation, and forecast", xaxis_title="Date", yaxis_title="Sales", hovermode="x unified")
    elif task == "churn":
        best = result["models"][result["algorithm"]]
        imp = best["feature_importance"]
        fig = go.Figure(go.Bar(x=[x["importance"] for x in imp], y=[x["feature"] for x in imp], orientation="h", hovertemplate="%{y}: %{x:.4f}<extra></extra>"))
        fig.update_layout(title=f"Feature importance · {result['algorithm'].replace('_',' ').title()}", xaxis_title="Importance", yaxis_title="Feature", yaxis={"autorange":"reversed"})
    else:
        fig = go.Figure(go.Bar(x=[x["segment"] for x in result["distribution"]], y=[x["customers"] for x in result["distribution"]], hovertemplate="%{x}: %{y} customers<extra></extra>"))
        fig.update_layout(title="Customer distribution by RFM segment", xaxis_title="Segment", yaxis_title="Customers")
    fig.update_layout(autosize=True, margin={"l":50,"r":20,"t":60,"b":60})
    return fig.to_json()


def _pseudonym(value):
    key = str(current_app.config["SECRET_KEY"]).encode("utf-8")
    token = hmac.new(key, str(value).encode("utf-8"), hashlib.sha256).hexdigest()[:12]
    return "Customer-" + token


def _render_task(task, error=None, workspace=None, dataset=None, frame=None):
    workspaces, datasets = _scope()
    return render_template(f"predictive/{task}.html", task=task, workspaces=workspaces, datasets=datasets, workspace=workspace, dataset=dataset, **(_columns(frame) if frame is not None else {"all_columns":[],"numeric_columns":[],"date_columns":[],"categorical_columns":[]}), error=error)


@predictive.get("/")
@login_required
def dashboard():
    workspaces, datasets = _scope()
    rows = list(db.session.execute(select(AnalysisHistory).where(AnalysisHistory.requested_by_id == current_user.id, AnalysisHistory.analysis_type.in_(TASK_TYPES.values()), AnalysisHistory.status == "completed").order_by(AnalysisHistory.created_at.desc()).limit(8)).scalars())
    return render_template("predictive/dashboard.html", datasets=datasets, history=rows)


@predictive.route("/forecast", methods=["GET", "POST"])
@login_required
def forecast():
    return _run_task("forecast")


@predictive.route("/churn", methods=["GET", "POST"])
@login_required
def churn():
    return _run_task("churn")


@predictive.route("/segmentation", methods=["GET", "POST"])
@login_required
def segmentation():
    return _run_task("segmentation")


def _run_task(task):
    if request.method == "GET":
        ds_id = request.args.get("dataset_id", type=int)
        if not ds_id: return _render_task(task)
        try:
            workspace, dataset, frame = _load(ds_id)
            return _render_task(task, workspace=workspace, dataset=dataset, frame=frame)
        except PredictiveValidationError as error:
            return _render_task(task, error=str(error))
    workspace = dataset = frame = None
    try:
        workspace, dataset, frame = _load(int(request.form.get("dataset_id", "0")))
        seed = int(request.form.get("seed", "42"))
        if not 0 <= seed <= 2**31-1: raise PredictiveValidationError("Random seed must be between 0 and 2,147,483,647.")
        if task == "forecast":
            result = forecast_sales(frame, request.form.get("date_column", ""), request.form.get("target_column", ""), int(request.form.get("horizon", "30")))
            parameters = {"date_column":result["date_column"],"target_column":result["target_column"],"horizon":result["horizon"],"model":result["algorithm"]}
        elif task == "churn":
            if not request.form.getlist("algorithms"):
                raise PredictiveValidationError("Select at least one classifier to train.")
            result = train_churn(frame, request.form.get("customer_column", ""), request.form.get("target_column", ""), request.form.getlist("feature_columns"), request.form.getlist("algorithms"), seed)
            parameters = {"customer_column":result["customer_column"],"target_column":result["target_column"],"features":result["feature_names"],"raw_features":request.form.getlist("feature_columns"),"algorithms":list(result["models"].keys()),"seed":seed,"split":result["split"]}
            result["customer_predictions"] = [{**p,"customer":_pseudonym(p["customer"])} for p in result["customer_predictions"]]
        else:
            result = segment_customers(frame, request.form.get("customer_column", ""), request.form.get("date_column", ""), request.form.get("monetary_column", ""), request.form.get("order_column", ""), int(request.form.get("clusters", "4")), seed)
            parameters = {"customer_column":request.form.get("customer_column"),"date_column":request.form.get("date_column"),"monetary_column":request.form.get("monetary_column"),"order_column":request.form.get("order_column", ""),"clusters":result["cluster_count"],"seed":seed}
            result["assignments"] = [{**item,"customer":_pseudonym(item["customer"])} for item in result["assignments"]]
        row = save_model(current_user.id, dataset, task, parameters, result)
        return render_template("predictive/result.html", result=result, chart=_chart(result), dataset=dataset, workspace=workspace, model=row, model_metrics=result.get("models"))
    except (PredictiveValidationError, ValueError, TypeError, OverflowError) as error:
        return _render_task(task, error=str(error), workspace=workspace, dataset=dataset, frame=frame), 400


@predictive.get("/history")
@login_required
def history():
    statement=select(AnalysisHistory).where(AnalysisHistory.requested_by_id==current_user.id,AnalysisHistory.analysis_type.in_(TASK_TYPES.values()))
    task=request.args.get("task", "")
    if task in TASK_TYPES: statement=statement.where(AnalysisHistory.analysis_type==TASK_TYPES[task])
    rows=list(db.session.execute(statement.order_by(AnalysisHistory.created_at.desc())).scalars())
    return render_template("predictive/history.html", history=rows, task=task)


@predictive.route("/models/<int:model_id>", methods=["GET", "POST"])
@login_required
def model_detail(model_id):
    row=db.session.execute(select(AnalysisHistory).join(Dataset,AnalysisHistory.dataset_id==Dataset.id).join(Workspace,Dataset.workspace_id==Workspace.id).where(AnalysisHistory.id==model_id,AnalysisHistory.requested_by_id==current_user.id,AnalysisHistory.analysis_type.in_(TASK_TYPES.values()),Dataset.uploaded_by_id==current_user.id,Workspace.owner_id==current_user.id)).scalar_one_or_none()
    if row is None: abort(404)
    try: artifact=load_model(row,current_user.id)
    except FileNotFoundError: abort(404,description="The saved model is unavailable.")
    if request.method == "POST":
        try:
            if artifact["task"] == "forecast":
                selected_dataset=row.dataset; _workspace=selected_dataset.workspace
                result=forecast_saved(artifact,request.form.get("horizon",type=int))
                result["metrics"]=(row.results_json or {}).get("metrics")
                return render_template("predictive/result.html",result=result,chart=_chart(result),dataset=selected_dataset,workspace=selected_dataset.workspace,model=row,model_metrics=None)
            selected_id=request.form.get("dataset_id",type=int) or row.dataset_id
            _workspace, selected_dataset, frame = _load(selected_id)
            if artifact["task"] == "churn":
                predictions=predict_saved_churn(artifact,frame)
                eligible_count=len(predictions)
                predictions=sorted(predictions,key=lambda p:p["churn_probability"],reverse=True)[:100]
                for prediction in predictions: prediction["customer"]=_pseudonym(prediction["customer"])
                scored={"task":"churn_scoring","algorithm":artifact.get("algorithm"),"customer_count":eligible_count,"customer_predictions":predictions,"insights":[f"The saved model scored {eligible_count} eligible customers from the selected dataset; the table shows up to 100."],"models":{}}
                fig=go.Figure(go.Histogram(x=[p["churn_probability"] for p in predictions],nbinsx=10,name="Estimated probability")); fig.update_layout(title="Saved model churn score distribution",xaxis_title="Estimated churn probability",yaxis_title="Customers",autosize=True)
                return render_template("predictive/score.html",result=scored,chart=fig.to_json(),dataset=selected_dataset,model=row)
            assignments=segment_saved(artifact,frame)
            for assignment in assignments: assignment["customer"]=_pseudonym(assignment["customer"])
            counts=pd.Series([a["segment"] for a in assignments]).value_counts()
            scored={"task":"segmentation_scoring","assignments":assignments[:1000],"customer_count":len(assignments),"insights":[f"The saved model assigned {len(assignments)} customers to its existing RFM clusters." ]}
            fig=go.Figure(go.Bar(x=counts.index.tolist(),y=counts.values.tolist())); fig.update_layout(title="Saved model segment assignments",xaxis_title="Segment",yaxis_title="Customers",autosize=True)
            return render_template("predictive/score.html",result=scored,chart=fig.to_json(),dataset=selected_dataset,model=row)
        except (PredictiveValidationError,ValueError,TypeError) as error:
            flash(str(error),"error")
    _workspaces,datasets=_scope()
    return render_template("predictive/model_detail.html", model=row, artifact=artifact, dataset=row.dataset, datasets=datasets)
