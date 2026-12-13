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
