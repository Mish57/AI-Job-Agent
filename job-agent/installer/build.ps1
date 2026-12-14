# Run from an x64 Windows build account with Python 3.15 and Inno Setup 6.7.3.
param(
    [string]$Python = "python.exe",
    [string]$Compiler = "",
    [ValidatePattern('^\d+\.\d+\.\d+$')][string]$Version = "1.0.0"
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
if (!$Compiler) {
    $Compiler = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
                  "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
                  (Join-Path ([Environment]::GetFolderPath("ProgramFilesX86")) 'Inno Setup 6\ISCC.exe')) |
        Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}
if (!$Compiler) { throw "Install Inno Setup 6 first." }
& $Python -c "import tkinter,sys,struct; assert sys.version_info[:2]==(3,15) and struct.calcsize('P')==8"
if ($LASTEXITCODE) { throw "Use Python 3.15 x64 with Tcl/Tk." }
& $Python -m venv build\runtime
if ($LASTEXITCODE) { throw "Cannot create build environment." }
$BuildPython = ".\build\runtime\Scripts\python.exe"
& $BuildPython -m pip install -r installer\requirements.txt
if ($LASTEXITCODE) { throw "Dependency installation failed." }
& $BuildPython -m PyInstaller --clean --noconfirm installer\companion.spec
if ($LASTEXITCODE) { throw "Freezing the application failed." }
foreach ($file in @("JobAgent.exe", "JobAgentWorker.exe", "_internal\python315.dll",
                     "_internal\playwright\driver\node.exe", "_internal\playwright\driver\package\cli.js",
                     "_internal\playwright_stealth\js\utils.js", "_internal\jobagent.ico")) {
    if (!(Test-Path -LiteralPath (Join-Path "dist\JobAgent" $file))) { throw "Missing $file" }
}
& $Compiler /Q "/DAppVersion=$Version" installer\setup.iss
if ($LASTEXITCODE) { throw "Inno Setup compilation failed." }
$setup = Get-Item dist\JobAgentSetup.exe
$hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $setup.FullName).Hash.ToLowerInvariant()
"$hash  JobAgentSetup.exe" | Set-Content -Encoding ascii dist\JobAgentSetup.exe.sha256
Write-Host "$($setup.FullName)  $($setup.Length) bytes  $hash"
