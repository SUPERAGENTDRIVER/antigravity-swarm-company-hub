#!/usr/bin/env python3
"""
Multi-Account Codex Swarm Pool Manager (Thin Facade).

Composes the modular `server/pool/` mixins into `CodexSwarmPool`.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from dataclasses import asdict, fields as dc_fields
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from config import validate_known_keys, make_error
from advisor_gate import AdvisorGateStore
from pool.agy_cli import AgyCliMixin, discover_agy_binary
from pool.billing import BillingMixin
from pool.codex_cli import CodexCliMixin, discover_codex_binary
from pool.models import ALLOWED_REASONING_EFFORTS, DEFAULT_OPENAI_API_BASE, SLOT_ID_RE, AccountSlot, SwarmTaskItem
from pool.oauth_flow import OAuthFlowMixin
from pool.proxy_net import ApiSlotMixin
from pool.task_runner import TaskRunnerMixin
from pool.telemetry import TelemetryMixin
from territory_lock import TerritoryLockManager


STALE_NATIVE_DELEGATED_SEC = 24 * 3600
_TASK_LOG_RE = re.compile(r"^(task-[A-Za-z0-9_-]+)\.(?:log|out\.md|stdout\.json|prompt\.md)$")
_TASK_TMP_RE = re.compile(r"^(task-[A-Za-z0-9_-]+)$")


__all__ = [
    "SLOT_ID_RE",
    "DEFAULT_OPENAI_API_BASE",
    "AccountSlot",
    "SwarmTaskItem",
    "discover_codex_binary",
    "discover_agy_binary",
    "CodexSwarmPool",
]


class CodexSwarmPool(
    AgyCliMixin,
    ApiSlotMixin,
    CodexCliMixin,
    OAuthFlowMixin,
    TelemetryMixin,
    TaskRunnerMixin,
    BillingMixin,
):
    """Manages multi-account CODEX_HOME slots, quota telemetry, territory locks, and optional Codex dispatch."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir.expanduser().resolve()
        self.slots_root = self.data_dir / "codex_slots"
        self.logs_root = self.data_dir / "task_logs"
        self.state_file = self.data_dir / "pool_state.json"
        self.locks = TerritoryLockManager(self.data_dir / "territory_locks.json")
        self.tribody = AdvisorGateStore(self.data_dir / "tribody_state.json")

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.slots_root.mkdir(parents=True, exist_ok=True)
        self.logs_root.mkdir(parents=True, exist_ok=True)

        self._mutex = threading.RLock()
        self._last_log_prune_mono = 0.0
        self._log_retention_days = 14
        self._log_max_groups = 120
        self._log_prune_interval_sec = 1800.0
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=32,
            thread_name_prefix="codex-worker",
        )
        self._running_procs: Dict[str, subprocess.Popen] = {}
        self._pending_logins: Dict[str, Dict[str, Any]] = {}
        self._jsonl_cache: Dict[str, Tuple[int, int, float, int, int]] = {}
        self._session_slot_map: Dict[str, str] = {}
        self.ide_workspaces: List[str] = []
        self.newly_opened_workspaces: List[str] = []
        self._known_ide_norm: Set[str] = set()

        # Global settings (including the first-class optional Codex switch!)
        self.settings: Dict[str, Any] = {
            "codex_enabled": True,  # Optional toggle: True = Hybrid Gemini+Codex Swarm; False = Pure Antigravity Native Swarm
            "service_tier": "fast",  # "fast" (priority) | "ultrafast" | "default"
            "work_model": "gpt-6.2-astra",
            "work_slot_id": "",  # Optional pinned slot for work tasks (e.g. "relay-api")
            "work_reasoning_effort": "auto",  # "auto" | "low" | "medium" | "high" | "xhigh" | "max" | "ultra" | "persistent"
            "review_model": "gemini-inherit",
            "review_slot_id": "antigravity",  # "antigravity" = Gemini native iqc-auditor; "" or slot_id = external Codex/API reviewer
            "review_reasoning_effort": "auto",  # "auto" | "low" | "medium" | "high" | "xhigh" | "max" | "ultra" | "persistent"
            "use_cli_default_model": True,  # Safe default if custom slug isn't in user's account cache
            "max_parallel_workers": 0,  # 0 = unlimited; >0 = cap concurrent dispatched tasks per batch
            "allow_nested_subagents": False,  # False = flat 2-tier swarm; True = allow workers to spawn nested sub-agents inside their territory
            "require_state_doc": True,  # Hard gate: require valid docs/STATE.md before dispatching work tasks
            "active_workspace_dir": "",  # Unified project path shared by STATE.md inspector & direct dispatch
            "recent_workspaces": [],
            "state_doc_path": "docs/STATE.md",
            "inject_guardrails": True,
            "min_reserve_quota_pct": 3.0,
            "advisor_slot_id": "",
            "advisor_model": "",
            "auto_advisor_enabled": True,
            "advisor_max_calls_per_5h": 3,
            "must_consult_projects": [],
        }

        self.slots: Dict[str, AccountSlot] = {}
        self.tasks: Dict[str, SwarmTaskItem] = {}
        self._load_state()
        try:
            self._prune_task_logs(force=True)
        except Exception:
            pass
        self._ensure_builtin_slot()
        # Re-sync API slot config.toml on startup (ensures /v1 normalization applies to existing slots)
        for _s in list(self.slots.values()):
            if _s.auth_mode in ("openai_api", "custom_api") and _s.api_base_url:
                try:
                    self._write_slot_api_config(_s)
                except Exception:
                    pass

    def set_ide_workspaces(self, paths: List[str], auto_select: bool = True) -> List[str]:
        cleaned: List[str] = []
        seen = set()
        for p in paths:
            if not isinstance(p, str) or not p.strip():
                continue
            try:
                normalized = str(Path(p).expanduser().resolve())
                if not Path(normalized).is_dir():
                    continue
            except (OSError, RuntimeError, ValueError):
                continue
            key = os.path.normcase(normalized)
            if key not in seen:
                seen.add(key)
                cleaned.append(normalized)

        with self._mutex:
            prev_known = set(self._known_ide_norm)
            self.ide_workspaces = cleaned
            ide_map = {os.path.normcase(p): p for p in cleaned}
            cur_ws = str(self.settings.get("active_workspace_dir") or "").strip()
            if not cur_ws and auto_select and cleaned:
                target = cleaned[0]
                for recent in self.settings.get("recent_workspaces") or []:
                    if isinstance(recent, str) and os.path.normcase(recent) in ide_map:
                        target = ide_map[os.path.normcase(recent)]
                        break
                self.settings["active_workspace_dir"] = target
                self._record_recent_workspace(target)
                self.newly_opened_workspaces = []
                self._save_state()
            elif cur_ws:
                cur_norm = os.path.normcase(str(Path(cur_ws).expanduser().resolve()))
                self.newly_opened_workspaces = [
                    ide_map[key] for p in self.newly_opened_workspaces
                    if (key := os.path.normcase(p)) in ide_map and key != cur_norm
                ]
                if prev_known:
                    pending = {os.path.normcase(p) for p in self.newly_opened_workspaces}
                    self.newly_opened_workspaces.extend(
                        p for key, p in ide_map.items()
                        if key not in prev_known and key != cur_norm and key not in pending
                    )
            self._known_ide_norm = set(ide_map)
            return list(self.ide_workspaces)

    def _load_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            saved_settings = raw.get("settings", {})
            if isinstance(saved_settings, dict):
                if "reasoning_effort" in saved_settings and "work_reasoning_effort" not in saved_settings:
                    self.settings["work_reasoning_effort"] = saved_settings["reasoning_effort"]
                self.settings.update({k: v for k, v in saved_settings.items() if k in self.settings})
            slot_allowed = {f.name for f in dc_fields(AccountSlot)}
            for sid, sdata in raw.get("slots", {}).items():
                if not isinstance(sdata, dict):
                    continue
                cleaned = {k: v for k, v in sdata.items() if k in slot_allowed}
                cleaned["active_tasks"] = 0
                cleaned["session_in_tokens"] = 0
                cleaned["session_out_tokens"] = 0
                self.slots[sid] = AccountSlot(**cleaned)
            self._session_slot_map = dict(raw.get("session_slot_map", {}))
            task_allowed = {f.name for f in dc_fields(SwarmTaskItem)}
            for tid, tdata in raw.get("recent_tasks", {}).items():
                if not isinstance(tdata, dict):
                    continue
                cleaned_t = {k: v for k, v in tdata.items() if k in task_allowed}
                if cleaned_t.get("status") in ("running", "queued"):
                    cleaned_t["status"] = "cancelled"
                    cleaned_t["error"] = "服务端重启，先前运行中任务已标记中断"
                self.tasks[tid] = SwarmTaskItem(**cleaned_t)
        except Exception:
            pass

    def _is_active_in_flight(self, task: SwarmTaskItem, now: float) -> bool:
        if task.status in ("running", "queued"):
            return True
        stale_sec = getattr(self, "_stale_native_delegated_sec", STALE_NATIVE_DELEGATED_SEC)
        return (
            task.status == "native_delegated"
            and now - (task.started_at or task.created_at or 0.0) < stale_sec
        )

    def _save_state(self) -> None:
        with self._mutex:
            now = time.time()
            recent_sorted = sorted(self.tasks.values(), key=lambda t: t.created_at, reverse=True)[:60]
            retained = {t.task_id: t for t in recent_sorted}
            retained.update(
                (t.task_id, t) for t in self.tasks.values() if self._is_active_in_flight(t, now)
            )
            payload = {
                "updated_at": now,
                "settings": self.settings,
                "slots": {k: asdict(v) for k, v in self.slots.items()},
                "session_slot_map": self._session_slot_map,
                "recent_tasks": {tid: asdict(t) for tid, t in retained.items()},
            }
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.state_file)
        try:
            self._prune_task_logs(force=False)
        except Exception:
            pass

    def _prune_task_logs(self, now: Optional[float] = None, force: bool = False) -> int:
        # Nested _save_state callers can still own the outer RLock here.
        if self._mutex._is_owned():
            if (not force and time.monotonic() - self._last_log_prune_mono
                    < getattr(self, "_log_prune_interval_sec", 1800.0)):
                return 0
            if getattr(self, "_log_prune_pending", False):
                return 0

            def prune_after_unlock() -> None:
                try:
                    self._prune_task_logs(now=now, force=force)
                except Exception:
                    pass
                finally:
                    with self._mutex:
                        self._log_prune_pending = False

            self._log_prune_pending = True
            try:
                threading.Thread(target=prune_after_unlock, daemon=True).start()
            except Exception:
                self._log_prune_pending = False
                raise
            return 0

        now = time.time() if now is None else now
        with self._mutex:
            mono = time.monotonic()
            if (not force and mono - self._last_log_prune_mono
                    < getattr(self, "_log_prune_interval_sec", 1800.0)):
                return 0
            if getattr(self, "_log_prune_running", False):
                return 0
            recent = sorted(self.tasks.values(), key=lambda t: t.created_at, reverse=True)[:60]
            protected = {t.task_id for t in recent}
            protected.update(
                t.task_id for t in self.tasks.values() if self._is_active_in_flight(t, now)
            )
            protected.update(lock["task_id"] for lock in self.locks.list_locks())
            self._last_log_prune_mono = mono
            self._log_prune_running = True

        groups: Dict[str, List[Tuple[Path, float, bool]]] = {}
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

        def is_plain(info: os.stat_result, directory: bool) -> bool:
            return (
                not getattr(info, "st_file_attributes", 0) & reparse_flag
                and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
            )

        def collect(root: Path, pattern: re.Pattern, directory: bool) -> None:
            try:
                if not is_plain(root.lstat(), True):
                    return
                with os.scandir(root) as entries:
                    for entry in entries:
                        match = pattern.fullmatch(entry.name)
                        if not match or match[1] in protected:
                            continue
                        try:
                            if entry.is_symlink():
                                continue
                            info = entry.stat(follow_symlinks=False)
                            if is_plain(info, directory):
                                groups.setdefault(match[1], []).append(
                                    (Path(entry.path), info.st_mtime, directory)
                                )
                        except OSError:
                            continue
            except OSError:
                pass

        deleted = 0
        try:
            if not is_plain(self.logs_root.lstat(), True):
                return 0
            collect(self.logs_root, _TASK_LOG_RE, False)
            collect(self.logs_root / "_tmp", _TASK_TMP_RE, True)
            cutoff = now - getattr(self, "_log_retention_days", 14) * 86400
            ordered = sorted(groups.values(), key=lambda items: max(item[1] for item in items), reverse=True)
            for rank, items in enumerate(ordered):
                if (rank < getattr(self, "_log_max_groups", 120)
                        and max(item[1] for item in items) >= cutoff):
                    continue
                for path, _, directory in items:
                    try:
                        if (not is_plain(self.logs_root.lstat(), True)
                                or not is_plain(path.parent.lstat(), True)
                                or not is_plain(path.lstat(), directory)):
                            continue
                        if directory:
                            shutil.rmtree(path, ignore_errors=True)
                            if not os.path.lexists(path):
                                deleted += 1
                        else:
                            path.unlink()
                            deleted += 1
                    except OSError:
                        continue
        except OSError:
            pass
        finally:
            with self._mutex:
                self._log_prune_running = False
        return deleted

    def _ensure_builtin_slot(self) -> None:
        with self._mutex:
            default_home = str((Path.home() / ".codex").resolve())
            if "local-default" not in self.slots:
                has_any_default = any(s.is_default for s in self.slots.values())
                self.slots["local-default"] = AccountSlot(
                    slot_id="local-default",
                    display_name="本机默认",
                    codex_home=default_home,
                    is_builtin_default=True,
                    is_default=not has_any_default,
                )
                self._save_state()

    # ---------------- Slot Management ----------------

    def reset_session_tokens(self) -> Dict[str, Any]:
        with self._mutex:
            for slot in self.slots.values():
                slot.session_in_tokens = 0
                slot.session_out_tokens = 0
            self._save_state()
            return {"ok": True, "reset_slots": len(self.slots)}

    def add_slot(self, slot_id: str, display_name: str = "") -> Dict[str, Any]:
        sid = slot_id.strip().lower()
        if not SLOT_ID_RE.match(sid):
            return {"ok": False, "error": "账号槽位 ID 仅允许小写字母、数字和连字符（长度 2-32）"}
        with self._mutex:
            if sid in self.slots:
                return {"ok": False, "error": f"槽位 '{sid}' 已存在"}
            slot_dir = (self.slots_root / sid).resolve()
            slot_dir.mkdir(parents=True, exist_ok=True)
            slot = AccountSlot(
                slot_id=sid,
                display_name=display_name.strip() or sid,
                codex_home=str(slot_dir),
                is_builtin_default=False,
                is_default=False,
            )
            self.slots[sid] = slot
            self._save_state()
        self.refresh_slot(sid)
        return {"ok": True, "slot": asdict(self.slots[sid])}

    def remove_slot(self, slot_id: str) -> Dict[str, Any]:
        with self._mutex:
            slot = self.slots.get(slot_id)
            if not slot:
                return {"ok": False, "error": f"槽位不存在: {slot_id}"}
            if slot.is_builtin_default:
                return {"ok": False, "error": "本机默认槽位不可移除（可切换默认账号或退出登录）"}
            if slot.active_tasks > 0:
                return {"ok": False, "error": "该槽位仍有运行中的任务，请先等待完成或终止任务"}
            self.cancel_slot_login(slot_id)
            was_default = slot.is_default
            self.slots.pop(slot_id, None)
            if was_default and self.slots:
                next(iter(self.slots.values())).is_default = True
            self._save_state()
            return {"ok": True}

    def set_default_slot(self, slot_id: str) -> Dict[str, Any]:
        with self._mutex:
            if slot_id not in self.slots:
                return {"ok": False, "error": f"槽位不存在: {slot_id}"}
            for s in self.slots.values():
                s.is_default = s.slot_id == slot_id
            self._save_state()
            return {"ok": True}

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._mutex:
            allowed_keys = set(self.settings.keys())
            err = validate_known_keys(patch, allowed_keys, "settings")
            if err is not None:
                return err
            bool_keys = {
                "codex_enabled", "use_cli_default_model", "allow_nested_subagents",
                "require_state_doc", "inject_guardrails", "auto_advisor_enabled",
            }
            string_keys = {
                "work_model", "work_slot_id", "review_model", "review_slot_id",
                "active_workspace_dir", "state_doc_path", "advisor_slot_id", "advisor_model",
            }
            validated_patch = dict(patch)
            for key, value in patch.items():
                if key in bool_keys and not isinstance(value, bool):
                    return make_error("INVALID_ARGUMENT", f"{key} 必须为布尔值")
                if key == "max_parallel_workers" and (
                    not isinstance(value, int) or isinstance(value, bool) or value < 0
                ):
                    return make_error("INVALID_ARGUMENT", "max_parallel_workers 必须为非负整数")
                if key == "advisor_max_calls_per_5h" and (
                    not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 50
                ):
                    return make_error("INVALID_ARGUMENT", "advisor_max_calls_per_5h 必须为 1 到 50 之间的整数")
                if key == "min_reserve_quota_pct":
                    if (not isinstance(value, (int, float)) or isinstance(value, bool)
                            or not 0 <= value <= 100):
                        return make_error("INVALID_ARGUMENT", "min_reserve_quota_pct 必须为 0 到 100 之间的数值")
                    validated_patch[key] = float(value)
                if key in string_keys and not isinstance(value, str):
                    return make_error("INVALID_ARGUMENT", f"{key} 必须为字符串")
                if key == "recent_workspaces" and (
                    not isinstance(value, list) or not all(isinstance(item, str) for item in value)
                ):
                    return make_error("INVALID_ARGUMENT", "recent_workspaces 必须为字符串列表")
                if key == "must_consult_projects" and (
                    not isinstance(value, list) or not all(isinstance(item, str) for item in value)
                ):
                    return make_error("INVALID_ARGUMENT", "must_consult_projects 必须为字符串列表")
            if "service_tier" in patch and patch["service_tier"] not in ("fast", "ultrafast", "default"):
                return make_error("INVALID_ARGUMENT", "service_tier 必须为 fast、ultrafast 或 default")
            for key in ("work_reasoning_effort", "review_reasoning_effort"):
                if key in patch and patch[key] not in ALLOWED_REASONING_EFFORTS:
                    return make_error(
                        "INVALID_ARGUMENT",
                        f"{key} 必须为 {'、'.join(ALLOWED_REASONING_EFFORTS)} 之一",
                    )
            if "recent_workspaces" in patch:
                recent = []
                seen = set()
                for item in patch["recent_workspaces"]:
                    if not item.strip():
                        continue
                    path = str(Path(item.strip()).expanduser().resolve())
                    key = os.path.normcase(path)
                    if key in seen:
                        continue
                    seen.add(key)
                    recent.append(path)
                    if len(recent) == 10:
                        break
                validated_patch["recent_workspaces"] = recent
            if "must_consult_projects" in patch:
                projects = []
                seen_projects = set()
                for item in patch["must_consult_projects"]:
                    project = item.strip()
                    key = project.casefold()
                    if not project or key in seen_projects:
                        continue
                    seen_projects.add(key)
                    projects.append(project)
                    if len(projects) == 20:
                        break
                validated_patch["must_consult_projects"] = projects
            self.settings.update(validated_patch)
            self._save_state()
            return {"ok": True, "settings": dict(self.settings)}

    def refresh_all_slots(self) -> Dict[str, Any]:
        self.refresh_agy_status_async(force=True)
        return super().refresh_all_slots()
