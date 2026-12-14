"""One global browser lease, bound to a dashboard login and its private companion."""
import base64
from hashlib import sha256
import json
import re
import time
import uuid

from job_context import REVIEWED_LETTER_FILE, selected_job_id
from user_storage import AccountStore, BrowserBusy, applicant_fingerprint, read_json, write_json


LEASE_SECONDS = 15
POLL_SECONDS = 0.25
OFFLINE = "Open the dashboard through your personal browser companion and sign in there."
BUSY = "A browser workflow is active. Wait until the slot is free and try again."


class InvalidPacket(ValueError):
    pass


class DesktopUnavailable(RuntimeError):
    pass


def profile_version(profile):
    return sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()


class DesktopQueue:
    """The web server never launches a browser or accepts a client-supplied target."""

    def __init__(self, auth):
        self.auth = auth
        with auth.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS companions (
                    session_hash TEXT PRIMARY KEY REFERENCES web_sessions(token_hash) ON DELETE CASCADE,
                    device_hash TEXT NOT NULL, seen REAL NOT NULL, claimed TEXT, launched REAL
                );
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

    @staticmethod
    def _expire(db):
        now = time.time()
        db.execute("""UPDATE desktop_jobs SET result=1 WHERE result IS NULL AND
                      (client_seen < ? OR NOT EXISTS (
                       SELECT 1 FROM companions c JOIN web_sessions s ON s.token_hash=c.session_hash
                       WHERE c.session_hash=desktop_jobs.session_hash AND s.user_id=desktop_jobs.user_id
                       AND c.seen>? AND s.expires_at>? AND c.launched>?))""",
                   (now - LEASE_SECONDS, now - LEASE_SECONDS, now, now - 4 * 3600))
        db.execute("DELETE FROM desktop_jobs WHERE result IS NOT NULL AND client_seen<?", (now - 60,))

    def status(self, token):
        digest = self.auth._digest(token)
        with self.auth.connect() as db:
            online = db.execute("SELECT 1 FROM companions WHERE session_hash=? AND seen>?",
                                (digest, time.time() - LEASE_SECONDS)).fetchone()
            busy = db.execute("SELECT 1 FROM desktop_jobs WHERE result IS NULL AND session_hash!=?",
                              (digest,)).fetchone()
            return dict(desktop_online=bool(online), desktop_busy=bool(busy))

    def enqueue(self, user_id, token, action, generation, resume, profile=None):
        digest = self.auth._digest(token)
        ident = uuid.uuid4().hex
        with self.auth.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._expire(db)
            if not self.auth.active_session(db, user_id, digest) or not db.execute(
                    "SELECT 1 FROM companions WHERE session_hash=? AND seen>?",
                    (digest, time.time() - LEASE_SECONDS)).fetchone():
                raise DesktopUnavailable(OFFLINE)
            if db.execute("SELECT 1 FROM desktop_jobs WHERE result IS NULL").fetchone():
                raise BrowserBusy(BUSY)
            if action == "connect":
                # Only rotate after reserving the slot. No Chromium files live on the VM.
                generation = uuid.uuid4().hex
                write_json(AccountStore(self.auth.path.parent / "users" / user_id).path, {"generation": generation})
            db.execute("UPDATE companions SET claimed=NULL, launched=? WHERE session_hash=?", (time.time(), digest))
            db.execute("""INSERT INTO desktop_jobs(id,user_id,session_hash,action,generation,resume,profile_version,client_seen)
                          VALUES (?,?,?,?,?,?,?,?)""", (ident, user_id, digest, action, generation, resume,
                                                        profile_version(profile), time.time()))
        return DesktopJob(self, ident, generation)

    def sync(self, user_id, token, device, packet):
        if not re.fullmatch(r"[a-f0-9]{64}", device) or not isinstance(packet, dict):
            raise InvalidPacket
        digest = self.auth._digest(token)
        key = self.auth._digest(device)
        with self.auth.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.auth.active_session(db, user_id, digest):
                raise InvalidPacket
            self._expire(db)
            db.execute("INSERT OR IGNORE INTO companions(session_hash,device_hash,seen) VALUES (?,?,?)",
                       (digest, key, time.time()))
            if not db.execute("UPDATE companions SET seen=? WHERE session_hash=? AND device_hash=?",
                              (time.time(), digest, key)).rowcount:
                raise InvalidPacket
            job = db.execute("""SELECT j.*, c.claimed FROM desktop_jobs j JOIN companions c USING(session_hash)
                                WHERE result IS NULL AND session_hash=? AND user_id=?""", (digest, user_id)).fetchone()
            if not job:
                if packet:
                    return {"stop": True}
                store = AccountStore(self.auth.path.parent / "users" / user_id)
                return {"user_id": user_id, "generation": store.current().get("generation")}
            if not packet:
                if job["claimed"]:
                    raise InvalidPacket
                if job["cancelled"]:
                    db.execute("UPDATE desktop_jobs SET result=1 WHERE id=?", (job["id"],))
                    return {"stop": True}
                db.execute("UPDATE companions SET claimed=? WHERE session_hash=?", (job["id"], digest))
                return self.payload(job)
            if (packet.get("id") != job["id"] or job["claimed"] != job["id"]
                    or packet.keys() - {"id", "events", "result"}):
                raise InvalidPacket
            events = packet.get("events", [])
            if not isinstance(events, list) or len(events) > 50:
                raise InvalidPacket
            if not job["cancelled"]:
                for event in events:
                    self._record(db, job, event)
            if "result" in packet:
                if type(packet["result"]) is not int or packet["result"] not in (0, 1):
                    raise InvalidPacket
                db.execute("UPDATE desktop_jobs SET result=? WHERE id=?", (packet["result"], job["id"]))
            if job["cancelled"]:
                return {"stop": True}
            if job["resume"]:
                directory = self.auth.path.parent / "users" / user_id
                letter = read_json((directory / job["resume"]).parent / REVIEWED_LETTER_FILE)
                if letter:
                    return {"letter": letter}
            return {}

    @staticmethod
    def _record(db, job, event):
        if not isinstance(event, dict) or not isinstance(event.get("kind"), str):
            raise InvalidPacket
        kind = event["kind"]
        if kind == "log":
            if not isinstance(event.get("text"), str) or len(event["text"]) > 8192:
                raise InvalidPacket
        elif job["action"] == "connect":
            if (kind != "linkedin_verified" or event.get("generation") != job["generation"]
                    or not isinstance(event.get("identity"), str) or len(event["identity"]) > 256):
                raise InvalidPacket
        elif kind != "linkedin_invalid":
            attempt = event.get("attempt_id")
            if not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{32}", attempt):
                raise InvalidPacket
            if kind == "job_context":
                listing = event.get("job")
                if listing is not None:
                    if not isinstance(listing, dict) or not isinstance(listing.get("id"), str):
                        raise InvalidPacket
                    url = listing.get("url")
                    if url is not None and (not isinstance(url, str)
                                            or selected_job_id(url, direct_only=True) != listing["id"]):
                        raise InvalidPacket
                if event.get("draft") and not listing:
                    raise InvalidPacket
            elif kind == "attempt_finished":
                if type(event.get("submitted")) is not bool:
                    raise InvalidPacket
            elif kind == "screening_review":
                if not isinstance(event.get("questions"), list):
                    raise InvalidPacket
            elif kind == "job_letter":
                if event.get("state") not in ("waiting", "ready", "filled", "unavailable"):
                    raise InvalidPacket
            elif kind != "attempt_started":
                raise InvalidPacket
        line = json.dumps(event, allow_nan=False)
        if len(line) > 256000:
            raise InvalidPacket
        db.execute("INSERT INTO desktop_events(job,line) VALUES (?,?)", (job["id"], line))

    def payload(self, job):
        directory = self.auth.path.parent / "users" / job["user_id"]
        account = AccountStore(directory).current()
        if not re.fullmatch(r"[0-9a-f]{32}", job["generation"]) or account.get("generation") != job["generation"]:
            raise ValueError("LinkedIn account changed. Reconnect the account.")
        data = dict(mode=job["action"], generation=job["generation"], user_id=job["user_id"], id=job["id"])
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
        return dict(data, profile=profile, identity=account["identity"], resume_name=resume.name,
                    pdf=base64.b64encode(resume.read_bytes()).decode("ascii"))


