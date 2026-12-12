#!/usr/bin/env python3
"""Encrypt or decrypt the minimal state needed by a GitHub Actions runner."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from povo_common import atomic_json, atomic_write_bytes

VERSION = 1
AAD = b"povo-promo-automation/session-bundle/v1"
FILES = ("credentials.xml", "device.xml", "code", "state.json")
SCRYPT_KDF: dict[str, str | int] = {"name": "scrypt", "n": 32768, "r": 8, "p": 1}


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    if len(passphrase) < 20:
        raise ValueError("POVO_BUNDLE_KEY must contain at least 20 characters.")
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(
        passphrase.encode("utf-8")
    )


def seal_json(
    payload: Mapping[str, Any],
    output: Path,
    passphrase: str,
    *,
    aad: bytes,
    sort_payload_keys: bool = True,
) -> None:
    """Encrypt a JSON-serializable object into an authenticated AES-256-GCM envelope."""
    salt = os.urandom(16)
    nonce = os.urandom(12)
    plaintext = json.dumps(
        payload, sort_keys=sort_payload_keys, separators=(",", ":")
    ).encode("utf-8")
    ciphertext = AESGCM(_derive_key(passphrase, salt)).encrypt(nonce, plaintext, aad)
    envelope = {
        "version": VERSION,
        "cipher": "AES-256-GCM",
        "kdf": SCRYPT_KDF,
        "salt": _b64encode(salt),
        "nonce": _b64encode(nonce),
        "ciphertext": _b64encode(ciphertext),
    }
    atomic_json(output, envelope, sort_keys=True, indent=None)


def open_json(
    bundle: Path,
    passphrase: str,
    *,
    aad: bytes,
    label: str,
) -> dict[str, Any]:
    """Authenticate and decrypt an AES-256-GCM JSON envelope."""
    envelope: Any = json.loads(bundle.read_text(encoding="utf-8"))
    if not isinstance(envelope, dict) or envelope.get("version") != VERSION:
        raise ValueError(f"Unsupported {label} version.")
    if envelope.get("cipher") != "AES-256-GCM":
        raise ValueError(f"Unsupported {label} cipher.")
    if envelope.get("kdf") != SCRYPT_KDF:
        raise ValueError(f"Unsupported {label} KDF parameters.")
    salt = _b64decode(str(envelope["salt"]))
    nonce = _b64decode(str(envelope["nonce"]))
    if len(salt) != 16 or len(nonce) != 12:
        raise ValueError(f"Invalid {label} salt or nonce length.")
    try:
        plaintext = AESGCM(_derive_key(passphrase, salt)).decrypt(
            nonce, _b64decode(str(envelope["ciphertext"])), aad
        )
    except InvalidTag as error:
        raise ValueError(f"{label.capitalize()} authentication failed.") from error
    payload: Any = json.loads(plaintext)
    if not isinstance(payload, dict):
        raise ValueError(f"{label.capitalize()} contents are invalid.")
    return payload


def pack(data_dir: Path, output: Path, passphrase: str) -> None:
    files: dict[str, str] = {}
    for name in FILES:
        path = data_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"Required session file is missing: {name}")
        files[name] = _b64encode(path.read_bytes())
    seal_json({"version": VERSION, "files": files}, output, passphrase, aad=AAD)


def unpack(bundle: Path, data_dir: Path, passphrase: str) -> None:
    payload = open_json(bundle, passphrase, aad=AAD, label="session bundle")
    files = payload.get("files")
    if (
        payload.get("version") != VERSION
        or not isinstance(files, dict)
        or set(files) != set(FILES)
    ):
        raise ValueError("Session bundle contents are incomplete or unexpected.")
    data_dir.mkdir(parents=True, exist_ok=True)
    data_dir.chmod(0o700)
    for name in FILES:
        atomic_write_bytes(data_dir / name, _b64decode(str(files[name])))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    pack_parser = subparsers.add_parser("pack")
    pack_parser.add_argument("--data-dir", type=Path, required=True)
    pack_parser.add_argument("--output", type=Path, required=True)
    unpack_parser = subparsers.add_parser("unpack")
    unpack_parser.add_argument("--input", type=Path, required=True)
    unpack_parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    passphrase = os.environ.get("POVO_BUNDLE_KEY", "")
    if not passphrase:
        parser.error("POVO_BUNDLE_KEY is required")
    if args.command == "pack":
        pack(args.data_dir, args.output, passphrase)
    else:
        unpack(args.input, args.data_dir, passphrase)
    print(f"Session bundle {args.command} completed without printing secrets.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
