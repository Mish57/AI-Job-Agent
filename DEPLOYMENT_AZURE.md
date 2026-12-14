# AI Job Agent on Azure Windows Server 2025

The public dashboard is at **https://ai-job-agent-vm.tail89938f.ts.net**. Tailscale Funnel handles HTTPS and forwards requests to Waitress on **127.0.0.1:5000**. Visitors can create an applicant account at `/register`. Existing accounts sign in at `/login`.

## Upgrade the running deployment

Publish the tested branch from your workstation:

```powershell
git push origin cloud-deployment
```

On the VM, use the Windows account that runs the existing production server. Finish or cancel any active run. Stop the old interactive `desktop_worker.py` with Ctrl+C and disable any scheduled restart of that worker. Do not run the old worker alongside this release. Stop the current Waitress process with Ctrl+C in its terminal, or stop its service if you manage it as a service. From inside the existing repository, run:

```powershell
Set-Location (git rev-parse --show-toplevel)
git switch cloud-deployment
git pull --ff-only origin cloud-deployment
if ($LASTEXITCODE -ne 0) { throw 'Deployment branch update failed.' }
Set-Location .\job-agent
.\venv\Scripts\python.exe -m pip install -r requirements.txt
if ($LASTEXITCODE) { throw 'Dependency installation failed.' }
.\venv\Scripts\python.exe -B .\production_server.py
```

For a service-managed installation, restart the existing service in place of the final command. This upgrade uses the existing virtual environment, SQLite files, cookie name and production signing key. Keep the existing Funnel mapping and Gemini configuration. The public server uses the historical `JOB_AGENT_DEMO_SECRET_KEY` setting and the same Windows user profile so existing sign-ins and saved applicant workspaces continue to resolve.

## Verify the deployment

On the VM, check the existing mapping and listener from a second PowerShell terminal:

```powershell
tailscale.exe funnel status
Get-NetTCPConnection -State Listen -LocalPort 5000 | Select-Object LocalAddress, LocalPort
```

Expect HTTPS on the public hostname and a Waitress listener on `127.0.0.1:5000`. From outside the tailnet, check the public routes:

```powershell
$public = 'https://ai-job-agent-vm.tail89938f.ts.net'
curl.exe -sS -o NUL -w "%{http_code}\n" "$public/login"
curl.exe -sS -o NUL -w "%{http_code}\n" "$public/register"
curl.exe -sS -o NUL -w "%{http_code}\n" "$public/api/answer-memory"
```

Expect **200**, **200** and **401** respectively. In a browser, use **Create an account** to register and open a fresh workspace. Save an applicant profile, upload a matching PDF résumé and run résumé analysis to see recommended roles. Use Career tools for compatibility and cover letters. The screening assistant can draw on the user's knowledge base and approved answer memory. Gemini features use the existing server-side configuration and the user's cloud-processing consent.

## Accounts, privacy and private automation

- Registration and login require CSRF tokens. Public mutations check the request origin when supplied. Waitress trusts a single loopback proxy hop for HTTPS and the client IP. Flask validates the deployment hostname. Signed, host-only session cookies are Secure, HttpOnly and SameSite=Strict.
- Passwords use scrypt. Each of login and registration has an independent five-minute allowance of five attempts per normalized email, ten per client IP and sixty across this Waitress process. Throttled requests receive HTTP 429 and a `Retry-After` header. Restarting the process clears the counters.
- Public accounts and sessions use `%LOCALAPPDATA%\LinkedInJobAgentDemo\accounts\dashboard.sqlite3`. Applicant profiles, uploaded résumés, knowledge and answer memory are stored under the authenticated user's ID in the adjacent `users` directory. Keep this directory and the signing key across deployments.
- Applicants and the existing Owner use the same dashboard. Agent access requires a live login and a companion paired to that specific login. No role change is required. The optional VM-only administrative grant still has one slot and confers no access to other applicants' data. Changing it revokes that user's sessions.
- The practice application, résumé analysis, knowledge base, answer memory, screening assistant, Gemini and career tools continue to work in a regular web browser without a companion. Private mode still uses `frontend_server.py` and the separate `%LOCALAPPDATA%\LinkedInJobAgent\accounts` directory.
- Both modes use port 5000. Run the private dashboard on a separate machine while hosting this public service. To deliberately repurpose the VM for private use, first disable the public mapping and stop Waitress. See [private account setup](job-agent/LOCAL_ACCOUNTS.md).

