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


def resolve_data_dir() -> Path:
    raw = os.environ.get("SWARM_DATA_DIR", "").strip()
    if raw and "${" not in raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".gemini" / "swarm-company-data").resolve()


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
        model_tools: List[Dict[str, Any]] = [
            {
                "name": "open_swarm_console",
                "description": "打开『GPT 蜂群与多账号控制台』可视化面板，并读取当前多账号配额池、可选 Codex 引擎开关状态、活跃任务与文件领地锁汇总。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "refresh_quotas": {
                            "type": "boolean",
                            "description": "是否立即向本机各 CODEX_HOME 槽位轮询刷新最新 7 天周配额。",
                        },
                        "workspace_dir": {
                            "type": "string",
                            "description": "可选：直接绑定目标项目根目录绝对路径并自动抓取其 docs/STATE.md 状态账本",
                        },
                        "ide_workspaces": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "IDE 当前打开的工作区目录路径列表。",
                        },
                    },
                },
                "_meta": PANE_META,
            },
            {
                "name": "sync_project_workspace",
                "description": "将蜂群控制台绑定到指定项目根目录绝对路径，并自动抓取/检查其 docs/STATE.md 项目状态账本（action=scan_init 时可扫描代码库初始化骨架）。当用户在聊天中提供目标项目文件夹位置时，总指挥应优先调用本工具双向同步控制台与账本。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace_dir": {"type": "string"},
                        "ide_workspaces": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "IDE 当前打开的工作区目录路径列表。省略 workspace_dir 时使用同步后的当前绑定目录。",
                        },
                        "action": {"type": "string", "enum": ["inspect", "scan_init"], "default": "inspect"},
                        "state_doc_path": {"type": "string", "default": "docs/STATE.md"},
                        "overwrite": {"type": "boolean", "default": False},
                    },
                },
            },
            {
                "name": "set_codex_swarm_mode",
                "description": "切换是否启用外部 GPT/Codex 蜂群（可选功能开关），或调整全局推理速度档位（fast/ultrafast/default）。关闭后所有派单将自动走纯 Antigravity 原生子代理 + 文件领地锁模式。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "codex_enabled": {
                            "type": "boolean",
                            "description": "true = 启用本机多账号 Codex 混合蜂群；false = 关闭外部 GPT 调用，使用纯 Antigravity 原生蜂群。",
                        },
                        "service_tier": {
                            "type": "string",
                            "enum": ["fast", "ultrafast", "default"],
                            "description": "可选：更新全局默认速度档位（fast 对应 priority 优先通道）。",
                        },
                    },
                    "required": ["codex_enabled"],
                },
            },
            {
                "name": "dispatch_swarm_tasks",
                "description": "总指挥核心派单工具：校验并锁定每个工蜂的专属文件领地（owned_paths，严禁重叠或触碰 STATE.md），自动读取只读 STATE.md 契约并并行派发施工任务。若开启了 Codex 开关则自动按剩余周配额负载均衡到多账号池；若关闭了开关则返回纯原生子代理执行包。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace_dir": {
                            "type": "string",
                            "description": "项目根目录绝对路径。",
                        },
                        "state_doc_path": {
                            "type": "string",
                            "description": "项目唯一状态主文档相对路径（默认 docs/STATE.md，对工蜂严格只读）。",
                        },
                        "wait": {
                            "type": "boolean",
                            "description": "默认 false（推荐：异步秒回 task_ids 与零 Token 本地等待命令 wait_command，由总指挥后台运行等待唤醒，避免烧主对话 Token 或超时）。",
                        },
                        "tasks": {
                            "type": "array",
                            "description": "互不重叠的并行施工任务列表。",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "title": {"type": "string", "description": "工蜂任务简称"},
                                    "prompt": {"type": "string", "description": "经转译后的明确任务要求与接口边界"},
                                    "owned_paths": {
                                        "type": "array",
                                        "items": {"type": "string"},
                                        "description": "该工蜂唯一允许写入的文件或子目录相对路径列表（必填，严禁工蜂间重叠）",
                                    },
                                    "acceptance_criteria": {"type": "string", "description": "可验证的完成标准"},
                                    "slot_id": {"type": "string", "description": "可选：指定账号槽位 ID，默认 auto"},
                                    "complexity": {
                                        "type": "string",
                                        "enum": ["low", "medium", "high"],
                                        "description": "可选：任务复杂度（auto 省额模式下，常规填 medium，核心复杂逻辑填 high）",
                                    },
                                },
                                "required": ["title", "prompt", "owned_paths"],
                            },
                        },
                    },
                    "required": ["workspace_dir", "tasks"],
                },
            },
            {
                "name": "codex_run_single_task",
                "description": "向 GPT/Codex 派发单个施工（work）、按会话追加返工（resume）、联网查资料（research）或连通性自检（check）任务。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "mode": {
                            "type": "string",
                            "enum": ["work", "resume", "research", "check"],
                            "description": "任务模式。",
                        },
                        "workspace_dir": {"type": "string", "description": "工作区目录绝对路径"},
                        "prompt": {"type": "string", "description": "任务指令"},
                        "owned_paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "work/resume 模式下必填的专属可写文件或目录列表",
                        },
                        "resume_session_id": {"type": "string", "description": "resume 模式下的原会话 ID"},
                        "complexity": {
                            "type": "string",
                            "enum": ["low", "medium", "high"],
                            "description": "可选：任务复杂度（auto 省额模式下自动匹配思考强度）",
                        },
                        "state_doc_path": {"type": "string", "description": "默认 docs/STATE.md"},
                        "wait": {"type": "boolean", "description": "默认 true"},
                    },
                    "required": ["title", "mode", "workspace_dir", "prompt"],
                },
            },
            {
                "name": "codex_review_changes",
                "description": "调用只读模式的推理模型（如 Sol）对当前 Git 工作区改动进行两级终审（区分【挡上线】与【建议】），严禁修改代码。若关闭了 Codex 开关，请直接委派内置 iqc-auditor 子代理。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "workspace_dir": {"type": "string", "description": "Git 仓库工作区绝对路径"},
                        "extra_requirements": {"type": "string", "description": "补充验收重点"},
                        "changed_files": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选：本次改动文件清单，传入后执行增量终审以节省 Token",
                        },
                        "state_doc_path": {"type": "string", "description": "默认 docs/STATE.md"},
                    },
                    "required": ["workspace_dir"],
                },
            },
            {
                "name": "acquire_territory_lock",
                "description": "为纯 Antigravity 原生子代理手动申请专属文件领地锁（防止多个原生子代理互踩文件或误改 STATE.md）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string", "description": "自定义任务标识，如 native-auth"},
                        "worker_name": {"type": "string", "description": "子代理名称"},
                        "workspace_dir": {"type": "string"},
                        "owned_paths": {"type": "array", "items": {"type": "string"}},
                        "state_doc_path": {"type": "string"},
                    },
                    "required": ["task_id", "worker_name", "workspace_dir", "owned_paths"],
                },
            },
            {
                "name": "verify_and_release_lock",
                "description": "子代理完工后审计实际改动文件是否越出领地或篡改 STATE.md，并释放文件领地锁。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string", "description": "申请锁时使用的 task_id"},
                    },
                    "required": ["task_id"],
                },
            },
            {
                "name": "get_swarm_task_status",
                "description": "查询后台并行运行中的蜂群任务状态与最终结果（可设置 wait_seconds 最多 100 秒安全等待，避免触发 MCP 3 分钟超时）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "task_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选：要查询的任务 ID 列表，留空返回最近任务",
                        },
                        "wait_seconds": {
                            "type": "integer",
                            "description": "可选：安全等待秒数（0-100，默认 0 立即返回）",
                        },
                    },
                },
            },
        ]

        app_tools: List[Dict[str, Any]] = [
            {
                "name": "app_get_dashboard",
                "description": "UI internal: get live dashboard state.",
                "inputSchema": {"type": "object", "properties": {}},
                "_meta": APP_ONLY_META,
            },
            {
                "name": "app_refresh_all",
                "description": "UI internal: refresh all CODEX_HOME quotas.",
                "inputSchema": {"type": "object", "properties": {}},
                "_meta": APP_ONLY_META,
            },
            {
                "name": "app_update_settings",
                "description": "UI internal: update global swarm settings.",
                "inputSchema": {"type": "object", "properties": {"settings": {"type": "object"}}},
                "_meta": APP_ONLY_META,
            },
            {
                "name": "app_manage_slot",
                "description": "UI internal: add, remove, login, logout, fetch_models, update_model, or set default slot.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string"},
                        "slot_id": {"type": "string"},
                        "display_name": {"type": "string"},
                        "model": {"type": "string"},
                    },
                    "required": ["action"],
                },
                "_meta": APP_ONLY_META,
            },
            {
                "name": "app_fetch_api_models",
                "description": "UI internal: fetch available models from official OpenAI API or third-party OpenAI-compatible API.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "auth_mode": {"type": "string"},
                        "base_url": {"type": "string"},
                        "api_key": {"type": "string"},
                        "slot_id": {"type": "string"},
                    },
                },
                "_meta": APP_ONLY_META,
            },
            {
                "name": "app_save_api_slot",
                "description": "UI internal: create or update an official API or third-party API slot.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "slot_id": {"type": "string"},
                        "display_name": {"type": "string"},
                        "auth_mode": {"type": "string"},
                        "api_base_url": {"type": "string"},
                        "api_key": {"type": "string"},
                        "api_model": {"type": "string"},
                        "available_models": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["slot_id"],
                },
                "_meta": APP_ONLY_META,
            },
            {
                "name": "app_run_direct_task",
                "description": "UI internal: trigger direct check or task from console tab 2.",
                "inputSchema": {"type": "object", "properties": {"payload": {"type": "object"}}},
                "_meta": APP_ONLY_META,
            },
            {
                "name": "app_manage_task_or_lock",
                "description": "UI internal: cancel running task or release territory lock.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"action": {"type": "string"}, "target_id": {"type": "string"}},
                    "required": ["action"],
                },
                "_meta": APP_ONLY_META,
            },
            {
                "name": "app_manage_state_doc",
                "description": "UI internal: manage project directories and docs/STATE.md via inspect/scan_init/pick_folder/clear/remove_recent.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string"},
                        "workspace_dir": {"type": "string"},
                        "state_doc_path": {"type": "string"},
                        "overwrite": {"type": "boolean"},
                    },
                    "required": ["action"],
                },
                "_meta": APP_ONLY_META,
            },
        ]

        return model_tools + app_tools if client_supports_ui else model_tools

    def call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        args = args or {}

        if name in ("open_swarm_console", "sync_project_workspace"):
            ide_ws = args.get("ide_workspaces")
            if isinstance(ide_ws, list) and ide_ws and hasattr(self.pool, "set_ide_workspaces"):
                self.pool.set_ide_workspaces(ide_ws, auto_select=not bool(args.get("workspace_dir")))

        if name == "open_swarm_console":
            if args.get("workspace_dir"):
                self.pool.manage_project_state_doc(action="inspect", workspace_dir=str(args["workspace_dir"]))
            snap = (
                self.pool.refresh_all_slots()
                if args.get("refresh_quotas")
                else self.pool.get_dashboard_snapshot()
            )
            active_ws = snap["settings"].get("active_workspace_dir", "")
            ps = snap["project_state"]
            mode_str = "已启用（混合 Gemini + Codex 多号蜂群）" if snap["settings"]["codex_enabled"] else "已关闭（纯 Antigravity 原生蜂群）"
            text = (
                f"GPT 蜂群与多账号控制台已就绪。\n"
                f"- 当前绑定项目：{active_ws or '未绑定'}（账本：{ps.get('status_label', '未设置')}）\n"
                f"- Codex 外部蜂群开关：{mode_str}\n"
                f"- 已连接 ChatGPT 账号：{snap['summary']['connected_slots']}/{snap['summary']['total_slots']}\n"
                f"- 当前活跃任务：{snap['summary']['active_tasks']} | 持有领地锁：{len(snap['locks'])}\n"
                f"- 全局速度档位：{snap['settings']['service_tier']}"
            )
            if snap.get("ide_workspaces"):
                text += f"\n- IDE 已打开工作区：{'、'.join(snap['ide_workspaces'])}"
            return self._tool_result(text, snap)

        if name == "sync_project_workspace":
            target_ws = str(args.get("workspace_dir") or "").strip() or str(
                self.pool.settings.get("active_workspace_dir") or ""
            )
            op = self.pool.manage_project_state_doc(
                action=str(args.get("action") or "inspect"),
                workspace_dir=target_ws,
                state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"),
                overwrite=bool(args.get("overwrite", False)),
            )
            snap = self.pool.get_dashboard_snapshot()
            text = (
                f"项目目录同步结果\n"
                f"- 目录：{op.get('workspace_dir') or target_ws or '未绑定'}\n"
                f"- 账本状态：{op.get('status_label', '未设置')}\n"
                f"- 活跃区字数：{op.get('active_chars', 0)}"
            )
            if op.get("error"):
                text += f"\n- 错误信息：{op['error']}"
            elif op.get("preview"):
                text += f"\n\n账本活跃区片段\n{op['preview']}"
            elif op.get("message"):
                text += f"\n{op['message']}"
            return self._tool_result(
                text,
                {
                    "operation": op,
                    "project_state": snap["project_state"],
                    "active_workspace_dir": snap["settings"].get("active_workspace_dir", ""),
                    "recent_workspaces": snap["settings"].get("recent_workspaces", []),
                    "ide_workspaces": snap.get("ide_workspaces", []),
                },
                is_error=not op.get("ok", True),
            )

        if name == "set_codex_swarm_mode":
            patch: Dict[str, Any] = {"codex_enabled": bool(args.get("codex_enabled", True))}
            if "service_tier" in args and args["service_tier"]:
                patch["service_tier"] = str(args["service_tier"])
            res = self.pool.update_settings(patch)
            enabled = res["settings"]["codex_enabled"]
            msg = (
                "已开启 Codex 外部蜂群模式：后续 `dispatch_swarm_tasks` 将按剩余周配额自动分发至本机多账号池执行。"
                if enabled
                else "已关闭 Codex 外部蜂群模式：后续任务不调用 GPT，自动切换为『文件领地锁 + Antigravity 原生子代理 + IQC 只读巡检』。"
            )
            return self._tool_result(msg, self.pool.get_dashboard_snapshot())

        if name == "dispatch_swarm_tasks":
            res = self.pool.dispatch_parallel_swarm(
                tasks=list(args.get("tasks") or []),
                workspace_dir=str(args.get("workspace_dir") or "."),
                state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"),
                wait=bool(args.get("wait", False)),
            )
            return self._tool_result(json.dumps(res, ensure_ascii=False, indent=2), res, is_error=not res.get("ok", False))

        if name == "codex_run_single_task":
            mode = str(args.get("mode") or "work")
            owned = list(args.get("owned_paths") or [])
            res = self.pool.start_task(
                title=str(args.get("title") or f"单点任务-{mode}"),
                prompt=str(args.get("prompt") or ""),
                workspace_dir=str(args.get("workspace_dir") or "."),
                mode=mode,
                owned_paths=owned,
                state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"),
                resume_session_id=str(args.get("resume_session_id") or ""),
                complexity=str(args.get("complexity") or "medium"),
                wait=bool(args.get("wait", True)),
            )
            return self._tool_result(json.dumps(res, ensure_ascii=False, indent=2), res, is_error=not res.get("ok", False))

        if name == "codex_review_changes":
            raw_cf = args.get("changed_files")
            cf_list = [str(x) for x in raw_cf if str(x).strip()] if isinstance(raw_cf, list) else None
            res = self.pool.start_task(
                title="IQC 改动终审",
                prompt=str(args.get("extra_requirements") or ""),
                workspace_dir=str(args.get("workspace_dir") or "."),
                mode="review",
                owned_paths=[],
                state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"),
                changed_files=cf_list,
                wait=True,
            )
            return self._tool_result(json.dumps(res, ensure_ascii=False, indent=2), res, is_error=not res.get("ok", False))

        if name == "acquire_territory_lock":
            ok, msg, rec = self.pool.locks.acquire_lock(
                task_id=str(args.get("task_id") or "native-task"),
                worker_name=str(args.get("worker_name") or "native-worker"),
                engine="native",
                workspace_dir=str(args.get("workspace_dir") or "."),
                owned_paths=list(args.get("owned_paths") or []),
                state_doc_path=str(args.get("state_doc_path") or "docs/STATE.md"),
            )
            payload = {"ok": ok, "message": msg, "lock_id": rec.lock_id if rec else None}
            return self._tool_result(json.dumps(payload, ensure_ascii=False, indent=2), payload, is_error=not ok)

        if name == "verify_and_release_lock":
            tid = str(args.get("task_id") or "")
            audit = self.pool.locks.audit_and_release(tid)
            with self.pool._mutex:
                if tid in self.pool.tasks:
                    t = self.pool.tasks[tid]
                    t.changed_files = list(audit.get("changed_files", []))
                    t.boundary_violations = list(audit.get("boundary_violations", []))
                    t.status = "boundary_violation" if t.boundary_violations else "completed"
                    t.finished_at = __import__("time").time()
                    self.pool._save_state()
            has_violation = bool(audit.get("boundary_violations"))
            return self._tool_result(json.dumps(audit, ensure_ascii=False, indent=2), audit, is_error=has_violation)

        if name == "get_swarm_task_status":
            raw_ids = args.get("task_ids")
            tids = [str(x) for x in raw_ids if str(x).strip()] if isinstance(raw_ids, list) else None
            res = self.pool.get_tasks_status(task_ids=tids, wait_seconds=int(args.get("wait_seconds") or 0))
            return self._tool_result(json.dumps(res, ensure_ascii=False, indent=2), res)

        # -------- UI App-Only Tools --------
        if name == "app_get_dashboard":
            snap = self.pool.get_dashboard_snapshot()
            return self._tool_result("ok", snap)

        if name == "app_refresh_all":
            snap = self.pool.refresh_all_slots()
            return self._tool_result("refreshed", snap)

        if name == "app_update_settings":
            patch = dict(args.get("settings") or {})
            self.pool.update_settings(patch)
            snap = self.pool.get_dashboard_snapshot()
            return self._tool_result("updated", snap)

        if name == "app_manage_slot":
            act = str(args.get("action") or "")
            sid = str(args.get("slot_id") or "")
            if act == "add":
                op = self.pool.add_slot(sid, str(args.get("display_name") or ""))
            elif act == "remove":
                op = self.pool.remove_slot(sid)
            elif act == "set_default":
                op = self.pool.set_default_slot(sid)
            elif act == "login":
                op = self.pool.trigger_slot_login(sid)
            elif act == "login_link":
                op = self.pool.start_slot_login_link(sid, open_browser=False)
            elif act == "cancel_login":
                op = self.pool.cancel_slot_login(sid)
            elif act == "logout":
                op = self.pool.logout_slot(sid)
            elif act == "refresh":
                op = self.pool.refresh_slot(sid)
            elif act == "fetch_models":
                op = self.pool.fetch_api_models(slot_id=sid)
            elif act == "update_model":
                op = self.pool.update_slot_model(sid, str(args.get("model") or ""))
            else:
                op = {"ok": False, "error": f"未知槽位操作: {act}"}
            snap = self.pool.get_dashboard_snapshot()
            snap["operation"] = op
            return self._tool_result(op.get("message") or op.get("error") or "done", snap, is_error=not op.get("ok", False))

        if name == "app_fetch_api_models":
            op = self.pool.fetch_api_models(
                base_url=str(args.get("base_url") or ""),
                api_key=str(args.get("api_key") or ""),
                auth_mode=str(args.get("auth_mode") or "custom_api"),
                slot_id=str(args.get("slot_id") or ""),
            )
            snap = self.pool.get_dashboard_snapshot()
            snap["operation"] = op
            return self._tool_result(op.get("message") or op.get("error") or "done", snap, is_error=not op.get("ok", False))

        if name == "app_save_api_slot":
            raw_models = args.get("available_models")
            models_arg = list(raw_models) if isinstance(raw_models, list) else None
            op = self.pool.save_api_slot(
                slot_id=str(args.get("slot_id") or ""),
                display_name=str(args.get("display_name") or ""),
                auth_mode=str(args.get("auth_mode") or "custom_api"),
                api_base_url=str(args.get("api_base_url") or ""),
                api_key=str(args.get("api_key") or ""),
                api_model=str(args.get("api_model") or ""),
                available_models=models_arg,
            )
            snap = self.pool.get_dashboard_snapshot()
            snap["operation"] = op
            return self._tool_result(op.get("message") or op.get("error") or "done", snap, is_error=not op.get("ok", False))

        if name == "app_run_direct_task":
            p = dict(args.get("payload") or {})
            mode = str(p.get("mode") or "check")
            raw_owned = str(p.get("owned_paths") or "").strip()
            owned = [x.strip() for x in raw_owned.split(",") if x.strip()] if raw_owned else []
            op = self.pool.start_task(
                title=str(p.get("title") or f"面板直连-{mode}"),
                prompt=str(p.get("prompt") or "只回复这一句: GPT 已接通"),
                workspace_dir=str(p.get("workspace_dir") or os.getcwd()),
                mode=mode,
                owned_paths=owned,
                preferred_slot_id=str(p.get("slot_id") or "auto"),
                wait=bool(p.get("wait", mode == "check")),
            )
            snap = self.pool.get_dashboard_snapshot()
            snap["operation"] = op
            return self._tool_result("task_submitted", snap, is_error=not op.get("ok", False))

        if name == "app_manage_task_or_lock":
            act = str(args.get("action") or "")
            tid = str(args.get("target_id") or "")
            if act == "cancel_task":
                op = self.pool.cancel_task(tid)
            elif act == "release_lock":
                released = self.pool.locks.force_release(tid)
                op = {"ok": released}
            elif act == "clear_locks":
                cnt = self.pool.locks.clear_all_locks()
                op = {"ok": True, "cleared": cnt}
            else:
                op = {"ok": False, "error": f"未知操作: {act}"}
            snap = self.pool.get_dashboard_snapshot()
            snap["operation"] = op
            return self._tool_result("ok", snap)

        if name == "app_manage_state_doc":
            act = str(args.get("action") or "inspect")
            op = self.pool.manage_project_state_doc(
                action=act,
                workspace_dir=str(args.get("workspace_dir") or ""),
                state_doc_path=str(args.get("state_doc_path") or ""),
                overwrite=bool(args.get("overwrite", False)),
            )
            snap = self.pool.get_dashboard_snapshot()
            snap["operation"] = op
            return self._tool_result(op.get("message") or op.get("error") or "ok", snap, is_error=not op.get("ok", True))

        return self._tool_result(f"未知工具: {name}", {"error": f"Unknown tool: {name}"}, is_error=True)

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
                    "serverInfo": {"name": "swarm-company-hub", "version": "1.3.1"},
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
