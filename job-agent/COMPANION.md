# Job Agent personal browser companion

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

Use Tor only for permitted traffic. It does not make a signed-in account anonymous. Never use it to get around service restrictions, challenges or rate limits. There is no circuit rotation command. Network paths can still change naturally.

1. Have your Windows administrator install a trusted Tor client service with SOCKS on 127.0.0.1 port 9050 only, on this PC. See [Windows setup in the deployment guide](https://github.com/Mish57/AI-Job-Agent/blob/cloud-deployment/DEPLOYMENT_AZURE.md#install-the-windows-tor-client). Tor Browser alone is insufficient. Never expose SOCKS or a control port through Funnel or a firewall.
2. Start the companion normally and sign in. Under **Network and Privacy Settings**, select **Require Tor for LinkedIn** and optionally **Start the installed Windows Tor service when needed**. Click **Save on this PC**. The dashboard and its HTTPS pairing channel continue to use the normal network. Only LinkedIn browser traffic uses this setting. The server has its own configuration.
3. Wait for a verified exit. The check goes through the local SOCKS proxy to the Tor Project. **Show Tor exit IP** requests the check IP on demand. Other sites may see different exits. If verification fails, check the service and choose **Verify Tor** after it has started. Requests are blocked while unavailable. Never disable Windows security to enable startup.
4. Changing network modes requires **Switch LinkedIn Account** and manual sign-in again. Stop any active run before changing settings. The app never moves an authenticated profile between networks.

The following commands are optional. Use one for the next account you sign into, then launch normally without flags. Preferences are stored per account in the companion's local user directory. To disable Tor, clear both boxes and save, or run the final command.

```powershell
.\.venv\Scripts\python.exe -B .\companion.py --tor
.\.venv\Scripts\python.exe -B .\companion.py --tor --tor-autostart
.\.venv\Scripts\python.exe -B .\companion.py --no-tor --no-tor-autostart
```

The app can request startup of the existing Windows service named Tor. It cannot install it, elevate itself, stop a shared service or launch a supplied executable. If service access is denied, ask the administrator to start it. Closing the companion stops its browser worker and leaves the Windows service alone.
