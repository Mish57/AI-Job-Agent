# Job Agent personal browser companion

## Optional legacy Windows installer (not offered in the dashboard)

If your organization has explicitly approved the legacy unsigned Windows installer, it remains in GitHub Releases. The dashboard now offers the Python ZIP instead. Select optional Tor setup only if you want it. Open the shortcut or use **Open Job Agent** on the website. Sign in through the window that opens. Keep the app and this paired window open. Browser permissions or application control may require administrator assistance. Keep Windows security enabled.

Automatic selection in the installed app tries the last successful browser, then installed Edge, Chrome and cached Playwright Chromium. Choose **Install Chromium** if needed. Change browser preference from the app, restart it and use **Switch** to change a connected browser. Diagnostics are available in the app until it exits.

For optional Tor, use **Set up Tor** in the app or the installation wizard. After sign-in, choose **Require Tor for LinkedIn**, authorize startup if desired and choose **Save**. Wait for verification. Use **Switch** after a network change. Privacy controls live in the app. The website network panel stays hidden.

Exit Job Agent before an upgrade or uninstall. Uninstall removes the app and shortcuts and leaves your private data in %LOCALAPPDATA%\AIJobAgentCompanion.

## Recommended free Python launcher

If the unsigned Windows installer is not approved by your device policy, use the supported Python source distribution where Python and scripts are authorized. Do not disable or override Windows security. Install Python 3.11 or later with the Python launcher and Tcl/Tk from python.org or your administrator. Download the companion ZIP from the dashboard, extract the entire archive into a fresh folder, and double-click **Start Job Agent.bat**. The launcher creates a private virtual environment and installs dependencies on the first run. On later visits, double-click the same file. Keep the console and companion open during use. The desktop interface retains browser and optional network controls. No custom URL protocol is registered by the ZIP; launch from the extracted folder. If your computer blocks scripts, Python or browser components, contact your administrator. The EXE is optional.

## Manual ZIP troubleshooting

Use a private Windows account and Python 3.11 or later. Close the old companion before upgrading. Extract the dashboard ZIP to a new folder and open PowerShell there. Keep the existing user data under %LOCALAPPDATA%\AIJobAgentCompanion.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B .\companion.py
```

On future visits run just the last command. The ZIP contains the Python source and dependency list. Browser binaries are separate. If Edge or Chrome is already installed, you can skip downloading Chromium.

## Choose a browser

Automatic (recommended) tries bundled Playwright Chromium, Microsoft Edge and Google Chrome in that order on first use. It remembers the last successful browser. To change your preference, close the companion and run one of these commands.

```powershell
.\.venv\Scripts\python.exe -B .\companion.py --browser edge
.\.venv\Scripts\python.exe -B .\companion.py --browser chrome
.\.venv\Scripts\python.exe -B .\companion.py --browser chromium
.\.venv\Scripts\python.exe -B .\companion.py --browser auto
```

A named browser gets the first attempt. If startup fails, the companion tries the remaining browsers. Choosing auto clears the remembered selection. Only the preference and last working browser are stored in %LOCALAPPDATA%\AIJobAgentCompanion\browser-settings.json.

## Connect and review

Sign in to the website in the window that opens. Keep the terminal and window open. Use Connect LinkedIn Account and complete login and any security checks yourself in the separate browser profile. Confirm your applicant information before starting the agent. Review and approve submissions yourself.

Each connection uses the same browser for sign-in and subsequent runs. To move an existing LinkedIn connection to another browser, set the preference above and use Switch on the dashboard. This replaces the old connection and requires signing in again. Never copy cookies or move profiles between browsers.

## Troubleshooting

Startup diagnostics appear in PowerShell. LinkedIn browser diagnostics appear in Live activity. If Windows reports spawn UNKNOWN, allow automatic fallback or select Edge explicitly. If no browser starts, update Edge or Chrome or optionally install Playwright Chromium with the following command.

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

If the profile is locked, close the earlier companion and its browser windows. If device policy blocks startup, contact your administrator. Keep Windows security enabled.

## Optional Tor for LinkedIn

On Windows x64 the first launch offers optional Tor setup if there is no local service. Choose **Yes** once to download the [Tor Project Expert Bundle](https://download.torproject.org/tor/) over normal HTTPS. The companion checks the [published SHA-256](https://dist.torproject.org/torbrowser/16.0.4/sha256sums-signed-build.txt) before saving the archive and before each start. There is no administrator prompt or system installation. Choose **No** to skip. An existing service or listener takes priority.

1. For the ZIP, launch with `--tor --tor-autostart` to explicitly authorize automatic startup and enable Tor for the next signed-in account on this PC. Use `--tor --no-tor-autostart` to manage startup yourself. The preference persists.
2. Wait for the Tor exit to verify. Choose **Connect LinkedIn Account**. For an existing connection after a network change, choose **Switch LinkedIn Account** instead. The companion rechecks the local service and Tor exit before opening the browser. **Live activity** shows progress and errors.
3. Complete normal LinkedIn login and any security checks in the browser. Confirm the applicant information. The agent uses the same browser, profile and network mode. Review and approve each application yourself.
4. To return to direct browsing with the ZIP, stop the workflow, exit the companion and run it with `--no-tor --no-tor-autostart`. Reconnect after changing modes.

Run the usual companion command on subsequent visits. To install later or retry a failed download, use the first command below. The other commands explicitly set the preference for the next signed-in account.

```powershell
.\.venv\Scripts\python.exe -B .\companion.py --setup-tor
.\.venv\Scripts\python.exe -B .\companion.py --tor --tor-autostart
.\.venv\Scripts\python.exe -B .\companion.py --no-tor --no-tor-autostart
```

If the download fails, place the official unmodified [Windows x64 archive](https://dist.torproject.org/torbrowser/16.0.4/tor-expert-bundle-windows-x86_64-16.0.4.tar.gz) beside companion.py with its original filename, tor-expert-bundle-windows-x86_64-16.0.4.tar.gz, then run with --setup-tor. A different version or checksum is rejected. Use an updated companion or an administrator-maintained service when the pinned release is retired. Never disable security software to make it run.

The optional client runs only with authorization and binds SOCKS to 127.0.0.1 port 9050 with no control port. Closing the companion stops only the client it launched. An existing Windows service named Tor is managed by Windows. If Windows denies startup, ask your administrator to start the service. Use **Verify Tor** after it is running. A listening port alone does not pass the Tor check.

The dashboard and pairing use normal HTTPS. Only the separate LinkedIn browser uses this preference. A failed Tor check blocks protected work without retrying directly. DNS, TLS or proxy errors point to the connection. A security challenge requires manual action. If access is denied or rate-limited, stop and follow LinkedIn's instructions. A reachable sign-in page alone does not verify an account. The agent still requires a unique signed-in profile before it can start.

Tor does not conceal an authenticated identity. The companion does not rotate circuits or override restrictions. The Tor network itself may use different exits. Use only workflows allowed by the service.
