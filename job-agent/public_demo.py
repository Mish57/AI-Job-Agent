"""Request policy for the public HTTPS dashboard."""
import math
from collections import deque
from threading import Lock
from time import monotonic

from flask import abort, request, session

HOST = "ai-job-agent-vm.tail89938f.ts.net"
ORIGIN = "https://" + HOST
OWNER_ENDPOINTS = frozenset({"linkedin_status", "manage_linkedin", "start_agent", "stop_agent",
                             "apply_current_cover_letter", "events"})
DEMO_ENDPOINTS = frozenset({
    "static", "login", "register", "logout", "index", "get_settings", "put_profile", "post_resume",
    "analyze_resume", "generate_cover_letter", "check_job_compatibility",
    "assistant.knowledge", "assistant.reuse_settings", "assistant.status",
    "assistant.test_connection", "assistant.screen", "assistant.approve",
    "assistant.memory", "assistant.edit_memory",
})


class LoginWindow:
    """Bound hash work per client, per account and across this single Waitress process."""
    def __init__(self):
        self.attempts = deque()
        self.lock = Lock()

    def retry_after(self, client, email):
        with self.lock:
            now = monotonic()
            while self.attempts and self.attempts[0][0] <= now - 300:
                self.attempts.popleft()
            by_client = [t for t, ip, _ in self.attempts if ip == client]
            by_email = [t for t, _, account in self.attempts if account == email]
            limits = []
            if len(by_client) >= 10:
                limits.append(by_client[0])
            if len(by_email) >= 5:
                limits.append(by_email[0])
            if len(self.attempts) >= 60:
                limits.append(self.attempts[0][0])
            if limits:
                return max(1, math.ceil(max(limits) + 300 - now))
            self.attempts.append((now, client, email))
            return 0


def install_demo_policy(app, auth):
    @app.before_request
    def require_demo_origin():
        # Waitress normalizes the scheme at the one trusted loopback proxy hop.
        if not request.is_secure or request.host.lower() not in {HOST, HOST + ":443"}:
            abort(400)
        if request.endpoint in OWNER_ENDPOINTS:
            user = auth.user(session.get("login"))
            if not user or user["role"] != "owner":
                abort(404)
        elif request.endpoint not in DEMO_ENDPOINTS:
            abort(404)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            if origin is not None and origin != ORIGIN:
                abort(403)

    @app.after_request
    def https_policy(response):
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response
