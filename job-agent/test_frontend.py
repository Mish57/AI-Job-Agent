"""Local dashboard tests with a mock backend in a real worker process."""
import io
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PyPDF2 import PdfReader, PdfWriter
from PyPDF2.generic import DecodedStreamObject, NameObject
from playwright.sync_api import sync_playwright

import frontend_runner
from frontend_server import DEFAULT_PROFILE, MAX_RESUME_BYTES, create_app
from test_backend import FIXTURE, write_demo_resume
from user_storage import BrowserBusy, browser_lease

PROFILE = {
    **DEFAULT_PROFILE,
    "first_name": "Demo", "last_name": "Candidate",
    "email": "demo@example.invalid", "phone": "0000000000",
    "experience_level": "fresher", "domains": [{"domain": "Engineering", "years": "0"}],
}
TEST_SECRET = "mock-dashboard-secret-for-isolated-tests"
PASSWORD = "a separate test password"
JOB_DETAILS = {"company": "Fixture Company", "title": "Data Analyst", "description": "Python and SQL required."}
CONTEXT_JOBS = {
    "101": ("Acme Labs", "Backend Engineer", "Bengaluru", "Python and SQL required."),
    "202": ("Beacon Studio", "Frontend Engineer", "Pune", "React required."),
    "303": ("Unlisted Employer", "Software Engineer", "Chennai", "Python required."),
    "404": ("Cedar Research", "Data Engineer", "Delhi", "SQL required."),
}


def resume_with_text(source, text):
    reader = PdfReader(io.BytesIO(source))
    page = reader.pages[0]
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 24 240 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = stream
    result = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(page)
    writer.write(result)
    return result.getvalue()


def form_csrf(response):
    return re.search(r'name="csrf_token" value="([^"]+)"', response.get_data(as_text=True))[1]


def register_client(app, full_name="Demo Candidate", email="demo@example.invalid"):
    client = app.test_client()
    token = form_csrf(client.get("/register"))
    response = client.post("/register", data={
        "full_name": full_name, "email": email, "password": PASSWORD, "csrf_token": token,
    })
    assert response.status_code == 303, response.get_data(as_text=True)
    with client.session_transaction() as cookie:
        login = cookie["login"]
    user = app.extensions["dashboard_auth"].user(login)
    client.get("/")
    with client.session_transaction() as cookie:
        headers = {"X-Dashboard-Request": "1", "X-CSRF-Token": cookie["csrf"]}
    return client, headers, app.extensions["user_dashboard"](user["id"])


class MockAnalyzer:
    def __init__(self, _resume_path):
        pass

    def analyze(self):
        return {"top_skills": ["python"]}


class MockSearcher:
    def search_jobs(self, role, location):
        print(f"Mock search: {role} in {location}")
        outcomes = ["waiting"] if role == "Wait for review" else ["submitted", "failed", "declined", "skipped"]
        return [{"title": outcome, "url": outcome} for outcome in outcomes]


class MockApplier(frontend_runner.DashboardApplier):
    def apply_to_job(self, job_url, resume_path, user_data=None):
        assert Path(resume_path).name in {"Demo Resume.pdf", "Alex Resume.pdf"}
        assert user_data["experience_profile"] == {"fresher": True, "total_years": "0", "domain_years": {"Engineering": "0"}}
        print(f"✅ Resume confirmed in the application: {Path(resume_path).name}")
        print(f"Fixture applicant: {user_data['first_name']}")
        if user_data["cover_letter"]:
            print(f"Fixture cover letter: {user_data['cover_letter']}")
        print("Experience question detected: Years of work experience with Engineering")
        if job_url in {"submitted", "declined", "waiting"}:
            print("📊 Status: REVIEW REQUIRED (Mock review in Chromium)", flush=True)
        if job_url == "waiting":
            time.sleep(30)  # Model a synchronous browser call blocked on manual review.
        if job_url == "submitted":
            print("📊 Status: APPLIED ✅ (confirmed after manual submission)")
        if job_url == "failed":
            print("📊 Status: FAILED (Mock navigation error)")
        if job_url == "skipped":
            print("📊 Status: SKIPPED (No valid Easy Apply button)")
        return job_url == "submitted"


class ShortPause(Event):
    def wait(self, _timeout=None):
        return super().wait(0.15)


class ContextSearcher:
    def search_jobs(self, role, location):
        return [{"title": role, "url": mock_job_url(job_id)} for job_id in CONTEXT_JOBS]


def mock_job_url(job_id):
    if job_id == "101":
        return "https://www.linkedin.com/jobs/search/?keywords=Engineer&currentJobId=101"
    return f"https://www.linkedin.com/jobs/view/{job_id}/"


