"""Independent App-only inventory and switches for plugins and local skills."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from config import make_error
from pool.agy_cli import discover_agy_binary


_CATEGORIES = {
    "science": ("🧬", "科研实验总包（5 大细分学科）", "可一键全关/全开，也可按下方 5 个细分学科单独开关", "plugin_group"),
    "ctf": ("🕵️", "安全与黑客比赛解题 (CTF)", "默认保持开启保留；支持按需整组休眠或恢复", "skill_group"),
    "math-modeling": ("📐", "数学建模工作台", "赛题拆解、评价、预测、优化、聚类、仿真与论文辅助", "skill_group"),
    "diagrams": ("📊", "架构画图与图表可视化", "交互架构图、Mermaid、Excalidraw、Draw.io 与科研统计图", "skill_group"),
    "dev-workflow": ("🧰", "代码研发与架构评审链", "完整开发周期、需求追问、规格编写、TDD 与双维代码审查", "skill_group"),
    "writing-handoff": ("📝", "学习写作与项目交接辅助", "Agent 文档编写、项目交接归档与拆票教学工具", "skill_group"),
    "browser-tools": ("🌐", "浏览器调试与自动化", "Chrome DevTools 官方调试插件与外部托管浏览器技能", "plugin_group"),
    "creative-academic": ("🎬", "全模态视频创作与学术检索", "AIVIDEO 创作总控、Blender CLI、B站 CLI 与 Nature 学术检索", "protected"),
    "core-system": ("⚙️", "蜂群系统与中文核心底座", "控制台自身、中文规则与 MCP 宿主壳（常开防误关保护）", "protected"),
}
_SCIENCE = {
    "genomics": ("🧬 基因与遗传学 (genomics)", "DNA 序列、基因突变与遗传病数据库", 18),
    "structural-biology": ("🧪 蛋白质与 3D 分子结构 (structural-biology)", "AlphaFold 折叠预测、序列比对与 3D 分子查看器", 16),
    "chemistry": ("⚗️ 化学与新药研发 (chemistry)", "化学分子式绘制、药物对接与有机反应推演", 14),
    "scientific-literature": ("📚 科研论文与医药文献库 (scientific-literature)", "arXiv 论文全文 PDF 下载、PubMed 与 FDA 数据库", 11),
    "science-overview": ("📖 科学插件官方导览 (science-overview)", "官方科学插件套件介绍说明", 1),
}
_PLUGINS = {"science": tuple(_SCIENCE), "browser-tools": ("chrome-devtools-plugin",)}
_SKILLS = {
    "ctf": ("agents", ("solve-challenge", "ctf-ai-ml", "ctf-crypto", "ctf-forensics", "ctf-malware",
                       "ctf-misc", "ctf-osint", "ctf-pwn", "ctf-reverse", "ctf-similar-search", "ctf-web", "ctf-writeup")),
    "math-modeling": ("gemini", ("math-modeling-orchestrator",)),
    "diagrams": ("migrated", ("archify", "pretty-mermaid", "excalidraw-diagram", "scientific-visualization", "drawio-skill")),
    "dev-workflow": ("migrated", ("dev-full-cycle", "grill-me", "grilling", "to-spec", "implement",
                                  "code-review", "improve-codebase-architecture", "codebase-design", "tdd")),
    "writing-handoff": ("migrated", ("writing-for-agents", "handoff-manager", "handoff", "to-tickets",
                                     "teach", "wait-what", "grill-with-docs")),
    "browser-tools": ("migrated", ("chrome-devtools-browser",)),
}
_BROWSER = ("ego-browser", "orca-cli", "orca-computer-use", "orchestration")
_CREATIVE = ("ai-creative-studio", "blender-cli", "bili-cli", "nature-academic-search")
_CORE = ("swarm-company-hub", "antigravity-zh-prompt", "migrated-settings", "agy-capsule", "agy-hud", "swarm")
_MM = re.compile(r"mm-[a-zA-Z0-9_-]+")
_SWITCHES = {f"plugin:{name}" for names in _PLUGINS.values() for name in names}
_SWITCHES.update(f"skill:{scope}:{name}" for scope, names in _SKILLS.values() for name in names)


def _directory(path: Path) -> bool:
    """Check a single component without following a link, even a broken one."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not stat.S_ISDIR(info.st_mode)):
        raise ValueError(f"拒绝操作链接、重解析点或非目录：{path}")
    return True


