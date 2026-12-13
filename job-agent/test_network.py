"""Local proxy routing tests. No forwarding to Tor, LinkedIn or a live AI service."""
import os
from pathlib import Path
import socketserver
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from playwright.sync_api import Error as PlaywrightError, sync_playwright
import requests

import llm_engine
from browser_selection import BrowserLaunchError, launch_browser
from companion import PersonalNetwork
from proxy_manager import NetworkHealth, ProxyManager, SOCKS, service_status
from user_storage import read_json, write_json


class PrivacyTests(unittest.TestCase):
    def test_unavailable_and_duplicate_service_start(self):
        with (patch("proxy_manager.listening", return_value=False), patch("proxy_manager._service") as sc,
              patch("proxy_manager.shutil.which", return_value=None) as installed,
              patch("proxy_manager.Path.is_file", return_value=False)):
            sc.return_value = "not installed"
            self.assertEqual(service_status(True), "not installed")
            sc.assert_called_once_with("query")
            installed.return_value = "tor.exe"
            self.assertIn("not registered", service_status(True))
            sc.reset_mock()
            sc.side_effect = ["stopped", "starting", "starting", "running"]
            for expected in ("starting", "starting", "running"):
                self.assertEqual(service_status(True), expected)
            self.assertEqual([call.args[0] for call in sc.call_args_list], ["query","start","query","query"])
        with patch("proxy_manager.listening", return_value=True), patch("proxy_manager._service") as sc:
            self.assertEqual(service_status(True), "listening")
            sc.assert_not_called()

    def test_verdict_must_be_positive_no_redirect_or_unrequested_ip(self):
        with patch("proxy_manager.requests.Session") as session:
            client = session.return_value.__enter__.return_value
            response = client.get.return_value
            response.status_code = 200
            response.json.return_value = {"IsTor":True, "IP":"203.0.113.5"}
            manager = ProxyManager()
            self.assertEqual(manager.check(), (True, None))
            self.assertEqual(manager.get_ip(), "203.0.113.5")
            self.assertFalse(client.trust_env)
            self.assertEqual(client.get.call_args.kwargs["proxies"], {"http":SOCKS, "https":SOCKS})
            self.assertFalse(client.get.call_args.kwargs["allow_redirects"])
            response.status_code = 302
            self.assertFalse(manager.is_tor())
            response.status_code = 200
            for body in (None, {}, {"IsTor":False}, {"IsTor":"true"}):
                response.json.return_value = body
                self.assertFalse(manager.is_tor())
            client.get.side_effect = requests.ConnectionError("synthetic failure")
            with self.assertRaisesRegex(RuntimeError, "verification failed"):
                manager.require()

    def test_preferences_are_per_account_and_local_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ), patch.object(NetworkHealth, "status", return_value={}):
            first, second = Path(tmp) / "one", Path(tmp) / "two"
            control = PersonalNetwork()
            control.pair(first)
            control.handle({"action":"save", "tor":True, "autostart":True})
            self.assertEqual(read_json(first / "network-settings.json"), {"tor":True,"autostart":True})
            self.assertFalse((second / "network-settings.json").exists())
            with self.assertRaises(ConnectionError):
                control.pair(second)
            control.busy = True
            self.assertIn("error", control.handle({"action":"save","tor":False,"autostart":False}))
            other = PersonalNetwork()
            other.pair(second)
            self.assertFalse(other.health.enabled)
            restored = PersonalNetwork()
            restored.pair(first)
            self.assertTrue(restored.health.enabled and restored.health.autostart)
            self.assertIn("error", restored.handle({"action":"save","tor":"0","autostart":False}))
            write_json(second / "network-settings.json", {"tor":"yes"})
            with self.assertRaises(ValueError):
                PersonalNetwork().pair(second)

    def test_changed_network_must_reconnect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "edge").mkdir()
            write_json(root / "linkedin-browser.json", {"browser":"edge","tor":True})
            with self.assertRaisesRegex(BrowserLaunchError, "Network mode changed"):
                launch_browser(None, root, profile=root, verified=True)


class RejectSocks(socketserver.StreamRequestHandler):
    """Record only the destination of the SOCKS handshake, then reject it."""
    def handle(self):
        self.connection.settimeout(3)
        try:
            hello = self.rfile.read(2)
            if len(hello) != 2 or hello[0] != 5:
                return
            self.rfile.read(hello[1])
            self.wfile.write(b"\x05\x00")
            if self.rfile.read(4) != b"\x05\x01\x00\x03":
                return
            size = self.rfile.read(1)
            if not size:
                return
            self.server.targets.add(self.rfile.read(size[0]).decode("ascii"))
            self.rfile.read(2)
            self.wfile.write(b"\x05\x05\x00\x01" + bytes(6))
        except OSError:
            pass


class LocalSocksTests(unittest.TestCase):
    def setUp(self):
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), RejectSocks)
        self.server.daemon_threads = True
        self.server.targets = set()
        self.addCleanup(self.server.server_close)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.endpoint = f"127.0.0.1:{self.server.server_address[1]}"

    def test_requests_uses_socks_even_with_no_proxy(self):
        with patch.dict(os.environ, NO_PROXY="*"):
            self.assertFalse(ProxyManager("socks5h://" + self.endpoint).is_tor())
        self.assertIn("check.torproject.org", self.server.targets)

    def test_installed_gemini_sdk_sends_socks_handshake_and_fails_closed(self):
        config = llm_engine.Settings(True, "gemini", "test-model", "synthetic-key", "3", "0")
        with (patch.dict(os.environ, JOB_AGENT_BACKEND_TOR="1", NO_PROXY="*",
                         GOOGLE_GEMINI_BASE_URL="https://fixture.invalid", GOOGLE_GENAI_USE_VERTEXAI="false"),
              patch.object(ProxyManager, "is_tor", return_value=True),
              patch("llm_engine.SOCKS", "socks5h://" + self.endpoint)):
            with self.assertRaises(Exception) as error:
                llm_engine.Gemini(config).generate("fixture", {})
            self.assertIn("fixture.invalid", self.server.targets, type(error.exception).__name__)

    def test_persistent_browser_socks_handshakes(self):
        choices = ["chromium"]
        if os.environ.get("JOB_AGENT_TEST_INSTALLED_BROWSERS") == "1":
            choices += ["edge", "chrome"]
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            for choice in choices:
                with self.subTest(browser=choice):
                    root = Path(tmp) / choice
                    context = launch_browser(pw, root, profile=root, preference=choice, headless=True,
                                             proxy={"server":"socks5://" + self.endpoint})
                    try:
                        self.assertEqual(read_json(root / "linkedin-browser.json"), {"tor":True, "browser":choice})
                        target = choice + ".invalid"
                        with self.assertRaises(PlaywrightError):
                            context.pages[0].goto("https://" + target, timeout=5000)
                        self.assertIn(target, self.server.targets)
                    finally:
                        context.close()
