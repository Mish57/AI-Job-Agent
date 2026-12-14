"""Playwright launch policy shared by the dashboard companion and LinkedIn worker."""
import os
import sys
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from user_storage import read_json, write_json


BROWSERS = {"chromium": "Playwright Chromium", "edge": "Microsoft Edge", "chrome": "Google Chrome"}
CHANNELS = {"edge": "msedge", "chrome": "chrome"}
SETTINGS = "browser-settings.json"
BINDING = "linkedin-browser.json"

# Frozen Playwright defaults to an empty directory inside the application.
# Reuse the standard per-user cache for optional Chromium downloads.
if getattr(sys, "frozen", False):
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"))


class BrowserLaunchError(RuntimeError):
    """Safe to display in the terminal and the user's activity stream."""


def companion_root():
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AIJobAgentCompanion"


def launch_reason(error):
    # Playwright's raw call log can contain paths, command lines and session data.
    message = str(error).lower()
    if "spawn unknown" in message:
        return "spawn UNKNOWN (Windows could not start the browser process)"
    if isinstance(error, FileNotFoundError) or any(word in message for word in
            ("executable doesn't exist", "not found", "enoent", "not installed", "distribution is not found")):
        return "browser executable not found"
    if isinstance(error, PermissionError) or any(word in message for word in
            ("permission denied", "access is denied", "eacces", "eperm", "blocked by")):
        return "access denied or blocked by device policy"
    if "singleton" in message or "profile in use" in message:
        return "profile is already open or locked"
    if "timeout" in message or isinstance(error, TimeoutError):
        return "browser startup timed out"
    if "closed" in message or "exited" in message:
        return "browser exited during startup"
    if isinstance(error, OSError) and getattr(error, "winerror", None):
        return f"Windows launch error {error.winerror}"
    return "Playwright could not start the browser"


def _read(path):
    try:
        value = read_json(path)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _profile_path(root, browser):
    # Pre-upgrade Chromium profiles lived directly in the generation directory.
    if browser == "chromium" and ((root / "Local State").exists() or (root / "Default").is_dir()):
        return root
    return root / browser


def launch_browser(playwright, settings_dir, *, preference=None, profile=None, verified=False, **options):
    """Use installed channels without custom executable paths or browser downloads."""
    settings_path = Path(settings_dir) / SETTINGS
    saved = _read(settings_path)
    choice = preference if preference is not None else saved.get("preference", "auto")
    if choice not in ("auto", *BROWSERS):
        choice = "auto"
    if preference is not None:
        # Explicitly choosing automatic resets any remembered success.
        saved = {"preference": choice}
        write_json(settings_path, saved)
    first = saved.get("last") if choice == "auto" else choice
    order = ["edge", "chrome", "chromium"] if getattr(sys, "frozen", False) else list(BROWSERS)
    if first in order:
        order.remove(first)
        order.insert(0, first)

    if profile is not None:
        profile = Path(profile)
        binding = profile / BINDING
        saved_binding = _read(binding)
        if (verified or binding.exists() or _profile_path(profile, "chromium") == profile) and (
                saved_binding.get("tor", False) is not bool(options.get("proxy"))):
            raise BrowserLaunchError("Network mode changed. Use Switch and sign in again before running the agent.")
        if verified:
            # Only the browser used for this connection may reuse its verified session.
            bound = saved_binding.get("browser")
            if not binding.exists() and _profile_path(profile, "chromium") == profile:
                bound = "chromium"
            if bound not in order or not _profile_path(profile, bound).is_dir():
                raise BrowserLaunchError("LinkedIn browser profile unavailable. Use Switch to reconnect.")
            order = [bound]

    for index, browser in enumerate(order):
        label = BROWSERS[browser]
        action = "Trying fallback" if index else "Starting"
        print(f"{action} {label}...", flush=True)
        kwargs = {"headless": False, **options}
        if browser in CHANNELS:
            kwargs["channel"] = CHANNELS[browser]
        try:
            if profile is None:
                instance = playwright.chromium.launch(**kwargs)
            else:
                instance = playwright.chromium.launch_persistent_context(
                    user_data_dir=_profile_path(profile, browser), **kwargs)
        except (PlaywrightError, OSError) as error:
            print(f"{label} failed to launch ({launch_reason(error)}).", flush=True)
            continue

        print(f"{label} launched successfully.", flush=True)
        if not verified:
            if profile is not None:
                try:
                    write_json(binding, {"browser": browser, "tor": bool(options.get("proxy"))})
                except OSError:
                    instance.close()
                    raise BrowserLaunchError("Cannot save the LinkedIn browser binding. Check profile permissions.") from None
            try:
                write_json(settings_path, {"preference": choice, "last": browser})
            except OSError:
                print("Could not remember this browser. Check local folder permissions.", flush=True)
        return instance

    if verified:
        raise BrowserLaunchError(
            f"The linked profile requires {BROWSERS[order[0]]}. Close any locked profile and retry, "
            "or use Switch to reconnect in another browser.")
    raise BrowserLaunchError(
        "No browser could launch. Install or update Microsoft Edge or Google Chrome, or run "
        "python -m playwright install chromium in the active environment. If startup is blocked, "
        "ask your administrator to review application permissions. Keep Windows security enabled.")
