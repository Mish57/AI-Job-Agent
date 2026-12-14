"""Personal companion. Optional Tor listens on loopback only. No desktop sharing."""
import argparse
import base64
import hashlib
import io
import json
import os
from contextlib import closing
from pathlib import Path, PurePosixPath, PureWindowsPath
from queue import Empty, Queue
import re
import secrets
import subprocess
import sys
import tarfile
import tempfile
from threading import Lock, Thread
import time
from urllib.parse import urldefrag

import requests
from playwright.sync_api import Error as PlaywrightError, sync_playwright

from browser_selection import BROWSERS, BrowserLaunchError, companion_root, launch_browser
from proxy_manager import NetworkHealth, service_hint, service_status
from user_storage import AccountStore, BrowserBusy, browser_lease, end_process, private_directory, read_json, write_json


ORIGIN = "https://ai-job-agent-vm.tail89938f.ts.net"
def runner_command():
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).with_name("JobAgentWorker.exe")), "--desktop"]
    return [sys.executable, "-B", "-u", str(Path(__file__).with_name("frontend_runner.py")), "--desktop"]


RUNNER = runner_command()


# SHA-256 published in the Tor Project's sha256sums-signed-build.txt for this release.
BUNDLE = "tor-expert-bundle-windows-x86_64-16.0.4.tar.gz"
BUNDLE_URL = "https://dist.torproject.org/torbrowser/16.0.4/" + BUNDLE
BUNDLE_HASH = "a604c095282582fb7a466a47c945715f0ea148cbe8bbfe71a070970c702dbbd9"


