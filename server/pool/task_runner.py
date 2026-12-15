"""Task scheduling, execution, and swarm dispatch helpers for the Codex pool."""

from __future__ import annotations

import concurrent.futures
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from .agy_cli import build_agy_env, build_agy_exec_command, discover_agy_binary, parse_agy_json_output
from .exec_watchdog import (
    MAX_AUTO_FAILOVERS,
    WatchdogConfig,
    WatchdogVerdict,
    classify_finished_attempt,
    extract_meaningful_error,
    pick_gemini_fallback_model,
    plan_next_failover,
    run_monitored_subprocess,
)
from .models import (
    AccountSlot,
    ALLOWED_REASONING_EFFORTS,
    EXPLICIT_REASONING_EFFORTS,
    SwarmTaskItem,
    _is_gpt_model_name,
    _resolve_slot_model_for_target,
    _slot_has_usable_quota,
    _slot_known_models,
    _slot_quota_score,
)
from .codex_cli import _kill_process_tree, discover_codex_binary
from advisor_gate import ALLOWED_GATES, assess_advisor_gate
from config import make_error, validate_enum, validate_known_keys
from prompt_compiler import (
    check_state_bloat,
    compile_review_prompt,
    compile_worker_prompt,
    extract_relevant_state_sections,
)
from state_manager import (
    inspect_state_doc,
    pick_workspace_directory,
    scan_and_init_state_doc,
    start_async_folder_pick,
)
from territory_lock import resolve_workspace_directory

_AGY_CONSULT_TIMEOUT_SEC = 180.0
_WINDOWS_SANDBOX_PROBE_CACHE: Dict[Tuple[str, str], bool] = {}
_WINDOWS_VERSION_FAILURE_UNTIL: Dict[Tuple[str, int], float] = {}
_WINDOWS_SANDBOX_PROBE_LOCK = threading.Lock()

_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_TOML_MCP_HEADER_RE = re.compile(r"^\s*\[mcp_servers\.([^\.\]]+)\]\s*$")
_GATEWAY_ERROR_LINE_RE = re.compile(
    r"(?im)^ERROR:\s*(?:Reconnecting\.\.\.|.*(?:\b(?:502|503|504|429)\b|stream disconnected|connection reset|econnrefused|etimedout|gateway timeout|upstream connect error))"
)
_UPSTREAM_FAILURE_RE = re.compile(
    r"^(?:\[?\d{4}-\d\d-\d\d[T ][\d:.+Z-]+\]?\s+)?(?:ERROR\b:?\s*)?"
    r"(?:codex_core::[\w:]+:\s*Output(?:TextDelta|ItemDone) without active item\b"
    r"|(?:HTTP(?:/[\d.]+)?\s+)?(?:401|403|429)\b|insufficient_quota|usage_limit)", re.I,
)
_GATEWAY_ERROR_PREFIX_RE = re.compile(
    r"(?i)^(?:Reconnecting\.\.\.|(?:HTTP(?:/\d(?:\.\d)?)?\s+)?(?:502|503|504|429)\b|"
    r"stream disconnected|connection reset|econnrefused|etimedout|gateway timeout|upstream connect error)"
)
_IRREVERSIBLE_STREAM_ERROR_RE = re.compile(
    r"(?im)^ERROR:\s*(?:Reconnecting\.\.\.\s*[45]/5\b|.*stream disconnected before completion)"
)
_EARLY_RETRY_RE = re.compile(r"(?i)^ERROR:\s*Reconnecting\.\.\.\s*[123]/5\b")
_RESEARCH_SUFFIX = (
    "\n\n根据任务实际需要使用联网检索：涉及上游最新版本、外部 API、官方文档或生僻报错时，优先查阅权威来源并附可核验链接；"
    "纯本地源码分析直接引用文件路径、行号和验证结果，无须为满足引用形式额外联网（严禁修改本地文件）。"
)


class _IrreversibleStreamError(RuntimeError):
    pass


def _resolve_task_timeout(mode: str, complexity: str = "medium", is_consult: bool = False) -> float:
    if mode == "check":
        return 60.0
    if is_consult:
        return _AGY_CONSULT_TIMEOUT_SEC
    if complexity == "low":
        return 420.0
    if complexity == "high":
        return 900.0
    return 660.0


def _resolve_codex_timeout(mode: str, complexity: str = "medium") -> float:
    return _resolve_task_timeout(mode, complexity)


def _task_tmp_env(task_tmp_dir: Path) -> Dict[str, str]:
    task_tmp_dir.mkdir(parents=True, exist_ok=True)
    return dict.fromkeys(("TMP", "TEMP", "TMPDIR", "GOTMPDIR"), str(task_tmp_dir))


def _is_explicit_gateway_failure(
    log_text: str, error_text: str, timed_out: bool, has_output_or_changes: bool,
) -> bool:
    if error_text.strip().lower().startswith(("cancelled", "canceled", "用户取消", "已由用户在控制台手动终止")):
        return False
    if timed_out and not has_output_or_changes:
        return True

    error_lines = error_text.splitlines()
    if len(error_lines) == 1 and _GATEWAY_ERROR_PREFIX_RE.match(error_lines[0]):
        error_lines[0] = "ERROR: " + error_lines[0]
    return any(
        _GATEWAY_ERROR_LINE_RE.match(line) or _UPSTREAM_FAILURE_RE.match(line)
        for line in log_text.splitlines()[-40:] + error_lines
        if not line.startswith(("+", "-", " ", "\t"))
    )


def _format_toml_key_segment(key: str) -> str:
    if _TOML_BARE_KEY_RE.match(key):
        return key
    escaped = key.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _collect_disabled_mcp_overrides(codex_home: str, mode: str = "work", prompt: str = "") -> List[str]:
    """Disable external MCP servers except those requested for research."""
    if not codex_home:
        return []
    cfg_path = Path(codex_home) / "config.toml"
    if not cfg_path.is_file():
        return []
    try:
        raw_text = cfg_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    server_names: List[str] = []
    if tomllib is not None:
        try:
            data = tomllib.loads(raw_text)
            mcp_tbl = data.get("mcp_servers")
            if isinstance(mcp_tbl, dict):
                for name, cfg in mcp_tbl.items():
                    # Only override entries that have a valid transport definition
                    if isinstance(cfg, dict) and (cfg.get("command") or cfg.get("url")):
                        server_names.append(str(name))
        except Exception:
            server_names = []

    if not server_names and tomllib is None:
        seen = set()
        for line in raw_text.splitlines():
            m = _TOML_MCP_HEADER_RE.match(line)
            if m:
                name = m.group(1).strip().strip('"').strip("'")
                if name and name not in seen:
                    seen.add(name)
                    server_names.append(name)

    low_prompt = (prompt or "").lower() if mode == "research" else ""
    academic_search = any(kw in low_prompt for kw in (
        "pubmed", "mesh", "clinicaltrials", "doi", "pmid", "pmcid", "arxiv", "biorxiv",
        "openalex", "semantic scholar", "文献检索", "学术文献", "查论文", "临床试验",
    ))
    overrides: List[str] = []
    for name in server_names:
        low_name = name.lower()
        if mode == "research" and (
            low_name in low_prompt
            or (academic_search and any(k in low_name for k in ("academic", "pubmed", "nature", "scholar", "literature")))
        ):
            continue
        seg = _format_toml_key_segment(name)
        overrides.extend(["-c", f"mcp_servers.{seg}.enabled=false"])
    return overrides


