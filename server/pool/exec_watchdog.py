"""Local, file-based subprocess monitoring and bounded failover decisions."""

import os
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Dict, Optional


MAX_AUTO_FAILOVERS = 2
MAX_CODEX_SLOT_FAILOVERS = 1
DEFAULT_FIRST_BYTE_IDLE_SEC = 75.0
DEFAULT_STREAM_IDLE_SEC = 105.0
DEFAULT_PROTOCOL_ERROR_THRESHOLD = 3
DEFAULT_REPEAT_ERROR_THRESHOLD = 4
DEFAULT_CONSECUTIVE_EXEC_FAIL_THRESHOLD = 6
DEFAULT_MAX_ATTEMPT_LOG_BYTES = 4 * 1024 * 1024
GEMINI_FALLBACK_PRIORITY = (
    "gemini-4-neon-high",
    "gemini-4-neon-medium",
    "gemini-pro-orchestrator-neon",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-medium",
)


@dataclass
class WatchdogConfig:
    total_timeout: float = 900.0
    hang_idle_seconds: float = 18.0
    poll_interval: float = 0.5
    enable_stream_abort: bool = True
    enable_hang_guard: bool = True
    enable_idle_stall: bool = True
    first_byte_idle_sec: float = DEFAULT_FIRST_BYTE_IDLE_SEC
    stream_idle_sec: float = DEFAULT_STREAM_IDLE_SEC
    protocol_error_threshold: int = DEFAULT_PROTOCOL_ERROR_THRESHOLD
    repeat_error_threshold: int = DEFAULT_REPEAT_ERROR_THRESHOLD
    consecutive_exec_fail_threshold: int = DEFAULT_CONSECUTIVE_EXEC_FAIL_THRESHOLD
    max_attempt_log_bytes: int = DEFAULT_MAX_ATTEMPT_LOG_BYTES
    initial_err_offset: int = 0


@dataclass
class WatchdogVerdict:
    aborted: bool = False
    timed_out: bool = False
    hang_guard_triggered: bool = False
    return_code: int = 0
    category: str = ""
    reason: str = ""
    recoverable: bool = False
    cooldown_sec: float = 0.0
    protocol_error_count: int = 0


def _process_snapshot():
    processes = {}
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel = ctypes.WinDLL("kernel32")
        snapshot = kernel.CreateToolhelp32Snapshot
        snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        snapshot.restype = wintypes.HANDLE
        first, next_entry = kernel.Process32FirstW, kernel.Process32NextW
        for func in (first, next_entry):
            func.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
            func.restype = wintypes.BOOL
        close = kernel.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        handle = snapshot(0x00000002, 0)
        if not handle or handle == wintypes.HANDLE(-1).value:
            return processes
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            valid = first(handle, ctypes.byref(entry))
            while valid:
                processes[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile.lower())
                valid = next_entry(handle, ctypes.byref(entry))
        finally:
            close(handle)
    else:
        for path in Path("/proc").iterdir():
            if not path.name.isdecimal():
                continue
            try:
                # The parenthesized comm in stat can contain spaces and ')'.
                fields = (path / "stat").read_bytes().rsplit(b")", 1)[1].split()
                if fields[0] in (b"Z", b"X"):
                    continue
                name = (path / "comm").read_text(errors="replace").strip().lower()
                processes[int(path.name)] = (int(fields[1]), name)
            except (OSError, ValueError, IndexError):
                continue  # A process may exit mid-scan.
    return processes


_SHELLS = {"cmd.exe", "cmd", "sh", "bash", "dash", "env"}


def has_child_processes(pid: int) -> bool:
    """Count tools below the engine, excluding launchers and console hosts."""
    if pid <= 0:
        return False
    try:
        processes = _process_snapshot()
    except Exception:
        return False
    if pid not in processes:
        return False

    children_map = {}
    for child, (parent, name) in processes.items():
        if child != pid and name != "conhost.exe":
            children_map.setdefault(parent, []).append(child)

    engine_pid = pid
    deepest = 0
    stack = [(pid, 0)]
    visited = set()
    while stack:
        current, depth = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        if depth > deepest and processes[current][1] in ("codex.exe", "codex"):
            engine_pid, deepest = current, depth
        for child in children_map.get(current, ()):
            stack.append((child, depth + 1))

    if not deepest:
        # Without Codex, unwrap only unambiguous shell -> command chains.
        while processes[engine_pid][1] in _SHELLS:
            children = children_map.get(engine_pid, ())
            if len(children) != 1:
                break
            engine_pid = children[0]
    return bool(children_map.get(engine_pid))


