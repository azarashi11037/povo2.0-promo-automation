from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

import povo_api
import povo_common
import povo_web
import povo_worker


def _jwt(exp_offset: int = 3600) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {"external_id": "user-99", "exp": int(time.time()) + exp_offset}
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"{header}.{payload}.signature"


class WebDashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.password = "dashboard-strong-pass-123"
        self._write_auth("admin", self.password, iterations=5_000)
        self.auth_header = "Basic " + base64.b64encode(
            f"admin:{self.password}".encode()
        ).decode("ascii")
        povo_common.atomic_json(
            self.root / "state.json",
            {
                "version": 2,
                "phase": "scheduled",
                "paused": False,
                "next_due_at": "2099-01-01T12:00+09:00",
                "last_result": "initialized",
                "last_message": "ok",
            },
        )
        povo_common.atomic_json(
            self.root / "runtime.json",
            {"auth_ok": True, "worker_heartbeat_at": povo_common.iso()},
        )
        (self.root / "history.jsonl").write_text("", encoding="utf-8")

        self.patches = [
            patch.object(povo_web, "DATA_DIR", self.root),
            patch.object(povo_web, "STATE_FILE", self.root / "state.json"),
            patch.object(povo_web, "RUNTIME_FILE", self.root / "runtime.json"),
            patch.object(povo_web, "HISTORY_FILE", self.root / "history.jsonl"),
            patch.object(povo_web, "AUTH_FILE", self.root / "web_auth.json"),
            patch.object(povo_web, "STATE_LOCK_FILE", self.root / "state.lock"),
            patch.object(povo_web, "SESSION_LOCK_FILE", self.root / "session.lock"),
            patch.object(povo_web, "CREDENTIALS_FILE", self.root / "credentials.xml"),
            patch.object(povo_web, "DEVICE_FILE", self.root / "device.xml"),
        ]
        for p in self.patches:
            p.start()
        povo_web._AUTH_VERIFIED_DIGESTS.clear()
        povo_web._AUTH_CACHE_KEY_STAT = None

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.temporary.cleanup()

    def _write_auth(self, username: str, password: str, *, iterations: int) -> None:
        salt = os.urandom(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
        povo_common.atomic_json(
            self.root / "web_auth.json",
            {
                "username": username,
                "salt": salt.hex(),
                "iterations": iterations,
                "password_hash": digest.hex(),
            },
        )

    def test_valid_login_cache_and_invalidation(self) -> None:
        self.assertTrue(povo_web.valid_login(self.auth_header))
        self.assertFalse(povo_web.valid_login("Basic bad"))
        self.assertFalse(povo_web.valid_login(None))

        # Second check hits stat-validated cache without running PBKDF2
        with patch.object(
            hashlib, "pbkdf2_hmac", side_effect=AssertionError("expected auth cache hit")
        ):
            self.assertTrue(povo_web.valid_login(self.auth_header))

        # Rotating web_auth.json immediately invalidates old password
        new_pw = "rotated-strong-pass-456"
        self._write_auth("admin", new_pw, iterations=5_000)
        auth_path = self.root / "web_auth.json"
        os.utime(
            auth_path,
            ns=(time.time_ns() + 2_000_000, time.time_ns() + 2_000_000),
        )
        self.assertFalse(povo_web.valid_login(self.auth_header))
        new_hdr = "Basic " + base64.b64encode(f"admin:{new_pw}".encode()).decode("ascii")
        self.assertTrue(povo_web.valid_login(new_hdr))

    def test_http_endpoints_and_no_redeem_route(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), povo_web.Handler)
        port = server.server_port
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}"

            # /healthz works without auth
            with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(json.loads(resp.read()), {"ok": True})

            # /api/status requires auth
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base}/api/status", timeout=3)
            self.assertEqual(ctx.exception.code, 401)
            ctx.exception.close()

            # /api/status with auth succeeds
            req = urllib.request.Request(
                f"{base}/api/status", headers={"Authorization": self.auth_header}
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read())
                self.assertTrue(data["worker_healthy"])
                self.assertEqual(data["schedule_input"], "2099-01-01T12:00")

            # POST without X-Povo-Action rejected (CSRF guard)
            req = urllib.request.Request(
                f"{base}/api/pause",
                data=b"",
                method="POST",
                headers={"Authorization": self.auth_header},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=3)
            self.assertEqual(ctx.exception.code, 403)
            ctx.exception.close()

            # POST /api/pause succeeds with header
            req = urllib.request.Request(
                f"{base}/api/pause",
                data=b"",
                method="POST",
                headers={
                    "Authorization": self.auth_header,
                    "X-Povo-Action": "dashboard",
                },
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
            state = povo_common.load_json(self.root / "state.json", {})
            self.assertTrue(state["paused"])

            # POST /api/schedule stores minute precision
            future_str = (povo_common.now_jst() + timedelta(days=2)).strftime(
                "%Y-%m-%dT%H:%M"
            )
            req = urllib.request.Request(
                f"{base}/api/schedule",
                data=json.dumps({"value": future_str}).encode(),
                method="POST",
                headers={
                    "Authorization": self.auth_header,
                    "X-Povo-Action": "dashboard",
                    "Content-Type": "application/json",
                },
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
            state = povo_common.load_json(self.root / "state.json", {})
            self.assertEqual(state["next_due_at"], f"{future_str}+09:00")

            # Dashboard never exposes an immediate redeem endpoint
            req = urllib.request.Request(
                f"{base}/api/redeem",
                data=b"",
                method="POST",
                headers={
                    "Authorization": self.auth_header,
                    "X-Povo-Action": "dashboard",
                },
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=3)
            self.assertEqual(ctx.exception.code, 404)
            ctx.exception.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


class WorkerStateMachineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        povo_api.Credentials.create(
            self.root / "credentials.xml",
            self.root / "device.xml",
            "dev-worker",
            _jwt(3600),
        )
        (self.root / "code").write_text("VALID_PROMO_1\n", encoding="utf-8")
        povo_common.atomic_json(
            self.root / "state.json",
            {
                "version": 2,
                "phase": "scheduled",
                "paused": False,
                "next_due_at": "2020-01-01T00:00+09:00",
            },
        )
        self.patches = [
            patch.object(povo_worker, "DATA_DIR", self.root),
            patch.object(povo_worker, "CREDENTIALS_FILE", self.root / "credentials.xml"),
            patch.object(povo_worker, "DEVICE_FILE", self.root / "device.xml"),
            patch.object(povo_worker, "CODE_FILE", self.root / "code"),
            patch.object(povo_worker, "STATE_FILE", self.root / "state.json"),
            patch.object(povo_worker, "RUNTIME_FILE", self.root / "runtime.json"),
            patch.object(povo_worker, "HISTORY_FILE", self.root / "history.jsonl"),
            patch.object(povo_worker, "STATE_LOCK_FILE", self.root / "state.lock"),
            patch.object(povo_worker, "SESSION_LOCK_FILE", self.root / "session.lock"),
            patch.object(povo_worker, "SUBMIT_LOCK_FILE", self.root / "submit.lock"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.temporary.cleanup()

    def test_redeem_disabled_returns_4(self) -> None:
        with patch.dict(os.environ, {"POVO_ENABLE_REDEMPTION": "0"}):
            self.assertEqual(povo_worker.redeem_once(), 4)

    def test_redeem_blocks_unknown_and_recovers_submitting(self) -> None:
        state = povo_worker.load_state()
        state["phase"] = "submitting"
        povo_worker.save_state(state)

        povo_worker.recover_interrupted_submission()
        self.assertEqual(povo_worker.load_state()["phase"], "unknown")

        with patch.dict(os.environ, {"POVO_ENABLE_REDEMPTION": "1"}):
            self.assertEqual(povo_worker.redeem_once(), 3)

    def test_redeem_success_advances_schedule_7d1m(self) -> None:
        mock_client = MagicMock()
        mock_client.refresh.return_value = (200, {"valid_auth_token": True})
        mock_client.redeem.return_value = (
            200,
            {"codeValid": True, "_safe_diagnostic": {"success": True}},
        )
        with (
            patch.dict(os.environ, {"POVO_ENABLE_REDEMPTION": "1"}),
            patch.object(povo_worker, "safe_client", return_value=mock_client),
        ):
            self.assertEqual(povo_worker.redeem_once(), 0)
        state = povo_worker.load_state()
        self.assertEqual(state["phase"], "scheduled")
        self.assertEqual(state["last_result"], "success_api")
        self.assertIsNotNone(state["next_due_at"])
        self.assertIsNotNone(state["last_success_at"])

    def test_redeem_unconfirmed_sets_unknown(self) -> None:
        mock_client = MagicMock()
        mock_client.refresh.return_value = (200, {"valid_auth_token": True})
        mock_client.redeem.return_value = (
            400,
            {"codeValid": False, "_safe_diagnostic": {"message": "ALREADY_ACTIVE"}},
        )
        with (
            patch.dict(os.environ, {"POVO_ENABLE_REDEMPTION": "1"}),
            patch.object(povo_worker, "safe_client", return_value=mock_client),
        ):
            self.assertEqual(povo_worker.redeem_once(), 3)
        state = povo_worker.load_state()
        self.assertEqual(state["phase"], "unknown")
        self.assertEqual(state["last_api_diagnostic"], {"message": "ALREADY_ACTIVE"})

    def test_redeem_exception_sets_unknown(self) -> None:
        mock_client = MagicMock()
        mock_client.refresh.return_value = (200, {"valid_auth_token": True})
        mock_client.redeem.side_effect = TimeoutError("network timeout")
        with (
            patch.dict(os.environ, {"POVO_ENABLE_REDEMPTION": "1"}),
            patch.object(povo_worker, "safe_client", return_value=mock_client),
        ):
            self.assertEqual(povo_worker.redeem_once(), 3)
        self.assertEqual(povo_worker.load_state()["phase"], "unknown")

    def test_refresh_session_coalesces_extra_runtime_without_network_when_fresh(
        self,
    ) -> None:
        now_epoch = int(time.time())
        povo_worker.save_runtime(
            {
                "auth_ok": True,
                "last_refresh_attempt_epoch": now_epoch,
                "token_expires_at_epoch": now_epoch + 3600,
            }
        )
        with patch.object(
            povo_worker, "safe_client", side_effect=AssertionError("should not call API")
        ):
            ok = povo_worker.refresh_session(
                extra_runtime={"worker_running": True, "scheduler_paused": False}
            )
        self.assertTrue(ok)
        runtime = povo_worker.load_runtime()
        self.assertTrue(runtime["worker_running"])
        self.assertTrue(runtime["auth_ok"])

    def test_redeem_skips_redundant_refresh_when_freshly_prepared(self) -> None:
        now_epoch = int(time.time())
        povo_worker.save_runtime(
            {
                "auth_ok": True,
                "last_refresh_attempt_epoch": now_epoch - 5,
                "token_expires_at_epoch": now_epoch + 1800,
            }
        )
        mock_client = MagicMock()
        mock_client.credentials.expiry = now_epoch + 1800
        mock_client.redeem.return_value = (
            200,
            {"codeValid": True, "_safe_diagnostic": {"success": True}},
        )
        with (
            patch.dict(os.environ, {"POVO_ENABLE_REDEMPTION": "1"}),
            patch.object(povo_worker, "safe_client", return_value=mock_client),
        ):
            self.assertEqual(povo_worker.redeem_once(), 0)
        mock_client.refresh.assert_not_called()
        mock_client.redeem.assert_called_once_with("VALID_PROMO_1")

    def test_next_loop_sleep_clamps_to_prepare_window(self) -> None:
        soon = povo_common.now_jst() + timedelta(seconds=27)
        sleep_s = povo_worker.next_loop_sleep_seconds(
            {"paused": False, "phase": "scheduled", "next_due_at": soon.isoformat()}
        )
        self.assertGreater(sleep_s, 5.0)
        self.assertLessEqual(sleep_s, 8.0)

        inside = povo_common.now_jst() + timedelta(seconds=10)
        self.assertEqual(
            povo_worker.next_loop_sleep_seconds(
                {"paused": False, "phase": "scheduled", "next_due_at": inside.isoformat()}
            ),
            0.0,
        )

    def test_sleep_until_due_wakes_promptly_and_honors_stop(self) -> None:
        target = povo_common.now_jst() + timedelta(milliseconds=60)
        t0 = time.monotonic()
        self.assertTrue(povo_worker.sleep_until_due(target))
        elapsed = time.monotonic() - t0
        self.assertGreaterEqual(elapsed, 0.04)
        self.assertLess(elapsed, 0.5)

        with patch.object(povo_worker, "running", False):
            far = povo_common.now_jst() + timedelta(seconds=60)
            self.assertFalse(povo_worker.sleep_until_due(far))


if __name__ == "__main__":
    unittest.main()
