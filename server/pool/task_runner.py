"""Task scheduling, execution, and swarm dispatch helpers for the Codex pool."""

from __future__ import annotations

import os
import platform
import re
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

from .models import AccountSlot, SwarmTaskItem
from .codex_cli import _kill_process_tree, discover_codex_binary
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

_TOML_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_TOML_MCP_HEADER_RE = re.compile(r"^\s*\[mcp_servers\.([^\.\]]+)\]\s*$")


def _format_toml_key_segment(key: str) -> str:
    if _TOML_BARE_KEY_RE.match(key):
        return key
    escaped = key.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _collect_disabled_mcp_overrides(codex_home: str) -> List[str]:
    """Read `$CODEX_HOME/config.toml` and emit `-c mcp_servers.<name>.enabled=false`
    for every defined MCP server so coding workers do not spawn unrelated MCP child processes
    (e.g. academic search servers) that slow startup or hold Windows stdio handles open.
    """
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

    overrides: List[str] = []
    for name in server_names:
        seg = _format_toml_key_segment(name)
        overrides.extend(["-c", f"mcp_servers.{seg}.enabled=false"])
    return overrides


def _file_stat_sig(path: Path) -> Optional[Tuple[int, int]]:
    try:
        st = path.stat()
        return (int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return None


def _wait_subprocess_with_hang_guard(
    proc: subprocess.Popen,
    out_file: Optional[Path],
    err_file: Path,
    task_item: SwarmTaskItem,
    total_timeout: float = 900.0,
    hang_idle_seconds: float = 18.0,
    poll_interval: float = 0.5,
) -> int:
    """Poll `proc` in small increments so Windows grandchild processes holding inherited
    stdout/stderr handles cannot stall a completed worker until the 900s timeout.
    Once `out_file` (`-o` final message) exists with non-empty content and neither `out_file`
    nor `err_file` grows for `hang_idle_seconds`, kills the process tree and returns 0.
    """
    start_ts = time.monotonic()
    last_activity = start_ts
    last_err_sig = _file_stat_sig(err_file)
    last_out_sig = _file_stat_sig(out_file) if out_file is not None else None

    while True:
        rc = proc.poll()
        if rc is not None:
            return int(rc)

        now = time.monotonic()
        if task_item.status == "cancelled":
            _kill_process_tree(proc)
            return -1

        cur_err_sig = _file_stat_sig(err_file)
        if cur_err_sig != last_err_sig:
            last_err_sig = cur_err_sig
            last_activity = now

        cur_out_sig = _file_stat_sig(out_file) if out_file is not None else None
        if cur_out_sig != last_out_sig:
            last_out_sig = cur_out_sig
            last_activity = now

        if (
            out_file is not None
            and cur_out_sig is not None
            and cur_out_sig[0] > 0
            and (now - last_activity) >= hang_idle_seconds
        ):
            _kill_process_tree(proc)
            return 0

        if (now - start_ts) >= total_timeout:
            _kill_process_tree(proc)
            raise subprocess.TimeoutExpired(cmd=getattr(proc, "args", "codex"), timeout=total_timeout)

        time.sleep(poll_interval)


class TaskRunnerMixin:
    def pick_best_slot(self, preferred_slot_id: str = "", resume_session_id: str = "") -> Tuple[Optional[AccountSlot], str]:
        with self._mutex:
            if resume_session_id and resume_session_id in self._session_slot_map:
                pinned_id = self._session_slot_map[resume_session_id]
                if pinned_id in self.slots:
                    return self.slots[pinned_id], "按会话 ID 自动路由回原创建槽位"

            if preferred_slot_id and preferred_slot_id != "auto":
                chosen = self.slots.get(preferred_slot_id)
                if not chosen:
                    return None, f"指定的账号槽位 '{preferred_slot_id}' 不存在"
                return chosen, "使用手动指定槽位"

            reserve = float(self.settings.get("min_reserve_quota_pct", 3.0))
            logged = [s for s in self.slots.values() if s.logged_in]
            if not logged:
                # Fallback to default slot in case user logged in externally without clicking refresh
                for s in self.slots.values():
                    if s.is_default:
                        return s, "尚未缓存登录态，尝试使用默认槽位执行"
                return next(iter(self.slots.values()), None), "尝试首个槽位"

            eligible = [s for s in logged if s.weekly_remaining_pct > reserve]
            pool_to_rank = eligible if eligible else logged

            def _score(s: AccountSlot) -> float:
                return s.weekly_remaining_pct - (s.active_tasks * 18.0) + (4.0 if s.is_default else 0.0)

            best = max(pool_to_rank, key=_score)
            return best, f"负载均衡选槽（剩余周配额 {best.weekly_remaining_pct}%，当前并发 {best.active_tasks}）"

    # ---------------- Task & Swarm Execution ----------------

    def _resolve_reasoning_effort(self, mode: str, complexity: str = "medium") -> str:
        """Resolve effective Codex reasoning effort independently for work vs review; supports 'auto'."""
        if mode == "check":
            return "low"
        fallback = str(self.settings.get("reasoning_effort", "auto") or "auto").strip().lower()
        if mode == "review":
            configured = str(self.settings.get("review_reasoning_effort") or fallback or "auto").strip().lower()
        else:
            configured = str(self.settings.get("work_reasoning_effort") or fallback or "auto").strip().lower()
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
        if configured in ("low", "medium", "high", "xhigh"):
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
    ) -> Dict[str, Any]:
        err = validate_enum(mode, {"work", "review", "research", "resume", "check"}, "mode")
        if err:
            return err
        err_c = validate_enum(complexity, {"low", "medium", "high"}, "complexity")
        if err_c:
            return err_c
        if mode == "check" and isinstance(workspace_dir, str) and not workspace_dir.strip():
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

        # Hard gate: require valid STATE.md before dispatching code-writing work tasks
        if mode == "work":
            gate_err = self._check_state_doc_gate(ws_dir, state_doc_path)
            if gate_err:
                return {"ok": False, "error": gate_err, "state_doc_missing": True}

        # Check optional Codex toggle first, OR Gemini native reviewer selected for review mode!
        codex_enabled = bool(self.settings.get("codex_enabled", True))
        review_via_gemini = (
            mode == "review"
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
                compiled = compile_review_prompt(ws_dir, prompt, state_doc_path, changed_files=changed_files)
            native_model_slug = "inherit"
            if review_via_gemini:
                rm = str(self.settings.get("review_model") or "gemini-inherit")
                if rm == "gemini-pro":
                    native_model_slug = "pro"
                elif rm == "gemini-flash":
                    native_model_slug = "flash"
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

            return {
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
            }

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

        # Apply pinned slot for work/review if caller left slot as 'auto'
        effective_preferred_slot = preferred_slot_id
        if (not effective_preferred_slot or effective_preferred_slot == "auto") and not resume_session_id:
            if not bool(self.settings.get("use_cli_default_model", True)):
                pinned_sid = (
                    str(self.settings.get("review_slot_id") or "").strip()
                    if mode == "review"
                    else str(self.settings.get("work_slot_id") or "").strip()
                )
                if pinned_sid and pinned_sid in self.slots:
                    effective_preferred_slot = pinned_sid

        slot, route_reason = self.pick_best_slot(effective_preferred_slot, resume_session_id)
        if not slot:
            return {"ok": False, "error": route_reason}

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

        use_default_m = bool(self.settings.get("use_cli_default_model", True))
        if slot.auth_mode in ("openai_api", "custom_api") and slot.api_model and use_default_m:
            chosen_model = slot.api_model
        elif use_default_m:
            chosen_model = "cli-default"
        else:
            chosen_model = (
                str(self.settings.get("review_model", "gpt-6.2-sol"))
                if mode == "review"
                else str(self.settings.get("work_model", "gpt-6.2-astra"))
            )
        tier = str(self.settings.get("service_tier", "fast"))
        effort = self._resolve_reasoning_effort(mode=mode, complexity=complexity)

        task_item = SwarmTaskItem(
            task_id=task_id,
            title=title,
            mode=mode,
            engine="codex",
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

        with self._mutex:
            slot.active_tasks += 1
            self.tasks[task_id] = task_item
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
        )

        if wait:
            fut.result()
            with self._mutex:
                done_item = asdict(self.tasks[task_id])
            return {"ok": done_item["status"] == "completed", "route_reason": route_reason, "task": done_item}

        return {
            "ok": True,
            "async": True,
            "task_id": task_id,
            "slot_id": slot.slot_id,
            "slot_label": task_item.slot_label,
            "route_reason": route_reason,
            "status": "running",
        }

    def _run_codex_subprocess(
        self,
        codex_bin: str,
        slot: AccountSlot,
        task_item: SwarmTaskItem,
        raw_prompt: str,
        acceptance_criteria: str,
        resume_session_id: str,
        review_changed_files: Optional[List[str]] = None,
    ) -> None:
        out_file = self.logs_root / f"{task_item.task_id}.out.md"
        err_file = Path(task_item.log_path)

        try:
            if task_item.mode == "check":
                final_prompt = "只回复这一句: GPT 已接通"
                sandbox_mode = "read-only"
                work_cwd = tempfile.mkdtemp(prefix="codex_check_")
            elif task_item.mode == "review":
                final_prompt = compile_review_prompt(
                    task_item.workspace_dir,
                    raw_prompt,
                    task_item.state_doc_path,
                    changed_files=review_changed_files,
                )
                sandbox_mode = "read-only"
                work_cwd = task_item.workspace_dir
            elif task_item.mode == "research":
                final_prompt = raw_prompt.strip() + "\n\n请附上权威来源链接并用中文总结核心结论（严禁修改本地文件）。"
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

            is_resume = task_item.mode == "resume" and bool(resume_session_id)
            cmd: List[str] = [codex_bin, "exec"]
            if is_resume:
                cmd.extend(["resume", resume_session_id])

            if task_item.model and task_item.model != "cli-default":
                cmd.extend(["-m", task_item.model])

            cmd.extend(["-c", f'model_reasoning_effort="{task_item.reasoning_effort}"'])
            # Disable unrelated global/slot MCP servers on coding/review workers to prevent
            # spawning zombie grandchild processes (e.g. academic search MCP) that hold stdio open.
            if task_item.mode != "research":
                cmd.extend(_collect_disabled_mcp_overrides(slot.codex_home))
            if slot.auth_mode != "custom_api":
                if task_item.service_tier in ("fast", "priority"):
                    cmd.extend(["-c", 'service_tier="fast"'])
                elif task_item.service_tier == "ultrafast":
                    cmd.extend(["-c", 'service_tier="ultrafast"'])

            if is_resume:
                if sandbox_mode == "workspace-write" and platform.system() == "Windows":
                    cmd.append("--dangerously-bypass-approvals-and-sandbox")
                cmd.extend(["--skip-git-repo-check", "-"])
            elif sandbox_mode == "workspace-write" and platform.system() == "Windows":
                # On Windows, codex-cli's built-in sandbox falls back to read-only unless bypassed;
                # file boundaries remain strictly enforced by TerritoryLockManager audit.
                cmd.extend(["--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "-C", work_cwd, "-o", str(out_file), "-"])
            else:
                cmd.extend(["-s", sandbox_mode, "--skip-git-repo-check", "-C", work_cwd, "-o", str(out_file), "-"])

            popen_kwargs: Dict[str, Any] = {
                "cwd": work_cwd if is_resume else None,
                "env": self._slot_env(slot),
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

            with err_file.open("w", encoding="utf-8") as ef:
                proc = subprocess.Popen(cmd, stdout=ef, **popen_kwargs)
                with self._mutex:
                    self._running_procs[task_item.task_id] = proc
                if proc.stdin is not None:
                    try:
                        proc.stdin.write(final_prompt)
                        proc.stdin.flush()
                    finally:
                        try:
                            proc.stdin.close()
                        except Exception:
                            pass
                rc = _wait_subprocess_with_hang_guard(
                    proc=proc,
                    out_file=None if is_resume else out_file,
                    err_file=err_file,
                    task_item=task_item,
                    total_timeout=900.0,
                    hang_idle_seconds=18.0,
                )

            log_text = err_file.read_text(encoding="utf-8", errors="replace") if err_file.exists() else ""
            out_text = out_file.read_text(encoding="utf-8", errors="replace").strip() if out_file.exists() else ""

            # Parse session_id & token metrics from stderr/stdout log if emitted
            m_sid = re.search(r"session id:\s*([A-Za-z0-9_-]+)", log_text, re.IGNORECASE)
            if m_sid:
                task_item.session_id = m_sid.group(1)
                with self._mutex:
                    self._session_slot_map[task_item.session_id] = slot.slot_id

            m_tok = re.search(r"tokens used[:\s]+([\d,]+)", log_text, re.IGNORECASE)
            est_in = max(120, len(final_prompt) // 3)
            est_out = max(60, len(out_text) // 3)
            if m_tok:
                total_parsed = int(m_tok.group(1).replace(",", ""))
                est_in = int(total_parsed * 0.85)
                est_out = max(1, total_parsed - est_in)

            task_item.in_tokens = est_in
            task_item.out_tokens = est_out

            # Audit territory lock on write tasks
            audit_degraded = False
            audit_warning = ""
            if task_item.mode in ("work", "resume"):
                audit = self.locks.audit_and_release(task_item.task_id)
                task_item.changed_files = list(audit.get("changed_files", []))
                task_item.boundary_violations = list(audit.get("boundary_violations", []))
                audit_degraded = bool(audit.get("audit_degraded", False))
                audit_warning = str(audit.get("audit_warning") or "")
            else:
                self.locks.force_release(task_item.task_id)

            if task_item.status == "cancelled":
                pass
            elif rc != 0:
                task_item.status = "failed"
                tail_lines = "\n".join(log_text.splitlines()[-20:])
                task_item.error = f"Codex 退出码 {rc}：\n{tail_lines}"
                task_item.summary = out_text
            elif task_item.boundary_violations:
                task_item.status = "boundary_violation"
                task_item.error = f"检测到越界修改领地外文件：{', '.join(task_item.boundary_violations)}"
                task_item.summary = out_text
            elif audit_degraded:
                task_item.status = "boundary_violation"
                task_item.error = audit_warning or "领地审计降级，无法确认全仓领地安全，请人工执行 git status 核查"
                task_item.summary = out_text
            else:
                task_item.status = "completed"
                task_item.summary = out_text or "（任务已完成，无额外文本输出）"

        except Exception as exc:
            self.locks.force_release(task_item.task_id)
            task_item.status = "failed"
            task_item.error = str(exc)
        finally:
            task_item.finished_at = time.time()
            with self._mutex:
                self._running_procs.pop(task_item.task_id, None)
                slot.active_tasks = max(0, slot.active_tasks - 1)
                slot.session_in_tokens += task_item.in_tokens
                slot.session_out_tokens += task_item.out_tokens
                slot.today_tokens += task_item.in_tokens + task_item.out_tokens
                slot.week_tokens += task_item.in_tokens + task_item.out_tokens
                slot.lifetime_tokens += task_item.in_tokens + task_item.out_tokens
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
            "slot_id", "complexity", "resume_session_id",
        }
        for idx, spec in enumerate(tasks):
            err = validate_known_keys(spec, allowed_task_keys, f"tasks[{idx}]")
            if err:
                return err
            owned = spec.get("owned_paths")
            if owned is not None and (not isinstance(owned, list) or not all(isinstance(p, str) for p in owned)):
                return make_error("INVALID_ARGUMENT", f"tasks[{idx}].owned_paths 必须为字符串数组")

        if (
            isinstance(workspace_dir, str)
            and not workspace_dir.strip()
            and all(spec.get("mode") == "check" for spec in tasks)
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
                "ok": all(t["status"] == "completed" for t in final_tasks) and len(final_tasks) == len(tasks),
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
        if proc:
            try:
                _kill_process_tree(proc)
            except Exception:
                pass
        self.locks.force_release(task_id)
        self._save_state()
        return {"ok": True, "task_id": task_id}

