"""Browser order, profile binding and optional installed-channel integration tests."""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import MagicMock, patch

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from applier import JobApplier
from browser_accounts import connect_account, verify_account
from browser_selection import BINDING, SETTINGS, BrowserLaunchError, launch_browser
from test_browser_accounts import FixtureBrowser
from user_storage import read_json, write_json


class MockLaunchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.pw = MagicMock()
        self.browser = self.pw.chromium
        self.log = StringIO()
        output = redirect_stdout(self.log)
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def launch(self, **options):
        return launch_browser(self.pw, self.root, **options)

    def test_default_and_explicit_selection_and_reset(self):
        self.launch()
        self.browser.launch.assert_called_once_with(headless=False)
        for preference, channel in (("edge", "msedge"), ("chrome", "chrome"), ("chromium", None)):
            self.launch(preference=preference)
            self.launch()
            for call in self.browser.launch.call_args_list[-2:]:
                self.assertEqual(call.kwargs.get("channel"), channel)
            self.assertEqual(read_json(self.root / SETTINGS)["preference"], preference)
        self.launch(preference="edge")
        self.launch(preference="auto")
        self.browser.launch.assert_called_with(headless=False)

    def test_spawn_unknown_falls_back_to_edge_and_remembers_it(self):
        self.browser.launch.side_effect = [PlaywrightError("BrowserType.launch: spawn UNKNOWN"), "edge", "edge"]
        self.assertEqual(self.launch(), "edge")
        self.assertEqual(self.launch(), "edge")
        self.assertEqual([c.kwargs.get("channel") for c in self.browser.launch.call_args_list],
                         [None, "msedge", "msedge"])
        self.assertEqual(read_json(self.root / SETTINGS), {"preference":"auto", "last":"edge"})
        for text in ("spawn UNKNOWN", "Trying fallback Microsoft Edge", "Microsoft Edge launched successfully"):
            self.assertIn(text, self.log.getvalue())

    def test_chrome_after_two_failures(self):
        self.browser.launch.side_effect = [FileNotFoundError(), PermissionError(), "chrome"]
        self.assertEqual(self.launch(), "chrome")
        self.assertEqual([c.kwargs.get("channel") for c in self.browser.launch.call_args_list],
                         [None, "msedge", "chrome"])
        self.assertIn("executable not found", self.log.getvalue())
        self.assertIn("access denied", self.log.getvalue())

    def test_diagnostics_hide_sensitive_playwright_details(self):
        self.browser.launch.side_effect = PlaywrightError("spawn UNKNOWN\n--user-data-dir=private-email secret-token")
        with self.assertRaises(BrowserLaunchError) as caught:
            self.launch()
        output = self.log.getvalue() + str(caught.exception)
        for label in ("Playwright Chromium", "Microsoft Edge", "Google Chrome", "install chromium"):
            self.assertIn(label, output)
        self.assertNotIn("private-email", output)
        self.assertNotIn("secret-token", output)
        self.assertFalse((self.root / SETTINGS).exists())

    def test_persistent_fallback_and_account_binding(self):
        profile = self.root / "account1"
        self.browser.launch_persistent_context.side_effect = [PlaywrightError("spawn UNKNOWN"), "edge", "edge"]
        self.assertEqual(self.launch(profile=profile), "edge")
        calls = self.browser.launch_persistent_context.call_args_list
        self.assertEqual(calls[0].kwargs["user_data_dir"], profile / "chromium")
        self.assertEqual(calls[1].kwargs["user_data_dir"], profile / "edge")
        self.assertEqual(calls[1].kwargs["channel"], "msedge")
        (profile / "edge").mkdir()
        self.launch(preference="chrome")
        self.assertEqual(self.launch(profile=profile, verified=True), "edge")
        self.assertEqual(calls[1], calls[2])
        self.assertEqual(read_json(self.root / SETTINGS)["last"], "chrome")
        self.browser.launch_persistent_context.side_effect = PermissionError()
        with self.assertRaisesRegex(BrowserLaunchError, "Switch"):
            self.launch(profile=profile, verified=True)
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[3], calls[1])

    def test_legacy_profile_and_untrusted_binding(self):
        profile = self.root / "old"
        (profile / "Default").mkdir(parents=True)
        self.launch(preference="edge")
        self.launch(profile=profile, verified=True)
        self.browser.launch_persistent_context.assert_called_once_with(user_data_dir=profile, headless=False)
        write_json(profile / BINDING, {"browser":"../other"})
        with self.assertRaises(BrowserLaunchError):
            self.launch(profile=profile, verified=True)
        self.assertEqual(self.browser.launch_persistent_context.call_count, 1)

    def test_applier_uses_companion_selection_without_browser_overrides(self):
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root)), patch("applier.time.sleep"):
            launch_browser(self.pw, self.root / "AIJobAgentCompanion", preference="edge")
            applier = JobApplier(session_dir=self.root / "user-one")
            applier.standard_browser = True
            applier.playwright = self.pw
            applier.start_session()
            self.browser.launch_persistent_context.assert_called_once_with(
                user_data_dir=self.root / "user-one" / "edge", channel="msedge", headless=False)


    def test_opt_in_local_proxy_kept_in_browser_fallback(self):
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root), JOB_AGENT_TOR_PRIVACY="1"), \
                patch("proxy_manager.ProxyManager.is_tor", return_value=True), patch("applier.time.sleep"):
            applier = JobApplier(session_dir=self.root / "user-proxy")
            applier.standard_browser = True
            applier.playwright = self.pw
            self.browser.launch_persistent_context.side_effect = [PlaywrightError("spawn UNKNOWN"), MagicMock()]
            applier.start_session()
            self.assertEqual(self.browser.launch_persistent_context.call_count, 2)
            for call in self.browser.launch_persistent_context.call_args_list:
                self.assertEqual(call.kwargs["proxy"], {"server": "socks5://127.0.0.1:9050"})

    def test_opt_in_proxy_unavailable_does_not_launch_directly(self):
        with patch.dict(os.environ, LOCALAPPDATA=str(self.root), JOB_AGENT_TOR_PRIVACY="1"), \
                patch("proxy_manager.ProxyManager.is_tor", return_value=False):
            applier = JobApplier(session_dir=self.root / "user-proxy")
            applier.standard_browser = True
            applier.playwright = self.pw
            with self.assertRaisesRegex(RuntimeError, "Tor verification failed"):
                applier.start_session()
            self.browser.launch_persistent_context.assert_not_called()


    def test_tor_preference_persists_until_explicitly_disabled(self):
        from companion import configure_network
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(configure_network(self.root))
            self.assertTrue(configure_network(self.root, True))
            self.assertTrue(configure_network(self.root))
            self.assertEqual(os.environ["JOB_AGENT_TOR_PRIVACY"], "1")
            self.assertFalse(configure_network(self.root, False))
            self.assertFalse(configure_network(self.root))
            self.assertNotIn("JOB_AGENT_TOR_PRIVACY", os.environ)

    def test_backend_tor_is_opt_in_and_requires_verified_exit(self):
        from production_server import configure_backend_network
        import llm_engine
        from proxy_manager import NetworkHealth
        app = MagicMock()
        with patch.dict(os.environ, {}, clear=True), patch("proxy_manager.ProxyManager.is_tor") as check:
            app.extensions = {"backend_network": NetworkHealth(False)}
            self.assertFalse(configure_backend_network(app))
            check.assert_not_called()
            os.environ["JOB_AGENT_BACKEND_TOR"] = "1"
            check.return_value = False
            config = llm_engine.Settings(True, "gemini", "fixture", "fake-key", "3", "0")
            with patch("google.genai.Client") as sdk:
                with self.assertRaisesRegex(llm_engine.Unavailable, "Tor verification failed"):
                    llm_engine.Gemini(config).generate("test", {})
                sdk.assert_not_called()
                check.return_value = True
                sdk.return_value.__enter__.return_value.models.generate_content.return_value.text = '{"ok":true}'
                self.assertEqual(llm_engine.Gemini(config).generate("test", {}), {"ok": True})
                opts = sdk.call_args.kwargs["http_options"]
                self.assertEqual(opts.client_args, {"proxy":"socks5h://127.0.0.1:9050", "trust_env":False})
                self.assertEqual(opts.async_client_args, opts.client_args)
            self.assertNotIn("ALL_PROXY", os.environ)


