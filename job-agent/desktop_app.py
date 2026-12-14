"""Windows companion UI. Only the Playwright thread touches a page or paired settings."""
import ctypes
from datetime import datetime
from pathlib import Path
from queue import Queue
import subprocess
import sys
from threading import Event, Thread
import tkinter as tk
from tkinter import messagebox, ttk

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from browser_selection import BROWSERS, SETTINGS, BrowserLaunchError, companion_root, launch_browser
from companion import OptionalTor, PersonalNetwork, child_environment, open_dashboard, poll_once, session_transport
from proxy_manager import service_hint, service_status
from user_storage import BrowserBusy, browser_lease, private_directory, read_json, write_json

BG, PANEL, BLUE, BROWN, INK = "#f5efe5", "#fffdf8", "#245b91", "#805c43", "#26364a"
CHOICES = {"auto": "Automatic", **BROWSERS}


def launch_action(args):
    # The registered command always supplies --protocol as a separate, fixed argument.
    if not args or args in (["--protocol", "jobagent://open"], ["--protocol", "jobagent://open/"]):
        return "open"
    if args == ["--install-tor"]:
        return "setup"
    return None


def install_chromium():
    import playwright
    driver = Path(playwright.__file__).parent / "driver"
    result = subprocess.run(
        [str(driver / "node.exe"), str(driver / "package" / "cli.js"), "install",
         "--no-shell", "--no-remove", "chromium"], env=child_environment(),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=600)
    return result.returncode == 0


class DesktopSession:
    def __init__(self, root, local):
        self.root, self.local = root, local
        self.messages, self.commands = Queue(), Queue()
        self.stop = Event()

    def report(self, kind, value):
        self.messages.put((kind, value))

    def run(self, setup=False):
        try:
            if setup:
                self.report("status", "Checking optional Tor installation…")
                if self.local.archive.is_file() and self.local.verified(self.local.archive.read_bytes()):
                    self.report("note", "Tor is already installed. Enable it after signing in.")
                elif service_status().startswith(("not installed", "not registered")):
                    if not self.local.offer(True):
                        self.report("warning", "Tor setup failed. Check connectivity or use the verified offline bundle. "
                                    "Network preferences were not changed.")
                    else:
                        self.report("note", "Tor installed. Sign in to enable privacy and authorize startup.")
                else:
                    self.report("note", "Existing service detected. No additional client installed.")
            if self.stop.is_set():
                return
            network = PersonalNetwork(local_start=self.local.start)
            with sync_playwright() as pw:
                self.report("status", "Opening your browser…")
                browser = launch_browser(pw, self.root)
                try:
                    choice = read_json(self.root / SETTINGS).get("last")
                    self.report("browser", BROWSERS.get(choice, "Browser open"))
                    page = open_dashboard(browser)
                    self.report("status", "Sign in to the dashboard in your browser.")
                    last = None

                    def tick():
                        nonlocal last
                        if self.stop.is_set():
                            raise InterruptedError
                        while not self.commands.empty():
                            command = self.commands.get_nowait()
                            if command == "open":
                                page.bring_to_front()
                            elif network.health:
                                result = network.handle(command)
                                if "error" in result:
                                    self.report("warning", result["error"])
                                elif command["action"] == "save":
                                    self.report("note", "Saved on this PC. Use Switch for an existing LinkedIn connection.")
                                    last = None
                        if network.health:
                            state = network.handle({"action": "status"})
                            if state != last:
                                self.report("network", state)
                                last = state

                    sync = session_transport(page, network=network, tick=tick)
                    while True:
                        poll_once(sync, self.root, network=network)
                        tick()
                        page.wait_for_timeout(1000)
                finally:
                    browser.close()
        except BrowserLaunchError:
            self.report("status", "Browser unavailable. Install Chromium below or check Edge or Chrome.")
        except InterruptedError:
            self.report("status", "Companion stopped.")
        except ConnectionError:
            self.report("status", "Session ended. Open the dashboard to sign in again.")
        except PlaywrightError:
            self.report("status", "Browser closed or dashboard unreachable. Check your connection and reopen.")
        except (OSError, ValueError, RuntimeError):
            self.report("status", "Cannot access the local profile or worker. Check permissions and restart.")
        except Exception:
            self.report("status", "Connection interrupted. Restart the companion.")
        finally:
            self.report("closed", None)


