# AI Job Agent on Azure Windows Server 2025

The public dashboard is at **https://ai-job-agent-vm.tail89938f.ts.net**. Tailscale Funnel handles HTTPS and forwards requests to Waitress on **127.0.0.1:5000**. Visitors can create an applicant account at `/register`. Existing accounts sign in at `/login`.

## Upgrade the running deployment

Publish the tested branch from your workstation:

```powershell
git push origin cloud-deployment
```

On the VM, use the Windows account that runs the existing production server. Stop the current Waitress process with Ctrl+C in its terminal, or stop its service if you manage it as a service. From inside the existing repository, run:

```powershell
Set-Location (git rev-parse --show-toplevel)
git switch cloud-deployment
git pull --ff-only origin cloud-deployment
if ($LASTEXITCODE -ne 0) { throw 'Deployment branch update failed.' }
Set-Location .\job-agent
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
- Every website account starts as an Applicant, including accounts created before this upgrade. Applicants can open **Practice application questions**, try automatic filling from their own facts or answer memory, resolve unknown answers and confirm the synthetic review. The practice form runs in the applicant's dashboard.
- An administrator can grant one website account the Owner role. This enables the Agent Dashboard, LinkedIn connection, applicant confirmation, Start/Stop, and Live activity. The public server verifies the role from SQLite on each privileged request. Live streams recheck session authorization. The private local dashboard still uses `frontend_server.py` and its separate `%LOCALAPPDATA%\LinkedInJobAgent\accounts` directory.
- Both modes use port 5000. Run the private dashboard on a separate machine while hosting this public service. To deliberately repurpose the VM for private use, first disable the public mapping and stop Waitress. See [private account setup](job-agent/LOCAL_ACCOUNTS.md).

## Grant owner access on the VM

Register the intended account on the public site first. In an **elevated PowerShell** on the VM, use the same Windows identity and project checkout as Waitress. From inside that checkout:

```powershell
Set-Location (Join-Path (git rev-parse --show-toplevel) 'job-agent')
$ownerEmail = Read-Host 'Registered owner email'
.\venv\Scripts\python.exe -B .\production_server.py grant-owner --email $ownerEmail
```

Enter the account's dashboard password at the hidden prompt. Granting or revoking the role invalidates that account's existing website sessions. Sign in again after granting access. To remove access, or before assigning a different owner, use the same elevated terminal:

```powershell
.\venv\Scripts\python.exe -B .\production_server.py revoke-owner --email $ownerEmail
```

## Run the owner dashboard and interactive worker

1. Start Waitress using the production command below, or keep its existing service running. The public listener still binds to loopback port 5000.

   ```powershell
   Set-Location (Join-Path (git rev-parse --show-toplevel) 'job-agent')
   .\venv\Scripts\python.exe -B .\production_server.py
   ```

2. Sign in through Azure Remote Desktop as the **same Windows user**. In a second, ordinary PowerShell in that interactive desktop, run:

   ```powershell
   Set-Location (Join-Path (git rev-parse --show-toplevel) 'job-agent')
   .\venv\Scripts\python.exe -B .\desktop_worker.py
   ```

   Keep the RDP session connected during the workflow. The worker checks for an active Windows session and exits on disconnect. Restart it after reconnecting. Run only workflows permitted for your LinkedIn account and integration. The desktop worker uses standard visible Chromium. LinkedIn sign-in, security challenges and final application approval happen in that window.

3. Sign into the public dashboard as the Owner. Check **Desktop worker online**, save your profile and matching PDF, then choose **Connect LinkedIn Account**. Complete sign-in on the VM, wait for the verified identity, then confirm the applicant information. **Start Agent** begins the existing workflow. Inspect **Live activity**, handle unknown questions and review each application in RDP. Sign out or use **Stop Agent** to end the workflow.

The public server and desktop worker exchange commands and events through local SQLite tables under the Windows user's protected profile. Keep the existing NTFS permissions restricted to that Windows identity, SYSTEM and trusted administrators. The worker takes one job at a time, checks the initiating session and owner role, and derives the browser profile from that user's ID. It accepts two commands, connect and run. Website visitors cannot provide an executable, browser URL, browser profile path or desktop input through the worker. There is no additional listening port or Funnel mapping.

When Waitress disappears, its command lease expires after 12 seconds. Logout, session expiry or role revocation also terminates the active job. A restarted worker discards unfinished commands. The existing database gains role and worker tables in place. Existing applicant data and private-local Chromium profiles stay in their original locations. Perform the first owner connection interactively to establish the production owner's separate Chromium profile.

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
