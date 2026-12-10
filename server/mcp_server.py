#!/usr/bin/env python3
"""
MCP Server + SEP-1865 (MCP Apps) UI Host + Standalone Local HTTP Console
for `swarm-company-hub` (GPT 蜂群与多账号控制台).

Zero external dependencies (Python 3.10+ standard library only).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import http.server
import json
import os
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlparse

# Ensure sibling imports resolve cleanly regardless of cwd
SERVER_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = Path(os.environ.get("SWARM_PLUGIN_ROOT") or SERVER_DIR.parent).resolve()
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from codex_pool import CodexSwarmPool  # noqa: E402
from config import (  # noqa: E402
    PLUGIN_VERSION,
    make_error,
    resolve_data_dir,
    validate_enum,
    validate_known_keys,
)
from territory_lock import resolve_workspace_directory  # noqa: E402


APP_RESOURCE_URI = "ui://gpt-swarm/console.html"
APP_MIME_TYPE = "text/html;profile=mcp-app"

PANE_META = {
    "ui": {"resourceUri": APP_RESOURCE_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "GPT 蜂群与多账号控制台"},
            {"type": "global", "title": "GPT 蜂群控制台"},
        ]
    },
}

APP_ONLY_META = {
    "ui": {
        "resourceUri": APP_RESOURCE_URI,
        "visibility": ["app"],
    }
}


def _file_uri_to_local_path(uri: str) -> str:
    if not isinstance(uri, str):
        return ""
    uri = uri.strip()
    try:
        if not uri.lower().startswith("file://"):
            return uri if os.path.isdir(uri) else ""

        parsed = urlparse(uri)
        path = unquote(parsed.path, errors="strict")
        if not path.startswith("/") or "\x00" in path or parsed.query or parsed.fragment:
            return ""
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            return f"\\\\{parsed.netloc}{path}" if path.lstrip("/") else ""
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            return path[1:]
        return path
    except (OSError, ValueError):
        return ""


class SwarmMcpDispatcher:
    def __init__(self, pool: CodexSwarmPool) -> None:
        self.pool = pool
        self.ui_file = PLUGIN_ROOT / "ui" / "console.html"

    def read_ui_html(self) -> str:
        if self.ui_file.is_file():
            return self.ui_file.read_text(encoding="utf-8")
        return "<!DOCTYPE html><html><body>Missing ui/console.html</body></html>"

    def list_tools(self, client_supports_ui: bool = True) -> List[Dict[str, Any]]:
        def tool(name: str, description: str, properties: Dict[str, Any], required: Optional[List[str]] = None, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
            result: Dict[str, Any] = {
                "name": name,
                "description": description,
                "inputSchema": {"type": "object", "properties": properties},
            }
            if required:
                result["inputSchema"]["required"] = required
            if meta:
                result["_meta"] = meta
            return result

        string = {"type": "string"}
        boolean = {"type": "boolean"}
        strings = {"type": "array", "items": string}
        model_tools = [
            tool("open_swarm_console", "打开蜂群面板，更新设置、工作区或项目账本并查看状态。", {
                "refresh_quotas": boolean, "workspace_dir": string,
                "state_action": {"type": "string", "enum": ["inspect", "scan_init"]},
                "state_doc_path": string, "overwrite_state": boolean, "ide_workspaces": strings,
                "codex_enabled": boolean,
                "service_tier": {"type": "string", "enum": ["fast", "ultrafast", "default"]},
            }, meta=PANE_META),
            tool("dispatch_swarm_tasks", "派发单个或并行任务。work/resume 需提供 owned_paths。", {
                "workspace_dir": string, "state_doc_path": string, "wait": boolean,
                "tasks": {"type": "array", "items": {"type": "object", "properties": {
                    "title": string, "prompt": string,
                    "mode": {"type": "string", "enum": ["work", "resume", "research", "check"]},
                    "owned_paths": strings, "acceptance_criteria": string, "slot_id": string,
                    "complexity": {"type": "string", "enum": ["low", "medium", "high"]},
                    "resume_session_id": string,
                }, "required": ["title", "prompt"]}},
            }, ["workspace_dir", "tasks"]),
            tool("codex_review_changes", "以只读方式审查工作区改动。", {
                "workspace_dir": string, "extra_requirements": string, "changed_files": strings,
                "state_doc_path": string,
            }, ["workspace_dir"]),
            tool("manage_territory_lock", "申请或审计并释放文件领地锁。", {
                "action": {"type": "string", "enum": ["acquire", "verify_release"]},
                "task_id": string, "worker_name": string, "workspace_dir": string,
                "owned_paths": strings, "state_doc_path": string,
            }, ["action", "task_id"]),
            tool("get_swarm_task_status", "查询任务状态，可等待最多 100 秒。", {
                "task_ids": strings, "wait_seconds": {"type": "integer"},
            }),
        ]

        app_tools = [
            tool("app_get_dashboard", "UI 内部：读取面板状态。", {"known_state_mtime_ns": {"type": "integer"}}, meta=APP_ONLY_META),
            tool("app_refresh_all", "UI 内部：刷新账号配额。", {}, meta=APP_ONLY_META),
            tool("app_update_settings", "UI 内部：更新全局设置。", {"settings": {"type": "object", "minProperties": 1}}, ["settings"], APP_ONLY_META),
            tool("app_manage_slot", "UI 内部：管理账号槽位。", {
                "action": {"type": "string", "enum": ["add", "remove", "set_default", "login", "login_link", "cancel_login", "logout", "refresh", "fetch_models", "update_model"]},
                "slot_id": string, "display_name": string, "model": string,
            }, ["action"], APP_ONLY_META),
            tool("app_fetch_api_models", "UI 内部：获取 API 模型。", {
                "auth_mode": {"type": "string", "enum": ["openai_api", "custom_api"]}, "base_url": string, "api_key": string, "slot_id": string,
            }, meta=APP_ONLY_META),
            tool("app_save_api_slot", "UI 内部：保存 API 槽位。", {
                "slot_id": string, "display_name": string, "auth_mode": {"type": "string", "enum": ["openai_api", "custom_api"]}, "api_base_url": string,
                "api_key": string, "api_model": string, "available_models": strings,
            }, ["slot_id"], APP_ONLY_META),
            tool("app_run_direct_task", "UI 内部：提交面板任务。", {"payload": {"type": "object", "minProperties": 1, "properties": {
                "title": string, "slot_id": {"type": "string"}, "mode": {"type": "string", "enum": ["work", "review", "research", "resume", "check"]}, "workspace_dir": string,
                "owned_paths": string, "prompt": string, "wait": boolean,
            }}}, ["payload"], APP_ONLY_META),
            tool("app_manage_task_or_lock", "UI 内部：取消任务或管理领地锁。", {
                "action": {"type": "string", "enum": ["cancel_task", "release_lock", "clear_locks"]},
                "target_id": string,
            }, ["action"], APP_ONLY_META),
            tool("app_manage_state_doc", "UI 内部：管理项目账本和工作区。", {
                "action": {"type": "string", "enum": ["inspect", "scan_init", "pick_folder", "pick_folder_async", "dismiss_new_ws", "clear", "remove_recent"]},
                "workspace_dir": string, "state_doc_path": string, "overwrite": boolean,
            }, ["action"], APP_ONLY_META),
        ]

        return model_tools + app_tools if client_supports_ui else model_tools

    def call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        allowed: Dict[str, set] = {
            "open_swarm_console": {"refresh_quotas", "workspace_dir", "state_action", "state_doc_path", "overwrite_state", "ide_workspaces", "codex_enabled", "service_tier"},
            "dispatch_swarm_tasks": {"workspace_dir", "state_doc_path", "wait", "tasks"},
            "codex_review_changes": {"workspace_dir", "extra_requirements", "changed_files", "state_doc_path"},
            "manage_territory_lock": {"action", "task_id", "worker_name", "workspace_dir", "owned_paths", "state_doc_path"},
            "get_swarm_task_status": {"task_ids", "wait_seconds"},
            "app_get_dashboard": {"known_state_mtime_ns"},
            "app_refresh_all": set(),
            "app_update_settings": {"settings"},
            "app_manage_slot": {"action", "slot_id", "display_name", "model"},
            "app_fetch_api_models": {"auth_mode", "base_url", "api_key", "slot_id"},
            "app_save_api_slot": {"slot_id", "display_name", "auth_mode", "api_base_url", "api_key", "api_model", "available_models"},
            "app_run_direct_task": {"payload"},
            "app_manage_task_or_lock": {"action", "target_id"},
            "app_manage_state_doc": {"action", "workspace_dir", "state_doc_path", "overwrite"},
        }
        required = {
            "dispatch_swarm_tasks": {"workspace_dir", "tasks"},
            "codex_review_changes": {"workspace_dir"},
            "manage_territory_lock": {"action", "task_id"},
            "app_manage_slot": {"action"}, "app_save_api_slot": {"slot_id"},
            "app_manage_task_or_lock": {"action"}, "app_manage_state_doc": {"action"},
        }

        def invalid(error: Dict[str, Any]) -> Dict[str, Any]:
            return self._tool_result(error["error"], error, is_error=True)

        def is_string_list(value: Any) -> bool:
            return isinstance(value, list) and all(isinstance(item, str) for item in value)

        if name not in allowed:
            return invalid(make_error("INVALID_ARGUMENT", f"未知工具: {name}"))
        args = args if args is not None else {}
        err = validate_known_keys(args, allowed[name], name)
        if err:
            return invalid(err)
        missing = required.get(name, set()) - set(args)
        if missing:
            return invalid(make_error("INVALID_ARGUMENT", f"缺少必填参数: {', '.join(sorted(missing))}"))

        enum_specs = {
            ("open_swarm_console", "state_action"): {"inspect", "scan_init"},
            ("open_swarm_console", "service_tier"): {"fast", "ultrafast", "default"},
            ("manage_territory_lock", "action"): {"acquire", "verify_release"},
            ("app_manage_slot", "action"): {"add", "remove", "set_default", "login", "login_link", "cancel_login", "logout", "refresh", "fetch_models", "update_model"},
            ("app_fetch_api_models", "auth_mode"): {"openai_api", "custom_api"},
            ("app_save_api_slot", "auth_mode"): {"openai_api", "custom_api"},
            ("app_manage_task_or_lock", "action"): {"cancel_task", "release_lock", "clear_locks"},
            ("app_manage_state_doc", "action"): {"inspect", "scan_init", "pick_folder", "pick_folder_async", "dismiss_new_ws", "clear", "remove_recent"},
        }
        for (tool_name, key), choices in enum_specs.items():
            if name == tool_name and key in args:
                err = validate_enum(args[key], choices, key)
                if err:
                    return invalid(err)

        list_param = {
            "open_swarm_console": "ide_workspaces",
            "codex_review_changes": "changed_files",
            "get_swarm_task_status": "task_ids",
            "app_save_api_slot": "available_models",
        }.get(name)
        if list_param is not None:
            value = args.get(list_param)
            if value is not None and not is_string_list(value):
                return invalid(make_error("INVALID_ARGUMENT", f"{list_param} 必须为字符串数组"))

        bool_params = {
            "open_swarm_console": ("refresh_quotas", "overwrite_state", "codex_enabled"),
            "dispatch_swarm_tasks": ("wait",),
        }
        for key in bool_params.get(name, ()):
            if key in args and not isinstance(args[key], bool):
                return invalid(make_error("INVALID_ARGUMENT", f"{key} 必须为布尔值"))

        if name == "get_swarm_task_status" and "wait_seconds" in args:
            seconds = args["wait_seconds"]
            if not isinstance(seconds, int) or isinstance(seconds, bool):
                return invalid(make_error("INVALID_ARGUMENT", "wait_seconds 必须为整数"))

        acquire = name == "manage_territory_lock" and args["action"] == "acquire"
        workspace = None
        if name in ("dispatch_swarm_tasks", "codex_review_changes") or acquire:
            raw_workspace = args.get("workspace_dir")
            workspace = resolve_workspace_directory(raw_workspace)
            if workspace is None:
                return invalid(make_error("INVALID_ARGUMENT", f"workspace_dir 无效或目录不存在: '{raw_workspace}'"))

        if name == "dispatch_swarm_tasks":
            tasks = args.get("tasks")
            if not isinstance(tasks, list) or not tasks:
                return invalid(make_error("INVALID_ARGUMENT", "tasks 必须为非空任务数组"))
            for idx, task in enumerate(tasks):
                err = validate_known_keys(task, {"title", "prompt", "mode", "owned_paths", "acceptance_criteria", "slot_id", "complexity", "resume_session_id"}, f"tasks[{idx}]")
                if err:
                    return invalid(err)
                missing_task = {"title", "prompt"} - set(task)
                if missing_task:
                    return invalid(make_error("INVALID_ARGUMENT", f"tasks[{idx}] 缺少必填参数: {', '.join(sorted(missing_task))}"))
                mode = task.get("mode", "work")
                err = validate_enum(mode, {"work", "resume", "research", "check"}, f"tasks[{idx}].mode")
                if err:
                    return invalid(err)
                owned = task.get("owned_paths")
                if owned is not None and not is_string_list(owned):
                    return invalid(make_error("INVALID_ARGUMENT", f"tasks[{idx}].owned_paths 必须为字符串数组"))
                if mode in ("work", "resume") and not owned:
                    return invalid(make_error("INVALID_ARGUMENT", f"tasks[{idx}] 的 {mode} 模式必须提供非空 owned_paths"))
                if "complexity" in task:
                    err = validate_enum(task["complexity"], {"low", "medium", "high"}, f"tasks[{idx}].complexity")
                    if err:
                        return invalid(err)

        if name == "manage_territory_lock":
            tid = args["task_id"]
            if not isinstance(tid, str) or not tid.strip():
                return invalid(make_error("INVALID_ARGUMENT", "task_id 必须为非空字符串"))
            if acquire and (not is_string_list(args.get("owned_paths")) or not args["owned_paths"]):
                return invalid(make_error("INVALID_ARGUMENT", "owned_paths 必须为非空字符串数组"))

        if name == "app_update_settings":
            if "settings" not in args or not isinstance(args["settings"], dict) or not args["settings"]:
                return invalid(make_error("INVALID_ARGUMENT", "settings 必须为非空字典"))

        if name == "app_run_direct_task":
            if "payload" not in args or not isinstance(args["payload"], dict) or not args["payload"]:
                return invalid(make_error("INVALID_ARGUMENT", "payload 必须为非空字典"))
            payload = args["payload"]
            err = validate_known_keys(payload, {"title", "slot_id", "mode", "workspace_dir", "owned_paths", "prompt", "wait"}, "payload")
            if err:
                return invalid(err)
            if "mode" in payload:
                err = validate_enum(payload["mode"], {"work", "review", "research", "resume", "check"}, "payload.mode")
                if err:
                    return invalid(err)

        if name == "open_swarm_console":
            if "codex_enabled" in args or "service_tier" in args:
                patch = {key: args[key] for key in ("codex_enabled", "service_tier") if key in args}
                op = self.pool.update_settings(patch)
                if not op.get("ok", True):
                    return invalid(make_error("INVALID_ARGUMENT", op.get("error") or "设置更新失败", operation=op))
            if isinstance(args.get("ide_workspaces"), list):
                self.pool.set_ide_workspaces(args["ide_workspaces"], auto_select=not bool(args.get("workspace_dir")))
            if args.get("workspace_dir") or args.get("state_action"):
                op = self.pool.manage_project_state_doc(
                    action=str(args.get("state_action") or "inspect"),
                    workspace_dir=str(args.get("workspace_dir") or self.pool.settings.get("active_workspace_dir") or ""),
                    state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"),
                    overwrite=bool(args.get("overwrite_state", False)),
                )
                if not op.get("ok", True):
                    return self._tool_result(op.get("error") or op.get("message") or "项目账本操作失败", op, is_error=True)
            snap = self.pool.refresh_all_slots() if args.get("refresh_quotas") else self.pool.get_dashboard_snapshot()
            settings = snap["settings"]
            summary = snap["summary"]
            ps = snap.get("project_state") or {}
            runtime = snap.get("server_meta") or {}
            text = (f"蜂群控制台 v{runtime.get('version', PLUGIN_VERSION)}；进程{'已过期' if runtime.get('stale_process') else '正常'}。"
                    f"项目：{settings.get('active_workspace_dir') or '未绑定'}，账本：{ps.get('status_label', '未设置')}；"
                    f"引擎：{'Codex 混合' if settings.get('codex_enabled') else 'Antigravity 原生'} / {settings.get('service_tier')}；"
                    f"账号：{summary.get('connected_slots', 0)}/{summary.get('total_slots', 0)}；"
                    f"活跃任务：{summary.get('active_tasks', 0)}，领地锁：{len(snap.get('locks', []))}。")
            return self._tool_result(text, snap)

        if name == "dispatch_swarm_tasks":
            tasks = args["tasks"]
            if len(tasks) == 1 and bool(args.get("wait", False)):
                task = tasks[0]
                res = self.pool.start_task(
                    title=str(task["title"]), prompt=str(task["prompt"]),
                    workspace_dir=str(workspace), mode=str(task.get("mode") or "work"),
                    owned_paths=task.get("owned_paths"),
                    state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"),
                    acceptance_criteria=str(task.get("acceptance_criteria") or ""),
                    preferred_slot_id=str(task.get("slot_id") or "auto"),
                    resume_session_id=str(task.get("resume_session_id") or ""),
                    complexity=str(task.get("complexity") or "medium"), wait=True,
                )
            else:
                res = self.pool.dispatch_parallel_swarm(tasks, str(workspace), str(args.get("state_doc_path") or "docs/STATE.md"), args.get("wait", False))
            return self._tool_result(json.dumps(res, ensure_ascii=False, indent=2), res, is_error=not res.get("ok", False))

        if name == "codex_review_changes":
            raw_cf = args.get("changed_files")
            cf_list = [x for x in raw_cf if x.strip()] if raw_cf is not None else None
            res = self.pool.start_task(title="IQC 改动终审", prompt=str(args.get("extra_requirements") or ""),
                workspace_dir=str(workspace), mode="review", owned_paths=[],
                state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"), changed_files=cf_list, wait=True)
            return self._tool_result(json.dumps(res, ensure_ascii=False, indent=2), res, is_error=not res.get("ok", False))

        if name == "manage_territory_lock":
            if acquire:
                ok, msg, rec = self.pool.locks.acquire_lock(task_id=tid, worker_name=str(args.get("worker_name") or "native-worker"),
                    engine="native", workspace_dir=str(workspace), owned_paths=args["owned_paths"],
                    state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"))
                res = {"ok": ok, "message": msg, "lock_id": rec.lock_id if rec else None}
            else:
                res = self.pool.locks.audit_and_release(tid)
                if not res.get("found"):
                    return invalid(make_error("INVALID_ARGUMENT", f"未找到对应的活跃文件领地锁: '{tid}'"))
                with self.pool._mutex:
                    if tid in self.pool.tasks:
                        task = self.pool.tasks[tid]
                        task.changed_files = list(res.get("changed_files", []))
                        task.boundary_violations = list(res.get("boundary_violations", []))
                        task.status = "boundary_violation" if task.boundary_violations else "completed"
                        task.finished_at = __import__("time").time()
                        self.pool._save_state()
            return self._tool_result(json.dumps(res, ensure_ascii=False, indent=2), res,
                is_error=not res.get("ok", True) or bool(res.get("boundary_violations")))

        if name == "get_swarm_task_status":
            raw_ids = args.get("task_ids")
            tids = [x for x in raw_ids if x.strip()] if raw_ids is not None else None
            res = self.pool.get_tasks_status(task_ids=tids, wait_seconds=args.get("wait_seconds", 0))
            return self._tool_result(json.dumps(res, ensure_ascii=False, indent=2), res)

        if name == "app_get_dashboard":
            snap = self.pool.get_dashboard_snapshot(known_state_mtime_ns=int(args.get("known_state_mtime_ns") or 0))
            return self._tool_result("ok", snap)
        if name == "app_refresh_all":
            return self._tool_result("refreshed", self.pool.refresh_all_slots())
        if name == "app_update_settings":
            op = self.pool.update_settings(args["settings"])
            snap = self.pool.get_dashboard_snapshot()
            if not op.get("ok", True):
                snap["operation"] = op
            return self._tool_result("updated" if op.get("ok", True) else op.get("error", "更新失败"), snap, is_error=not op.get("ok", True))
        if name == "app_manage_slot":
            act, sid = args["action"], str(args.get("slot_id") or "")
            if act == "add": op = self.pool.add_slot(sid, str(args.get("display_name") or ""))
            elif act == "remove": op = self.pool.remove_slot(sid)
            elif act == "set_default": op = self.pool.set_default_slot(sid)
            elif act == "login": op = self.pool.trigger_slot_login(sid)
            elif act == "login_link": op = self.pool.start_slot_login_link(sid, open_browser=False)
            elif act == "cancel_login": op = self.pool.cancel_slot_login(sid)
            elif act == "logout": op = self.pool.logout_slot(sid)
            elif act == "refresh": op = self.pool.refresh_slot(sid)
            elif act == "fetch_models": op = self.pool.fetch_api_models(slot_id=sid)
            else: op = self.pool.update_slot_model(sid, str(args.get("model") or ""))
            snap = self.pool.get_dashboard_snapshot(); snap["operation"] = op
            return self._tool_result(op.get("message") or op.get("error") or "done", snap, is_error=not op.get("ok", False))
        if name == "app_fetch_api_models":
            op = self.pool.fetch_api_models(base_url=str(args.get("base_url") or ""), api_key=str(args.get("api_key") or ""), auth_mode=str(args.get("auth_mode") or "custom_api"), slot_id=str(args.get("slot_id") or ""))
        elif name == "app_save_api_slot":
            models = args.get("available_models")
            op = self.pool.save_api_slot(slot_id=str(args.get("slot_id") or ""), display_name=str(args.get("display_name") or ""), auth_mode=str(args.get("auth_mode") or "custom_api"), api_base_url=str(args.get("api_base_url") or ""), api_key=str(args.get("api_key") or ""), api_model=str(args.get("api_model") or ""), available_models=models)
        elif name == "app_run_direct_task":
            p = args["payload"]
            mode = str(p.get("mode") or "check")
            raw_owned = p.get("owned_paths")
            owned = [x.strip() for x in raw_owned.split(",") if x.strip()] if isinstance(raw_owned, str) else raw_owned
            op = self.pool.start_task(title=str(p.get("title") or f"面板直连-{mode}"), prompt=str(p.get("prompt") or "只回复这一句: GPT 已接通"), workspace_dir=p.get("workspace_dir", ""), mode=mode, owned_paths=owned, preferred_slot_id=str(p.get("slot_id") or "auto"), wait=bool(p.get("wait", mode == "check")))
        elif name == "app_manage_task_or_lock":
            act, tid = args["action"], str(args.get("target_id") or "")
            if act == "cancel_task": op = self.pool.cancel_task(tid)
            elif act == "release_lock": op = {"ok": self.pool.locks.force_release(tid)}
            else: op = {"ok": True, "cleared": self.pool.locks.clear_all_locks()}
        else:
            op = self.pool.manage_project_state_doc(action=args["action"], workspace_dir=str(args.get("workspace_dir") or ""), state_doc_path=str(args.get("state_doc_path") or ""), overwrite=bool(args.get("overwrite", False)))
        snap = self.pool.get_dashboard_snapshot()
        snap["operation"] = op
        return self._tool_result(op.get("message") or op.get("error") or "ok", snap, is_error=not op.get("ok", True))

    @staticmethod
    def _tool_result(text: str, structured: Dict[str, Any], is_error: bool = False) -> Dict[str, Any]:
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": structured,
            "isError": is_error,
        }


# ---------------- MCP Stdio JSON-RPC Transport ----------------


class StdioMcpServer:
    def __init__(self, dispatcher: SwarmMcpDispatcher) -> None:
        self.dispatcher = dispatcher
        self.client_supports_ui = True
        self.client_supports_roots = False
        self._server_req_seq = 1
        self._pending_lock = threading.Lock()
        self._pending_client_reqs: Dict[Any, Dict[str, Any]] = {}
        self._write_lock = threading.Lock()
        self._use_content_length = False
        self._rpc_pool = concurrent.futures.ThreadPoolExecutor(max_workers=16, thread_name_prefix="mcp-rpc")

    def serve_forever(self) -> None:
        stdin_buf = sys.stdin.buffer
        while True:
            first_line = stdin_buf.readline()
            if not first_line:
                break
            stripped = first_line.strip()
            if not stripped:
                continue

            if stripped.lower().startswith(b"content-length:"):
                self._use_content_length = True
                length = int(stripped.split(b":", 1)[1].strip())
                while True:
                    hdr = stdin_buf.readline()
                    if not hdr or hdr in (b"\r\n", b"\n"):
                        break
                body = stdin_buf.read(length)
                if not body:
                    break
                raw_text = body.decode("utf-8", errors="replace")
            else:
                raw_text = stripped.decode("utf-8", errors="replace")
            self._handle_raw(raw_text)

    def _send(self, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        with self._write_lock:
            out = sys.stdout.buffer
            if self._use_content_length:
                out.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii"))
                out.write(raw)
            else:
                out.write(raw + b"\n")
            out.flush()

    def _call_client(
        self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 5.0
    ) -> Optional[Dict[str, Any]]:
        event = threading.Event()
        pending: Dict[str, Any] = {"event": event}
        with self._pending_lock:
            cid = f"srv-{self._server_req_seq}"
            self._server_req_seq += 1
            self._pending_client_reqs[cid] = pending
        try:
            self._send({"jsonrpc": "2.0", "id": cid, "method": method, "params": params or {}})
            if not event.wait(timeout) or pending.get("error") is not None:
                return None
            result = pending.get("result")
            return result if isinstance(result, dict) else None
        except Exception:
            return None
        finally:
            with self._pending_lock:
                self._pending_client_reqs.pop(cid, None)

    def _request_client_roots(self) -> None:
        try:
            res = self._call_client("roots/list", {}, timeout=5.0)
            roots = res.get("roots") if res else None
            if not isinstance(roots, list):
                return
            paths = []
            for root in roots:
                uri = root.get("uri") if isinstance(root, dict) else None
                if isinstance(uri, str):
                    path = _file_uri_to_local_path(uri)
                    if path:
                        paths.append(path)
            pool = self.dispatcher.pool
            if hasattr(pool, "set_ide_workspaces"):
                pool.set_ide_workspaces(paths, auto_select=True)
        except Exception:
            return

    def _handle_raw(self, raw_str: str) -> None:
        try:
            msg = json.loads(raw_str)
        except Exception:
            return
        if not isinstance(msg, dict):
            return

        req_id = msg.get("id")
        if req_id is not None and "method" not in msg:
            if isinstance(req_id, str):
                with self._pending_lock:
                    pending = self._pending_client_reqs.pop(req_id, None)
                    if pending is not None:
                        pending["result"] = msg.get("result")
                        pending["error"] = msg.get("error")
                        pending["event"].set()
            return

        method = msg.get("method", "")
        if req_id is None:
            if (
                (method == "notifications/initialized" and self.client_supports_roots)
                or method == "notifications/roots/list_changed"
            ):
                self._rpc_pool.submit(self._request_client_roots)
            return

        params = msg.get("params") or {}
        if method == "initialize":
            self._handle_request(req_id, method, params)
        else:
            # Keep the reader free to receive responses even while RPC workers are waiting on the client.
            self._rpc_pool.submit(self._handle_request, req_id, method, params)

    def _handle_request(self, req_id: Any, method: str, params: Dict[str, Any]) -> None:
        try:
            if method == "initialize":
                caps = params.get("capabilities") or {}
                if caps.get("roots") is not None:
                    self.client_supports_roots = True
                exts = caps.get("extensions") or {}
                if caps and "io.modelcontextprotocol/ui" not in exts:
                    # Keep true by default in Antigravity App, only hide app-only tools if explicitly plain CLI
                    self.client_supports_ui = True
                result = {
                    "protocolVersion": params.get("protocolVersion") or "2025-06-18",
                    "serverInfo": {"name": "swarm-company-hub", "version": PLUGIN_VERSION},
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "extensions": {
                            "io.modelcontextprotocol/ui": {
                                "mimeTypes": [APP_MIME_TYPE],
                            }
                        },
                    },
                }
                self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

            elif method == "ping":
                self._send({"jsonrpc": "2.0", "id": req_id, "result": {}})

            elif method == "tools/list":
                tools = self.dispatcher.list_tools(client_supports_ui=self.client_supports_ui)
                self._send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}})

            elif method == "tools/call":
                tname = str(params.get("name") or "")
                targs = dict(params.get("arguments") or {})
                res = self.dispatcher.call_tool(tname, targs)
                self._send({"jsonrpc": "2.0", "id": req_id, "result": res})

            elif method == "resources/list":
                resources = [
                    {
                        "uri": APP_RESOURCE_URI,
                        "name": "GPT 蜂群与多账号控制台",
                        "description": "多账号 CODEX_HOME 池化监控、可选外部引擎开关与文件领地锁实时面板",
                        "mimeType": APP_MIME_TYPE,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
                self._send({"jsonrpc": "2.0", "id": req_id, "result": {"resources": resources}})

            elif method == "resources/templates/list":
                self._send({"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}})

            elif method == "resources/read":
                uri = str(params.get("uri") or "")
                if uri == APP_RESOURCE_URI:
                    html = self.dispatcher.read_ui_html()
                    self._send(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "result": {
                                "contents": [
                                    {
                                        "uri": APP_RESOURCE_URI,
                                        "mimeType": APP_MIME_TYPE,
                                        "text": html,
                                    }
                                ]
                            },
                        }
                    )
                else:
                    self._send(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32602, "message": f"Unknown resource URI: {uri}"},
                        }
                    )

            else:
                self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not supported: {method}"},
                    }
                )
        except Exception as exc:
            self._send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(exc)},
                }
            )


# ---------------- Standalone Local Browser Console Mode ----------------


def run_standalone_http(dispatcher: SwarmMcpDispatcher, port: int, open_browser: bool = True) -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if self.path in ("/", "/index.html", "/console.html"):
                body = dispatcher.read_ui_html().encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            if self.path == "/api/tool":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace")
                req = json.loads(raw) if raw else {}
                res = dispatcher.call_tool(str(req.get("name") or ""), dict(req.get("arguments") or {}))
                out = json.dumps(res, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            else:
                self.send_error(404)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{port}"
    print(f"[Swarm Company Console] 独立本地控制台已启动: {url}", flush=True)
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.server_close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Swarm Company Hub MCP Server & Console")
    parser.add_argument("--standalone-http", type=int, default=0, help="在指定本地端口启动浏览器可视化控制台")
    parser.add_argument("--no-browser", action="store_true", help="独立 HTTP 模式下不自动弹出浏览器")
    parser.add_argument("--self-test", action="store_true", help="运行服务端模块自检并退出")
    args = parser.parse_args()

    pool = CodexSwarmPool(resolve_data_dir())
    dispatcher = SwarmMcpDispatcher(pool)

    if args.self_test:
        snap = dispatcher.call_tool("open_swarm_console", {"refresh_quotas": False})
        print(json.dumps(snap["structuredContent"]["summary"], ensure_ascii=False))
        return

    if args.standalone_http > 0:
        pool.refresh_all_slots()
        run_standalone_http(dispatcher, args.standalone_http, open_browser=not args.no_browser)
        return

    # Refresh builtin slot asynchronously in background so MCP startup is instantaneous (<30ms)
    threading.Thread(target=pool.refresh_all_slots, daemon=True).start()
    StdioMcpServer(dispatcher).serve_forever()


if __name__ == "__main__":
    main()
