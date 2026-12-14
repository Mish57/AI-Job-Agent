"""Windows-only smoke test of the actual downloaded Python launcher against a local fixture."""
import ctypes
import io
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Event, Thread
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
import zipfile

import test_public_deployment as public_tests


@unittest.skipUnless(os.name == "nt" and os.getenv("JOB_AGENT_TEST_PYTHON_LAUNCHER") == "1",
                     "Requires a disposable Windows desktop with approved Python and Edge")
class PythonLauncherTests(unittest.TestCase):
    def test_downloaded_launcher_first_and_repeat_start(self):
        case = public_tests.PublicDeploymentTests("test_companion_download_is_self_contained")
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.login()
        response = case.client.get("/api/desktop/download", base_url=public_tests.ORIGIN)
        self.assertEqual(response.status_code, 200)
        with tempfile.TemporaryDirectory(prefix="Job Agent launcher ") as temp:
            folder = Path(temp)
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                archive.extractall(folder)
            seen = Event()

            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<title>Local sign-in fixture</title><h1>Sign in</h1>")
                    if self.path == "/login":
                        seen.set()

            server = HTTPServer(("127.0.0.1", 0), Handler)
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                # Only the disposable extracted fixture points at a local test page.
                source = folder / "companion.py"
                original = source.read_text(encoding="utf-8")
                replaced = original.replace(public_tests.ORIGIN, "http://127.0.0.1:%d" % server.server_port)
                self.assertNotEqual(original, replaced)
                source.write_text(replaced, encoding="utf-8")
                user = folder / "private"
                user.mkdir()
                env = dict(os.environ, LOCALAPPDATA=str(user))
                for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
                    env.pop(key, None)
                ui = ctypes.WinDLL("user32", use_last_error=True)
                ui.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
                ui.FindWindowW.restype = ctypes.c_void_p
                ui.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
                self.assertFalse(ui.FindWindowW(None, "Job Agent"), "Run on a clean test desktop")
                marker = folder / ".venv" / "job-agent-ready.txt"
                self.assertFalse(marker.exists())
                for attempt in (1, 2):
                    seen.clear()
                    log = folder / ("launch-%s.log" % attempt)
                    with log.open("wb") as output:
                        process = subprocess.Popen(["cmd.exe", "/d", "/c", "call", "Start Job Agent.bat"],
                                                   cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                                   stdout=output, stderr=subprocess.STDOUT)
                        try:
                            deadline = time.monotonic() + 180
                            while not seen.wait(0.5):
                                if process.poll() is not None or time.monotonic() > deadline:
                                    self.fail("Launcher did not reach the local browser fixture:\n" +
                                              log.read_text(errors="replace"))
                            self.assertTrue(marker.is_file())
                            window = ui.FindWindowW(None, "Job Agent")
                            self.assertTrue(window, "Desktop companion window missing")
                            self.assertTrue(ui.PostMessageW(window, 0x0010, 0, 0))
                            self.assertEqual(process.wait(timeout=45), 0)
                        finally:
                            if process.poll() is None:
                                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                               capture_output=True, check=False)
                                process.wait(timeout=15)
                    result = log.read_text(errors="replace")
                    self.assertEqual("Installing required dependencies." in result, attempt == 1, result)
                    print("Actual batch launch %s reached the local browser and exited successfully." % attempt)
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
