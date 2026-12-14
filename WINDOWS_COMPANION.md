# Job Agent for Windows x64

## First installation

After publication, sign in to the [dashboard](https://ai-job-agent-vm.tail89938f.ts.net), choose **Download Job Agent** and run **JobAgentSetup.exe**. Close any earlier companion before installation. The wizard installs the app for this Windows user and creates Start menu and desktop shortcuts. The optional Tor task is unchecked by default.

Launch from the shortcut or **Open Job Agent**. Confirm the browser prompt if you recognize the installed application. Sign in normally through the browser window Job Agent opens. Keep the app and this window open. The original tab has its own session. No password, token or account identifier is included in the URL.

* Automatic selection remembers the last successful browser. On first use it prefers installed Edge and Chrome, then cached Playwright Chromium. **Install Chromium** is optional. Restart after changing your browser preference.
* For optional privacy choose the installer task or **Set up Tor** in the desktop app. After sign-in, choose **Require Tor for LinkedIn**, authorize startup if wanted and select **Save**. Wait for a verified exit. The dashboard uses normal HTTPS. Verification failure blocks the protected browser.
* Select **Connect LinkedIn Account** or **Switch** after changing browser, computer or network mode. Complete authentication and security checks manually. Confirm the applicant, start the agent and approve each submission yourself.
* **View diagnostics** shows session-local status messages. It excludes raw exceptions, cookies, worker output and command lines.
* Exit before upgrading. Reinstall over the current version. Windows Settings → Apps → Installed apps → Job Agent removes the app and shortcuts. Private settings, downloaded optional components and profiles in user storage remain on the PC.

## Maintainer build

Use Windows x64 with Python 3.15 x64, Tk and Inno Setup 6.7.3. Run these commands from the repository root on the build PC only.

```powershell
winget install --id JRSoftware.InnoSetup -e --scope user --version 6.7.3
Set-Location .\job-agent
.\installer\build.ps1
Get-FileHash -Algorithm SHA256 .\dist\JobAgentSetup.exe
```

The script creates an isolated build environment with pinned packages. PyInstaller collects two entry points sharing the private runtime. JobAgent.exe is windowed. JobAgentWorker.exe uses the existing JSON pipes with a hidden console. The ZIP uses the original Python entry point. Inno Setup installs under the user's local Programs directory. Keep the Inno application ID stable across upgrades. Update the version, release tag, template link, server allowlist and tests together on future releases.

The registered action is `jobagent://open` with an optional trailing slash. The app requires a fixed protocol marker and exactly one supported URL. A second activation signals the running application. The existing profile lock also excludes an old Python companion.

## Verification

Use `installer/smoke.ps1` only on a disposable Windows runner. The workflow builds a previous-version fixture from the same source, installs it and upgrades to the candidate. It verifies the shortcuts, protocol, preserved settings and profile, worker rejection of a mismatched generation, browser launch, duplicate activation, uninstall and data retention. The test excludes Python from PATH. The VM still has build tools installed. The launch test enters no credentials.

Run the regression suite from job-agent on a development PC with project dependencies, Edge, Chrome and Playwright Chromium.

```powershell
$env:JOB_AGENT_TEST_INSTALLED_BROWSERS = '1'
.\venv\Scripts\python.exe -B -m unittest discover -v
Remove-Item Env:JOB_AGENT_TEST_INSTALLED_BROWSERS
```

## Signing and release

The current build is unsigned. [Microsoft SmartScreen](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/smartscreen-reputation) may warn and managed Windows policies can block unsigned code. Leave protections enabled. For managed deployment, use a trusted signing process for the executables and installer, then repeat installation tests and regenerate the checksum. Keep private keys outside the repository.

1. Review the development branch and merge the approved changes into cloud-deployment. The workflow itself only builds and tests. It never merges or releases.
2. Download [JobAgent-Windows-x64](https://github.com/Mish57/AI-Job-Agent/actions/runs/49245962215/artifacts/16731797315) from the [Windows test run](https://github.com/Mish57/AI-Job-Agent/actions/runs/49245962215) before December 21, 2026. Extract the two files into a fresh folder. Keep the installer and its matching checksum together. Local rebuilds have different hashes. If the artifact has expired, rerun the workflow and check the new digest in its build log.
3. In PowerShell in that folder, verify the files.

```powershell
$expected = (Get-Content .\JobAgentSetup.exe.sha256 -Raw).Split(' ')[0]
if ($expected -ne '07890a5714d4e916ece97ea853943a269148d2f6fa17aa9139c700be8054ab67') {
    throw 'This is not the installer from test run 49245962215.'
}
if ((Get-FileHash .\JobAgentSetup.exe -Algorithm SHA256).Hash -ne $expected) {
    throw 'Checksum mismatch.'
}
```

4. In [GitHub Releases](https://github.com/Mish57/AI-Job-Agent/releases), draft a release for the tested commit `1774115a43af6227e604fd3db7b35bd8222adbf3`. Create the tag `companion-v1.0.0`. Upload **JobAgentSetup.exe** and **JobAgentSetup.exe.sha256** with those exact names. Include signing status, system requirements and the digest. Publish after approval.
5. Check the public release asset from a signed-out browser at `https://github.com/Mish57/AI-Job-Agent/releases/download/companion-v1.0.0/JobAgentSetup.exe`. Verify the downloaded file against the same digest. Only then follow the [Azure commands](DEPLOYMENT_AZURE.md#upgrade-the-running-deployment). If the asset is removed, disable the release flag and restart Waitress. The authenticated troubleshooting ZIP remains available.
