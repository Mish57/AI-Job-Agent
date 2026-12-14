"""Public registration, account isolation and HTTPS proxy tests."""
import io
import json
import subprocess
import zipfile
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
from desktop_worker import DesktopQueue, DesktopUnavailable, InvalidPacket
from companion import PersonalNetwork, poll_once, session_transport, tor_ready
from browser_selection import launch_browser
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
        self.addCleanup(self.app.extensions["close_workers"])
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

    def test_network_settings_cannot_mutate_backend_or_disclose_exit(self):
        self.assertEqual(self.client.get("/api/network", base_url=ORIGIN).status_code, 401)
        headers = self.login()
        settings = self.client.get("/api/network", base_url=ORIGIN)
        self.assertNotIn("ip", settings.json)
        self.assertFalse(settings.json["tor"])
        self.assertEqual(self.client.post("/api/network", base_url=ORIGIN, headers=headers,
                                          json={"tor":True, "autostart":True}).status_code, 404)
        with patch("proxy_manager.NetworkHealth.exit_ip", return_value="203.0.113.9") as lookup:
            self.assertEqual(self.client.post("/api/network/exit", base_url=ORIGIN, headers=headers,
                                              json={"role":"owner"}).status_code, 403)
            lookup.assert_not_called()
            self.auth.set_owner(self.auth.authenticate(self.email, self.password), True)
            headers = self.login()
            self.assertEqual(self.client.post("/api/network/exit", base_url=ORIGIN, json={}).status_code, 403)
            lookup.assert_not_called()
            self.assertEqual(self.client.post("/api/network/exit", base_url=ORIGIN, headers=headers,
                                              json={}).json, {"ip":"203.0.113.9"})
        self.assertFalse(self.app.extensions["backend_network"].enabled)

    def test_unverified_backend_tor_keeps_website_available(self):
        from production_server import configure_backend_network
        from proxy_manager import NetworkHealth
        self.app.extensions["backend_network"] = NetworkHealth(True, True)
        with patch("proxy_manager.service_status", return_value="not installed") as check:
            self.assertTrue(configure_backend_network(self.app))
            self.login()
            self.assertEqual(self.client.get("/api/settings", base_url=ORIGIN).status_code, 200)
            status = self.client.get("/api/network", base_url=ORIGIN).json
            self.assertEqual(status["service"], "not installed")
            self.assertTrue(status["tor"])
            self.assertFalse(status["verified"])
            check.assert_called_once_with(True)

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
                    "/api/linkedin/confirm","/api/current-job/cover-letter","/api/desktop/sync"):
            self.assertEqual(self.app.test_client().post(url,base_url=ORIGIN,headers=h,json={}).status_code,401)
            self.assertEqual(self.client.post(url,base_url=ORIGIN,json={}).status_code,403)
        for url in ("/api/events","/api/linkedin/status","/api/desktop/download"):
            self.assertEqual(self.app.test_client().get(url,base_url=ORIGIN).status_code,401)
            self.assertEqual(self.client.get(url,base_url=ORIGIN).status_code,200)
        self.assertEqual(self.client.post("/api/linkedin/connect",base_url=ORIGIN,headers=h,json={}).status_code,503)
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
        self.assertEqual(form.get("/api/events", base_url=ORIGIN).status_code, 200)
        profile = dict(DEFAULT_PROFILE, first_name="Example", last_name="Applicant", email=self.email,
                       phone="0000000000", experience_level="fresher", role="owner", user_id=uid)
        self.assertEqual(self.client.put("/api/profile", headers=h, json=profile, base_url=ORIGIN).status_code, 200)
        self.assertEqual(self.client.post("/api/start", json={"role":"owner"}, headers=h, base_url=ORIGIN).status_code, 409)
        self.auth.set_owner(uid, True)
        self.assertEqual(self.client.get("/api/settings", base_url=ORIGIN).status_code, 401)
        self.assertEqual(self.client.get("/api/events", base_url=ORIGIN).status_code, 401)
        self.login()
        self.assertEqual(self.client.get("/api/linkedin/status", base_url=ORIGIN).status_code, 200)
        other = self.auth.authenticate("owner@example.invalid", self.password)
        with self.assertRaises(ValueError):
            self.auth.set_owner(other, True)
        self.assertEqual(form.get("/api/linkedin/status", base_url=ORIGIN).status_code, 200)
        self.assertIsNone(form.get("/api/settings", base_url=ORIGIN).json["account"]["generation"])
        with self.auth.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM browser_owner WHERE user_id=?", (other,)).fetchone())
        self.auth.set_owner(uid, False)
        self.assertEqual(self.client.get("/api/events", base_url=ORIGIN).status_code, 401)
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
            self.assertEqual(self.client.post("/api/start", base_url=ORIGIN, headers=h).status_code, 400)
            with patch("getpass.getpass", return_value=self.password):
                change_owner(self.app, self.email, True)
            self.login()
            change_owner(self.app, self.email, False)
            self.assertEqual(self.client.get("/api/events", base_url=ORIGIN).status_code, 401)

    def start_companion(self, client, headers, name):
        root = self.auth.path.parent.parent / ("pc-" + name)
        worker = self.app.test_client()
        cookie = client.get_cookie("__Host-job_agent_demo", domain=HOST)
        worker.set_cookie(cookie.key, cookie.value, domain=HOST)
        ready = Event()
        stop = Event()
        errors = []
        command = [sys.executable, "-B", "-u", str(Path(__file__).with_name("test_frontend.py")), "--worker"]

        def sync(packet):
            response = worker.post("/api/desktop/sync", base_url=ORIGIN, json=packet, headers=headers)
            if response.status_code == 401:
                raise ConnectionError
            self.assertEqual(response.status_code, 200, response.text[:200])
            return response.json

        def serve():
            try:
                while not stop.is_set():
                    poll_once(sync, root, command)
                    ready.set()
                    stop.wait(.1)
            except ConnectionError:
                return
            except Exception as exc:
                errors.append(exc)

        service = Thread(target=serve, daemon=True)
        service.start()
        self.addCleanup(self.assertEqual, errors, [])
        self.addCleanup(service.join, 10)
        self.addCleanup(stop.set)
        self.addCleanup(self.app.extensions["close_workers"])
        self.assertTrue(ready.wait(5), errors)
        return root

    def test_two_applicants_desktop_workflow(self):
        from test_backend import write_demo_resume
        from test_frontend import PROFILE
        uid = self.auth.authenticate(self.email, self.password)
        h = {**self.login(), "X-Companion-ID": "a"*64}
        other = self.app.test_client()
        form = other.get("/register", base_url=ORIGIN)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', form.text)[1]
        self.assertEqual(other.post("/register", base_url=ORIGIN, data=dict(
            full_name="Alex Example", email="alex@example.invalid", password=self.password,
            csrf_token=csrf, role="owner")).status_code, 303)
        page = other.get("/", base_url=ORIGIN)
        h2 = {**h, "X-CSRF-Token": re.search(r'name="csrf-token" content="([^"]+)"', page.text)[1],
              "X-Companion-ID": "b"*64}
        uid2 = self.auth.authenticate("alex@example.invalid", self.password)
        with self.auth.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM browser_owner").fetchone()[0], 0)
        def post(path, **data):
            return self.client.post(path, base_url=ORIGIN, headers=h, json=data)
        self.assertEqual(post("/api/linkedin/connect").status_code, 503)
        queue = DesktopQueue(self.auth)
        root = self.start_companion(self.client, h, "one")
        root2 = self.start_companion(other, h2, "two")
        (root2 / uid2 / "mock-linkedin.json").write_text(json.dumps({"identity":"alex","name":"Alex Example"}))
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
        self.assertTrue((root / uid / "chromium" / info["generation"] / "mock-session").is_file())
        self.assertFalse(dashboard.accounts.sessions.exists())
        self.assertFalse((root2 / uid).exists())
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
        snapshot = self.client.get("/api/events", base_url=ORIGIN).json
        self.assertEqual(snapshot["status"], "review_required")
        self.assertIn("Fixture applicant: Demo", str(snapshot["logs"]))
        second = other.get("/api/events?user_id=" + uid, base_url=ORIGIN).json
        self.assertTrue(second["account"]["desktop_busy"])
        self.assertNotIn("Demo", str(second))
        self.assertEqual(second["stats"]["attempts"], 0)
        self.assertIsNone(other.get("/api/settings", base_url=ORIGIN).json["resume"])
        for path in ("/api/linkedin/connect", "/api/stop"):
            self.assertEqual(other.post(path, json={"user_id":uid}, headers=h2, base_url=ORIGIN).status_code, 409)
        action = {"id": run.process.ident, "result": 0, "events":[{"kind":"log", "text":"foreign"}]}
        self.assertEqual(other.post("/api/desktop/sync", headers=h2, base_url=ORIGIN, json=action).json, {"stop":True})
        self.assertEqual(self.client.post("/api/desktop/sync", headers={**h, "X-Companion-ID":"c"*64},
                                          base_url=ORIGIN, json=action).status_code, 403)
        self.assertTrue(run.active())
        self.assertNotIn("foreign", str(run.logs))
        self.assertEqual(post("/api/stop").status_code, 202)
        wait_for(lambda: not run.active())
        self.assertEqual(run.status, "stopped")
        self.assertEqual(run.stats["submitted"], 0)
        self.assertEqual(post("/api/start").status_code, 202)
        wait_for(lambda: run.status == "review_required")
        # Session expiry must stop even a blocked child and release the slot.
        with self.auth.connect() as db:
            db.execute("UPDATE web_sessions SET expires_at=0 WHERE user_id=?", (uid,))
        wait_for(lambda: not run.active())
        self.assertEqual(self.client.get("/api/events", base_url=ORIGIN).status_code, 401)
        self.assertEqual(run.stats["submitted"], 0)
        with self.assertRaises(DesktopUnavailable):
            queue.enqueue(uid, "expired", "connect", info["generation"], None)

        self.assertEqual(other.post("/api/linkedin/connect", base_url=ORIGIN, headers=h2, json={}).status_code, 202)
        second_run = self.app.extensions["user_dashboard"](uid2).runs
        with second_run.changed:
            self.assertTrue(second_run.changed.wait_for(lambda: not second_run.active(), 15), list(second_run.logs))
        second_info = other.get("/api/linkedin/status", base_url=ORIGIN).json["account"]
        self.assertEqual(second_info["name"], "Alex Example")
        self.assertNotEqual(second_info["generation"], info["generation"])
        profile2 = root2 / uid2 / "chromium" / second_info["generation"]
        self.assertEqual((profile2 / "mock-session").read_text(), "alex")
        self.assertFalse((root / uid2).exists())
        self.assertEqual(dashboard.accounts.current()["identity"], "demo-profile")
        self.assertEqual(other.put("/api/profile", base_url=ORIGIN, headers=h2, json={
            **PROFILE, "first_name":"Alex", "last_name":"Example", "email":"alex@example.invalid"}).status_code, 200)
        from test_frontend import resume_with_text
        alex = resume_with_text(pdf.read_bytes(), "Alex Example Python SQL")
        self.assertEqual(other.post("/api/resume", base_url=ORIGIN, headers=h2,
            data={"resume": (io.BytesIO(alex), "Alex Resume.pdf")}).status_code, 200)
        for generation, status in ((info["generation"], 409), (second_info["generation"], 200)):
            response = other.post("/api/linkedin/confirm", base_url=ORIGIN, headers=h2,
                                  json={"confirmed":True, "generation":generation})
            self.assertEqual(response.status_code, status)
        self.assertEqual(other.post("/api/start", base_url=ORIGIN, headers=h2,
                                    json={"user_id":uid,"resume":str(pdf)}).status_code, 202)
        with second_run.changed:
            self.assertTrue(second_run.changed.wait_for(lambda: not second_run.active(), 18), list(second_run.logs))
        snapshot = other.get("/api/events", base_url=ORIGIN).json
        self.assertEqual(snapshot["status"], "completed", snapshot["logs"])
        self.assertEqual(snapshot["stats"]["submitted"], 1)
        self.assertIn("Fixture applicant: Alex", str(snapshot["logs"]))
        self.assertNotIn("Demo", str(snapshot["logs"]))
        self.assertNotIn("Alex", str(run.logs))
        self.assertEqual(run.stats["submitted"], 0)
        self.assertEqual(other.post("/api/linkedin/disconnect", base_url=ORIGIN, headers=h2, json={}).status_code, 200)
        for _ in range(40):
            if not profile2.exists():
                break
            time.sleep(.1)
        self.assertFalse(profile2.exists())

    def test_worker_rejects_mismatched_sessions_and_abandoned_commands(self):
        queue = DesktopQueue(self.auth)
        uid = self.auth.authenticate(self.email, self.password)
        other = self.auth.register("Other user", "other@example.invalid", self.password)
        token, token2 = self.auth.issue(uid), self.auth.issue(uid)
        device = "d"*64
        queue.sync(uid, token, device, {})
        for account, login in ((other, token), (uid, token2)):
            with self.assertRaises(DesktopUnavailable):
                queue.enqueue(account, login, "connect", None, None)
        job = queue.enqueue(uid, token, "connect", None, None)
        self.assertNotIn("id", queue.sync(uid, token2, device, {}))
        self.assertEqual(queue.sync(uid, token, device, {})["id"], job.ident)
        for packet in ({}, {"id":job.ident, "command":"other"}, {"id":"forged"},
                       {"id":job.ident, "events":[{"kind":"linkedin_verified","generation":"foreign"}]}):
            with self.assertRaises(InvalidPacket):
                queue.sync(uid, token, device, packet)
        with self.auth.connect() as db:
            db.execute("UPDATE desktop_jobs SET client_seen=0")
        self.assertEqual(queue.sync(uid, token, device, {"id":job.ident}), {"stop":True})
        self.assertEqual(list(job.lines()), [])
        self.assertEqual(job.result, 1)
        self.auth.revoke(token)
        with self.assertRaises(InvalidPacket):
            queue.sync(uid, token, device, {})

    def test_companion_download_is_self_contained(self):
        self.login()
        response = self.client.get("/api/desktop/download", base_url=ORIGIN)
        with zipfile.ZipFile(io.BytesIO(response.data)) as package, tempfile.TemporaryDirectory() as temp:
            self.assertTrue(all(Path(name).name == name and (name.endswith(".py") or name in {"requirements.txt", "COMPANION.md", "Start Job Agent.bat"})
                                for name in package.namelist()))
            for name in ("proxy_manager.py", "browser_selection.py", "browser_accounts.py", "companion.py", "frontend_runner.py", "applier.py", "desktop_app.py", "Start Job Agent.bat", "COMPANION.md"):
                self.assertEqual(package.read(name), Path(__file__).with_name(name).read_bytes())
            self.assertIn(b"--browser edge", package.read("COMPANION.md"))
            self.assertIn(b"playwright", package.read("requirements.txt"))
            self.assertIn(b"requests[socks]", package.read("requirements.txt"))
            launcher = package.read("Start Job Agent.bat")
            self.assertIn(b"-m pip install -r requirements.txt", launcher)
            self.assertIn(b"-B desktop_app.py", launcher)
            self.assertIn(b"Start Job Agent.bat", package.read("COMPANION.md"))
            self.assertNotIn("frontend_server.py", package.namelist())
            package.extractall(temp)
            subprocess.run([sys.executable, "-B", "-c", "import companion, frontend_runner"], cwd=temp, check=True)
            cli = subprocess.run([sys.executable, "-B", "companion.py", "--help"], cwd=temp,
                                 check=True, capture_output=True, text=True)
            self.assertIn("--browser", cli.stdout)
            self.assertIn("--setup-tor", cli.stdout)

    def test_installer_only_offered_after_release(self):
        # The ZIP is now the sole visible distribution, even if the old EXE release is configured.
        self.login()
        for release in ("", "https://example.invalid", "companion-v1.0.0"):
            with patch.dict(os.environ, JOB_AGENT_COMPANION_RELEASE=release):
                html = self.client.get("/", base_url=ORIGIN).text
                self.assertIn('<details class="companion-setup" id="companion-setup">', html)
                self.assertIn('href="/api/desktop/download"', html)
                self.assertIn("Download companion ZIP", html)
                self.assertIn("Start Job Agent.bat", html)
                self.assertNotIn("py -m venv", html)
                self.assertNotIn("jobagent://open", html)
                self.assertNotIn("JobAgentSetup.exe", html)
                self.assertNotIn("Optional Windows installer", html)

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
        self.assertEqual(new_account.post("/api/start", base_url=ORIGIN).status_code, 403)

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

    def test_companion_https_dashboard_and_logout(self):
        server = make_server("127.0.0.1", 0, self.app, threaded=True, ssl_context="adhoc")
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        host = f"127.0.0.1:{server.server_port}"
        origin = "https://" + host
        self.app.config["TRUSTED_HOSTS"] = ["127.0.0.1"]
        with (patch("public_demo.HOST", host), patch("public_demo.ORIGIN", origin),
              patch("frontend_server.ORIGIN", origin), sync_playwright() as playwright):
            preference = "edge" if os.environ.get("JOB_AGENT_TEST_INSTALLED_BROWSERS") == "1" else "auto"
            browser = launch_browser(playwright, self.auth.path.parent / "test-pc", preference=preference, headless=True)
            try:
                page = browser.new_page(ignore_https_errors=True)
                page.goto(origin + "/login")
                page.get_by_label("Email address").fill(self.email)
                page.get_by_label("Password", exact=True).fill(self.password)
                page.get_by_role("button", name="Sign in").click()
                expect(page).to_have_url(origin + "/")
                network = PersonalNetwork()
                sync = session_transport(page, origin, network)
                uid = sync({})["user_id"]
                network.pair(self.auth.path.parent / "test-pc" / uid)
                expect(page.locator("#network-settings")).to_be_hidden()
                expect(page.locator("#open-job-agent")).to_have_count(0)
                expect(page.locator("#download-job-agent")).to_be_hidden()
                page.locator("#companion-setup summary").click()
                expect(page.locator("#download-job-agent")).to_be_visible()
                expect(page.locator("#download-job-agent")).to_have_attribute("href", "/api/desktop/download")
                page.locator("#companion-setup summary").click()
                expect(page.locator("#download-job-agent")).to_be_hidden()
                expect(page.locator("#personal-network")).to_contain_text("Direct mode")
                with patch("proxy_manager.service_status", return_value="not installed"):
                    network.handle({"action":"save", "tor":True, "autostart":False})
                    expect(page.locator("#personal-network")).to_contain_text("Tor required")
                    expect(page.locator("#personal-network")).to_contain_text("Unverified")
                    self.assertTrue(network.health.enabled)
                    expect(page.locator("#linkedin-connect")).to_be_disabled()
                # Simulate a service becoming available and then disappearing
                # between the dashboard check and the user's Connect request.
                with (patch("proxy_manager.service_status", return_value="listening") as service,
                      patch("proxy_manager.ProxyManager.is_tor", return_value=True) as check):
                    network.handle({"action":"save", "tor":True, "autostart":True})
                    expect(page.locator("#personal-network")).to_contain_text("Tor exit verified")
                    expect(page.locator("#linkedin-connect")).to_be_enabled()
                    service.return_value = "access denied"
                    page.locator("#linkedin-connect").click()
                    expect(page.locator("#linkedin-status")).to_have_text("Connecting")
                    with patch("companion.prepare", side_effect=AssertionError("Unverified launch")):
                        poll_once(sync, self.auth.path.parent / "test-pc", network=network)
                    service.assert_called_with(True)
                    expect(page.locator("#log-lines")).to_contain_text("No direct connection was attempted")
                    expect(page.locator("#linkedin-status")).to_have_text("Disconnected")
                    service.return_value = "listening"
                    network.handle({"action":"verify"})
                    expect(page.locator("#personal-network")).to_contain_text("Tor exit verified")
                    page.locator("#linkedin-connect").click()
                    expect(page.locator("#linkedin-status")).to_have_text("Connecting")
                    packet = sync({})
                    check.reset_mock()
                    self.assertTrue(tor_ready(packet["id"], network.health, sync))
                    check.assert_called_once()
                    sync({"id": packet["id"], "result": 1})
                    expect(page.locator("#log-lines")).to_contain_text("Tor exit verified")
                    expect(page.locator("#linkedin-status")).to_have_text("Disconnected")
                    network.handle({"action":"save", "tor":False, "autostart":False})
                    expect(page.locator("#personal-network")).to_contain_text("Direct mode")
                self.assertFalse(network.health.enabled)
                expect(page.locator("#linkedin-connect")).to_be_enabled()
                page.locator("#linkedin-connect").click()
                expect(page.locator("#linkedin-status")).to_have_text("Connecting")
                packet = sync({})
                self.assertEqual(packet["mode"], "connect")
                self.assertNotIn("profile", packet)
                sync({"id":packet["id"], "result":0, "events":[{"kind":"linkedin_verified",
                      "generation":packet["generation"], "identity":"test-person", "name":"Test Person"}]})
                expect(page.locator("#linkedin-name")).to_have_text("Test Person")
                page.get_by_role("button", name="Sign out").click()
                expect(page).to_have_url(origin + "/login")
                page.wait_for_load_state("load")
                with self.assertRaises(ConnectionError):
                    sync({})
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
                expect(page.locator("#start-agent")).to_be_visible()
                expect(page.locator("#start-agent")).to_be_disabled()
                expect(page.locator("#linkedin-connect")).to_be_visible()
                expect(page.locator("#linkedin-connect")).to_be_disabled()
                page.locator("#local-demo summary").click()
                page.locator("#demo-start").click()
                expect(page.locator("#demo-form fieldset input")).to_have_value("Example City")
                card = page.locator("#demo-question")
                card.get_by_role("textbox").fill("Yes")
                card.get_by_role("button", name="Approve answer").click()
                page.locator("#demo-form button[type=submit]").click()
                expect(page.locator("#demo-review")).to_contain_text("Example City")
                self.assertFalse(any(path.startswith("/api/linkedin/") or path in {
                    "/api/start", "/api/desktop/sync"} for path in paths))
                self.assertIn("/api/events", paths)
            finally:
                browser.close()