_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_PROMPT_TAG = re.compile(r"<(/?)(context|instructions)\b[^>]*>", re.I)
_MODEL_ACTIVITY = re.compile(r"^(?:codex|thinking|exec)\b", re.I)
_TIMESTAMP = re.compile(r"^\[?\d{4}-\d\d-\d\d[T ][\d:.+Z-]+\]?\s+", re.I)
_ERROR = re.compile(r"^ERROR\b:?\s*", re.I)
_STRUCTURED = re.compile(
    r"^(?:ERROR:|fatal:|panicked at\b|thread .*? panicked at\b|Traceback\b)", re.I
)
_RECONNECT = re.compile(r"^Reconnecting\.\.\.\s*[123]/5\b", re.I)
_DISCONNECT = re.compile(
    r"^Reconnecting\.\.\.\s*[45]/5\b|stream disconnected before completion"
    r"|stream closed before response\.completed", re.I
)
_DELTA = r"Output(?:TextDelta|ItemDone)\s+without\s+active\s+item"
_CORE_PROTOCOL = re.compile(r"\bcodex_core::[A-Za-z0-9_:]+:\s*" + _DELTA, re.I)
_PROTOCOL = re.compile(r"invalid sse event|unexpected eof while parsing", re.I)
_QUOTA_CODE = re.compile(r"\b(?:401|403|429)\b")
_GATEWAY_CODE = re.compile(r"\b(?:500|502|503|504)\b")
_HTTP_STATUS = re.compile(
    r"^(?:401|403|429|500|502|503|504)\b"
    r"|\b(?:HTTP(?:/[\d.]+)?|status(?: code)?)[:= ]+\d{3}\b", re.I
)
_QUOTA = re.compile(
    r"insufficient_quota|usage_limit|hit your usage limit"
    r"|invalid_api_key|authentication failed|rate limit exceeded", re.I
)
_GATEWAY = re.compile(
    r"connection reset|econnrefused|etimedout|econnorted"
    r"|gateway timeout|upstream connect error|tls handshake|ssl error|dns error|proxy connect",
    re.I,
)
_EXEC_END = re.compile(r"\b(?:succeeded in \d+m?s|exited (-?\d+) in \d+m?s)\b", re.I)
_ASSERTION = re.compile(
    r"\b(?:AssertionError|assertion (?:.*? )?failed|tests? failed|test failure|[1-9]\d* failed)\b"
    r"|^FAIL(?:ED)?\b|断言失败|测试失败", re.I
)


class _LogFilter:
    def __init__(self):
        self.prompt_depth = 0

    def clean(self, raw):
        line = _ANSI.sub("", raw).rstrip()
        if "</doc>" in line.lower():
            self.prompt_depth = 0
            return ""
        if self.prompt_depth and _MODEL_ACTIVITY.match(line):
            self.prompt_depth = 0
        if not line or line.startswith(("+", "-", " ", "\t")):
            return ""
        in_prompt = self.prompt_depth > 0
        for tag in _PROMPT_TAG.finditer(line):
            in_prompt = True
            self.prompt_depth = max(0, self.prompt_depth + (-1 if tag[1] else 1))
        return "" if in_prompt else line


def _is_structured(line):
    timestamp = _TIMESTAMP.match(line)
    return bool(_STRUCTURED.match(line) or (timestamp and _ERROR.match(line[timestamp.end():])))


def _fault(line, *, finished=False):
    body = _TIMESTAMP.sub("", line)
    error = _ERROR.match(body)
    message = body[error.end():] if error else body
    if _RECONNECT.match(message):
        return ""
    if (error or finished) and _DISCONNECT.search(message):
        return "stream_disconnect"
    if (_CORE_PROTOCOL.search(body)
            or ((error or finished) and _PROTOCOL.search(message))
            or (finished and re.search(_DELTA, body, re.I))):
        return "stream_protocol"
    is_error = error and (body != line or body.lower().startswith("error:"))
    fatal = body.lower().startswith("fatal:")
    # Ordinary command output may contain line numbers such as 401 or 502.
    status = finished and _HTTP_STATUS.search(body)
    if ((is_error or status) and _QUOTA_CODE.search(message)
            or (is_error or finished) and _QUOTA.search(message)):
        return "quota_or_auth"
    if ((is_error or fatal or status) and _GATEWAY_CODE.search(message)
            or (is_error or fatal or finished) and _GATEWAY.search(message)):
        return "network_gateway"
    return ""


def _abort(category, reason, cooldown=0.0):
    return WatchdogVerdict(
        aborted=True, return_code=-9, category=category, reason=reason,
        recoverable=cooldown > 0, cooldown_sec=cooldown,
    )