class SkillPackManager:
    def __init__(self, home_dir: Optional[Path] = None, agy_bin: Optional[str] = None):
        self.home = Path(home_dir) if home_dir is not None else Path.home()
        self.agy_bin = agy_bin
        self.cli_timeout = 5.0
        self.plugins = self.home / ".gemini/config/plugins"
        self.roots = {
            "agents": self.home / ".agents/skills",
            "claude": self.home / ".claude/skills",
            "gemini": self.home / ".gemini/config/skills",
            "migrated": self.plugins / "migrated-settings/skills",
        }
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skill-packs")
        self._lock = threading.Lock()
        self._operations = {}
        self._busy = False
        # Inventory I/O never holds the lock used by apply/status.
        self._scan_lock = threading.Lock()
        self._cache = None
        self._expires = 0.0
        self._states = {}

    def _build_agy_cmd(self, *args: str) -> list[str]:
        binary = self.agy_bin or discover_agy_binary()
        if not binary or (os.name == "nt" and not str(binary).lower().endswith(".exe")):
            raise RuntimeError("未找到可用的 agy.exe")
        return [binary, "plugin", *args]

    @staticmethod
    def _stop_cli(proc):
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=2.0, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass
        try:
            proc.kill()
        except OSError:
            pass  # taskkill may already have stopped the process.
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass

    def _agy(self, *args: str) -> str:
        cmd = self._build_agy_cmd(*args)
        env = os.environ.copy()
        for key in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY"):
            env.pop(key, None)
        expired = None
        try:
            with (
                tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp,
                (Path(tmp) / "stdout").open("w+b") as out,
                (Path(tmp) / "stderr").open("w+b") as err,
            ):
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                    env=env, shell=False, close_fds=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    code = proc.wait(timeout=self.cli_timeout)
                except subprocess.TimeoutExpired as exc:
                    expired = exc
                    self._stop_cli(proc)
                else:
                    if code:
                        err.seek(0)
                        detail = err.read(2048).decode("utf-8", "replace").strip()
                        raise RuntimeError(f"agy plugin {' '.join(args)} 失败（{code}）{detail}")
                    out.seek(0)
                    return out.read().decode("utf-8-sig")
        finally:
            # Raise after cleanup so a lingering Windows handle cannot mask the timeout.
            if expired is not None:
                raise TimeoutError(f"agy plugin {' '.join(args)} 执行超时（{self.cli_timeout:g} 秒）") from expired

    def _plugin_states(self) -> dict:
        data = json.loads(self._agy("list", "--json"))
        rows = data.get("plugins") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError("agy 插件列表格式无效")
        states = {}
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("agy 插件条目格式无效")
            name = row.get("dir_name") or row.get("name") or row.get("id")
            enabled = row.get("enabled", not row.get("disabled", False))
            if not isinstance(name, str) or not isinstance(enabled, bool):
                raise ValueError("agy 插件名称或状态无效")
            states[name] = enabled
        return states

    def _check_path(self, path: Path, create=False) -> bool:
        current = self.home
        if not _directory(current):
            return False
        for part in path.relative_to(self.home).parts:
            current /= part
            if not _directory(current):
                if not create:
                    return False
                current.mkdir()
        return True

    def _paths(self, scope, name):
        return self.roots[scope] / name, self.home / ".skill-vault" / f"{scope}-skills" / name

    def _skills(self, category, *, for_write=False):
        scope, names = _SKILLS[category]
        active, vault = self._paths(scope, "")
        roots = []
        for root in (active, vault):
            try:
                if self._check_path(root):
                    roots.append(root)
            except ValueError:
                # Never scan through a redirected root. Reject the whole write batch.
                if for_write:
                    raise
        if category == "math-modeling":
            legacy = set()
            for root in roots:
                with os.scandir(root) as entries:
                    legacy.update(p.name for p in entries if _MM.fullmatch(p.name)
                                  and not p.is_file(follow_symlinks=False))
            names += tuple(sorted(legacy))
        for name in names:
            if any(os.path.lexists(root / name) for root in roots):
                yield f"skill:{scope}:{name}", active in roots and os.path.lexists(active / name)

    def _visible(self, path):
        # Read-only entries may themselves be managed links. Never descend into them.
        try:
            return self._check_path(path.parent) and os.path.lexists(path)
        except (OSError, ValueError):
            return False

    def _readonly(self, category, states):
        names = {"browser-tools": _BROWSER, "creative-academic": _CREATIVE, "core-system": _CORE}[category]
        for name in names:
            if name in states or name in _CORE[:-1] or self._visible(self.plugins / name):
                yield f"plugin:{name}", states.get(name, True)
                continue
            scope = next((s for s, root in self.roots.items() if self._visible(root / name)), None)
            if scope or name not in _CREATIVE:
                yield f"skill:{scope or 'agents'}:{name}", bool(scope) or name == "swarm"

    def _plugin_skill_count(self, name):
        skills = self.plugins / name / "skills"
        count = 0
        try:
            if self._check_path(skills):
                for child in skills.iterdir():
                    try:
                        count += _directory(child)
                    except ValueError:
                        continue  # Ignore files and reparse points.
        except (OSError, ValueError):
            return 1
        return count or 1

    def _category(self, category, states):
        icon, title, subtitle, kind = _CATEGORIES[category]
        items = []

        def add(target, enabled, locked=False):
            name = target.split(":")[-1]
            label, desc, count = _SCIENCE.get(name, (name, "只读保护" if locked else name, 1))
            if target.startswith("plugin:") and name not in _SCIENCE:
                count = self._plugin_skill_count(name)
            items.append(dict(id=target, title=label, desc=desc, skill_count=count,
                              kind=target.split(":")[0], enabled=enabled, locked=locked))

        for name in _PLUGINS.get(category, ()):
            add(f"plugin:{name}", states.get(name, False))
        if category in _SKILLS:
            for target, enabled in self._skills(category):
                add(target, enabled)
        locked = kind == "protected"
        if locked or category == "browser-tools":
            for target, enabled in self._readonly(category, states):
                add(target, enabled, True)
        # Externally managed browser tools must not keep the group switch on.
        counted = [item for item in items if locked or not item["locked"]]
        total = len(counted)
        enabled_count = sum(item["enabled"] for item in counted)
        return dict(id=category, icon=icon, title=title, subtitle=subtitle, kind=kind,
                    expanded_by_default=category == "science", locked=locked,
                    confirm_hint="该分类已按要求设为默认常开保留，确定要关闭吗？" if category == "ctf" else "",
                    enabled_count=enabled_count, total_count=total, items=items,
                    state="off" if not enabled_count else "on" if enabled_count == total else "partial")

    def _inventory(self, force, timed_out=False):
        with self._scan_lock:
            if not force and self._cache and time.monotonic() < self._expires:
                return self._cache
            self._expires = 0.0
            error = ""
            if not timed_out:
                try:
                    self._states = self._plugin_states()
                except (OSError, ValueError, RuntimeError) as exc:
                    error = str(exc)
            categories = [self._category(key, self._states) for key in _CATEGORIES]
            if error or timed_out:
                return make_error("INVENTORY_FAILED", error or "agy 执行超时", categories=categories)
            self._cache = dict(ok=True, status="completed", categories=categories,
                               updated_at=time.time(), message="ok")
            self._expires = time.monotonic() + 10
            return self._cache

    def _rename(self, source, dest):
        if not self._check_path(source):
            raise FileNotFoundError(f"源目录不存在：{source}")
        if not self._check_path(dest.parent, create=True) or os.path.lexists(dest):
            raise FileExistsError(f"拒绝覆盖目标：{dest}")
        os.rename(source, dest)

    def _move_skill(self, target, enabled, moved):
        _, scope, name = target.split(":")
        for location in (scope, "claude") if scope == "agents" else (scope,):
            active, vault = self._paths(location, name)
            source, dest = (vault, active) if enabled else (active, vault)
            present = self._check_path(source)
            exists = self._check_path(dest)
            if not present:
                if not exists and location != "claude":
                    raise FileNotFoundError(f"未找到技能：{name}")
                continue
            self._rename(source, dest)
            moved.append((source, dest))

    def _run(self, op_id, target, enabled):
        moved = []
        error = ""
        timed_out = False
        try:
            if target in _CATEGORIES:
                targets = [key for key, _ in self._skills(target, for_write=True)] if target in _SKILLS else []
                targets.extend(f"plugin:{name}" for name in _PLUGINS.get(target, ()))
            else:
                targets = [target]
            with self._lock:
                self._operations[op_id]["total_count"] = len(targets)
            for key in targets:
                if key.startswith("plugin:"):
                    self._agy("enable" if enabled else "disable", key.split(":")[1])
                else:
                    self._move_skill(key, enabled, moved)
                with self._lock:
                    self._operations[op_id]["completed_count"] += 1
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            timed_out = isinstance(exc, TimeoutError)
            for source, dest in reversed(moved):
                try:
                    self._rename(dest, source)
                except (OSError, ValueError) as rollback:
                    error += f"；回滚失败：{rollback}"

        try:
            inventory = self._inventory(True, timed_out)
            if not inventory["ok"] and not error:
                error = inventory["error"]
            categories = inventory["categories"]
        except Exception as exc:
            error = error or str(exc)
            categories = []
        with self._lock:
            self._operations[op_id].update(
                status="failed" if error else "completed", error=error,
                message=error or "配置切换完成", categories=categories,
            )
            self._busy = False

    def handle_action(self, args):
        if not isinstance(args, dict) or not isinstance(args.get("override", False), bool):
            return make_error("INVALID_ARGUMENT", "参数无效")
        action = args.get("action")
        if action == "pack_inventory":
            try:
                return self._inventory(args.get("override", False))
            except (OSError, ValueError) as exc:
                return make_error("INVENTORY_FAILED", str(exc))
        if action == "pack_status":
            op_id = args.get("operation_id")
            if not isinstance(op_id, str) or not op_id.strip():
                return make_error("INVALID_ARGUMENT", "operation_id 必须为非空字符串")
            with self._lock:
                if op_id not in self._operations:
                    return make_error("NOT_FOUND", "未找到分类切换任务")
                return self._operations[op_id].copy()
        if action != "pack_apply":
            return make_error("INVALID_ARGUMENT", "未知操作")
        target, enabled = args.get("target_id"), args.get("enabled")
        if not isinstance(target, str) or not target.strip() or not isinstance(enabled, bool):
            return make_error("INVALID_ARGUMENT", "target_id 必须为非空字符串，enabled 必须为布尔值")
        if target in ("core-system", "creative-academic") or target.split(":")[-1] in _CORE + _BROWSER + _CREATIVE:
            return make_error("PROTECTED_ITEM", "该项目受保护，禁止切换")
        if target not in _CATEGORIES and target not in _SWITCHES:
            prefix, _, name = target.rpartition(":")
            if prefix != "skill:gemini" or not _MM.fullmatch(name):
                return make_error("INVALID_ARGUMENT", "非法 target_id")
            try:
                if not any(self._check_path(p) for p in self._paths("gemini", name)):
                    return make_error("INVALID_ARGUMENT", "未找到建模技能")
            except (OSError, ValueError) as exc:
                return make_error("INVALID_ARGUMENT", str(exc))
        with self._lock:
            if self._busy:
                return make_error("BUSY", "当前已有分类切换任务正在执行，请稍候")
            op_id = "packop-" + uuid.uuid4().hex
            result = dict(ok=True, status="running", operation_id=op_id, target_id=target,
                          enabled=enabled, message="正在切换配置...")
            self._operations[op_id] = dict(ok=True, operation_id=op_id, status="running",
                                           completed_count=0, total_count=0, error="", message=result["message"])
            self._busy = True
            self._worker.submit(self._run, op_id, target, enabled)
            return result
