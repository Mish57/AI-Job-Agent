"""Loopback-only Flask dashboard for the existing LinkedIn application agent."""
import atexit
import json
import os
import re
import shutil
import zipfile
from io import BytesIO
import socket
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from collections import deque
from contextlib import closing
from datetime import timedelta
from pathlib import Path, PureWindowsPath
from threading import Condition, RLock, Thread, Timer
from unicodedata import normalize

from flask import Flask, Response, g, jsonify, render_template, request, session, send_file
from llm_engine import load_project_environment
from proxy_manager import NetworkHealth, flag
from public_demo import HOST as DEMO_HOST, ORIGIN, install_demo_policy
from desktop_worker import DesktopJob, DesktopQueue, DesktopUnavailable, InvalidPacket
from ai_routes import ai
from applicant_context import database, knowledge
from compatibility import assess
from werkzeug.exceptions import RequestEntityTooLarge

from applier import JobApplier, MAX_RESUME_BYTES
from browser_accounts import LOGIN_TIMEOUT_SECONDS
from dashboard_auth import SESSION_SECONDS, AuthStore, install_auth
from job_context import (
    MISSING_METADATA, REVIEWED_LETTER_FILE, DashboardResumeAnalyzer, UnreadableResume,
    job_skill_match, reviewed_letter_draft,
)
from user_storage import AccountStore, BrowserBusy, end_process, applicant_fingerprint, private_directory, read_json, write_json

ROOT = Path(__file__).resolve().parent
DEFAULT_PROFILE = {
    "first_name": "", "last_name": "", "email": "", "phone": "", "cover_letter": "",
    "role": "Data Scientist", "location": "India", "experience_level": "",
    "total_years": "", "domains": [],
}
STATS = {"attempts": 0, "submitted": 0, "failed": 0, "review_required": 0}


def validate_profile(data):
    if not isinstance(data, dict):
        raise ValueError("Enter your profile details.")

    def read_text(key, label, maximum=160, required=True):
        value = data.get(key, "")
        if not isinstance(value, str) or len(value) > maximum:
            raise ValueError(f"{label} must be at most {maximum} characters.")
        value = value.strip()
        if required and not value:
            raise ValueError(f"Enter {label.lower()}.")
        return value

    def read_years(value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,4})?", value):
            raise ValueError("Enter verified years as a non-negative number, such as 0 or 1.5.")
        return value

    profile = {
        "first_name": read_text("first_name", "First name"),
        "last_name": read_text("last_name", "Last name"),
        "email": read_text("email", "Email address", 254),
        "phone": read_text("phone", "Phone number", 40),
        "cover_letter": read_text("cover_letter", "Cover letter", 12000, required=False),
        "role": read_text("role", "Target job role"),
        "location": read_text("location", "Job location"),
        "experience_level": read_text("experience_level", "Experience level", 20),
    }
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", profile["email"]):
        raise ValueError("Enter a valid email address.")
    if profile["experience_level"] not in {"fresher", "experienced"}:
        raise ValueError("Choose Fresher or Experienced.")

    total = data.get("total_years", "")
    profile["total_years"] = "" if total == "" else read_years(total)
    rows = data.get("domains", [])
    if not isinstance(rows, list) or len(rows) > 40:
        raise ValueError("Enter up to 40 experience domains.")
    domains = {}
    for row in rows:
        name = row.get("domain", "") if isinstance(row, dict) else ""
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ValueError("Enter a domain name of up to 120 characters for each experience entry.")
        name = " ".join(name.split())
        key = normalize("NFKC", name).casefold()
        if key in domains:
            raise ValueError(f"Enter {name} only once.")
        domains[key] = {"domain": name, "years": read_years(row.get("years"))}
    profile["domains"] = list(domains.values())
    if profile["experience_level"] == "fresher":
        reported = [profile["total_years"], *(row["years"] for row in profile["domains"])]
        if any(re.search(r"[1-9]", years) for years in reported):
            raise ValueError("A fresher profile requires zero professional experience.")
        profile["total_years"] = "0"
    return profile


