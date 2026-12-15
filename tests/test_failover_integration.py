"""Real CLI subprocesses and territory locks, confined to a temporary data directory."""

import os
import shlex
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, call, patch

from server.pool.exec_watchdog import MAX_AUTO_FAILOVERS
from server.pool.models import AccountSlot, SwarmTaskItem


CODEX_STUB = r'''
import os, sys, time
from pathlib import Path

root = Path(os.environ["SWARM_DATA_DIR"])
slot = Path(os.environ["CODEX_HOME"]).name
args = sys.argv
ws = Path(args[args.index("-C") + 1])
out = Path(args[args.index("-o") + 1])
prompt = sys.stdin.read()
action = os.environ[slot + "_ACTION"]
with (root / "calls").open("a") as calls:
    print(slot, file=calls)
(root / slot).with_suffix(".pid").write_text(str(os.getpid()))
if action == "idle":
    assert args[args.index("-m") + 1] == "gpt-private"
    time.sleep(5)
    sys.exit(0)
print("session id: session-" + slot, flush=True)
if action == "protocol":
    print(prompt)
    print("please sign in")
    for _ in range(3):
        print("2026-12-14T16:32:41Z ERROR codex_core::util: OutputTextDelta without active item", flush=True)
elif action == "gateway":
    print("ERROR: 502 Bad Gateway", flush=True)
elif action == "loop":
    for i in range(4):
        print("ERROR: failed to run step", i, flush=True)
elif action == "blocked":
    print("[BLOCKED_BY_ERROR] worker stopped")
    sys.exit(1)
elif action in ("partial", "violation"):
    (ws / ("owned.txt" if action == "partial" else "other.txt")).write_text("partial")
    print("ERROR: Reconnecting... 4/5", flush=True)
elif action == "output":
    out.write_text("do not overwrite")
    sys.exit(2)
elif action in ("ok", "default"):
    if action == "default":
        assert "-m" not in args
    else:
        assert args[args.index("-m") + 1] == "auto/gpt-test"
    (ws / "owned.txt").write_text("codex")
    out.write_text("done")
    print("tokens used: 100")
    sys.exit(0)
time.sleep(12)
'''

AGY_STUB = r'''
import os, sys
from pathlib import Path

root = Path(os.environ["SWARM_DATA_DIR"])
with (root / "calls").open("a") as calls:
    print("agy", file=calls)
assert sys.argv[sys.argv.index("--model") + 1] == "gemini-4-neon-high"
assert "--resume" not in sys.argv
print("agy diagnostic", file=sys.stderr)
if os.environ["AGY_ACTION"] == "fail":
    sys.exit(7)
Path("owned.txt").write_text("gemini")
print('{"conversation_id":"new-agy","status":"SUCCESS","response":"agy done"}')
'''


class FailoverIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "SWARM_DATA_DIR": str(self.root), "HOME": str(self.root), "USERPROFILE": str(self.root),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
        }))
        server = str(Path(__file__).resolve().parents[1] / "server")
        with patch.object(sys, "path", [server, *sys.path]):
            from server.pool import task_runner
            from server.pool.telemetry import TelemetryMixin
            from territory_lock import TerritoryLockManager

        self.runner = task_runner
        self.ws = self.root / "workspace"
        self.ws.mkdir()
        script = self.root / "codex_stub.py"
        script.write_text(CODEX_STUB, encoding="utf-8")
        if os.name == "nt":
            self.codex = script.with_suffix(".cmd")
            self.codex.write_text(f'@echo off\n"{sys.executable}" -B "{script}" %*\n', encoding="utf-8")
        else:
            self.codex = script.with_suffix(".sh")
            self.codex.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, "-B", str(script)]) + ' "$@"\n')
            self.codex.chmod(0o755)
        agy = self.root / "agy_stub.py"
        agy.write_text(AGY_STUB, encoding="utf-8")
        self.discover = self.enterContext(patch.object(task_runner, "discover_agy_binary", return_value=str(agy)))
        self.enterContext(patch.object(task_runner, "build_agy_env", side_effect=os.environ.copy))
        self.enterContext(patch.object(TerritoryLockManager, "_scan_git_dirty_state", return_value=None))

        class Pool(task_runner.TaskRunnerMixin, TelemetryMixin):
            pass

        pool = self.pool = Pool()
        pool._mutex = threading.RLock()
        pool._running_procs = {}
        pool._session_slot_map = {}
        pool._save_state = Mock()
        pool.settings = {}
        pool.logs_root = self.root / "logs"
        pool.logs_root.mkdir()
        pool.locks = TerritoryLockManager(self.root / "locks.json")
        pool._slot_env = lambda slot: dict(os.environ, CODEX_HOME=slot.codex_home)
        pool._codex_timeout_sec = pool._agy_timeout_sec = 4
        pool._codex_poll_interval_sec = 0.02
        pool._codex_protocol_error_threshold = 3
        pool.slots = {
            "A": AccountSlot("A", "first", str(self.root / "A"), active_tasks=1),
            "B": AccountSlot("B", "backup", str(self.root / "B"), active_tasks=2,
                             available_models=["auto/gpt-test"]),
        }
        for slot in pool.slots.values():
            slot.logged_in = True
            slot.weekly_remaining_pct = 80
        pool.get_agy_status = Mock(side_effect=[
            {"installed": True, "updated_at": 0},
            {"installed": True, "updated_at": 1, "logged_in": True,
             "models": [{"id": "gemini-4-neon-medium"}, {"id": "gemini-4-neon-high"}]},
        ])
        self.log = pool.logs_root / "original.log"
        self.task = SwarmTaskItem(
            task_id="original", title="isolated", mode="work", engine="codex", slot_id="A",
            slot_label="first", model="gpt-test", service_tier="fast", reasoning_effort="medium",
            workspace_dir=str(self.ws), owned_paths=["owned.txt"], state_doc_path="docs/STATE.md",
            status="running", created_at=time.time(), log_path=str(self.log),
        )

    def execute(self, first="protocol", second="ok", agy="ok"):
        pool = self.pool
        ok, msg, _ = pool.locks.acquire_lock("original", "worker", "codex", str(self.ws), ["owned.txt"])
        self.assertTrue(ok, msg)
        with patch.dict(os.environ, A_ACTION=first, B_ACTION=second, AGY_ACTION=agy):
            start = time.monotonic()
            pool._run_codex_subprocess(str(self.codex), pool.slots["A"], self.task, "test work", "", "")
            self.elapsed = time.monotonic() - start
        self.assertEqual(self.task.task_id, "original")
        self.assertEqual(pool.locks.list_locks(), [])
        self.assertEqual(pool._running_procs, {})
        self.assertEqual([s.active_tasks for s in pool.slots.values()], [0, 2])
        pool._save_state.assert_called_once()
        self.assertLessEqual(self.task.failover_count, MAX_AUTO_FAILOVERS)
        self.assertEqual(len(self.task.failover_history), self.task.failover_count)
        self.assertTrue((self.root / "calls").exists(), self.task.error)
        self.calls = (self.root / "calls").read_text().splitlines()
        return self.task

    def test_protocol_kills_tree_and_switches_slot(self):
        task = self.execute()
        self.assertEqual(task.status, "completed", task.error)
        self.assertLess(self.elapsed, 2)
        pid = int((self.root / "A.pid").read_text())
        if os.name == "nt":
            import _winapi
            try:
                handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
            except OSError as exc:
                self.assertEqual(exc.winerror, 87)
            else:
                try:
                    self.assertEqual(_winapi.WaitForSingleObject(handle, 0), _winapi.WAIT_OBJECT_0)
                finally:
                    _winapi.CloseHandle(handle)
        else:
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)
        self.assertGreater(self.pool._degraded_slots()["A"] - time.monotonic(), 300)
        self.assertTrue(task.watchdog_triggered)
        self.assertEqual((task.slot_id, task.model, task.failover_count), ("B", "auto/gpt-test", 1))
        self.assertEqual(task.failover_history, ["A:stream_protocol->codex:B"])
        self.assertEqual((task.session_id, task.in_tokens, task.out_tokens), ("session-B", 85, 15))
        self.assertEqual(self.calls, ["A", "B"])
        self.discover.assert_not_called()

    def test_idle_wrapper_switches_from_api_default_to_oauth_and_reports_history(self):
        pool = self.pool
        pool.settings["use_cli_default_model"] = True
        pool.slots["A"].auth_mode = "custom_api"
        pool.slots["A"].api_model = "gpt-private"
        pool.slots["A"].active_tasks = 0
        pool.slots["B"].available_models = []
        pool._codex_first_byte_idle_sec = 0.4
        pool.tasks = {}
        pool._executor = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.enterContext(patch.object(pool, "_check_state_doc_gate", return_value=None))
        self.enterContext(patch.object(self.runner, "discover_codex_binary", return_value=str(self.codex)))
        kill_and_wait = self.runner._kill_and_wait
        stops = []

        def record_stop(proc):
            stops.append(time.monotonic() - start)
            kill_and_wait(proc)

        with patch.dict(os.environ, A_ACTION="idle", B_ACTION="default"), \
                patch.object(self.runner, "_kill_and_wait", record_stop):
            start = time.monotonic()
            result = pool.start_task(
                "idle wrapper", "test work", str(self.ws), owned_paths=["owned.txt"],
                preferred_slot_id="A", wait=True,
            )
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(stops), 1)
        self.assertGreaterEqual(stops[0], 0.4)
        self.assertLess(stops[0], 0.9)  # Allow for process startup and polling.
        self.assertAlmostEqual(pool._degraded_slots()["A"] - time.monotonic(), 180, delta=2)
        self.assertEqual((self.root / "calls").read_text().splitlines(), ["A", "B"])
        self.discover.assert_not_called()
        task_id = result["task"]["task_id"]
        meta = pool.get_task_transcript(task_id)["task"]
        self.assertEqual((meta["status"], meta["slot_id"], meta["model"]), ("completed", "B", "cli-default"))
        self.assertIs(meta["watchdog_triggered"], True)
        self.assertEqual(meta["failover_count"], 1)
        self.assertEqual(meta["failover_history"], ["A:idle_stall->codex:B"])
        self.assertIsNot(meta["failover_history"], pool.tasks[task_id].failover_history)
        self.assertEqual(meta["changed_files"], ["owned.txt"])
        self.assertEqual(pool.locks.list_locks(), [])
        self.assertEqual([s.active_tasks for s in pool.slots.values()], [0, 2])

    def test_two_hops_preserve_log_and_audit_agy_write(self):
        task = self.execute(second="gateway")
        self.assertEqual(task.status, "completed", task.error)
        self.assertEqual(self.calls, ["A", "B", "agy"])
        self.assertEqual((task.engine, task.model, task.failover_count), ("agy", "gemini-4-neon-high", 2))
        self.assertEqual(task.failover_history, [
            "A:stream_protocol->codex:B", "B:network_gateway->agy:gemini-4-neon-high",
        ])
        self.assertEqual(task.session_id, "new-agy")
        self.assertEqual(task.changed_files, ["owned.txt"])
        self.assertEqual(task.boundary_violations, [])
        self.assertEqual((self.ws / "owned.txt").read_text(), "gemini")
        self.assertEqual(self.pool.get_agy_status.call_args_list, [call(force=False), call(force=True)])
        log = self.log.read_text(encoding="utf-8")
        self.assertEqual(log.count("[SWARM-WATCHDOG]"), 2)
        self.assertIn("OutputTextDelta", log)
        self.assertIn("502 Bad Gateway", log)
        self.assertIn("agy diagnostic", log)

    def test_agy_failure_is_terminal_and_diagnostic_is_local(self):
        task = self.execute(second="gateway", agy="fail")
        self.assertEqual(task.status, "failed")
        self.assertEqual(task.failover_count, MAX_AUTO_FAILOVERS)
        self.assertEqual(self.calls, ["A", "B", "agy"])
        self.assertEqual(task.error, "官方 agy CLI 退出码 7：\nagy diagnostic")

    def test_error_loop_is_terminal(self):
        task = self.execute("loop")
        self.assertEqual((task.status, task.failover_count), ("failed", 0))
        self.assertIn("[SWARM-WATCHDOG:error_loop]", task.error)
        self.assertEqual(self.calls, ["A"])

    def test_worker_block_is_terminal(self):
        task = self.execute("blocked")
        self.assertEqual((task.status, task.failover_count), ("failed", 0))
        self.assertIn("[BLOCKED_BY_ERROR]", task.error)
        self.assertEqual(self.calls, ["A"])

    def test_partial_write_preserves_session_and_never_replays(self):
        task = self.execute("partial")
        self.assertEqual((task.status, task.failover_count), ("failed", 0))
        self.assertIn("Reconnecting... 4/5", task.error)
        self.assertEqual(task.session_id, "session-A")
        self.assertEqual(task.changed_files, ["owned.txt"])
        self.assertEqual((self.ws / "owned.txt").read_text(), "partial")
        self.assertEqual(self.calls, ["A"])

    def test_boundary_violation_stops_before_failover(self):
        task = self.execute("violation")
        self.assertEqual((task.status, task.failover_count), ("boundary_violation", 0))
        self.assertEqual(task.boundary_violations, ["other.txt"])
        self.assertEqual(self.calls, ["A"])

    def test_nonempty_output_prevents_replay(self):
        task = self.execute("output")
        self.assertEqual((task.status, task.summary), ("failed", "do not overwrite"))
        self.assertEqual(self.calls, ["A"])

    def test_gateway_signatures_are_anchored(self):
        check = self.runner._is_explicit_gateway_failure
        for line in ("401", "403", "429", "insufficient_quota", "usage_limit", "ERROR: 502",
                     "codex_core::util: OutputTextDelta without active item",
                     "2026-12-14T16:32:41Z ERROR codex_core::util: OutputItemDone without active item"):
            self.assertTrue(check(line, "", False, False), line)
            self.assertFalse(check(line, "用户取消", False, False))
            for prefix in ("+", "-", " ", "\t", "AssertionError: "):
                self.assertFalse(check(prefix + line, "", False, False))