## Set up a personal browser on each applicant's Windows PC

Use a private, non-shared OS account with Python 3.11 or later. No Azure desktop account or new inbound port is needed. In the signed-in dashboard, expand **Set up your personal browser** under LinkedIn and download **JobAgentCompanion.zip** to Downloads. Only run the package from your trusted HTTPS dashboard. In normal PowerShell on the applicant's PC, use a fresh directory for each installation.

```powershell
$zip = Join-Path $HOME 'Downloads\JobAgentCompanion.zip'
$client = Join-Path $env:LOCALAPPDATA 'JobAgentClient-Privacy'
Expand-Archive -LiteralPath $zip -DestinationPath $client
Set-Location $client
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B .\companion.py
```

On subsequent visits run just these commands on the same PC.

```powershell
Set-Location (Join-Path $env:LOCALAPPDATA 'JobAgentClient-Privacy')
.\.venv\Scripts\python.exe -B .\companion.py
```

An installed Microsoft Edge or Google Chrome is sufficient. The ZIP contains [setup instructions](job-agent/COMPANION.md) and the Python dependency list. Bundled Chromium is optional. To install it, run `.\.venv\Scripts\python.exe -m playwright install chromium` in the extracted folder.

Automatic selection tries bundled Chromium, Microsoft Edge and Google Chrome on first use, then reuses the successful browser. To change your preference, stop the companion and run the following command in the same folder. Substitute `chrome`, `chromium` or `auto` for `edge` as needed. Selecting `auto` resets the remembered choice.

```powershell
.\.venv\Scripts\python.exe -B .\companion.py --browser edge
```

The preference is local to the Windows user. Each LinkedIn connection stays bound to its original browser until you choose **Switch** and sign in again. Existing Chromium profiles keep their original directory. New profiles use separate browser subdirectories. Browser startup messages appear in PowerShell and in **Live activity** for the LinkedIn worker. A failed launch never requires disabling security protections.