class Settings:
    def __init__(self, directory, default_resume):
        self.directory = directory
        self.default_resume = default_resume
        self.path = directory / "settings.json"
        self.lock = RLock()

    def load(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def save(self, settings):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.directory, delete=False,
            ) as pending:
                path = Path(pending.name)
                json.dump(settings, pending, ensure_ascii=False, indent=2)
            path.replace(self.path)
        finally:
            if path is not None:
                path.unlink(missing_ok=True)

    def resume_path(self, settings):
        record = settings.get("resume")
        if record:
            return self.directory / "resumes" / record["id"] / record["name"]
        return self.default_resume

    def upload(self, settings, name, contents, profile):
        record = {"id": uuid.uuid4().hex, "name": name}
        updated = {**settings, "resume": record}
        path = self.resume_path(updated)
        path.parent.mkdir(mode=0o700, parents=True)
        try:
            path.write_bytes(contents)
            JobApplier._validate_resume(path, profile)
            self.save(updated)
        except Exception:
            shutil.rmtree(path.parent, ignore_errors=True)
            raise
        if settings.get("resume"):
            shutil.rmtree(self.resume_path(settings).parent, ignore_errors=True)


class ResumeToolError(ValueError):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def analyze_saved_resume(settings, data):
    if not data.get("resume"):
        raise ResumeToolError("Upload a PDF resume before continuing.", 404)
    resume = settings.resume_path(data)
    try:
        if resume.suffix.lower() != ".pdf" or resume.stat().st_size >= MAX_RESUME_BYTES:
            raise ResumeToolError("Upload a PDF resume smaller than 2 MB before analyzing it.", 422)
        with resume.open("rb") as pdf:
            if pdf.read(5) != b"%PDF-":
                raise ResumeToolError("The saved file is not a valid PDF. Upload it again.", 422)
        analyzer = DashboardResumeAnalyzer(resume)
        return resume, analyzer, analyzer.analyze()
    except FileNotFoundError as error:
        raise ResumeToolError("The saved resume is missing. Upload a PDF resume to continue.", 404) from error
    except UnreadableResume as error:
        raise ResumeToolError(str(error), 422) from error
    except OSError as error:
        raise ResumeToolError("Could not open the saved PDF. Upload the resume again.", 422) from error


