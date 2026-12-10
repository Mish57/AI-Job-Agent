"""Local-only assistant regression tests. Provider and encoder responses are synthetic."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from analyzer import ResumeAnalyzer
from compatibility import assess
from cover_letter import CoverLetterGenerator
from frontend_server import create_app
from llm_engine import Unavailable
from question_analyzer import classify, suggest, valid_answer
from retrieval_engine import retrieve
from test_frontend import TEST_SECRET, register_client


class AssistantTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.env_file = Path(temp.name) / ".env"
        self.addCleanup(patch.stopall)
        patch("llm_engine.ENV_FILE",self.env_file).start()
        self.app = create_app(Path(temp.name), secret_key=TEST_SECRET)
        self.client, self.headers, self.dashboard = register_client(self.app)
        self.addCleanup(self.app.extensions["close_workers"])
        patch("retrieval_engine.model",return_value=None).start()

    def post(self, path, **data):
        return self.client.post(path,json=data,headers=self.headers)

    def test_memory_roundtrip_scope_and_isolation(self):
        path = "/api/ai/screening/suggest"
        approve = "/api/ai/screening/approve"
        q = {"question":"Would you move to Bengaluru?", "context":"India"}
        first = self.post(path,**q).json
        self.assertIsNone(first["suggested_answer"])
        self.assertEqual(self.app.test_client().post(path,json=q).status_code,401)
        self.assertEqual(self.client.post(path,json=q).status_code,403)
        ticket = {"review_token":first["review_token"],"answer":"Yes","save":True,"approved":True}
        other,headers,_ = register_client(self.app,"Test Person","other@example.invalid")
        self.assertEqual(other.post(approve,json=ticket,headers=headers).status_code,409)
        self.assertEqual(self.post(approve,**ticket).status_code,200)
        self.assertEqual(self.post(approve,**ticket).status_code,409)
        self.assertFalse(other.get("/api/answer-memory").json["answers"])
        self.assertEqual(self.post(path,**q).json["suggested_answer"],"Yes")
        self.assertIsNone(self.post(path,question="Would you move outside India?",context="India").json["suggested_answer"])
        self.assertIsNone(self.post(path,**{**q,"context":"Other company"}).json["suggested_answer"])
        m = self.client.get("/api/answer-memory").json["answers"][0]
        url = "/api/answer-memory/"+m["id"]
        self.assertEqual(self.client.put(url,json={"updated":m["updated"],"answer":"No"},headers=self.headers).status_code,200)
        self.assertEqual(self.client.delete(url,json={"updated":m["updated"]},headers=self.headers).status_code,409)
        self.assertEqual(self.post(path,**q).json["suggested_answer"],"No")
        m = self.client.get("/api/answer-memory").json["answers"][0]
        self.assertEqual(self.client.delete(url,json={"updated":m["updated"]},headers=self.headers).status_code,200)
        self.assertEqual(self.client.get("/api/answer-memory").json["answers"],[])

    def test_fact_revision_invalidates_pending_reviews(self):
        draft = self.post("/api/ai/screening/suggest",question="Expected salary").json
        settings = {"facts":{"Expected salary":"INR 900000 per year"},"consent":False,"revision":0}
        self.assertEqual(self.client.put("/api/knowledge-base",json=settings,headers=self.headers).status_code,200)
        self.assertEqual(self.client.put("/api/knowledge-base",json=settings,headers=self.headers).status_code,409)
        self.assertEqual(self.post("/api/ai/screening/approve",review_token=draft["review_token"],
                                   approved=True,answer="Unknown").status_code,409)
        with patch("llm_engine.generate",side_effect=AssertionError()):
            self.assertEqual(self.post("/api/ai/screening/suggest",question="Expected salary").json["suggested_answer"],settings["facts"]["Expected salary"])

    def test_answers_formats_and_evidence(self):
        q = classify({"question":"Are you uncomfortable presenting findings?"})
        state = {"facts":{"Communication":"I am comfortable presenting findings."},"consent":True}
        for outputs,expected in (([{"answer":"No","citations":[0]}, {"supported":True}], "No"),
                                 ([{"answer":"No","citations":[8]}], None),
                                 ([{"answer":"Yes","citations":[0]},{"supported":False}],None),
                                 ([{"answer":"Maybe","citations":[0]}],None)):
            with patch("llm_engine.generate",side_effect=outputs):
                self.assertEqual(suggest(q,{},state,[],"rev",[])["suggested_answer"],expected)
        with patch("llm_engine.generate",side_effect=Unavailable()):
            self.assertIsNone(suggest(q,{},state,[],"rev",[])["suggested_answer"])
        multi = classify({"question":"Tools used?", "options":["Python","SQL"],"answer_type":"multiple_choice"})
        self.assertTrue(valid_answer(multi,"Python\nSQL"))
        self.assertFalse(valid_answer(multi,"Java"))
        years = classify({"question":"How many years of work experience do you have with Python?"})
        profile = {"experience_level":"experienced","domains":[{"domain":"Python","years":"0"}]}
        self.assertEqual(suggest(years,profile,state,[],"rev",[])["suggested_answer"],"0")
        self.assertIsNone(suggest(years,{},{"facts":{},"consent":False},[],"rev",[])["suggested_answer"])

    def test_resume_and_letter_validation(self):
        analyzer = ResumeAnalyzer("unused")
        with patch.object(analyzer,"extract_text",return_value="Demo Python internship"), patch.dict(os.environ,AI_ENABLED="true"):
            with patch("llm_engine.generate",return_value={"facts":[{"category":"Internships","text":"Python internship"},
                                                                    {"category":"Education","text":"PhD"}]}):
                self.assertEqual(analyzer.extract_suggestions(True,{"top_skills":["python"]}),[{"category":"Internships","text":"Python internship"}])
        generator = CoverLetterGenerator("Demo Candidate",["python"])
        with patch("llm_engine.generate",side_effect=[{"body":"I have ten years of experience."},{"supported":False}]):
            self.assertIsNone(generator.grounded_draft("Company","Role","Python",["Python"],True))
        with patch("llm_engine.generate",side_effect=[{"body":"I am applying for the posted role."},{"supported":True}]):
            self.assertIn("Demo Candidate",generator.grounded_draft("Company","Role","Python",["Python"],True))

    def test_retrieval_and_compatibility(self):
        records = [{"source":"Skill","text":"Python"},{"source":"Mobility","text":"Available to relocate"}]
        with patch("retrieval_engine.embeddings",side_effect=[[[0,1]],[[1,0],[0,1]]]):
            self.assertEqual(retrieve("moving",records),[records[1]])
        result = assess("Python required. SQL preferred.",["python"],{}, {})
        self.assertEqual(result["score"],67)
        self.assertEqual([r["criterion"] for r in result["criteria"] if not r["supported"]],["sql"])
        self.assertIsNone(assess("Welcome!",[],{}, {})["score"])

    def test_dashboard_and_disabled_provider(self):
        self.assertTrue(Path(__file__).with_name(".env.example").read_text().split("GEMINI_API_KEY=",1)[1].startswith("\n"))
        from llm_engine import generate
        with patch.dict(os.environ,AI_ENABLED="false"):
            with self.assertRaises(Unavailable):
                generate(True,"test",{})
            self.assertEqual(self.post("/api/ai/test-connection").status_code,503)
        for label in ("AI Screening Assistant","Applicant Knowledge Base","Answer Memory","AI Settings"):
            self.assertIn(label,self.client.get("/").get_data(as_text=True))

    def test_gemini_sdk_retries_json_and_privacy(self):
        from google import genai
        from llm_engine import generate
        class RateLimited(Exception):
            code = 429
        with patch.dict(os.environ, AI_ENABLED="true", LLM_PROVIDER="gemini", GEMINI_API_KEY="synthetic-test-key",
                        LLM_MAX_RETRIES="1"), patch.object(genai,"Client") as client, patch("llm_engine.time.sleep"):
            api = client.return_value.__enter__.return_value.models.generate_content
            api.side_effect = [RateLimited(), SimpleNamespace(text='{"ok":true}')]
            self.assertEqual(generate(True,"Return JSON",{}),{"ok":True})
            self.assertEqual(api.call_count,2)
            self.assertEqual(client.call_args.kwargs["http_options"].retry_options.attempts,1)
            api.side_effect = None
            api.return_value = SimpleNamespace(text="[1]")
            with self.assertRaises(Unavailable):
                generate(True,"Return JSON",{})
            before = api.call_count
            with self.assertRaises(Unavailable):
                generate(False,"Return JSON",{})
            self.assertEqual(api.call_count,before)
            api.side_effect = RuntimeError("synthetic-test-key")
            with self.assertRaises(Unavailable) as error:
                generate(True,"Return JSON",{})
            self.assertNotIn("synthetic-test-key",str(error.exception))

    def test_live_file_refresh_overrides_stale_environment(self):
        with patch.dict(os.environ, AI_ENABLED="false", LLM_PROVIDER="old", GEMINI_API_KEY="old"):
            for flag in ("true","1","Yes"," ON "):
                self.env_file.write_text(f"AI_ENABLED={flag}\nLLM_PROVIDER=gemini\nGEMINI_API_KEY=\n",encoding="utf-8-sig")
                result = self.client.get("/api/ai/status").json
                self.assertIs(result["enabled"],True)
                self.assertEqual(result["provider"],"gemini")
                self.assertFalse(result["key_configured"])
            self.env_file.write_text("AI_ENABLED=off\n",encoding="utf-8")
            self.assertFalse(self.client.get("/api/ai/status").json["enabled"])

    def test_consent_and_embedding_failure_are_independent(self):
        self.env_file.write_text("AI_ENABLED=yes\nGEMINI_API_KEY=dummy\n",encoding="utf-8")
        with patch("ai_routes.model",side_effect=RuntimeError()), patch("llm_engine.Gemini.generate",return_value={"ok":True}) as api:
            self.assertEqual(self.client.get("/api/ai/status").json["retrieval"],"Local keyword fallback")
            self.assertEqual(self.post("/api/ai/test-connection").json["category"],"consent_required")
            api.assert_not_called()
            self.client.put("/api/knowledge-base",json=dict(revision=0,facts={},consent=True),headers=self.headers)
            self.assertEqual(self.post("/api/ai/test-connection").status_code,200)
            api.assert_called_once()
            api.return_value={"ok":"true"}
            self.assertEqual(self.post("/api/ai/test-connection").json["category"],"invalid_response")

    def test_provider_error_categories_and_redaction(self):
        import llm_engine
        for code, details, category in [(400,"API_KEY_INVALID","invalid_key"),(403,"permission","access_denied"),
                (404,"","model_unavailable"),(429,"requestsPerDay","quota_exceeded"),(429,"minute","rate_limited")]:
            error = RuntimeError("private diagnostic payload")
            error.code, error.details = code, details
            self.assertEqual(llm_engine.failure_category(error),category)
        for error, category in [(TimeoutError(),"timeout"),(ImportError(),"sdk_incompatible"),(Exception(),"internal_error")]:
            self.assertEqual(llm_engine.failure_category(error),category)
        for contents, category in [("AI_ENABLED=off","disabled"),("AI_ENABLED=yes\nLLM_PROVIDER=other","unsupported_provider"),
                                   ("AI_ENABLED=on\nGEMINI_API_KEY=","missing_key")]:
            self.env_file.write_text(contents,encoding="utf-8")
            with self.assertRaises(llm_engine.Unavailable) as caught:
                llm_engine.generate(True,"test",{})
            self.assertEqual(caught.exception.category,category)


