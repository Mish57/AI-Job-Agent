# Local dashboard accounts

## First launch

From the existing `job-agent` directory, generate and persist a random website session secret once. Use the same value across restarts.

```powershell
$jobAgentSecret = & .\venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
[Environment]::SetEnvironmentVariable('LINKEDIN_AGENT_SECRET_KEY', $jobAgentSecret, 'User')
$env:LINKEDIN_AGENT_SECRET_KEY = $jobAgentSecret
Remove-Variable jobAgentSecret
.\venv\Scripts\python.exe .\frontend_server.py
```

Open [Job Agent](http://127.0.0.1:5000/). Register a dashboard account, save an applicant profile and PDF résumé, then connect LinkedIn in Chromium. Confirm the saved applicant information before starting the agent. The website session lasts seven days unless you sign out sooner.

## Website and browser sessions

The SQLite database contains the following tables.

| Table | Columns |
| --- | --- |
| `users` | `id` primary key, `full_name`, unique normalized `email`, scrypt `password_hash`, `created_at` Unix timestamp |
| `web_sessions` | `token_hash` primary key, `user_id` foreign key referencing `users.id`, `expires_at` Unix timestamp |

The dashboard uses an HTTP-only, SameSite Strict signed session cookie with a revocable server-side token. Form and API mutations require a CSRF token. Each request resolves the local website user from that session.

On Windows, the database is under `%LOCALAPPDATA%\LinkedInJobAgent\accounts`. Each `users/<id>/` directory contains its own settings, uploaded résumé, LinkedIn metadata, latest run statistics and logs, and `chromium/<generation>/` profile. The browser worker holds a per-user file lock until it exits. A switch stops the old worker, removes that user's previous browser profile, and starts a clean Chromium profile. Disconnect removes the current browser profile. Both actions keep the saved applicant data and résumé. Existing standalone and pre-authentication dashboard data are left in place. Add the appropriate data while signed in to the new dashboard account.

LinkedIn sign-in and any security checks happen on LinkedIn in Chromium. The agent checks the signed-in profile link on LinkedIn Home before connecting it and again before starting a run. A missing or changed profile requires reconnecting. The dashboard shows the account name when the authenticated menu supplies one. Live submission requires the user to approve it in Chromium. LinkedIn's automation rules still apply. [LinkedIn User Agreement](https://www.linkedin.com/legal/user-agreement)

The latest finished run is saved per user. This project has no separate application-history archive. Local website accounts isolate dashboard access within the application. The operating system account hosting the app can access its files and open Chromium windows. Keep the Flask development server on loopback.

For remote users, deploy website authentication behind HTTPS and run each Chromium worker on the user's own device. A production remote design needs an authenticated, device-bound worker channel with per-user authorization, revocation, and short-lived job requests. Keep LinkedIn browser profiles on those devices and send the server only the activity and outcomes each user permits.
