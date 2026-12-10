#!/usr/bin/env python3
"""
Project State Ledger (`docs/STATE.md`) Inspector, Codebase Skeleton Scanner,
and Pre-Dispatch Gatekeeper for `swarm-company-hub`.

Pure Python standard library, zero external dependencies.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

from prompt_compiler import ARCHIVE_SPLIT_RE


_FOLDER_PICKER_LOCK = threading.Lock()
_ASYNC_FOLDER_PICK_LOCK = threading.Lock()
_ASYNC_FOLDER_PICK_STATE: Dict[str, Any] = {
    "picking": False,
    "pick_id": "",
    "done": False,
    "result": None,
}
_STATE_META_CACHE: Dict[str, Tuple[int, Dict[str, Any]]] = {}
_STATE_META_CACHE_LOCK = threading.Lock()


def pick_workspace_directory(initial_dir: str = "", title: str = "选择目标项目文件夹") -> Dict[str, Any]:
    """Open a native folder picker in a child process, with platform fallbacks."""
    if not _FOLDER_PICKER_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "busy": True,
            "selected": False,
            "cancelled": False,
            "workspace_dir": "",
            "error": "已有文件夹选择窗口正在打开，请先完成或关闭当前选择框",
        }
    try:
        init_dir = ""
        if initial_dir:
            candidate = Path(initial_dir).expanduser()
            if candidate.is_dir():
                init_dir = str(candidate.resolve())

        def run_picker(args: List[str], env: Dict[str, str] | None = None) -> subprocess.CompletedProcess:
            options: Dict[str, Any] = {
                "capture_output": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 180,
            }
            if sys.platform == "win32":
                options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if env is not None:
                options["env"] = env
            return subprocess.run(args, **options)

        tk_script = '''
import sys
import tkinter as tk
from tkinter import filedialog

sys.stdout.reconfigure(encoding="utf-8")
title, init_dir = sys.argv[1], sys.argv[2]
root = tk.Tk()
try:
    root.overrideredirect(True)
    root.geometry("1x1+480+320")
    root.attributes("-alpha", 0.01)
    root.attributes("-topmost", True)
    root.deiconify()
    root.lift()
    root.focus_force()
    root.update()
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.user32.SetForegroundWindow(root.winfo_id())
        except Exception:
            pass
    chosen = filedialog.askdirectory(
        parent=root, title=title, initialdir=init_dir or None, mustexist=True
    )
finally:
    root.destroy()
print("PICKED:" + (chosen if isinstance(chosen, str) else ""), flush=True)
'''
        prefix = "PICKED:"
        try:
            result = run_picker([sys.executable, "-B", "-c", tk_script, title, init_dir])
        except OSError:
            result = None

        if result is None or result.returncode != 0:
            if sys.platform == "win32":
                ps_script = '''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$owner = New-Object System.Windows.Forms.Form
try {
    $owner.TopMost = $true
    $owner.ShowInTaskbar = $false
    $owner.FormBorderStyle = 'None'
    $owner.Width = 1
    $owner.Height = 1
    $owner.Opacity = 0.01
    $owner.StartPosition = 'CenterScreen'
    $owner.Show()
    $owner.Activate()
    $dialog.SelectedPath = $env:SWARM_PICKER_INITIAL_DIR
    $dialog.Description = $env:SWARM_PICKER_TITLE
    $dialog.ShowNewFolderButton = $false
    $chosen = ''
    if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
        $chosen = $dialog.SelectedPath
    }
    [Console]::WriteLine('PICKED:' + $chosen)
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}
'''
                picker_env = dict(os.environ)
                picker_env["SWARM_PICKER_TITLE"] = title
                picker_env["SWARM_PICKER_INITIAL_DIR"] = init_dir
                result = run_picker(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA",
                     "-WindowStyle", "Hidden", "-Command", ps_script],
                    env=picker_env,
                )
            elif sys.platform == "darwin":
                apple_script = '''
on run argv
    try
        if item 2 of argv is "" then
            return POSIX path of (choose folder with prompt (item 1 of argv))
        else
            return POSIX path of (choose folder with prompt (item 1 of argv) default location (POSIX file (item 2 of argv)))
        end if
    on error number -128
        return ""
    end try
end run
'''
                prefix = ""
                result = run_picker(["osascript", "-e", apple_script, title, init_dir])
            else:
                prefix = ""
                if shutil.which("zenity"):
                    args = ["zenity", "--file-selection", "--directory", "--title", title]
                    if init_dir:
                        args.extend(["--filename", os.path.join(init_dir, "")])
                elif shutil.which("kdialog"):
                    args = ["kdialog", "--getexistingdirectory", init_dir, "--title", title]
                else:
                    raise RuntimeError("无法打开文件夹选择窗口：tkinter 不可用，且未找到 zenity 或 kdialog")
                result = run_picker(args)
                # Both Linux dialogs use status 1 for user cancellation.
                if result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
                    result = subprocess.CompletedProcess(args, 0, "", result.stderr)

        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or f"文件夹选择进程退出码: {result.returncode}")
        output = result.stdout
        if prefix:
            marker = output.find(prefix)
            if marker < 0:
                raise RuntimeError("文件夹选择进程未返回有效结果")
            output = output[marker + len(prefix):]
        chosen = output.rstrip("\r\n")
        if not chosen:
            return {
                "ok": True,
                "selected": False,
                "cancelled": True,
                "workspace_dir": "",
                "message": "已取消",
            }
        chosen_path = str(Path(chosen).expanduser().resolve())
        if not Path(chosen_path).is_dir():
            raise ValueError(f"所选项目目录不存在: {chosen_path}")
        return {
            "ok": True,
            "selected": True,
            "cancelled": False,
            "workspace_dir": chosen_path,
            "message": f"已选择项目目录: {chosen_path}",
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "selected": False, "cancelled": False, "workspace_dir": "", "error": "选择文件夹超时（180 秒）"}
    except Exception as exc:
        return {"ok": False, "selected": False, "cancelled": False, "workspace_dir": "", "error": str(exc)}
    finally:
        _FOLDER_PICKER_LOCK.release()


def start_async_folder_pick(initial_dir: str = "", title: str = "选择目标项目文件夹") -> Dict[str, Any]:
    """Start one folder picker thread on demand and return immediately."""
    with _ASYNC_FOLDER_PICK_LOCK:
        if _ASYNC_FOLDER_PICK_STATE["picking"]:
            return {
                "ok": True,
                "picking": True,
                "already_open": True,
                "pick_id": _ASYNC_FOLDER_PICK_STATE["pick_id"],
            }

        pick_id = f"pick-{time.time_ns()}"

        def pick_once() -> None:
            try:
                result = pick_workspace_directory(initial_dir, title)
            except Exception as exc:
                result = {
                    "ok": False,
                    "selected": False,
                    "cancelled": False,
                    "workspace_dir": "",
                    "error": str(exc),
                }
            with _ASYNC_FOLDER_PICK_LOCK:
                _ASYNC_FOLDER_PICK_STATE.update(picking=False, done=True, result=result)

        previous_state = dict(_ASYNC_FOLDER_PICK_STATE)
        _ASYNC_FOLDER_PICK_STATE.update(picking=True, pick_id=pick_id, done=False, result=None)
        try:
            threading.Thread(target=pick_once, daemon=True).start()
        except Exception:
            _ASYNC_FOLDER_PICK_STATE.update(previous_state)
            raise
        return {"ok": True, "picking": True, "pick_id": pick_id}


def get_async_folder_pick_status(consume: bool = False) -> Dict[str, Any]:
    """Read the current picker state and optionally consume its completed result."""
    with _ASYNC_FOLDER_PICK_LOCK:
        state = dict(_ASYNC_FOLDER_PICK_STATE)
        if state["result"] is not None:
            state["result"] = dict(state["result"])
        if consume and state["done"]:
            _ASYNC_FOLDER_PICK_STATE.update(done=False, result=None)
        return state


IGNORE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
    ".vite",
    "dist",
    "build",
    "out",
    "target",
    ".idea",
    ".vscode",
    ".gradle",
    "coverage",
    ".turbo",
    ".cache",
}

TEMPLATE_PLACEHOLDERS = (
    "[用一句话写明要做出什么产品/解决什么问题]",
    "[例如：核心数据层与鉴权接口落地]",
    "[示例] POST /api/v1/orders",
)


def inspect_state_doc(
    workspace_dir: str,
    state_doc_path: str = "docs/STATE.md",
    known_mtime_ns: int = 0,
) -> Dict[str, Any]:
    """Inspect whether workspace has a valid, non-placeholder STATE.md ledger."""
    raw_ws = (workspace_dir or "").strip()
    if not raw_ws:
        return {
            "ok": True,
            "workspace_dir": "",
            "project_name": "",
            "state_doc_path": state_doc_path,
            "workspace_exists": False,
            "exists": False,
            "status": "no_workspace",
            "status_label": "未设置项目目录",
            "is_valid": False,
            "active_chars": 0,
            "archive_chars": 0,
            "total_chars": 0,
            "est_active_tokens": 0,
            "updated_at": "",
            "mtime_ns": 0,
            "unchanged": False,
            "preview": "",
            "content": "",
        }

    ws_path = Path(raw_ws).expanduser().resolve()
    rel = (state_doc_path or "docs/STATE.md").strip() or "docs/STATE.md"
    full = (ws_path / rel).resolve()

    if not ws_path.is_dir():
        return {
            "ok": False,
            "error": f"项目目录不存在: {ws_path}",
            "workspace_dir": str(ws_path),
            "project_name": "",
            "state_doc_path": rel,
            "workspace_exists": False,
            "exists": False,
            "status": "invalid_workspace",
            "status_label": "目录不存在",
            "is_valid": False,
            "active_chars": 0,
            "archive_chars": 0,
            "total_chars": 0,
            "est_active_tokens": 0,
            "updated_at": "",
            "mtime_ns": 0,
            "unchanged": False,
            "preview": "",
            "content": "",
        }

    try:
        full.relative_to(ws_path)
    except ValueError:
        return {
            "ok": False,
            "error": "状态文档路径必须位于项目目录内部",
            "workspace_dir": str(ws_path),
            "project_name": ws_path.name,
            "state_doc_path": rel,
            "workspace_exists": True,
            "exists": False,
            "status": "invalid_workspace",
            "status_label": "路径越界",
            "is_valid": False,
            "active_chars": 0,
            "archive_chars": 0,
            "total_chars": 0,
            "est_active_tokens": 0,
            "updated_at": "",
            "mtime_ns": 0,
            "unchanged": False,
            "preview": "",
            "content": "",
        }

    if not full.is_file():
        return {
            "ok": True,
            "workspace_dir": str(ws_path),
            "project_name": ws_path.name,
            "state_doc_path": rel,
            "full_path": str(full),
            "workspace_exists": True,
            "exists": False,
            "status": "missing",
            "status_label": "未建立账本",
            "is_valid": False,
            "active_chars": 0,
            "archive_chars": 0,
            "total_chars": 0,
            "est_active_tokens": 0,
            "updated_at": "",
            "mtime_ns": 0,
            "unchanged": False,
            "preview": "",
            "content": "",
        }

    st = full.stat()
    cur_mtime_ns = int(st.st_mtime_ns)
    cache_key = str(full)
    if known_mtime_ns and int(known_mtime_ns) == cur_mtime_ns:
        with _STATE_META_CACHE_LOCK:
            cached = _STATE_META_CACHE.get(cache_key)
            if cached is not None and cached[0] == cur_mtime_ns:
                metadata = dict(cached[1])
                metadata.update(
                    workspace_dir=str(ws_path), project_name=ws_path.name, state_doc_path=rel,
                    unchanged=True, content="", preview="",
                )
                return metadata

    content = full.read_text(encoding="utf-8", errors="replace")
    m_arch = ARCHIVE_SPLIT_RE.search(content)
    if m_arch:
        active_part = content[: m_arch.start()].rstrip()
        archive_part = content[m_arch.start() :]
    else:
        active_part = content.strip()
        archive_part = ""

    is_placeholder = any(marker in active_part for marker in TEMPLATE_PLACEHOLDERS) or len(active_part.strip()) < 60
    updated_str = dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y/%m/%d %H:%M:%S")
    active_chars = len(active_part)
    archive_chars = len(archive_part)

    result = {
        "ok": True,
        "workspace_dir": str(ws_path),
        "project_name": ws_path.name,
        "state_doc_path": rel,
        "full_path": str(full),
        "workspace_exists": True,
        "exists": True,
        "status": "template" if is_placeholder else "ready",
        "status_label": "仅空白模板（待扫描填充）" if is_placeholder else "账本已就绪",
        "is_valid": not is_placeholder,
        "active_chars": active_chars,
        "archive_chars": archive_chars,
        "total_chars": len(content),
        "est_active_tokens": max(1, active_chars // 2) if active_chars else 0,
        "updated_at": updated_str,
        "mtime_ns": cur_mtime_ns,
        "unchanged": False,
        "preview": active_part[:2400],
        "content": content[:24000],
    }
    metadata = {key: value for key, value in result.items() if key not in ("content", "preview")}
    with _STATE_META_CACHE_LOCK:
        if cache_key not in _STATE_META_CACHE and len(_STATE_META_CACHE) >= 32:
            del _STATE_META_CACHE[next(iter(_STATE_META_CACHE))]
        _STATE_META_CACHE[cache_key] = (cur_mtime_ns, metadata)
    return result


def _detect_tech_stack(ws_path: Path) -> Tuple[List[str], List[str]]:
    """Inspect root manifest files to infer tech stack and build/test commands."""
    stack: List[str] = []
    commands: List[str] = []

    pkg_json = ws_path / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
            deps = {}
            deps.update(pkg.get("dependencies") or {})
            deps.update(pkg.get("devDependencies") or {})
            frameworks = [
                label
                for key, label in (
                    ("next", "Next.js"),
                    ("react", "React"),
                    ("vue", "Vue"),
                    ("svelte", "Svelte"),
                    ("vite", "Vite"),
                    ("express", "Express"),
                    ("fastify", "Fastify"),
                    ("@nestjs/core", "NestJS"),
                    ("typescript", "TypeScript"),
                    ("tailwindcss", "Tailwind CSS"),
                    ("prisma", "Prisma"),
                    ("electron", "Electron"),
                )
                if key in deps
            ]
            stack.append("Node.js / JS" + (f" ({', '.join(frameworks)})" if frameworks else ""))
            scripts = pkg.get("scripts") or {}
            for sc in ("dev", "build", "test", "lint", "typecheck"):
                if sc in scripts:
                    commands.append(f"`npm run {sc}` → `{scripts[sc]}`")
        except Exception:
            stack.append("Node.js (package.json)")

    if (ws_path / "pyproject.toml").is_file() or (ws_path / "requirements.txt").is_file():
        py_tags = []
        for fname in ("pyproject.toml", "requirements.txt"):
            fp = ws_path / fname
            if fp.is_file():
                txt = fp.read_text(encoding="utf-8", errors="replace").lower()
                for kw, lbl in (
                    ("fastapi", "FastAPI"),
                    ("django", "Django"),
                    ("flask", "Flask"),
                    ("pytest", "pytest"),
                    ("sqlalchemy", "SQLAlchemy"),
                    ("pydantic", "Pydantic"),
                    ("torch", "PyTorch"),
                ):
                    if kw in txt and lbl not in py_tags:
                        py_tags.append(lbl)
        stack.append("Python" + (f" ({', '.join(py_tags)})" if py_tags else ""))
        if "pytest" in py_tags:
            commands.append("`pytest`")

    if (ws_path / "go.mod").is_file():
        stack.append("Go (go.mod)")
        commands.append("`go test ./...`")
    if (ws_path / "Cargo.toml").is_file():
        stack.append("Rust (Cargo.toml)")
        commands.append("`cargo check` / `cargo test`")
    if (ws_path / "pom.xml").is_file() or (ws_path / "build.gradle").is_file():
        stack.append("Java / JVM")
    if (ws_path / "Dockerfile").is_file() or (ws_path / "docker-compose.yml").is_file():
        stack.append("Docker")

    if not stack:
        stack.append("待分析（未在根目录识别到常见清单文件）")
    return stack, commands


def _scan_repo_tree(ws_path: Path, max_depth: int = 3, max_entries: int = 120) -> Tuple[List[str], Dict[str, int]]:
    """Build a concise directory tree & file extension histogram."""
    lines: List[str] = []
    ext_counts: Dict[str, int] = {}
    count = 0

    def _walk(cur: Path, depth: int, prefix: str) -> None:
        nonlocal count
        if depth > max_depth or count >= max_entries:
            return
        try:
            entries = sorted(cur.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        filtered = [e for e in entries if e.name not in IGNORE_DIRS and not (e.name.startswith(".") and e.name not in (".env.example", ".github"))]
        for entry in filtered:
            if count >= max_entries:
                lines.append(f"{prefix}... (目录树已截断，超过 {max_entries} 项)")
                return
            if entry.is_dir():
                lines.append(f"{prefix}{entry.name}/")
                count += 1
                _walk(entry, depth + 1, prefix + "  ")
            else:
                lines.append(f"{prefix}{entry.name}")
                count += 1
                ext = entry.suffix.lower() or "(无后缀)"
                ext_counts[ext] = ext_counts.get(ext, 0) + 1

    _walk(ws_path, 1, "")
    return lines, ext_counts


def scan_and_init_state_doc(
    workspace_dir: str,
    state_doc_path: str = "docs/STATE.md",
    overwrite: bool = False,
) -> Dict[str, Any]:
    """Scan workspace structure/stack and initialize a real factual docs/STATE.md draft."""
    raw_ws = (workspace_dir or "").strip()
    if not raw_ws:
        return {"ok": False, "error": "请先填写目标项目目录路径"}

    ws_path = Path(raw_ws).expanduser().resolve()
    if not ws_path.is_dir():
        return {"ok": False, "error": f"目标项目目录不存在: {ws_path}"}

    rel = (state_doc_path or "docs/STATE.md").strip() or "docs/STATE.md"
    full = (ws_path / rel).resolve()
    try:
        full.relative_to(ws_path)
    except ValueError:
        return {"ok": False, "error": "状态文档路径必须位于项目目录内部"}

    stack, commands = _detect_tech_stack(ws_path)
    tree_lines, ext_counts = _scan_repo_tree(ws_path, max_depth=3, max_entries=100)
    top_exts = sorted(ext_counts.items(), key=lambda kv: kv[1], reverse=True)[:8]
    ext_summary = ", ".join(f"`{k}`×{v}" for k, v in top_exts) if top_exts else "暂无源码文件"

    existing_info = inspect_state_doc(str(ws_path), rel)
    created_or_updated = False
    now_str = dt.datetime.now().strftime("%Y/%m/%d %H:%M")

    if (not existing_info["exists"]) or (not existing_info["is_valid"]) or overwrite:
        full.parent.mkdir(parents=True, exist_ok=True)
        cmd_lines = "\n".join(f"  - {c}" for c in commands) if commands else "  - （待总指挥核对运行与测试命令）"
        tree_block = "\n".join(tree_lines[:70]) if tree_lines else "（空目录）"
        doc_text = (
            f"# 项目状态与接口契约主账本 ({ws_path.name})\n\n"
            "> **读写权限铁律**：本文件是跨会话、跨模型交接的唯一事实基准（替代冗长聊天上下文）。\n"
            "> - **Gemini 总指挥（唯一写入者）**：开工前读取并完善契约；每轮验收通过后更新进度并把旧记录折叠进归档区。\n"
            "> - **施工工蜂 & IQC 巡检员（严格只读）**：只读本文件活跃区，严禁修改本文件。\n\n"
            "## 1. 项目概况与技术栈（自动扫描快照）\n"
            f"- **项目根目录**：`{ws_path}`\n"
            f"- **识别技术栈**：{'; '.join(stack)}\n"
            f"- **主要文件分布**：{ext_summary}\n"
            "- **常用检查/运行命令**：\n"
            f"{cmd_lines}\n"
            "- **当前阶段目标**：待 Gemini 总指挥阅读核心源码后补全一句话业务目标与首个里程碑。\n\n"
            "## 2. 目录结构速览（扫描深度 3 层）\n"
            "```text\n"
            f"{tree_block}\n"
            "```\n\n"
            "## 3. 已锁死的跨模块接口契约（工蜂严禁私改）\n"
            "| 接口 / 数据模型 | 提供方模块 | 调用方模块 | 入参 / Schema | 返回 / 错误码 |\n"
            "| :--- | :--- | :--- | :--- | :--- |\n"
            "| *(待总指挥通读核心代码后补充真实路由、函数签名与数据结构)* | - | - | - | - |\n\n"
            "## 4. 并行工蜂文件领地划分（严禁重叠）\n"
            "| 工蜂代号 | 专属可写路径白名单 (`owned_paths`) | 任务摘要 | 状态 |\n"
            "| :--- | :--- | :--- | :--- |\n"
            "| *(派工前由总指挥填入)* | - | - | 待派工 |\n\n"
            "## 5. 当前里程碑交接摘要\n"
            f"- **[{now_str} 自动扫描建档]**：已扫描项目目录与技术栈生成真实骨架，待 Gemini 总指挥深度通读核心源码完善第 1、3 节契约。\n\n"
            "<!-- ARCHIVE_START -->\n"
            "## 6. 历史里程碑归档（自动裁剪区，不注入工蜂上下文）\n"
            "- *(已完成的历史里程碑摘要统一折叠至此，节省后续工蜂输入 Token)*\n"
        )
        full.write_text(doc_text, encoding="utf-8")
        created_or_updated = True

    refreshed = inspect_state_doc(str(ws_path), rel)
    refreshed["created_or_updated"] = created_or_updated
    refreshed["detected_stack"] = stack
    refreshed["message"] = (
        f"已扫描代码库并生成真实项目账本骨架: {full}"
        if created_or_updated
        else f"项目已存在有效账本 ({full})，未覆盖原有内容；可点击『让 Gemini 深度通读并刷新账本』补充最新变更。"
    )
    return refreshed
