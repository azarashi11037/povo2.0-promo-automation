#!/usr/bin/env python3
"""Persistent povo2.0 session keeper and single-submit redemption scheduler."""

from __future__ import annotations

import argparse
import os
import signal
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import FrameType
from typing import Any

from povo_api import Credentials, PovoClient
from povo_common import JST as JST
from povo_common import MAX_HISTORY_BYTES as MAX_HISTORY_BYTES
from povo_common import append_history as _append_history
from povo_common import atomic_json as atomic_json
from povo_common import file_lock as file_lock
from povo_common import iso as iso
from povo_common import iso_minute as iso_minute
from povo_common import load_json as load_json
from povo_common import now_jst as now_jst
from povo_common import parse_dt as parse_dt
from povo_common import validate_promo_code

DATA_DIR = Path(os.environ.get("POVO_DATA_DIR", "/data"))
CREDENTIALS_FILE = DATA_DIR / "credentials.xml"
DEVICE_FILE = DATA_DIR / "device.xml"
CODE_FILE = DATA_DIR / "code"
STATE_FILE = DATA_DIR / "state.json"
RUNTIME_FILE = DATA_DIR / "runtime.json"
HISTORY_FILE = DATA_DIR / "history.jsonl"
STATE_LOCK_FILE = DATA_DIR / "state.lock"
SESSION_LOCK_FILE = DATA_DIR / "session.lock"
SUBMIT_LOCK_FILE = DATA_DIR / "submit.lock"

REDEMPTION_INTERVAL = timedelta(days=7, minutes=1)
LOOP_SECONDS = 15
NORMAL_REFRESH_SECONDS = 300
EXPIRY_SAFETY_SECONDS = 10 * 60
URGENT_REFRESH_SECONDS = 60
AUTH_RETRY_SECONDS = 300
DEFAULT_EARLY_WAIT_SECONDS = 15 * 60
PRE_DUE_PREPARE_SECONDS = 20
RECENT_REFRESH_GRACE_SECONDS = 45

_DEFAULT_STATE: dict[str, Any] = {
    "version": 2,
    "phase": "scheduled",
    "paused": True,
    "next_due_at": None,
    "last_success_at": None,
    "last_attempt_at": None,
    "last_result": "not_configured",
    "last_message": "A next due time must be configured.",
}

running = True


def load_state() -> dict[str, Any]:
    state = load_json(STATE_FILE, _DEFAULT_STATE)
    state.setdefault("paused", False)
    state["version"] = max(int(state.get("version", 1)), 2)
    return state


def save_state(state: dict[str, Any]) -> None:
    state["updated_at"] = iso()
    with file_lock(STATE_LOCK_FILE):
        atomic_json(STATE_FILE, state)


def normalize_due_precision(state: dict[str, Any]) -> dict[str, Any]:
    due = parse_dt(state.get("next_due_at"))
    if due is None:
        return state
    normalized = iso_minute(due)
    if state.get("next_due_at") != normalized:
        state["next_due_at"] = normalized
        save_state(state)
    return state


def load_runtime() -> dict[str, Any]:
    return load_json(RUNTIME_FILE, {})


def save_runtime(
    changes: dict[str, Any], *, base: dict[str, Any] | None = None
) -> dict[str, Any]:
    runtime = dict(base) if base is not None else load_runtime()
    runtime.update(changes)
    atomic_json(RUNTIME_FILE, runtime)
    return runtime


def append_history(event: str, **details: Any) -> None:
    _append_history(HISTORY_FILE, event, max_bytes=MAX_HISTORY_BYTES, **details)


def log(message: str) -> None:
    print(f"{iso()} {message}", flush=True)


def safe_client() -> PovoClient:
    return PovoClient(Credentials.load(CREDENTIALS_FILE, DEVICE_FILE))


def current_expiry() -> int:
    return Credentials.load(CREDENTIALS_FILE, DEVICE_FILE).expiry


def refresh_interval(expiry: int, now_epoch: int) -> int:
    """Choose a conservative cadence while avoiding rejected-request spam."""
    if expiry <= now_epoch:
        return AUTH_RETRY_SECONDS
    if expiry - now_epoch <= EXPIRY_SAFETY_SECONDS:
        return URGENT_REFRESH_SECONDS
    return NORMAL_REFRESH_SECONDS


