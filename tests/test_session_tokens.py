import json
import os
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


@contextmanager
def isolated_pool():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        server = Path(__file__).resolve().parents[1] / "server"
        with (
            patch.dict(os.environ, SWARM_DATA_DIR=td, HOME=td, USERPROFILE=td,
                       CODEX_HOME=str(root / ".codex")),
            patch.object(sys, "path", [str(server), *sys.path]),
            patch.object(Path, "home", return_value=root),
        ):
            from codex_pool import CodexSwarmPool

            with (
                patch("pool.codex_cli.discover_codex_binary", return_value=None),
                patch("pool.agy_cli.discover_agy_binary", return_value=None),
                patch.object(CodexSwarmPool, "get_agy_status", return_value={}),
            ):
                pool = CodexSwarmPool(root)
                with pool._executor:
                    yield pool


class SessionTokenTests(unittest.TestCase):
    def test_restart_clears_session_but_preserves_history(self):
        with isolated_pool() as pool:
            slot = pool.slots["local-default"]
            slot.session_in_tokens = 18_000_000
            slot.session_out_tokens = 1_800_000
            slot.lifetime_tokens = 25_000_000
            pool._save_state()

            restored = type(pool)(pool.data_dir)
            with restored._executor:
                self.assertEqual(restored.slots[slot.slot_id].lifetime_tokens, 25_000_000)
                summary = restored.get_dashboard_snapshot()["summary"]
                self.assertEqual(summary["session_total_tokens"], 0)

    def test_reset_saves_all_slots_under_lock(self):
        with isolated_pool() as pool:
            self.assertTrue(pool.add_slot("extra")["ok"])
            for slot in pool.slots.values():
                slot.session_in_tokens = 80
                slot.session_out_tokens = 20
                slot.lifetime_tokens = 500
            pool._save_state()
            save = pool._save_state

            def save_under_lock():
                self.assertTrue(pool._mutex._is_owned())
                save()

            with patch.object(pool, "_save_state", side_effect=save_under_lock):
                self.assertEqual(pool.reset_session_tokens(), {"ok": True, "reset_slots": 2})

            saved = json.loads(pool.state_file.read_text(encoding="utf-8"))["slots"]
            for sid, slot in pool.slots.items():
                self.assertEqual((slot.session_in_tokens, slot.session_out_tokens), (0, 0))
                self.assertEqual(saved[sid]["session_in_tokens"], 0)
                self.assertEqual(saved[sid]["session_out_tokens"], 0)
                self.assertEqual(saved[sid]["lifetime_tokens"], 500)

    def test_refresh_counts_local_usage_once(self):
        with isolated_pool() as pool:
            slot = pool.slots["local-default"]
            slot.session_in_tokens = 80
            slot.session_out_tokens = 20
            now = datetime.now(timezone.utc)
            sessions = Path(slot.codex_home) / "sessions" / now.strftime("%Y/%m/%d")
            sessions.mkdir(parents=True)
            usage = {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}
            event = {
                "timestamp": now.isoformat().replace("+00:00", "Z"),
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {"total_token_usage": usage, "last_token_usage": usage},
                },
            }
            log = sessions / f"rollout-{now:%Y-%m-%dT%H-%M-%S}-test.jsonl"
            log.write_text(json.dumps(event) + "\n", encoding="utf-8")

            for mode in (slot.auth_mode, "openai_api"):
                with self.subTest(mode=mode):
                    slot.auth_mode = mode
                    self.assertTrue(pool.refresh_slot(slot.slot_id)["ok"])
                    self.assertEqual((slot.today_tokens, slot.week_tokens, slot.lifetime_tokens),
                                     (150, 150, 150))
                    self.assertEqual((slot.session_in_tokens, slot.session_out_tokens), (80, 20))

    def test_refresh_without_logs_uses_session_tokens(self):
        with isolated_pool() as pool:
            slot = pool.slots["local-default"]
            slot.session_in_tokens = 80
            slot.session_out_tokens = 20
            for mode in (slot.auth_mode, "openai_api"):
                with self.subTest(mode=mode):
                    slot.auth_mode = mode
                    self.assertTrue(pool.refresh_slot(slot.slot_id)["ok"])
                    self.assertEqual((slot.today_tokens, slot.week_tokens, slot.lifetime_tokens),
                                     (100, 100, 100))
