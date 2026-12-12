#!/usr/bin/env python3
"""Build private session files from GitHub Secrets without echoing them."""

from __future__ import annotations

import argparse
import base64
import binascii
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from povo_common import (
    atomic_json,
    atomic_write_bytes,
    iso_minute,
    parse_future_due,
    require_env,
    validate_promo_code,
)


def _decode_secret(name: str) -> bytes:
    try:
        return base64.b64decode(require_env(name), validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"{name} is not valid standard base64.") from error


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--next-due-at", required=True)
    args = parser.parse_args()

    due = parse_future_due(args.next_due_at)
    code = validate_promo_code(require_env("POVO_PROMO_CODE"))

    args.data_dir.mkdir(parents=True, exist_ok=True)
    args.data_dir.chmod(0o700)
    atomic_write_bytes(
        args.data_dir / "credentials.xml", _decode_secret("POVO_CREDENTIALS_B64")
    )
    atomic_write_bytes(args.data_dir / "device.xml", _decode_secret("POVO_DEVICE_B64"))
    atomic_write_bytes(args.data_dir / "code", (code + "\n").encode("utf-8"))
    state = {
        "version": 2,
        "phase": "scheduled",
        "paused": False,
        "next_due_at": iso_minute(due),
        "last_success_at": None,
        "last_attempt_at": None,
        "last_result": "github_session_imported",
        "last_message": "Authorized session imported into an encrypted GitHub bundle.",
    }
    atomic_json(args.data_dir / "state.json", state)
    print("Private session files prepared without printing secrets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
