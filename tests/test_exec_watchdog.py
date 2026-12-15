"""Isolated watchdog tests with temporary logs and wrapped subprocesses."""

import ctypes
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from server.pool import exec_watchdog as wd


class _Clock:
    now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _Process:
    pid = 123

    def __init__(self, err, out, steps, rc):
        self.err = err
        self.out = out
        self.steps = iter(steps)
        self.rc = rc

    def poll(self):
        try:
            step = next(self.steps)
        except StopIteration:
            return self.rc
        stderr, stdout = step if isinstance(step, tuple) else (step, None)
        for path, data in ((self.err, stderr), (self.out, stdout)):
            if data is not None:
                with path.open("ab") as stream:
                    stream.write(data.encode() if isinstance(data, str) else data)
        return None


class MonitorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.attempt = 0

    def monitor(self, steps, *, rc=0, child=lambda pid: False, cancelled=False,
                no_out_path=False, **settings):
        self.attempt += 1
        err = self.root / f"{self.attempt}.err"
        out = None if no_out_path else self.root / f"{self.attempt}.out"
        proc = _Process(err, out, steps, rc)
        kill = Mock()
        self.clock = _Clock()
        with patch.object(wd, "time", self.clock):
            verdict = wd.run_monitored_subprocess(
                proc, err, out, lambda: cancelled, kill,
                wd.WatchdogConfig(poll_interval=1.0, **settings), child,
            )
        if verdict.aborted or verdict.hang_guard_triggered:
            kill.assert_called_once_with(proc)
        else:
            kill.assert_not_called()
        return verdict

    def check_abort(self, verdict, category, cooldown):
        self.assertTrue(verdict.aborted)
        self.assertEqual(verdict.return_code, -9)
        self.assertEqual(verdict.category, category)
        self.assertEqual(verdict.recoverable, cooldown > 0)
        self.assertEqual(verdict.cooldown_sec, cooldown)

    def test_protocol_split_utf8_offset_and_final_flush(self):
        old = "上次执行\nERROR: 429\n".encode()
        first = "2026-06-01T12:01:03.12Z ERROR codex_core::a::b: OutputItemDone without active item\n"
        last = "\x1b[31mERROR: 解析 invalid SSE event\x1b[0m".encode()
        split = last.index("解".encode()) + 1
        result = self.monitor(
            [old + first.encode(), "codex_core::x: OutputTextDelta without active item\n",
             last[:split], last[split:]], initial_err_offset=len(old), no_out_path=True,
        )
        self.check_abort(result, "stream_protocol", 600.0)
        self.assertEqual(result.protocol_error_count, 3)
        self.assertIn("ERROR: 解析 invalid SSE event", result.reason)
        self.assertIn("3", result.reason)
        self.assertNotIn("\x1b", result.reason)
        self.assertEqual(self.clock.now, 4)

    def test_protocol_count_on_normal_exit_and_with_output(self):
        line = "ERROR: unexpected EOF while parsing"
        result = self.monitor([line + "\n" + line], rc=1)
        self.assertEqual(result, wd.WatchdogVerdict(return_code=1, protocol_error_count=2))
        result = self.monitor([((line + "\n") * 6, "done")])
        self.assertEqual(result, wd.WatchdogVerdict(protocol_error_count=6))
        result = self.monitor([(line + "\n", "")], protocol_error_threshold=1)
        self.check_abort(result, "stream_protocol", 600.0)

    def test_reconnect_early_rounds_never_abort(self):
        logs = [
            f"{prefix}ERROR: Reconnecting... {n}/5 429 502 stream disconnected before completion\n"
            for prefix in ("", "[2026-06-01 10:11:12] ")
            for n in (1, 2, 3)
        ]
        self.assertEqual(self.monitor(logs, repeat_error_threshold=1), wd.WatchdogVerdict())

    def test_disconnect(self):
        for line in (
            "ERROR: Reconnecting... 4/5 502",
            "[2026-06-01T10:11:12Z] ERROR Reconnecting... 5/5",
            "ERROR: retry failed, stream disconnected before completion",
            "ERROR stream closed before response.completed",
        ):
            with self.subTest(line=line):
                self.check_abort(self.monitor([line + "\n"]), "stream_disconnect", 180.0)
                self.assertEqual(self.clock.now, 0)

    def test_quota_and_network(self):
        for token in ("401", "403", "429", "insufficient_quota", "usage_limit",
                      "hit your usage limit", "invalid_api_key", "authentication failed",
                      "rate limit exceeded"):
            with self.subTest(token=token):
                result = self.monitor([f"2026-06-01T12:01:03+08:00 ERROR {token}\n"])
                self.check_abort(result, "quota_or_auth", 600.0)
        for token in ("500", "502", "503", "504", "connection reset", "ECONNREFUSED",
                      "etimedout", "econnorted", "gateway timeout", "upstream connect error",
                      "tls handshake", "ssl error", "dns error", "proxy connect"):
            with self.subTest(token=token):
                self.check_abort(self.monitor([f"fatal: {token}\n"]), "network_gateway", 120.0)
        self.check_abort(self.monitor(["\x1b[31mERROR: 502\x1b[0m\n"],
                                      initial_err_offset=-10), "network_gateway", 120.0)

    def test_ignore_diff_source_and_prompt_blocks(self):
        logs = [
            "+ERROR: 401\n-ERROR: 502\n ERROR: Reconnecting... 5/5\n\tfatal: DNS error\n",
            "print('ERROR: 502')\nHTTP 502\nERROR: 15001\nfatal: 401\n",
            "<context>\nERROR: 503\n<instructions>\nERROR: 429\n",
            "</instructions>\nERROR: 502\n</context>\n",
            "<instructions>\nERROR: invalid SSE event\n</instructions>\n",
        ]
        self.assertEqual(self.monitor(logs, protocol_error_threshold=1), wd.WatchdogVerdict())
        self.check_abort(self.monitor(logs + ["ERROR: 503\n"]), "network_gateway", 120.0)

    def test_unclosed_prompt_recovers_at_model_activity_or_doc_end(self):
        error = "codex_core::stream: OutputTextDelta without active item\n"
        for boundary in ("codex", "thinking", "exec", "</doc>"):
            with self.subTest(boundary=boundary):
                logs = ["<context>\n<instructions>\nERROR: 502\n", boundary + "\n", error * 3]
                result = self.monitor(logs)
                self.check_abort(result, "stream_protocol", 600.0)
                self.assertEqual(result.protocol_error_count, 3)
        result = self.monitor(["<context>\nexec\n", None, None], first_byte_idle_sec=1,
                              stream_idle_sec=1)
        self.assertEqual(result, wd.WatchdogVerdict())

    def test_repeat_error_signature_and_reset(self):
        errors = [f"2026-06-01T10:11:0{i}Z ERROR file {i} missing\n" for i in range(4)]
        self.check_abort(self.monitor(errors), "error_loop", 0.0)
        self.assertEqual(self.clock.now, 3)
        logs = errors[:3] + ["ERROR: different\n"] + errors[:3]
        self.assertEqual(self.monitor(logs), wd.WatchdogVerdict())

    def test_consecutive_exec_failures_and_reset(self):
        failure = "exec\ncmd exited -2 in 17ms\n"
        self.check_abort(self.monitor([failure] * 6), "error_loop", 0.0)
        for reset in ("cmd succeeded in 2s", "cmd exited 0 in 10ms", "apply_patch", "apply patch"):
            with self.subTest(reset=reset):
                logs = [failure] * 5 + [reset + "\n"] + [failure] * 5
                self.assertEqual(self.monitor(logs), wd.WatchdogVerdict())

    def test_log_bloat_counts_only_new_bytes(self):
        options = dict(initial_err_offset=6, max_attempt_log_bytes=3)
        self.assertEqual(self.monitor(["旧的字"], **options), wd.WatchdogVerdict())
        self.check_abort(self.monitor(["旧的字", "!"], **options), "log_bloat", 0.0)

    def test_first_byte_and_stream_idle(self):
        settings = dict(first_byte_idle_sec=2, stream_idle_sec=4)
        self.check_abort(self.monitor([None] * 6, **settings), "idle_stall", 180.0)
        self.assertEqual(self.clock.now, 2)
        for line in ("codex", "thinking", "exec\ncmd succeeded in 1s"):
            with self.subTest(line=line):
                logs = [line + "\n", None, "partial"] + [None] * 5
                self.check_abort(self.monitor(logs, **settings), "idle_stall", 180.0)
                self.assertEqual(self.clock.now, 6)

    def test_idle_exempts_child_or_running_exec(self):
        child = Mock(return_value=True)
        result = self.monitor([None] * 5, child=child, first_byte_idle_sec=1)
        child.assert_called_with(_Process.pid)
        self.assertEqual(result, wd.WatchdogVerdict())
        result = self.monitor(["exec\n"] + [None] * 5, first_byte_idle_sec=1, stream_idle_sec=1)
        self.assertEqual(result, wd.WatchdogVerdict())

    def test_hang_guard_requires_both_files_quiet(self):
        logs = [(None, "a"), ("progress\n", None), (None, "b"), None, None]
        result = self.monitor(logs, hang_idle_seconds=2, first_byte_idle_sec=0)
        self.assertEqual(result, wd.WatchdogVerdict(hang_guard_triggered=True))
        self.assertEqual(self.clock.now, 4)

    def test_disabled_guards(self):
        result = self.monitor(["ERROR: 502\n", None, (None, "ok"), None],
                              enable_stream_abort=False, enable_idle_stall=False,
                              enable_hang_guard=False, hang_idle_seconds=0, first_byte_idle_sec=0)
        self.assertEqual(result, wd.WatchdogVerdict())

    def test_cancellation_and_timeout(self):
        result = self.monitor([None], cancelled=True, total_timeout=0)
        self.assertEqual(result, wd.WatchdogVerdict(aborted=True, return_code=-1, category="cancelled"))
        result = self.monitor([None] * 4, total_timeout=2)
        self.check_abort(result, "timeout", 90.0)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.reason, "执行超时（2s）")
        self.assertEqual(self.clock.now, 2)

    def test_child_lookup_isolated_proc_tree(self):
        self.assertFalse(wd.has_child_processes(0))
        self.assertFalse(wd.has_child_processes(-1))

        def process(pid, parent, name, state="S"):
            path = self.root / str(pid)
            path.mkdir(exist_ok=True)
            (path / "comm").write_text(name + "\n")
            (path / "stat").write_text(f"{pid} ({name}) {state} {parent} 0 0")

        process(45, 1, "sh")
        process(46, 45, "bash")
        process(47, 46, "python3")
        process(48, 47, "tool ) subprocess", "Z")
        with patch.object(wd, "os", SimpleNamespace(name="posix")), \
                patch.object(wd, "Path", return_value=self.root):
            self.assertFalse(wd.has_child_processes(45))
            process(48, 47, "tool ) subprocess")
            self.assertTrue(wd.has_child_processes(45))

    def test_deepest_codex_and_console_hosts(self):
        processes = {
            10: (1, "cmd.exe"), 11: (10, "node.exe"), 12: (11, "codex.exe"),
            13: (10, "conhost.exe"), 14: (12, "conhost.exe"), 15: (11, "other.exe"),
        }
        with patch.object(wd, "_process_snapshot", return_value=processes) as snapshot:
            self.assertFalse(wd.has_child_processes(10))
            snapshot.assert_called_once_with()
            processes[16] = (12, "node")
            self.assertTrue(wd.has_child_processes(10))
            processes[17] = (16, "codex")
            self.assertFalse(wd.has_child_processes(10))
            processes[18] = (17, "git")
            self.assertTrue(wd.has_child_processes(10))

    def test_windows_snapshot_closed_on_match_and_exception(self):
        kernel = Mock()
        kernel.CreateToolhelp32Snapshot.return_value = 91
        rows = iter([(45, 1, "CMD.EXE"), (46, 45, "ConHost.exe"), (47, 45, "python.exe")])

        def found(handle, entry):
            row = next(rows, None)
            if row is None:
                return False
            item = entry._obj
            item.th32ProcessID, item.th32ParentProcessID, item.szExeFile = row
            return True

        with patch.object(wd, "os", SimpleNamespace(name="nt")), \
                patch.object(ctypes, "WinDLL", return_value=kernel, create=True):
            kernel.Process32FirstW.side_effect = found
            kernel.Process32NextW.side_effect = found
            self.assertFalse(wd.has_child_processes(45))
            kernel.CreateToolhelp32Snapshot.assert_called_once_with(2, 0)
            kernel.CloseHandle.assert_called_once_with(91)
            kernel.CloseHandle.reset_mock()
            kernel.Process32FirstW.side_effect = OSError
            self.assertFalse(wd.has_child_processes(45))
            kernel.CloseHandle.assert_called_once_with(91)


class WrappedProcessTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.err = self.root / "stderr.log"
        self.out = self.root / "out.txt"

    def launch(self, body):
        (self.root / "stub.py").write_text(
            "import os, subprocess, sys, time\n"
            "from pathlib import Path\n"
            "def ready():\n"
            "    Path('pid.tmp').write_text(str(os.getpid()))\n"
            "    Path('pid.tmp').rename('ready')\n" + body,
            encoding="utf-8",
        )
        if os.name == "nt":
            # Wait for job assignment before spawning the stub or its tool.
            (self.root / "wrap.cmd").write_text(
                '@echo off\nset /p start_stub=\n"%STUB_PYTHON%" -B stub.py\nexit /b %errorlevel%\n'
            )
            command = ["cmd.exe", "/d", "/c", "wrap.cmd"]
        else:
            (self.root / "wrap.sh").write_text('"$STUB_PYTHON" -B stub.py\nexit $?\n')
            command = ["/bin/sh", "wrap.sh"]

        with self.err.open("wb") as stderr:
            proc = subprocess.Popen(
                command, cwd=self.root, env=dict(os.environ, STUB_PYTHON=sys.executable),
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr,
                start_new_session=os.name != "nt",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        self.addCleanup(proc.stdin.close)
        if os.name == "nt":
            kernel = ctypes.WinDLL("kernel32")
            kernel.CreateJobObjectW.restype = ctypes.c_void_p
            job = ctypes.c_void_p(kernel.CreateJobObjectW(None, None))
            if not job or not kernel.AssignProcessToJobObject(job, ctypes.c_void_p(int(proc._handle))):
                proc.kill()
                proc.wait()
                if job:
                    kernel.CloseHandle(job)
                self.fail("Could not isolate wrapper in a Windows job")
            self.addCleanup(kernel.CloseHandle, job)

        def kill_tree(process):
            if process.poll() is None:
                if os.name == "nt":
                    self.assertTrue(kernel.TerminateJobObject(job, 1))
                else:
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=3)

        self.addCleanup(kill_tree, proc)
        if os.name == "nt":
            proc.stdin.write(b"start\r\n")
        proc.stdin.close()
        ready = self.root / "ready"
        deadline = time.monotonic() + 5
        while not ready.exists():
            if proc.poll() is not None or time.monotonic() >= deadline:
                self.fail(f"Wrapper failed to start: {self.err.read_text(errors='replace')}")
            time.sleep(0.01)
        self.stub_pid = int(ready.read_text())
        self.assertNotEqual(proc.pid, self.stub_pid)
        return proc, kill_tree

    def test_silent_wrapper_triggers_idle_and_kills_tree(self):
        proc, kill_tree = self.launch("ready()\ntime.sleep(5)\n")
        self.assertFalse(wd.has_child_processes(proc.pid))
        config = wd.WatchdogConfig(first_byte_idle_sec=0.2, poll_interval=0.01, total_timeout=3)
        started = time.monotonic()
        result = wd.run_monitored_subprocess(proc, self.err, self.out, lambda: False, kill_tree, config)
        elapsed = time.monotonic() - started
        self.assertEqual(result.category, "idle_stall")
        self.assertLessEqual(elapsed, 0.4)
        self.assertIsNotNone(proc.poll())
        self.assertNotIn(self.stub_pid, wd._process_snapshot())

    def test_real_tool_exempts_wrapper_from_idle(self):
        proc, kill_tree = self.launch(
            'tool = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(1.2)"])\n'
            'ready()\n'
            'if tool.wait() != 0: sys.exit(1)\n'
            'Path("out.txt").write_text("done")\n'
        )
        self.assertTrue(wd.has_child_processes(proc.pid))
        config = wd.WatchdogConfig(first_byte_idle_sec=0.35, poll_interval=0.05, total_timeout=5)
        result = wd.run_monitored_subprocess(proc, self.err, self.out, lambda: False, kill_tree, config)
        self.assertEqual(result, wd.WatchdogVerdict(return_code=0))
        self.assertEqual(self.out.read_text(), "done")


