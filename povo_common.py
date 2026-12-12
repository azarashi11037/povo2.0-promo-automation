#!/usr/bin/env python3
"""Shared utilities for povo2.0 automation runtime and CLI tools."""

from __future__ import annotations

import fcntl
import json
import os
import re
import ssl
import tempfile
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
PROMO_CODE_RE = re.compile(r"[A-Za-z0-9_-]{4,128}")
MAX_HISTORY_BYTES = 1_000_000
HISTORY_TAIL_CHUNK = 16_384


def now_jst() -> datetime:
    return datetime.now(JST)


def iso(value: datetime | None = None) -> str:
    return (value or now_jst()).astimezone(JST).isoformat(timespec="seconds")


def iso_minute(value: datetime) -> str:
    return (
        value.astimezone(JST)
        .replace(second=0, microsecond=0)
        .isoformat(timespec="minutes")
    )


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=JST)
    return parsed.astimezone(JST)


def parse_future_due(value: str) -> datetime:
    parsed = parse_dt(value)
    if parsed is None or parsed <= now_jst():
        raise ValueError("next_due_at must be in the future.")
    return parsed


def validate_promo_code(code: str, label: str = "POVO_PROMO_CODE") -> str:
    if not PROMO_CODE_RE.fullmatch(code):
        raise ValueError(f"{label} has an unsupported format.")
    return code


def require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise ValueError(f"Required GitHub Secret is missing: {name}")
    return value


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    """Atomically write bytes to *path* with restrictive permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=path.parent)
    try:
        try:
            os.fchmod(fd, mode)
            view = memoryview(data)
            written = 0
            while written < len(view):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_json(
    path: Path,
    value: Mapping[str, Any],
    *,
    sort_keys: bool = False,
    indent: int | None = 2,
) -> None:
    serialized = json.dumps(
        value, ensure_ascii=False, indent=indent, sort_keys=sort_keys
    ) + "\n"
    atomic_write_bytes(path, serialized.encode("utf-8"))


def load_json(path: Path, default: Mapping[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return dict(default)
    loaded: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"Expected JSON object in {path.name}")
    return loaded


@contextmanager
def file_lock(path: Path, *, blocking: bool = True) -> Iterator[bool]:
    with path.open("a+", encoding="utf-8") as handle:
        operation = fcntl.LOCK_EX
        if not blocking:
            operation |= fcntl.LOCK_NB
        try:
            fcntl.flock(handle.fileno(), operation)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def append_history(
    path: Path,
    event: str,
    *,
    max_bytes: int = MAX_HISTORY_BYTES,
    keep_lines: int = 300,
    **details: Any,
) -> None:
    entry: dict[str, Any] = {"time": iso(), "event": event, **details}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    path.chmod(0o600)
    if path.stat().st_size > max_bytes:
        lines = path.read_text(encoding="utf-8").splitlines()[-keep_lines:]
        atomic_write_bytes(path, ("\n".join(lines) + "\n").encode("utf-8"))


def read_history_tail(path: Path, limit: int = 20) -> list[dict[str, Any]]:
    """Read the last *limit* JSONL history entries without slurping the full file."""
    if limit <= 0 or not path.exists():
        return []
    size = path.stat().st_size
    if size == 0:
        return []

    chunk_size = min(size, HISTORY_TAIL_CHUNK)
    with path.open("rb") as handle:
        while True:
            offset = max(0, size - chunk_size)
            handle.seek(offset)
            raw = handle.read(size - offset)
            lines = raw.splitlines()
            if offset > 0 and lines:
                lines = lines[1:]
            if len(lines) >= limit or offset == 0:
                break
            chunk_size = min(size, chunk_size * 2)

    output: list[dict[str, Any]] = []
    for raw_line in reversed(lines[-limit:]):
        try:
            item: Any = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            output.append({"time": item.get("time"), "event": item.get("event")})
    return output


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """Return a cached TLS verification context with macOS/minimal-Linux CA fallback."""
    verify_paths = ssl.get_default_verify_paths()
    fallback_ca = Path("/etc/ssl/cert.pem")
    if verify_paths.cafile is None and fallback_ca.exists():
        return ssl.create_default_context(cafile=str(fallback_ca))
    return ssl.create_default_context()


def http_json_request(
    url: str,
    *,
    method: str,
    headers: Mapping[str, str],
    body: bytes | None = None,
    timeout: float = 30.0,
    include_body_length_on_error: bool = False,
) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(
        url,
        data=body,
        headers=dict(headers),
        method=method,
    )
    try:
        with urllib.request.urlopen(
            request, timeout=timeout, context=ssl_context()
        ) as response:
            payload = response.read()
            decoded: Any = json.loads(payload) if payload else {}
            return int(response.status), decoded if isinstance(decoded, dict) else {}
    except urllib.error.HTTPError as error:
        payload = error.read()
        try:
            decoded_err: Any = json.loads(payload) if payload else {}
            detail = decoded_err if isinstance(decoded_err, dict) else {}
        except json.JSONDecodeError:
            detail = {"body_length": len(payload)} if include_body_length_on_error else {}
        return int(error.code), detail