class Window:
    def __init__(self, win, root, local, signal, setup):
        self.win, self.root, self.local, self.signal = win, root, local, signal
        self.session = DesktopSession(root, local)
        self.thread = None
        self.pending = None
        self.busy = False
        self.saved = None
        self.history = []
        win.title("Job Agent")
        win.configure(bg=BG)
        win.protocol("WM_DELETE_WINDOW", self.exit)
        if getattr(sys, "frozen", False):
            win.iconbitmap(str(Path(sys._MEIPASS) / "jobagent.ico"))
        win.option_add("*Font", "{Segoe UI} 10")
        box = tk.Frame(win, bg=BG, padx=24, pady=18)
        box.pack(fill="both", expand=True)
        tk.Label(box, text="Job Agent", bg=BG, fg=INK, font=("Segoe UI", 19, "bold")).pack(anchor="w")
        self.status = tk.StringVar()
        self.browser = tk.StringVar(value="Starting")
        self.note = tk.StringVar()
        self.network = tk.StringVar()
        card = tk.Frame(box, bg=PANEL, padx=16, pady=14)
        card.pack(fill="x", pady=12)
        self.label(card, self.status, BLUE)
        self.label(card, self.browser)
        row = self.row(card)
        self.button(row, "Open dashboard", self.open, BLUE)
        self.button(row, "Restart", self.restart)
        row = self.row(card)
        try:
            preference = read_json(root / SETTINGS).get("preference")
        except ValueError:
            preference = "auto"
        self.choice = ttk.Combobox(row, state="readonly", values=list(CHOICES.values()), width=20)
        self.choice.set(CHOICES.get(preference, "Automatic"))
        self.choice.pack(side="left", padx=(0, 8))
        self.choice.bind("<<ComboboxSelected>>", self.select_browser)
        self.install = self.button(row, "Install Chromium", self.download)
        tk.Label(box, text="LinkedIn privacy", bg=BG, fg=INK, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        self.label(box, self.network)
        self.tor, self.startup = tk.BooleanVar(), tk.BooleanVar()
        self.controls = []
        for text, var in (("Require Tor for LinkedIn", self.tor), ("Allow automatic Tor startup", self.startup)):
            check = tk.Checkbutton(box, text=text, variable=var, bg=BG, fg=INK, activebackground=BG)
            check.pack(anchor="w")
            self.controls.append(check)
        row = self.row(box)
        self.controls += [self.button(row, "Save", self.save, BLUE),
                          self.button(row, "Verify", lambda: self.session.commands.put({"action": "verify"}))]
        self.setup = self.button(row, "Set up Tor", self.setup_tor)
        self.label(box, self.note, BROWN)
        row = self.row(box)
        self.button(row, "View diagnostics", self.logs)
        self.button(row, "Exit", self.exit)
        self.start(setup)
        win.after(150, self.update)

    @staticmethod
    def label(parent, var, color=INK):
        tk.Label(parent, textvariable=var, fg=color, bg=parent["bg"], wraplength=390,
                 justify="left", anchor="w", width=46).pack(fill="x", pady=3)

    @staticmethod
    def row(parent):
        row = tk.Frame(parent, bg=parent["bg"])
        row.pack(fill="x", pady=6)
        return row

    @staticmethod
    def button(parent, text, command, color=BROWN):
        btn = tk.Button(parent, text=text, command=command, padx=12, pady=5, relief="flat",
                        cursor="hand2", bg=color, fg="white", activebackground=INK, activeforeground="white")
        btn.pack(side="left", padx=(0, 8))
        return btn

    def log(self, text):
        # Only fixed UI messages. No worker output, command lines, accounts or exception strings.
        self.history = (self.history + [datetime.now().strftime("%H:%M:%S") + "  " + text])[-100:]

    def logs(self):
        dialog = tk.Toplevel(self.win, bg=BG)
        dialog.title("Job Agent diagnostics")
        text = tk.Text(dialog, width=70, height=18, wrap="word", bg=PANEL, fg=INK)
        text.pack(padx=14, pady=14, expand=True, fill="both")
        text.insert("1.0", "\n".join(self.history))
        text.configure(state="disabled")
        text.see("end")

    def select_browser(self, _event):
        key = list(CHOICES)[self.choice.current()]
        write_json(self.root / SETTINGS, {"preference": key})
        self.note.set("Browser saved. Restart to apply, then use Switch to move an existing LinkedIn connection.")

    def save(self):
        self.session.commands.put({"action": "save", "tor": self.tor.get(), "autostart": self.startup.get()})

    def offline(self):
        self.busy = False
        self.saved = None
        self.network.set("Sign in before changing this account’s settings.")
        self.tor.set(False)
        self.startup.set(False)
        for button in self.controls:
            button.configure(state="disabled")

    def start(self, setup=False):
        self.offline()
        self.note.set("")
        self.session = DesktopSession(self.root, self.local)
        self.thread = Thread(target=self.session.run, args=(setup,))
        self.thread.start()

    def open(self):
        if not self.thread:
            self.start()
        else:
            self.session.commands.put("open")

    def request(self, action):
        if self.busy and not messagebox.askyesno("Job Agent", "Stop the current browser workflow?"):
            return
        self.pending = action
        self.session.stop.set()
        self.status.set("Closing the browser…")

    def restart(self):
        self.request("restart")

    def setup_tor(self):
        if messagebox.askyesno("Optional Tor", "Restart and install the verified Tor Project client on this PC "
                               "if a service is unavailable? Sign in afterwards to enable it."):
            self.request("setup")

    def exit(self):
        self.request("exit")

    def download(self):
        if not messagebox.askyesno("Install Chromium", "Download Playwright Chromium for this Windows account? "
                                   "This is optional if Edge or Chrome works."):
            return
        self.install.configure(state="disabled")
        self.note.set("Downloading Chromium…")

        def download():
            try:
                ok = install_chromium()
            except (OSError, subprocess.SubprocessError):
                ok = False
            self.downloads.put(ok)

        self.downloads = Queue()
        Thread(target=download, daemon=True).start()

    def apply_network(self, state):
        self.busy = state["busy"]
        self.status.set("Connected · Browser workflow active" if self.busy else "Connected · Personal browser online")
        values = state["tor"], state["autostart"]
        if self.saved != values:
            self.tor.set(values[0])
            self.startup.set(values[1])
            self.saved = values
        for control in self.controls:
            control.configure(state="disabled" if self.busy else "normal")
        if not state["tor"]:
            message = "Direct connection"
        elif state["checking"]:
            message = "Verifying Tor…"
        elif state["verified"]:
            message = "Tor exit verified"
        elif state["service"].startswith(("not installed", "not registered")):
            message = ("Blocked. Allow automatic startup and save, or start your own Tor service."
                       if self.local.archive.exists() and not state["autostart"]
                       else "Blocked. Choose Set up Tor or check your local Tor installation.")
        else:
            message = "Blocked. " + service_hint(state["service"]).replace("--setup-tor", "Set up Tor")
        self.network.set(message)
        self.log(self.status.get() + " · " + message)

    def update(self):
        if ctypes.windll.kernel32.WaitForSingleObject(ctypes.c_void_p(self.signal), 0) == 0:
            self.win.deiconify()
            self.win.lift()
            self.open()
        if hasattr(self, "downloads") and not self.downloads.empty():
            self.install.configure(state="normal")
            self.note.set("Chromium installed. Open or restart the dashboard." if self.downloads.get()
                          else "Download failed. Check your connection or install Edge or Chrome.")
        while not self.session.messages.empty():
            kind, value = self.session.messages.get_nowait()
            if kind == "closed":
                self.thread.join()
                self.thread = None
                self.offline()
                self.browser.set("Browser closed")
            elif kind == "network":
                self.apply_network(value)
            else:
                self.log(value)
                if kind == "warning":
                    messagebox.showwarning("Job Agent", value)
                elif kind == "browser":
                    self.browser.set(value)
                else:
                    getattr(self, kind).set(value)
        if self.pending and not self.thread:
            action, self.pending = self.pending, None
            if action == "exit":
                self.win.destroy()
                return
            self.start(action == "setup")
        self.win.after(150, self.update)


def main():
    action = launch_action(sys.argv[1:])
    if not action:
        return 2
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.restype = ctypes.c_void_p
    signal = kernel.CreateEventW(None, False, False, r"Local\JobAgent.OpenDashboard.v1")
    if not signal:
        return 1
    try:
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            kernel.SetEvent(ctypes.c_void_p(signal))
            return 0
        root = private_directory(companion_root())
        with browser_lease(root / "companion.lock"):
            local = OptionalTor(root)
            try:
                win = tk.Tk()
                Window(win, root, local, signal, action == "setup")
                win.mainloop()
            finally:
                local.close()
    except BrowserBusy:
        messagebox.showinfo("Job Agent", "Your companion is already running. Use its dashboard window.")
    finally:
        kernel.CloseHandle(ctypes.c_void_p(signal))
    return 0


if __name__ == "__main__":
    sys.exit(main())
