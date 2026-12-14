"""Companion unit and window tests. No real website or applicant accounts."""
import ctypes
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

from browser_selection import launch_browser
from companion import open_dashboard, runner_command


class PackagingTests(unittest.TestCase):
    def test_only_open_protocol(self):
        from desktop_app import launch_action
        self.assertEqual(launch_action([]), "open")
        for uri in ("jobagent://open", "jobagent://open/"):
            self.assertEqual(launch_action(["--protocol", uri]), "open")
        for uri in ("jobagent://open?key=abc", "jobagent://open#secret", "jobagent://open/path",
                    "jobagent://open@evil", "jobagent://install", "file:///C:/run.exe",
                    "jobagent://open%22", "--install-tor", "https://example.invalid"):
            self.assertIsNone(launch_action(["--protocol", uri]))
        self.assertIsNone(launch_action(["--protocol", "jobagent://open", "--install-tor"]))

    def test_frozen_worker_and_browser_preference(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable", str(Path(temp) / "JobAgent.exe")):
            self.assertEqual(runner_command(), [str(Path(temp) / "JobAgentWorker.exe"), "--desktop"])
            pw = Mock()
            pw.chromium.launch.side_effect = [FileNotFoundError(), "chrome", "chrome"]
            self.assertEqual(launch_browser(pw, temp), "chrome")
            self.assertEqual(launch_browser(pw, temp), "chrome")
            self.assertEqual([c.kwargs["channel"] for c in pw.chromium.launch.call_args_list],
                             ["msedge", "chrome", "chrome"])
        self.assertIn("frontend_runner.py", runner_command()[-2])

    @unittest.skipUnless(os.name == "nt", "Windows desktop")
    def test_real_window_and_duplicate_activation(self):
        import tkinter as tk
        from desktop_app import Window, main
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateEventW.restype = ctypes.c_void_p
        signal = kernel.CreateEventW(None, False, False, r"Local\JobAgent.OpenDashboard.v1")
        self.assertTrue(signal)
        self.addCleanup(kernel.CloseHandle, ctypes.c_void_p(signal))
        if ctypes.get_last_error() == 183:
            self.skipTest("Leave the running companion alone")
        with patch.object(sys, "argv", ["JobAgent.exe", "--protocol", "jobagent://open"]):
            self.assertEqual(main(), 0)
            self.assertEqual(kernel.WaitForSingleObject(ctypes.c_void_p(signal), 1000), 0)
        with tempfile.TemporaryDirectory() as temp, patch("desktop_app.DesktopSession.run"):
            win = tk.Tk()
            win.withdraw()
            try:
                app = Window(win, Path(temp), Mock(), signal, False)
                win.update()
                app.apply_network(dict(tor=True, autostart=True, service="listening", verified=True,
                                       checking=False, busy=False))
                self.assertIn("online", app.status.get())
                self.assertIn("verified", app.network.get())
                app.save()
                self.assertEqual(app.session.commands.get(timeout=1), dict(action="save",tor=True,autostart=True))
                app.logs()
                app.offline()
                self.assertFalse(app.tor.get())
            finally:
                win.destroy()

    @unittest.skipUnless(os.name == "nt" and os.environ.get("JOB_AGENT_TEST_INSTALLED_BROWSERS") == "1",
                         "Requires an interactive Windows desktop")
    def test_dashboard_follows_native_window(self):
        from http.server import HTTPServer, BaseHTTPRequestHandler
        from threading import Thread

        class Page(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b'<style>body{margin:0}main{width:100vw;height:100vh}</style><main></main>')

        server = HTTPServer(("127.0.0.1", 0), Page)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with patch("companion.ORIGIN", "http://127.0.0.1:%s" % server.server_port), sync_playwright() as pw:
            for scale in (1, 1.5):
                with self.subTest(scale=scale):
                    browser = pw.chromium.launch(channel="msedge", headless=False,
                                                 args=[f"--force-device-scale-factor={scale}"])
                    try:
                        page = open_dashboard(browser)
                        self.assertIsNone(page.viewport_size)
                        session = page.context.new_cdp_session(page)
                        window = session.send("Browser.getWindowForTarget")["windowId"]
                        sizes = []
                        for bounds in (dict(windowState="normal"), dict(width=720, height=520),
                                       dict(width=1040, height=680), dict(windowState="maximized"),
                                       dict(windowState="normal"), dict(windowState="fullscreen"),
                                       dict(windowState="normal")):
                            session.send("Browser.setWindowBounds", {"windowId":window, "bounds":bounds})
                            page.wait_for_timeout(450)
                            actual = session.send("Browser.getWindowBounds", {"windowId":window})["bounds"]
                            if "windowState" in bounds:
                                self.assertEqual(actual["windowState"], bounds["windowState"])
                            w,h,ratio,main_w,main_h = page.evaluate("""() => [innerWidth,innerHeight,devicePixelRatio,
                                document.querySelector('main').clientWidth, document.querySelector('main').clientHeight]""")
                            self.assertEqual((w,h), (main_w,main_h))
                            self.assertAlmostEqual(ratio, scale, places=1)
                            sizes.append((w,h))
                        self.assertNotEqual(sizes[1],sizes[2])
                        self.assertNotEqual(sizes[3],sizes[4])
                    finally:
                        browser.close()
