"""Local website accounts and revocable dashboard sessions."""
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from hashlib import sha256
from hmac import compare_digest

from flask import g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.exceptions import SecurityError
from werkzeug.security import check_password_hash, generate_password_hash
from public_demo import LoginWindow

SESSION_SECONDS = 7 * 24 * 60 * 60
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS web_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS browser_owner (
    slot INTEGER PRIMARY KEY CHECK(slot = 1),
    user_id TEXT NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE
);
"""


class AuthStore:
    def __init__(self, path):
        self.path = path
        self.dummy_hash = generate_password_hash(secrets.token_urlsafe(24), method="scrypt")
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("PRAGMA foreign_keys = ON")
                yield db
        finally:
            db.close()

    def register(self, full_name, email, password):
        if not 1 <= len(full_name) <= 100:
            raise ValueError("Enter a full name of up to 100 characters.")
        if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise ValueError("Enter a valid email address.")
        if not 12 <= len(password) <= 256:
            raise ValueError("Use a password with 12 to 256 characters.")
        user_id = uuid.uuid4().hex
        password_hash = generate_password_hash(password, method="scrypt")
        try:
            with self.connect() as db:
                db.execute("INSERT INTO users VALUES (?, ?, ?, ?, ?)",
                           (user_id, full_name, email, password_hash, int(time.time())))
        except sqlite3.IntegrityError as error:
            raise ValueError("A dashboard account already uses this email.") from error
        return user_id

    def authenticate(self, email, password):
        if len(email) > 254 or len(password) > 256:
            return None
        with self.connect() as db:
            user = db.execute("SELECT id, password_hash FROM users WHERE email = ?", (email,)).fetchone()
        if check_password_hash(user["password_hash"] if user else self.dummy_hash, password) and user:
            return user["id"]
        return None

    def issue(self, user_id):
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.connect() as db:
            db.execute("DELETE FROM web_sessions WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO web_sessions VALUES (?, ?, ?)", (self._digest(token), user_id, now + SESSION_SECONDS))
        return token

    def user(self, token):
        if not isinstance(token, str) or not 1 <= len(token) <= 128:
            return None
        return self.session_user(self._digest(token))

    @staticmethod
    def active_session(db, user_id, digest):
        """Check the initiating login in the same transaction as a browser lease."""
        return db.execute("SELECT 1 FROM web_sessions WHERE token_hash=? AND user_id=? AND expires_at>?",
                          (digest, user_id, time.time())).fetchone() is not None

    def session_user(self, digest):
        with self.connect() as db:
            return db.execute(
                """SELECT u.id, u.full_name, u.email,
                   CASE WHEN o.user_id IS NULL THEN 'applicant' ELSE 'owner' END AS role FROM users u
                   JOIN web_sessions s ON s.user_id = u.id
                   LEFT JOIN browser_owner o ON o.user_id = u.id
                   WHERE s.token_hash = ? AND s.expires_at > ?""",
                (digest, int(time.time())),
            ).fetchone()

    def set_owner(self, user_id, grant):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if grant:
                if db.execute("SELECT 1 FROM browser_owner WHERE user_id != ?", (user_id,)).fetchone():
                    raise ValueError("Revoke the existing owner before assigning a different account.")
                db.execute("INSERT OR IGNORE INTO browser_owner VALUES (1, ?)", (user_id,))
            else:
                db.execute("DELETE FROM browser_owner WHERE user_id = ?", (user_id,))
            db.execute("DELETE FROM web_sessions WHERE user_id = ?", (user_id,))

    def revoke(self, token):
        with self.connect() as db:
            db.execute("DELETE FROM web_sessions WHERE token_hash = ?", (self._digest(token),))

    @staticmethod
    def _digest(token):
        return sha256(token.encode()).hexdigest()


def install_auth(app, auth, stop_on_logout):
    # A busy signup endpoint must not consume existing users' sign-in allowance.
    auth_windows = {endpoint: LoginWindow() for endpoint in ("login", "register")} if app.config["PUBLIC_DEMO"] else {}

    @app.context_processor
    def auth_context():
        return {"csrf_token": csrf_token}

    @app.before_request
    def authenticate_request():
        if isinstance(request.routing_exception, SecurityError):
            raise request.routing_exception
        if request.endpoint == "static":
            return
        g.user = auth.user(session.get("login"))
        api = request.path.startswith("/api/")
        public = request.endpoint in {"login", "register"}
        if not g.user and not public:
            if api:
                return jsonify(error="Sign in to continue."), 401
            return redirect(url_for("login"))
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            supplied = request.headers.get("X-CSRF-Token") if api else request.form.get("csrf_token")
            expected = session.get("csrf")
            if not supplied or not expected or not compare_digest(supplied.encode(), expected.encode()):
                if api:
                    return jsonify(error="Your page session expired. Reload and try again."), 403
                if public:
                    return render_template("auth.html", register=request.endpoint == "register",
                                           error="Your form session expired. Try again."), 403
                return "Your form session expired. Reload the dashboard and try again.", 403

    def auth_form(register):
        if g.user:
            return redirect(url_for("index"))
        if request.method != "POST":
            return render_template("auth.html", register=register)
        full_name = " ".join(request.form.get("full_name", "").split())[:101]
        email = request.form.get("email", "").strip().casefold()
        window = auth_windows.get(request.endpoint)
        if window is not None:
            retry = window.retry_after(request.remote_addr, email[:254])
            if retry:
                action = "registration" if register else "sign-in"
                message = f"Too many {action} attempts. Try again in five minutes."
                return render_template("auth.html", register=register, error=message), 429, {"Retry-After": str(retry)}
        password = request.form.get("password", "")
        try:
            if register:
                user_id = auth.register(full_name, email, password)
            else:
                user_id = auth.authenticate(email, password)
                if not user_id:
                    raise ValueError("Email or password is incorrect.")
        except ValueError as error:
            return render_template("auth.html", register=register, error=str(error),
                                   email=email[:254], full_name=full_name), 400
        token = auth.issue(user_id)
        session.clear()
        session["login"] = token
        session.permanent = True
        return redirect(url_for("index"), code=303)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        return auth_form(False)

    @app.route("/register", methods=["GET", "POST"])
    def register():
        return auth_form(True)

    @app.post("/logout")
    def logout():
        if not stop_on_logout():
            return "The worker is still stopping. Try signing out again shortly.", 409
        auth.revoke(session["login"])
        session.clear()
        return redirect(url_for("login"), code=303)


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]
