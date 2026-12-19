"""Grounded assistant analysis, conversation persistence, and access tests."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app import create_app
from app.assistant.engine import (AssistantAnalysisError, answer_question,
                                  dataset_context, provider_status)
from app.models import ActivityLog, AnalysisHistory, Dataset, Report, User, Workspace
from config import Config
from database import db


def sample_frame():
    rows=[]
    for i,date in enumerate(pd.date_range("2025-01-01",periods=24,freq="15D")):
        rows.append({"Order Date":date,"Revenue":float(10+i),"Profit":float(2+i/2),"Product":"Alpha" if i%2 else "Beta","Region":"West" if i%3 else "East","Customer":f"C{i%8}","Age":20+i})
    rows[0]["Revenue"]=None
    return pd.DataFrame(rows)


class AssistantEngineTests(unittest.TestCase):
    def setUp(self): self.frame=sample_frame()

    def test_context_has_schema_and_statistics_without_row_samples(self):
        context=dataset_context(self.frame,"Orders")
        self.assertEqual(context["rows"],24)
        self.assertEqual(context["dataset"],"Orders")
        self.assertIn("numeric_summary",context)
        self.assertNotIn("records",context)
        self.assertIn("Order Date",[item["name"] for item in context["columns"]])

    def test_total_ranking_missing_and_summary_use_dataset_values(self):
        revenue=answer_question(self.frame,"Orders","What is the total revenue?")
        expected=float(self.frame["Revenue"].sum())
        self.assertIn(f"{expected:,.2f}",revenue["answer"])
        ranked=answer_question(self.frame,"Orders","Which products have the highest sales?")
        self.assertEqual(ranked["intent"],"ranking")
        self.assertIn("Alpha",ranked["answer"])
        missing=answer_question(self.frame,"Orders","Are there missing values?")
        self.assertIn("1 missing cells",missing["answer"])
        summary=answer_question(self.frame,"Orders","Summarize the important findings in this dataset")
        self.assertFalse(summary["clarification"])
        self.assertIn("24 rows",summary["answer"])

    def test_trend_grouping_and_plotly_chart_data(self):
        result=answer_question(self.frame,"Orders","Show monthly sales trends")
        self.assertEqual(result["intent"],"trend")
        chart=json.loads(result["chart"])
        self.assertIn("data",chart); self.assertIn("layout",chart)
        scatter=answer_question(self.frame,"Orders","Show a scatter plot relationship between Revenue and Age")
        self.assertEqual(scatter["intent"],"relationship")
        self.assertEqual(json.loads(scatter["chart"])["data"][0]["type"],"scatter")

    def test_follow_up_retains_intent_and_applies_exact_filter(self):
        first=answer_question(self.frame,"Orders","Which product has the highest sales?")
        follow=answer_question(self.frame,"Orders","And by region?",first["context"])
        self.assertEqual(follow["intent"],"ranking")
        self.assertIn("region",follow["answer"])
        filtered=answer_question(self.frame,"Orders","Which product has highest sales in West?")
        self.assertIn("Applied exact filter Region = West",filtered["answer"])
        threshold=answer_question(self.frame,"Orders","Show monthly sales trends where Revenue > 25")
        self.assertIn("Applied numeric filter Revenue > 25",threshold["answer"])

    def test_grouped_comparison_and_column_comparison(self):
        grouped=answer_question(self.frame,"Orders","Show total sales by region")
        self.assertEqual(grouped["intent"],"group_comparison")
        self.assertIsNotNone(grouped["chart"])
        numeric=answer_question(self.frame,"Orders","Compare Revenue and Profit")
        self.assertEqual(numeric["intent"],"column_comparison")
        self.assertIn("Revenue sum",numeric["answer"])

    def test_invalid_ambiguous_and_unsafe_questions(self):
        question=answer_question(self.frame,"Orders","What is the average of MissingColumn?")
        self.assertTrue(question["clarification"])
        sql=answer_question(self.frame,"Orders","DROP TABLE users")
        self.assertIn("don't execute SQL",sql["answer"])
        with self.assertRaises(AssistantAnalysisError): answer_question(self.frame,"Orders","x"*1001)
        empty=answer_question(pd.DataFrame(),"Empty","Summarize this")
        self.assertTrue(empty["clarification"])

    def test_missing_provider_uses_local_fallback_and_does_not_return_secrets(self):
        state=provider_status(env={"LLM_PROVIDER":"openai","OPENAI_API_KEY":"do-not-show"})
        self.assertTrue(state["available"])
        self.assertNotIn("do-not-show",json.dumps(state))
        self.assertIn("Local Analytical Fallback",provider_status(env={})["message"])


class AssistantRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        cfg=type("AssistantConfig",(Config,),{"DATASET_UPLOAD_FOLDER":self.temp.name,"TESTING":True,"WTF_CSRF_ENABLED":False,"SQLALCHEMY_DATABASE_URI":"sqlite://","SQLALCHEMY_ENGINE_OPTIONS":{}})
        self.app=create_app(cfg); self.client=self.app.test_client(); self.ctx=self.app.app_context(); self.ctx.push()
        db.metadata.create_all(bind=db.engine,tables=[User.__table__,Workspace.__table__,Dataset.__table__,AnalysisHistory.__table__,Report.__table__,ActivityLog.__table__])
        self.owner=User(email="assistant@example.com",username="assistant"); self.owner.set_password("test-password")
        self.other=User(email="assistant-other@example.com",username="assistant-other"); self.other.set_password("test-password")
        db.session.add_all([self.owner,self.other]); db.session.flush()
        self.workspace=Workspace(owner_id=self.owner.id,name="Retail",slug="retail"); db.session.add(self.workspace); db.session.flush()
        self.dataset=Dataset(workspace_id=self.workspace.id,uploaded_by_id=self.owner.id,name="Orders",original_filename="orders.csv",storage_key="f"*32+".csv",file_format="csv",row_count=24)
        db.session.add(self.dataset); db.session.commit()
        sample_frame().to_csv(Path(self.temp.name)/self.dataset.storage_key,index=False)
        with self.client.session_transaction() as session: session["_user_id"]=str(self.owner.id); session["_fresh"]=True

    def tearDown(self):
        db.session.remove(); db.drop_all(); self.ctx.pop(); self.temp.cleanup()

    def test_new_conversation_question_history_save_and_clear(self):
        response=self.client.post("/assistant/new",data={"workspace_id":self.workspace.id,"dataset_id":self.dataset.id})
        self.assertEqual(response.status_code,302)
        row=db.session.query(AnalysisHistory).filter_by(analysis_type="ai_data_analyst").one()
        response=self.client.post(f"/assistant/{row.id}/ask",data={"question":"What is the total revenue?"})
        self.assertEqual(response.status_code,302)
        row=db.session.get(AnalysisHistory,row.id)
        self.assertIn("Calculated fact",row.results_json["messages"][1]["content"])
        self.assertEqual(self.client.get(f"/assistant/?conversation_id={row.id}").status_code,200)
        self.assertEqual(self.client.get("/assistant/history").status_code,200)
        self.client.post(f"/assistant/{row.id}/save")
        row=db.session.get(AnalysisHistory,row.id); self.assertTrue(row.parameters_json["saved"])
        self.client.post(f"/assistant/{row.id}/clear")
        row=db.session.get(AnalysisHistory,row.id); self.assertEqual(row.results_json["messages"],[])

    def test_chart_is_rendered_and_unauthorized_conversation_is_hidden(self):
        self.client.post("/assistant/new",data={"workspace_id":self.workspace.id,"dataset_id":self.dataset.id})
        row=db.session.query(AnalysisHistory).filter_by(analysis_type="ai_data_analyst").one()
        self.client.post(f"/assistant/{row.id}/ask",data={"question":"Show monthly sales trends"})
        page=self.client.get(f"/assistant/?conversation_id={row.id}")
        self.assertEqual(page.status_code,200)
        self.assertIn(b"Plotly.newPlot",page.data)
        other=self.app.test_client()
        with other.session_transaction() as session: session["_user_id"]=str(self.other.id); session["_fresh"]=True
        from flask import g
        g.pop("_login_user",None)
        self.assertEqual(other.get(f"/assistant/?conversation_id={row.id}").status_code,404)

    def test_authentication_and_dataset_ownership(self):
        anonymous=self.app.test_client()
        self.assertEqual(anonymous.get("/assistant/").status_code,302)
        from flask import g
        g.pop("_login_user",None)
        with patch.dict(os.environ, {"LLM_PROVIDER":"openai", "LLM_API_KEY":"test-key"}):
            with patch("app.assistant.services.explain_result") as external_call:
                foreign=self.client.post("/assistant/new",data={"workspace_id":self.workspace.id,"dataset_id":999999})
                external_call.assert_not_called()
        self.assertEqual(foreign.status_code,404)

    def test_configured_provider_adds_explanation_to_verified_route_answer(self):
        self.client.post("/assistant/new",data={"workspace_id":self.workspace.id,"dataset_id":self.dataset.id})
        row=db.session.query(AnalysisHistory).filter_by(analysis_type="ai_data_analyst").one()
        with patch.dict(os.environ, {"LLM_PROVIDER":"openai", "LLM_API_KEY":"mock-only-key"}):
            with patch("app.assistant.services.explain_result", return_value="The total adds valid revenue entries.") as external_call:
                response=self.client.post(f"/assistant/{row.id}/ask",data={"question":"What is the total revenue?"})
        self.assertEqual(response.status_code,302)
        external_call.assert_called_once()
        row=db.session.get(AnalysisHistory,row.id)
        answer=row.results_json["messages"][-1]
        self.assertEqual(answer["mode"],"llm")
        self.assertEqual(answer["explanation"],"The total adds valid revenue entries.")
        page=self.client.get(f"/assistant/?conversation_id={row.id}")
        self.assertIn(b"LLM-assisted explanation",page.data)


if __name__=="__main__": unittest.main()