def child_environment():
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    for key in ("JOB_AGENT_DEMO_SECRET_KEY", "LINKEDIN_AGENT_SECRET_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        env.pop(key, None)
    return env


class OptionalTor:
    """An opt-in, unprivileged local client for PCs without a Windows Tor service."""
    def __init__(self, root):
        self.root = root
        self.archive = root / BUNDLE
        self.process = None
        self.temp = None
        self.lock = Lock()
        self.closed = False

    @staticmethod
    def verified(data):
        return hashlib.sha256(data).hexdigest() == BUNDLE_HASH

    def install(self):
        # Also accept the exact official archive placed beside the companion offline.
        local = Path(sys.executable if getattr(sys, "frozen", False) else __file__).with_name(BUNDLE)
        if local.is_file():
            with local.open("rb") as archive:
                data = archive.read(64 * 1024 * 1024)
        else:
            with requests.get(BUNDLE_URL, timeout=(10, 60), allow_redirects=False, stream=True) as response:
                if response.status_code != 200:
                    raise RuntimeError("Tor Project download unavailable.")
                payload = bytearray()
                for chunk in response.iter_content(1024 * 128):
                    payload.extend(chunk)
                    if len(payload) > 64 * 1024 * 1024:
                        raise RuntimeError("Unexpected Tor archive size.")
                data = bytes(payload)
        if not self.verified(data):
            raise RuntimeError("Tor archive checksum mismatch. Nothing was installed.")
        pending = self.archive.with_suffix(".pending")
        pending.write_bytes(data)
        pending.replace(self.archive)

    def offer(self, requested=False):
        marker = self.root / "tor-setup-offered"
        if os.name != "nt" or (not requested and (marker.exists() or self.archive.exists())):
            return
        state = service_status()
        if not state.startswith(("not installed", "not registered")):
            if requested:
                print(f"Tor service status: {state}. No second copy installed.")
            return
        if not requested:
            import ctypes
            answer = ctypes.windll.user32.MessageBoxW(
                None, "Install optional Tor for LinkedIn on this PC?\n\n"
                "Yes downloads the Tor Project Windows x64 bundle over normal HTTPS and checks its checksum. "
                "It runs only when you enable Tor and authorize startup. No administrator rights are needed.\n\n"
                "Choose No to keep using the existing network. You can install later with --setup-tor.",
                "Job Agent · Optional privacy setup", 0x124)
            marker.touch()
            if answer != 6:  # IDYES
                return
        try:
            self.install()
            print("Tor installed locally. Use --tor --tor-autostart to authorize startup for the next sign-in.")
            return True
        except (requests.RequestException, OSError, RuntimeError) as error:
            reason = str(error) if isinstance(error, RuntimeError) else type(error).__name__
            print(f"Optional Tor setup failed ({reason}). See COMPANION.md for offline setup. "
                  "Your network preference has not changed.")
            return False

    def start(self):
        # Called by NetworkHealth only after saved local startup authorization.
        with self.lock:
            if self.closed or not self.archive.is_file():
                return "not installed"
            if self.process and self.process.poll() is None:
                return "starting"
            state = service_status()
            if not state.startswith(("not installed", "not registered")):
                return state
            try:
                with self.archive.open("rb") as archive:
                    data = archive.read(64 * 1024 * 1024)
                if not self.verified(data):
                    return "checksum mismatch. Run --setup-tor again"
                if self.temp:
                    self.temp.cleanup()
                self.temp = tempfile.TemporaryDirectory(dir=self.root, prefix="tor-")
                directory = Path(self.temp.name)
                # Extract only the verified client and adjacent libraries. Never
                # execute arbitrary PATH entries or accept commands from the dashboard.
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as bundle:
                    for member in bundle:
                        path = PurePosixPath(member.name)
                        if (member.isfile() and path.parent == PurePosixPath("tor")
                                and re.fullmatch(r"tor\.exe|[a-zA-Z0-9_.+-]+\.dll", path.name, re.I)):
                            (directory / path.name).write_bytes(bundle.extractfile(member).read())
                config = directory / "torrc"
                config.write_text("ClientOnly 1\nSocksPort 127.0.0.1:9050\nControlPort 0\n", encoding="ascii")
                if not (directory / "tor.exe").is_file():
                    return "startup failed. The expected Windows client is missing"
                self.process = subprocess.Popen(
                    [str(directory / "tor.exe"), "-f", str(config),
                     "--DataDirectory", str(private_directory(self.root / "tor-data"))],
                    cwd=directory, env=child_environment(), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                return "starting"
            except (OSError, tarfile.TarError):
                return "startup failed. Check the local installation"

    def close(self):
        with self.lock:
            self.closed = True
            if self.process and self.process.poll() is None:
                self.process.terminate()
                self.process.wait(timeout=5)
            if self.temp:
                self.temp.cleanup()


def tor_ready(job_id, health, sync):
    """Keep the lease alive and honour Stop while a local client bootstraps."""
    deadline = time.monotonic() + 75
    previous = None
    while True:
        status = health.status(refresh=previous is None)
        state = status["service"]
        ready = status["verified"] and not status["checking"]
        terminal = not status["checking"] and state not in ("starting", "running", "listening")
        if ready:
            message = "Tor exit verified. Opening LinkedIn through the local SOCKS5 proxy."
        elif terminal or time.monotonic() >= deadline:
            message = "Tor unavailable. " + service_hint(state) + " No direct connection was attempted."
            sync({"id":job_id, "result":1, "events":[{"kind":"log", "text":message}]})
            return False
        elif status["checking"]:
            message = ("Checking Tor and requesting startup if needed. Verifying the exit before opening LinkedIn."
                       if health.autostart else "Checking the local Tor service and verifying the exit before opening LinkedIn.")
        else:
            message = "Waiting for Tor to finish starting and verify its exit."
        events = [] if previous == message else [{"kind":"log", "text":message}]
        if sync({"id":job_id, "events":events}).get("stop"):
            sync({"id":job_id, "result":1})
            return False
        if ready:
            return True
        previous = message
        time.sleep(1)


def session_transport(page, origin=ORIGIN, network=None, tick=None):
    """Use the dedicated dashboard context's cookie jar. Never inspect LinkedIn cookies."""
    def on_dashboard():
        return not page.is_closed() and urldefrag(page.url).url == origin + "/"

    while not on_dashboard():
        if page.is_closed():
            raise ConnectionError("Dashboard closed.")
        if tick:
            tick()
        page.wait_for_timeout(300)
    csrf = page.locator('meta[name="csrf-token"]').get_attribute("content")
    headers = {"Origin": origin, "X-CSRF-Token": csrf, "X-Dashboard-Request": "1",
               "X-Companion-ID": secrets.token_hex(32)}

    if network is not None:
        # Only this paired dashboard document may change this PC's settings.
        def local_settings(source, token, command):
            if (source["page"] != page or source["frame"] != page.main_frame
                    or not on_dashboard() or token != csrf):
                return {"error": "Reopen the paired dashboard."}
            try:
                return network.handle(command)
            except (OSError, RuntimeError, ValueError):
                return {"error": "Cannot access local network settings. Check folder permissions."}
        page.expose_binding("jobAgentPrivacy", local_settings)

    def sync(packet):
        if tick:
            tick()
        if not on_dashboard():
            raise ConnectionError("Dashboard closed or signed out.")
        response = page.context.request.post(origin + "/api/desktop/sync", data=packet, headers=headers,
                                             timeout=6000, max_redirects=0)
        try:
            if response.status != 200:
                raise ConnectionError("Dashboard session ended or request declined.")
            return response.json()
        finally:
            response.dispose()
    return sync


def prepare(job, directory, temporary):
    generation = job["generation"]
    store = AccountStore(directory)
    path = store.profile_path(generation)
    data = dict(user_directory=str(directory), mode=job["mode"], generation=generation)
    if job["mode"] == "connect":
        store.replace(False)
        private_directory(store.sessions)
        private_directory(path)
        write_json(store.path, {"generation": generation})
        return data
    if job["mode"] != "agent" or not path.is_dir() or store.current().get("generation") != generation:
        raise ValueError("Switch LinkedIn accounts to reconnect on this computer.")
    # The existing runner independently verifies the signed-in identity before searching.
    store.verified(generation, job["identity"], None)
    name = job["resume_name"]
    if (Path(name).name != name or PureWindowsPath(name).name != name or ":" in name
            or Path(name).suffix.lower() != ".pdf"
            or re.match(r"(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9]) *\.", name)):
        raise ValueError("Invalid resume filename.")
    resume = temporary / name
    resume.write_bytes(base64.b64decode(job["pdf"], validate=True))
    return dict(data, profile=job["profile"], resume_path=str(resume))


def run_job(job, directory, sync, command=RUNNER, health=None):
    if health and health.enabled and not tor_ready(job["id"], health, sync):
        return
    with tempfile.TemporaryDirectory(prefix="resume-", dir=directory) as temp:
        try:
            data = prepare(job, directory, Path(temp))
        except (OSError, ValueError, RuntimeError):
            sync({"id": job["id"], "result": 1, "events": [
                {"kind": "log", "text": "Local profile unavailable. Use Switch to reconnect on this computer."}]})
            return
        env = child_environment()
        if health is not None:
            # Pin this child to the paired account's setting even if the parent environment changes.
            env["JOB_AGENT_TOR_PRIVACY"] = "1" if health.enabled else "0"
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, encoding="utf-8", errors="replace", env=env,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                   cwd=Path(__file__).resolve().parent, start_new_session=os.name != "nt")
        events = Queue()

        def read_events():
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue  # Do not relay raw diagnostics or tracebacks.
                if isinstance(event, dict) and "kind" in event:
                    events.put(event)

        reader = Thread(target=read_events, daemon=True)
        reader.start()
        stopped = False
        last_letter = None
        try:
            process.stdin.write(json.dumps(data) + "\n")
            process.stdin.flush()
            while True:
                finished = process.poll() is not None and not reader.is_alive()
                batch = []
                while len(batch) < 50:
                    try:
                        batch.append(events.get_nowait())
                    except Empty:
                        break
                packet = {"id": job["id"], "events": batch}
                if finished and events.empty():
                    packet["result"] = int(process.returncode != 0)
                if health and health.enabled and "result" not in packet:
                    state = health.status()
                    if not state["checking"] and not state["verified"]:
                        sync({"id": job["id"], "events": [{"kind": "log", "text":
                              "Tor health check failed. Stopping the browser without switching to direct access."}]})
                        stopped = True
                        break
                reply = sync(packet)
                if "result" in packet:
                    break
                if reply.get("stop"):
                    stopped = True
                    break
                if reply.get("letter") and reply["letter"] != last_letter:
                    last_letter = reply["letter"]
                    write_json(Path(temp) / "reviewed-letter.json", last_letter)
                time.sleep(0.4)
        finally:
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                end_process(process)
            reader.join(timeout=2)
            process.stdout.close()
        if stopped:
            sync({"id": job["id"], "result": 1})


def poll_once(sync, root, command=RUNNER, network=None):
    job = sync({})
    if job.get("stop"):
        return
    if not re.fullmatch("[a-f0-9]{32}", job["user_id"]):
        raise ValueError("Invalid workspace.")
    directory = private_directory(root / job["user_id"])
    if network:
        network.pair(directory)
    if "id" in job:
        if network:
            network.busy = True
        try:
            run_job(job, directory, sync, command, network.health if network else None)
        finally:
            if network:
                network.busy = False
    else:
        store = AccountStore(directory)
        if store.current().get("generation") not in (None, job.get("generation")):
            store.replace(False)


def configure_network(root, choice=None, autostart=None):
    path = root / "network-settings.json"
    saved = read_json(path)
    if (not isinstance(saved, dict) or (path.exists() and type(saved.get("tor")) is not bool)
            or type(saved.get("autostart", False)) is not bool):
        raise ValueError("Invalid local network settings.")
    enabled = saved.get("tor", False) if choice is None else choice
    startup = saved.get("autostart", False) if autostart is None else autostart
    if choice is not None or autostart is not None:
        write_json(path, {"tor": enabled, "autostart": startup})
    if enabled:
        os.environ["JOB_AGENT_TOR_PRIVACY"] = "1"
        print("Tor required for LinkedIn. Dashboard HTTPS stays on the normal connection.", flush=True)
    else:
        os.environ.pop("JOB_AGENT_TOR_PRIVACY", None)
    return enabled


class PersonalNetwork:
    """Keep preferences and the optional IP result on the applicant's PC."""
    def __init__(self, choice=None, autostart=None, local_start=None):
        self.local_start = local_start
        self.choice = choice
        self.autostart = autostart
        self.directory = None
        self.health = None
        self.busy = False

    def pair(self, directory):
        if self.directory is not None:
            if directory != self.directory:
                raise ConnectionError("Dashboard account changed.")
            return
        # Import the original branch's device-level preference on first use.
        legacy = directory.parent / "network-settings.json"
        if self.choice is None and not (directory / legacy.name).exists() and legacy.exists():
            self.choice = configure_network(directory.parent)
        self.directory = directory
        self.configure(self.choice, self.autostart)

    def configure(self, choice, autostart):
        enabled = configure_network(self.directory, choice, autostart)
        startup = read_json(self.directory / "network-settings.json").get("autostart", False)
        self.health = NetworkHealth(enabled, startup, self.local_start)
        self.health.status()

    def handle(self, command):
        if not self.health or not isinstance(command, dict):
            return {"error": "Waiting for secure pairing."}
        action = command.get("action")
        if action == "status":
            return {**self.health.status(), "busy": self.busy}
        if self.busy:
            return {"error": "Stop your browser workflow before changing or testing the connection."}
        if action == "save" and all(type(command.get(k)) is bool for k in ("tor", "autostart")):
            self.configure(command["tor"], command["autostart"])
            return self.health.status()
        elif action == "exit":
            return {"ip": self.health.exit_ip()}
        elif action != "verify":
            return {"error": "Unknown network setting."}
        return self.health.status(refresh=True)


def open_dashboard(browser):
    page = browser.new_page(no_viewport=True)
    page.goto(ORIGIN + "/login", wait_until="domcontentloaded")
    return page


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("auto", *BROWSERS),
                        help="Save a preference on this computer. Use auto to reset automatic selection.")
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--tor", dest="tor", action="store_true", default=None,
                         help="Save local Tor privacy preference for the LinkedIn browser.")
    network.add_argument("--no-tor", dest="tor", action="store_false",
                         help="Save direct browsing preference.")
    parser.add_argument("--tor-autostart", action=argparse.BooleanOptionalAction, default=None,
                        help="Authorize startup of the existing Tor service or optional companion client.")
    parser.add_argument("--setup-tor", action="store_true",
                        help="Install the optional verified Windows x64 Tor client, then open the dashboard.")
    parser.set_defaults(tor=None)
    args = parser.parse_args()
    root = private_directory(companion_root())
    with browser_lease(root / "companion.lock"), closing(OptionalTor(root)) as local, sync_playwright() as playwright:
        if args.setup_tor or args.tor is not False:
            local.offer(args.setup_tor)
        personal = PersonalNetwork(args.tor, args.tor_autostart, local.start)
        print("The dashboard and companion pairing use normal HTTPS. Privacy settings apply to LinkedIn.")
        browser = launch_browser(playwright, root, preference=args.browser)
        try:
            page = open_dashboard(browser)
            print("Sign in and use the dashboard in this window. Keep it open during your workflow.")
            sync = session_transport(page, network=personal)
            while True:
                poll_once(sync, root, network=personal)
                page.wait_for_timeout(1500)
        finally:
            browser.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Companion stopped.")
    except (BrowserLaunchError, BrowserBusy) as error:
        sys.exit(str(error))
    except ConnectionError:
        sys.exit("Dashboard closed, signed out or declined the request. Restart the companion and sign in.")
    except PlaywrightError:
        sys.exit("Playwright lost the browser or could not reach the dashboard. Check the window and HTTPS connection.")
    except OSError:
        sys.exit("Cannot access the local companion files or start the worker. Check folder permissions and available space.")
    except (RuntimeError, ValueError):
        sys.exit("Invalid local profile or dashboard response. Check the companion version and reconnect.")
