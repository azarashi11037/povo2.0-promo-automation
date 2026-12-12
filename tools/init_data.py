#!/usr/bin/env python3
"""Initialize a private data directory for self-hosted Docker deployment."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from povo_common import (
    atomic_json,
    atomic_write_bytes,
    iso_minute,
    parse_future_due,
    validate_promo_code,
)

ITERATIONS = 310_000
_USERNAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize a private data directory.")
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    data_dir = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    data_dir.chmod(0o700)
    protected = [data_dir / "web_auth.json", data_dir / "code", data_dir / "state.json"]
    if not args.force and any(path.exists() for path in protected):
        raise SystemExit(
            "Refusing to overwrite existing data; use --force if intentional."
        )

    username = input("Dashboard username: ").strip()
    if not _USERNAME_RE.fullmatch(username):
        raise SystemExit("Unsupported username format.")
    password = getpass.getpass("Dashboard password: ")
    if len(password) < 12:
        raise SystemExit("Use a dashboard password of at least 12 characters.")
    if password != getpass.getpass("Repeat dashboard password: "):
        raise SystemExit("Passwords do not match.")
    promo_code = getpass.getpass("Promo code (input hidden): ").strip()
    try:
        validate_promo_code(promo_code, label="Promo code")
    except ValueError as error:
        raise SystemExit(str(error)) from error

    due_text = input("Next run in JST (YYYY-MM-DDTHH:MM, blank to pause): ").strip()
    try:
        due = parse_future_due(due_text) if due_text else None
    except ValueError as error:
        raise SystemExit("The next run must be in the future.") from error

    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    auth = {
        "username": username,
        "salt": salt.hex(),
        "iterations": ITERATIONS,
        "password_hash": digest.hex(),
    }
    state = {
        "version": 2,
        "phase": "scheduled",
        "paused": due is None,
        "next_due_at": iso_minute(due) if due else None,
        "last_success_at": None,
        "last_attempt_at": None,
        "last_result": "initialized",
        "last_message": "Authentication must be checked before enabling redemption.",
    }
    atomic_json(data_dir / "web_auth.json", auth)
    atomic_write_bytes(data_dir / "code", (promo_code + "\n").encode("utf-8"))
    atomic_json(data_dir / "state.json", state)
    atomic_write_bytes(data_dir / "history.jsonl", b"")
    print(f"Initialized {data_dir} without printing secrets.")
    print(
        "Add authorized credentials.xml and device.xml, then keep all files mode 0600."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