class _StreamState:
    def __init__(self, config):
        self.config = config
        self.log_filter = _LogFilter()
        self.saw_model_activity = False
        self.active_exec_running = False
        self.consecutive_exec_fails = 0
        self.last_error = ""
        self.repeats = 0
        self.protocol_errors = 0

    def consume(self, raw, has_output):
        line = self.log_filter.clean(raw.decode("utf-8", errors="replace"))
        if not line:
            return None
        if _MODEL_ACTIVITY.match(line):
            self.saw_model_activity = True
        if re.match(r"^exec\b", line, re.I):
            self.active_exec_running = True
        end = _EXEC_END.search(line)
        if end:
            self.active_exec_running = False
            if end[1] and end[1].lstrip("-0"):
                self.consecutive_exec_fails += 1
            else:
                self.consecutive_exec_fails = 0
        if re.match(r"^apply[ _]patch\b", line, re.I):
            self.consecutive_exec_fails = 0

        cfg = self.config
        if not cfg.enable_stream_abort:
            return None
        category = _fault(line)
        if category == "stream_protocol":
            self.protocol_errors += 1
            if self.protocol_errors >= cfg.protocol_error_threshold and not has_output:
                return _abort(category, f"协议错误累计 {self.protocol_errors} 次，{line}", 600.0)
            # A protocol warning with output must not trip the generic repeat guard.
            return None
        if category == "stream_disconnect":
            return _abort(category, line, 180.0)
        if category == "quota_or_auth":
            return _abort(category, line, 600.0)
        if category == "network_gateway":
            return _abort(category, line, 120.0)
        if self.consecutive_exec_fails >= cfg.consecutive_exec_fail_threshold:
            return _abort("error_loop", f"连续执行失败 {self.consecutive_exec_fails} 次，{line}")

        body = _TIMESTAMP.sub("", line)
        if (_is_structured(line) or _ERROR.match(body)) and not _RECONNECT.match(_ERROR.sub("", body)):
            signature = re.sub(r"\d+", "#", body.casefold())
            self.repeats = self.repeats + 1 if signature == self.last_error else 1
            self.last_error = signature
            if self.repeats >= cfg.repeat_error_threshold:
                return _abort("error_loop", f"连续重复错误 {self.repeats} 次，{line}")
        else:
            self.last_error = ""
            self.repeats = 0
        return None


def _file_state(path):
    if path is not None:
        try:
            stat = path.stat()
            return stat.st_size, stat.st_mtime_ns
        except OSError:
            pass
    return 0, 0


def run_monitored_subprocess(
    proc, err_file: Path, out_file: Optional[Path], is_cancelled_fn: Callable[[], bool],
    kill_fn: Callable[[Any], None], config: WatchdogConfig,
    child_check_fn: Callable[[int], bool] = has_child_processes,
) -> WatchdogVerdict:
    state = _StreamState(config)
    start_ts = last_activity = time.monotonic()
    initial = offset = max(0, config.initial_err_offset)
    pending = bytearray()
    previous = None

    def stop(verdict):
        kill_fn(proc)
        verdict.protocol_error_count = state.protocol_errors
        return verdict

    while True:
        rc = proc.poll()
        now = time.monotonic()
        if rc is None:
            if is_cancelled_fn():
                return stop(WatchdogVerdict(aborted=True, return_code=-1, category="cancelled"))
            if now - start_ts >= config.total_timeout:
                return stop(WatchdogVerdict(
                    aborted=True, timed_out=True, return_code=-9, category="timeout",
                    reason=f"执行超时（{config.total_timeout:.0f}s）", recoverable=True,
                    cooldown_sec=90.0,
                ))

        files = _file_state(err_file), _file_state(out_file)
        if files != previous:
            last_activity = now
            previous = files
        size, has_output = files[0][0], files[1][0] > 0
        if size - initial > config.max_attempt_log_bytes:
            return stop(_abort("log_bloat", f"本次执行日志超过 {config.max_attempt_log_bytes} 字节"))

        # Read only the observed extent. New writes belong to the next poll.
        search_from = len(pending)
        if size > offset:
            try:
                with err_file.open("rb") as stream:
                    stream.seek(offset)
                    chunk = stream.read(size - offset)
            except OSError:
                chunk = b""
            offset += len(chunk)
            pending.extend(chunk)
        if rc is not None and pending:
            pending.extend(b"\n")
        pos = 0
        while (end := pending.find(b"\n", search_from)) != -1:
            verdict = state.consume(pending[pos:end], has_output)
            if verdict:
                return stop(verdict)
            pos = search_from = end + 1
        del pending[:pos]
        if rc is not None:
            return WatchdogVerdict(return_code=rc, protocol_error_count=state.protocol_errors)

        idle = now - last_activity
        if config.enable_hang_guard and has_output and idle >= config.hang_idle_seconds:
            return stop(WatchdogVerdict(hang_guard_triggered=True))
        limit = config.stream_idle_sec if state.saw_model_activity else config.first_byte_idle_sec
        if (config.enable_idle_stall and not has_output and not state.active_exec_running
                and idle >= limit and not child_check_fn(getattr(proc, "pid", 0) or 0)):
            # The tool can finish and the engine write output during the snapshot.
            if (_file_state(err_file), _file_state(out_file)) != files:
                continue
            return stop(_abort("idle_stall", f"无输出且静默 {idle:.0f}s", 180.0))
        time.sleep(config.poll_interval)