def _file_stat_sig(path: Path) -> Optional[Tuple[int, int]]:
    try:
        st = path.stat()
        return (int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return None


def _kill_and_wait(proc: subprocess.Popen) -> None:
    _kill_process_tree(proc)
    try:
        proc.wait(timeout=3)
    except Exception:
        pass


def _wait_subprocess_with_hang_guard(
    proc: subprocess.Popen,
    out_file: Optional[Path],
    err_file: Path,
    task_item: SwarmTaskItem,
    total_timeout: float = 900.0,
    hang_idle_seconds: float = 18.0,
    poll_interval: float = 0.5,
    enable_stream_abort: bool = True,
    enable_hang_guard: bool = True,
) -> int:
    """Poll `proc` in small increments so Windows grandchild processes holding inherited
    stdout/stderr handles cannot stall a completed worker until the total timeout.
    Once `out_file` (`-o` final message) exists with non-empty content and neither `out_file`
    nor `err_file` grows for `hang_idle_seconds`, kills the process tree and returns 0.
    """
    start_ts = time.monotonic()
    last_activity = start_ts
    watch_stderr = enable_stream_abort or enable_hang_guard
    last_err_sig = _file_stat_sig(err_file) if watch_stderr else None
    last_out_sig = _file_stat_sig(out_file) if enable_hang_guard and out_file is not None else None
    err_offset = 0
    line_buf = b""

    while True:
        rc = proc.poll()
        if rc is not None:
            return int(rc)

        now = time.monotonic()
        if task_item.status == "cancelled":
            _kill_and_wait(proc)
            return -1

        cur_err_sig = _file_stat_sig(err_file) if watch_stderr else None
        if cur_err_sig != last_err_sig:
            last_err_sig = cur_err_sig
            last_activity = now

        if enable_stream_abort and cur_err_sig is not None and cur_err_sig[0] > err_offset:
            try:
                with err_file.open("rb") as log:
                    log.seek(err_offset)
                    chunk = log.read(cur_err_sig[0] - err_offset)
            except OSError:
                chunk = b""  # Retry from the same offset on the next poll.
            if chunk:
                err_offset += len(chunk)
                lines = (line_buf + chunk).split(b"\n")
                # Keep the unfinished line across reads, including split UTF-8 bytes.
                # A final line without a newline must itself match the full signature.
                line_buf = lines[-1]
                for raw_line in lines:
                    if raw_line[:6].lower() != b"error:":
                        continue
                    line = raw_line.rstrip(b"\r").decode("utf-8", errors="replace")
                    if _EARLY_RETRY_RE.match(line):
                        continue
                    if _IRREVERSIBLE_STREAM_ERROR_RE.match(line):
                        _kill_and_wait(proc)
                        raise _IrreversibleStreamError(line)

        cur_out_sig = _file_stat_sig(out_file) if enable_hang_guard and out_file is not None else None
        if cur_out_sig != last_out_sig:
            last_out_sig = cur_out_sig
            last_activity = now

        if (
            enable_hang_guard
            and out_file is not None
            and cur_out_sig is not None
            and cur_out_sig[0] > 0
            and (now - last_activity) >= hang_idle_seconds
        ):
            _kill_and_wait(proc)
            task_item.hang_guard_triggered = True
            return 0

        if (now - start_ts) >= total_timeout:
            _kill_and_wait(proc)
            raise subprocess.TimeoutExpired(cmd=getattr(proc, "args", "codex"), timeout=total_timeout)

        time.sleep(poll_interval)


class TaskRunnerMixin:
    def _degraded_slots(self) -> Dict[str, float]:
        degraded_map = getattr(self, "_slot_degraded_until", None)
        if degraded_map is None:
            degraded_map = self._slot_degraded_until = {}
        return degraded_map

    def _is_slot_temporarily_degraded(self, slot_id: str, now_mono: Optional[float] = None) -> bool:
        # Called while pick_best_slot holds the pool mutex.
        degraded_map = self._degraded_slots()
        now = time.monotonic() if now_mono is None else now_mono
        expiry = degraded_map.get(slot_id)
        if expiry is None:
            return False
        if now < expiry:
            return True
        degraded_map.pop(slot_id, None)
        return False

    def _mark_slot_gateway_degraded(self, slot_id: str, cooldown_sec: float = 60.0) -> None:
        with self._mutex:
            self._degraded_slots()[slot_id] = time.monotonic() + cooldown_sec

    def pick_best_slot(
        self,
        preferred_slot_id: str = "",
        resume_session_id: str = "",
        required_model: str = "",
        reserve_active: bool = False,
    ) -> Tuple[Optional[AccountSlot], str]:
        with self._mutex:
            def _finalize(chosen: Optional[AccountSlot], reason: str) -> Tuple[Optional[AccountSlot], str]:
                if chosen is not None and reserve_active:
                    chosen.active_tasks += 1
                return chosen, reason

            if resume_session_id and resume_session_id in self._session_slot_map:
                pinned_id = self._session_slot_map[resume_session_id]
                if pinned_id in self.slots:
                    return _finalize(self.slots[pinned_id], "按会话 ID 自动路由回原创建槽位")

            if preferred_slot_id and preferred_slot_id != "auto":
                chosen = self.slots.get(preferred_slot_id)
                if not chosen:
                    return _finalize(None, f"指定的账号槽位 '{preferred_slot_id}' 不存在")
                return _finalize(chosen, "使用手动指定槽位")

            reserve = float(self.settings.get("min_reserve_quota_pct", 3.0))
            logged = [s for s in self.slots.values() if s.logged_in]
            if not logged:
                # Fallback to default slot in case user logged in externally without clicking refresh
                for s in self.slots.values():
                    if s.is_default:
                        return _finalize(s, "尚未缓存登录态，尝试使用默认槽位执行")
                return _finalize(next(iter(self.slots.values()), None), "尝试首个槽位")

            req_model = str(required_model or "").strip()
            candidates = logged
            if req_model and req_model != "cli-default":
                matched = [s for s in logged if _resolve_slot_model_for_target(s, req_model) is not None]
                if matched:
                    candidates = matched
                elif all(_slot_known_models(s) for s in logged):
                    return _finalize(None, f"当前已接入账号中未找到支持模型 '{req_model}' 的槽位，请刷新模型或切换其他模型")
                else:
                    req_model = ""

            eligible = [s for s in candidates if _slot_has_usable_quota(s, reserve)]
            pool_to_rank = eligible if eligible else candidates
            now_mono = time.monotonic()

            def _rank(s: AccountSlot) -> Tuple[bool, bool, int, float, int]:
                return (
                    self._is_slot_temporarily_degraded(s.slot_id, now_mono),
                    bool(s.balance_low),
                    int(s.active_tasks),
                    -float(_slot_quota_score(s)),
                    -int(bool(s.is_default)),
                )

            best = min(pool_to_rank, key=_rank)
            if req_model and req_model != "cli-default":
                quota_note = (
                    f"候选 {len(eligible)}/{len(candidates)} 有额度"
                    if eligible
                    else f"候选 {len(candidates)} 槽位额度偏紧，择优兜底"
                )
                reason = f"按 GPT 模型 '{req_model}' 自动路由至「{best.display_name}」（{quota_note}，并发 {best.active_tasks}）"
            else:
                reason = f"负载均衡选槽（额度分 {round(_slot_quota_score(best), 1)}，当前并发 {best.active_tasks}）"
            return _finalize(best, reason)

    # ---------------- Task & Swarm Execution ----------------

    def _resolve_reasoning_effort(self, mode: str, complexity: str = "medium", effort_override: str = "") -> str:
        """Resolve effective Codex reasoning effort independently for work vs review; supports 'auto'."""
        ov = str(effort_override or "").strip().lower()
        if ov in EXPLICIT_REASONING_EFFORTS:
            return ov
        if mode == "check":
            return "low"
        if ov == "auto":
            configured = "auto"
        else:
            fallback = str(self.settings.get("reasoning_effort", "auto") or "auto").strip().lower()
            key = "review_reasoning_effort" if mode == "review" else "work_reasoning_effort"
            configured = str(self.settings.get(key) or fallback or "auto").strip().lower()
        comp = (complexity or "medium").strip().lower()
        if configured == "auto":
            if mode in ("review", "resume"):
                return "high"
            if mode == "research":
                return "medium" if comp == "high" else "low"
            if comp == "high":
                return "high"
            if comp == "low":
                return "low"
            return "medium"
        if configured in EXPLICIT_REASONING_EFFORTS:
            return configured
        return "medium"

    def _record_recent_workspace(self, ws_dir: str) -> List[str]:
        """Normalize and record recent directories while the caller holds self._mutex."""
        recent: List[str] = []
        seen = set()
        for entry in [ws_dir] + list(self.settings.get("recent_workspaces") or []):
            if not entry:
                continue
            normalized = str(Path(entry).expanduser().resolve())
            key = os.path.normcase(normalized)
            if key in seen:
                continue
            seen.add(key)
            recent.append(normalized)
            if len(recent) >= 10:
                break
        self.settings["recent_workspaces"] = recent
        return recent

    def manage_project_state_doc(
        self,
        action: str,
        workspace_dir: str = "",
        state_doc_path: str = "",
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        err = validate_enum(action, {"inspect", "scan_init", "pick_folder", "pick_folder_async", "dismiss_new_ws", "clear", "remove_recent"}, "action")
        if err:
            return err

        with self._mutex:
            rel = (state_doc_path or "").strip() or str(self.settings.get("state_doc_path") or "docs/STATE.md")
            raw_ws = (workspace_dir or "").strip() or str(self.settings.get("active_workspace_dir") or "")

        if action == "dismiss_new_ws":
            with self._mutex:
                self.newly_opened_workspaces = []
            return {"ok": True, "message": "已忽略新工作区提示"}

        if action == "pick_folder_async":
            initial_dir = (workspace_dir or "").strip() or str(self.settings.get("active_workspace_dir") or "")
            return start_async_folder_pick(initial_dir=initial_dir)

        if action == "clear":
            with self._mutex:
                self.settings["active_workspace_dir"] = ""
                self._save_state()
            res = inspect_state_doc("", rel)
            res["message"] = "已解除当前项目目录绑定"
            return res

        if action == "remove_recent":
            raw_target = (workspace_dir or "").strip()
            if not raw_target:
                return {"ok": False, "error": "请提供要移除的项目目录路径"}
            target = os.path.normcase(str(Path(raw_target).expanduser().resolve()))
            with self._mutex:
                self.settings["recent_workspaces"] = [
                    entry for entry in self.settings.get("recent_workspaces") or []
                    if os.path.normcase(str(Path(entry).expanduser().resolve())) != target
                ]
                self._save_state()
                return {
                    "ok": True,
                    "recent_workspaces": list(self.settings.get("recent_workspaces") or []),
                    "message": "已从最近项目列表移除",
                }

        if action == "pick_folder":
            pick_res = pick_workspace_directory(initial_dir=raw_ws)
            if not pick_res.get("ok") or not pick_res.get("selected"):
                return pick_res
            chosen = str(pick_res.get("workspace_dir") or "").strip()
            with self._mutex:
                self.settings["active_workspace_dir"] = chosen
                self._record_recent_workspace(chosen)
                self.settings["state_doc_path"] = rel
                chosen_key = str(Path(chosen).expanduser().resolve()).casefold()
                self.newly_opened_workspaces = [
                    entry for entry in self.newly_opened_workspaces
                    if str(Path(entry).expanduser().resolve()).casefold() != chosen_key
                ]
                self._save_state()
            info = inspect_state_doc(chosen, rel)
            info["selected"] = True
            info["cancelled"] = False
            info["message"] = f"已选择项目目录并抓取账本：{info.get('status_label', '')}"
            return info

        explicit_workspace = bool((workspace_dir or "").strip())
        if explicit_workspace:
            ws_path = Path(raw_ws).expanduser().resolve()
            if not ws_path.is_dir():
                return inspect_state_doc(raw_ws, rel)

        if raw_ws:
            ws_path = Path(raw_ws).expanduser().resolve()
            if ws_path.is_dir():
                raw_ws = str(ws_path)
                with self._mutex:
                    self.settings["active_workspace_dir"] = raw_ws
                    self._record_recent_workspace(raw_ws)
                    self.settings["state_doc_path"] = rel
                    self.newly_opened_workspaces = [
                        entry for entry in self.newly_opened_workspaces
                        if str(Path(entry).expanduser().resolve()).casefold() != raw_ws.casefold()
                    ]
                    self._save_state()

        if action == "scan_init":
            return scan_and_init_state_doc(raw_ws, rel, overwrite=overwrite)
        return inspect_state_doc(raw_ws, rel)

    def _check_state_doc_gate(self, workspace_dir: str, state_doc_path: str) -> Optional[str]:
        if not bool(self.settings.get("require_state_doc", True)):
            return None
        info = inspect_state_doc(workspace_dir, state_doc_path)
        if info.get("is_valid"):
            return None
        status_lbl = info.get("status_label") or "缺失"
        return (
            f"【账本硬护栏拦截】目标项目尚未建立有效的状态主文档 `{state_doc_path}`（当前状态：{status_lbl}）。"
            "请先将项目代码通读扫描一遍并生成/补全 `docs/STATE.md` 后再派工"
            "（可在控制台『账本与监控』点击「扫描代码生成账本」，或在『调度策略』临时关闭「开工前强制校验 STATE.md」）。"
        )

    def _probe_windows_codex_workspace_write(self, codex_bin: str) -> bool:
        if platform.system() != "Windows":
            return True
        override = getattr(self, "_windows_sandbox_probe_override", None)
        if override is not None:
            return bool(override)
        # A script wrapper can leave a child holding the captured pipes after timeout.
        if not codex_bin.lower().endswith(".exe"):
            return False

        options = dict(stdin=subprocess.DEVNULL, capture_output=True, timeout=10, text=True,
                       encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        sig = _file_stat_sig(Path(codex_bin))
        version_key = (codex_bin, sig[1] if sig else -1)
        with _WINDOWS_SANDBOX_PROBE_LOCK:
            if time.monotonic() < _WINDOWS_VERSION_FAILURE_UNTIL.get(version_key, 0.0):
                return False
            _WINDOWS_VERSION_FAILURE_UNTIL.pop(version_key, None)
            try:
                version = subprocess.run([codex_bin, "--version"], **options)
                ver = (version.stdout or version.stderr or "").strip() if version.returncode == 0 else ""
            except (OSError, subprocess.SubprocessError):
                ver = ""
            if not ver:
                _WINDOWS_VERSION_FAILURE_UNTIL[version_key] = time.monotonic() + 30.0
                return False
            key = (codex_bin, ver)
            if key in _WINDOWS_SANDBOX_PROBE_CACHE:
                return _WINDOWS_SANDBOX_PROBE_CACHE[key]
            supported = False
            try:
                with tempfile.TemporaryDirectory(prefix="codex_sbx_probe_") as tmp:
                    ws = Path(tmp) / "ws"
                    ws.mkdir()
                    # Keep the writable temp roots inside ws, away from the outside canary.
                    env = {**os.environ, **_task_tmp_env(ws)}
                    cmd = [
                        codex_bin, "sandbox", "-c", 'sandbox_mode="workspace-write"',
                        "-c", 'windows.sandbox="unelevated"', "--", sys.executable, "-c",
                    ]
                    inside = ws / "inside.txt"
                    outside = ws.parent / "outside.txt"
                    write = f"from pathlib import Path\nPath({str(inside)!r}).write_text('ok')"
                    inner = subprocess.run(cmd + [write], cwd=ws, env=env, **options)
                    # A CLI failure alone does not establish that the sandbox denied the write.
                    check_denied = (
                        "from pathlib import Path\ntry:\n"
                        f"    Path({str(outside)!r}).write_text('ok')\n"
                        "except PermissionError:\n    print('outside-denied')"
                    )
                    outer = subprocess.run(cmd + [check_denied], cwd=ws, env=env, **options)
                    supported = (
                        inner.returncode == 0 and inside.is_file()
                        and outer.returncode == 0 and "outside-denied" in outer.stdout
                        and not outside.exists()
                    )
            except (OSError, subprocess.SubprocessError):
                supported = False
            _WINDOWS_SANDBOX_PROBE_CACHE[key] = supported
            return supported

    def _uses_windows_sandbox_bypass(self, codex_bin: str, mode: str) -> bool:
        return (
            platform.system() == "Windows" and mode in ("work", "resume")
            and not self._probe_windows_codex_workspace_write(codex_bin)
        )

    def _review_context(self, workspace_dir: str) -> Dict[str, List[str]]:
        with self._mutex:
            recent = sorted(
                (t for t in self.tasks.values() if t.mode in ("work", "resume")
                 and os.path.normcase(t.workspace_dir) == os.path.normcase(workspace_dir)),
                key=lambda t: t.created_at, reverse=True,
            )
            return {
                "sandbox_bypassed_tasks": [f"{t.task_id} ({t.title})" for t in recent if t.sandbox_bypassed][:10],
                "sibling_touched_files": sorted({path for t in recent for path in t.sibling_touched}),
            }

    def _wait_single_future(
        self, task_id: str, future, route_reason: str, extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        wait_cap = float(getattr(self, "_sync_wait_cap_sec", 110.0))
        timed_out = False
        try:
            future.result(timeout=wait_cap)
        except concurrent.futures.TimeoutError:
            timed_out = True
        with self._mutex:
            done_item = asdict(self.tasks[task_id])
        result = {"ok": done_item["status"] == "completed", "route_reason": route_reason,
                  "task": done_item, **(extra or {})}
        if timed_out:
            result.update({
                "ok": True, "still_running": True, "async": True, "task_id": task_id,
                "model": done_item["model"], "reasoning_effort": done_item["reasoning_effort"],
                "running_task_ids": [task_id], "status": done_item.get("status", "running"),
            })
        if done_item.get("sandbox_bypassed"):
            result["sandbox_bypassed"] = True
        return result

    def start_task(
        self,
        title: str,
        prompt: str,
        workspace_dir: str,
        mode: str = "work",
        owned_paths: Optional[List[str]] = None,
        state_doc_path: str = "docs/STATE.md",
        acceptance_criteria: str = "",
        preferred_slot_id: str = "auto",
        resume_session_id: str = "",
        complexity: str = "medium",
        changed_files: Optional[List[str]] = None,
        wait: bool = False,
        shared_baseline: Optional[Tuple[bool, Dict[str, Optional[str]], Dict[str, Optional[str]]]] = None,
        model_override: str = "",
        gate: str = "",
        override: bool = False,
        reasoning_effort_override: str = "",
    ) -> Dict[str, Any]:
        err = validate_enum(mode, {"work", "review", "research", "resume", "check", "consult"}, "mode")
        if err:
            return err
        err_c = validate_enum(complexity, {"low", "medium", "high"}, "complexity")
        if err_c:
            return err_c
        if reasoning_effort_override:
            err = validate_enum(str(reasoning_effort_override).strip().lower(), ALLOWED_REASONING_EFFORTS, "reasoning_effort")
            if err:
                return err
        clean_model_override = str(model_override or "").strip()
        if clean_model_override.startswith("agy::"):
            clean_model_override = clean_model_override.removeprefix("agy::").strip()
            if not clean_model_override:
                return make_error("INVALID_ARGUMENT", "agy:: 后必须提供模型 ID")
            preferred_slot_id = "agy"
        if mode in ("check", "consult") and isinstance(workspace_dir, str) and not workspace_dir.strip():
            ws_dir = ""
        else:
            workspace = resolve_workspace_directory(workspace_dir)
            if workspace is None:
                return make_error("INVALID_ARGUMENT", f"workspace_dir 无效或目录不存在: '{workspace_dir}'")
            ws_dir = str(workspace)
        if mode == "resume" and not (resume_session_id or "").strip():
            return make_error("INVALID_ARGUMENT", "resume 模式必须提供 resume_session_id")
        if owned_paths is not None and (not isinstance(owned_paths, list) or not all(isinstance(p, str) for p in owned_paths)):
            return make_error("INVALID_ARGUMENT", "owned_paths 必须为字符串数组")
        owned_list = list(owned_paths or [])
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        requires_lock = mode in ("work", "resume")

        if mode == "consult":
            return self._start_consult_task(
                task_id=task_id,
                title=title,
                prompt=prompt,
                ws_dir=ws_dir,
                state_doc_path=state_doc_path,
                preferred_slot_id=preferred_slot_id,
                complexity=complexity,
                wait=wait,
                model_override=clean_model_override,
                reasoning_effort_override=reasoning_effort_override,
                gate=gate,
                override=override,
            )

        # Hard gate: require valid STATE.md before dispatching code-writing work tasks
        if mode == "work":
            gate_err = self._check_state_doc_gate(ws_dir, state_doc_path)
            if gate_err:
                return {"ok": False, "error": gate_err, "state_doc_missing": True}

        split_warnings = self._collect_split_warnings(ws_dir, owned_list, complexity, mode)

        def _with_warnings(res: Dict[str, Any]) -> Dict[str, Any]:
            if mode == "review":
                bypassed = self._review_context(ws_dir)["sandbox_bypassed_tasks"]
                if bypassed:
                    res.update(sandbox_bypassed=True, sandbox_bypassed_tasks=bypassed)
            if split_warnings and (res.get("ok") or "task" in res or "task_id" in res):
                res = dict(res)
                res["split_warnings"] = list(split_warnings)
            return res

        role = "review" if mode == "review" else "work"
        use_model_pool = clean_model_override not in ("", "cli-default")
        if (preferred_slot_id == "agy"
                or (mode in ("resume", "research") and bool(resume_session_id)
                    and self._session_slot_map.get(resume_session_id) == "agy")
                or (preferred_slot_id in ("", "auto")
                    and not use_model_pool
                    and (mode == "review" or not bool(self.settings.get("use_cli_default_model", True)))
                    and str(self.settings.get(f"{role}_slot_id") or "").strip() == "agy")):
            chosen_model = clean_model_override or str(self.settings.get(f"{role}_model") or "").strip()
            return _with_warnings(self._start_agy_task(
                task_id, title, prompt, ws_dir, mode, chosen_model, owned_list, state_doc_path,
                acceptance_criteria, resume_session_id, complexity, changed_files, wait, shared_baseline,
                reasoning_effort_override=reasoning_effort_override,
            ))

        # Check optional Codex toggle first, OR Gemini native reviewer selected for review mode!
        codex_enabled = bool(self.settings.get("codex_enabled", True))
        review_via_gemini = (
            mode == "review"
            and not use_model_pool
            and (not preferred_slot_id or preferred_slot_id == "auto")
            and str(self.settings.get("review_slot_id") or "").strip() == "antigravity"
        )
        if (not codex_enabled) or review_via_gemini:
            if requires_lock:
                ok, msg, lock_rec = self.locks.acquire_lock(
                    task_id=task_id,
                    worker_name=f"native:{title}",
                    engine="native",
                    workspace_dir=ws_dir,
                    owned_paths=owned_list,
                    state_doc_path=state_doc_path,
                    shared_baseline=shared_baseline,
                )
                if not ok:
                    return {"ok": False, "codex_enabled": codex_enabled, "error": msg}

            if requires_lock:
                compiled = compile_worker_prompt(
                    raw_task=prompt,
                    owned_paths=owned_list,
                    workspace_dir=ws_dir,
                    state_doc_path=state_doc_path,
                    acceptance_criteria=acceptance_criteria,
                    inject_guardrails=bool(self.settings.get("inject_guardrails", True)),
                    allow_nested_subagents=bool(self.settings.get("allow_nested_subagents", False)),
                )
            elif mode == "check":
                compiled = "只回复这一句: GPT 已接通"
            else:
                compiled = compile_review_prompt(
                    ws_dir, prompt, state_doc_path, changed_files=changed_files,
                    **(self._review_context(ws_dir) if mode == "review" else {}),
                )
            native_model_slug = "inherit"
            if review_via_gemini:
                rm = str(self.settings.get("review_model") or "gemini-inherit")
                if rm == "gemini-pro":
                    native_model_slug = "pro"
                elif rm == "gemini-flash":
                    native_model_slug = "flash"
                elif rm == "gemini-flash-lite":
                    native_model_slug = "flash_lite"
                else:
                    native_model_slug = "inherit"
            native_summary = "Codex 外部调用开关当前为【关闭】，已生成原生子代理派工单。"
            recommended_subagent = "native-worker" if requires_lock else "iqc-auditor"
            native_next_step = (
                f"外部 Codex 蜂群已关闭（纯原生模式）。请直接委派内置子代理 "
                f"`{recommended_subagent}` 执行上述 `compiled_subagent_prompt`。"
            )
            if requires_lock:
                release_call = f"manage_territory_lock(action='verify_release', task_id='{task_id}')"
                native_summary += f"已完成文件领地锁定。完工后请调用 `{release_call}` 审计越界情况。"
                native_next_step += f"子代理返回后调用 `{release_call}` 完成领地越界核查与锁释放。"

            item = SwarmTaskItem(
                task_id=task_id,
                title=title,
                mode=mode,
                engine="native",
                slot_id="antigravity-native",
                slot_label="Gemini 原生 (Antigravity IQC)" if review_via_gemini else "Antigravity 原生子代理",
                model=f"gemini ({native_model_slug})" if review_via_gemini else "inherit (Native)",
                service_tier="native",
                reasoning_effort="-",
                workspace_dir=ws_dir,
                owned_paths=owned_list,
                state_doc_path=state_doc_path,
                status="native_delegated",
                created_at=time.time(),
                started_at=time.time(),
                summary=(
                    f"全局终审模型已设为 Gemini 原生 ({native_model_slug})，已生成只读增量 IQC 巡检工单，请由总指挥直接委派内置只读 `iqc-auditor` 子代理执行审查。"
                    if review_via_gemini
                    else native_summary
                ),
            )
            with self._mutex:
                self.tasks[task_id] = item
                self._save_state()

            return _with_warnings({
                "ok": True,
                "codex_enabled": codex_enabled,
                "execution_route": "antigravity_native_iqc" if review_via_gemini else "antigravity_native_subagent",
                "task_id": task_id,
                "owned_paths_locked": owned_list,
                "recommended_subagent": recommended_subagent,
                "recommended_model": native_model_slug,
                "compiled_subagent_prompt": compiled,
                "next_step_instruction": (
                    f"当前全局终审模型配置为 Gemini 原生（{native_model_slug}）。请直接委派内置只读子代理 `iqc-auditor`（Model='{native_model_slug}'）执行上述 `compiled_subagent_prompt` 输出【挡上线】与【建议】审查报告。"
                    if review_via_gemini
                    else native_next_step
                ),
            })

        # Codex Enabled Mode
        codex_bin = discover_codex_binary()
        if not codex_bin:
            return {
                "ok": False,
                "codex_enabled": True,
                "error": (
                    "当前开启了 Codex 外部蜂群，但本机未找到 codex 可执行文件。"
                    "请安装 ChatGPT 桌面版 / `npm i -g @openai/codex`，或在控制台将『Codex 外部蜂群引擎』切换为关闭以改用纯 Antigravity 原生子代理。"
                ),
            }

        # Apply pinned slot or model-based auto-pool routing when caller left slot as 'auto'
        use_default_m = bool(self.settings.get("use_cli_default_model", True))
        effective_preferred_slot = preferred_slot_id
        required_model_for_pool = ""
        if (not effective_preferred_slot or effective_preferred_slot == "auto") and not resume_session_id:
            if use_model_pool:
                required_model_for_pool = clean_model_override
            elif not use_default_m:
                pinned_sid = (
                    str(self.settings.get("review_slot_id") or "").strip()
                    if mode == "review"
                    else str(self.settings.get("work_slot_id") or "").strip()
                )
                configured_role_model = (
                    str(self.settings.get("review_model") or "").strip()
                    if mode == "review"
                    else str(self.settings.get("work_model") or "").strip()
                )
                if pinned_sid and pinned_sid != "auto" and pinned_sid in self.slots:
                    effective_preferred_slot = pinned_sid
                elif configured_role_model and configured_role_model != "cli-default":
                    required_model_for_pool = configured_role_model

        slot, route_reason = self.pick_best_slot(
            effective_preferred_slot,
            resume_session_id,
            required_model=required_model_for_pool,
            reserve_active=True,
        )
        if not slot:
            return {"ok": False, "error": route_reason}

        submitted = False
        lock_acquired = False
        registered = False
        try:
            if slot.auth_mode in ("openai_api", "custom_api") and hasattr(self, "maybe_refresh_slot_balance_async"):
                try:
                    self.maybe_refresh_slot_balance_async(slot.slot_id, ttl_sec=60.0)
                except Exception:
                    pass

            # Acquire file territory lock for write modes
            if requires_lock:
                ok, msg, _ = self.locks.acquire_lock(
                    task_id=task_id,
                    worker_name=f"gpt:{slot.display_name}:{title}",
                    engine="codex",
                    workspace_dir=ws_dir,
                    owned_paths=owned_list,
                    state_doc_path=state_doc_path,
                    shared_baseline=shared_baseline,
                )
                if not ok:
                    return {"ok": False, "error": msg}
                lock_acquired = True

            if clean_model_override == "cli-default":
                chosen_model = "cli-default"
            elif clean_model_override:
                chosen_model = _resolve_slot_model_for_target(slot, clean_model_override) or clean_model_override
            elif slot.api_model and slot.api_model != "cli-default" and use_default_m:
                chosen_model = slot.api_model
            elif use_default_m:
                chosen_model = "cli-default"
            else:
                chosen_model = (
                    str(self.settings.get("review_model", "gpt-6.2-sol"))
                    if mode == "review"
                    else str(self.settings.get("work_model", "gpt-6.2-astra"))
                )
                mapped_model = _resolve_slot_model_for_target(slot, chosen_model)
                if mapped_model:
                    chosen_model = mapped_model
            tier = str(self.settings.get("service_tier", "fast"))
            effort = self._resolve_reasoning_effort(
                mode=mode, complexity=complexity, effort_override=reasoning_effort_override,
            )

            sandbox_bypassed = self._uses_windows_sandbox_bypass(codex_bin, mode)
            task_item = SwarmTaskItem(
                task_id=task_id,
                title=title,
                mode=mode,
                engine="codex",
                sandbox_bypassed=sandbox_bypassed,
                slot_id=slot.slot_id,
                slot_label=f"{slot.display_name} ({slot.email or slot.slot_id})",
                model=chosen_model,
                service_tier=tier,
                reasoning_effort=effort,
                workspace_dir=ws_dir,
                owned_paths=owned_list,
                state_doc_path=state_doc_path,
                status="running",
                created_at=time.time(),
                started_at=time.time(),
                session_id=resume_session_id,
                log_path=str(self.logs_root / f"{task_id}.log"),
            )
            # An explicit override can equal slot.api_model. Keep its origin local to this run.
            task_item._use_slot_default_model = use_default_m and not clean_model_override

            with self._mutex:
                self.tasks[task_id] = task_item
                registered = True
                self._save_state()
                fut = self._executor.submit(
                    self._run_codex_subprocess,
                    codex_bin,
                    slot,
                    task_item,
                    prompt,
                    acceptance_criteria,
                    resume_session_id,
                    changed_files,
                    complexity=complexity,
                )
                submitted = True
        finally:
            if not submitted:
                try:
                    if lock_acquired:
                        self.locks.force_release(task_id)
                finally:
                    with self._mutex:
                        slot.active_tasks = max(0, slot.active_tasks - 1)
                        if registered:
                            self.tasks.pop(task_id, None)
                            self._save_state()

        if wait:
            return _with_warnings(self._wait_single_future(task_id, fut, route_reason))

        return _with_warnings({
            "ok": True,
            "async": True,
            **({"sandbox_bypassed": True} if sandbox_bypassed else {}),
            "task_id": task_id,
            "slot_id": slot.slot_id,
            "slot_label": task_item.slot_label,
            "model": task_item.model,
            "reasoning_effort": task_item.reasoning_effort,
            "route_reason": route_reason,
            "status": "running",
        })

    @staticmethod
    def _collect_split_warnings(ws_dir: str, owned_paths: List[str], complexity: str, mode: str) -> List[str]:
        if mode != "work" or not owned_paths:
            return []
        warnings: List[str] = []
        count = len(owned_paths)
        if count > 4:
            warnings.append(
                f"单蜂 owned_paths 文件数偏多（{count} 项 > 4），建议核查是否可先落盘共享契约再按 1～3 文件并行拆单。"
            )
        dir_paths: List[str] = []
        ws_path = Path(ws_dir) if ws_dir else None
        for raw_p in owned_paths:
            p_str = str(raw_p or "").strip()
            if not p_str:
                continue
            is_dir_entry = p_str.endswith(("/", "\\"))
            if not is_dir_entry and ws_path is not None:
                try:
                    is_dir_entry = (ws_path / p_str).is_dir()
                except OSError:
                    is_dir_entry = False
            if is_dir_entry:
                dir_paths.append(p_str)
        if dir_paths:
            warnings.append(
                f"检测到目录级宽泛领地（{', '.join(dir_paths)}），请注意控制单蜂实际读写文件范围。"
            )
        if count >= 4 and complexity in ("low", "medium"):
            warnings.append(
                f"4+ 文件任务（{count} 项）配 complexity='{complexity}' 存在 420s/660s 超时风险，建议拆小单或使用 complexity='high'。"
            )
        return warnings

    def _start_consult_task(
        self,
        task_id: str,
        title: str,
        prompt: str,
        ws_dir: str,
        state_doc_path: str,
        preferred_slot_id: str,
        complexity: str,
        wait: bool,
        model_override: str,
        gate: str,
        override: bool,
        reasoning_effort_override: str = "",
    ) -> Dict[str, Any]:
        err_gate = validate_enum(gate, ALLOWED_GATES, "gate")
        if err_gate:
            return err_gate
        if not isinstance(override, bool):
            return make_error("INVALID_ARGUMENT", "override 必须为布尔值")
        if not isinstance(prompt, str) or not prompt.strip():
            return make_error("INVALID_ARGUMENT", "prompt 必须为非空字符串")

        clean_title = title.strip() if isinstance(title, str) else ""
        with self._mutex:
            must_consult_projects = list(self.settings.get("must_consult_projects") or [])
            auto_advisor_enabled = bool(self.settings.get("auto_advisor_enabled", True))
            max_calls = self.settings.get("advisor_max_calls_per_5h", 3)
            configured_model = str(self.settings.get("advisor_model") or "")
            configured_slot = str(self.settings.get("advisor_slot_id") or "")
            service_tier = str(self.settings.get("service_tier", "fast"))

        routing = self.tribody.evaluate_routing(None, None, None, must_consult_projects, ws_dir, max_calls=max_calls)
        effective_override = bool(override) or bool(routing.get("must_consult"))

        assessment: Optional[Dict[str, Any]] = None
        effective_gate = gate
        if gate == "auto_judge":
            assessment = assess_advisor_gate(clean_title or prompt, prompt)
            if not assessment.get("needed") and not effective_override:
                return {
                    "ok": True,
                    "skipped": True,
                    "skip_reason": "auto_judge_not_needed",
                    "assessment": assessment,
                    "message": str(assessment.get("reason") or "智能自判：常规任务无需消耗顾问配额，继续推进。"),
                }
            if assessment.get("needed") and assessment.get("resolved_gate") in ALLOWED_GATES:
                effective_gate = str(assessment["resolved_gate"])

        if not effective_override and not auto_advisor_enabled:
            return {
                "ok": True,
                "skipped": True,
                "skip_reason": "auto_advisor_disabled",
                "message": "自动顾问开关当前已关闭，已跳过顾问请示，由总指挥继续常规执行。",
            }

        chosen_model = ((model_override or "").strip() or configured_model.strip()).strip()
        pref_slot = (preferred_slot_id or "").strip()
        chosen_slot = ("" if pref_slot in ("", "auto") else pref_slot) or configured_slot.strip()
        if not chosen_model:
            return {
                "ok": True,
                "skipped": True,
                "skip_reason": "advisor_model_not_selected",
                "message": "尚未在控制台选定顾问模型，已跳过自动顾问请示（请在『调度策略』选择 Agy Claude 等顾问模型）。",
            }

        use_agy = chosen_slot in ("", "agy")
        slot: Optional[AccountSlot] = None
        codex_bin: Optional[str] = None
        if use_agy:
            if not discover_agy_binary():
                return {
                    "ok": True,
                    "skipped": True,
                    "skip_reason": "agy_not_installed",
                    "message": "本机未检测到 agy CLI，已跳过自动顾问请示。",
                }
        else:
            with self._mutex:
                slot = self.slots.get(chosen_slot)
            if slot is None:
                return make_error("INVALID_ARGUMENT", f"顾问槽位不存在: {chosen_slot}")
            codex_bin = discover_codex_binary()
            if not codex_bin:
                return {
                    "ok": True,
                    "skipped": True,
                    "skip_reason": "codex_not_installed",
                    "message": "本机未检测到 codex CLI，已跳过自动顾问请示。",
                }

        claude_pct: Optional[float] = None
        if use_agy:
            claude = self.get_agy_status(force=False, refresh_if_stale=False).get("claude") or {}
            percentages = (claude.get("weekly_remaining_pct"), claude.get("five_hour_remaining_pct"))
            claude_pct = min((pct for pct in percentages if pct is not None), default=None)

        gate_res = self.tribody.reserve_gate(
            event_id="",
            gate=effective_gate,
            reason=clean_title[:120] or prompt.strip()[:120],
            override=effective_override,
            advisor_pct=claude_pct,
            project=ws_dir,
            max_calls=max_calls,
        )
        if not gate_res.get("ok"):
            return {
                "ok": True,
                "skipped": True,
                "skip_reason": gate_res.get("error_code") or "GATE_BLOCKED",
                "budget": gate_res.get("budget"),
                "message": f"自动顾问触发防烧保护（{gate_res.get('error')}），已跳过顾问请示，由总指挥继续常规推进。",
            }

        reserved_event_id = str((gate_res.get("record") or {}).get("event_id") or "")
        if "## 关口类型" in prompt or "# 稀缺顾问关口简报" in prompt:
            brief = prompt
        else:
            brief = self.tribody.compile_advisor_brief(
                gate=effective_gate,
                user_goal=clean_title or "关键关口顾问把关",
                verified_facts=prompt,
                option_a="见上述上下文",
                option_b="请提出更优替代方案",
            )

        task_title = clean_title or f"顾问关口·{effective_gate}"
        extra = {
            "skipped": False,
            "gate": gate_res,
            "override": effective_override,
            "advisor_model": chosen_model,
        }

        if use_agy:
            res = dict(
                self._start_agy_task(
                    task_id=task_id,
                    title=task_title,
                    prompt=brief,
                    ws_dir=ws_dir,
                    mode="research",
                    chosen_model=chosen_model,
                    owned_list=[],
                    state_doc_path=state_doc_path,
                    acceptance_criteria="",
                    resume_session_id="",
                    complexity=complexity,
                    changed_files=None,
                    wait=wait,
                    shared_baseline=None,
                    raw_prompt_passthrough=True,
                    timeout_override=_AGY_CONSULT_TIMEOUT_SEC,
                    reasoning_effort_override=reasoning_effort_override,
                )
            )
            # A failed synchronous run has a task snapshot but no top-level task_id.
            if not res.get("ok") and not res.get("task_id") and not res.get("task"):
                self.tribody.release_gate_reservation(reserved_event_id)
            res.update(extra)
            return res

        assert slot is not None and codex_bin is not None
        if slot.auth_mode in ("openai_api", "custom_api") and hasattr(self, "maybe_refresh_slot_balance_async"):
            try:
                self.maybe_refresh_slot_balance_async(slot.slot_id, ttl_sec=60.0)
            except Exception:
                pass

        now = time.time()
        task_item = SwarmTaskItem(
            task_id=task_id,
            title=task_title,
            mode="research",
            engine="codex",
            slot_id=slot.slot_id,
            slot_label=f"{slot.display_name} ({slot.email or slot.slot_id})",
            model=chosen_model,
            service_tier=service_tier,
            reasoning_effort=self._resolve_reasoning_effort(
                mode="research", complexity=complexity, effort_override=reasoning_effort_override,
            ),
            workspace_dir=ws_dir,
            owned_paths=[],
            state_doc_path=state_doc_path,
            status="running",
            created_at=now,
            started_at=now,
            session_id="",
            log_path=str(self.logs_root / f"{task_id}.log"),
        )
        with self._mutex:
            slot.active_tasks += 1
            self.tasks[task_id] = task_item
            try:
                self._save_state()
                fut = self._executor.submit(
                    self._run_codex_subprocess,
                    codex_bin,
                    slot,
                    task_item,
                    brief,
                    "",
                    "",
                    None,
                    raw_prompt_passthrough=True,
                    complexity=complexity,
                )
            except Exception as exc:
                slot.active_tasks = max(0, slot.active_tasks - 1)
                task_item.status = "failed"
                task_item.error = str(exc)
                task_item.finished_at = time.time()
                self.tribody.release_gate_reservation(reserved_event_id)
                self._save_state()
                return {"ok": False, "error": task_item.error, **extra}

        route_reason = f"使用顾问槽位 {slot.display_name} ({slot.slot_id})"
        if wait:
            return self._wait_single_future(task_id, fut, route_reason, extra)
        return {
            "ok": True,
            "async": True,
            "task_id": task_id,
            "slot_id": slot.slot_id,
            "slot_label": task_item.slot_label,
            "model": task_item.model,
            "reasoning_effort": task_item.reasoning_effort,
            "route_reason": route_reason,
            "status": "running",
            **extra,
        }

    def _start_agy_task(
        self, task_id: str, title: str, prompt: str, ws_dir: str, mode: str, chosen_model: str,
        owned_list: List[str], state_doc_path: str, acceptance_criteria: str, resume_session_id: str,
        complexity: str, changed_files: Optional[List[str]], wait: bool,
        shared_baseline: Optional[Tuple[bool, Dict[str, Optional[str]], Dict[str, Optional[str]]]],
        raw_prompt_passthrough: bool = False,
        timeout_override: Optional[float] = None,
        reasoning_effort_override: str = "",
    ) -> Dict[str, Any]:
        agy_bin = discover_agy_binary()
        if not agy_bin:
            return {"ok": False, "error": "未检测到官方 agy CLI，请先安装 Google Antigravity CLI。"}

        now = time.time()
        task_item = SwarmTaskItem(
            task_id=task_id, title=title, mode=mode, engine="agy", slot_id="agy",
            slot_label=f"Antigravity CLI ({chosen_model or '默认'})", model=chosen_model or "cli-default",
            service_tier="agy", reasoning_effort=self._resolve_reasoning_effort(mode, complexity, reasoning_effort_override),
            workspace_dir=ws_dir, owned_paths=owned_list, state_doc_path=state_doc_path,
            status="running", created_at=now, started_at=now, session_id=resume_session_id,
            log_path=str(self.logs_root / f"{task_id}.log"),
        )
        if mode in ("work", "resume"):
            ok, msg, _ = self.locks.acquire_lock(
                task_id=task_id, worker_name=f"agy:{chosen_model}:{title}", engine="agy",
                workspace_dir=ws_dir, owned_paths=owned_list, state_doc_path=state_doc_path,
                shared_baseline=shared_baseline,
            )
            if not ok:
                return {"ok": False, "error": msg}

        with self._mutex:
            self.tasks[task_id] = task_item
            try:
                self._save_state()
                future = self._executor.submit(
                    self._run_agy_subprocess, agy_bin, task_item, prompt, acceptance_criteria,
                    resume_session_id, changed_files, raw_prompt_passthrough=raw_prompt_passthrough,
                    complexity=complexity, timeout_override=timeout_override,
                )
            except Exception as exc:
                if mode in ("work", "resume"):
                    self.locks.force_release(task_id)
                task_item.status = "failed"
                task_item.error = str(exc)
                task_item.finished_at = time.time()
                self._save_state()
                return {"ok": False, "error": task_item.error}
        route_reason = "使用官方 Antigravity CLI 通道"
        if wait:
            return self._wait_single_future(task_id, future, route_reason)
        return {
            "ok": True, "async": True, "task_id": task_id, "slot_id": "agy",
            "model": task_item.model, "reasoning_effort": task_item.reasoning_effort,
            "slot_label": task_item.slot_label, "route_reason": route_reason, "status": "running",
        }

    def _audit_write_task(
        self, task_item: SwarmTaskItem, proc: Optional[subprocess.Popen],
    ) -> Dict[str, Any]:
        if proc is not None and proc.poll() is None:
            _kill_and_wait(proc)
        audit = self.locks.audit_and_release(task_item.task_id)
        # The worker and cancellation timer can race. Only the lock owner has an audit.
        if audit.get("found"):
            with self._mutex:
                task_item.changed_files = list(audit.get("changed_files", []))
                task_item.boundary_violations = list(audit.get("boundary_violations", []))
                task_item.sibling_touched = list(audit.get("sibling_touched", []))
        return audit

    def _run_agy_subprocess(
        self, agy_bin: str, task_item: SwarmTaskItem, raw_prompt: str, acceptance_criteria: str,
        resume_session_id: str, changed_files: Optional[List[str]],
        raw_prompt_passthrough: bool = False,
        complexity: str = "medium", timeout_override: Optional[float] = None,
        append_stderr: bool = False,
    ) -> None:
        task_id = task_item.task_id
        mode = task_item.mode
        proc = None
        task_tmp_dir = self.logs_root / "_tmp" / task_id
        stdout_path = self.logs_root / f"{task_id}.stdout.json"
        stderr_path = Path(task_item.log_path)
        work_cwd = task_item.workspace_dir
        status, error = "completed", ""
        try:
            override_timeout = getattr(self, "_agy_timeout_sec", None)
            if override_timeout is None:
                override_timeout = timeout_override
            timeout_val = (
                float(override_timeout) if override_timeout is not None
                else _resolve_task_timeout(mode, complexity)
            )
            with ExitStack() as cleanup:
                if raw_prompt_passthrough:
                    final_prompt = raw_prompt
                    if not work_cwd:
                        work_cwd = cleanup.enter_context(tempfile.TemporaryDirectory(prefix="agy_advisor_"))
                elif mode == "check":
                    final_prompt = "只回复这一句: GPT 已接通"
                    if not work_cwd:
                        work_cwd = cleanup.enter_context(tempfile.TemporaryDirectory(prefix="agy_check_"))
                elif mode == "review":
                    final_prompt = compile_review_prompt(
                        work_cwd, raw_prompt, task_item.state_doc_path, changed_files=changed_files,
                        **self._review_context(work_cwd),
                    )
                elif mode == "research":
                    final_prompt = raw_prompt.strip() + _RESEARCH_SUFFIX
                else:
                    final_prompt = compile_worker_prompt(
                        raw_task=raw_prompt, owned_paths=task_item.owned_paths, workspace_dir=work_cwd,
                        state_doc_path=task_item.state_doc_path, acceptance_criteria=acceptance_criteria,
                        inject_guardrails=bool(self.settings.get("inject_guardrails", True)),
                        allow_nested_subagents=bool(self.settings.get("allow_nested_subagents", False)),
                    )
                cmd, prompt_file_path = build_agy_exec_command(
                    agy_bin, task_item.model, final_prompt, mode=mode, resume_session_id=resume_session_id,
                    effort=task_item.reasoning_effort, prompt_file_dir=self.logs_root, task_id=task_id,
                )
                if prompt_file_path is not None:
                    cleanup.callback(prompt_file_path.unlink, missing_ok=True)
                flags = 0
                if os.name == "nt":
                    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                env = {**build_agy_env(), **_task_tmp_env(task_tmp_dir)}
                stderr_offset = stderr_path.stat().st_size if append_stderr and stderr_path.exists() else 0
                with stdout_path.open("wb") as stdout, stderr_path.open("ab" if append_stderr else "wb") as stderr:
                    with self._mutex:
                        if task_item.status == "cancelled":
                            return
                        proc = subprocess.Popen(
                            cmd, cwd=work_cwd, env=env, creationflags=flags,
                            stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                        )
                        self._running_procs[task_id] = proc
                    try:
                        rc = _wait_subprocess_with_hang_guard(
                            proc=proc, out_file=None, err_file=stderr_path, task_item=task_item,
                            total_timeout=timeout_val, enable_stream_abort=False, enable_hang_guard=False,
                        )
                    except subprocess.TimeoutExpired:
                        raise TimeoutError(f"官方 agy CLI 执行超时（{int(timeout_val)} 秒）")

                stdout_text = stdout_path.read_text(encoding="utf-8", errors="replace")
                with stderr_path.open("rb") as stderr:
                    stderr.seek(stderr_offset)
                    stderr_text = stderr.read().decode("utf-8", errors="replace")
                parsed = parse_agy_json_output(stdout_text)
                if parsed is None:
                    parsed = parse_agy_json_output(stdout_text + "\n" + stderr_text)
                payload = parsed or {}
                sid = str(payload.get("conversation_id") or "").strip()
                if sid:
                    with self._mutex:
                        task_item.session_id = sid
                        self._session_slot_map[sid] = "agy"
                usage = payload.get("usage") or {}
                task_item.in_tokens = int(usage.get("input_tokens") or 0)
                task_item.out_tokens = int(usage.get("output_tokens") or 0)
                task_item.summary = str(payload.get("response") or stdout_text.strip() or stderr_text.strip())
                if "please sign in" in stdout_text.lower() or "please sign in" in stderr_text.lower():
                    status, error = "failed", "官方 agy CLI 尚未登录，请先在终端运行 `agy` 完成登录。"
                elif rc:
                    diagnostic = stderr_text.strip() or task_item.summary
                    status, error = "failed", f"官方 agy CLI 退出码 {rc}：\n{diagnostic}"
                elif str(payload.get("status") or "").upper() in ("ERROR", "FAILED"):
                    status = "failed"
                    error = str(payload.get("error") or payload.get("response") or "agy 返回错误状态")
        except Exception as exc:
            status, error = "failed", str(exc)
        finally:
            try:
                if mode in ("work", "resume"):
                    audit = self._audit_write_task(task_item, proc)
                    if task_item.boundary_violations:
                        status = "boundary_violation"
                        error = f"检测到越界修改领地外文件：{', '.join(task_item.boundary_violations)}"
                    elif audit.get("audit_degraded"):
                        status = "boundary_violation"
                        error = audit.get("audit_warning") or "领地审计降级，无法确认全仓领地安全"
                else:
                    self.locks.force_release(task_id)
            except Exception as exc:
                status, error = "failed", f"领地审计或解锁失败：{exc}"
                self.locks.force_release(task_id)
            finally:
                shutil.rmtree(task_tmp_dir, ignore_errors=True)
                with self._mutex:
                    self._running_procs.pop(task_id, None)
                    if task_item.status != "cancelled":
                        task_item.status, task_item.error = status, error
                    task_item.finished_at = time.time()
                    self._save_state()

    def consult_advisor(
        self, gate: str, user_goal: str, verified_facts: str = "", option_a: str = "",
        option_b: str = "", override: bool = False, execute: bool = False, model_id: str = "",
        workspace_dir: str = "", event_id: str = "",
    ) -> Dict[str, Any]:
        if not isinstance(user_goal, str) or not user_goal.strip():
            return make_error("INVALID_ARGUMENT", "请填写需要顾问把关的目标问题")
        err = validate_enum(gate, ALLOWED_GATES, "gate")
        if err:
            return err
        if execute:
            chosen_model = (model_id or str(self.settings.get("advisor_model") or "")).strip()
            if not chosen_model:
                return make_error("INVALID_ARGUMENT", "请先在策略页或请示面板选定要使用的顾问模型（例如 Agy Claude）")
            if not discover_agy_binary():
                return {"ok": False, "error": "未检测到官方 agy CLI，请先安装 Google Antigravity CLI。"}
        ws = workspace_dir.strip() or str(self.settings.get("active_workspace_dir") or "").strip()
        if execute and ws:
            workspace = resolve_workspace_directory(ws)
            if workspace is None:
                return make_error("INVALID_ARGUMENT", f"workspace_dir 无效或目录不存在: '{ws}'")
            ws = str(workspace)
        claude = self.get_agy_status(force=False, refresh_if_stale=False).get("claude") or {}
        percentages = (claude.get("weekly_remaining_pct"), claude.get("five_hour_remaining_pct"))
        claude_pct = min((pct for pct in percentages if pct is not None), default=None)
        assessment: Optional[Dict[str, Any]] = None
        effective_gate = gate
        if gate == "auto_judge":
            assessment = assess_advisor_gate(user_goal, verified_facts, option_a, option_b)
            if not assessment.get("needed") and not override:
                return {
                    "ok": True,
                    "executed": False,
                    "skipped": True,
                    "skip_reason": "auto_judge_not_needed",
                    "assessment": assessment,
                    "message": str(assessment.get("reason") or "智能自判：常规任务无需消耗顾问配额（勾选强制直请可覆盖）。"),
                }
            if assessment.get("needed") and assessment.get("resolved_gate") in ALLOWED_GATES:
                effective_gate = str(assessment["resolved_gate"])
        gate_res = self.tribody.reserve_gate(
            event_id=event_id, gate=effective_gate, reason=user_goal[:120], override=bool(override),
            advisor_pct=claude_pct, project=ws,
            max_calls=self.settings.get("advisor_max_calls_per_5h", 3),
        )
        if not gate_res.get("ok"):
            return gate_res
        brief = self.tribody.compile_advisor_brief(effective_gate, user_goal, verified_facts, option_a, option_b)
        if not execute:
            return {"ok": True, "executed": False, "brief": brief, "gate": gate_res,
                    "resolved_gate": effective_gate, "assessment": assessment,
                    "message": (f"{assessment['reason']} 已预留关口并生成简报" if assessment else "已预留顾问关口并生成极简简报")}
        res = self._start_agy_task(
            task_id=f"task-{uuid.uuid4().hex[:8]}", title=f"顾问关口·{effective_gate}", prompt=brief,
            ws_dir=ws, mode="research", chosen_model=chosen_model, owned_list=[],
            state_doc_path="docs/STATE.md", acceptance_criteria="", resume_session_id="",
            complexity="medium", changed_files=None, wait=False, shared_baseline=None,
            raw_prompt_passthrough=True, timeout_override=_AGY_CONSULT_TIMEOUT_SEC,
        )
        if not res.get("ok") and not res.get("task_id") and not res.get("task"):
            self.tribody.release_gate_reservation(str((gate_res.get("record") or {}).get("event_id") or ""))
        ok_msg = (f"{assessment['reason']} 已派发顾问把关" if assessment else "已向顾问模型派发关口简报")
        return {"ok": res.get("ok", False), "executed": True, "brief": brief, "gate": gate_res,
                "resolved_gate": effective_gate, "assessment": assessment,
                "task": res, "message": ok_msg if res.get("ok") else res.get("error", "派发失败")}

    def _run_codex_subprocess(
        self,
        codex_bin: str,
        slot: AccountSlot,
        task_item: SwarmTaskItem,
        raw_prompt: str,
        acceptance_criteria: str,
        resume_session_id: str,
        review_changed_files: Optional[List[str]] = None,
        raw_prompt_passthrough: bool = False,
        complexity: str = "medium",
    ) -> None:
        temp_work_cwd: Optional[str] = None
        task_tmp_dir = self.logs_root / "_tmp" / task_item.task_id
        proc = None
        lock_handled = False
        current_slot = slot
        current_slot_released = False

        try:
            out_file = self.logs_root / f"{task_item.task_id}.out.md"
            err_file = Path(task_item.log_path)
            if raw_prompt_passthrough:
                final_prompt = raw_prompt
                sandbox_mode = "read-only"
                if task_item.workspace_dir:
                    work_cwd = task_item.workspace_dir
                else:
                    temp_work_cwd = tempfile.mkdtemp(prefix="codex_consult_")
                    work_cwd = temp_work_cwd
            elif task_item.mode == "check":
                final_prompt = "只回复这一句: GPT 已接通"
                sandbox_mode = "read-only"
                temp_work_cwd = tempfile.mkdtemp(prefix="codex_check_")
                work_cwd = temp_work_cwd
            elif task_item.mode == "review":
                final_prompt = compile_review_prompt(
                    task_item.workspace_dir,
                    raw_prompt,
                    task_item.state_doc_path,
                    changed_files=review_changed_files,
                    **self._review_context(task_item.workspace_dir),
                )
                sandbox_mode = "read-only"
                work_cwd = task_item.workspace_dir
            elif task_item.mode == "research":
                final_prompt = raw_prompt.strip() + _RESEARCH_SUFFIX
                sandbox_mode = "read-only"
                work_cwd = task_item.workspace_dir
            elif task_item.mode in ("work", "resume"):
                final_prompt = compile_worker_prompt(
                    raw_task=raw_prompt,
                    owned_paths=task_item.owned_paths,
                    workspace_dir=task_item.workspace_dir,
                    state_doc_path=task_item.state_doc_path,
                    acceptance_criteria=acceptance_criteria,
                    inject_guardrails=bool(self.settings.get("inject_guardrails", True)),
                    allow_nested_subagents=bool(self.settings.get("allow_nested_subagents", False)),
                )
                sandbox_mode = "workspace-write"
                work_cwd = task_item.workspace_dir
            else:
                raise ValueError(f"Unsupported task mode: {task_item.mode}")

            is_resume = task_item.mode in ("resume", "research") and bool(resume_session_id)
            override_timeout = getattr(self, "_codex_timeout_sec", None)
            timeout_val = (
                float(override_timeout) if override_timeout is not None
                else _resolve_task_timeout(task_item.mode, complexity, is_consult=raw_prompt_passthrough)
            )
            use_slot_default = getattr(
                task_item, "_use_slot_default_model",
                self.settings.get("use_cli_default_model", True) and task_item.model in ("cli-default", slot.api_model),
            )
            target_model = "" if use_slot_default else task_item.model.removeprefix("auto::")
            if not _is_gpt_model_name(target_model):
                target_model = ""
            tried_codex_slots = set()
            codex_failover_used = agy_failover_used = False
            peek_audit = {}
            while True:
                cmd: List[str] = [codex_bin, "exec"]
                if is_resume:
                    cmd.extend(["resume", resume_session_id])

                if task_item.model and task_item.model != "cli-default":
                    cmd.extend(["-m", task_item.model])

                cmd.extend(["-c", f'model_reasoning_effort="{task_item.reasoning_effort}"'])
                cmd.extend(_collect_disabled_mcp_overrides(current_slot.codex_home, mode=task_item.mode, prompt=raw_prompt))
                if current_slot.auth_mode != "custom_api":
                    if task_item.service_tier in ("fast", "priority"):
                        cmd.extend(["-c", 'service_tier="fast"'])
                    elif task_item.service_tier == "ultrafast":
                        cmd.extend(["-c", 'service_tier="ultrafast"'])

                if sandbox_mode == "workspace-write" and task_item.sandbox_bypassed:
                    cmd.append("--dangerously-bypass-approvals-and-sandbox")
                else:
                    cmd.extend(["-c", 'approval_policy="never"'])
                    if platform.system() == "Windows":
                        cmd.extend(["-c", 'windows.sandbox="unelevated"'])
                    if is_resume or (sandbox_mode == "workspace-write" and platform.system() == "Windows"):
                        cmd.extend(["-c", f'sandbox_mode="{sandbox_mode}"'])
                    else:
                        cmd.extend(["-s", sandbox_mode])
                cmd.append("--skip-git-repo-check")
                if not is_resume:
                    cmd.extend(["-C", work_cwd])
                cmd.extend(["-o", str(out_file), "-"])

                popen_kwargs: Dict[str, Any] = {
                    "cwd": work_cwd if is_resume else None,
                    "env": {**self._slot_env(current_slot), "PYTHONUTF8": "1", **_task_tmp_env(task_tmp_dir)},
                    "stdin": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                }
                if platform.system() == "Windows":
                    popen_kwargs["creationflags"] = (
                        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    )

                with err_file.open("a" if tried_codex_slots else "w", encoding="utf-8") as ef:
                    attempt_err_offset = err_file.stat().st_size if err_file.exists() else 0
                    config = WatchdogConfig(
                        total_timeout=timeout_val, initial_err_offset=attempt_err_offset,
                        hang_idle_seconds=float(getattr(self, "_codex_hang_idle_sec", 18.0)),
                        first_byte_idle_sec=float(getattr(self, "_codex_first_byte_idle_sec", WatchdogConfig.first_byte_idle_sec)),
                        stream_idle_sec=float(getattr(self, "_codex_stream_idle_sec", WatchdogConfig.stream_idle_sec)),
                        protocol_error_threshold=int(getattr(
                            self, "_codex_protocol_error_threshold", WatchdogConfig.protocol_error_threshold,
                        )),
                        poll_interval=float(getattr(self, "_codex_poll_interval_sec", WatchdogConfig.poll_interval)),
                    )
                    tried_codex_slots.add(current_slot.slot_id)
                    with self._mutex:
                        if task_item.status == "cancelled":
                            return
                        proc = subprocess.Popen(cmd, stdout=ef, **popen_kwargs)
                        self._running_procs[task_item.task_id] = proc
                    if proc.stdin is not None:
                        try:
                            with proc.stdin:
                                proc.stdin.write(final_prompt)
                        except BrokenPipeError:
                            pass  # A fast exit can close stdin before the prompt is flushed.
                    verdict: WatchdogVerdict = run_monitored_subprocess(
                        proc, err_file, out_file, lambda: task_item.status == "cancelled",
                        _kill_and_wait, config,
                    )

                if verdict.hang_guard_triggered:
                    task_item.hang_guard_triggered = True
                if verdict.aborted and verdict.category != "cancelled":
                    task_item.watchdog_triggered = True
                with err_file.open("rb") as log:
                    log.seek(attempt_err_offset)
                    attempt_log_text = log.read().decode("utf-8", errors="replace")
                out_text = out_file.read_text(encoding="utf-8", errors="replace").strip() if out_file.exists() else ""
                failed = verdict.aborted or verdict.timed_out or verdict.return_code != 0
                m_sid = re.search(r"session id:\s*([A-Za-z0-9_-]+)", attempt_log_text, re.IGNORECASE)
                m_tok = re.search(r"tokens used[:\s]+(\d[\d,]*)", attempt_log_text, re.IGNORECASE)
                est_in = est_out = 0
                if m_tok:
                    total_parsed = int(m_tok.group(1).replace(",", ""))
                    est_in = int(total_parsed * 0.85)
                    est_out = total_parsed - est_in
                elif not failed or out_text:
                    est_in = max(120, len(final_prompt) // 3)
                    est_out = max(60, len(out_text) // 3)
                with self._mutex:
                    if m_sid:
                        task_item.session_id = m_sid.group(1)
                        self._session_slot_map[task_item.session_id] = current_slot.slot_id
                    task_item.in_tokens, task_item.out_tokens = est_in, est_out
                    current_slot.session_in_tokens += est_in
                    current_slot.session_out_tokens += est_out
                    current_slot.today_tokens += est_in + est_out
                    current_slot.week_tokens += est_in + est_out
                    current_slot.lifetime_tokens += est_in + est_out

                if task_item.status == "cancelled" or verdict.category == "cancelled":
                    return
                if not failed:
                    break

                cur_changed = []
                if task_item.mode in ("work", "resume"):
                    peek_audit = self.locks.audit_and_release(task_item.task_id, keep_lock=True)
                    if peek_audit.get("boundary_violations") or peek_audit.get("audit_degraded"):
                        break  # Go straight to the final audit, retaining any violation seen here.
                    cur_changed = list(peek_audit.get("changed_files") or [])

                # The CLI can echo the entire prompt, including the guardrails' BLOCKED markers.
                if "[BLOCKED_BY_" in final_prompt:
                    attempt_log_text = attempt_log_text.replace("\r\n", "\n").replace(
                        final_prompt.replace("\r\n", "\n"), "", 1,
                    )
                verdict = classify_finished_attempt(verdict, attempt_log_text, out_text, has_changes=bool(cur_changed))
                if verdict.cooldown_sec > 0 or _is_explicit_gateway_failure(
                    attempt_log_text, verdict.reason, verdict.timed_out, bool(out_text or cur_changed),
                ):
                    self._mark_slot_gateway_degraded(current_slot.slot_id, max(60.0, verdict.cooldown_sec))

                if (cur_changed or out_text or not getattr(self, "_enable_auto_failover", True)
                        or not verdict.recoverable or raw_prompt_passthrough or task_item.status == "cancelled"
                        or task_item.failover_count >= MAX_AUTO_FAILOVERS or peek_audit.get("found") is False):
                    break

                reserve = float(self.settings.get("min_reserve_quota_pct", 3.0))
                alt_slot = None
                if not codex_failover_used and not is_resume:
                    with self._mutex:
                        candidates = (
                            s for s in self.slots.values()
                            if s.slot_id not in tried_codex_slots and s.logged_in
                            and not self._is_slot_temporarily_degraded(s.slot_id)
                            and _slot_has_usable_quota(s, reserve)
                            and (not target_model or _resolve_slot_model_for_target(s, target_model))
                        )
                        alt_slot = min(candidates, default=None, key=lambda s: (
                            bool(s.balance_low), s.active_tasks, -_slot_quota_score(s), -int(s.is_default),
                        ))

                agy_bin = gemini_model = None
                if alt_slot is None and not agy_failover_used:
                    agy_bin = discover_agy_binary()
                    if agy_bin:
                        agy_st = self.get_agy_status(force=False)
                        if agy_st.get("installed") and float(agy_st.get("updated_at") or 0) <= 0:
                            agy_st = self.get_agy_status(force=True)
                        gemini_model = pick_gemini_fallback_model(agy_st, min_reserve_pct=reserve)

                with self._mutex:
                    next_plan = plan_next_failover(
                        verdict=verdict, failover_count=task_item.failover_count,
                        codex_failover_used=codex_failover_used, agy_failover_used=agy_failover_used,
                        has_healthy_codex_slot=alt_slot is not None, gemini_fallback_model=gemini_model,
                        is_consult=raw_prompt_passthrough, is_cancelled=task_item.status == "cancelled",
                        has_boundary_violation=False, pinned_resume_session=bool(is_resume),
                    )
                    if not next_plan:
                        break
                    if next_plan["engine"] == "codex" and alt_slot is not None:
                        history = f"{current_slot.slot_id}:{verdict.category}->codex:{alt_slot.slot_id}"
                        current_slot.active_tasks = max(0, current_slot.active_tasks - 1)
                        alt_slot.active_tasks += 1
                        current_slot = alt_slot
                        codex_failover_used = True
                        task_item.slot_id = alt_slot.slot_id
                        task_item.slot_label = f"{alt_slot.display_name} ({alt_slot.email or alt_slot.slot_id})"
                        task_item.model = (
                            alt_slot.api_model or "cli-default" if use_slot_default
                            else _resolve_slot_model_for_target(alt_slot, target_model) or "cli-default"
                        )
                    elif next_plan["engine"] == "agy" and agy_bin:
                        history = f"{current_slot.slot_id}:{verdict.category}->agy:{next_plan['model']}"
                        current_slot.active_tasks = max(0, current_slot.active_tasks - 1)
                        current_slot_released = True
                        agy_failover_used = True
                        task_item.engine = task_item.slot_id = "agy"
                        task_item.model = next_plan["model"]
                        task_item.slot_label = f"Antigravity CLI ({task_item.model})"
                    else:
                        break
                    task_item.failover_count += 1
                    task_item.watchdog_triggered = True
                    task_item.failover_history.append(history)
                    task_item.session_id = ""
                    task_item.in_tokens = task_item.out_tokens = 0

                out_file.unlink(missing_ok=True)
                with err_file.open("a", encoding="utf-8") as log:
                    log.write(f"\ncodex\n[SWARM-WATCHDOG] {history} {next_plan['reason']}\n")
                if agy_failover_used:
                    if temp_work_cwd:
                        shutil.rmtree(temp_work_cwd, ignore_errors=True)
                        temp_work_cwd = None
                    lock_handled = True
                    self._run_agy_subprocess(
                        agy_bin, task_item, raw_prompt, acceptance_criteria, "", review_changed_files,
                        raw_prompt_passthrough=raw_prompt_passthrough, complexity=complexity, append_stderr=True,
                    )
                    return

            # Audit territory lock on write tasks
            audit_degraded = False
            audit_warning = ""
            lock_handled = True
            if task_item.mode in ("work", "resume"):
                try:
                    audit = self._audit_write_task(task_item, proc)
                    if peek_audit.get("boundary_violations") and not task_item.boundary_violations:
                        task_item.boundary_violations = list(peek_audit["boundary_violations"])
                    audit_degraded = bool(audit.get("audit_degraded") or peek_audit.get("audit_degraded"))
                    audit_warning = str(audit.get("audit_warning") or peek_audit.get("audit_warning") or "")
                except Exception as audit_exc:
                    audit_degraded = True
                    audit_warning = f"领地审计异常：{audit_exc}"
                    try:
                        self.locks.force_release(task_item.task_id)
                    except Exception as release_exc:
                        audit_warning += f"，强制解锁失败：{release_exc}"
            else:
                self.locks.force_release(task_item.task_id)

            if task_item.status == "cancelled":
                pass
            elif task_item.boundary_violations:
                task_item.status = "boundary_violation"
                task_item.error = f"检测到越界修改领地外文件：{', '.join(task_item.boundary_violations)}"
                task_item.summary = out_text
            elif audit_degraded:
                task_item.status = "boundary_violation"
                task_item.error = audit_warning or "领地审计降级，无法确认全仓领地安全，请人工执行 git status 核查"
                task_item.summary = out_text
            elif failed:
                task_item.status = "failed"
                task_item.summary = out_text
                diagnostic = extract_meaningful_error(attempt_log_text)
                if verdict.timed_out:
                    task_item.error = (
                        f"Codex 执行超时（{timeout_val:.0f}s），已终止进程树并完成审计"
                        f"（session_id={task_item.session_id or '无'}, changed_files={len(task_item.changed_files)}）：\n{diagnostic}"
                    )
                elif verdict.aborted:
                    task_item.error = verdict.reason if verdict.category == "stream_disconnect" else (
                        f"[SWARM-WATCHDOG:{verdict.category}] {verdict.reason}\n{diagnostic}"
                    )
                else:
                    task_item.error = f"Codex 退出码 {verdict.return_code}：\n{diagnostic}"
            else:
                task_item.status = "completed"
                task_item.summary = out_text or "（任务已完成，无额外文本输出）"

        except Exception as exc:
            if task_item.status != "cancelled":
                task_item.status = "failed"
                task_item.error = str(exc)
        finally:
            if not lock_handled and task_item.mode in ("work", "resume"):
                try:
                    self._audit_write_task(task_item, proc)
                except Exception:
                    try:
                        self.locks.force_release(task_item.task_id)
                    except Exception as release_exc:
                        task_item.error += f"，强制解锁失败：{release_exc}"
            if not (current_slot_released and lock_handled):
                shutil.rmtree(task_tmp_dir, ignore_errors=True)
                if temp_work_cwd:
                    shutil.rmtree(temp_work_cwd, ignore_errors=True)
                task_item.finished_at = time.time()
                with self._mutex:
                    self._running_procs.pop(task_item.task_id, None)
                    if not current_slot_released:
                        current_slot.active_tasks = max(0, current_slot.active_tasks - 1)
                    self._save_state()

    def dispatch_parallel_swarm(
        self,
        tasks: List[Dict[str, Any]],
        workspace_dir: str,
        state_doc_path: str = "docs/STATE.md",
        wait: bool = False,
    ) -> Dict[str, Any]:
        """Dispatch multiple non-overlapping worker tasks concurrently (optional concurrency cap when > 0)."""
        if not isinstance(tasks, list) or not tasks:
            return make_error("INVALID_ARGUMENT", "tasks 必须为非空任务数组")
        allowed_task_keys = {
            "title", "prompt", "mode", "owned_paths", "acceptance_criteria",
            "slot_id", "model", "reasoning_effort", "complexity", "resume_session_id", "gate", "override",
        }
        for idx, spec in enumerate(tasks):
            err = validate_known_keys(spec, allowed_task_keys, f"tasks[{idx}]")
            if err:
                return err
            owned = spec.get("owned_paths")
            if owned is not None and (not isinstance(owned, list) or not all(isinstance(p, str) for p in owned)):
                return make_error("INVALID_ARGUMENT", f"tasks[{idx}].owned_paths 必须为字符串数组")
            if "override" in spec and not isinstance(spec["override"], bool):
                return make_error("INVALID_ARGUMENT", f"tasks[{idx}].override 必须为布尔值")

        if (
            isinstance(workspace_dir, str)
            and not workspace_dir.strip()
            and all(spec.get("mode") in ("check", "consult") for spec in tasks)
        ):
            ws_dir = ""
        else:
            workspace = resolve_workspace_directory(workspace_dir)
            if workspace is None:
                return make_error("INVALID_ARGUMENT", f"workspace_dir 无效或目录不存在: '{workspace_dir}'")
            ws_dir = str(workspace)

        raw_cap = int(self.settings.get("max_parallel_workers", 0) or 0)
        if raw_cap > 0 and len(tasks) > raw_cap:
            return {
                "ok": False,
                "error": (
                    f"单次派单数量 ({len(tasks)}) 超过当前设定的并发上限 ({raw_cap})。"
                    "请在控制台将『单次并发上限』改为『不限制』或更高数值，或分批派发。"
                ),
            }

        # Pre-check STATE.md gate once before spawning any parallel workers
        has_write_tasks = any(str(spec.get("mode") or "work") in ("work", "resume") for spec in tasks)
        if any(str(spec.get("mode") or "work") == "work" for spec in tasks):
            gate_err = self._check_state_doc_gate(ws_dir, state_doc_path)
            if gate_err:
                return {"ok": False, "error": gate_err, "state_doc_missing": True}

        # Capture a single shared workspace baseline once for the entire parallel batch
        # to eliminate redundant disk/git scans and cross-worker race conditions.
        batch_baseline = None
        if has_write_tasks:
            ok_snap, snap_err, batch_baseline = self.locks.capture_workspace_baseline(
                workspace_dir=ws_dir,
                state_doc_path=state_doc_path,
            )
            if not ok_snap:
                return {"ok": False, "error": snap_err}

        results = []
        started_ids: List[str] = []

        for idx, spec in enumerate(tasks, start=1):
            res = self.start_task(
                title=str(spec.get("title") or f"工蜂任务-{idx}"),
                prompt=str(spec.get("prompt") or ""),
                workspace_dir=ws_dir,
                mode=str(spec.get("mode") or "work"),
                owned_paths=list(spec.get("owned_paths") or []),
                state_doc_path=state_doc_path,
                acceptance_criteria=str(spec.get("acceptance_criteria") or ""),
                preferred_slot_id=str(spec.get("slot_id") or "auto"),
                resume_session_id=str(spec.get("resume_session_id") or ""),
                complexity=str(spec.get("complexity") or "medium"),
                wait=False,
                shared_baseline=batch_baseline,
                model_override=str(spec.get("model") or "").strip(),
                reasoning_effort_override=str(spec.get("reasoning_effort") or "").strip(),
                gate=spec.get("gate", "") if "gate" in spec else "",
                override=spec.get("override", False) if "override" in spec else False,
            )
            results.append(res)
            if res.get("ok") and res.get("async") and res.get("task_id"):
                started_ids.append(str(res["task_id"]))

        wait_script = (Path(__file__).resolve().parent.parent / "wait_tasks.py").resolve()
        wait_cmd = (
            f'python "{wait_script}" --state-file "{self.state_file}" --task-ids ' + " ".join(started_ids)
            if started_ids
            else ""
        )
        wait_any_cmd = (
            f'python "{wait_script}" --state-file "{self.state_file}" --any --task-ids ' + " ".join(started_ids)
            if started_ids
            else ""
        )
        dispatch_metadata: Dict[str, Any] = {
            "wait_command": wait_cmd,
            "wait_any_command": wait_any_cmd,
        }
        if any(res.get("sandbox_bypassed") for res in results):
            dispatch_metadata["sandbox_bypassed"] = True
        batch_split_warnings: List[str] = []
        for idx, res in enumerate(results, start=1):
            title_tag = str(tasks[idx - 1].get("title") or f"任务#{idx}").strip()
            for warn in res.get("split_warnings") or []:
                batch_split_warnings.append(f"[{title_tag}] {warn}")
        if batch_split_warnings:
            dispatch_metadata["split_warnings"] = batch_split_warnings
        if ws_dir:
            _, active_chars = extract_relevant_state_sections(ws_dir, state_doc_path)
            bloat_warn = check_state_bloat(active_chars)
            if bloat_warn:
                dispatch_metadata["ledger_bloat_warning"] = bloat_warn

        if wait and started_ids:
            # Cap synchronous wait well below Antigravity's 180s MCP tool-call timeout
            deadline = time.time() + 110.0
            while time.time() < deadline:
                with self._mutex:
                    still_running = [
                        tid for tid in started_ids if self.tasks.get(tid) and self.tasks[tid].status == "running"
                    ]
                if not still_running:
                    break
                time.sleep(0.4)

            final_tasks = []
            still_active = []
            with self._mutex:
                for tid in started_ids:
                    if tid in self.tasks:
                        td = asdict(self.tasks[tid])
                        final_tasks.append(td)
                        if td["status"] == "running":
                            still_active.append(tid)

            if still_active:
                return {
                    "ok": True,
                    "still_running": True,
                    "running_task_ids": still_active,
                    "all_task_ids": started_ids,
                    "codex_enabled": bool(self.settings.get("codex_enabled", True)),
                    "dispatched_count": len(tasks),
                    "tasks": final_tasks,
                    **dispatch_metadata,
                    "next_step_instruction": (
                        f"为避免触发 MCP 3 分钟超时，本次同步等待已在 110 秒安全返回。"
                        f"仍有 {len(still_active)} 个工蜂在后台继续运行（{', '.join(still_active)}）。"
                        "请稍后调用 `get_swarm_task_status` 查询完工状态，或在右侧控制台实时状态栏查看进度。"
                    ),
                }

            rev_sid = str(self.settings.get("review_slot_id") or "").strip()
            rev_m = str(self.settings.get("review_model") or "")
            if rev_sid == "antigravity":
                iqc_tip = f"所有工蜂已返回结果。当前全局终审模型已设为 Gemini 原生（{rev_m or 'gemini-inherit'}），请总指挥立即委派内置只读 `iqc-auditor` 子代理对照 STATE.md 巡检，通过后由总指挥唯一更新 STATE.md。"
            else:
                iqc_tip = f"所有工蜂已返回结果。请总指挥立即调用 `codex_review_changes`（路由至 {rev_m + '-' + rev_sid if rev_sid and rev_m else '默认终审模型'}）或委派只读 `iqc-auditor` 对照 STATE.md 巡检，通过后由总指挥唯一更新 STATE.md。"
            return {
                "ok": all(r.get("ok") for r in results) and all(t["status"] == "completed" for t in final_tasks) and len(final_tasks) == len(started_ids),
                "still_running": False,
                "codex_enabled": bool(self.settings.get("codex_enabled", True)),
                "dispatched_count": len(tasks),
                "completed_tasks": final_tasks,
                "initial_admissions": results,
                "iqc_reminder": iqc_tip,
                **dispatch_metadata,
            }
        native_steps = "\n".join(
            result["next_step_instruction"] for result in results if result.get("next_step_instruction")
        )
        wait_step = (
            f"已异步并行派发 {len(started_ids)} 路工蜂。请优先用 `run_command` 后台执行 `wait_any_command`"
            "（设长 NotificationTimeoutSeconds 并结束当前回合等待系统自动唤醒，零消耗主对话 Token），"
            "有新工蜂完工即返回。每完成一路就核查其简报，按返回的 `next_wait_command` 继续等待剩余工蜂。"
            "严禁在主对话循环轮询 `get_swarm_task_status`。"
            if started_ids
            else ""
        )
        return {
            "ok": all(r.get("ok") for r in results),
            "still_running": bool(started_ids),
            "task_ids": started_ids,
            **dispatch_metadata,
            "codex_enabled": bool(self.settings.get("codex_enabled", True)),
            "dispatched_count": len(tasks),
            "admissions": results,
            "next_step_instruction": "\n".join(filter(None, (wait_step, native_steps))),
        }

    def get_tasks_status(self, task_ids: Optional[List[str]] = None, wait_seconds: int = 0) -> Dict[str, Any]:
        """Query (and optionally wait up to 100s for) background swarm tasks without risking MCP 180s timeout."""
        wait_cap = max(0, min(100, int(wait_seconds or 0)))
        if wait_cap > 0 and task_ids:
            deadline = time.time() + wait_cap
            while time.time() < deadline:
                with self._mutex:
                    running = [tid for tid in task_ids if self.tasks.get(tid) and self.tasks[tid].status == "running"]
                if not running:
                    break
                time.sleep(0.5)

        with self._mutex:
            target_ids = list(task_ids) if task_ids else [
                t.task_id for t in sorted(self.tasks.values(), key=lambda x: x.created_at, reverse=True)[:10]
            ]
            items = [asdict(self.tasks[tid]) for tid in target_ids if tid in self.tasks]
            running_ids = [it["task_id"] for it in items if it.get("status") == "running"]
        return {
            "ok": True,
            "still_running": len(running_ids) > 0,
            "running_task_ids": running_ids,
            "tasks": items,
        }

    def cancel_task(self, task_id: str) -> Dict[str, Any]:
        with self._mutex:
            item = self.tasks.get(task_id)
            proc = self._running_procs.get(task_id)
            if item:
                item.status = "cancelled"
                item.error = "已由用户在控制台手动终止"
        if proc is None:
            self.locks.force_release(task_id)
        else:
            if item and item.mode in ("work", "resume"):
                def _fallback_release() -> None:
                    if not any(lock.get("task_id") == task_id for lock in self.locks.list_locks()):
                        return
                    try:
                        _kill_process_tree(proc)
                    except Exception:
                        pass
                    try:
                        audit = self._audit_write_task(item, None)
                    except Exception:
                        audit = {}
                    if not audit.get("released") and any(
                        lock.get("task_id") == task_id for lock in self.locks.list_locks()
                    ):
                        self.locks.force_release(task_id)
                    self._save_state()

                grace = float(getattr(self, "_cancel_force_release_grace_sec", 30.0))
                timer = threading.Timer(grace, _fallback_release)
                timer.daemon = True
                timer.start()
            try:
                _kill_process_tree(proc)
            except Exception:
                pass
        self._save_state()
        return {"ok": True, "task_id": task_id}

