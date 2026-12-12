"""Adapter for the public Google Antigravity CLI commands."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def discover_agy_binary() -> Optional[str]:
    override = os.environ.get("SWARM_AGY_BIN")
    if override and Path(override).is_file():
        return str(Path(override).resolve())
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            exe = Path(local) / "agy" / "bin" / "agy.exe"
            if exe.is_file():
                return str(exe)
        exe_path = shutil.which("agy.exe")
        if exe_path and exe_path.lower().endswith(".exe"):
            return exe_path
        return None
    return shutil.which("agy")


def _is_local_proxy_reachable(values: Dict[str, str], timeout: float = 0.25) -> bool:
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        raw = values.get(key, "").strip()
        if not raw:
            continue
        parsed = urllib.parse.urlparse(raw if "://" in raw else "http://" + raw)
        host = (parsed.hostname or "").lower()
        try:
            port = parsed.port
        except ValueError:
            return False
        if host in ("127.0.0.1", "localhost", "::1") and port:
            try:
                with socket.create_connection((host, port), timeout=timeout):
                    return True
            except OSError:
                return False
    return True


def _ensure_agy_chain_proxy(proxy_dir: Path) -> Optional[int]:
    chain_script = proxy_dir / "cli-chain-proxy.mjs"
    if not chain_script.is_file():
        return None
    node_exe = shutil.which("node.exe") or shutil.which("node")
    if not node_exe:
        default_node = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe"
        if default_node.is_file():
            node_exe = str(default_node)
    if not node_exe:
        return None
    try:
        proc = subprocess.run(
            [node_exe, str(chain_script), "--ensure"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return int(proc.returncode)
    except Exception:
        return 1


def _load_agy_proxy_env() -> Dict[str, str]:
    local = os.environ.get("LOCALAPPDATA")
    if os.name != "nt" or not local:
        return {}
    proxy_dir = Path(local) / "agy-proxy"
    allowed = {"HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY",
               "all_proxy", "NO_PROXY", "no_proxy", "NODE_USE_ENV_PROXY"}

    def _read_env(name: str) -> Dict[str, str]:
        try:
            lines = (proxy_dir / name).read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            return {}
        values: Dict[str, str] = {}
        for line in lines:
            key, sep, value = line.partition("=")
            if sep and key.strip() in allowed:
                values[key.strip()] = value.strip()
        return values

    chain_values = _read_env("cli-proxy.env")
    if chain_values:
        if _is_local_proxy_reachable(chain_values):
            return chain_values
        rc = _ensure_agy_chain_proxy(proxy_dir)
        # rc == 0 (started) or rc == 1 (chain enabled but failed): strictly keep cli-proxy.env
        # and never silently fall back to 7890 when chained ISP proxy is configured.
        if rc in (0, 1):
            return chain_values

    return _read_env("proxy.env")


def build_agy_env() -> Dict[str, str]:
    env = os.environ.copy()
    for key in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY"):
        env.pop(key, None)
    proxy = _load_agy_proxy_env()
    for key in proxy:
        env.pop(key.upper(), None)  # Windows normalizes inherited keys to uppercase.
    env.update(proxy)
    env["PYTHONUTF8"] = "1"
    return env


def parse_agy_json_output(raw_text: str) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(raw_text)
        return value if isinstance(value, dict) else None
    except ValueError:
        pass
    for line in reversed(raw_text.splitlines()):
        if line.lstrip().startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                pass
    decoder = json.JSONDecoder()
    start = raw_text.find("{")
    last = None
    while start >= 0:
        try:
            last, end = decoder.raw_decode(raw_text, start)
        except ValueError:
            end = start + 1
        start = raw_text.find("{", end)
    return last


def _prefix(binary: str) -> List[str]:
    return [sys.executable, binary] if binary.lower().endswith(".py") else [binary]


def build_agy_exec_command(binary: str, model_id: str, prompt: str, mode: str = "work",
                           resume_session_id: str = "", effort: str = "",
                           prompt_file_dir: Optional[Path] = None,
                           task_id: str = "") -> Tuple[List[str], Optional[Path]]:
    path = None
    if len(prompt) > 12000 and prompt_file_dir is not None:
        name = f"{task_id or 'agy'}.prompt.md"
        if Path(name).name != name:
            raise ValueError("task_id 不能包含目录路径")
        path = (prompt_file_dir / name).absolute()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(prompt, encoding="utf-8", newline="")
        prompt = f"请读取并严格执行工单文件 {path} 中的全部指令与边界约束。"
    cmd = _prefix(binary) + ["--print=" + prompt, "--output-format", "json"]
    if model_id and model_id != "cli-default":
        cmd += ["--model", model_id]
    if mode in ("check", "review", "research"):
        cmd += ["--mode", "plan"]
    elif mode in ("work", "resume"):
        cmd += ["--mode", "accept-edits"]
    if mode == "resume" and resume_session_id:
        cmd += ["--resume", resume_session_id]
    agy_effort = "max" if effort in ("ultra", "persistent") else effort
    if agy_effort in ("low", "medium", "high", "xhigh", "max") and not model_id.endswith(
        ("-low", "-medium", "-high", "-xhigh")
    ):
        cmd += ["--effort", agy_effort]
    return cmd, path


def _empty_quota() -> Dict[str, Any]:
    return {"five_hour_remaining_pct": None, "five_hour_resets_at": "",
            "weekly_remaining_pct": None, "weekly_resets_at": ""}


def _parse_usage(raw: str) -> Dict[str, Any]:
    payload = parse_agy_json_output(raw) or {}
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if payload.get("status", "SUCCESS") != "SUCCESS" or not isinstance(groups, list):
        raise ValueError("agy 未返回有效额度数据")
    quota = {"gemini": _empty_quota(), "claude": _empty_quota()}
    windows = {"5h": "five_hour", "weekly": "weekly"}
    ids = {f"{prefix}-{window}": (group, period)
           for prefix, group in (("gemini", "gemini"), ("3p", "claude"))
           for window, period in windows.items()}
    found = False
    for entry in groups:
        if not isinstance(entry, dict) or not isinstance(entry.get("buckets"), list):
            continue
        name = str(entry.get("name", "")).lower()
        group = next((key for key in quota if key in name), None)
        for bucket in entry["buckets"]:
            if not isinstance(bucket, dict):
                continue
            owner, period = ids.get(str(bucket.get("id")), (group, windows.get(str(bucket.get("window")))))
            if not owner or not period:
                continue
            fraction = bucket.get("remaining_fraction")
            if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
                raise ValueError("agy 返回的剩余额度比例无效")
            reset = bucket.get("reset_time")
            quota[owner][period + "_remaining_pct"] = round(fraction * 100, 1)
            quota[owner][period + "_resets_at"] = reset if isinstance(reset, str) and not reset.startswith("1970-01-01") else ""
            found = True
    if not found:
        raise ValueError("agy 未返回可识别的额度窗口")
    return quota


class AgyCliMixin:
    _agy_lock = threading.Lock()

    def _fetch_agy(self, kind: str, force: bool) -> Dict[str, Any]:
        models = kind == "models"
        started = time.monotonic()
        with self._agy_lock:
            if not hasattr(self, "_agy_cache"):
                self._agy_cache = {}
            cached = self._agy_cache.get(kind)
            if cached and not force and started - cached[0] < (300 if models else 60):
                return deepcopy(cached[1])

        binary = discover_agy_binary() or ""
        result = {"ok": False, "installed": bool(binary), "logged_in": False, "error": ""}
        if models:
            result.update(binary=binary, models=[])
        else:
            result.update(gemini=_empty_quota(), claude=_empty_quota())
        try:
            if not binary:
                raise ValueError("未找到 agy CLI，请先安装 Google Antigravity CLI。")
            args = ["models"] if models else ["usage", "--json"]
            proc = subprocess.run(_prefix(binary) + args, env=build_agy_env(), stdin=subprocess.DEVNULL,
                                  capture_output=True, encoding="utf-8", errors="replace",
                                  timeout=20 if models else 25,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if "please sign in" in (proc.stdout + "\n" + proc.stderr).lower():
                raise ValueError("请先在本机登录 Google Antigravity CLI，再刷新状态。")
            if proc.returncode:
                detail = next(
                    (ln.strip() for ln in (proc.stderr + "\n" + proc.stdout).splitlines() if ln.strip()),
                    "",
                )[:160]
                suffix = f"：{detail}" if detail else ""
                raise ValueError(f"agy {kind} 执行失败（退出码 {proc.returncode}）{suffix}")
            if models:
                rows = []
                for line in proc.stdout.splitlines():
                    model, tab, label = line.strip().partition("\t")
                    if tab and model and not any(c.isspace() for c in model) and label.strip():
                        group = "claude" if "claude" in model.lower() else "gemini"
                        rows.append({"id": model, "label": label.strip(), "group": group})
                if not rows:
                    raise ValueError("agy 未返回可识别的模型列表")
                result["models"] = rows
            else:
                result.update(_parse_usage(proc.stdout))
            result.update(ok=True, logged_in=True)
        except subprocess.TimeoutExpired:
            result["error"] = f"agy {kind} 执行超时"
        except OSError as exc:
            result["error"] = f"无法执行 agy {kind}：{exc}"
        except ValueError as exc:
            result["error"] = f"读取 agy {kind} 失败：{exc}"
        result["updated_at"] = time.time()
        with self._agy_lock:
            cached = self._agy_cache.get(kind)
            if not cached or started >= cached[0]:
                self._agy_cache[kind] = (started, result, binary)
            return deepcopy(self._agy_cache[kind][1])

    def fetch_agy_models(self, force: bool = False) -> Dict[str, Any]:
        return self._fetch_agy("models", force)

    def fetch_agy_usage(self, force: bool = False) -> Dict[str, Any]:
        return self._fetch_agy("usage", force)

    def get_agy_status(self, force: bool = False, refresh_if_stale: bool = True) -> Dict[str, Any]:
        if refresh_if_stale:
            self.fetch_agy_models(force)
            self.fetch_agy_usage(force)
        with self._agy_lock:
            cache = getattr(self, "_agy_cache", {})
            models = cache["models"][1] if "models" in cache else {}
            usage = cache["usage"][1] if "usage" in cache else {}
            latest = max(cache.values(), key=lambda entry: entry[0], default=None)
        binary = latest[2] if latest else discover_agy_binary() or ""
        errors = [s["error"] for s in (models, usage) if s and s["error"]]
        if not models and not usage:
            errors.append("等待刷新 agy 状态" if binary else "未找到 agy CLI")
        return {"installed": bool(binary), "logged_in": bool(models.get("logged_in") and usage.get("logged_in")),
                "binary": binary, "models": deepcopy(models.get("models", [])),
                "gemini": usage.get("gemini", _empty_quota()).copy(),
                "claude": usage.get("claude", _empty_quota()).copy(),
                "error": "；".join(dict.fromkeys(errors)),
                "updated_at": max(models.get("updated_at", 0.0), usage.get("updated_at", 0.0))}

    def refresh_agy_status_async(self, force: bool = False) -> None:
        with self._agy_lock:
            thread = getattr(self, "_agy_refresh_thread", None)
            if thread and thread.is_alive():
                return
            thread = threading.Thread(target=self.get_agy_status, args=(force,), daemon=True)
            self._agy_refresh_thread = thread
            thread.start()
