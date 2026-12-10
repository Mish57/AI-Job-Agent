"""Local integration tests for approved-answer scope, reuse and an authenticated HTML form."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

import answer_memory
import applicant_context as kb
from frontend_server import create_app
from job_context import authorized_job
from llm_engine import Unavailable
from test_frontend import TEST_SECRET, register_client


class ReuseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, replacement in [("llm_engine.ENV_FILE",self.root/".env"),("retrieval_engine.model",lambda:None)]:
            guard = patch(name,replacement)
            guard.start()
            self.addCleanup(guard.stop)
        self.app = create_app(self.root,secret_key=TEST_SECRET)
        self.addCleanup(self.app.extensions["close_workers"])
        self.client,self.headers,self.dashboard = register_client(self.app)

    def question(self, question, **kwargs):
        response = self.client.post("/api/ai/screening/suggest",json={"question":question,**kwargs},headers=self.headers)
        self.assertEqual(response.status_code,200)
        return response.json

    def approve(self, review, answer, **kwargs):
        response = self.client.post("/api/ai/screening/approve",json=dict(
            review_token=review["review_token"],answer=answer,approved=True,save=True,**kwargs),headers=self.headers)
        self.assertEqual(response.status_code,200,response.json)

    def facts(self, facts, consent=False):
        revision = self.client.get("/api/knowledge-base").json["revision"]
        self.assertEqual(self.client.put("/api/knowledge-base",headers=self.headers,
                         json=dict(facts=facts,consent=consent,revision=revision)).status_code,200)

    def test_global_aliases_conflict_facts_and_freshness(self):
        with patch("llm_engine.generate",side_effect=AssertionError("Unexpected cloud call")):
            self.approve(self.question("What is your current location?", context="First",job_id="1"),"Chandigarh",scope="general")
            self.assertEqual(self.question(" WHAT is your CURRENT location?   ",context="Second")["source"],"Exact memory match")
            for question in ("Where are you currently based?", "Which city do you currently live in?",
                             "What is your present location?", "Where do you currently reside?"):
                r=self.question(question, context="Second",job_id="2",answer_type="short_text")
                self.assertEqual((r["source"],r["suggested_answer"],r["auto_fill"]),("Semantic memory match","Chandigarh",True))
            self.assertIsNone(self.question("Where would you prefer to work?")["suggested_answer"])
            self.approve(self.question("Where are you currently based?"),"Delhi",scope="general")
            self.assertIn("conflict",self.question("What is your current location?")["reason"])
            self.facts({"Current location":"Mumbai","Preferred locations":"Delhi"})
            self.assertEqual(self.question("Where do you currently reside?")["suggested_answer"],"Mumbai")
            self.assertEqual(self.question("Where would you prefer to work?")["suggested_answer"],"Delhi")
            self.approve(self.question("What is your notice period?"),"30 days",scope="general")
            with kb.database(self.dashboard.settings.directory) as db:
                db.execute("UPDATE answers SET updated=?",(time.time_ns()-91*86400*10**9,))
            self.assertIsNone(self.question("Notice period")["suggested_answer"])

    def test_scope_polarity_formats_settings_and_isolation(self):
        q="Are you comfortable working independently?"
        self.approve(self.question(q,context="A",job_id="1"),"Yes",scope="company")
        self.assertEqual(self.question(q,context="A",job_id="2")["suggested_answer"],"Yes")
        self.assertIsNone(self.question(q,context="B",job_id="1")["suggested_answer"])
        self.assertIsNone(self.question(q.replace("comfortable","uncomfortable"),context="A")["suggested_answer"])
        self.assertIsNone(self.question(q,context="A",options=["Always","Sometimes"])["suggested_answer"])
        self.approve(self.question("Can you start Monday?",context="A",job_id="1"),"No",scope="job")
        self.assertIsNone(self.question("Can you start Monday?",context="A",job_id="2")["suggested_answer"])
        self.assertIsNone(self.question("Can you start Monday?",context="B",job_id="1")["suggested_answer"])
        other,h,_=register_client(self.app,"Other User","other@example.invalid")
        self.assertIsNone(other.post("/api/ai/screening/suggest",json=dict(question=q,context="A"),headers=h).json["suggested_answer"])
        rules=self.client.get("/api/ai/reuse-settings").json
        self.client.put("/api/ai/reuse-settings",headers=self.headers,json={**rules,"automatic":False,"memory":False})
        self.assertTrue(self.question(q,automatic=True)["skipped"])
        self.assertIsNone(self.question(q,context="A")["suggested_answer"])
        self.assertTrue(other.get("/api/ai/reuse-settings").json["automatic"])

    def test_fallback_equivalence_and_failure(self):
        self.facts({},consent=True)
        self.approve(self.question("Can you deliver talks at conferences?"),"Yes",scope="general")
        target="Can you give presentations at conferences?"
        with patch("llm_engine.generate",side_effect=[{"equivalent":[0]},{"supported":True}]) as cloud:
            self.assertEqual(self.question(target)["source"],"Semantic memory match")
            self.assertEqual(cloud.call_count,2)
        for response in (Unavailable("timeout"), {"equivalent":[]}, {"equivalent":[123]}):
            with patch("llm_engine.generate",side_effect=response if isinstance(response,Exception) else None,
                       return_value=response):
                self.assertIsNone(self.question(target)["suggested_answer"])
        self.assertIsNone(self.question("Have you never delivered talks at conferences?")["suggested_answer"])

    def test_explicit_promotion_migration_and_worker_context(self):
        self.approve(self.question("Where are you currently based?"),"Chandigarh",scope="general",confirm_fact=True)
        self.assertEqual(self.question("What is your present location?")["source"],"Verified applicant fact")
        migration_dir=self.root/"migration"
        migration_dir.mkdir()
        with kb.database(migration_dir) as db:
            db.execute("""CREATE TABLE answers(id,user_id,question,normalized,answer,category,answer_type,
                       context,evidence,embedding,created,updated,fingerprint)""")
            db.execute("INSERT INTO answers VALUES('id','u','Question','question','A','Other','short_text','Job 1','[]',NULL,1,2,'s')")
            answer_memory.migrate(db)
            answer_memory.migrate(db)
            row=answer_memory.rows(db,"u")[0]
            self.assertEqual((row["id"],row["scope"],row["answer"],row["options"]),("id","legacy_job","A","[]"))
        with patch.dict(os.environ,LINKEDIN_AGENT_AUTHORIZED_JOB_DIR=str(self.root)):
            (self.root/"123.json").write_text(json.dumps(dict(id="123",url="https://www.linkedin.com/jobs/view/123/",
                company="Demo",screening_questions=[{"question":"Where are you currently based?"}])))
            questions=authorized_job("123")["screening_questions"]
        run=self.dashboard.runs
        with run.changed:
            run.mode="agent"
            run._event(dict(kind="attempt_started",attempt_id="abc"))
            run._event(dict(kind="screening_review",attempt_id="different",questions=questions))
            self.assertNotIn("screening_questions",run.current_job)
            run._event(dict(kind="screening_review",attempt_id="abc",questions=questions))
            self.assertEqual(run.current_job["screening_questions"],questions)
        self.assertEqual(self.question(questions[0]["question"],attempt_id="abc")["suggested_answer"],"Chandigarh")
        standalone=self.question("Current location",integration="first_party_form",context="Other",job_id="ABC")
        self.assertEqual(json.loads(standalone["job_context"]),["ABC","other"])
        self.assertEqual(self.client.post("/api/ai/screening/suggest",headers=self.headers,
                         json=dict(question="Current location",attempt_id="old")).status_code,409)

    def test_preferences_units_and_explicit_scope_promotion(self):
        self.approve(self.question("What is your current location?",context="First",job_id="23"),"Chandigarh",scope="job")
        record=self.client.get("/api/answer-memory").json["answers"][0]
        self.assertIsNone(self.question("Where do you currently live?",context="Second")["suggested_answer"])
        edit=self.client.put("/api/answer-memory/"+record["id"],headers=self.headers,json=dict(
            updated=record["updated"],answer="Chandigarh",make_general=True))
        self.assertEqual(edit.status_code,200)
        self.assertEqual(self.question("Where do you currently reside?",context="Second")["source"],"Semantic memory match")
        rules=self.client.get("/api/ai/reuse-settings").json
        self.client.put("/api/ai/reuse-settings",headers=self.headers,json={**rules,"semantic":False,"ask_only_unknown":False})
        self.assertIsNone(self.question("Where do you currently reside?")["suggested_answer"])
        self.assertFalse(self.question("What is your current location?")["auto_fill"])
        self.facts({},consent=True)
        self.approve(self.question("Expected salary in USD per month?",answer_type="number"),"4200")
        self.client.put("/api/ai/reuse-settings",headers=self.headers,json=rules)
        with patch("llm_engine.generate",side_effect=AssertionError("Unit mismatch sent to Gemini")):
            self.assertIsNone(self.question("Expected salary in INR per year?",answer_type="number")["suggested_answer"])

    def test_opposite_approved_question_requires_grounded_review(self):
        self.facts({},consent=True)
        self.approve(self.question("Are you comfortable working independently?"),"Yes")
        with patch("llm_engine.generate",side_effect=[{"answer":"No","citations":[0]},{"supported":True}]):
            opposite=self.question("Are you uncomfortable working independently?")
        self.assertEqual((opposite["suggested_answer"],opposite["source"],opposite["auto_fill"]),("No","Gemini suggestion",False))
        self.assertTrue(opposite["evidence"])
        self.approve(opposite,"Yes")
        self.assertIn("Conflicting",self.question("Are you comfortable working independently?")["reason"])

    def test_local_multistep_html_auto_fill_clarify_and_reuse(self):
        self.approve(self.question("What is your current location?"),"Chandigarh",scope="general")
        server=make_server("127.0.0.1",0,self.app,threaded=True)
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base=f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as playwright:
            browser=playwright.chromium.launch()
            ctx=browser.new_context()
            session=self.client.get_cookie("job_agent_session")
            ctx.add_cookies([dict(name=session.key,value=session.value,url=base)])
            page=ctx.new_page()
            page.goto(base,wait_until="domcontentloaded")
            expect(page.locator('#reuse-settings button')).to_be_enabled()
            page.locator("#local-demo summary").click()
            page.locator("#demo-start").click()
            expect(page.locator("#demo-status")).to_have_text("Clarification required")
            self.assertEqual(page.locator("#demo-form fieldset input").input_value(),"Chandigarh")
            card=page.locator("#demo-question")
            card.get_by_role("textbox").fill("Yes")
            card.get_by_label("Save to memory").check()
            card.get_by_role("button",name="Approve answer").click()
            expect(page.locator("#demo-form fieldset select")).to_have_value("Yes")
            page.locator("#demo-form button[type=submit]").click()
            expect(page.locator("#demo-review")).to_contain_text("Chandigarh")
            page.locator("#demo-review button").click()
            page.locator("#demo-start").click()
            expect(page.locator("#demo-review")).to_contain_text("Exact memory match")
            expect(page.locator("#demo-review")).to_contain_text("Semantic memory match")
            expect(page.locator("#demo-review button")).to_be_visible()
            ctx.close()
            browser.close()

