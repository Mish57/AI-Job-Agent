"""Run on the applicant's computer. No listening port, remote input or desktop sharing."""
import argparse
import base64
import json
import os
from pathlib import Path, PureWindowsPath
from queue import Empty, Queue
import re
import secrets
import subprocess
import sys
import tempfile
from threading import Thread
import time
from urllib.parse import urldefrag

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from browser_selection import BROWSERS, BrowserLaunchError, companion_root, launch_browser
from user_storage import AccountStore, BrowserBusy, browser_lease, end_process, private_directory, read_json, write_json


ORIGIN = "https://ai-job-agent-vm.tail89938f.ts.net"
RUNNER = [sys.executable, "-B", "-u", str(Path(__file__).with_name("frontend_runner.py")), "--desktop"]


def session_transport(page, origin=ORIGIN):
    """Use the dedicated dashboard context's cookie jar. Never inspect LinkedIn cookies."""
    def on_dashboard():
        return not page.is_closed() and urldefrag(page.url).url == origin + "/"

    while not on_dashboard():
        if page.is_closed():
            raise ConnectionError("Dashboard closed.")
        page.wait_for_timeout(300)
    csrf = page.locator('meta[name="csrf-token"]').get_attribute("content")
    headers = {"Origin": origin, "X-CSRF-Token": csrf, "X-Dashboard-Request": "1",
               "X-Companion-ID": secrets.token_hex(32)}

    def sync(packet):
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


def run_job(job, directory, sync, command=RUNNER):
    with tempfile.TemporaryDirectory(prefix="resume-", dir=directory) as temp:
        try:
            data = prepare(job, directory, Path(temp))
        except (OSError, ValueError, RuntimeError):
            sync({"id": job["id"], "result": 1, "events": [
                {"kind": "log", "text": "Local profile unavailable. Use Switch to reconnect on this computer."}]})
            return
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        for key in ("JOB_AGENT_DEMO_SECRET_KEY", "LINKEDIN_AGENT_SECRET_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
            env.pop(key, None)
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, encoding="utf-8", errors="replace", env=env,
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


def poll_once(sync, root, command=RUNNER):
    job = sync({})
    if job.get("stop"):
        return
    if not re.fullmatch("[a-f0-9]{32}", job["user_id"]):
        raise ValueError("Invalid workspace.")
    directory = private_directory(root / job["user_id"])
    if "id" in job:
        run_job(job, directory, sync, command)
    else:
        store = AccountStore(directory)
        if store.current().get("generation") not in (None, job.get("generation")):
            store.replace(False)


def configure_network(root, choice=None):
    path = root / "network-settings.json"
    saved = read_json(path)
    enabled = saved.get("tor") is True if isinstance(saved, dict) else False
    if choice is not None:
        enabled = choice
        write_json(path, {"tor": enabled})
    if enabled:
        os.environ["JOB_AGENT_TOR_PRIVACY"] = "1"
        print("Saved Tor privacy mode: local SOCKS service required for the LinkedIn browser.", flush=True)
    else:
        os.environ.pop("JOB_AGENT_TOR_PRIVACY", None)
    return enabled


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("auto", *BROWSERS),
                        help="Save a preference on this computer. Use auto to reset automatic selection.")
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--tor", dest="tor", action="store_true", default=None,
                         help="Save local Tor privacy preference for the LinkedIn browser.")
    network.add_argument("--no-tor", dest="tor", action="store_false",
                         help="Save direct browsing preference.")
    parser.set_defaults(tor=None)
    args = parser.parse_args()
    root = private_directory(companion_root())
    with browser_lease(root / "companion.lock"), sync_playwright() as playwright:
        configure_network(root, args.tor)
        browser = launch_browser(playwright, root, preference=args.browser)
        try:
            page = browser.new_page()
            page.goto(ORIGIN + "/login")
            print("Sign in and use the dashboard in this window. Keep it open during your workflow.")
            sync = session_transport(page)
            while True:
                poll_once(sync, root)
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
