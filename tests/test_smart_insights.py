"""Smart Insights statistical detection and authenticated history tests."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
from flask import g

from app import create_app
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from app.smart_insights.engine import (InsightsValidationError, analyze_frame,
    detect_iqr, detect_isolation_forest, detect_rolling, detect_zscore, severity_for)
from config import Config
from database import db


def frame():
    return pd.DataFrame({"Order Date":pd.date_range("2025-01-01",periods=40),
        "Order ID":[f"o{i}" for i in range(40)],"Customer ID":[f"secret{i}" for i in range(40)],
        "Product":["A"]*30+["B"]*10,"Category":["Tools"]*40,"Region":["West"]*40,
        "Revenue":[100.0]*39+[1000.0],"Profit":[20.0]*40,"Quantity":[1]*40})


class EngineTests(unittest.TestCase):
    def test_zscore_and_iqr_detection(self):
        values=[10,11,9,10,12,11,10,100]
        self.assertTrue(detect_zscore(values,2.0))
        self.assertTrue(detect_iqr(values))

    def test_isolation_forest_is_reproducible(self):
        values=np.array([1,1.1,.9,1.05,1.02,1.01,.99,1.04,1.03,20.])
        first=detect_isolation_forest(values,random_state=7)
        second=detect_isolation_forest(values,random_state=7)
        self.assertEqual([(x["observed"],x["method"]) for x in first],[(x["observed"],x["method"]) for x in second])
        self.assertTrue(first)

    def test_rolling_uses_matching_weekdays(self):
        dates=pd.date_range("2025-01-01",periods=70)
        values=pd.Series([100.0]*69+[500.0],index=dates)
        found=detect_rolling(values,window=8,threshold=2)
        self.assertTrue(found)
        self.assertIn("same-weekday",found[-1]["method"])

    def test_insights_have_evidence_and_customer_ids_are_not_exposed(self):
        result=analyze_frame(frame(),"Orders",["zscore","iqr","isolation_forest","rolling"])
        titles={i["title"] for i in result["insights"]}
        self.assertIn("Revenue summary",titles)
        self.assertIn("Product performance",titles)
        self.assertIn("Data quality overview",titles)
        self.assertTrue(all({"title","description","evidence","dataset","detected_at","significance"}<=set(i) for i in result["insights"]))
        self.assertNotIn("secret0",str(result))
        self.assertIn("severity",result["charts"])

    def test_empty_and_bad_config(self):
        with self.assertRaises(InsightsValidationError): analyze_frame(pd.DataFrame(),"empty")
        with self.assertRaises(InsightsValidationError): analyze_frame(frame(),"x",["unknown"])
        with self.assertRaises(InsightsValidationError): analyze_frame(frame(),"x",threshold=50)
        with self.assertRaises(InsightsValidationError): analyze_frame(frame(),"x",threshold=float("nan"))

    def test_severity_classification(self):
        self.assertEqual(severity_for(140),"critical")
        self.assertEqual(severity_for(-60),"high")
        self.assertEqual(severity_for(25),"medium")
        self.assertEqual(severity_for(5),"low")


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        cfg=type("SmartTestConfig",(Config,),{"SECRET_KEY":"smart-test","TESTING":True,"WTF_CSRF_ENABLED":False,
            "SQLALCHEMY_DATABASE_URI":"sqlite://","SQLALCHEMY_ENGINE_OPTIONS":{},"DATASET_UPLOAD_FOLDER":self.tmp.name})
        self.app=create_app(cfg); self.client=self.app.test_client(); self.ctx=self.app.app_context(); self.ctx.push()
        db.metadata.create_all(bind=db.engine,tables=[User.__table__,Workspace.__table__,Dataset.__table__,AnalysisHistory.__table__,Report.__table__,ActivityLog.__table__])
        self.user=self._user("smart-owner"); self.other=self._user("smart-other")
        self.ws=Workspace(owner_id=self.user.id,name="Workspace",slug="smart"); db.session.add(self.ws); db.session.flush()
        self.ds=Dataset(workspace_id=self.ws.id,uploaded_by_id=self.user.id,name="Orders",original_filename="orders.csv",storage_key="a"*32+".csv",file_format="csv")
        db.session.add(self.ds); db.session.commit(); frame().to_csv(Path(self.tmp.name)/self.ds.storage_key,index=False)
        self._login(self.client,self.user)

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.ctx.pop(); self.tmp.cleanup()

    @staticmethod
    def _user(name):
        user=User(email=name+"@example.com",username=name); user.set_password("secret-pass"); db.session.add(user); db.session.commit(); return user

    @staticmethod
    def _login(client,user):
        with client.session_transaction() as s: s["_user_id"]=str(user.id); s["_fresh"]=True

    def test_auth_ownership_scan_alerts_and_history(self):
        anon=self.app.test_client(); self.assertEqual(anon.get("/smart-insights/").status_code,302)
        self.assertEqual(self.client.post("/auth/login",data={"identifier":self.user.username,"password":"secret-pass"}).status_code,302)
        self.assertEqual(self.client.get("/smart-insights/").status_code,200)
        response=self.client.post("/smart-insights/workspace",data={"workspace_id":self.ws.id,"dataset_id":self.ds.id,"methods":["iqr"]})
        self.assertIn("/smart-insights/runs/",response.location or "",response.location)
        self.assertEqual(response.status_code,302,response.get_data(as_text=True))
        if db.session.query(AnalysisHistory).count()==0:
            with self.client.session_transaction() as session: self.fail(f"No analysis saved; flash={session.get('_flashes')}")
        run=db.session.query(AnalysisHistory).one(); self.assertEqual(run.analysis_type,"smart_insights")
        self.assertEqual(self.client.get("/smart-insights/history").status_code,200)
        self.assertEqual(self.client.get(f"/smart-insights/runs/{run.id}").status_code,200)
        g.pop("_login_user",None)
        other_client=self.app.test_client(); other_client.post("/auth/login",data={"identifier":self.other.username,"password":"secret-pass"})
        self.assertEqual(other_client.get(f"/smart-insights/runs/{run.id}").status_code,404)
        self.assertEqual(other_client.get(f"/smart-insights/runs/{run.id}/anomalies/0").status_code,404)

    def test_alert_mark_read_and_deduplication(self):
        self.client.post("/smart-insights/workspace",data={"workspace_id":self.ws.id,"dataset_id":self.ds.id,"methods":["iqr"]})
        run=db.session.query(AnalysisHistory).one(); alerts=run.results_json["alerts"]
        if alerts:
            self.client.post("/smart-insights/alerts",data={"run_id":run.id,"alert_index":0})
            db.session.refresh(run); self.assertTrue(run.results_json["alerts"][0]["read"])
        self.client.post("/smart-insights/workspace",data={"workspace_id":self.ws.id,"dataset_id":self.ds.id,"methods":["iqr"]})
        runs=db.session.query(AnalysisHistory).order_by(AnalysisHistory.id).all()
        if len(runs)>1 and runs[0].results_json["alerts"] and runs[1].results_json["alerts"]:
            self.assertTrue(runs[1].results_json["alerts"][0]["duplicate"])


if __name__=="__main__": unittest.main()
