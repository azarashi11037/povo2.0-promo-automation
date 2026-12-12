#!/usr/bin/env python3
"""Create an encrypted povo2.0 session through the authorized email OTP flow."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from povo_api import APP_VERSION, BASE_URL, USER_AGENT, Credentials, PovoClient
from povo_common import (
    atomic_json,
    atomic_write_bytes,
    http_json_request,
    iso_minute,
    parse_future_due,
    require_env,
    validate_promo_code,
)
from tools.session_bundle import open_json, pack, seal_json

LOGIN_AAD = b"povo-promo-automation/login-challenge/v1"
PACKAGE_SUFFIX = "com.kddi.kdla.jp"
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_OTP_RE = re.compile(r"\d{6}")
_CHALLENGE_KEYS = frozenset({"email", "device_id", "auth_id", "created_at"})


def encrypt_challenge(challenge: dict[str, Any], output: Path, key: str) -> None:
    seal_json(
        challenge, output, key, aad=LOGIN_AAD, sort_payload_keys=False
    )


def decrypt_challenge(path: Path, key: str) -> dict[str, Any]:
    value = open_json(path, key, aad=LOGIN_AAD, label="login challenge")
    if not set(value) >= _CHALLENGE_KEYS:
        raise ValueError("Login challenge is incomplete.")
    return value


def _find(value: Any, key: str) -> Any:
    if isinstance(value, dict):
        for item_key, item in value.items():
            if item_key == key:
                return item
            found = _find(item, key)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find(item, key)
            if found is not None:
                return found
    return None


def _headers(device_id: str) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Accept-Language": "ja-JP",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-App-Platform": "Android",
        "X-App-Version": APP_VERSION,
        "X-Deviceid": device_id,
    }


def _post(path: str, body: dict[str, Any], device_id: str) -> tuple[int, dict[str, Any]]:
    return http_json_request(
        BASE_URL + path,
        method="POST",
        headers=_headers(device_id),
        body=json.dumps(body, separators=(",", ":")).encode("utf-8"),
    )


def start_login(email: str, challenge_path: Path, bundle_key: str) -> None:
    if not _EMAIL_RE.fullmatch(email):
        raise ValueError("POVO_LOGIN_EMAIL is not a valid email address.")
    device_id = f"{uuid.uuid4()}{PACKAGE_SUFFIX}"
    action_status, action = _post(
        "/api/v3/user-service/v4/jp/ja/mobile/users/login/action",
        {"email": email},
        device_id,
    )
    if action_status != 200:
        raise RuntimeError(f"Login action failed with HTTP {action_status}.")
    actions = _find(action, "actions")
    action_text = json.dumps(actions, ensure_ascii=True) if actions is not None else ""
    if "EMAIL_OTP" not in action_text:
        raise RuntimeError("Account did not offer the EMAIL_OTP login action.")
    otp_status, otp = _post(
        "/api/v3/user-service/v4/jp/ja/mobile/otp",
        {
            "device_id": device_id,
            "email": email,
            "otp_duration": 15,
            "auth_mode": "ENHANCED_EMAIL_OTP",
            "request_type": "LOGIN_EMAIL_OTP",
        },
        device_id,
    )
    auth_id = _find(otp, "auth_id")
    if otp_status != 200 or not isinstance(auth_id, str):
        raise RuntimeError(f"OTP send failed with HTTP {otp_status}.")
    encrypt_challenge(
        {
            "email": email,
            "device_id": device_id,
            "auth_id": auth_id,
            "created_at": int(time.time()),
        },
        challenge_path,
        bundle_key,
    )
    print("Email OTP sent and encrypted challenge saved; no secret was printed.")


def finish_login(
    challenge_path: Path,
    data_dir: Path,
    session_path: Path,
    otp_code: str,
    promo_code: str,
    next_due_at: str | None,
    bundle_key: str,
) -> None:
    if not _OTP_RE.fullmatch(otp_code):
        raise ValueError("POVO_LOGIN_OTP must contain exactly six digits.")
    validate_promo_code(promo_code)
    challenge = decrypt_challenge(challenge_path, bundle_key)
    if int(time.time()) - int(challenge["created_at"]) > 15 * 60:
        raise ValueError("The encrypted login challenge has expired; run login start again.")
    device_id = str(challenge["device_id"])
    status, response = _post(
        "/user-service/v5/public/jp/ja/mobile/users/auth",
        {
            "email_auth": {
                "auth_id": challenge["auth_id"],
                "otp_code": otp_code,
                "device_id": device_id,
            },
            "device": {
                "device_id": device_id,
                "device_type": "Mobile",
                "app_type": "ecosystem",
            },
        },
        device_id,
    )
    token = _find(response, "auth_token")
    if status != 200 or not isinstance(token, str):
        code = _find(response, "code")
        raise RuntimeError(f"Email OTP login failed with HTTP {status}, code {code!r}.")

    due = parse_future_due(next_due_at) if next_due_at else None

    data_dir.mkdir(parents=True, exist_ok=True)
    data_dir.chmod(0o700)
    credentials = Credentials.create(
        data_dir / "credentials.xml",
        data_dir / "device.xml",
        device_id,
        token,
    )
    profile_status, profile = PovoClient(credentials).profile_probe()
    if profile_status != 200 or not profile.get("authenticated"):
        raise RuntimeError(
            f"Login token failed the read-only profile check with HTTP {profile_status}."
        )
    atomic_write_bytes(data_dir / "code", (promo_code + "\n").encode("utf-8"))
    state = {
        "version": 2,
        "phase": "scheduled" if due else "ready_for_first_redemption",
        "paused": False,
        "next_due_at": iso_minute(due) if due else None,
        "last_success_at": None,
        "last_attempt_at": None,
        "last_result": "github_email_login",
        "last_message": (
            "Authorized email OTP login stored; awaiting the explicitly confirmed "
            "first redemption."
            if due is None
            else "Authorized email OTP login stored with an imported schedule."
        ),
    }
    atomic_json(data_dir / "state.json", state)
    pack(data_dir, session_path, bundle_key)
    print("Email OTP login succeeded and encrypted session bundle was created.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    start = subparsers.add_parser("start")
    start.add_argument("--output", type=Path, required=True)
    finish = subparsers.add_parser("finish")
    finish.add_argument("--challenge", type=Path, required=True)
    finish.add_argument("--data-dir", type=Path, required=True)
    finish.add_argument("--output", type=Path, required=True)
    finish.add_argument(
        "--next-due-at",
        help="optional recovery override; normal email login schedules after first success",
    )
    args = parser.parse_args()
    bundle_key = require_env("POVO_BUNDLE_KEY")
    if args.command == "start":
        start_login(require_env("POVO_LOGIN_EMAIL"), args.output, bundle_key)
    else:
        finish_login(
            args.challenge,
            args.data_dir,
            args.output,
            require_env("POVO_LOGIN_OTP"),
            require_env("POVO_PROMO_CODE"),
            args.next_due_at,
            bundle_key,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