class FinishedAttemptTests(unittest.TestCase):
    def test_rc_one_error_survives_stdout_flood(self):
        headline = "2026-06-01T11:22:33Z ERROR tool failed"
        log = headline + "\n" + "    ERROR: 502\nstdout 401\nordinary stdout\n" * 1000 + "last line"
        self.assertEqual(wd.extract_meaningful_error(log, 2), headline + "\nordinary stdout\nlast line")
        result = wd.classify_finished_attempt(wd.WatchdogVerdict(return_code=1), log, "", False)
        self.assertEqual(result.category, "nonzero_exit")
        self.assertTrue(result.recoverable)
        self.assertEqual(result.cooldown_sec, 90.0)
        self.assertTrue(result.reason.startswith(headline))
        self.assertEqual(len(result.reason.splitlines()), 16)

    def test_structured_errors_with_no_tail(self):
        errors = "ERROR: failed\nfatal: bad input\npanicked at src\nTraceback (most recent call last):"
        log = "<context>\nERROR: 403\n</context>\n" + errors + "\nnoise\n"
        self.assertEqual(wd.extract_meaningful_error(log, 0), errors)

    def test_classification_of_explicit_failures(self):
        for log, category, cooldown in (
            ("OutputTextDelta without active item", "stream_protocol", 600.0),
            ("ERROR: invalid SSE event", "stream_protocol", 600.0),
            ("ERROR: invalid_api_key", "quota_or_auth", 600.0),
            ("fatal: 502 Bad Gateway", "network_gateway", 120.0),
            ("unexpected status 503 Service Unavailable", "network_gateway", 120.0),
            ("ERROR: stream disconnected before completion", "stream_disconnect", 120.0),
        ):
            with self.subTest(log=log):
                result = wd.classify_finished_attempt(wd.WatchdogVerdict(return_code=1),
                                                      log + "\nstdout" * 50, "", False)
                self.assertEqual(result.category, category)
                self.assertEqual(result.cooldown_sec, cooldown)
                self.assertTrue(result.recoverable)
                self.assertIn(log, result.reason)

    def test_nonzero_assertion_or_progress_disables_blind_retry(self):
        for log, out, changed in (("AssertionError: expected HTTP 502", "", False),
                                  ("FAILED test_a", "", False),
                                  ("", "answer", False), ("", " ", True)):
            with self.subTest(log=log, out=out, changed=changed):
                result = wd.classify_finished_attempt(wd.WatchdogVerdict(return_code=2),
                                                      log, out, changed)
                self.assertFalse(result.recoverable)
                self.assertEqual(result.cooldown_sec, 0.0)

    def test_timeout_with_output_or_changes(self):
        timeout = wd.WatchdogVerdict(aborted=True, timed_out=True, return_code=-9,
                                     category="timeout", recoverable=True, cooldown_sec=90.0)
        for out, changed in (("partial", False), ("", True)):
            result = wd.classify_finished_attempt(timeout, "ERROR: 502", out, changed)
            self.assertEqual(result.category, "timeout")
            self.assertFalse(result.recoverable)
            self.assertEqual(result.cooldown_sec, 0.0)
        self.assertTrue(wd.classify_finished_attempt(timeout, "", " ", False).recoverable)

    def test_worker_block_overrides_other_verdicts(self):
        for log, out in (("[BLOCKED_BY_TEST]", ""), ("ERROR: 502", "[BLOCKED_BY_ERROR]")):
            initial = wd.WatchdogVerdict(aborted=True, category="stream_disconnect",
                                         recoverable=True, cooldown_sec=180.0)
            result = wd.classify_finished_attempt(initial, log, out, False)
            self.assertEqual(result.category, "blocked_by_worker")
            self.assertFalse(result.recoverable)
            self.assertEqual(result.cooldown_sec, 0.0)
        success = wd.WatchdogVerdict()
        self.assertEqual(wd.classify_finished_attempt(success, "ERROR: 429", "", False), success)