def refresh_due(
    *,
    expiry: int,
    recorded_expiry: int,
    now_epoch: int,
    last_attempt: int,
    previous_auth_ok: bool,
) -> bool:
    """Refresh immediately for replaced credentials or at the expiry boundary."""
    if expiry > recorded_expiry:
        return True
    if expiry <= now_epoch and previous_auth_ok:
        return True
    return now_epoch - last_attempt >= refresh_interval(expiry, now_epoch)


def refresh_session(
    *, force: bool = False, extra_runtime: dict[str, Any] | None = None
) -> bool:
    runtime = load_runtime()
    now_epoch = int(time.time())
    last_attempt = int(runtime.get("last_refresh_attempt_epoch", 0) or 0)
    recorded_expiry = int(runtime.get("token_expires_at_epoch", 0) or 0)
    extra = extra_runtime or {}
    try:
        expiry = current_expiry()
    except Exception as error:
        heartbeat = iso()
        save_runtime(
            {
                **extra,
                "auth_ok": False,
                "last_refresh_at": heartbeat,
                "last_refresh_error": type(error).__name__,
                "worker_heartbeat_at": heartbeat,
            },
            base=runtime,
        )
        return False

    previous_auth_ok = runtime.get("auth_ok") is True
    attempt_due = refresh_due(
        expiry=expiry,
        recorded_expiry=recorded_expiry,
        now_epoch=now_epoch,
        last_attempt=last_attempt,
        previous_auth_ok=previous_auth_ok,
    )
    if not force and not attempt_due:
        locally_valid = expiry > now_epoch and previous_auth_ok
        save_runtime(
            {
                **extra,
                "auth_ok": locally_valid,
                "last_refresh_error": (
                    None if locally_valid else runtime.get("last_refresh_error")
                ),
                "token_expires_at_epoch": expiry,
                "worker_heartbeat_at": iso(),
            },
            base=runtime,
        )
        return locally_valid

    with file_lock(SESSION_LOCK_FILE):
        api = safe_client()
        status, result = api.refresh(persist=True)
        valid = status == 200 and bool(result.get("valid_auth_token"))
        expiry = api.credentials.expiry if valid else expiry
        heartbeat = iso()
        save_runtime(
            {
                **extra,
                "auth_ok": valid,
                "last_refresh_at": heartbeat,
                "last_refresh_attempt_epoch": now_epoch,
                "last_refresh_http": status,
                "last_refresh_error": None if valid else "refresh_rejected",
                "token_expires_at_epoch": expiry,
                "worker_heartbeat_at": heartbeat,
            },
            base=runtime,
        )
    if valid:
        append_history("session_refresh", http_status=status, token_expiry=expiry)
        return True
    append_history("session_refresh_failed", http_status=status)
    return False


def read_code() -> str:
    code = CODE_FILE.read_text(encoding="utf-8").strip()
    return validate_promo_code(code, label="The protected promo code")