def job_tool_details(data, needs_company=False):
    data = data if isinstance(data, dict) else {}

    def text(key, label, limit, required=False):
        value = data.get(key, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ResumeToolError(f"Enter a {label} of up to {limit:,} characters.", 400)
        if required and not value.strip():
            raise ResumeToolError(f"Enter a {label}.", 400)
        return value.strip()

    return (
        " ".join(text("company", "company name", 160, required=needs_company).split()),
        " ".join(text("title", "job title", 160, required=needs_company).split()),
        text("description", "job description", 20000, required=True),
    )


class AgentRun:
    def __init__(self, command, directory, accounts):
        self.command = command
        self.directory = directory
        self.accounts = accounts
        self.state_path = directory / "last-run.json"
        previous = read_json(self.state_path)
        self.changed = Condition()
        self.process = None
        self.reader = None
        self.status = previous.get("status", "stopped")
        self.stats = {**STATS, **previous.get("stats", {})}
        self.logs = deque(previous.get("logs", []), maxlen=500)
        self.run_id = previous.get("run_id", 0)
        self.log_id = self.logs[-1]["id"] if self.logs else 0
        self.version = 0
        self.attempt = None
        self.current_job = None
        self.ai_activity = None
        self.letter_path = None
        self.mode = None
        self.generation = None
        self.stop_requested = False
        self.connection_verified = False
        self.connection_timed_out = False
        self.connect_watchdog = None
        self.stream_id = uuid.uuid4().hex

    def _notify(self):
        self.version += 1
        self.changed.notify_all()

    def _log(self, line):
        self.log_id += 1
        self.logs.append({"id": self.log_id, "text": line})

    def active(self):
        with self.changed:
            return self.process is not None

    def refresh(self):
        with self.changed:
            self._notify()

    def connecting(self):
        with self.changed:
            return self.mode == "connect"

    def start(self, profile, resume, generation, **transport):
        self._launch("agent", generation, profile, resume, **transport)

    def connect_account(self, generation, **transport):
        self._launch("connect", generation, **transport)

    def _launch(self, mode, generation, profile=None, resume=None, desktop=None, token=None):
        if self.command is None and desktop is None:
            raise RuntimeError("A personal companion is required for remote automation.")
        with self.changed:
            if self.process is not None:
                raise RuntimeError("The agent is already active.")
            cache = None
            process = None
            try:
                payload = {"mode": mode, "generation": generation, "user_directory": str(self.directory)}
                if resume:
                    cache = tempfile.TemporaryDirectory(prefix="resume-", dir=self.directory)
                    resume_path = Path(cache.name) / resume["name"]
                    resume_path.write_bytes(resume["buffer"])
                    payload.update(profile=profile, resume_path=str(resume_path))
                if desktop is not None:
                    snapshot = str(resume_path.relative_to(self.directory)) if resume else None
                    process = desktop.enqueue(self.directory.name, token, mode, generation, snapshot, profile)
                    generation = process.generation
                else:
                    worker_env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
                    worker_env.pop("LINKEDIN_AGENT_SECRET_KEY", None)
                    worker_env.pop("JOB_AGENT_DEMO_SECRET_KEY", None)
                    process = subprocess.Popen(
                        self.command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                        env=worker_env,
                        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                        start_new_session=os.name != "nt",
                    )
                    process.stdin.write(json.dumps(payload) + "\n")
                    process.stdin.flush()
            except (OSError, ValueError, RuntimeError, sqlite3.Error):
                if process is not None:
                    self._end_process(process)
                    process.stdin.close()
                    process.stdout.close()
                if cache:
                    cache.cleanup()
                raise
            self.process = process
            self.mode = mode
            self.generation = generation
            self.stop_requested = False
            self.connection_verified = False
            self.connection_timed_out = False
            if mode == "connect":
                self.connect_watchdog = Timer(LOGIN_TIMEOUT_SECONDS + 90, self._expire_connection, args=(process,))
                self.connect_watchdog.daemon = True
                self.connect_watchdog.start()
            if mode == "agent":
                self.run_id += 1
                self.stats = STATS.copy()
                self.logs.clear()
                self.attempt = None
                self.current_job = None
                self.letter_path = Path(cache.name) / REVIEWED_LETTER_FILE
                self.status = "running"
            self.reader = Thread(target=self._read, args=(process, cache), daemon=True)
            self.reader.start()
            self._notify()

    def _expire_connection(self, process):
        with self.changed:
            if self.process is not process or self.mode != "connect":
                return
            self.connection_timed_out = True
            self._log("LinkedIn connection worker exceeded its deadline. Closing the browser.")
            self._notify()
            self.stop()

    def _event(self, event):
        kind = event.get("kind")
        if kind == "log":
            line = event.get("text", "")
            self._log(line)
            if self.attempt is not None:
                line = line.lstrip()
                if line.startswith("📊 Status: REVIEW REQUIRED") and not self.attempt["review"]:
                    self.stats["review_required"] += 1
                    self.attempt["review"] = True
                    if self.status != "stopping":
                        self.status = "review_required"
                        self.current_job["status"] = "Review required"
                elif line.startswith("📊 Status: FAILED"):
                    self.attempt["failed"] = True
                elif line.startswith("📊 Status: SKIPPED"):
                    self.attempt["skipped"] = True
        elif kind == "attempt_started" and self.mode == "agent" and self.attempt is None:
            self.stats["attempts"] += 1
            self.attempt = {"id": event.get("attempt_id"), "review": False, "failed": False, "skipped": False}
            self.current_job = {
                "attempt_id": self.attempt["id"], "status": "Opening application",
                "message": "Waiting for the selected job in your browser.", "letter_state": "waiting",
            }
        elif (kind in {"job_context", "job_letter", "screening_review"} and self.attempt is not None and not self.stop_requested
              and self.attempt["id"] and event.get("attempt_id") == self.attempt["id"]):
            self._update_current_job(kind, event)
        elif (kind == "attempt_finished" and self.attempt is not None
              and event.get("attempt_id") == self.attempt["id"]):
            if event.get("submitted"):
                self.stats["submitted"] += 1
                status = "Submitted"
            elif event.get("error") or self.attempt["failed"] or not (self.attempt["review"] or self.attempt["skipped"]):
                self.stats["failed"] += 1
                status = "Failed"
            else:
                status = "Skipped" if self.attempt["skipped"] else "Finished without submission"
            self._finish_current_job("Stopped" if self.stop_requested else status)
            self.attempt = None
            if self.status != "stopping":
                self.status = "running"
        elif kind == "linkedin_verified" and self.mode == "connect" and not self.stop_requested:
            identity = event.get("identity")
            if (event.get("generation") == self.generation and isinstance(identity, str)
                    and re.fullmatch(r"[a-z0-9_%.-]+", identity)
                    and self.accounts.current().get("generation") == self.generation):
                name = event.get("name")
                self.accounts.verified(self.generation, identity, name[:120] if isinstance(name, str) else None)
                saved = self.accounts.current()
                self.connection_verified = saved.get("generation") == self.generation and saved.get("identity") == identity
                if self.connection_verified:
                    self._log("Verified LinkedIn profile saved for this dashboard user.")
            else:
                self._log("LinkedIn verification did not match the active connection attempt.")
        elif kind == "linkedin_invalid" and self.mode == "agent":
            self.accounts.invalidate(self.generation)
        self._notify()

    def _update_current_job(self, kind, event):
        current = self.current_job
        if kind == "screening_review":
            current["screening_open"] = True
            current["screening_questions"] = event.get("questions", [])
        elif kind == "job_context" and current["status"] == "Opening application":
            current.update(status="Filling application", letter_state="waiting" if event.get("draft") else "unavailable", **{
                key: event.get(key) for key in ("job", "match", "draft", "message", "match_note", "letter_note","assessment")
            })
        elif kind == "job_letter":
            state = event.get("state")
            previous = current["letter_state"]
            if (state in {"waiting", "ready", "unavailable"} and previous == "waiting"
                    or state in {"filled", "unavailable"} and previous == "queued"):
                current.update(letter_state=state, letter_note=event.get("message"))

    def _finish_current_job(self, status):
        current = self.current_job
        if current is None:
            return
        current["screening_open"] = False
        current["status"] = status
        if current["message"] == "Waiting for the selected job in your browser.":
            current["message"] = MISSING_METADATA
        if current["letter_state"] in {"waiting", "ready", "queued"}:
            current.update(letter_state="unavailable", letter_note="This application is no longer open for transfer.")

    def queue_cover_letter(self, data):
        with self.changed:
            job = self.current_job
            if (self.mode != "agent" or self.status != "review_required" or self.stop_requested
                    or self.attempt is None or not job
                    or job["letter_state"] != "ready" or not job.get("draft")
                    or data.get("run_id") != self.run_id or data.get("attempt_id") != job["attempt_id"]
                    or data.get("job_id") != job["job"]["id"]):
                return False
            write_json(self.letter_path, {key: data[key] for key in ("attempt_id", "job_id", "letter")})
            job.update(letter_state="queued", letter_note="Waiting for the browser to verify and fill the field.")
            self._notify()
            return True

    def _read(self, process, cache):
        remote = isinstance(process, DesktopJob)
        try:
            with closing(process.lines()) if remote else process.stdout as lines:
                for raw in lines:
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        event = None
                    if not isinstance(event, dict) or "kind" not in event:
                        event = {"kind": "log", "text": raw.rstrip("\r\n")}
                    with self.changed:
                        try:
                            self._event(event)
                        except OSError:
                            self._log("The local account status could not be saved.")
                            self._notify()
        finally:
            exit_code = process.result if remote else process.wait()
            try:
                if not remote:
                    process.stdin.close()
                if cache:
                    cache.cleanup()
            finally:
                with self.changed:
                    if self.connect_watchdog:
                        self.connect_watchdog.cancel()
                        self.connect_watchdog = None
                    if self.mode == "agent":
                        if self.stop_requested:
                            self.status = "stopped"
                            self._log("Agent stopped.")
                        elif exit_code:
                            self.status = "failed"
                            if self.attempt is not None:
                                self.stats["failed"] += 1
                            self._log(f"Agent worker exited with code {exit_code}.")
                        else:
                            self.status = "completed"
                            self._log("Agent run completed.")
                        if self.attempt is not None:
                            self._finish_current_job("Stopped" if self.stop_requested else "Failed")
                    elif self.stop_requested:
                        self._log("LinkedIn sign-in closed.")
                    elif not self.connection_verified:
                        self._log("LinkedIn connection closed without a verified account. You can retry.")
                    self.attempt = None
                    self.letter_path = None
                    self.mode = None
                    self.generation = None
                    self.process = None
                    self.stop_requested = False
                    self.connection_verified = False
                    self.connection_timed_out = False
                    try:
                        write_json(self.state_path, {
                            "status": self.status, "run_id": self.run_id,
                            "stats": self.stats, "logs": list(self.logs),
                        })
                    except OSError:
                        self._log("The latest run could not be saved locally.")
                    self._notify()

    _end_process = staticmethod(end_process)

    def stop(self):
        with self.changed:
            if self.process is None:
                return False
            if not self.stop_requested:
                self.stop_requested = True
                if self.mode == "agent":
                    self.status = "stopping"
                    self._log("Stopping the agent…")
                self._notify()
                Thread(target=self._request_stop, args=(self.process,), daemon=True).start()
            return True

    def _request_stop(self, process):
        try:
            if isinstance(process, DesktopJob):
                process.cancel()
                return
            process.stdin.close()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._end_process(process)
        except (OSError, subprocess.TimeoutExpired) as error:
            with self.changed:
                if self.process is process:
                    self.stop_requested = False
                    if self.mode == "agent":
                        self.status = "review_required" if self.attempt and self.attempt["review"] else "running"
                    self._log(f"Could not stop the worker: {error}")
                    self._notify()

    def close(self):
        if self.stop() and self.reader is not None:
            self.reader.join(timeout=13)
        return not self.active()

    def snapshot(self, log_id=0):
        with self.changed:
            return {
                "run_id": self.run_id, "status": self.status, "stats": self.stats.copy(),
                "logs": [entry for entry in self.logs if entry["id"] > log_id],
                "current_job": self.current_job.copy() if self.current_job else None,
                "ai_activity": self.ai_activity,
            }

    def stream(self, authorized, account_info):
        version, run_id, log_id = -1, -1, 0
        while True:
            with self.changed:
                updated = self.changed.wait_for(lambda: self.version != version, timeout=15)
                if updated:
                    if self.run_id != run_id:
                        log_id = 0
                    version, run_id = self.version, self.run_id
                    payload = self.snapshot(log_id)
                    log_id = self.log_id
            if not authorized():
                return
            if updated:
                payload["account"] = account_info()
                yield f"data: {json.dumps(payload)}\n\n"
            else:
                yield ": keepalive\n\n"


class UserDashboard:
    def __init__(self, directory, command):
        private_directory(directory)
        self.settings = Settings(directory, directory / "resume.pdf")
        self.lock = self.settings.lock
        self.accounts = AccountStore(directory)
        self.runs = AgentRun(command, directory, self.accounts)

    def account_info(self):
        with self.runs.changed:
            busy = self.runs.mode == "connect"
            checking = busy and not self.runs.connection_verified and not self.runs.connection_timed_out
            account = self.accounts.display(self.settings.load().get("profile"), checking)
            return {**account, "worker_busy": busy, "revision": self.runs.version, "stream_id": self.runs.stream_id}

    def resume_ready(self, data):
        if "profile" not in data:
            return False
        try:
            JobApplier._validate_resume(self.settings.resume_path(data), data["profile"])
        except (ValueError, OSError):
            return False
        return True


def create_app(data_dir=None, worker_command=None, secret_key=None, *, public_demo=False):
    load_project_environment()
    key_name = "JOB_AGENT_DEMO_SECRET_KEY" if public_demo else "LINKEDIN_AGENT_SECRET_KEY"
    secret = secret_key or os.environ.get(key_name)
    if not secret or len(secret) < 32:
        raise RuntimeError(f"Set {key_name} to a persistent random secret of at least 32 characters.")
    if public_demo and (data_dir is not None or worker_command is not None
                        or secret == os.environ.get("LINKEDIN_AGENT_SECRET_KEY")):
        raise RuntimeError("The public dashboard requires its dedicated storage, worker policy and signing key.")
    app = Flask(__name__)
    app.extensions["backend_network"] = NetworkHealth(flag("JOB_AGENT_BACKEND_TOR"),
                                                      flag("JOB_AGENT_TOR_AUTOSTART"))
    app.register_blueprint(ai)
    app.config.update(
        SECRET_KEY=secret, PUBLIC_DEMO=public_demo, SESSION_COOKIE_SECURE=public_demo,
        SESSION_COOKIE_NAME="__Host-job_agent_demo" if public_demo else "job_agent_session", SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict", PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_SECONDS),
        SESSION_REFRESH_EACH_REQUEST=False, MAX_CONTENT_LENGTH=MAX_RESUME_BYTES + 65536,
        TRUSTED_HOSTS=[DEMO_HOST] if public_demo else ["127.0.0.1", "localhost"],
    )
    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    product = "LinkedInJobAgentDemo" if public_demo else "LinkedInJobAgent"
    directory = private_directory(Path(data_dir) if data_dir is not None else local_data / product / "accounts")
    auth = AuthStore(directory / "dashboard.sqlite3")
    if public_demo:
        command = None
        desktop = DesktopQueue(auth)
        install_demo_policy(app, auth)
    else:
        command = worker_command or [sys.executable, "-B", "-u", str(ROOT / "frontend_runner.py")]

        @app.before_request
        def reject_forwarded_local_requests():
            proxy_headers = ("Tailscale-Funnel-Request", "Forwarded", "X-Forwarded-Proto",
                             "X-Forwarded-Host", "X-Forwarded-For")
            if any(header in request.headers for header in proxy_headers):
                return "Private dashboard requires a direct local connection.", 403
    user_directories = private_directory(directory / "users")
    registry = {}
    registry_lock = RLock()

    def user_dashboard(user_id):
        with registry_lock:
            if user_id not in registry:
                registry[user_id] = UserDashboard(user_directories / user_id, command)
            return registry[user_id]

    def close_workers():
        with registry_lock:
            dashboards = list(registry.values())
        for dashboard in dashboards:
            dashboard.runs.close()

    app.extensions.update(dashboard_auth=auth, user_dashboard=user_dashboard, close_workers=close_workers)
    install_auth(app, auth, lambda: g.dashboard.runs.close())

    def desktop_transport():
        return {"desktop": desktop, "token": session["login"]} if public_demo else {}

    def visible_account():
        info = g.dashboard.account_info()
        if public_demo:
            info.update(desktop.status(session["login"]))
        return info

    @app.before_request
    def check_local_request():
        if request.path.startswith("/api/") and request.method in {"POST", "PUT", "DELETE"} and request.headers.get("X-Dashboard-Request") != "1":
            return jsonify(error="Open the dashboard to make changes."), 403
        if request.endpoint in {"static", "login", "register"} or not getattr(g, "user", None):
            return
        g.dashboard = user_dashboard(g.user["id"])
        if request.method in {"POST", "PUT", "DELETE"} and request.endpoint not in {
                "assistant.screen", "assistant.test_connection", "companion_sync"}:
            g.dashboard.lock.acquire()
            g.dashboard_lock = g.dashboard.lock
            if not auth.user(session.get("login")):
                return jsonify(error="Sign in to continue."), 401

    @app.teardown_request
    def unlock_dashboard(_error):
        lock = g.pop("dashboard_lock", None)
        if lock:
            lock.release()

    @app.after_request
    def protect_local_data(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin" if public_demo else "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        return response

    @app.errorhandler(RequestEntityTooLarge)
    def request_too_large(_error):
        return jsonify(error="The PDF must be smaller than 2 MB."), 413

    @app.errorhandler(BrowserBusy)
    def browser_in_use(error):
        return jsonify(error=str(error)), 409

    @app.errorhandler(DesktopUnavailable)
    def desktop_unavailable(error):
        return jsonify(error=str(error)), 503

    @app.errorhandler(ResumeToolError)
    def resume_tool_error(error):
        return jsonify(error=str(error)), error.status

    @app.errorhandler(OSError)
    def local_storage_error(_error):
        return jsonify(error="Could not access the local files or start the worker."), 500

    @app.get("/")
    def index():
        # Only opt in after publishing and checking this exact release. Never
        # render a configurable URL or redirect the user to an arbitrary host.
        released = public_demo and os.environ.get("JOB_AGENT_COMPANION_RELEASE") == "companion-v1.0.0"
        return render_template("index.html", current_user=g.user, installer_released=released)

    @app.get("/api/settings")
    def get_settings():
        dashboard = g.dashboard
        data = dashboard.settings.load()
        resume = dashboard.settings.resume_path(data)
        resume_exists = resume.is_file()
        return jsonify(profile=data.get("profile", DEFAULT_PROFILE), resume=resume.name if resume_exists else None,
                       resume_id=(data.get("resume") or {}).get("id") if resume_exists else None,
                       resume_valid=dashboard.resume_ready(data), account=visible_account())

    @app.put("/api/profile")
    def put_profile():
        try:
            profile = validate_profile(request.get_json(silent=True))
        except ValueError as error:
            return jsonify(error=str(error)), 400
        dashboard = g.dashboard
        data = {**dashboard.settings.load(), "profile": profile}
        dashboard.settings.save(data)
        dashboard.runs.refresh()
        return jsonify(message="Profile saved.", profile=profile, resume_valid=dashboard.resume_ready(data),
                       account=visible_account())

    @app.post("/api/resume")
    def post_resume():
        uploaded = request.files.get("resume")
        name = PureWindowsPath(uploaded.filename or "").name if uploaded is not None else ""
        if (not name or len(name) > 200 or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
                or re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\..*)?", name)):
            return jsonify(error="Choose a PDF with a valid filename."), 400
        if Path(name).suffix.lower() != ".pdf":
            return jsonify(error="Choose a PDF file."), 400
        settings = g.dashboard.settings
        data = settings.load()
        if "profile" not in data:
            return jsonify(error="Save your profile before uploading a resume."), 400
        try:
            settings.upload(data, name, uploaded.stream.read(MAX_RESUME_BYTES), data["profile"])
        except ValueError as error:
            return jsonify(error=str(error)), 400
        return jsonify(message="Resume saved.", resume=name, resume_valid=True, resume_id=settings.load()["resume"]["id"])

    @app.post("/api/resume/analysis")
    def analyze_resume():
        settings = g.dashboard.settings
        data = settings.load()
        if not data.get("resume"):
            return jsonify(error="Upload a PDF resume before analyzing it."), 404
        try:
            resume, analyzer, analysis = analyze_saved_resume(settings, data)
            extra = {}
            if request.args.get("structured") == "1":
                with database(settings.directory) as db:
                    consent = knowledge(db)["consent"]
                extra["suggestions"] = analyzer.extract_suggestions(consent, analysis)
            return jsonify(resume=resume.name, resume_id=data["resume"]["id"], skills=analysis["top_skills"],
                           roles=analysis["roles"], experience_level=analysis["experience_level"], **extra)
        except ResumeToolError:
            raise
        except Exception:
            app.logger.exception("Resume analysis failed.")
            return jsonify(error="Resume analysis failed. Try again."), 500

    @app.post("/api/cover-letter")
    def generate_cover_letter():
        company, title, description = job_tool_details(request.get_json(silent=True), needs_company=True)
        settings = g.dashboard.settings
        data = settings.load()
        if not data.get("profile"):
            raise ResumeToolError("Save your applicant profile before generating a cover letter.", 400)
        try:
            _, analyzer, analysis = analyze_saved_resume(settings, data)
            match = job_skill_match(analyzer, analysis, description)
            with database(settings.directory) as db:
                state = knowledge(db)
            letter = reviewed_letter_draft(data["profile"], company, title, description, match["matching_skills"],state)
            return jsonify(letter=letter, skills=analysis["top_skills"], resume_id=data["resume"]["id"])
        except ResumeToolError:
            raise
        except Exception:
            app.logger.exception("Cover letter generation failed.")
            return jsonify(error="Cover letter generation failed. Try again."), 500

    @app.post("/api/job-compatibility")
    def check_job_compatibility():
        _, _, description = job_tool_details(request.get_json(silent=True))
        settings = g.dashboard.settings
        data = settings.load()
        try:
            resume, analyzer, analysis = analyze_saved_resume(settings, data)
            match = job_skill_match(analyzer, analysis, description)
            if request.args.get("hybrid") == "1":
                with database(settings.directory) as db:
                    state = knowledge(db)
                match["assessment"] = assess(description,analysis["top_skills"],state["facts"],data.get("profile",{}),
                                             consent=state["consent"])
            return jsonify(resume=resume.name, resume_id=data["resume"]["id"], **match)
        except ResumeToolError:
            raise
        except Exception:
            app.logger.exception("Job compatibility check failed.")
            return jsonify(error="Job compatibility check failed. Try again."), 500

    @app.get("/api/network")
    def network_status():
        # Configuration is exclusively VM-local. No request can select a host or service.
        return jsonify(app.extensions["backend_network"].status())

    @app.post("/api/network/exit")
    def network_exit():
        if g.user["role"] != "owner":
            return jsonify(error="Only the administrator can request the backend exit IP."), 403
        ip = app.extensions["backend_network"].exit_ip()
        if not ip:
            return jsonify(error="No verified backend Tor exit is available."), 503
        return jsonify(ip=ip)

    if public_demo:
        @app.get("/api/desktop/download")
        def companion_download():
            # Explicit source allowlist. Never package settings, secrets or user data.
            archive = BytesIO()
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as package:
                for module in ("desktop_app", "companion", "browser_selection", "proxy_manager", "frontend_runner", "user_storage", "applier", "browser_accounts",
                               "applicant_context", "compatibility", "job_context", "searcher", "analyzer",
                               "cover_letter", "question_analyzer", "screening_memory", "llm_engine", "retrieval_engine"):
                    package.write(ROOT / (module + ".py"), module + ".py")
                package.write(ROOT / "COMPANION.md", "COMPANION.md")
                package.write(ROOT / "Start Job Agent.bat", "Start Job Agent.bat")
                package.writestr("requirements.txt", "playwright>=1.46\nplaywright-stealth>=2\nrequests[socks]\n"
                                                      "beautifulsoup4\nPyPDF2\npython-dotenv\n")
            archive.seek(0)
            return send_file(archive, as_attachment=True, download_name="JobAgentCompanion.zip")

        @app.post("/api/desktop/sync")
        def companion_sync():
            if request.headers.get("Origin") != ORIGIN:
                return jsonify(error="Invalid companion origin."), 403
            try:
                return jsonify(desktop.sync(g.user["id"], session["login"], request.headers.get("X-Companion-ID", ""),
                                            request.get_json(silent=True)))
            except InvalidPacket:
                return jsonify(error="Invalid browser session or workflow."), 403
            except ValueError:
                return jsonify(error="The application changed. Reconnect and confirm your profile."), 409

    @app.get("/api/linkedin/status")
    def linkedin_status():
        return jsonify(account=visible_account())

    @app.post("/api/linkedin/<action>")
    def manage_linkedin(action):
        dashboard = g.dashboard
        if action == "confirm":
            data = request.get_json(silent=True)
            if not isinstance(data, dict) or data.get("confirmed") is not True:
                return jsonify(error="Confirm that your saved applicant information matches this account."), 400
            if dashboard.runs.connecting() or not dashboard.accounts.confirm(
                data.get("generation"), dashboard.settings.load().get("profile"),
            ):
                return jsonify(error="Save your applicant profile and verify the current LinkedIn account first."), 409
            dashboard.runs.refresh()
            return jsonify(message="Applicant information confirmed.", account=visible_account())
        if action not in {"connect", "switch", "disconnect"}:
            return jsonify(error="Unknown LinkedIn account action."), 404
        if action == "connect":
            if dashboard.runs.active() or dashboard.accounts.current().get("identity"):
                return jsonify(error="Close the active worker or use Switch to change accounts."), 409
        elif not dashboard.runs.close():
            return jsonify(error="The active worker is still closing. Try the account action again shortly."), 409
        try:
            if public_demo and action != "disconnect":
                dashboard.runs.connect_account(None, **desktop_transport())
            else:
                generation = dashboard.accounts.replace(reconnect=action != "disconnect")
                if generation:
                    dashboard.runs.connect_account(generation)
        finally:
            dashboard.runs.refresh()
        if action == "disconnect":
            return jsonify(message="LinkedIn account disconnected.", account=visible_account())
        return jsonify(message="Sign in directly on LinkedIn in the browser window.", account=visible_account()), 202

    @app.post("/api/start")
    def start_agent():
        dashboard = g.dashboard
        if dashboard.runs.active():
            return jsonify(error="The agent or LinkedIn sign-in is already active."), 409
        data = dashboard.settings.load()
        if "profile" not in data:
            return jsonify(error="Save your profile before starting the agent."), 400
        profile = data["profile"]
        account = dashboard.accounts.current()
        if not account.get("identity"):
            return jsonify(error="Connect and verify your LinkedIn account before starting the agent."), 409
        if account.get("applicant_confirmation") != applicant_fingerprint(profile):
            return jsonify(error="Confirm that your saved applicant information matches your LinkedIn account."), 409
        try:
            resume = JobApplier._validate_resume(dashboard.settings.resume_path(data), profile)
            dashboard.runs.start(profile, resume, account["generation"], **desktop_transport())
        except ValueError as error:
            return jsonify(error=str(error)), 400
        return jsonify(message="Agent started."), 202

    @app.post("/api/stop")
    def stop_agent():
        if not g.dashboard.runs.stop():
            return jsonify(error="The agent is already stopped."), 409
        return jsonify(message="Stop requested."), 202

    @app.post("/api/current-job/cover-letter")
    def apply_current_cover_letter():
        data = request.get_json(silent=True)
        letter = data.get("letter") if isinstance(data, dict) else None
        if not isinstance(letter, str) or not letter.strip() or len(letter) > 12000 or data.get("reviewed") is not True:
            return jsonify(error="Review the job-specific letter before transferring it."), 400
        if not g.dashboard.runs.queue_cover_letter({**data, "letter": letter.strip()}):
            return jsonify(error="This application has changed or is no longer ready for a cover letter."), 409
        return jsonify(message="Reviewed letter sent to the worker."), 202

    @app.get("/api/events")
    def events():
        dashboard = g.dashboard
        token = session["login"]
        if public_demo:
            # Short snapshots keep Waitress threads available to other accounts.
            runs = dashboard.runs
            with runs.changed:
                same = (request.args.get("stream") == runs.stream_id
                        and request.args.get("run", type=int) == runs.run_id)
                snapshot = runs.snapshot(request.args.get("after", 0, type=int) if same else 0)
                snapshot["account"] = visible_account()
            return jsonify(snapshot)
        return Response(dashboard.runs.stream(lambda: bool(auth.user(token)), dashboard.account_info),
                        mimetype="text/event-stream")

    return app


if __name__ == "__main__":
    with socket.socket() as listener_check:
        listener_check.settimeout(1)
        if listener_check.connect_ex(("127.0.0.1", 5000)) == 0:
            sys.exit("Port 5000 already has a listener. Check its owner before restarting the dashboard.")
    try:
        dashboard = create_app()
    except RuntimeError as error:
        sys.exit(str(error))
    atexit.register(dashboard.extensions["close_workers"])
    dashboard.run(host="127.0.0.1", port=5000, threaded=True, use_reloader=False)