class FailoverTests(unittest.TestCase):
    def setUp(self):
        self.status = {"installed": True, "logged_in": True}
        self.options = dict(
            verdict=wd.WatchdogVerdict(category="timeout", recoverable=True),
            failover_count=0, codex_failover_used=False, agy_failover_used=False,
            has_healthy_codex_slot=True, gemini_fallback_model="gemini-4-neon-high",
        )

    def test_availability_and_reserve(self):
        for status in (None, {}, {"installed": True}, {"logged_in": True},
                       dict(self.status, gemini={"remaining_pct": 2.99}),
                       dict(self.status, models=[{"id": "claude"}])):
            self.assertIsNone(wd.pick_gemini_fallback_model(status))
        status = {"binary": "agy", "logged_in": True, "gemini": {"remaining_pct": 3.0}}
        self.assertEqual(wd.pick_gemini_fallback_model(status), "gemini-4-neon-high")
        self.assertIsNone(wd.pick_gemini_fallback_model(status, 3.1))

    def test_gemini_reserve_windows(self):
        for five_hour, weekly, expected in (
            (4.9, 60.3, None),
            (39.2, 4, None),
            (39.2, 60.3, "gemini-4-neon-high"),
            (5, 5.0, "gemini-4-neon-high"),
        ):
            with self.subTest(five_hour=five_hour, weekly=weekly):
                status = dict(self.status, gemini={
                    "five_hour_remaining_pct": five_hour,
                    "weekly_remaining_pct": weekly,
                })
                model = wd.pick_gemini_fallback_model(status, min_reserve_pct=5.0)
                self.assertEqual(model, expected)

    def test_gemini_reserve_ignores_boolean_and_non_numeric_values(self):
        quota = {"remaining_pct": False, "five_hour_remaining_pct": True, "weekly_remaining_pct": "1"}
        status = dict(self.status, gemini=quota)
        self.assertEqual(wd.pick_gemini_fallback_model(status), "gemini-4-neon-high")
        quota["weekly_remaining_pct"] = 0
        self.assertIsNone(wd.pick_gemini_fallback_model(status))

    def test_model_priority_and_alternatives(self):
        models = [{"id": name} for name in reversed(wd.GEMINI_FALLBACK_PRIORITY)]
        self.assertEqual(wd.pick_gemini_fallback_model(dict(self.status, models=models)),
                         "gemini-4-neon-high")
        models = [{"id": "other", "group": "gemini"}, {"id": "gemini-5-neon"},
                  {"id": "gemini-5-neon-high"}]
        for expected in ("gemini-5-neon-high", "gemini-5-neon", "other"):
            self.assertEqual(wd.pick_gemini_fallback_model(dict(self.status, models=models)), expected)
            models.pop()

    def test_slot_then_gemini_and_hard_cap(self):
        self.assertEqual(wd.MAX_AUTO_FAILOVERS, 2)
        self.assertEqual(wd.MAX_CODEX_SLOT_FAILOVERS, 1)
        self.assertEqual(wd.plan_next_failover(**self.options), {
            "engine": "codex", "model": "",
            "reason": "检测到 timeout，切换健康备用 Codex 槽位接管",
        })
        for change in (dict(codex_failover_used=True, failover_count=1),
                       dict(pinned_resume_session=True), dict(has_healthy_codex_slot=False)):
            self.assertEqual(wd.plan_next_failover(**(self.options | change)), {
                "engine": "agy", "model": "gemini-4-neon-high",
                "reason": "检测到 timeout 且无可用健康 Codex 槽位，降级切换至 Agy Gemini (gemini-4-neon-high) 省额兜底",
            })
        for change in (dict(failover_count=2), dict(failover_count=3), dict(is_consult=True),
                       dict(is_cancelled=True), dict(has_boundary_violation=True),
                       dict(verdict=wd.WatchdogVerdict()), dict(codex_failover_used=True,
                                                               agy_failover_used=True),
                       dict(has_healthy_codex_slot=False, gemini_fallback_model=None)):
            with self.subTest(change=change):
                self.assertIsNone(wd.plan_next_failover(**(self.options | change)))
