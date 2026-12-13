"""Waitress entry point for the public Job Agent dashboard."""
import argparse
import ctypes
import getpass
import os
import sys

from waitress import serve

from applier import MAX_RESUME_BYTES
from frontend_server import create_app
from public_demo import ORIGIN


def create_account(app, email, name):
    if not sys.stdin.isatty():
        raise ValueError("Run account setup from an interactive terminal.")
    password = getpass.getpass("Account password (12–256 characters): ")
    if password != getpass.getpass("Confirm account password: "):
        raise ValueError("Passwords did not match.")
    app.extensions["dashboard_auth"].register(" ".join(name.split()), email.strip().casefold(), password)
    print("Account created.")


def change_owner(app, email, grant):
    if os.name != "nt" or not ctypes.windll.shell32.IsUserAnAdmin() or not sys.stdin.isatty():
        raise ValueError("Run owner administration in an elevated interactive PowerShell on the VM.")
    auth = app.extensions["dashboard_auth"]
    email = email.strip().casefold()
    if grant:
        user_id = auth.authenticate(email, getpass.getpass("Confirm this dashboard account's password: "))
        if not user_id:
            raise ValueError("Account credentials did not match.")
    else:
        with auth.connect() as db:
            row = db.execute("SELECT user_id FROM browser_owner JOIN users ON users.id=user_id WHERE email=?",
                             (email,)).fetchone()
        if not row:
            raise ValueError("This account is not the owner.")
        user_id = row["user_id"]
    auth.set_owner(user_id, grant)
    print("Role updated. Sign in again to use the new permissions.")


WAITRESS_OPTIONS = dict(
    host="127.0.0.1", port=5000, threads=8, trusted_proxy="127.0.0.1",
    trusted_proxy_count=1, trusted_proxy_headers={"x-forwarded-proto", "x-forwarded-for"},
    clear_untrusted_proxy_headers=True, max_request_body_size=MAX_RESUME_BYTES + 65536,
)


def configure_backend_network():
    """Opt-in startup configuration for proxy-aware outbound backend clients."""
    if os.environ.get("JOB_AGENT_BACKEND_TOR", "").strip().lower() not in {"1", "true", "yes", "on"}:
        return False
    from proxy_manager import ProxyManager
    if not ProxyManager().is_tor():
        raise RuntimeError("Backend Tor requested but the local SOCKS service did not verify as Tor. Check the service before starting.")
    proxy = "socks5h://127.0.0.1:9050"
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        os.environ[key] = proxy
        os.environ[key.lower()] = proxy
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "localhost,127.0.0.1,::1"
    print("Backend Tor verified; outbound proxy environment configured. Inbound HTTPS is unchanged.", flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action")
    setup = actions.add_parser("create-account", aliases=["create-evaluator"])
    setup.add_argument("--email", required=True)
    setup.add_argument("--name", default="Applicant")
    for name in ("grant-owner", "revoke-owner"):
        actions.add_parser(name).add_argument("--email", required=True)
    args = parser.parse_args()
    try:
        if not args.action:
            from llm_engine import load_project_environment
            load_project_environment()
            configure_backend_network()
        app = create_app(public_demo=True)
        if args.action in {"grant-owner", "revoke-owner"}:
            change_owner(app, args.email, args.action == "grant-owner")
            return
        if args.action:
            create_account(app, args.email, args.name)
            return
        print(f"Job Agent dashboard for {ORIGIN} on 127.0.0.1:5000", flush=True)
        try:
            serve(app, **WAITRESS_OPTIONS)
        finally:
            app.extensions["close_workers"]()
    except (RuntimeError, ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