@unittest.skipUnless(os.environ.get("JOB_AGENT_TEST_INSTALLED_BROWSERS") == "1",
                     "Opt in on a PC with Edge, Chrome and Playwright Chromium")
class InstalledBrowserTests(unittest.TestCase):
    """Real visible browser processes with temporary profiles and offline fixtures."""

    def test_real_visible_browsers(self):
        with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
            for preference in ("auto", "edge", "chrome"):
                with self.subTest(preference=preference):
                    browser = launch_browser(pw, temp, preference=preference)
                    try:
                        page = browser.new_page(offline=True)
                        page.set_content("<title>Offline browser test</title>")
                        self.assertEqual(page.title(), "Offline browser test")
                        expected = "chromium" if preference == "auto" else preference
                        self.assertEqual(read_json(Path(temp) / SETTINGS)["last"], expected)
                    finally:
                        browser.close()

    def test_real_missing_bundle_edge_login_and_agent_verification(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, PLAYWRIGHT_BROWSERS_PATH=temp):
            root = Path(temp)
            with sync_playwright() as pw:
                self.assertFalse(Path(pw.chromium.executable_path).exists())
                dashboard = launch_browser(pw, root)
                try:
                    self.assertEqual(read_json(root / SETTINGS)["last"], "edge")
                finally:
                    dashboard.close()

                def fixture(user, name, verified=False):
                    directory = root / user
                    session = FixtureBrowser(pw, directory, name)
                    session.browser_context = launch_browser(pw, root, profile=directory, verified=verified, offline=True)
                    session.page = session.browser_context.pages[0]
                    session.browser_context.route("**/*", session.route)
                    self.addCleanup(session.stop_session)
                    return session

                first = fixture("one", "Alpha")
                try:
                    self.assertEqual(connect_account(first, Event(), timeout=12)["identity"], "alpha")
                    self.assertEqual(read_json(root / "one" / BINDING)["browser"], "edge")
                finally:
                    first.stop_session()
                second = fixture("two", "Beta")
                try:
                    second.page.goto("https://www.linkedin.com/feed/")
                    self.assertIsNone(second.page.evaluate("localStorage.getItem('fixture-member')"))
                finally:
                    second.stop_session()
                reopened = fixture("one", "Alpha", verified=True)
                try:
                    self.assertTrue(verify_account(reopened, Event(), "alpha"))
                    self.assertFalse(verify_account(reopened, Event(), "beta"))
                finally:
                    reopened.stop_session()
