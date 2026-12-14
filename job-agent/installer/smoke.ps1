# Disposable Windows runner only. No real applicant data or interactive login.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$install = Join-Path $env:LOCALAPPDATA 'Programs\Job Agent'
$data = Join-Path $env:LOCALAPPDATA 'AIJobAgentCompanion'
$protocol = 'HKCU:\Software\Classes\jobagent'
$desktop = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Job Agent.lnk'
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Job Agent\Job Agent.lnk'
foreach ($path in @($install, $data, $protocol, $desktop, $menu)) {
    if (Test-Path -LiteralPath $path) { throw "Use a clean test account. Existing state found." }
}
function Invoke-TestInstaller([string]$File) {
    $process = Start-Process -FilePath $File -WindowStyle Hidden -PassThru -ArgumentList '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/CURRENTUSER'
    if (!$process.WaitForExit(120000) -or $process.ExitCode -ne 0) { throw "Installer failed for $File" }
}
function Wait-ForTest([scriptblock]$Condition, [string]$Failure) {
    for ($i=0; $i -lt 80; $i++) {
        if (& $Condition) { return }
        Start-Sleep -Milliseconds 500
    }
    throw $Failure
}
function Assert-Installed {
    foreach ($path in @($desktop,$menu,"$install\JobAgent.exe","$install\JobAgentWorker.exe","$install\_internal\python315.dll")) {
        if (!(Test-Path -LiteralPath $path)) { throw "Missing $path" }
    }
    $reg = Get-Item -LiteralPath "$protocol\shell\open\command"
    if ($reg.GetValue('') -ne ('"' + $install + '\JobAgent.exe" --protocol "%1"')) { throw 'Protocol registration failed.' }
}
$setup = (Resolve-Path dist\JobAgentSetup.exe).Path
$old = (Resolve-Path build\JobAgentSetup-0.9.9.exe).Path
$env:PATH = "$env:SystemRoot\System32;$env:SystemRoot"
Remove-Item Env:PYTHONHOME,Env:PYTHONPATH,Env:VIRTUAL_ENV -ErrorAction SilentlyContinue
if (Get-Command python.exe -ErrorAction SilentlyContinue) { throw 'Python still on PATH' }
Invoke-TestInstaller $old
Assert-Installed
Write-Host 'Installed previous test version and verified shortcuts and protocol.'
$profile = Join-Path $data '00000000000000000000000000000000\chromium\sample'
New-Item -ItemType Directory -Path $profile -Force | Out-Null
"fixture" | Set-Content -Encoding ascii "$profile\marker"
'{"preference":"auto"}' | Set-Content -Encoding ascii "$data\browser-settings.json"
Invoke-TestInstaller $setup
Assert-Installed
if ((Get-Content "$profile\marker") -ne 'fixture' -or (Get-Content "$data\browser-settings.json") -ne '{"preference":"auto"}') {
    throw 'Upgrade modified preferences or profile.'
}
Write-Host 'Upgrade preserved existing profile and settings.'
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$packet = @{user_directory=$data;generation='invalid';mode='connect'} | ConvertTo-Json -Compress
$result = $packet | & "$install\JobAgentWorker.exe" --desktop
if ($LASTEXITCODE -ne 1 -or "$result" -notmatch 'profile changed before') { throw 'Worker validation failed.' }
Write-Host 'Frozen worker received JSON and correctly rejected a mismatched profile without Python on PATH.'
$bad = Start-Process "$install\JobAgent.exe" -ArgumentList '--protocol','jobagent://open?bad' -PassThru -WindowStyle Hidden
if (!$bad.WaitForExit(20000) -or $bad.ExitCode -ne 2) { throw 'Unexpected protocol action accepted.' }
Start-Process 'jobagent://open'
Wait-ForTest { (Get-Process JobAgent -ErrorAction SilentlyContinue).MainWindowTitle -eq 'Job Agent' } 'No companion window.'
Wait-ForTest { (Get-Content "$data\browser-settings.json" -Raw | ConvertFrom-Json).last } 'Browser launch failed.'
$first = Get-Process JobAgent
$duplicate = Start-Process "$install\JobAgent.exe" -ArgumentList '--protocol','jobagent://open' -PassThru -WindowStyle Hidden
if (!$duplicate.WaitForExit(20000) -or $duplicate.ExitCode -ne 0 -or $first.HasExited) { throw 'Duplicate launch failed.' }
Write-Host 'Windows protocol, app startup, browser launch and duplicate activation passed.'
if (!$first.CloseMainWindow() -or !$first.WaitForExit(60000)) { throw 'Application did not exit cleanly.' }
Invoke-TestInstaller "$install\unins000.exe"
Wait-ForTest { !(Test-Path "$install\JobAgent.exe") } 'App still installed.'
foreach ($path in @($protocol,$desktop,$menu,"$install\JobAgentWorker.exe")) {
    if (Test-Path -LiteralPath $path) { throw "Uninstall did not remove $path" }
}
if ((Get-Content "$profile\marker") -ne 'fixture') { throw 'Uninstall modified profile.' }
Write-Host 'Uninstall removed application and registration, preserving user data.'
# The last native command was the intentional rejection test, which returns 1.
exit 0
