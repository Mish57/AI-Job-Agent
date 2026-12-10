"""Public registration, account isolation and HTTPS proxy tests."""
import io
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from flask import request
from playwright.sync_api import expect, sync_playwright
from waitress import create_server
from werkzeug.serving import make_server

from frontend_server import DEFAULT_PROFILE, create_app
from desktop_worker import DesktopQueue, DesktopUnavailable, serve_desktop
from production_server import WAITRESS_OPTIONS, change_owner, create_account
from public_demo import HOST, ORIGIN, LoginWindow


class PublicDeploymentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        if os.name == "nt" and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
            cache = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"
            browsers = patch.dict(os.environ, PLAYWRIGHT_BROWSERS_PATH=str(cache))
            browsers.start()
            self.addCleanup(browsers.stop)
        env = patch.dict(os.environ, LOCALAPPDATA=temp.name, JOB_AGENT_DEMO_SECRET_KEY="synthetic-public-secret-for-tests-12345",
                         LINKEDIN_AGENT_SECRET_KEY="synthetic-private-secret-for-tests-12345")
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app(public_demo=True)
        self.client = self.app.test_client()
        self.auth = self.app.extensions["dashboard_auth"]
        self.email = "applicant@example.invalid"
        self.password = "An isolated test password"
        with patch("sys.stdin.isatty",return_value=True), patch("getpass.getpass",return_value=self.password):
            create_account(self.app,self.email,"Applicant")

    def login(self, mode="public"):
        form = self.client.get("/login",base_url=ORIGIN)
        token = re.search(r'name="csrf_token" value="([^"]+)"',form.text)[1]
        result = self.client.post("/login",base_url=ORIGIN,data=dict(email=self.email,password=self.password,csrf_token=token))
        self.assertEqual(result.status_code,303)
        dashboard = self.client.get("/",base_url=ORIGIN)
        self.assertIn(f'data-mode="{mode}"',dashboard.text)
        self.assertNotRegex(dashboard.text.lower(), r"evaluator|demonstration|save your profile as example")
        return {"Origin":ORIGIN, "X-Dashboard-Request":"1",
                "X-CSRF-Token":re.search(r'name="csrf-token" content="([^"]+)"',dashboard.text)[1]}

    def test_https_host_cookie_registration_and_csrf(self):
        for origin in ("http://"+HOST,"https://localhost","https://other.example.invalid",ORIGIN+":444"):
            self.assertEqual(self.client.get("/login",base_url=origin).status_code,400)
        page = self.client.get("/login",base_url=ORIGIN)
        self.assertEqual(page.headers["Referrer-Policy"], "same-origin")
        self.assertIn('href="/register"',page.text)
        self.assertNotIn("evaluator",page.text.lower())
        for flag in ("__Host-job_agent_demo=", "Secure","HttpOnly","Path=/","SameSite=Strict"):
            self.assertIn(flag,page.headers["Set-Cookie"])
        self.assertNotIn("Domain=",page.headers["Set-Cookie"])
        signup = self.client.get("/register", base_url=ORIGIN)
        self.assertEqual(signup.status_code, 200)
        self.assertIn('href="/login"', signup.text)
        self.assertNotIn("evaluator", signup.text.lower())
        self.assertEqual(self.client.post("/register",base_url=ORIGIN).status_code,403)
        self.assertEqual(self.client.get("/api/answer-memory",base_url=ORIGIN).status_code,401)
        self.assertEqual(self.client.get("/demo/example-resume.pdf",base_url=ORIGIN).status_code,404)
        h = self.login()
        for invalid in ({**h,"Origin":"https://other.example.invalid"}, {**h,"X-CSRF-Token":""}, {**h,"X-Dashboard-Request":""}):
            self.assertEqual(self.client.put("/api/profile",base_url=ORIGIN,headers=invalid,json={}).status_code,403)

    def test_storage_and_worker_boundary(self):
        private = create_app()
        private_auth = private.extensions["dashboard_auth"]
        self.assertNotEqual(private_auth.path.parent.resolve(),self.auth.path.parent.resolve())
        self.assertIsNone(private_auth.authenticate(self.email,self.password))
        self.assertIsNotNone(private_auth.register("Private user","private@example.invalid",self.password))
        self.assertIsNone(self.auth.authenticate("private@example.invalid",self.password))
        self.assertEqual(private.test_client().get("/login",headers={"Tailscale-Funnel-Request":"?1"}).status_code,403)
        local_form = private.test_client().get("/register")
        self.assertEqual(local_form.status_code, 200)
        self.assertEqual(local_form.headers["Referrer-Policy"], "no-referrer")
        h = self.login()
        for url in ("/api/start","/api/stop","/api/linkedin/connect","/api/linkedin/switch","/api/linkedin/disconnect",
                    "/api/linkedin/confirm","/api/current-job/cover-letter"):
            self.assertEqual(self.client.post(url,base_url=ORIGIN,headers=h,json={}).status_code,404)
        for url in ("/api/events","/api/linkedin/status"):
            self.assertEqual(self.client.get(url,base_url=ORIGIN).status_code,404)
        dashboard = self.app.extensions["user_dashboard"](self.auth.authenticate(self.email,self.password))
        with self.assertRaises(RuntimeError):
            dashboard.runs.connect_account("synthetic")
        self.assertFalse(dashboard.accounts.sessions.exists())
        with self.assertRaises(RuntimeError):
            create_app(private_auth.path.parent,public_demo=True)
        for key in ("short", os.environ["LINKEDIN_AGENT_SECRET_KEY"]):
            with self.assertRaises(RuntimeError):
                create_app(secret_key=key, public_demo=True)

    def test_limits_and_expiration(self):
        form = self.client.get("/login",base_url=ORIGIN)
        data = dict(email=self.email,password="incorrect",csrf_token=re.search(r'name="csrf_token" value="([^"]+)"',form.text)[1])
        for _ in range(5):
            self.assertEqual(self.client.post("/login",data=data,base_url=ORIGIN).status_code,400)
        with patch.object(self.auth,"authenticate",side_effect=AssertionError("hash work after limit")):
            limited = self.client.post("/login",base_url=ORIGIN,data=data)
        self.assertEqual(limited.status_code,429)
        self.assertGreater(int(limited.headers["Retry-After"]),0)
        limiter = LoginWindow()
        with patch("public_demo.monotonic",return_value=1):
            for i in range(10):
                self.assertEqual(limiter.retry_after("same",str(i)),0)
            self.assertGreater(limiter.retry_after("same","different"),0)
        with patch("public_demo.monotonic",return_value=302):
            self.assertEqual(limiter.retry_after("same","different"),0)

    def test_owner_grant_and_revocation_invalidate_sessions(self):
        h = self.login()
        uid = self.auth.authenticate(self.email, self.password)
        form = self.app.test_client()
        page = form.get("/register", base_url=ORIGIN)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]
        signup = form.post("/register", base_url=ORIGIN, data=dict(
            full_name="Another Applicant", email="owner@example.invalid", password=self.password,
            csrf_token=token, role="owner", user_id=uid))
        self.assertEqual(signup.status_code, 303)
        self.assertEqual(form.get("/api/events", base_url=ORIGIN).status_code, 404)
        profile = dict(DEFAULT_PROFILE, first_name="Example", last_name="Applicant", email=self.email,
                       phone="0000000000", experience_level="fresher", role="owner", user_id=uid)
        self.assertEqual(self.client.put("/api/profile", headers=h, json=profile, base_url=ORIGIN).status_code, 200)
        self.assertEqual(self.client.post("/api/start", json={"role":"owner"}, headers=h, base_url=ORIGIN).status_code, 404)
        self.auth.set_owner(uid, True)
        self.assertEqual(self.client.get("/api/settings", base_url=ORIGIN).status_code, 401)
        self.assertEqual(self.client.get("/api/events", base_url=ORIGIN).status_code, 404)
        self.login("owner")
        self.assertEqual(self.client.get("/api/linkedin/status", base_url=ORIGIN).status_code, 200)
        other = self.auth.authenticate("owner@example.invalid", self.password)
        with self.assertRaises(ValueError):
            self.auth.set_owner(other, True)
        self.assertEqual(form.get("/api/linkedin/status", base_url=ORIGIN).status_code, 404)
        self.assertNotIn("generation", form.get("/api/settings", base_url=ORIGIN).json["account"])
        self.auth.set_owner(uid, False)
        self.assertEqual(self.client.get("/api/events", base_url=ORIGIN).status_code, 404)
        self.login()

    @unittest.skipUnless(os.name == "nt", "VM administration is Windows-only")
    def test_owner_admin_command_requires_admin_and_account_proof(self):
        h = self.login()
        with patch("ctypes.windll.shell32.IsUserAnAdmin", return_value=0):
            with self.assertRaisesRegex(ValueError, "elevated"):
                change_owner(self.app, self.email, True)
        with patch("ctypes.windll.shell32.IsUserAnAdmin", return_value=1), patch("sys.stdin.isatty", return_value=True):
            with patch("getpass.getpass", return_value="wrong password"), self.assertRaisesRegex(ValueError, "credentials"):
                change_owner(self.app, self.email, True)
            self.assertEqual(self.client.post("/api/start", base_url=ORIGIN, headers=h).status_code, 404)
            with patch("getpass.getpass", return_value=self.password):
                change_owner(self.app, self.email, True)
            self.login("owner")
            change_owner(self.app, self.email, False)
            self.assertEqual(self.client.get("/api/events", base_url=ORIGIN).status_code, 404)

    def test_owner_desktop_workflow(self):
        from test_backend import write_demo_resume
        from test_frontend import PROFILE
        uid = self.auth.authenticate(self.email, self.password)
        self.auth.set_owner(uid, True)
        h = self.login("owner")
        def post(path, **data):
            return self.client.post(path, base_url=ORIGIN, headers=h, json=data)
        self.assertEqual(post("/api/linkedin/connect").status_code, 503)
        queue = DesktopQueue(self.auth)
        stop = Event()
        command = [sys.executable, "-B", "-u", str(Path(__file__).with_name("test_frontend.py")), "--worker"]
        service = Thread(target=serve_desktop, args=(queue, stop, lambda: True, command))
        service.start()
        self.addCleanup(service.join, 10)
        self.addCleanup(stop.set)
        self.addCleanup(self.app.extensions["close_workers"])
        deadline = time.monotonic() + 5
        while not queue.online() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(queue.online())
        self.assertEqual(post("/api/linkedin/connect").status_code, 202)
        self.assertEqual(post("/api/linkedin/connect").status_code, 409)
        dashboard = self.app.extensions["user_dashboard"](uid)
        run = dashboard.runs
        def wait_for(predicate):
            with run.changed:
                self.assertTrue(run.changed.wait_for(predicate, 18), list(run.logs))
        wait_for(lambda: not run.active())
        info = self.client.get("/api/linkedin/status", base_url=ORIGIN).json["account"]
        self.assertTrue(info["desktop_online"])
        self.assertEqual(info["name"], "Demo Candidate")
        self.assertTrue((dashboard.accounts.profile_path(info["generation"]) / "mock-session").is_file())
        self.assertEqual(self.client.put("/api/profile", base_url=ORIGIN, headers=h, json={
            **PROFILE, "role":"Wait for review"}).status_code, 200)
        pdf = dashboard.settings.directory / "fixture.pdf"
        write_demo_resume(pdf)
        uploaded = self.client.post("/api/resume", base_url=ORIGIN, headers=h,
                                    data={"resume":(io.BytesIO(pdf.read_bytes()), "Demo Resume.pdf")})
        self.assertEqual(uploaded.status_code, 200)
        self.assertEqual(post("/api/start").status_code, 409)
        self.assertEqual(post("/api/linkedin/confirm", confirmed=True, generation=info["generation"]).status_code, 200)
        self.assertEqual(post("/api/start").status_code, 202)
        wait_for(lambda: run.status == "review_required")
        with self.client.get("/api/events", base_url=ORIGIN, buffered=False) as stream:
            self.assertIn(b"review_required", next(iter(stream.response)))
        self.assertEqual(post("/api/stop").status_code, 202)
        wait_for(lambda: not run.active())
        self.assertEqual(run.status, "stopped")
        self.assertEqual(run.stats["submitted"], 0)
        self.assertEqual(post("/api/start").status_code, 202)
        wait_for(lambda: run.status == "review_required")
        # Removing the VM-side grant stops a running child even without another dashboard request.
        self.auth.set_owner(uid, False)
        wait_for(lambda: not run.active())
        self.assertEqual(self.client.get("/api/events", base_url=ORIGIN).status_code, 404)
        self.assertEqual(run.stats["submitted"], 0)
        with self.assertRaises(DesktopUnavailable):
            queue.enqueue(uid, "expired", "connect", info["generation"], None)

    def test_worker_rejects_mismatched_sessions_and_abandoned_commands(self):
        queue = DesktopQueue(self.auth)
        owner = self.auth.authenticate(self.email, self.password)
        self.auth.set_owner(owner, True)
        applicant = self.auth.register("Other user", "other@example.invalid", self.password)
        owner_token = self.auth.issue(owner)
        applicant_token = self.auth.issue(applicant)
        queue.heartbeat()
        for uid, token in ((owner, applicant_token), (applicant, owner_token), (applicant, applicant_token)):
            with self.assertRaises(DesktopUnavailable):
                queue.enqueue(uid, token, "connect", "a"*32, None)
        job = queue.enqueue(owner, owner_token, "connect", "a"*32, None)
        self.assertTrue(queue.authorized(queue.current()))
        with self.auth.connect() as db:
            db.execute("UPDATE desktop_jobs SET client_seen=0")
        self.assertFalse(queue.authorized(queue.current()))
        with patch("desktop_worker.run_job") as launch:
            # A restarted worker discards the old command even if the session still exists.
            serve_desktop(queue, Event(), desktop_active=lambda: False)
            launch.assert_not_called()
        self.assertEqual(list(job.lines()), [])
        self.assertNotEqual(job.result, 0)
        self.assertFalse(queue.online())

    def test_applicant_tools(self):
        h = self.login()
        def post(url,body):
            result = self.client.post(url,base_url=ORIGIN,headers=h,json=body)
            self.assertEqual(result.status_code,200,result.text)
            return result.json
        profile = dict(DEFAULT_PROFILE,first_name="Example", last_name="Candidate",email=self.email,phone="0000000000",
                       experience_level="fresher")
        self.assertEqual(self.client.put("/api/profile",base_url=ORIGIN,headers=h,json=profile).status_code,200)
        pdf = Path(__file__).with_name("demo") / "Example-Candidate.pdf"
        result = self.client.post("/api/resume",base_url=ORIGIN,headers=h,data={"resume":(io.BytesIO(pdf.read_bytes()),pdf.name)})
        self.assertEqual(result.status_code,200,result.text)
        analysis = post("/api/resume/analysis?structured=1",{})
        self.assertTrue(analysis["roles"])
        self.assertIn("python",analysis["skills"])
        job = dict(company="Example Company",title="Analyst",description="Python and SQL required.")
        self.assertTrue(post("/api/cover-letter",job)["letter"])
        self.assertTrue(post("/api/job-compatibility?hybrid=1",job)["matching_skills"])
        state = self.client.get("/api/knowledge-base",base_url=ORIGIN).json
        self.assertEqual(self.client.put("/api/knowledge-base",base_url=ORIGIN,headers=h,json=dict(
            revision=state["revision"],facts={"Current location":"Example City"},consent=False)).status_code,200)
        result = post("/api/ai/screening/suggest",dict(question="Which city do you currently live in?",local_demo=True,automatic=True))
        self.assertTrue(result["auto_fill"])
        post("/api/ai/screening/approve",dict(review_token=result["review_token"],answer="Example City",approved=True,save=True,scope="general"))
        restarted = create_app(public_demo=True).test_client()
        cookie = self.client.get_cookie("__Host-job_agent_demo", domain=HOST)
        restarted.set_cookie(cookie.key, cookie.value, domain=HOST, secure=True)
        memory = restarted.get("/api/answer-memory", base_url=ORIGIN)
        self.assertEqual(memory.json["answers"][0]["answer"], "Example City")
        new_account = self.app.test_client()
        form = new_account.get("/register", base_url=ORIGIN)
        token = re.search(r'name="csrf_token" value="([^"]+)"', form.text)[1]
        credentials = dict(full_name="Second Applicant", email="second@example.invalid",
                           password=self.password, csrf_token=token)
        signup = new_account.post("/register", base_url=ORIGIN, data=credentials)
        self.assertEqual(signup.status_code, 303)
        self.assertIn("Second Applicant", new_account.get("/", base_url=ORIGIN).text)
        settings = new_account.get("/api/settings", base_url=ORIGIN).json
        self.assertEqual(settings["profile"]["first_name"], "")
        self.assertIsNone(settings["resume"])
        self.assertFalse(new_account.get("/api/knowledge-base", base_url=ORIGIN).json["facts"])
        self.assertEqual(new_account.get("/api/answer-memory", base_url=ORIGIN).json["answers"], [])
        self.assertEqual(new_account.post("/api/start", base_url=ORIGIN).status_code, 404)

    def test_registration_validation_limits_and_login_availability(self):
        form = self.client.get("/register", base_url=ORIGIN)
        token = re.search(r'name="csrf_token" value="([^"]+)"', form.text)[1]
        data = dict(full_name="Applicant", email="new@example.invalid", password="short", csrf_token=token)
        for origin in ("https://other.invalid", "null"):
            rejected = self.client.post("/register", base_url=ORIGIN, headers={"Origin": origin}, data=data)
            self.assertEqual(rejected.status_code, 403)
        for _ in range(5):
            failure = self.client.post("/register", base_url=ORIGIN, data=data)
            self.assertEqual(failure.status_code, 400)
            self.assertIn("12 to 256 characters", failure.text)
        with patch.object(self.auth, "register", side_effect=AssertionError("registration after limit")):
            limited = self.client.post("/register", base_url=ORIGIN, data=data)
        self.assertEqual(limited.status_code, 429)
        self.assertIn("registration attempts", limited.text)
        self.assertGreater(int(limited.headers["Retry-After"]), 0)
        self.assertIsNone(self.auth.authenticate(data["email"], data["password"]))
        # The same account identifier can still sign in while its signup bucket is full.
        duplicate = {**data, "email": self.email, "password": self.password}
        for _ in range(5):
            self.assertEqual(self.client.post("/register", base_url=ORIGIN, data=duplicate).status_code, 400)
        self.assertEqual(self.client.post("/register", base_url=ORIGIN, data=duplicate).status_code, 429)
        self.login()

    def test_real_waitress_loopback_proxy(self):
        server = create_server(self.app,**{**WAITRESS_OPTIONS,"port":0})
        runner = Thread(target=server.run,daemon=True)
        runner.start()
        try:
            url = f"http://127.0.0.1:{server.effective_port}/login"
            with requests.Session() as client:
                client.trust_env = False
                self.assertEqual(client.get(url,timeout=3).status_code,400)
                h = {"Host":HOST,"X-Forwarded-Proto":"https","X-Forwarded-For":"192.0.2.1"}
                reply = client.get(url,headers=h,timeout=3)
                self.assertEqual(reply.status_code,200)
                self.assertIn("Strict-Transport-Security",reply.headers)
                self.assertEqual(client.get(url,headers={**h,"Host":"wrong.invalid","X-Forwarded-Host":HOST},timeout=3).status_code,400)
        finally:
            server.task_dispatcher.shutdown()
            server.close()
            runner.join(timeout=3)

    def test_chromium_native_auth_forms(self):
        posts = []

        @self.app.after_request
        def observe_form_post(response):
            if request.method == "POST" and request.endpoint in {"register", "login", "logout"}:
                posts.append((request.path, request.headers.get("Origin"), response.status_code))
            return response

        # Preserve the public HTTPS origin in Chromium; resolve it only to the test server.
        server = make_server("127.0.0.1", 0, self.app, threaded=True, ssl_context="adhoc")
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        resolver = f"MAP {HOST} 127.0.0.1:{server.server_port}, MAP * ~NOTFOUND"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(args=["--no-proxy-server", f"--host-resolver-rules={resolver}"])
            try:
                page = browser.new_page(ignore_https_errors=True)
                page.goto(ORIGIN + "/register")
                email = "native-form@example.invalid"
                page.get_by_label("Full name").fill("Browser Applicant")
                page.get_by_label("Email address").fill(email)
                page.get_by_label("Password", exact=True).fill(self.password)
                page.get_by_role("button", name="Create account").click()
                self.assertEqual(posts, [("/register", ORIGIN, 303)])
                expect(page).to_have_url(ORIGIN + "/")

                page.get_by_role("button", name="Sign out").click()
                self.assertEqual(posts[-1], ("/logout", ORIGIN, 303))
                expect(page).to_have_url(ORIGIN + "/login")

                page.get_by_label("Email address").fill(email)
                page.get_by_label("Password", exact=True).fill(self.password)
                page.get_by_role("button", name="Sign in").click()
                self.assertEqual(posts[-1], ("/login", ORIGIN, 303))
                expect(page).to_have_url(ORIGIN + "/")
                expect(page.get_by_role("button", name="Sign out")).to_be_visible()
            finally:
                browser.close()

    def test_public_dashboard_synthetic_form(self):
        headers = self.login()
        knowledge = self.client.get("/api/knowledge-base", base_url=ORIGIN).json
        saved = self.client.put("/api/knowledge-base", base_url=ORIGIN, headers=headers, json={
            "revision": knowledge["revision"], "facts": {"Current location": "Example City"}, "consent": False,
        })
        self.assertEqual(saved.status_code, 200)
        paths = []

        # Keep Chromium and every request on this machine, with the same HTTPS origin
        # the dashboard sees through Funnel. The separate Waitress test covers the hop.
        def local_request(route):
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != HOST:
                return route.abort()
            paths.append(url.path)
            with self.client.open(url.path, base_url=ORIGIN, query_string=url.query,
                                  method=request.method, headers=request.headers,
                                  data=request.post_data_buffer) as response:
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page()
                page.route("**/*", local_request)
                page.goto(ORIGIN)
                expect(page.locator("#reuse-settings button")).to_be_enabled()
                expect(page.locator("#start-agent")).to_be_hidden()
                expect(page.locator("#linkedin-connect")).to_be_hidden()
                page.locator("#local-demo summary").click()
                page.locator("#demo-start").click()
                expect(page.locator("#demo-form fieldset input")).to_have_value("Example City")
                card = page.locator("#demo-question")
                card.get_by_role("textbox").fill("Yes")
                card.get_by_role("button", name="Approve answer").click()
                page.locator("#demo-form button[type=submit]").click()
                expect(page.locator("#demo-review")).to_contain_text("Example City")
                self.assertFalse(any(path.startswith("/api/linkedin/") or path in {
                    "/api/start", "/api/events"} for path in paths))
            finally:
                browser.close()
