"""Browser regressions for the responsive dashboard, with isolated applicant data."""
import os
import re
import unittest
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from test_frontend import PROFILE, resume_with_text
from unittest.mock import patch


class DashboardDesignTests(unittest.TestCase):
    def setUp(self):
        # Share the same temporary data directory and local worker fixture as the API tests.
        from test_frontend import DashboardTests
        self.fixture = DashboardTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.server = make_server("127.0.0.1",0,self.fixture.app,threaded=True)
        # Let the SSE request finish its final session check before deleting the test database.
        self.server.daemon_threads = False
        Thread(target=self.server.serve_forever,daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.fixture.run.refresh)
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        origin = f"http://127.0.0.1:{self.server.server_port}"
        context = browser.new_context(permissions=["clipboard-read","clipboard-write"],
                                      viewport={"width":1440,"height":960})
        context.add_cookies([dict(name="job_agent_session",value=self.fixture.client.get_cookie("job_agent_session").value,url=origin)])
        self.page = context.new_page()
        self.errors = []
        self.page.on("pageerror",lambda error:self.errors.append(str(error)))
        self.page.on("console",lambda msg:self.errors.append(msg.text) if msg.type == "error" else None)
        self.page.goto(origin,wait_until="domcontentloaded")
        expect(self.page.locator("#reuse-settings button")).to_be_enabled()
        self.page.evaluate("document.fonts.ready")
        self.assertTrue(self.page.evaluate("""() => ['Inter','Plus Jakarta Sans','JetBrains Mono'].every(
            family => [...document.fonts].some(face => face.family.replaceAll('"','') === family && face.status === 'loaded'))"""))

    def test_long_resume_memory_and_responsive_layout(self):
        page = self.page
        page.locator("#fact-category").select_option("Current location")
        page.locator("#fact-value").fill("Chandigarh")
        page.locator("#fact-save").click()
        expect(page.locator("#fact-indicator")).to_have_text("Confirmed fact")
        page.locator("#screen-question").fill("Where are you currently based?")
        page.locator("#screen-suggest").click()
        card = page.locator("#screen-queue article")
        expect(card.get_by_role("textbox")).to_have_value("Chandigarh")
        card.get_by_role("button",name="Copy answer").click()
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"),"Chandigarh")
        card.get_by_role("button",name="Edit answer").click()
        card.get_by_role("textbox").fill("Chandigarh")
        card.get_by_label("Save to memory").check()
        card.get_by_role("button",name="Save answer").click()
        expect(page.locator("#memory-count")).to_have_text("1")
        record = page.locator("#memory-list details")
        expect(record.get_by_role("textbox")).not_to_be_visible()
        page.locator("#memory-scope").select_option("company")
        expect(page.locator("#memory-list")).to_contain_text("No matching answers")
        page.locator("#memory-scope").select_option("general")
        page.locator("#memory-category").select_option(index=1)
        page.locator("#memory-search").fill("Chandigarh")
        record.locator("summary").click()
        record.get_by_role("textbox").fill("Chandigarh, India")
        record.get_by_role("button",name="Save correction").click()
        expect(record.locator("summary")).to_contain_text("Chandigarh, India")
        shots = os.getenv("DASHBOARD_SCREENSHOT_DIR")
        if shots:
            page.evaluate("window.scrollTo(0,0)")
            page.screenshot(path=str(Path(shots)/"desktop.png"))
        # Stress the same event that real resume analysis emits with unusually long text.
        page.evaluate("""document.dispatchEvent(new CustomEvent('resume-suggestions',{detail:[
            {category:'Education',text:'Qualification'.repeat(80)}]}))""")
        page.locator(".resume-review>summary").click()
        page.locator(".fact-item>summary").click()
        page.locator(".advanced>summary").click()
        record.locator("summary").click()
        for width in (1920,1440,1280,1024,768,390,320):
            page.set_viewport_size(dict(width=width,height=900))
            self.assertEqual(page.evaluate("document.documentElement.scrollWidth"),width, f"Page overflow at {width}px")
            outside = page.locator("main :is(button,input,textarea,select,summary,.excerpt)").evaluate_all(
                """nodes => nodes.filter(n=>n.checkVisibility() && n.getBoundingClientRect().right > innerWidth+1).map(n=>n.tagName)""")
            self.assertEqual(outside,[],f"Controls overflow at {width}px")
            if width == 390 and shots:
                page.evaluate("window.scrollTo(0,0)")
                page.screenshot(path=str(Path(shots)/"mobile.png"))
        page.locator(".fact-item button").click()
        expect(page.locator("#fact-value")).to_be_focused()
        page.locator("#nav-toggle").click()
        page.locator(".sidebar nav a[href='#answer-memory']").click()
        expect(page.locator("#nav-toggle")).to_have_attribute("aria-expanded","false")
        page.once("dialog",lambda dialog:dialog.dismiss())
        record.get_by_role("button",name="Delete").click()
        expect(record).to_be_visible()
        page.once("dialog",lambda dialog:dialog.accept())
        record.get_by_role("button",name="Delete").click()
        expect(page.locator("#memory-count")).to_have_text("0")
        self.assertEqual(self.errors,[])

    def test_profile_resume_job_controls_and_tools(self):
        page=self.page
        for key in ("first_name","last_name","email","phone"):
            page.locator(f"[name={key}]").fill(PROFILE[key])
        page.locator("[name=role]").fill("Wait for review")
        page.locator("[name=experience_level]").select_option("fresher")
        page.locator("#add-domain").click()
        page.locator(".domain-name").fill("Engineering")
        page.locator(".domain-years").fill("0")
        page.locator("#save-profile").click()
        expect(page.locator("#profile-message")).to_contain_text("saved")
        with page.expect_file_chooser() as chooser:
            page.locator("#choose-resume").click()
        chooser.value.set_files(dict(name="Demo Resume.pdf",mimeType="application/pdf",
                                     buffer=resume_with_text(self.fixture.pdf,"Demo Candidate Python SQL")))
        expect(page.locator("#resume-name")).to_have_text("Demo Resume.pdf")
        page.locator("#analyze-resume").click()
        expect(page.locator("#analysis-status")).to_have_text("Complete")
        page.locator("#linkedin-connect").click()
        expect(page.locator("#linkedin-status")).to_have_text("Connected",timeout=20000)
        page.locator("#applicant-checkbox").check()
        page.locator("#confirm-applicant").click()
        page.locator("#start-agent").click()
        expect(page.locator("#agent-status")).to_have_text("Review required",timeout=20000)
        page.locator("#stop-agent").click()
        expect(page.locator("#agent-status")).to_have_text("Stopped",timeout=20000)
        page.locator("#career-tools summary").click()
        for key,value in (("company","Fixture Company"),("title","Data Analyst"),("description","Python and SQL required.")):
            page.locator("#tool-"+key).fill(value)
        page.locator("#generate-letter").click()
        expect(page.locator("#generated-letter")).to_be_visible()
        page.locator("#regenerate-letter").click()
        page.locator("#review-letter").check()
        page.locator("#copy-letter").click()
        page.locator("#use-letter").click()
        page.locator("#check-compatibility").click()
        expect(page.locator("#compatibility-progress")).to_be_visible()
        page.locator("#reuse-settings [name=semantic]").uncheck()
        page.locator("#reuse-settings button").click()
        expect(page.locator("#reuse-status")).to_contain_text("saved")
        page.locator("#linkedin-switch").click()
        expect(page.locator("#applicant-confirmation")).to_be_visible(timeout=20000)
        page.locator("#linkedin-disconnect").click()
        expect(page.locator("#linkedin-status")).to_have_text("Disconnected",timeout=20000)
        page.locator(".analysis-roles button").first.click()
        page.locator("#add-domain").click()
        page.locator(".remove-domain").last.click()
        page.locator("#save-profile").click()
        expect(page.locator("#profile-message")).to_contain_text("saved")
        with page.expect_file_chooser() as replacement:
            page.locator("#choose-resume").click()
        replacement.value.set_files(dict(name="Demo Resume Revised.pdf",mimeType="application/pdf",
                                         buffer=resume_with_text(self.fixture.pdf,"Demo Candidate Python")))
        expect(page.locator("#resume-name")).to_have_text("Demo Resume Revised.pdf")
        page.locator("#cloud-consent").check()
        expect(page.locator("#provider-details")).to_contain_text("Allowed")
        with patch("llm_engine.generate",return_value={"ok":True}):
            page.locator("#provider-test").click()
            expect(page.locator("#provider-state")).to_have_text("Gemini connection successful.")
            expect(page.locator("#provider-state")).to_have_class(re.compile("verified"))
        page.locator("#cloud-consent").uncheck()
        expect(page.locator("#provider-details")).to_contain_text("Off")
        page.get_by_role("button",name="Sign out").click()
        expect(page.get_by_role("heading",name="Sign in to Job Agent")).to_be_visible()
        self.assertEqual(self.errors,[])

