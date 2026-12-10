# Azure Windows Server 2025 · Job Agent evaluator demo

The public address is **https://ai-job-agent-vm.tail89938f.ts.net**. Tailscale terminates HTTPS and proxies to Waitress on **127.0.0.1:5000**. Keep TCP 5000 private in Windows Firewall and Azure network settings. The professor signs in with a provisioned dashboard account.

## 1. Get the deployment branch

If the changes are still on your workstation, publish the committed branch from the repository first.

```powershell
git push origin cloud-deployment
```

On the VM, open PowerShell inside the existing checkout under the Windows account that will run the demo.

```powershell
Set-Location (git rev-parse --show-toplevel)
git switch cloud-deployment
git pull --ff-only origin cloud-deployment
Set-Location .\job-agent
.\venv\Scripts\python.exe -m pip install "flask>=3.1,<4" "waitress>=3.0.2,<4"
```

These are the web-server requirements for an already working project environment. For a new environment, install the full `requirements.txt` using a Python version compatible with the existing project dependencies. Keep the working project’s Gemini configuration in its existing location.

## 2. Create the demo secret and evaluator account

Run once in the VM terminal. This generates the signing key locally, persists it for the current Windows user, and makes it available in this shell. Use a distinct key for private mode.

```powershell
$demoKey = [Environment]::GetEnvironmentVariable('JOB_AGENT_DEMO_SECRET_KEY', 'User')
if ([string]::IsNullOrWhiteSpace($demoKey)) {
    $demoKey = (& .\venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))").Trim()
    [Environment]::SetEnvironmentVariable('JOB_AGENT_DEMO_SECRET_KEY', $demoKey, 'User')
}
$env:JOB_AGENT_DEMO_SECRET_KEY = $demoKey
Remove-Variable demoKey
$evaluatorEmail = Read-Host 'Evaluator sign-in email'
.\venv\Scripts\python.exe -B .\production_server.py create-evaluator --email $evaluatorEmail --name "Evaluator"
```

Enter and confirm a unique password at the hidden prompts. Share the password privately. Repeat the account command with another email for an independent evaluator workspace. The public registration route returns 404. Login attempts use a five-minute window with limits of five per email, ten per client IP and sixty across the process. A limited request returns HTTP 429 with a `Retry-After` header. Restarting Waitress clears the counters.

## 3. Start the production server

Both modes use port 5000. Check the current listener. If your private dashboard is using it, finish any active run and stop that dashboard with Ctrl+C in its terminal before starting the demo.

```powershell
Get-NetTCPConnection -State Listen -LocalPort 5000 -ErrorAction SilentlyContinue |
    Select-Object LocalAddress, LocalPort, OwningProcess
.\venv\Scripts\python.exe -B .\production_server.py
```

Leave the Waitress terminal running. Restart this command under the same Windows user after a reboot or logoff. A plain browser request to the loopback address gives HTTP 400 in demo mode because the public app requires the HTTPS scheme and the deployment hostname.

## 4. Enable Funnel

In a second PowerShell terminal on the VM, check the authenticated node name and existing sharing configuration. Reserve HTTPS port 443 on this node for this dashboard. Funnel needs MagicDNS, HTTPS certificates, and the tailnet policy permission for this node to use Funnel. Follow the CLI authorization link if prompted. [Funnel requirements](https://tailscale.com/docs/features/tailscale-funnel)

```powershell
$ts = (Get-Command tailscale.exe -ErrorAction Stop).Source
$nodeName = ((& $ts status --json | ConvertFrom-Json).Self.DNSName).TrimEnd('.')
if ($nodeName -ne 'ai-job-agent-vm.tail89938f.ts.net') { throw "Unexpected Tailscale node: $nodeName" }
& $ts funnel status
& $ts funnel --bg --https=443 http://127.0.0.1:5000
& $ts funnel status
Get-NetTCPConnection -State Listen -LocalPort 5000 | Select-Object LocalAddress, LocalPort
```

The output should show the public HTTPS URL forwarding to the loopback listener. The `--bg` setting persists across Tailscale restarts. Waitress trusts one loopback proxy hop for the HTTPS scheme and client address. Flask validates the original Host, requires CSRF tokens for changes, and issues a host-only Secure, HttpOnly, SameSite=Strict session cookie. [Funnel CLI](https://tailscale.com/docs/reference/tailscale-cli/funnel) · [Waitress proxy settings](https://docs.pylonsproject.org/projects/waitress/en/stable/arguments.html)

## 5. Verify from outside the tailnet

From an internet-connected device with Tailscale disconnected, run these PowerShell commands. Expect **200**, **404**, and **401**, respectively.

```powershell
$public = 'https://ai-job-agent-vm.tail89938f.ts.net'
curl.exe -sS -o NUL -w "%{http_code}\n" "$public/login"
curl.exe -sS -o NUL -w "%{http_code}\n" "$public/register"
curl.exe -sS -o NUL -w "%{http_code}\n" "$public/api/answer-memory"
```

Sign in and try the professor’s walkthrough:

1. Save the applicant name **Example Candidate**, an example email, a fictitious phone number, and the fresher setting. Download the sample résumé from the Resume card and upload it through the existing PDF validator.
2. Choose **Analyze Resume** to inspect detected skills and recommended roles. In Career tools, try a synthetic analyst job description mentioning Python and SQL. Check compatibility and generate a cover letter.
3. In Knowledge base, save an example current location. Ask the screening assistant where the applicant lives, review the suggestion, and save the approved answer. Inspect Answer memory, then sign out and back in to verify persistence.
4. Open **Local form** and complete its synthetic questions through final review. Configure your existing Gemini key and enable evaluator consent in the dashboard to exercise AI generation. The existing local tools and approved-answer retrieval remain usable without a provider response.

The demo creates its own SQLite database, profiles, résumés, knowledge base and answer memory under `%LOCALAPPDATA%\LinkedInJobAgentDemo\accounts`. Private local data resides under `%LOCALAPPDATA%\LinkedInJobAgent\accounts`. Leave the demo directory independent. Each evaluator starts with an empty workspace. Use synthetic applicant information for the walkthrough. Public routes cannot connect LinkedIn, open Chromium, start a worker or submit an application.

## 6. End the demo and return to private mode

On the VM, remove this HTTPS Funnel mapping before switching the loopback listener back to the local app.

```powershell
tailscale.exe funnel --bg --https=443 off
tailscale.exe funnel status
```

Stop Waitress with Ctrl+C in its terminal. From `job-agent`, start the existing private dashboard and open **http://127.0.0.1:5000** on the VM.

```powershell
.\venv\Scripts\python.exe -B .\frontend_server.py
```

## Project checks

From `job-agent`, use the existing environment with its Playwright Chromium installation:

```powershell
.\venv\Scripts\python.exe -B -m unittest discover -v
```

The public deployment tests exercise a real loopback Waitress listener with simulated proxy headers. The external HTTPS checks above verify the separate DNS, certificate, Funnel and VM configuration.
