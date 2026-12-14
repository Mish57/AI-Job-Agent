"""Local companion tests. Use a synthetic archive, simulated service and offline pages."""
import hashlib
import io
from pathlib import Path
import tarfile
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

from browser_accounts import _account_evidence, _network_failure, connect_account
from companion import OptionalTor, run_job, tor_ready
from proxy_manager import NetworkHealth
from test_browser_accounts import FixtureBrowser


class CompanionTorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.job = {"id":"test", "mode":"connect", "generation":"a"*32}

    def test_optional_install_checks_archive_and_starts_one_loopback_client(self):
        source = io.BytesIO()
        with tarfile.open(fileobj=source, mode="w:gz") as bundle:
            for name in ("tor/tor.exe", "tor/crypto.dll", "tor/unrelated.exe"):
                item = tarfile.TarInfo(name)
                item.size = 4
                bundle.addfile(item, io.BytesIO(b"fake"))
        data = source.getvalue()
        local = OptionalTor(self.root)
        with (patch("companion.__file__", str(self.root / "companion.py")),
              patch("companion.requests.get") as download, patch("companion.subprocess.Popen") as launch,
              patch("companion.service_status", return_value="not installed"),
              patch("companion.BUNDLE_HASH", hashlib.sha256(data).hexdigest())):
            response = download.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [b"untrusted"]
            with self.assertRaisesRegex(RuntimeError, "checksum"):
                local.install()
            self.assertFalse(local.archive.exists())
            response.iter_content.return_value = [data]
            local.install()
            launch.assert_not_called()
            local.archive.write_bytes(b"changed")
            self.assertIn("checksum", local.start())
            launch.assert_not_called()
            local.archive.write_bytes(data)
            launch.return_value.poll.return_value = None
            try:
                self.assertEqual(local.start(), "starting")
                self.assertEqual(local.start(), "starting")
                launch.assert_called_once()
                folder = launch.call_args.kwargs["cwd"]
                self.assertNotIn("GEMINI_API_KEY", launch.call_args.kwargs["env"])
                self.assertTrue((folder / "crypto.dll").exists())
                self.assertFalse((folder / "unrelated.exe").exists())
                config = (folder / "torrc").read_text()
                self.assertIn("SocksPort 127.0.0.1:9050", config)
                self.assertIn("ControlPort 0", config)
            finally:
                local.close()
            launch.return_value.terminate.assert_called_once()

    def test_existing_listener_wins_and_no_start_without_authorization(self):
        start = Mock()
        with patch("proxy_manager.service_status", return_value="listening"), \
                patch("proxy_manager.ProxyManager.is_tor", return_value=True):
            health = NetworkHealth(True, True, start)
            health._check(True)
            self.assertTrue(health.verified)
        with patch("proxy_manager.service_status", return_value="not installed"):
            NetworkHealth(True, False, start)._check(False)
        start.assert_not_called()

    def test_authorized_setup_fallback_only_when_service_absent(self):
        start = Mock(return_value="starting")
        health = NetworkHealth(True, True, start)
        with patch("proxy_manager.service_status", side_effect=["access denied", "not installed", "not installed"]):
            health._check(True)
            self.assertEqual(health.service, "access denied")
            start.assert_not_called()
            health._check(True)
            start.assert_called_once_with()
            self.assertEqual(health.service, "starting")
            self.assertFalse(health.verified)
            health._check(False)
            start.assert_called_once_with()

    def test_new_connect_checks_again_and_waits_with_live_logs(self):
        health = Mock(enabled=True, autostart=True)
        health.status.side_effect = [
            dict(checking=True, verified=True, service="listening"),
            dict(checking=False, verified=False, service="starting"),
            dict(checking=False, verified=True, service="listening"),
        ]
        sync = Mock(return_value={})
        with patch("companion.time.sleep"):
            self.assertTrue(tor_ready("test", health, sync))
        self.assertTrue(health.status.call_args_list[0].kwargs["refresh"])
        messages = [call.args[0]["events"][0]["text"] for call in sync.call_args_list]
        self.assertIn("startup", messages[0])
        self.assertIn("Waiting", messages[1])
        self.assertIn("verified", messages[2])

    def test_failed_or_cancelled_preflight_never_launches_or_replaces_profile(self):
        health = Mock(enabled=True, autostart=True)
        with patch("companion.subprocess.Popen") as launch, patch("companion.prepare") as prepare:
            for state, stop in (("not installed", False), ("access denied", False), ("starting", True)):
                health.status.return_value = dict(checking=False, verified=False, service=state)
                sync = Mock(return_value={"stop":stop})
                run_job(self.job, self.root, sync, health=health)
                self.assertEqual(sync.call_args.args[0]["result"], 1)
                if not stop:
                    self.assertIn("No direct connection", str(sync.call_args))
            launch.assert_not_called()
            prepare.assert_not_called()

    def test_unverified_listener_times_out(self):
        health = Mock(enabled=True, autostart=True)
        health.status.return_value = dict(checking=False, verified=False, service="listening")
        sync = Mock(return_value={})
        with patch("companion.time.monotonic", side_effect=[0, 76]):
            self.assertFalse(tor_ready("test", health, sync))
        self.assertIn("not confirmed", str(sync.call_args))

    def test_redacted_browser_diagnostics(self):
        for code, reason in (("ERR_NAME_NOT_RESOLVED", "DNS"), ("ERR_CERT_DATE_INVALID", "TLS"),
                             ("ERR_CONNECTION_RESET", "network"), ("ERR_SOCKS_CONNECTION_FAILED", "Proxy"),
                             ("ERR_TIMED_OUT", "timed out")):
            result = _network_failure("net::" + code + " https://example.invalid/?token=secret")
            self.assertIn(reason, result)
            self.assertNotIn("secret", result)

    def test_real_browser_mock_rejection_and_challenge(self):
        with sync_playwright() as pw:
            browser = FixtureBrowser(pw, None, "Example", complete_login=False)
            browser.start_session()
            try:
                for code, reason in ((403,"Access denied"), (429,"rate limit"), (503,"unavailable")):
                    browser.route = lambda route: route.fulfill(status=code, content_type="text/html", body="Denied")
                    browser.browser_context.unroute("**/*")
                    browser.browser_context.route("**/*", browser.route)
                    with self.assertRaisesRegex(RuntimeError, reason):
                        connect_account(browser, Event(), timeout=2)
                browser.browser_context.unroute("**/*")
                browser.browser_context.route("**/*", lambda route: route.fulfill(
                    content_type="text/html", body="<p id='error-for-password'>Private form content</p>"))
                browser.page.goto("https://www.linkedin.com/login")
                self.assertIn("sign-in problem", _account_evidence(browser.page, False)[1])
                browser.page.goto("https://www.linkedin.com/checkpoint/challenge")
                self.assertIn("security check", _account_evidence(browser.page, False)[1])
            finally:
                browser.stop_session()
