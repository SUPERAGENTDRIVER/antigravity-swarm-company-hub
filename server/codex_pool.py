#!/usr/bin/env python3
"""
Multi-Account Codex Swarm Pool Manager (Thin Facade).

Composes the modular `server/pool/` mixins into `CodexSwarmPool` while re-exporting
all legacy public symbols for 100% backward compatibility with `mcp_server.py` and tests.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import threading
import time
from dataclasses import asdict, fields as dc_fields
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pool.codex_cli import (
    CodexCliMixin,
    _decode_jwt_email_and_plan,
    _format_reset_ts,
    _kill_process_tree,
    discover_codex_binary,
)
from pool.models import (
    DEFAULT_OPENAI_API_BASE,
    SLOT_ID_RE,
    AccountSlot,
    SwarmTaskItem,
    _ensure_v1_path,
    _extract_host,
    _mask_api_key,
    _normalize_api_base_url,
    _toml_escape,
)
from pool.oauth_flow import OAuthFlowMixin
from pool.proxy_net import (
    ApiSlotMixin,
    _PROXY_PROBE_CACHE,
    _probe_proxy_route,
    _proxy_fallback_candidates,
    _resolve_adaptive_proxy,
)
from pool.task_runner import TaskRunnerMixin
from pool.telemetry import TelemetryMixin, _read_log_tail
from territory_lock import TerritoryLockManager


PLUGIN_ROOT_DIR = Path(__file__).resolve().parent.parent


__all__ = [
    "SLOT_ID_RE",
    "DEFAULT_OPENAI_API_BASE",
    "AccountSlot",
    "SwarmTaskItem",
    "discover_codex_binary",
    "_resolve_adaptive_proxy",
    "_read_log_tail",
    "_mask_api_key",
    "_normalize_api_base_url",
    "_ensure_v1_path",
    "_extract_host",
    "_toml_escape",
    "_decode_jwt_email_and_plan",
    "_format_reset_ts",
    "_kill_process_tree",
    "_PROXY_PROBE_CACHE",
    "_proxy_fallback_candidates",
    "_probe_proxy_route",
    "CodexSwarmPool",
]


class CodexSwarmPool(
    ApiSlotMixin,
    CodexCliMixin,
    OAuthFlowMixin,
    TelemetryMixin,
    TaskRunnerMixin,
):
    """Manages multi-account CODEX_HOME slots, quota telemetry, territory locks, and optional Codex dispatch."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir.expanduser().resolve()
        self.slots_root = self.data_dir / "codex_slots"
        self.logs_root = self.data_dir / "task_logs"
        self.state_file = self.data_dir / "pool_state.json"
        self.locks = TerritoryLockManager(self.data_dir / "territory_locks.json")

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.slots_root.mkdir(parents=True, exist_ok=True)
        self.logs_root.mkdir(parents=True, exist_ok=True)

        self._mutex = threading.RLock()
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=32,
            thread_name_prefix="codex-worker",
        )
        self._running_procs: Dict[str, subprocess.Popen] = {}
        self._pending_logins: Dict[str, Dict[str, Any]] = {}
        self._jsonl_cache: Dict[str, Tuple[int, int, float, int, int]] = {}
        self._session_slot_map: Dict[str, str] = {}
        self.ide_workspaces: List[str] = []

        # Global settings (including the first-class optional Codex switch!)
        self.settings: Dict[str, Any] = {
            "codex_enabled": True,  # Optional toggle: True = Hybrid Gemini+Codex Swarm; False = Pure Antigravity Native Swarm
            "service_tier": "fast",  # "fast" (priority) | "ultrafast" | "default"
            "work_model": "gpt-6.2-astra",
            "work_slot_id": "",  # Optional pinned slot for work tasks (e.g. "sidruneai")
            "work_reasoning_effort": "auto",  # "auto" | "low" | "medium" | "high" | "xhigh"
            "review_model": "gemini-inherit",
            "review_slot_id": "antigravity",  # "antigravity" = Gemini native iqc-auditor; "" or slot_id = external Codex/API reviewer
            "review_reasoning_effort": "auto",  # "auto" | "low" | "medium" | "high" | "xhigh"
            "use_cli_default_model": True,  # Safe default if custom slug isn't in user's account cache
            "reasoning_effort": "auto",  # Legacy fallback for work/review effort
            "max_parallel_workers": 0,  # 0 = unlimited; >0 = cap concurrent dispatched tasks per batch
            "allow_nested_subagents": False,  # False = flat 2-tier swarm; True = allow workers to spawn nested sub-agents inside their territory
            "require_state_doc": True,  # Hard gate: require valid docs/STATE.md before dispatching work tasks
            "active_workspace_dir": "",  # Unified project path shared by STATE.md inspector & direct dispatch
            "recent_workspaces": [],
            "state_doc_path": "docs/STATE.md",
            "inject_guardrails": True,
            "allow_api_key": False,
            "min_reserve_quota_pct": 3.0,
        }

        self.slots: Dict[str, AccountSlot] = {}
        self.tasks: Dict[str, SwarmTaskItem] = {}
        self._load_state()
        self._ensure_builtin_slot()
        # Re-sync API slot config.toml on startup (ensures /v1 normalization applies to existing slots)
        for _s in list(self.slots.values()):
            if _s.auth_mode in ("openai_api", "custom_api") and _s.api_base_url:
                try:
                    self._write_slot_api_config(_s)
                except Exception:
                    pass

    @staticmethod
    def _is_plugin_self_dir(path_str: str) -> bool:
        if not isinstance(path_str, str) or not path_str.strip():
            return False
        try:
            resolved = Path(os.path.normcase(str(Path(path_str).expanduser().resolve())))
            plugin_root = Path(os.path.normcase(str(PLUGIN_ROOT_DIR)))
            if resolved == plugin_root:
                return True
            resolved.relative_to(plugin_root)
            return True
        except (OSError, RuntimeError, ValueError):
            return False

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
            self.ide_workspaces = cleaned
            if auto_select and cleaned:
                preferred = [p for p in cleaned if not self._is_plugin_self_dir(p)]
                target = preferred[0] if preferred else cleaned[0]
                cur_ws = str(self.settings.get("active_workspace_dir") or "").strip()
                cur_invalid = (not cur_ws) or (not Path(cur_ws).expanduser().is_dir())
                cur_is_plugin = bool(cur_ws) and self._is_plugin_self_dir(cur_ws) and bool(preferred)
                if cur_invalid or cur_is_plugin:
                    self.settings["active_workspace_dir"] = target
                    record_recent = getattr(self, "_record_recent_workspace", None)
                    if callable(record_recent):
                        record_recent(target)
                    self._save_state()
            return list(self.ide_workspaces)

    def _load_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            saved_settings = raw.get("settings", {})
            if isinstance(saved_settings, dict):
                self.settings.update(saved_settings)
            slot_allowed = {f.name for f in dc_fields(AccountSlot)}
            for sid, sdata in raw.get("slots", {}).items():
                if not isinstance(sdata, dict):
                    continue
                cleaned = {k: v for k, v in sdata.items() if k in slot_allowed}
                cleaned["active_tasks"] = 0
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

    def _save_state(self) -> None:
        with self._mutex:
            recent_sorted = sorted(self.tasks.values(), key=lambda t: t.created_at, reverse=True)[:60]
            payload = {
                "updated_at": time.time(),
                "settings": self.settings,
                "slots": {k: asdict(v) for k, v in self.slots.items()},
                "session_slot_map": self._session_slot_map,
                "recent_tasks": {t.task_id: asdict(t) for t in recent_sorted},
            }
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.state_file)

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
        allowed_keys = {
            "codex_enabled",
            "service_tier",
            "work_model",
            "work_slot_id",
            "work_reasoning_effort",
            "review_model",
            "review_slot_id",
            "review_reasoning_effort",
            "use_cli_default_model",
            "reasoning_effort",
            "max_parallel_workers",
            "allow_nested_subagents",
            "require_state_doc",
            "active_workspace_dir",
            "recent_workspaces",
            "state_doc_path",
            "inject_guardrails",
            "allow_api_key",
            "min_reserve_quota_pct",
        }
        with self._mutex:
            for k, v in patch.items():
                if k in allowed_keys:
                    if k == "recent_workspaces" and isinstance(v, list):
                        v = list(dict.fromkeys(item.strip() for item in v if isinstance(item, str) and item.strip()))[:10]
                    self.settings[k] = v
            self._save_state()
            return {"ok": True, "settings": dict(self.settings)}
