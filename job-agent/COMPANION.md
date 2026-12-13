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

## Optional local Tor privacy mode

For permitted browsing only, an applicant who already runs a trusted local Tor SOCKS service on `127.0.0.1:9050` can explicitly request its use for the LinkedIn browser:

```powershell
.\.venv\Scripts\python.exe -B .\companion.py --browser edge --tor
```

The dashboard connection remains unchanged. This option is saved locally in `network-settings.json` and applies on subsequent launches and to the LinkedIn browser workers. It is off by default on new installations, does not start Tor, and does not enable IP rotation. Run `companion.py --no-tor` to save direct mode. Use a private OS account. If the local port is unavailable, browser work stops with a diagnostic instead of falling back to a direct connection. A listening port alone is not proof of Tor connectivity. Starting Tor Browser by itself is not sufficient to establish this configured service. Complete sign-in, security checks and application review manually; respect the platform's rules. Do not use this option to evade restrictions. Tor may be blocked and does not anonymize a signed-in account. If changing network modes, use a fresh sign-in rather than attempting to reuse a session from a different network.