class DesktopJob:
    """Web-side lease for one command. An abandoned lease stops the desktop child."""

    def __init__(self, queue, ident, generation):
        self.generation = generation
        self.queue = queue
        self.ident = ident
        self.result = 1

    def cancel(self):
        with self.queue.auth.connect() as db:
            db.execute("UPDATE desktop_jobs SET cancelled=1 WHERE id=?", (self.ident,))

    def lines(self):
        next_renewal = 0
        while True:
            with self.queue.auth.connect() as db:
                if time.monotonic() >= next_renewal:
                    self.queue._expire(db)
                    db.execute("UPDATE desktop_jobs SET client_seen=? WHERE id=?", (time.time(), self.ident))
                    next_renewal = time.monotonic() + 2
                job = db.execute("SELECT result FROM desktop_jobs WHERE id=?", (self.ident,)).fetchone()
                if not job:
                    return
                # Consumed rows are deleted below. SQLite can reuse their IDs
                # between heartbeats, so a high-water mark would drop new events.
                logs = db.execute("SELECT id,line FROM desktop_events WHERE job=? ORDER BY id",
                                  (self.ident,)).fetchall()
                if logs:
                    db.execute("DELETE FROM desktop_events WHERE job=? AND id<=?", (self.ident, logs[-1]["id"]))
            for row in logs:
                yield row["line"]
            if job["result"] is not None:
                self.result = job["result"]
                with self.queue.auth.connect() as db:
                    db.execute("DELETE FROM desktop_jobs WHERE id=?", (self.ident,))
                return
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit("Download the personal companion from the dashboard. No VM desktop worker is required.")
