"""
Sets or changes the username/password required to access the web dashboard
(HTTP Basic Auth, enforced in web_app.py). Run this once during install,
and again any time you want to rotate the password.

Must be run as the same user the service runs as (or with ALPACA_DB_PATH
pointed at the right database file), so it writes to the database the
running service actually reads from.

Usage:
    python3 set_dashboard_password.py
"""
import getpass
import sys

from database import set_credential
from werkzeug.security import generate_password_hash


def main():
    username = input("Dashboard username: ").strip()
    if not username:
        print("ERROR: username cannot be empty", file=sys.stderr)
        sys.exit(1)

    password = getpass.getpass("Dashboard password: ")
    if len(password) < 8:
        print("ERROR: password must be at least 8 characters", file=sys.stderr)
        sys.exit(1)

    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("ERROR: passwords did not match", file=sys.stderr)
        sys.exit(1)

    set_credential("dashboard_username", username)
    set_credential("dashboard_password_hash", generate_password_hash(password))
    print(f"Dashboard credentials set for user '{username}'.")
    print("Restart the dashboard service for this to take effect if it's "
          "already running: sudo alpaca-bot-control restart")


if __name__ == "__main__":
    main()