For optional LinkedIn privacy on a Windows x64 PC, accept the first-launch Tor setup offer or run `./.venv/Scripts/python.exe -B ./companion.py --setup-tor` later. See [setup and offline installation](job-agent/COMPANION.md#optional-tor-for-linkedin). No Azure service or environment change is required. In the paired dashboard, select **Require Tor for LinkedIn** and the startup checkbox under **Network and Privacy Settings**, then **Save on this PC**. Wait for verification before connecting. Check **Live activity** for the result of the fresh verification at launch.

1. Sign in to the website in the browser window opened by the companion. Keep that window and terminal open. Use this window for **Connect LinkedIn Account** and **Start Agent**. A separate login in a regular browser does not pair itself with this companion.
2. Wait for **Personal browser online**. Save your profile and matching résumé. If the dashboard reports a busy browser, wait until the other workflow ends and try again. There is no automatic retry or background submission.
3. Select **Connect LinkedIn Account**. If previously connected on Azure or another device, choose **Switch** to sign in locally. Complete LinkedIn sign-in and security checks yourself in the separate browser profile. Confirm the verified account and applicant information before starting. Only use workflows permitted by the platform.
4. Monitor **Live activity** and use **Stop Agent** when needed. Answer unresolved questions and review and approve each submission yourself in your browser. **Disconnect** clears the server binding and removes the local profile on the companion's next idle sync. Offline devices cannot be wiped remotely. Sign out to end the dashboard session. Closing the companion also stops its local child.

## Operation and isolation

Waitress coordinates a single active connection or agent job using the existing SQLite queue. The new `companions` table is created automatically. Keep the existing database, secret key and Windows account. The queue authenticates the user, login, companion and job identifier on each exchange. Commands are limited to connection and agent runs. Other applicants see a busy indicator without account details. Companion heartbeat loss expires the lease after 15 seconds plus polling delay. Jobs have a four-hour limit. After a disconnect check the local browser and submission history before restarting.

The companion uses outbound HTTPS to the existing hostname. It runs visible Chromium, Edge or Chrome via Playwright locally, without shared desktop access. LinkedIn credentials, cookies and browser files stay on the applicant's device under `%LOCALAPPDATA%\AIJobAgentCompanion\<user-id>`. Use separate Windows accounts on a shared machine. Local administrators can access local files. Keep previous VM profiles protected and do not distribute them. A new connection does not copy an old Chromium profile.

On Start, the signed-in companion receives only its user's confirmed profile, expected account identity and validated résumé snapshot. Temporary résumé and reviewed-letter files are removed on normal exit. Account metadata, activity, job details and results reported by the companion go back to that user's dashboard. A user's device can misreport its own results. Do not treat these reports as independent identity or submission attestations. Real runs recheck the signed-in LinkedIn identity. No Gemini key is included in the download. Optional current-job enrichment in the runner requires authorized local job records on the applicant's PC (`LINKEDIN_AGENT_AUTHORIZED_JOB_DIR`). The companion does not copy the VM's job directory or AI database. Use the web dashboard for server-side Gemini and saved knowledge.

## First installation only

On a new installation, install `job-agent/requirements.txt` in the project virtual environment. From the `job-agent` directory, generate the public signing key once under the Windows identity that will run Waitress:

```powershell
$keyName = 'JOB_AGENT_DEMO_SECRET_KEY'
$publicKey = [Environment]::GetEnvironmentVariable($keyName, 'User')
if ([string]::IsNullOrWhiteSpace($publicKey)) {
    $publicKey = (& .\venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))").Trim()
    [Environment]::SetEnvironmentVariable($keyName, $publicKey, 'User')
}
$env:JOB_AGENT_DEMO_SECRET_KEY = $publicKey
Remove-Variable publicKey
.\venv\Scripts\python.exe -B .\production_server.py
```

Use a separate key for private mode. On a freshly provisioned Tailscale node with the expected hostname and Funnel permission, configure the HTTPS mapping in a second terminal. The existing Azure deployment already has this mapping. [Tailscale Funnel CLI](https://tailscale.com/docs/reference/tailscale-cli/funnel)

```powershell
tailscale.exe funnel --bg --https=443 http://127.0.0.1:5000
tailscale.exe funnel status
```

Keep TCP 5000 private in Windows Firewall and the Azure network security group. A direct HTTP request to the public Waitress listener returns 400 because production requires the trusted hostname and HTTPS.

## Regression tests

From `job-agent`, using the existing environment with Playwright Chromium installed:

```powershell
.\venv\Scripts\python.exe -B -m unittest discover -v
```

To include installed-channel tests on a Windows PC with all three browsers available, run these commands in the project virtual environment. The tests open temporary browser profiles and use offline LinkedIn fixtures.

```powershell
$env:JOB_AGENT_TEST_INSTALLED_BROWSERS = '1'
.\venv\Scripts\python.exe -B -m unittest discover -v
Remove-Item Env:JOB_AGENT_TEST_INSTALLED_BROWSERS
```

## Optional persistent Tor settings

Both settings default to off and work independently.

| Scope | Setting | Behavior |
|---|---|---|
| Azure Gemini calls | JOB_AGENT_BACKEND_TOR | Verifies Tor before constructing each Gemini client. Sets the SDK's explicit synchronous and asynchronous proxy options. Only the synchronous generation path is used and tested. |
| Tor status and IP check | Same setting as each host | Requests uses SOCKS5 with remote DNS, environment inheritance disabled, a fixed HTTPS endpoint and no redirects. A missing listener or negative verdict is a failure. |
| LinkedIn sign-in and agent on the PC | Personal browser settings | Playwright passes the fixed SOCKS proxy to each persistent launch attempt. Account and network changes require reconnecting. |
| Dashboard and pairing | Normal HTTPS | The website, control connection and incoming Waitress/Funnel mapping stay on their usual routes. |
| SQLite, search and retrieval | Local | Search constructs URLs for the browser. Embeddings only load cached weights. Database access is local. |

This is scoped proxying. It makes no claim about unrelated processes, OS services, DNS outside those clients, extension traffic, browser background services, downloads or anonymity. Do not use Tor to evade platform rules. Manual sign-in, security challenges and final approval still apply. No circuit-change signals are used.

### Optional administrator-managed Windows Tor service

Install only on hosts where Tor is desired. On a managed PC have the administrator provision the service. If a trusted local service is already available, skip installation. This example targets Windows x64 on a fresh host. Do not replace a pre-existing listener.

Download the current stable Windows x86_64 **Expert Bundle** and matching **Sig** from the [Tor Project](https://download.torproject.org/tor/). Save the pair in Downloads. Install Gpg4win and check the current signing key against the [Tor Project signature instructions](https://support.torproject.org/tor-browser/getting-started/verifying-tor-browser/). Run the following in an elevated PowerShell. Stop if the signature, service name or path differs from what you expect.

```powershell
$ErrorActionPreference = 'Stop'
if (Get-Service -Name Tor -ErrorAction SilentlyContinue) { throw 'A Tor service already exists.' }
if (Get-NetTCPConnection -State Listen -LocalPort 9050 -ErrorAction SilentlyContinue) { throw 'SOCKS port is occupied.' }
$bundle = Get-ChildItem "$HOME\Downloads\tor-expert-bundle-windows-x86_64-*.tar.gz" -File |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (!$bundle -or !(Test-Path -LiteralPath ($bundle.FullName + '.asc'))) { throw 'Missing archive or signature.' }
$homeTor = Join-Path $env:ProgramData 'JobAgentTor'
if (Test-Path $homeTor) { throw 'Use a fresh installation directory.' }
New-Item -ItemType Directory -Path $homeTor | Out-Null
icacls.exe $homeTor /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-19:(OI)(CI)RX'
if ($LASTEXITCODE) { throw 'Directory permission setup failed.' }
Copy-Item -LiteralPath $bundle.FullName -Destination "$homeTor\bundle.tar.gz"
Copy-Item -LiteralPath ($bundle.FullName + '.asc') -Destination "$homeTor\bundle.tar.gz.asc"
gpg.exe --auto-key-locate nodefault,wkd --locate-keys torbrowser@torproject.org
if ($LASTEXITCODE) { throw 'Signing key lookup failed.' }
gpg.exe --output "$homeTor\tor.gpg" --export 0xEF6E286DDA85EA2A4BA7DE684E2C6E8793298290
if ($LASTEXITCODE) { throw 'Signing key export failed.' }
gpgv.exe --keyring "$homeTor\tor.gpg" "$homeTor\bundle.tar.gz.asc" "$homeTor\bundle.tar.gz"
if ($LASTEXITCODE) { throw 'Signature verification failed. Do not install.' }
tar.exe -xzf "$homeTor\bundle.tar.gz" -C $homeTor
if ($LASTEXITCODE) { throw 'Bundle extraction failed.' }
$tor = Join-Path $homeTor 'tor\tor.exe'
$rc = Join-Path $homeTor 'torrc'
$data = Join-Path $homeTor 'client-data'
New-Item -ItemType Directory -Path $data | Out-Null
icacls.exe $data /grant:r '*S-1-5-19:(OI)(CI)M'
if ($LASTEXITCODE) { throw 'LocalService data permissions failed.' }
@('ClientOnly 1','SocksPort 127.0.0.1:9050','ControlPort 0',('DataDirectory ' + $data.Replace('\','/'))) |
    Set-Content -LiteralPath $rc -Encoding Ascii
& $tor --verify-config -f $rc
if ($LASTEXITCODE) { throw 'Tor configuration failed.' }
& $tor --service install --options -f $rc
if ($LASTEXITCODE) { throw 'Verify service installation before proceeding.' }
Set-Service -Name Tor -StartupType Manual
Start-Service -Name Tor
Get-Service -Name Tor
Get-NetTCPConnection -State Listen -LocalPort 9050 | Select-Object LocalAddress,LocalPort
```

Only 127.0.0.1 should listen on port 9050. Do not forward it, open firewall rules or enable the Tor control port. Allow time for bootstrap. In the project directory, run the check below. It prints no IP.

```powershell
.\venv\Scripts\python.exe -B .\proxy_manager.py
```

For the companion use its own `.\.venv\Scripts\python.exe` instead. The check requires a positive verdict from [Tor Project Check](https://check.torproject.org/api/ip). The endpoint returns an IP along with the verdict. The app discards the IP unless requested. A check IP can differ from another destination's exit.

The startup setting gives priority to a listening service, then the Windows service named Tor. Only the personal companion can launch the optional checksum-verified local client when no service is registered and startup is authorized. Closing the companion stops its own client. It never stops a shared service. When ordinary users lack service start permissions, an administrator can set `Set-Service -Name Tor -StartupType Automatic` and run `Start-Service -Name Tor` once. Do not run the companion or Waitress as administrator.

### Enable Azure Tor

Use the Waitress account in the job-agent directory. Stop the existing server first. Install project requirements including socksio, the SOCKS transport dependency used by HTTPX and HTTPX2. Keep your existing signing key and AI credentials unchanged.

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements.txt
if ($LASTEXITCODE) { throw 'Dependency installation failed.' }
.\venv\Scripts\python.exe -B .\proxy_manager.py
if ($LASTEXITCODE) { throw 'Start Tor and wait for verification before enabling.' }
$env:JOB_AGENT_BACKEND_TOR = '1'
$env:JOB_AGENT_TOR_AUTOSTART = '1'
[Environment]::SetEnvironmentVariable('JOB_AGENT_BACKEND_TOR','1','User')
[Environment]::SetEnvironmentVariable('JOB_AGENT_TOR_AUTOSTART','1','User')
.\venv\Scripts\python.exe -B .\production_server.py
```

Use 0 for the autostart variable to manage the service yourself. For service-hosted Waitress, set the same keys in the service environment or existing job-agent/.env file and restart it. Process environment values take precedence. The dashboard is read-only for server settings. Only the existing owner may request the VM's Tor exit IP. Do not publish that IP. No browser user can configure a proxy address or execute a server command.

Check **Network and Privacy Settings** and then use the existing Gemini connection test with cloud consent. If Tor is unreachable, the dashboard stays available and protected outbound calls fail closed. After service recovery use the connection test again. Local routing tests only establish the proxy handshake. Verify the real service and provider on the VM. Leave the existing Funnel unchanged.

### Disable and recover

Stop Waitress and use the same environment mechanism you used to enable it. For the PowerShell setup above, run the following.

```powershell
$env:JOB_AGENT_BACKEND_TOR = '0'
$env:JOB_AGENT_TOR_AUTOSTART = '0'
[Environment]::SetEnvironmentVariable('JOB_AGENT_BACKEND_TOR','0','User')
[Environment]::SetEnvironmentVariable('JOB_AGENT_TOR_AUTOSTART','0','User')
.\venv\Scripts\python.exe -B .\production_server.py
```

For the personal browser, see [companion instructions](job-agent/COMPANION.md). Stop active work before switching. The administrator can use `Restart-Service Tor` to recover the Tor service. Use `Stop-Service Tor` only if no other clients depend on it.