def redeem_once() -> int:
    if os.environ.get("POVO_ENABLE_REDEMPTION") != "1":
        log("Redemption is disabled by configuration; skipped.")
        append_history("submission_disabled")
        return 4
    with file_lock(SUBMIT_LOCK_FILE, blocking=False) as acquired:
        if not acquired:
            log("Another redemption process holds the lock; skipped.")
            return 0

        state = load_state()
        if state.get("paused"):
            return 0
        if state.get("phase") in {"submitting", "unknown"}:
            log("A previous submission is uncertain; automatic retry is blocked.")
            return 3

        with file_lock(SESSION_LOCK_FILE):
            api = safe_client()
            now_epoch = int(time.time())
            runtime = load_runtime()
            last_refresh = int(runtime.get("last_refresh_attempt_epoch", 0) or 0)
            freshly_refreshed = (
                runtime.get("auth_ok") is True
                and 0 <= now_epoch - last_refresh <= RECENT_REFRESH_GRACE_SECONDS
                and api.credentials.expiry - now_epoch > EXPIRY_SAFETY_SECONDS
            )
            if not freshly_refreshed:
                refresh_status, refresh = api.refresh(persist=True)
                if refresh_status != 200 or not refresh.get("valid_auth_token"):
                    state["last_result"] = "pre_submit_auth_failure"
                    state["last_message"] = "Authentication failed before submission."
                    save_state(state)
                    append_history(
                        "pre_submit_auth_failure", http_status=refresh_status
                    )
                    return 2

            code = read_code()
            state["phase"] = "submitting"
            state["last_attempt_at"] = iso()
            state["last_result"] = "submitting_api"
            state["last_message"] = "One API redemption request is being submitted."
            save_state(state)
            append_history("submission_started")

            try:
                status, result = api.redeem(code)
            except Exception as error:
                state = load_state()
                state["phase"] = "unknown"
                state["last_result"] = "unknown_after_api_submission"
                state["last_message"] = (
                    "Submission outcome is unknown; automatic retry is blocked. "
                    f"Error type: {type(error).__name__}."
                )
                save_state(state)
                append_history("submission_unknown", error_type=type(error).__name__)
                return 3

        code_valid = result.get("codeValid")
        diagnostic = result.get("_safe_diagnostic", {})
        state = load_state()
        if status == 200 and code_valid is True:
            completed = now_jst()
            state["phase"] = "scheduled"
            state["last_success_at"] = iso(completed)
            state["next_due_at"] = iso_minute(completed + REDEMPTION_INTERVAL)
            state["submit_retry_count"] = 0
            state["last_result"] = "success_api"
            state["last_message"] = "Redemption succeeded through the official API."
            save_state(state)
            append_history("submission_success", http_status=status)
            log(f"Redemption succeeded. Next redemption: {state['next_due_at']}")
            return 0

        state["phase"] = "unknown"
        state["last_result"] = "rejected_or_unconfirmed_api"
        state["last_message"] = (
            f"Response was not confirmed as success (HTTP {status}, "
            f"codeValid={code_valid!r}); automatic retry is blocked."
        )
        state["last_api_diagnostic"] = diagnostic
        save_state(state)
        append_history(
            "submission_unconfirmed",
            http_status=status,
            code_valid=code_valid,
            diagnostic=diagnostic,
        )
        return 3


def due_now(state: dict[str, Any]) -> bool:
    due = parse_dt(state.get("next_due_at"))
    return bool(due and now_jst() >= due)


def seconds_until_due(state: dict[str, Any]) -> float | None:
    due = parse_dt(state.get("next_due_at"))
    return None if due is None else (due - now_jst()).total_seconds()


def next_loop_sleep_seconds(state: dict[str, Any]) -> float:
    """Clamp daemon sleep so it wakes in time to pre-refresh before the due minute."""
    if state.get("paused") or state.get("phase") in {"submitting", "unknown"}:
        return float(LOOP_SECONDS)
    remaining = seconds_until_due(state)
    if remaining is None or remaining <= 0:
        return float(LOOP_SECONDS)
    if remaining <= PRE_DUE_PREPARE_SECONDS:
        return 0.0
    return min(float(LOOP_SECONDS), max(0.5, remaining - PRE_DUE_PREPARE_SECONDS))


def sleep_until_due(due: datetime) -> bool:
    """Sleep accurately until *due* while remaining responsive to stop signals."""
    while running:
        remaining = (due - now_jst()).total_seconds()
        if remaining <= 0:
            return True
        time.sleep(min(remaining, 1.0))
    return False


def wait_for_due(state: dict[str, Any], max_wait_seconds: int) -> bool:
    """Wait only when a scheduled runner started shortly before the due minute."""
    due = parse_dt(state.get("next_due_at"))
    if due is None:
        return False
    remaining = (due - now_jst()).total_seconds()
    if remaining <= 0:
        return True
    if remaining > max_wait_seconds:
        return False
    log(
        f"Runner started {int(remaining)} seconds before the due minute; "
        "waiting with the refreshed session ready."
    )
    pre_refreshed = False
    while remaining > 0:
        if remaining > PRE_DUE_PREPARE_SECONDS:
            time.sleep(min(remaining - PRE_DUE_PREPARE_SECONDS, 5.0))
            if not refresh_session():
                log("Session refresh failed while waiting for due minute.")
                return False
        else:
            if not pre_refreshed:
                if not refresh_session(force=True):
                    log("Pre-due session refresh failed; aborting wait.")
                    return False
                pre_refreshed = True
            remaining = (due - now_jst()).total_seconds()
            if remaining <= 0:
                break
            time.sleep(min(remaining, 1.0))
        remaining = (due - now_jst()).total_seconds()
    log("The due minute has been reached; starting the single-submit path.")
    return True


def handle_signal(_signum: int, _frame: FrameType | None) -> None:
    global running
    running = False


