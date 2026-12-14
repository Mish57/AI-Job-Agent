"""Private, per-user browser profile metadata and worker locks."""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import RLock


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        path.chmod(0o700)
    return path


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def write_json(path, value):
    private_directory(path.parent)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            pending = Path(file.name)
            json.dump(value, file, ensure_ascii=False)
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


class BrowserBusy(RuntimeError):
    pass


@contextmanager
def browser_lease(path):
    """Hold the per-user browser lock across sessions and server processes."""
    private_directory(path.parent)
    with path.open("a+b") as lease:
        if os.fstat(lease.fileno()).st_size == 0:
            lease.write(b"\0")
            lease.flush()
        lease.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise BrowserBusy("This user's Chromium profile is in use. Wait for it to close.") from error
        yield


def applicant_fingerprint(profile):
    if not profile:
        return None
    fields = tuple(profile[field].strip().casefold() for field in ("first_name", "last_name", "email", "phone"))
    return sha256(json.dumps(fields).encode()).hexdigest()


class AccountStore:
    def __init__(self, directory):
        self.path = directory / "linkedin.json"
        self.sessions = directory / "chromium"
        self.lease_path = directory / "browser.lock"
        self.lock = RLock()

    def current(self):
        with self.lock:
            return read_json(self.path)

    def profile_path(self, generation):
        if not re.fullmatch(r"[0-9a-f]{32}", generation):
            raise ValueError("Invalid Chromium profile.")
        target = self.sessions / generation
        if self.sessions.resolve().parent != self.path.parent.resolve() or target.resolve().parent != self.sessions.resolve():
            raise ValueError("Invalid Chromium profile location.")
        return target

    def replace(self, reconnect):
        """Forget the previous session and optionally allocate a new generation."""
        with browser_lease(self.lease_path), self.lock:
            previous = self.current().get("generation")
            write_json(self.path, {})
            if previous:
                target = self.profile_path(previous)
                for attempt in range(10):
                    if not target.exists():
                        break
                    try:
                        shutil.rmtree(target)
                        break
                    except PermissionError:
                        if attempt == 9:
                            raise
                        time.sleep(0.2)
            if not reconnect:
                return None
            generation = uuid.uuid4().hex
            private_directory(self.sessions)
            private_directory(self.profile_path(generation))
            write_json(self.path, {"generation": generation})
            return generation

    def verified(self, generation, identity, name):
        with self.lock:
            if self.current().get("generation") == generation:
                write_json(self.path, {"generation": generation, "identity": identity, "name": name})

    def invalidate(self, generation):
        with self.lock:
            if self.current().get("generation") == generation:
                write_json(self.path, {"generation": generation})

    def confirm(self, generation, profile):
        with self.lock:
            account = self.current()
            if not profile or not account.get("identity") or account["generation"] != generation:
                return False
            write_json(self.path, {**account, "applicant_confirmation": applicant_fingerprint(profile)})
            return True

    def display(self, profile, connecting=False):
        account = self.current()
        connected = bool(account.get("identity")) and not connecting
        return {
            "status": "connecting" if connecting else "connected" if connected else "disconnected",
            "name": account.get("name") if connected else None,
            "generation": account.get("generation") if connected else None,
            "applicant_confirmed": connected and bool(profile)
            and account.get("applicant_confirmation") == applicant_fingerprint(profile),
        }


def end_process(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)