class ContextApplier(frontend_runner.DashboardApplier):
    def start_session(self):
        if self.browser_context:
            return
        self.playwright = sync_playwright().start()
        self.browser_context = self.playwright.chromium.launch_persistent_context(self.session_dir, headless=True)
        self.browser_context.route("**/*", self.route_fixture)
        self.page = self.browser_context.pages[0]
        self.page.expose_binding("__fixtureReview", self.fixture_review)

    def route_fixture(self, route):
        job_id = next((key for key in CONTEXT_JOBS if route.request.url == mock_job_url(key)), None)
        if not job_id:
            route.abort()
            return
        company = CONTEXT_JOBS[job_id][0]
        html = FIXTURE.replace('id="modal"', f'id="modal" data-job-id="{job_id}" aria-label="Apply to {company}"')
        html = html.replace('id="one">', 'id="one"><label for="experience">How many years of work experience do you have with Engineering? *</label><input id="experience" type="number">')
        if job_id == "404":
            html = html.replace("<label>Cover letter<textarea></textarea></label>", "")
        elif job_id == "101":
            html = html.replace(
                "<label>Cover letter<textarea></textarea></label>",
                '<label>Additional information<input id="manual-answer"></label>'
                '<label id="delayed-letter" hidden>Cover letter<textarea></textarea></label>',
            )
        html = html.replace("</script>", "setInterval(() => window.__fixtureReview().catch(() => {}), 120);</script>")
        route.fulfill(content_type="text/html", body=html)

    def fixture_review(self, source):
        page = source["page"]
        if not page.locator("#modal").is_visible():
            return
        form_id = page.locator("#modal").get_attribute("data-job-id")
        control = Path(self.session_dir).parent.parent / f"fixture-review-{form_id}"
        if not control.is_file():
            return
        command = control.read_text(encoding="utf-8")
        control.unlink()
        if command == "show-letter":
            page.locator("#manual-answer").fill("Fixture manual answer")
            page.locator("#delayed-letter").evaluate("(label) => label.hidden = false")
            return
        if command == "change-job":
            page.evaluate("history.replaceState({}, '', '/jobs/view/999/')")
            print("Mock user changed the Chromium job route.")
            return
        assert command == "submit"
        assert page.locator("#firstName").input_value() == "Demo"
        assert page.locator("#experience").input_value() == "0"
        assert page.locator("#attachment").text_content() == "Demo Resume.pdf"
        actual = page.locator("textarea").input_value() if page.locator("textarea").count() else None
        expected = "Edited and reviewed for Acme Labs." if form_id == "101" else None if form_id == "404" else ""
        assert actual == expected
        if page.get_by_role("button", name="Review", exact=True).is_visible():
            page.get_by_role("button", name="Review", exact=True).click()
        page.get_by_role("button", name="Submit application", exact=True).click()
        print(f"Mock user submitted job {form_id} in Chromium.")


def mock_connect(applier, _stop):
    profile = Path(applier.session_dir)
    if (profile.parent.parent / "mock-hung-login").exists():
        time.sleep(20)
    fixture = profile.parent.parent / "mock-linkedin.json"
    account = json.loads(fixture.read_text(encoding="utf-8")) if fixture.exists() else {
        "identity": "demo-profile", "name": "Demo Candidate",
    }
    if account:
        (profile / "mock-session").write_text(account["identity"], encoding="utf-8")
    return account


def mock_verify(applier, _stop, identity):
    profile = Path(applier.session_dir)
    return (profile / "mock-session").read_text(encoding="utf-8") == identity


def mock_worker():
    run_connection = frontend_runner.run_connection
    use_context = "JOB_AGENT_TEST_CONTEXT" in os.environ

    def connect_and_hold(browser_profile, generation, stop, publish):
        run_connection(browser_profile, generation, stop, publish)
        held = browser_profile.parent.parent / "mock-hold-connection"
        deadline = time.monotonic() + 8
        while held.exists() and not stop.is_set() and time.monotonic() < deadline:
            stop.wait(0.1)

    analyzer = frontend_runner.DashboardResumeAnalyzer if use_context else MockAnalyzer
    with patch.multiple(frontend_runner, DashboardResumeAnalyzer=analyzer,
                        JobSearcher=ContextSearcher if use_context else MockSearcher,
                        DashboardApplier=ContextApplier if use_context else MockApplier, Event=ShortPause, connect_account=mock_connect,
                        verify_account=mock_verify, run_connection=connect_and_hold):
        return frontend_runner.main()


class DashboardTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        directory = Path(workspace.name)
        self.directory = directory / "data"
        self.worker = [sys.executable, "-B", "-u", str(Path(__file__).resolve()), "--worker"]
        self.app = create_app(self.directory, self.worker, secret_key=TEST_SECRET)
        self.client, self.headers, self.dashboard = register_client(self.app)
        self.run = self.dashboard.runs
        self.addCleanup(self.app.extensions["close_workers"])
        pdf = directory / "fixture.pdf"
        write_demo_resume(pdf)
        self.pdf = pdf.read_bytes()

    def upload(self, contents, name="Demo Resume.pdf"):
        return self.client.post("/api/resume", data={"resume": (io.BytesIO(contents), name)}, headers=self.headers)

    def save(self, **changes):
        return self.client.put("/api/profile", json={**PROFILE, **changes}, headers=self.headers)

    def wait(self, worker, predicate):
        with worker.changed:
            self.assertTrue(worker.changed.wait_for(predicate, timeout=15), list(worker.logs))

    def connect(self, client, headers, dashboard, action="connect"):
        self.assertEqual(client.post(f"/api/linkedin/{action}", headers=headers).status_code, 202)
        self.wait(dashboard.runs, lambda: not dashboard.runs.active())
        account = client.get("/api/settings").json["account"]
        self.assertEqual(account["status"], "connected")
        self.assertFalse(account["applicant_confirmed"])
        return account["generation"]

    def confirm(self, client, headers, generation):
        return client.post("/api/linkedin/confirm", headers=headers,
                           json={"confirmed": True, "generation": generation})

    def prepare_agent(self):
        generation = self.connect(self.client, self.headers, self.dashboard)
        self.assertEqual(self.confirm(self.client, self.headers, generation).status_code, 200)

    def test_dashboard_excludes_manual_job_selection(self):
        dashboard = self.client.get("/").get_data(as_text=True)
        for marker in ("Available Jobs", "Add Job Link", "Search Jobs", "Selected application", "jobs.js"):
            self.assertNotIn(marker, dashboard)
        for marker in ("Start Agent", "Stop Agent", "Application statistics", "Live activity"):
            self.assertIn(marker, dashboard)
        self.assertEqual(self.client.get("/api/jobs").status_code, 404)
        for path in ("/api/jobs", "/api/jobs/import", "/api/jobs/123/autofill", "/api/jobs/123/application/1/review"):
            self.assertEqual(self.client.post(path, headers=self.headers).status_code, 404)
        with self.client.get("/static/jobs.js") as response:
            self.assertEqual(response.status_code, 404)

    def test_profile_and_pdf_validation(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/", headers={"Host": "example.invalid"}).status_code, 400)
        self.assertEqual(self.client.put("/api/profile", json=PROFILE).status_code, 403)
        self.assertEqual(self.upload(self.pdf).status_code, 400)
        self.assertEqual(self.save(total_years="3").status_code, 400)
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(self.upload(b"invalid").status_code, 400)
        self.assertEqual(self.upload(self.pdf, "resume.txt").status_code, 400)
        self.assertEqual(self.upload(b"x" * MAX_RESUME_BYTES).status_code, 400)
        self.assertEqual(self.upload(self.pdf).status_code, 200)
        self.assertEqual(self.upload(b"invalid", "Replacement.pdf").status_code, 400)
        self.assertEqual(self.client.get("/api/settings").json["resume"], "Demo Resume.pdf")
        self.assertEqual(self.upload(self.pdf, "Replacement.pdf").status_code, 200)
        self.assertEqual(self.client.get("/api/settings").json["resume"], "Replacement.pdf")
        self.assertEqual(self.save(first_name="Different").status_code, 200)
        self.assertEqual(self.upload(self.pdf).status_code, 400)
        self.prepare_agent()
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 400)

    def test_resume_analysis_returns_actual_results_after_replacement(self):
        analysis_url = "/api/resume/analysis"
        self.assertEqual(self.client.post(analysis_url, headers=self.headers).status_code, 404)
        self.assertEqual(self.save(experience_level="experienced", total_years="3").status_code, 200)
        first = self.upload(resume_with_text(self.pdf, "Demo Candidate Python SQL fresher")).json
        response = self.client.post(analysis_url, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        result = response.json
        self.assertEqual(result["skills"], ["python", "sql"])
        self.assertCountEqual(result["roles"], ["Backend Developer", "Data Analyst"])
        self.assertEqual(result["experience_level"], "Junior")
        self.assertEqual((result["resume"], result["resume_id"]), ("Demo Resume.pdf", first["resume_id"]))

        replacement = self.upload(resume_with_text(self.pdf, "Demo Candidate React")).json
        self.assertNotEqual(first["resume_id"], replacement["resume_id"])
        self.assertEqual(self.client.post(analysis_url, headers=self.headers).json, {
            "resume": "Demo Resume.pdf", "resume_id": replacement["resume_id"],
            "skills": ["react"], "roles": ["Frontend Developer"], "experience_level": "Professional",
        })
        settings = self.client.get("/api/settings").json
        self.assertEqual(settings["resume_id"], replacement["resume_id"])
        self.assertEqual((settings["profile"]["experience_level"], settings["profile"]["total_years"]), ("experienced", "3"))
        self.assertEqual(settings["profile"]["role"], PROFILE["role"])
        self.assertEqual(settings["account"]["status"], "disconnected")
        self.assertFalse(self.run.active())

    def test_resume_analysis_handles_invalid_unreadable_and_empty_files(self):
        analysis_url = "/api/resume/analysis"
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(self.upload(self.pdf).status_code, 200)
        resume = self.dashboard.settings.resume_path(self.dashboard.settings.load())

        resume.write_bytes(b"invalid file")
        response = self.client.post(analysis_url, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertIn("not a valid PDF", response.json["error"])
        resume.write_bytes(b"%PDF-1.4\nunreadable")
        response = self.client.post(analysis_url, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertIn("unreadable", response.json["error"])
        writer = PdfWriter()
        writer.add_blank_page(width=300, height=300)
        writer.write(resume)
        response = self.client.post(analysis_url, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertIn("no extractable text", response.json["error"])

        resume.write_bytes(self.pdf)
        with patch("frontend_server.DashboardResumeAnalyzer.analyze", side_effect=RuntimeError("private error")), \
                self.assertLogs(self.app.logger, level="ERROR"):
            response = self.client.post(analysis_url, headers=self.headers)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json, {"error": "Resume analysis failed. Try again."})

    def test_resume_analysis_is_authenticated_and_user_specific(self):
        analysis_url = "/api/resume/analysis"
        self.assertEqual(self.app.test_client().post(analysis_url).status_code, 401)
        self.assertEqual(self.client.post(analysis_url).status_code, 403)
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(self.upload(resume_with_text(self.pdf, "Demo Candidate Python")).status_code, 200)
        other, headers, other_dashboard = register_client(self.app, "Alex Candidate", "alex@example.invalid")
        self.assertEqual(other.post(analysis_url, headers=headers).status_code, 404)
        self.assertEqual(other.put("/api/profile", headers=headers, json={**PROFILE, "first_name": "Alex",
                         "email": "alex@example.invalid"}).status_code, 200)
        self.assertEqual(other.post("/api/resume", headers=headers,
                         data={"resume": (io.BytesIO(resume_with_text(self.pdf, "Alex Candidate React")), "Alex.pdf")}).status_code, 200)
        self.assertEqual(other.post(analysis_url, headers=self.headers).status_code, 403)
        other_resume = other_dashboard.settings.resume_path(other_dashboard.settings.load())
        response = self.client.post(analysis_url, headers=self.headers, json={"resume_path": str(other_resume)})
        self.assertEqual(response.json["skills"], ["python"])
        self.assertEqual(other.post(analysis_url, headers=headers).json["skills"], ["react"])

    def test_job_tools_generate_score_and_pass_saved_letter_to_worker(self):
        self.assertEqual(self.save().status_code, 200)
        resume = self.upload(resume_with_text(self.pdf, "Demo Candidate Python SQL React")).json
        letter = self.client.post("/api/cover-letter", json=JOB_DETAILS, headers=self.headers)
        self.assertEqual(letter.status_code, 200)
        self.assertEqual(letter.json["resume_id"], resume["resume_id"])
        self.assertEqual(letter.json["skills"], ["python", "sql", "react"])
        draft = letter.json["letter"]
        for text in ("Fixture Company", "Data Analyst", "Demo Candidate", "My resume lists python, sql"):
            self.assertIn(text, draft)
        for text in ("my experience", "previous projects", JOB_DETAILS["description"], "react"):
            self.assertNotIn(text, draft)

        result = self.client.post("/api/job-compatibility", json=JOB_DETAILS, headers=self.headers)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json, {
            "resume": "Demo Resume.pdf", "resume_id": resume["resume_id"], "score": 2 / 3 * 100,
            "matching_skills": ["python", "sql"], "unmatched_skills": ["react"],
        })
        self.assertEqual(self.client.get("/api/settings").json["profile"]["cover_letter"], "")
        self.assertFalse(self.run.active())
        edited = draft.replace("Best regards,", "Thank you for your consideration.\n\nBest regards,")
        self.assertEqual(self.save(cover_letter=edited).status_code, 200)
        self.assertEqual(self.client.get("/api/settings").json["profile"]["cover_letter"], edited)
        self.prepare_agent()
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 202)
        self.wait(self.run, lambda: not self.run.active())
        self.assertEqual(self.run.status, "completed")
        self.assertIn("Thank you for your consideration.", [line["text"] for line in self.run.logs])

    def test_job_tools_validate_inputs_and_current_resume(self):
        urls = ("/api/cover-letter", "/api/job-compatibility")
        self.assertEqual(self.client.post(urls[0], json=JOB_DETAILS, headers=self.headers).status_code, 400)
        self.assertEqual(self.save().status_code, 200)
        for url in urls:
            self.assertEqual(self.client.post(url, json={**JOB_DETAILS, "description": "  "},
                                              headers=self.headers).status_code, 400)
            self.assertEqual(self.client.post(url, json=JOB_DETAILS, headers=self.headers).status_code, 404)
        for field in ("company", "title"):
            self.assertEqual(self.client.post(urls[0], json={**JOB_DETAILS, field: ""},
                                              headers=self.headers).status_code, 400)

        original = self.upload(resume_with_text(self.pdf, "Demo Candidate Python")).json
        resume = self.dashboard.settings.resume_path(self.dashboard.settings.load())
        resume.write_bytes(b"%PDF-1.4\nunreadable")
        for url in urls:
            response = self.client.post(url, json=JOB_DETAILS, headers=self.headers)
            self.assertEqual(response.status_code, 422)
            self.assertIn("unreadable", response.json["error"])

        replacement = self.upload(resume_with_text(self.pdf, "Demo Candidate")).json
        self.assertNotEqual(original["resume_id"], replacement["resume_id"])
        self.assertEqual(self.client.post(urls[1], json=JOB_DETAILS, headers=self.headers).json, {
            "resume": "Demo Resume.pdf", "resume_id": replacement["resume_id"], "score": 0,
            "matching_skills": [], "unmatched_skills": [],
        })
        letter = self.client.post(urls[0], json=JOB_DETAILS, headers=self.headers).json
        self.assertEqual(letter["skills"], [])
        self.assertEqual(letter["resume_id"], replacement["resume_id"])
        self.assertNotIn("My resume lists", letter["letter"])

    def test_job_tools_are_authenticated_and_user_specific(self):
        urls = ("/api/cover-letter", "/api/job-compatibility")
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(self.upload(resume_with_text(self.pdf, "Demo Candidate Python")).status_code, 200)
        other, headers, other_dashboard = register_client(self.app, "Alex Candidate", "alex@example.invalid")
        self.assertEqual(other.put("/api/profile", headers=headers, json={**PROFILE, "first_name": "Alex",
                         "email": "alex@example.invalid"}).status_code, 200)
        self.assertEqual(other.post("/api/resume", headers=headers,
                         data={"resume": (io.BytesIO(resume_with_text(self.pdf, "Alex Candidate React")), "Alex.pdf")}).status_code, 200)
        other_resume = other_dashboard.settings.resume_path(other_dashboard.settings.load())
        details = {**JOB_DETAILS, "resume_path": str(other_resume), "first_name": "Alex"}
        for url in urls:
            self.assertEqual(self.app.test_client().post(url, json=details).status_code, 401)
            self.assertEqual(self.client.post(url, json=details).status_code, 403)
            self.assertEqual(other.post(url, headers=self.headers, json=details).status_code, 403)

        letter = self.client.post(urls[0], headers=self.headers, json=details).json
        self.assertIn("Demo Candidate", letter["letter"])
        self.assertNotIn("Alex", letter["letter"])
        self.assertEqual(letter["skills"], ["python"])
        alex_letter = other.post(urls[0], headers=headers, json=details).json
        self.assertIn("Alex Candidate", alex_letter["letter"])
        self.assertEqual(alex_letter["skills"], ["react"])
        self.assertEqual(self.client.post(urls[1], headers=self.headers, json=details).json["score"], 100)
        self.assertEqual(other.post(urls[1], headers=headers, json=details).json["unmatched_skills"], ["react"])

    def test_automatic_job_context_and_reviewed_letter_in_chromium(self):
        record_dir = self.directory / "authorized-jobs"
        record_dir.mkdir()
        for job_id, (company, title, location, description) in CONTEXT_JOBS.items():
            if job_id == "303":
                continue
            (record_dir / f"{job_id}.json").write_text(json.dumps({
                "id": job_id, "url": f"https://www.linkedin.com/jobs/view/{job_id}/",
                "company": company, "title": title, "location": location, "description": description,
            }), encoding="utf-8")
        with patch.dict(os.environ, {"JOB_AGENT_TEST_CONTEXT": "1",
                                     "LINKEDIN_AGENT_AUTHORIZED_JOB_DIR": str(record_dir)}):
            self.assertEqual(self.save(cover_letter="Permanent profile letter.").status_code, 200)
            self.assertEqual(self.upload(resume_with_text(self.pdf, "Demo Candidate Python SQL React")).status_code, 200)
            self.prepare_agent()
            generation = self.client.get("/api/settings").json["account"]["generation"]
            self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 202)

        def current_job(job_id, letter_state):
            def ready():
                context = self.run.current_job or {}
                return ((context.get("job") or {}).get("id") == job_id
                        and context["letter_state"] == letter_state and self.run.status == "review_required")
            self.wait(self.run, ready)
            return self.run.current_job.copy()

        def chromium_action(job_id, command):
            parent = self.dashboard.accounts.profile_path(generation).parent.parent
            pending = parent / "pending-fixture-review"
            pending.write_text(command, encoding="utf-8")
            pending.replace(parent / f"fixture-review-{job_id}")

        def snapshot(client):
            with client.get("/api/events", buffered=False) as events:
                return json.loads(next(iter(events.response)).decode().removeprefix("data: "))

        transfer_url = "/api/current-job/cover-letter"
        self.assertIn("Waiting for an empty cover letter field", current_job("101", "waiting")["letter_note"])
        chromium_action("101", "show-letter")
        acme = current_job("101", "ready")
        acme_snapshot = snapshot(self.client)
        self.assertEqual(acme_snapshot["stats"]["submitted"], 0)
        self.assertEqual(acme_snapshot["current_job"]["attempt_id"], acme["attempt_id"])
        self.assertEqual(acme["job"]["title"], "Backend Engineer")
        self.assertEqual(acme["match"], {"score": 2 / 3 * 100, "matching_skills": ["python", "sql"],
                                        "unmatched_skills": ["react"]})
        self.assertIn("Acme Labs", acme["draft"])
        self.assertNotIn("previous projects", acme["draft"])
        first = {"run_id": acme_snapshot["run_id"], "attempt_id": acme["attempt_id"], "job_id": "101",
                 "letter": "Edited and reviewed for Acme Labs.", "reviewed": True}
        other, other_headers, _ = register_client(self.app, "Alex Candidate", "alex@example.invalid")
        self.assertIsNone(snapshot(other)["current_job"])
        self.assertEqual(other.post(transfer_url, headers=other_headers, json=first).status_code, 409)
        self.assertEqual(self.client.post(transfer_url, json=first).status_code, 403)
        self.assertEqual(self.client.post(transfer_url, headers=self.headers, json={**first, "reviewed": False}).status_code, 400)
        self.assertEqual(self.client.post(transfer_url, headers=self.headers, json=first).status_code, 202)
        current_job("101", "filled")
        self.assertEqual(snapshot(self.client)["stats"]["submitted"], 0)
        chromium_action("101", "submit")

        beacon = current_job("202", "ready")
        self.assertIn("Beacon Studio", beacon["draft"])
        self.assertNotIn("Acme", beacon["draft"])
        self.assertEqual(beacon["match"]["matching_skills"], ["react"])
        self.assertEqual(beacon["match"]["score"], 1 / 3 * 100)
        with self.run.changed:
            self.run._event({"kind": "job_context", "attempt_id": acme["attempt_id"], "job": acme["job"]})
        self.assertEqual(self.run.current_job["job"]["id"], "202")
        self.assertEqual(self.client.post(transfer_url, headers=self.headers, json=first).status_code, 409)

        chromium_action("202", "change-job")
        self.wait(self.run, lambda: any("Mock user changed" in line["text"] for line in self.run.logs))
        second = {**first, "job_id": "202", "attempt_id": beacon["attempt_id"], "letter": beacon["draft"]}
        self.assertEqual(self.client.post(transfer_url, headers=self.headers, json=second).status_code, 202)
        self.assertIn("changed", current_job("202", "unavailable")["letter_note"])
        chromium_action("202", "submit")

        unlisted = current_job("303", "unavailable")
        self.assertIn("Authorized job details are unavailable", unlisted["message"])
        self.assertIsNone(unlisted["match"])
        self.assertIsNone(unlisted["draft"])
        chromium_action("303", "submit")
        self.assertIn("Waiting for an empty cover letter field", current_job("404", "waiting")["letter_note"])
        chromium_action("404", "submit")
        self.wait(self.run, lambda: not self.run.active())
        self.assertEqual(self.run.status, "completed")
        self.assertEqual(self.run.stats, {"attempts": 4, "submitted": 4, "failed": 0, "review_required": 4})
        self.assertEqual(self.client.get("/api/settings").json["profile"]["cover_letter"], "Permanent profile letter.")
        self.assertNotIn("Edited and reviewed for Acme Labs.", self.run.state_path.read_text(encoding="utf-8"))

    def test_live_events_and_real_attempt_results(self):
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(self.upload(self.pdf).status_code, 200)
        self.prepare_agent()
        response = self.client.get("/api/events", buffered=False)
        self.addCleanup(response.close)
        events = iter(response.response)

        def read_event():
            return json.loads(next(events).decode().removeprefix("data: "))

        initial = read_event()
        self.assertEqual(initial["status"], "stopped")
        self.assertNotIn("selected", initial)
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 202)
        logs = []
        for _ in range(45):
            snapshot = read_event()
            logs.extend(line["text"] for line in snapshot["logs"])
            if snapshot["status"] == "completed":
                break
        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(snapshot["stats"], {"attempts": 4, "submitted": 1, "failed": 1, "review_required": 2})
        self.assertIn("✅ Found skills: python", logs)
        self.assertIn("Mock search: Data Scientist in India", logs)
        self.assertIn("✅ Resume confirmed in the application: Demo Resume.pdf", logs)
        self.assertIn("Experience question detected: Years of work experience with Engineering", logs)

    def test_duplicate_run_and_stop_while_waiting_for_review(self):
        self.assertEqual(self.save(role="Wait for review").status_code, 200)
        self.assertEqual(self.upload(self.pdf).status_code, 200)
        self.prepare_agent()
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 202)
        with self.run.changed:
            self.assertTrue(self.run.changed.wait_for(lambda: self.run.status == "review_required", timeout=10))
            self.assertEqual(self.run.stats["review_required"], 1)
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 409)
        self.assertEqual(self.client.get("/api/settings").status_code, 200)
        self.assertEqual(self.client.post("/api/stop", headers=self.headers).status_code, 202)
        with self.run.changed:
            self.assertTrue(self.run.changed.wait_for(lambda: self.run.status == "stopped", timeout=12))
            self.assertEqual(self.run.stats["submitted"], 0)
        self.assertEqual(self.client.post("/api/stop", headers=self.headers).status_code, 409)

    def test_website_login_csrf_and_persistent_session(self):
        other = self.app.test_client()
        self.assertTrue(other.get("/").location.endswith("/login"))
        for route in ("/api/settings", "/api/events", "/api/linkedin/status"):
            self.assertEqual(other.get(route).status_code, 401)
        self.assertEqual(other.post("/api/start").status_code, 401)
        details = {"email": PROFILE["email"], "password": PASSWORD}
        self.assertEqual(other.post("/login", data=details).status_code, 403)
        details["csrf_token"] = form_csrf(other.get("/login"))
        self.assertEqual(other.post("/login", data={**details, "password": "wrong"}).status_code, 400)
        self.assertEqual(other.post("/login", data=details).status_code, 303)
        self.assertIn("Demo Candidate", other.get("/").get_data(as_text=True))
        auth = self.app.extensions["dashboard_auth"]
        with auth.connect() as db:
            self.assertTrue(db.execute("SELECT password_hash FROM users").fetchone()[0].startswith("scrypt:"))
        with other.session_transaction() as cookie:
            token = cookie["login"]
            csrf = cookie["csrf"]
        restarted = create_app(self.directory, self.worker, secret_key=TEST_SECRET)
        replay = restarted.test_client()
        replay.set_cookie("job_agent_session", other.get_cookie("job_agent_session").value)
        self.assertEqual(replay.get("/").status_code, 200)
        self.assertEqual(other.post("/logout", data={"csrf_token": csrf}).status_code, 303)
        self.assertIsNone(auth.user(token))
        self.assertEqual(replay.get("/api/settings").status_code, 401)

    def test_two_users_switch_and_logout_are_isolated(self):
        alex, alex_headers, alex_dashboard = register_client(self.app, "Alex Candidate", "alex@example.invalid")
        self.assertEqual(self.save(role="Wait for review").status_code, 200)
        self.assertEqual(self.upload(self.pdf).status_code, 200)
        alex_pdf = self.pdf.replace(b"Demo Candidate", b"Alex Candidate")
        self.assertNotEqual(alex_pdf, self.pdf)
        self.assertEqual(alex.put("/api/profile", headers=alex_headers,
                                  json={**PROFILE, "first_name": "Alex", "email": "alex@example.invalid",
                                        "role": "Wait for review"}).status_code, 200)
        self.assertEqual(alex.post("/api/resume", headers=alex_headers,
                                   data={"resume": (io.BytesIO(alex_pdf), "Alex Resume.pdf")}).status_code, 200)
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 409)
        alex_source = alex_dashboard.settings.directory / "mock-linkedin.json"
        self.assertEqual(alex.put("/api/profile", headers=self.headers, json=PROFILE).status_code, 403)
        alex_source.write_text('{"identity":"alex-profile","name":"Alex Candidate"}', encoding="utf-8")
        demo_generation = self.connect(self.client, self.headers, self.dashboard)
        alex_generation = self.connect(alex, alex_headers, alex_dashboard)
        self.assertEqual(self.confirm(alex, alex_headers, demo_generation).status_code, 409)
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 409)
        self.assertEqual(self.confirm(self.client, self.headers, demo_generation).status_code, 200)
        self.assertEqual(self.confirm(alex, alex_headers, alex_generation).status_code, 200)
        demo_path = self.dashboard.accounts.profile_path(demo_generation)
        alex_path = alex_dashboard.accounts.profile_path(alex_generation)
        self.assertNotEqual(demo_path.parent, alex_path.parent)
        self.assertEqual((demo_path / "mock-session").read_text(), "demo-profile")
        self.assertEqual((alex_path / "mock-session").read_text(), "alex-profile")

        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 202)
        self.assertEqual(alex.post("/api/start", headers=alex_headers).status_code, 202)
        self.wait(self.run, lambda: self.run.status == "review_required")
        self.wait(alex_dashboard.runs, lambda: alex_dashboard.runs.status == "review_required")
        self.assertEqual(alex_dashboard.runs.stats["review_required"], 1)
        self.assertNotIn("Alex Resume", str(self.run.logs))
        self.assertNotIn("Demo Resume", str(alex_dashboard.runs.logs))
        self.assertEqual(self.client.get("/api/settings").json["resume"], "Demo Resume.pdf")
        self.assertEqual(alex.get("/api/settings").json["resume"], "Alex Resume.pdf")
        with self.assertRaises(BrowserBusy), browser_lease(self.dashboard.accounts.lease_path):
            pass

        demo_source = self.dashboard.settings.directory / "mock-linkedin.json"
        demo_source.write_text('{"identity":"new-demo-profile","name":"New Demo Account"}', encoding="utf-8")
        new_generation = self.connect(self.client, self.headers, self.dashboard, action="switch")
        self.assertFalse(demo_path.exists())
        self.assertNotEqual(demo_generation, new_generation)
        data = self.client.get("/api/settings").json
        self.assertEqual(data["account"]["name"], "New Demo Account")
        self.assertEqual(data["profile"]["first_name"], "Demo")
        self.assertEqual(data["resume"], "Demo Resume.pdf")
        self.assertEqual(self.confirm(self.client, self.headers, demo_generation).status_code, 409)
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 409)
        self.assertEqual(self.client.post("/api/linkedin/disconnect", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/settings").json["account"]["status"], "disconnected")
        self.assertTrue(alex_dashboard.runs.active())
        self.assertEqual(alex.post("/logout", data={"csrf_token": alex_headers["X-CSRF-Token"]}).status_code, 303)
        self.assertFalse(alex_dashboard.runs.active())
        self.assertEqual(alex.get("/api/settings").status_code, 401)

    def test_changed_browser_identity_stops_before_search(self):
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(self.upload(self.pdf).status_code, 200)
        self.prepare_agent()
        generation = self.dashboard.accounts.current()["generation"]
        marker = self.dashboard.accounts.profile_path(generation) / "mock-session"
        marker.write_text("different-profile", encoding="utf-8")
        self.assertEqual(self.client.post("/api/start", headers=self.headers).status_code, 202)
        self.wait(self.run, lambda: not self.run.active())
        self.assertEqual(self.run.status, "failed")
        self.assertEqual(self.run.stats["attempts"], 0)
        self.assertNotIn("Mock search", str(self.run.logs))
        self.assertEqual(self.client.get("/api/settings").json["account"]["status"], "disconnected")

    def test_verified_event_updates_dashboard_before_worker_exit(self):
        hold = self.dashboard.settings.directory / "mock-hold-connection"
        hold.touch()
        self.addCleanup(hold.unlink, missing_ok=True)
        with self.client.get("/api/events", buffered=False) as stream:
            events = iter(stream.response)
            initial = json.loads(next(events).decode().removeprefix("data: "))["account"]
            response = self.client.post("/api/linkedin/connect", headers=self.headers)
            self.assertEqual(response.status_code, 202)
            self.wait(self.run, lambda: self.run.connection_verified)
            for _ in range(10):
                live = json.loads(next(events).decode().removeprefix("data: "))["account"]
                if live["status"] == "connected":
                    break
            self.assertEqual(live["status"], "connected")
            self.assertTrue(live["worker_busy"])
            self.assertGreater(live["revision"], initial["revision"])
            self.assertEqual(live["name"], "Demo Candidate")
            self.assertEqual(self.client.get("/api/linkedin/status").json["account"]["status"], "connected")
            saved = self.dashboard.accounts.current()
            self.assertEqual((saved["generation"], saved["identity"]), (live["generation"], "demo-profile"))
        hold.unlink()
        self.wait(self.run, lambda: not self.run.active())
        account = self.client.get("/api/linkedin/status").json["account"]
        self.assertEqual(account["status"], "connected")
        self.assertFalse(account["worker_busy"])

    def test_failed_and_hung_connections_allow_retry(self):
        failed = self.dashboard.settings.directory / "mock-linkedin.json"
        failed.write_text("null", encoding="utf-8")
        self.assertEqual(self.client.post("/api/linkedin/connect", headers=self.headers).status_code, 202)
        self.wait(self.run, lambda: not self.run.active())
        self.assertEqual(self.client.get("/api/linkedin/status").json["account"]["status"], "disconnected")
        self.assertNotIn("identity", self.dashboard.accounts.current())
        failed.unlink()
        hung = self.dashboard.settings.directory / "mock-hung-login"
        hung.touch()
        with patch("frontend_server.LOGIN_TIMEOUT_SECONDS", -89):
            self.assertEqual(self.client.post("/api/linkedin/connect", headers=self.headers).status_code, 202)
        self.wait(self.run, lambda: not self.run.active())
        self.assertEqual(self.client.get("/api/linkedin/status").json["account"]["status"], "disconnected")
        self.assertIn("exceeded its deadline", str(self.run.logs))
        hung.unlink()
        self.connect(self.client, self.headers, self.dashboard)


if __name__ == "__main__":
    if "--worker" in sys.argv:
        sys.exit(mock_worker())
    unittest.main()
