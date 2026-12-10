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
- Private mode uses `%LOCALAPPDATA%\LinkedInJobAgent\accounts` and the original `frontend_server.py` launcher. Real LinkedIn sessions, worker controls, and live agent events are accessible only in private local mode. Public registration grants access to applicant tools and the practice form.
- Both modes use port 5000. Run the private dashboard on a separate machine while hosting this public service. To deliberately repurpose the VM for private use, first disable the public mapping and stop Waitress. See [private account setup](job-agent/LOCAL_ACCOUNTS.md).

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
