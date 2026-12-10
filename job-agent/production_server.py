"""Waitress entry point and console-only account provisioning for the public demo."""
import argparse
import getpass
import sys

from waitress import serve

from applier import MAX_RESUME_BYTES
from frontend_server import create_app
from public_demo import ORIGIN


def create_evaluator(app, email, name):
    if not sys.stdin.isatty():
        raise ValueError("Run account setup from an interactive terminal.")
    password = getpass.getpass("Evaluator password (12–256 characters): ")
    if password != getpass.getpass("Confirm evaluator password: "):
        raise ValueError("Passwords did not match.")
    app.extensions["dashboard_auth"].register(" ".join(name.split()), email.strip().casefold(), password)
    print("Evaluator account created.")


WAITRESS_OPTIONS = dict(
    host="127.0.0.1", port=5000, threads=8, trusted_proxy="127.0.0.1",
    trusted_proxy_count=1, trusted_proxy_headers={"x-forwarded-proto", "x-forwarded-for"},
    clear_untrusted_proxy_headers=True, max_request_body_size=MAX_RESUME_BYTES + 65536,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    setup = parser.add_subparsers(dest="action").add_parser("create-evaluator")
    setup.add_argument("--email", required=True)
    setup.add_argument("--name", default="Evaluator")
    args = parser.parse_args()
    try:
        app = create_app(public_demo=True)
        if args.action == "create-evaluator":
            create_evaluator(app, args.email, args.name)
            return
        print(f"Public demonstration for {ORIGIN} on 127.0.0.1:5000", flush=True)
        serve(app, **WAITRESS_OPTIONS)
    except (RuntimeError, ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
