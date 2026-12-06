"""Command line for local accounts (run where the backend runs, with the same .env):

    python -m app.auth.manage ensure-admin          create SIC_ADMIN_USERNAME if missing
    python -m app.auth.manage set-password <user>   set a local account's password (asks for it)

Use set-password if the administrator password is lost.
"""

from __future__ import annotations

import argparse
import getpass
import sys

from app.auth.accounts import ensure_admin, set_local_password
from app.db import get_session_factory


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.auth.manage", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ensure-admin", help="create the local administrator from SIC_ADMIN_* if missing")
    pw = sub.add_parser("set-password", help="set the password of a local account")
    pw.add_argument("username")
    args = parser.parse_args(argv)

    with get_session_factory()() as session:
        if args.command == "ensure-admin":
            print("created" if ensure_admin(session) else "nothing to do (exists, or SIC_ADMIN_PASSWORD empty)")
            return 0
        password = getpass.getpass("New password: ")
        if password != getpass.getpass("Repeat: "):
            print("The passwords differ", file=sys.stderr)
            return 1
        try:
            set_local_password(session, args.username, password)
        except LookupError:
            print(f"No local account {args.username!r}", file=sys.stderr)
            return 1
        print("Password changed")
        return 0


if __name__ == "__main__":
    sys.exit(main())