def recover_interrupted_submission() -> None:
    state = load_state()
    if state.get("phase") == "submitting":
        state["phase"] = "unknown"
        state["last_result"] = "unknown_after_restart"
        state["last_message"] = "Worker restarted during an API submission."
        save_state(state)


def run_once(
    *,
    redeem_now: bool = False,
    wait_until_due: bool = False,
    max_wait_seconds: int = DEFAULT_EARLY_WAIT_SECONDS,
) -> int:
    """Refresh the session and execute at most one authorized redemption."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    recover_interrupted_submission()
    append_history("github_run_started")
    state = normalize_due_precision(load_state())
    is_due = due_now(state)
    if wait_until_due and not is_due:
        remaining = seconds_until_due(state)
        if remaining is None or remaining > max_wait_seconds:
            log("Redemption is outside the scheduled look-ahead window; skipped.")
            return 0
    if not refresh_session(force=True):
        log("Session refresh failed; no redemption was attempted.")
        return 2
    if state.get("paused"):
        log("Scheduler is paused; session refresh completed.")
        return 0
    if (
        not redeem_now
        and not is_due
        and (not wait_until_due or not wait_for_due(state, max_wait_seconds))
    ):
        log("Redemption is not due; session refresh completed.")
        return 0
    if redeem_now:
        log("A manually confirmed immediate redemption was requested.")
    return redeem_once()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once", action="store_true", help="refresh once and execute at most one due run"
    )
    parser.add_argument(
        "--redeem-now",
        action="store_true",
        help="immediately redeem once; requires POVO_CONFIRM_REDEEM_NOW=1",
    )
    parser.add_argument(
        "--wait-until-due",
        action="store_true",
        help="wait when a scheduled runner starts shortly before next_due_at",
    )
    parser.add_argument(
        "--max-wait-seconds",
        type=int,
        default=DEFAULT_EARLY_WAIT_SECONDS,
        help="maximum early-start wait; default: 900 seconds",
    )
    args = parser.parse_args()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if args.max_wait_seconds < 0:
        parser.error("--max-wait-seconds must not be negative")
    if args.redeem_now and os.environ.get("POVO_CONFIRM_REDEEM_NOW") != "1":
        parser.error("--redeem-now requires POVO_CONFIRM_REDEEM_NOW=1")
    if args.once or args.redeem_now:
        return run_once(
            redeem_now=args.redeem_now,
            wait_until_due=args.wait_until_due,
            max_wait_seconds=args.max_wait_seconds,
        )
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    recover_interrupted_submission()

    append_history("worker_started")
    log("povo2.0 worker started.")
    while running:
        sleep_seconds = float(LOOP_SECONDS)
        try:
            state = normalize_due_precision(load_state())
            due = parse_dt(state.get("next_due_at"))
            remaining = None if due is None else (due - now_jst()).total_seconds()
            in_prepare_window = (
                due is not None
                and remaining is not None
                and 0 < remaining <= PRE_DUE_PREPARE_SECONDS
                and not state.get("paused")
                and state.get("phase") not in {"submitting", "unknown"}
            )
            auth_ok = refresh_session(
                force=in_prepare_window,
                extra_runtime={
                    "worker_running": True,
                    "worker_error": None,
                    "scheduler_paused": bool(state.get("paused")),
                    "next_due_at": state.get("next_due_at"),
                },
            )
            if in_prepare_window and auth_ok and due is not None:
                if sleep_until_due(due):
                    latest = normalize_due_precision(load_state())
                    if due_now(latest) and not latest.get("paused"):
                        result = redeem_once()
                        if result == 2:
                            time.sleep(AUTH_RETRY_SECONDS)
                    state = normalize_due_precision(load_state())
            elif auth_ok and due_now(state) and not state.get("paused"):
                result = redeem_once()
                if result == 2:
                    time.sleep(AUTH_RETRY_SECONDS)
                state = normalize_due_precision(load_state())
            sleep_seconds = next_loop_sleep_seconds(state)
        except Exception as error:
            save_runtime(
                {
                    "worker_heartbeat_at": iso(),
                    "worker_error": type(error).__name__,
                }
            )
            append_history("worker_error", error_type=type(error).__name__)
            log(f"Worker loop error type: {type(error).__name__}")
        deadline = time.monotonic() + sleep_seconds
        while running:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            time.sleep(min(left, 1.0))

    save_runtime({"worker_running": False, "worker_stopped_at": iso()})
    append_history("worker_stopped")
    log("povo2.0 worker stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
