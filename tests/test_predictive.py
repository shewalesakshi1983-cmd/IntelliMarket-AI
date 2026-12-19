"""Predictive engine, model registry, and ownership coverage."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from app import create_app
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from app.predictive.engine import (PredictiveValidationError, forecast_sales,
                                   prepare_churn_features, segment_customers,
                                   train_churn, forecast_saved,
                                   predict_saved_churn, segment_saved)
from app.predictive.services import load_model, save_model
from config import Config
from database import db


class PredictionEngineTests(unittest.TestCase):
    def test_forecast_time_split_metrics_and_interval(self):
        dates = pd.date_range("2026-01-01", periods=42)
        frame = pd.DataFrame({"day": dates, "sales": np.arange(42, dtype=float)*10+5})
        result = forecast_sales(frame, "day", "sales", 7)
        self.assertEqual(result["training_rows"] + result["test_rows"], 42)
        self.assertIn("mae", result["metrics"])
        self.assertTrue(all(row["lower"] <= row["predicted"] <= row["upper"] for row in result["forecast"]))
        self.assertEqual(len(result["forecast"]), 7)

    def test_forecast_rejects_invalid_dataset_and_horizon(self):
        with self.assertRaises(PredictiveValidationError): forecast_sales(pd.DataFrame({"d": ["bad"], "v": [1]}), "d", "v")
        with self.assertRaises(PredictiveValidationError): forecast_sales(pd.DataFrame({"d": pd.date_range("2026-01-01", periods=10), "v": range(10)}), "d", "v", 200)
        with self.assertRaises(PredictiveValidationError): forecast_sales(pd.DataFrame({"d": pd.date_range("2026-01-01", periods=10), "v": list("abcdefghij")}), "d", "v")
        with self.assertRaises(PredictiveValidationError): forecast_sales(pd.DataFrame(columns=["d","v"]), "d", "v")

    def test_churn_feature_preparation_classifiers_and_metrics(self):
        n=80
        frame=pd.DataFrame({"customer":[f"c{i}" for i in range(n)],"churn":[int(i>=40) for i in range(n)],"spend":[float(i) for i in range(n)],"visits":[float(i%13) for i in range(n)]})
        x,y,ids=prepare_churn_features(frame,"customer","churn",["spend","visits"])
        self.assertEqual((len(x),len(y),len(ids)),(80,80,80))
        result=train_churn(frame,"customer","churn",["spend","visits"],seed=9)
        self.assertEqual(set(result["models"]),{"logistic_regression","random_forest"})
        for model in result["models"].values():
            self.assertIn("confusion_matrix",model["metrics"])
            self.assertIn("roc_auc",model["metrics"])
        self.assertEqual(len(result["customer_predictions"]),80)
        artifact={"algorithm":result["algorithm"],"feature_names":result["feature_names"],"parameters":{"customer_column":"customer","raw_features":["spend","visits"]},"model":result["artifacts"]}
        scored=predict_saved_churn(artifact,frame.drop(columns=["churn"]))
        self.assertEqual(len(scored),80)

    def test_churn_rejects_unrecognized_labels_and_missing_features(self):
        frame=pd.DataFrame({"customer":[f"c{i}" for i in range(12)],"churn":["maybe"]*12,"value":range(12)})
        with self.assertRaises(PredictiveValidationError): train_churn(frame,"customer","churn")
        frame["churn"]=[i%2 for i in range(12)]
        with self.assertRaises(PredictiveValidationError): prepare_churn_features(frame,"customer","churn",["secret_missing"])

    def test_rfm_segmentation_profiles_elbow_and_invalid_input(self):
        rows=[]
        for customer in range(24):
            for purchase in range(3+(customer%4)):
                rows.append({"customer":f"c{customer}","date":pd.Timestamp("2026-05-01")-pd.Timedelta(days=customer%12),"amount":float((customer+1)*(purchase+1)),"order":f"{customer}-{purchase}"})
        frame=pd.DataFrame(rows); result=segment_customers(frame,"customer","date","amount","order",4,17)
        self.assertEqual(result["customer_count"],24)
        self.assertEqual(sum(p["customers"] for p in result["profiles"]),24)
        self.assertTrue(result["elbow"])
        self.assertTrue(result["assignments"])
        artifact={"algorithm":result["algorithm"],"parameters":{"customer_column":"customer","date_column":"date","monetary_column":"amount","order_column":"order"},"model":result["artifacts"]}
        self.assertEqual(len(segment_saved(artifact,frame)),24)
        with self.assertRaises(PredictiveValidationError): segment_customers(frame,"missing","date","amount",clusters=4)


class PredictiveRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        cfg=type("PredictiveConfig",(Config,),{"DATASET_UPLOAD_FOLDER":self.temp.name,"PREDICTION_MODEL_STORAGE_FOLDER":str(Path(self.temp.name)/"private-models"),"TESTING":True,"WTF_CSRF_ENABLED":False,"SQLALCHEMY_DATABASE_URI":"sqlite://","SQLALCHEMY_ENGINE_OPTIONS":{}})
        self.app=create_app(cfg); self.client=self.app.test_client(); self.ctx=self.app.app_context(); self.ctx.push()
        db.metadata.create_all(bind=db.engine,tables=[User.__table__,Workspace.__table__,Dataset.__table__,AnalysisHistory.__table__,Report.__table__,ActivityLog.__table__])
        self.user=User(email="predict@example.com",username="predict"); self.user.set_password("test-password")
        self.other=User(email="predict-other@example.com",username="predict-other"); self.other.set_password("test-password")
        db.session.add_all([self.user,self.other]); db.session.flush()
        self.workspace=Workspace(owner_id=self.user.id,name="Sales",slug="sales"); db.session.add(self.workspace); db.session.flush()
        self.dataset=Dataset(workspace_id=self.workspace.id,uploaded_by_id=self.user.id,name="Daily sales",original_filename="daily.csv",storage_key="c"*32+".csv",file_format="csv",row_count=35)
        db.session.add(self.dataset); db.session.commit()
        values="date,sales\n"+"\n".join(f"2026-01-{i+1:02d},{i*12+4}" for i in range(35))
        (Path(self.temp.name)/self.dataset.storage_key).write_text(values,encoding="utf-8")
        with self.client.session_transaction() as session: session["_user_id"]=str(self.user.id); session["_fresh"]=True

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.ctx.pop(); self.temp.cleanup()

    def test_forecast_route_saves_private_model_and_history(self):
        response=self.client.post("/predictive/forecast",data={"dataset_id":self.dataset.id,"date_column":"date","target_column":"sales","horizon":"5"})
        self.assertEqual(response.status_code,200,response.get_data(as_text=True))
        row=db.session.query(AnalysisHistory).filter_by(analysis_type="predictive_forecast").one()
        artifact=load_model(row,self.user.id)
        self.assertEqual(artifact["task"],"forecast")
        self.assertEqual(len(forecast_saved(artifact,3)["forecast"]),3)
        self.assertIn(b"Future forecast",response.get_data())
        self.assertEqual(self.client.get(f"/predictive/models/{row.id}").status_code,200)

    def test_authentication_and_foreign_dataset_access(self):
        anonymous=self.app.test_client()
        self.assertEqual(anonymous.get("/predictive/").status_code,302)
        with self.client.session_transaction() as session: session["_user_id"]=str(self.other.id); session["_fresh"]=True
        from flask import g
        g.pop("_login_user",None)
        self.assertEqual(self.client.get(f"/predictive/forecast?dataset_id={self.dataset.id}").status_code,404)

    def test_model_artifact_cannot_be_loaded_by_another_user(self):
        now=pd.date_range("2026-01-01",periods=12)
        result=forecast_sales(pd.DataFrame({"date":now,"sales":range(12)}),"date","sales",2)
        row=save_model(self.user.id,self.dataset,"forecast",{"date_column":"date","target_column":"sales"},result)
        with self.assertRaises(FileNotFoundError): load_model(row,self.other.id)
        with self.client.session_transaction() as session: session["_user_id"]=str(self.other.id); session["_fresh"]=True
        from flask import g
        g.pop("_login_user",None)
        self.assertEqual(self.client.get(f"/predictive/models/{row.id}").status_code,404)

    def test_task_pages_and_saved_forecast_application(self):
        for page in ("forecast","churn","segmentation"):
            response=self.client.get(f"/predictive/{page}?dataset_id={self.dataset.id}")
            self.assertEqual(response.status_code,200,response.get_data(as_text=True))
        self.client.post("/predictive/forecast",data={"dataset_id":self.dataset.id,"date_column":"date","target_column":"sales","horizon":"4"})
        row=db.session.query(AnalysisHistory).filter_by(analysis_type="predictive_forecast").one()
        response=self.client.post(f"/predictive/models/{row.id}",data={"horizon":"3"})
        self.assertEqual(response.status_code,200,response.get_data(as_text=True))
        self.assertIn(b"Future forecast",response.get_data())

    def test_churn_and_segmentation_routes_save_and_apply_models(self):
        n=80
        churn_frame=pd.DataFrame({"customer":[f"u{i}" for i in range(n)],"churn":[int(i>=40) for i in range(n)],"spend":[float(i) for i in range(n)],"visits":[float(i%7) for i in range(n)]})
        churn_key="d"*32+".csv"
        churn_ds=Dataset(workspace_id=self.workspace.id,uploaded_by_id=self.user.id,name="Churn data",original_filename="churn.csv",storage_key=churn_key,file_format="csv",row_count=n)
        db.session.add(churn_ds); db.session.commit(); churn_frame.to_csv(Path(self.temp.name)/churn_key,index=False)
        trained=self.client.post("/predictive/churn",data={"dataset_id":churn_ds.id,"customer_column":"customer","target_column":"churn","feature_columns":["spend","visits"],"algorithms":["logistic_regression"],"seed":"21"})
        self.assertEqual(trained.status_code,200,trained.get_data(as_text=True))
        row=db.session.query(AnalysisHistory).filter_by(analysis_type="predictive_churn").one()
        applied=self.client.post(f"/predictive/models/{row.id}",data={"dataset_id":churn_ds.id})
        self.assertEqual(applied.status_code,200,applied.get_data(as_text=True))
        self.assertIn(b"Saved model scoring",applied.get_data())

        records=[]
        for customer in range(24):
            for tx in range(3+(customer%3)):
                records.append({"customer":f"s{customer}","date":pd.Timestamp("2026-06-01")-pd.Timedelta(days=customer%10),"amount":float((customer+1)*(tx+1)),"order":f"{customer}-{tx}"})
        segment_frame=pd.DataFrame(records); segment_key="e"*32+".csv"
        segment_ds=Dataset(workspace_id=self.workspace.id,uploaded_by_id=self.user.id,name="Segment data",original_filename="segments.csv",storage_key=segment_key,file_format="csv",row_count=len(records))
        db.session.add(segment_ds); db.session.commit(); segment_frame.to_csv(Path(self.temp.name)/segment_key,index=False)
        trained=self.client.post("/predictive/segmentation",data={"dataset_id":segment_ds.id,"customer_column":"customer","date_column":"date","monetary_column":"amount","order_column":"order","clusters":"3","seed":"7"})
        self.assertEqual(trained.status_code,200,trained.get_data(as_text=True))
        row=db.session.query(AnalysisHistory).filter_by(analysis_type="predictive_segmentation").one()
        applied=self.client.post(f"/predictive/models/{row.id}",data={"dataset_id":segment_ds.id})
        self.assertEqual(applied.status_code,200,applied.get_data(as_text=True))
        self.assertIn(b"Saved model scoring",applied.get_data())


if __name__=="__main__": unittest.main()
