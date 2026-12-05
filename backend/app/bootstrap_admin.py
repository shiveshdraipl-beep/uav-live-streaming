import argparse
import getpass
import re
import sys
import time
import uuid

from app.database import connect, init_db
from app.security import hash_password


def main() -> int:
    parser = argparse.ArgumentParser(description="Create the first UAV dashboard administrator")
    parser.add_argument("--username", required=True, help="Administrator username")
    parser.add_argument(
        "--allow-short-password-local",
        action="store_true",
        help="Allow an 8-character minimum only for loopback-only local development",
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9._-]{3,80}", args.username):
        parser.error("username must be 3-80 characters: letters, digits, dot, underscore, or hyphen")
    minimum_length = 8 if args.allow_short_password_local else 12
    password = getpass.getpass(f"Administrator password ({minimum_length}+ characters): ")
    confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        print("Passwords do not match.", file=sys.stderr)
        return 1
    try:
        password_hash = hash_password(password, allow_local_short=args.allow_short_password_local)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    init_db()
    with connect() as db:
        admin_exists = db.execute("SELECT 1 FROM users WHERE role = 'admin' LIMIT 1").fetchone()
        if admin_exists:
            print("An administrator already exists; bootstrap refused.", file=sys.stderr)
            return 1
        db.execute(
            "INSERT INTO users (id, username, password_hash, role, created_at) VALUES (?, ?, ?, 'admin', ?)",
            (str(uuid.uuid4()), args.username, password_hash, int(time.time())),
        )
    print("Administrator created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
