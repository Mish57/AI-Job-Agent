"""Fixed loopback Tor client. No relay, circuit changes, public listeners or remote service commands."""
from ipaddress import ip_address
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from threading import Lock, Thread
import time

import requests


SOCKS = "socks5h://127.0.0.1:9050"
BROWSER_SOCKS = "socks5://127.0.0.1:9050"
CHECK_URL = "https://check.torproject.org/api/ip"
START_LOCK = Lock()


def flag(name):
    value = os.environ.get(name, "0").strip().lower()
    if value not in {"0", "1", "false", "true", "off", "on", "no", "yes"}:
        raise RuntimeError(f"Set {name} to 0 or 1.")
    return value in {"1", "true", "on", "yes"}


def listening():
    try:
        with socket.create_connection(("127.0.0.1", 9050), timeout=1):
            return True
    except OSError:
        return False


def _service(action):
    """Use only the administrator-provisioned Windows service named Tor."""
    if os.name != "nt":
        return "unmanaged"
    try:
        result = subprocess.run(
            [str(Path(os.environ["SystemRoot"]) / "System32" / "sc.exe"), action, "Tor"],
            capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    if result.returncode == 1060:
        return "not installed"
    if result.returncode == 1056:
        return "running"
    if result.returncode:
        return "access denied" if result.returncode == 5 else "service error"
    if action == "start":
        return "starting"
    # SCM state codes are stable even when the service labels are localized.
    match = re.search(rb":\s*([1-7])\s+(?:STOPPED|RUNNING|[A-Z_]+_PENDING|PAUSED)\b", result.stdout)
    return {b"1":"stopped", b"2":"starting", b"3":"stopping", b"4":"running"}.get(
        match[1] if match else None, "unknown")


def service_status(autostart=False):
    with START_LOCK:
        if listening():
            return "listening"
        state = _service("query")
        if state == "not installed":
            installed = Path(os.environ.get("ProgramData", "C:/ProgramData")) / "JobAgentTor" / "tor" / "tor.exe"
            if installed.is_file() or shutil.which("tor.exe"):
                return "not registered (Tor executable found)"
        if autostart and state == "stopped":
            state = _service("start")
        return state


class ProxyManager:
    def __init__(self, tor_proxy=SOCKS):
        self.proxies = {"http": tor_proxy, "https": tor_proxy}

    def check(self, *, reveal=False):
        """Require a positive HTTPS Tor Project verdict. Never retain an exit IP."""
        try:
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(CHECK_URL, proxies=self.proxies, timeout=(4, 6), allow_redirects=False)
                if response.status_code != 200:
                    return False, None
                result = response.json()
                if not isinstance(result, dict) or result.get("IsTor") is not True:
                    return False, None
                return True, str(ip_address(result["IP"])) if reveal else None
        except (requests.RequestException, ValueError, KeyError, TypeError, ImportError, OSError):
            return False, None

    def is_tor(self):
        return self.check()[0]

    def get_ip(self):
        return self.check(reveal=True)[1]

    def require(self):
        if not self.is_tor():
            raise RuntimeError("Tor verification failed. Check the local Tor service on 127.0.0.1:9050. "
                               "No direct connection was attempted.")


class NetworkHealth:
    """Asynchronous status checks keep Waitress and companion heartbeats responsive."""
    def __init__(self, enabled, autostart=False):
        self.enabled = enabled
        self.autostart = autostart
        self.lock = Lock()
        self.checking = False
        self.checked = None
        self.service = "unchecked"
        self.verified = False

    def _check(self, start):
        state, verified = "unknown", False
        try:
            state = service_status(start)
            if self.enabled and state == "listening":
                verified = ProxyManager().is_tor()
        finally:
            with self.lock:
                self.service, self.verified = state, verified
                self.checked = time.monotonic()
                self.checking = False

    def status(self, refresh=False):
        with self.lock:
            age = time.monotonic() - self.checked if self.checked is not None else float("inf")
            if not self.checking and age >= (5 if refresh else 60 if self.verified else 15):
                self.checking = True
                Thread(target=self._check, args=(self.enabled and self.autostart and self.checked is None,),
                       daemon=True).start()
            return dict(tor=self.enabled, autostart=self.autostart, service=self.service,
                        verified=self.verified and age < 90, checking=self.checking)

    def exit_ip(self):
        return ProxyManager().get_ip() if self.enabled else None


if __name__ == "__main__":
    try:
        ProxyManager().require()
    except RuntimeError as error:
        raise SystemExit(f"{error} Service status: {service_status()}.") from None
    print("Tor exit verified.")
