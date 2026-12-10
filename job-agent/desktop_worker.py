"""VM-local browser commands shared only by Waitress and the interactive desktop worker."""
import argparse
import ctypes
from hashlib import sha256
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from threading import Event, Thread

from dashboard_auth import AuthStore
from user_storage import AccountStore, applicant_fingerprint, browser_lease, read_json


LEASE_SECONDS = 12
POLL_SECONDS = 0.25
OFFLINE = "Start the private browser worker in the active Azure Remote Desktop session."


class DesktopUnavailable(RuntimeError):
    pass


def profile_version(profile):
    return sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


class DesktopQueue:
    """SQLite transactions and the Windows user's profile ACL form the local IPC boundary."""

    def __init__(self, auth):
        self.auth = auth
        with auth.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS desktop_presence (id INTEGER PRIMARY KEY, seen REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS desktop_jobs (
                    id TEXT PRIMARY KEY, user_id TEXT NOT NULL, session_hash TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('connect','agent')),
                    generation TEXT NOT NULL, resume TEXT, profile_version TEXT,
                    client_seen REAL NOT NULL, cancelled INTEGER DEFAULT 0, result INTEGER
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_desktop_job ON desktop_jobs((1)) WHERE result IS NULL;
                CREATE TABLE IF NOT EXISTS desktop_events (
                    id INTEGER PRIMARY KEY, job TEXT REFERENCES desktop_jobs(id) ON DELETE CASCADE, line TEXT
                );
            """)

    def online(self):
        with self.auth.connect() as db:
            return bool(db.execute("SELECT 1 FROM desktop_presence WHERE id=1 AND seen>?",
                                   (time.time() - LEASE_SECONDS,)).fetchone())

    def enqueue(self, user_id, token, action, generation, resume, profile=None):
        digest = self.auth._digest(token)
        ident = uuid.uuid4().hex
        with self.auth.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            user = self.auth.session_user(digest)
            if not user or user["role"] != "owner" or user["id"] != user_id:
                raise DesktopUnavailable("Sign in again with the authorized owner account.")
            if not self.online():
                raise DesktopUnavailable(OFFLINE)
            if db.execute("SELECT 1 FROM desktop_jobs WHERE result IS NULL").fetchone():
                raise DesktopUnavailable("The private browser worker is busy.")
            db.execute("""INSERT INTO desktop_jobs(id,user_id,session_hash,action,generation,resume,profile_version,client_seen)
                          VALUES (?,?,?,?,?,?,?,?)""", (ident, user_id, digest, action, generation, resume,
                                                        profile_version(profile), time.time()))
        return DesktopJob(self, ident)

    def heartbeat(self):
        with self.auth.connect() as db:
            db.execute("INSERT OR REPLACE INTO desktop_presence VALUES (1,?)", (time.time(),))

    def current(self):
        with self.auth.connect() as db:
            return db.execute("SELECT * FROM desktop_jobs WHERE result IS NULL").fetchone()

    def authorized(self, job):
        user = self.auth.session_user(job["session_hash"])
        return (user and user["id"] == job["user_id"] and user["role"] == "owner"
                and not job["cancelled"] and job["client_seen"] > time.time() - LEASE_SECONDS)

    def emit(self, ident, line):
        with self.auth.connect() as db:
            db.execute("INSERT INTO desktop_events(job,line) VALUES (?,?)", (ident, line))

    def payload(self, job):
        directory = self.auth.path.parent / "users" / job["user_id"]
        account = AccountStore(directory).current()
        if not re.fullmatch(r"[0-9a-f]{32}", job["generation"]) or account.get("generation") != job["generation"]:
            raise ValueError("LinkedIn account changed. Reconnect the account.")
        data = dict(mode=job["action"], generation=job["generation"], user_directory=str(directory))
        if job["action"] == "connect" and not account.get("identity"):
            return data
        if job["action"] != "agent" or not account.get("identity"):
            raise ValueError("Verify the LinkedIn account before starting.")
        profile = read_json(directory / "settings.json").get("profile")
        if (not profile or job["profile_version"] != profile_version(profile)
                or account.get("applicant_confirmation") != applicant_fingerprint(profile)):
            raise ValueError("Confirm the applicant profile before starting.")
        resume = (directory / job["resume"]).resolve()
        if resume.parent.parent != directory.resolve() or not resume.parent.name.startswith("resume-") or resume.suffix.lower() != ".pdf":
            raise ValueError("Invalid private resume snapshot.")
        return dict(data, profile=profile, resume_path=str(resume))


class DesktopJob:
    """Web-side lease for one command. An abandoned lease stops the desktop child."""

    def __init__(self, queue, ident):
        self.queue = queue
        self.ident = ident
        self.result = 1

    def cancel(self):
        with self.queue.auth.connect() as db:
            db.execute("UPDATE desktop_jobs SET cancelled=1 WHERE id=?", (self.ident,))

    def lines(self):
        cursor = 0
        next_renewal = 0
        while True:
            with self.queue.auth.connect() as db:
                job = db.execute("SELECT result FROM desktop_jobs WHERE id=?", (self.ident,)).fetchone()
                if not job:
                    return
                logs = db.execute("SELECT id,line FROM desktop_events WHERE job=? AND id>? ORDER BY id",
                                  (self.ident, cursor)).fetchall()
                if time.monotonic() >= next_renewal:
                    db.execute("UPDATE desktop_jobs SET client_seen=? WHERE id=?", (time.time(), self.ident))
                    next_renewal = time.monotonic() + 2
            for row in logs:
                cursor = row["id"]
                yield row["line"]
            if job["result"] is not None:
                self.result = job["result"]
                with self.queue.auth.connect() as db:
                    db.execute("DELETE FROM desktop_jobs WHERE id=?", (self.ident,))
                return
            if not self.queue.online():
                self.cancel()
                yield "Private desktop worker disconnected. " + OFFLINE
                return
            time.sleep(POLL_SECONDS)


def active_desktop():
    if os.name != "nt":
        return False
    from ctypes import wintypes
    session_id = wintypes.DWORD()
    if not ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id)) or not session_id.value:
        return False
    state = ctypes.c_void_p()
    size = wintypes.DWORD()
    wts = ctypes.windll.wtsapi32
    if not wts.WTSQuerySessionInformationW(None, session_id, 8, ctypes.byref(state), ctypes.byref(size)):
        return False
    try:
        return ctypes.cast(state, ctypes.POINTER(ctypes.c_int)).contents.value == 0  # WTSActive
    finally:
        wts.WTSFreeMemory(state)


def run_job(queue, job, stop, desktop_active, command):
    from frontend_server import AgentRun
    payload = queue.payload(job)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    for name in ("LINKEDIN_AGENT_SECRET_KEY", "JOB_AGENT_DEMO_SECRET_KEY"):
        env.pop(name, None)
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, encoding="utf-8", errors="replace", env=env,
                               cwd=Path(__file__).resolve().parent, start_new_session=os.name != "nt")
    def forward():
        for line in process.stdout:
            queue.emit(job["id"], line.rstrip())

    reader = Thread(target=forward)
    reader.start()
    try:
        process.stdin.write(json.dumps(payload) + "\n")
        process.stdin.flush()
        interrupted = False
        while process.poll() is None:
            current = queue.current()
            if (stop.is_set() or not desktop_active() or not current or current["id"] != job["id"]
                    or not queue.authorized(current)):
                interrupted = True
                break
            queue.heartbeat()
            stop.wait(0.5)
    finally:
        try:
            process.stdin.close()
        except BrokenPipeError:
            pass  # The child may already have closed its end.
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            AgentRun._end_process(process)
        reader.join()
        process.stdout.close()
    return 1 if interrupted else process.returncode


def serve_desktop(queue, stop, desktop_active=active_desktop, command=None):
    command = command or [sys.executable, "-B", "-u", str(Path(__file__).with_name("frontend_runner.py")), "--desktop"]
    with browser_lease(queue.auth.path.parent / "desktop-worker.lock"):
        with queue.auth.connect() as db:
            # Never replay work left by a previous desktop process.
            db.execute("UPDATE desktop_jobs SET result=1 WHERE result IS NULL")
        try:
            next_heartbeat = 0
            while not stop.is_set() and desktop_active():
                if time.monotonic() >= next_heartbeat:
                    queue.heartbeat()
                    with queue.auth.connect() as db:
                        db.execute("DELETE FROM desktop_jobs WHERE result IS NOT NULL AND client_seen<?",
                                   (time.time() - LEASE_SECONDS,))
                    next_heartbeat = time.monotonic() + 2
                job = queue.current()
                if job is None:
                    stop.wait(POLL_SECONDS)
                    continue
                result = 1
                try:
                    if queue.authorized(job):
                        result = run_job(queue, job, stop, desktop_active, command)
                except (OSError, ValueError) as error:
                    queue.emit(job["id"], str(error))
                finally:
                    with queue.auth.connect() as db:
                        db.execute("UPDATE desktop_jobs SET result=? WHERE id=?", (result, job["id"]))
        finally:
            with queue.auth.connect() as db:
                db.execute("DELETE FROM desktop_presence")


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    if not active_desktop():
        sys.exit(OFFLINE)
    store = Path(os.environ["LOCALAPPDATA"]) / "LinkedInJobAgentDemo" / "accounts" / "dashboard.sqlite3"
    if not store.is_file():
        sys.exit("Start the public dashboard first under this Windows account.")
    print("Private browser worker ready in this desktop. Press Ctrl+C to stop.", flush=True)
    try:
        serve_desktop(DesktopQueue(AuthStore(store)), Event())
    except KeyboardInterrupt:
        pass
