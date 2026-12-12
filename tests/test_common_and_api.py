from __future__ import annotations

import base64
import json
import os
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import healthcheck
import povo_api
import povo_common


def _jwt(exp_offset: int = 3600) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {"external_id": "user-42", "exp": int(time.time()) + exp_offset}
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"{header}.{payload}.signature"


class CommonUtilitiesTests(unittest.TestCase):
    def test_atomic_write_sets_0600_and_leaves_no_temp_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "secret.bin"
            povo_common.atomic_write_bytes(target, b"hello-secret")
            self.assertEqual(target.read_bytes(), b"hello-secret")
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(root.iterdir()), [target])

    def test_non_blocking_file_lock_contention(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            lock_path = Path(temporary) / "op.lock"
            with (
                povo_common.file_lock(lock_path, blocking=True) as first,
                povo_common.file_lock(lock_path, blocking=False) as second,
            ):
                self.assertTrue(first)
                self.assertFalse(second)

    def test_read_history_tail_handles_large_file_and_bad_lines(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            hist = Path(temporary) / "history.jsonl"
            lines = [
                json.dumps({"time": f"t-{i}", "event": f"evt-{i}"}) for i in range(1500)
            ]
            lines.append("{corrupted json")
            lines.append(json.dumps({"time": "t-last", "event": "evt-last"}))
            hist.write_text("\n".join(lines) + "\n", encoding="utf-8")

            tail = povo_common.read_history_tail(hist, limit=5)
            self.assertEqual(tail[0], {"time": "t-last", "event": "evt-last"})
            self.assertEqual(tail[1], {"time": "t-1499", "event": "evt-1499"})
            self.assertEqual(len(tail), 4)

    def test_append_history_rotates_and_keeps_0600(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            hist = Path(temporary) / "history.jsonl"
            for i in range(25):
                povo_common.append_history(
                    hist, f"e-{i}", max_bytes=400, keep_lines=5
                )
            self.assertEqual(hist.stat().st_mode & 0o777, 0o600)
            remaining = hist.read_text(encoding="utf-8").splitlines()
            self.assertLessEqual(len(remaining), 10)
            self.assertIn("e-24", remaining[-1])

    def test_parse_future_due_and_promo_validation(self) -> None:
        future = (povo_common.now_jst() + timedelta(hours=2)).strftime(
            "%Y-%m-%dT%H:%M"
        )
        parsed = povo_common.parse_future_due(future)
        self.assertEqual(parsed.tzinfo, povo_common.JST)

        past = (povo_common.now_jst() - timedelta(minutes=5)).isoformat()
        with self.assertRaises(ValueError):
            povo_common.parse_future_due(past)

        self.assertEqual(povo_common.validate_promo_code("ABCD_1234-xy"), "ABCD_1234-xy")
        with self.assertRaises(ValueError):
            povo_common.validate_promo_code("bad code!")

    def test_ssl_context_is_cached_singleton(self) -> None:
        self.assertIs(povo_common.ssl_context(), povo_common.ssl_context())


class CredentialsAndClientTests(unittest.TestCase):
    def test_credentials_cache_hit_and_invalidation_on_disk_change(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cred_path = root / "credentials.xml"
            dev_path = root / "device.xml"
            token1 = _jwt(3600)
            token2 = _jwt(7200)

            created = povo_api.Credentials.create(cred_path, dev_path, "dev-1", token1)
            self.assertEqual(created.token, token1)

            # Warm cache hit must not invoke _decrypt
            with patch.object(
                povo_api, "_decrypt", side_effect=AssertionError("cache miss")
            ):
                loaded = povo_api.Credentials.load(cred_path, dev_path)
                self.assertEqual(loaded.token, token1)
                self.assertEqual(loaded.expiry, created.expiry)

            # External file update invalidates cache and decrypts new token
            povo_api._CREDENTIALS_CACHE.clear()
            loaded.persist_token(token2)
            # Simulate external writer replacing credentials.xml with a different mtime
            raw = cred_path.read_bytes()
            cred_path.write_bytes(raw)
            os.utime(cred_path, ns=(time.time_ns() + 1_000_000, time.time_ns() + 1_000_000))
            reloaded = povo_api.Credentials.load(cred_path, dev_path)
            self.assertEqual(reloaded.token, token2)

    def test_credentials_without_migration_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cred_path = root / "credentials.xml"
            dev_path = root / "device.xml"
            token = _jwt(1800)
            povo_api.Credentials.create(
                cred_path, dev_path, "dev-plain", token, migration_enabled=False
            )
            povo_api._CREDENTIALS_CACHE.clear()
            loaded = povo_api.Credentials.load(cred_path, dev_path)
            self.assertFalse(loaded.migration_enabled)
            self.assertEqual(loaded.token, token)

    def test_client_refresh_and_redeem_with_mocked_http(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            token1 = _jwt(1200)
            token2 = _jwt(4800)
            creds = povo_api.Credentials.create(
                root / "credentials.xml", root / "device.xml", "dev-2", token1
            )
            client = povo_api.PovoClient(creds)

            with patch.object(
                client,
                "_request",
                return_value=(200, {"success": True, "result": {"auth_token": token2}}),
            ):
                status, result = client.refresh(persist=True)
                self.assertEqual(status, 200)
                self.assertTrue(result["valid_auth_token"])
                self.assertEqual(client.credentials.token, token2)

            with patch.object(
                client,
                "_request",
                return_value=(
                    200,
                    {"success": True, "result": {"codeValid": True, "token": "hide"}},
                ),
            ):
                status, result = client.redeem("PROMO1234")
                self.assertEqual(status, 200)
                self.assertTrue(result["codeValid"])
                self.assertNotIn("hide", repr(result["_safe_diagnostic"]))


class HealthcheckTests(unittest.TestCase):
    def test_worker_health_states(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.dict(os.environ, {"POVO_DATA_DIR": str(root)}):
                self.assertEqual(healthcheck.worker_health(), 1)

                runtime = root / "runtime.json"
                runtime.write_text(
                    json.dumps({"worker_heartbeat_at": povo_common.iso()}),
                    encoding="utf-8",
                )
                self.assertEqual(healthcheck.worker_health(), 0)

                stale = (povo_common.now_jst() - timedelta(minutes=5)).isoformat()
                runtime.write_text(
                    json.dumps({"worker_heartbeat_at": stale}), encoding="utf-8"
                )
                self.assertEqual(healthcheck.worker_health(), 1)

                runtime.write_text("not-json", encoding="utf-8")
                self.assertEqual(healthcheck.worker_health(), 1)


if __name__ == "__main__":
    unittest.main()