def extract_meaningful_error(attempt_log_text: str, max_tail_lines: int = 15) -> str:
    lines = _ANSI.sub("", attempt_log_text).splitlines()
    log_filter = _LogFilter()
    errors = []
    tail = []
    tail_start = len(lines) - max(0, max_tail_lines)
    for index, raw in enumerate(lines):
        line = log_filter.clean(raw)
        if line and _is_structured(line):
            errors.append(line)
        elif index >= tail_start:
            tail.append(raw)
    return "\n".join(errors + tail).strip()


def classify_finished_attempt(
    verdict: WatchdogVerdict, attempt_log_text: str, out_text: str, has_changes: bool,
) -> WatchdogVerdict:
    if any(token in text for text in (out_text, attempt_log_text)
           for token in ("[BLOCKED_BY_TEST]", "[BLOCKED_BY_ERROR]")):
        return replace(verdict, category="blocked_by_worker", recoverable=False, cooldown_sec=0.0)

    produced = has_changes or bool(out_text.strip())
    if verdict.timed_out:
        return replace(verdict, recoverable=False, cooldown_sec=0.0) if produced else verdict
    if verdict.aborted or verdict.return_code == 0:
        return verdict

    log_filter = _LogFilter()
    assertion_failed = False
    for raw in attempt_log_text.splitlines():
        line = log_filter.clean(raw)
        if not line:
            continue
        if _ASSERTION.search(line):
            assertion_failed = True
            continue
        category = _fault(line, finished=True)
        if category:
            cooldown = 600.0 if category in ("stream_protocol", "quota_or_auth") else 120.0
            return replace(verdict, category=category, reason=line, recoverable=True,
                           cooldown_sec=cooldown)
    retry = not produced and not assertion_failed
    reason = extract_meaningful_error(attempt_log_text) or verdict.reason
    return replace(verdict, category="nonzero_exit", reason=reason, recoverable=retry,
                   cooldown_sec=90.0 if retry else 0.0)


def pick_gemini_fallback_model(
    agy_status: Optional[Dict[str, Any]], min_reserve_pct: float = 3.0,
) -> Optional[str]:
    if not agy_status or not (agy_status.get("installed") or agy_status.get("binary")):
        return None
    if not agy_status.get("logged_in"):
        return None
    gemini = agy_status.get("gemini")
    if isinstance(gemini, dict):
        for key in ("remaining_pct", "five_hour_remaining_pct", "weekly_remaining_pct"):
            remaining = gemini.get(key)
            if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
                continue
            if remaining < min_reserve_pct:
                return None

    models = agy_status.get("models") or []
    if not models:
        return GEMINI_FALLBACK_PRIORITY[0]
    candidates = []
    for entry in models:
        if not isinstance(entry, dict):
            continue
        model = entry.get("id")
        if isinstance(model, str) and model and (
            entry.get("group") == "gemini" or model.startswith("gemini")
        ):
            candidates.append(model)
    for model in GEMINI_FALLBACK_PRIORITY:
        if model in candidates:
            return model
    neon = [model for model in candidates if "neon" in model]
    if neon:
        return next((model for model in neon if "high" in model), neon[0])
    return candidates[0] if candidates else None


def plan_next_failover(
    verdict: WatchdogVerdict, failover_count: int, codex_failover_used: bool,
    agy_failover_used: bool, has_healthy_codex_slot: bool, gemini_fallback_model: Optional[str],
    is_consult: bool = False, is_cancelled: bool = False, has_boundary_violation: bool = False,
    pinned_resume_session: bool = False,
) -> Optional[Dict[str, str]]:
    if (is_cancelled or is_consult or has_boundary_violation or not verdict.recoverable
            or failover_count >= MAX_AUTO_FAILOVERS):
        return None
    if not codex_failover_used and not pinned_resume_session and has_healthy_codex_slot:
        return {
            "engine": "codex", "model": "",
            "reason": f"检测到 {verdict.category}，切换健康备用 Codex 槽位接管",
        }
    if not agy_failover_used and gemini_fallback_model:
        return {
            "engine": "agy", "model": gemini_fallback_model,
            "reason": (f"检测到 {verdict.category} 且无可用健康 Codex 槽位，"
                       f"降级切换至 Agy Gemini ({gemini_fallback_model}) 省额兜底"),
        }
    return None
