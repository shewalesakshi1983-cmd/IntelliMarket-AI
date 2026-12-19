"""Authenticated Smart Insights dashboard, scans, alert history, and comparisons."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import select

from database import db
from ..data_hub.access import owned_dataset, owned_workspace
from ..data_hub.files import DatasetFileError, load_stored_dataset
from ..models import AnalysisHistory, Dataset, Workspace
from . import smart_insights
from .engine import InsightsValidationError, analyze_frame


RUN_TYPE = "smart_insights"


def _owned_run(run_id: int) -> AnalysisHistory:
    run = db.session.execute(select(AnalysisHistory).join(Dataset).join(Workspace).where(
        AnalysisHistory.id == run_id, AnalysisHistory.analysis_type == RUN_TYPE,
        AnalysisHistory.requested_by_id == current_user.id, Dataset.uploaded_by_id == current_user.id,
        Workspace.owner_id == current_user.id,
    )).scalar_one_or_none()
    if run is None: abort(404)
    return run


def _workspaces():
    return db.session.execute(select(Workspace).where(Workspace.owner_id == current_user.id).order_by(Workspace.name)).scalars().all()


def _datasets():
    return db.session.execute(select(Dataset).join(Workspace).where(
        Dataset.uploaded_by_id == current_user.id, Workspace.owner_id == current_user.id
    ).order_by(Dataset.name)).scalars().all()


def _recent_runs(limit=100):
    return db.session.execute(select(AnalysisHistory).join(Dataset).join(Workspace).where(
        AnalysisHistory.analysis_type == RUN_TYPE, AnalysisHistory.requested_by_id == current_user.id,
        Dataset.uploaded_by_id == current_user.id, Workspace.owner_id == current_user.id,
    ).order_by(AnalysisHistory.created_at.desc()).limit(limit)).scalars().all()


@smart_insights.get("/")
@login_required
def dashboard():
    runs = _recent_runs(20)
    latest = runs[0] if runs else None
    return render_template("smart_insights/dashboard.html", runs=runs, latest=latest,
                           workspaces=_workspaces(), datasets=_datasets())


@smart_insights.route("/workspace", methods=["GET", "POST"])
@login_required
def workspace():
    workspaces, datasets = _workspaces(), _datasets()
    if request.method == "POST":
        try:
            dataset_id = int(request.form.get("dataset_id", ""))
            dataset = owned_dataset(dataset_id, current_user.id)
            workspace_obj = owned_workspace(dataset.workspace_id, current_user.id)
            if request.form.get("workspace_id") and int(request.form["workspace_id"]) != workspace_obj.id:
                abort(404)
            methods = request.form.getlist("methods")
            payload, frame = load_stored_dataset(dataset.storage_key, dataset.file_format)
            result = analyze_frame(frame, dataset.name, methods,
                                   float(request.form.get("threshold", 3)),
                                   float(request.form.get("iqr_multiplier", 1.5)),
                                   int(request.form.get("rolling_window", 8)))
            # Customer dimension labels and row-level identifiers are never persisted.
            for insight in result["insights"]:
                if insight["title"] == "Customer purchase pattern":
                    insight["evidence"].pop("highest_group", None)
                    insight["evidence"].pop("lowest_group", None)
            recent = _recent_runs(100)
            seen = set()
            cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)
            for run in recent:
                if run.created_at and run.created_at.replace(tzinfo=None) >= cutoff:
                    for alert in (run.results_json or {}).get("alerts", []): seen.add(alert.get("key"))
            alerts_by_key={}
            for item in result["anomalies"]:
                raw = "|".join((str(dataset.id), item["metric"], item.get("label", ""),
                                "up" if item["deviation"] > 0 else "down"))
                key=hashlib.sha256(raw.encode()).hexdigest()[:24]
                if key in alerts_by_key:
                    continue
                duplicate=key in seen
                alerts_by_key[key]={"key":key,"anomaly":item,"read":False,"duplicate":duplicate}
            alerts=list(alerts_by_key.values())
            result["alerts"] = alerts
            record=AnalysisHistory(dataset_id=dataset.id, requested_by_id=current_user.id,
                analysis_type=RUN_TYPE,status="completed",started_at=datetime.now(timezone.utc).replace(tzinfo=None),
                completed_at=datetime.now(timezone.utc).replace(tzinfo=None),
                parameters_json={"methods":methods,"threshold":float(request.form.get("threshold",3)),
                                 "iqr_multiplier":float(request.form.get("iqr_multiplier",1.5)),
                                 "rolling_window":int(request.form.get("rolling_window",8)),"workspace_id":workspace_obj.id},
                results_json=result)
            db.session.add(record); db.session.commit()
            flash(f"Analysis completed: {len(result['insights'])} insights and {sum(not a['duplicate'] for a in alerts)} new alerts.","success")
            return redirect(url_for("smart_insights.run_detail",run_id=record.id))
        except (ValueError, TypeError, InsightsValidationError, DatasetFileError) as error:
            db.session.rollback(); flash(str(error) or "Check the selected dataset and detection settings.","error")
        except Exception:
            db.session.rollback(); raise
    selected_workspace=request.values.get("workspace_id","")
    selected_dataset=request.values.get("dataset_id","")
    return render_template("smart_insights/workspace.html",workspaces=workspaces,datasets=datasets,
                           selected_workspace=selected_workspace,selected_dataset=selected_dataset)


@smart_insights.get("/history")
@login_required
def history():
    return render_template("smart_insights/history.html",runs=_recent_runs(100))


@smart_insights.get("/runs/<int:run_id>")
@login_required
def run_detail(run_id: int):
    run=_owned_run(run_id)
    return render_template("smart_insights/run_detail.html",run=run,result=run.results_json or {})


@smart_insights.get("/runs/<int:run_id>/anomalies/<int:index>")
@login_required
def anomaly_detail(run_id: int,index: int):
    run=_owned_run(run_id); anomalies=(run.results_json or {}).get("anomalies",[])
    if index < 0 or index >= len(anomalies): abort(404)
    return render_template("smart_insights/anomaly_detail.html",run=run,anomaly=anomalies[index])


@smart_insights.route("/alerts",methods=["GET","POST"])
@login_required
def alerts():
    if request.method=="POST":
        run=_owned_run(int(request.form.get("run_id","0"))); index=int(request.form.get("alert_index","-1"))
        result=dict(run.results_json or {}); items=list(result.get("alerts",[]))
        if index<0 or index>=len(items): abort(404)
        items[index]=dict(items[index]); items[index]["read"]=True; result["alerts"]=items
        run.results_json=result; db.session.commit(); flash("Alert marked as read.","success")
        return redirect(url_for("smart_insights.alerts"))
    severity=request.args.get("severity","").lower(); start=request.args.get("from",""); end=request.args.get("to","")
    items=[]
    for run in _recent_runs(200):
        for index,alert in enumerate((run.results_json or {}).get("alerts",[])):
            anomaly=alert.get("anomaly",{}); detected=anomaly.get("detected_at","")
            if severity and anomaly.get("severity")!=severity: continue
            if start and detected[:10]<start: continue
            if end and detected[:10]>end: continue
            items.append({"run":run,"index":index,"alert":alert})
    return render_template("smart_insights/alerts.html",items=items,severity=severity,start=start,end=end)


@smart_insights.get("/compare")
@login_required
def compare():
    runs=_recent_runs(100); left=right=None
    try:
        if request.args.get("left"): left=_owned_run(int(request.args["left"]))
        if request.args.get("right"): right=_owned_run(int(request.args["right"]))
        if left and right and left.dataset_id != right.dataset_id: abort(400,"Compare runs for the same dataset.")
    except ValueError: abort(404)
    return render_template("smart_insights/compare.html",runs=runs,left=left,right=right)
