@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Job Agent - Personal Browser
cd /d "%~dp0" || goto failed

if not exist "desktop_app.py" goto incomplete
if not exist "requirements.txt" goto incomplete

if exist ".venv\Scripts\python.exe" goto checkenv
echo Creating a private Python environment for Job Agent...
py -3 -c "import sys; raise SystemExit(sys.version_info < (3,11))" >nul 2>&1
if not errorlevel 1 goto createpy
python -c "import sys; raise SystemExit(sys.version_info < (3,11))" >nul 2>&1
if errorlevel 1 goto missingpython
python -m venv ".venv"
if errorlevel 1 goto failed
goto checkenv

:createpy
py -3 -m venv ".venv"
if errorlevel 1 goto failed

:checkenv
".venv\Scripts\python.exe" -c "import sys; raise SystemExit(sys.version_info < (3,11))"
if errorlevel 1 goto failed
if exist ".venv\job-agent-ready.txt" goto launch
echo Installing required dependencies. Internet access is needed for first setup.
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -c "import tkinter, desktop_app, frontend_runner"
if errorlevel 1 goto failed
> ".venv\job-agent-ready.txt" echo Ready

:launch
echo Opening Job Agent. Keep this window open until you exit the app.
".venv\Scripts\python.exe" -B desktop_app.py
if errorlevel 1 goto failed
exit /b 0

:missingpython
echo Python 3.11 or later for Windows is required.
echo Install an approved Python distribution from https://www.python.org/downloads/windows/
echo Include the Python launcher and Tcl/Tk components, then run this file again.
pause
exit /b 1

:incomplete
echo Extract the entire downloaded JobAgentCompanion.zip before opening this launcher.
pause
exit /b 1

:failed
echo Job Agent could not finish setup or startup. Review the message above.
echo If your computer blocks scripts, Python or browser components, contact your administrator.
echo Keep Windows security protections enabled. For help, see COMPANION.md.
pause
exit /b 1
