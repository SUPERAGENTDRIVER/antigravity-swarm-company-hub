"""Codex CLI discovery, account quota inspection, and slot refresh helpers."""

from __future__ import annotations

import base64
import concurrent.futures
import datetime as dt
import glob
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from config import PLUGIN_VERSION

from .models import _normalize_api_base_url, _extract_host, AccountSlot


def discover_codex_binary() -> Optional[str]:
    """Locate the local OpenAI Codex CLI executable across macOS, Windows, and Linux."""
    env_bin = os.environ.get("CODEX_BIN", "").strip()
    if env_bin and os.path.isfile(env_bin) and os.access(env_bin, os.X_OK):
        return env_bin

    which_bin = shutil.which("codex")
    if which_bin:
        return which_bin

    home = Path.home()
    candidates: List[Path] = [
        # macOS ChatGPT Desktop embedded Codex binary
        Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"),
        home / "Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
        # Homebrew / npm common locations on macOS & Linux
        Path("/opt/homebrew/bin/codex"),
        Path("/usr/local/bin/codex"),
        home / ".npm-global/bin/codex",
        home / ".local/bin/codex",
        home / ".codex/.sandbox-bin/codex",
        home / ".codex/.sandbox-bin/codex.exe",
    ]

    if platform.system() == "Windows":
        appdata = os.environ.get("APPDATA", "")
        localappdata = os.environ.get("LOCALAPPDATA", "")
        if appdata:
            candidates.append(Path(appdata) / "npm" / "codex.cmd")
            candidates.append(Path(appdata) / "npm" / "codex.exe")
        if localappdata:
            candidates.append(Path(localappdata) / "Microsoft" / "WindowsApps" / "codex.exe")
            win_pkgs = glob.glob(os.path.join(localappdata, "Packages", "OpenAI.Codex*", "**", "codex.exe"), recursive=True)
            for p in win_pkgs:
                candidates.append(Path(p))

    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def _decode_jwt_email_and_plan(auth_file: Path) -> Tuple[Optional[str], Optional[str]]:
    """Extract account email and plan hint locally from $CODEX_HOME/auth.json if present."""
    if not auth_file.is_file():
        return None, None
    try:
        raw = json.loads(auth_file.read_text(encoding="utf-8"))
    except Exception:
        return None, None

    email = raw.get("email") or raw.get("user", {}).get("email")
    plan = raw.get("plan_type") or raw.get("planType")

    tokens = raw.get("tokens", {}) if isinstance(raw.get("tokens"), dict) else {}
    for key in ("id_token", "access_token"):
        tok = tokens.get(key) or raw.get(key)
        if not isinstance(tok, str) or tok.count(".") < 2:
            continue
        try:
            payload_b64 = tok.split(".")[1]
            padding = "=" * (-len(payload_b64) % 4)
            decoded = json.loads(base64.urlsafe_b64decode(payload_b64 + padding).decode("utf-8", errors="ignore"))
            if not email:
                email = decoded.get("email") or decoded.get("https://api.openai.com/profile", {}).get("email")
            auth_claim = decoded.get("https://api.openai.com/auth", {})
            if isinstance(auth_claim, dict) and not plan:
                plan = auth_claim.get("chatgpt_plan_type")
        except Exception:
            continue

    return email, (str(plan).upper() if plan else None)


def _format_reset_ts(resets_at: Any) -> str:
    if resets_at is None or resets_at == "":
        return "未知"
    try:
        if isinstance(resets_at, (int, float)):
            ts = float(resets_at)
            if ts > 1e12:
                ts /= 1000.0
            return dt.datetime.fromtimestamp(ts).strftime("%Y/%m/%d %H:%M:%S")
        s = str(resets_at).strip()
        if s.isdigit():
            return dt.datetime.fromtimestamp(float(s)).strftime("%Y/%m/%d %H:%M:%S")
        parsed = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return parsed.astimezone().strftime("%Y/%m/%d %H:%M:%S")
    except Exception:
        return str(resets_at)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    try:
        if proc.stdin:
            try:
                proc.stdin.close()
            except Exception:
                pass
        if platform.system() == "Windows":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
                check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class _CodexAppServer:
    """A stdio app-server session with one reader for replies and notifications."""

    def __init__(self, codex_bin: str, env: Dict[str, str]):
        self.proc = subprocess.Popen(
            [codex_bin, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.responses: Dict[int, Any] = {}
        self._condition = threading.Condition()
        self._reader_done = False

    def _read(self, on_notification: Optional[Callable[[Dict[str, Any]], bool]]) -> None:
        try:
            assert self.proc.stdout is not None
            for line in self.proc.stdout:
                try:
                    msg = json.loads(line)
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("id") is not None:
                        request_id = int(msg["id"])
                        with self._condition:
                            self.responses[request_id] = msg
                            self._condition.notify_all()
                except (TypeError, ValueError, OverflowError):
                    continue
                if on_notification and "method" in msg and on_notification(msg):
                    break
        except (OSError, ValueError):
            pass
        finally:
            with self._condition:
                self._reader_done = True
                self._condition.notify_all()

    def send(self, message: Dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def wait_for(self, *ids: int, timeout: float) -> bool:
        with self._condition:
            self._condition.wait_for(
                lambda: self._reader_done or all(i in self.responses for i in ids),
                timeout=timeout,
            )
            return all(i in self.responses for i in ids)

    def initialize(
        self,
        timeout: float,
        on_notification: Optional[Callable[[Dict[str, Any]], bool]] = None,
        *,
        require_reply: bool = True,
    ) -> bool:
        threading.Thread(target=self._read, args=(on_notification,), daemon=True).start()
        self.send({
            "id": 1,
            "method": "initialize",
            "params": {
                "clientInfo": {"name": "swarm-company-hub", "version": PLUGIN_VERSION},
                "capabilities": {},
            },
        })
        if not self.wait_for(1, timeout=timeout) and require_reply:
            return False
        self.send({"method": "initialized", "params": {}})
        return True


def _read_codex_home_fallback_models(codex_home: Path) -> List[str]:
    """Read local Codex config.toml default model and optional catalog/cache JSON."""
    found: List[str] = []
    seen = set()

    def add(mid: Any) -> None:
        s = str(mid or "").strip()
        if s and s != "cli-default" and s not in seen:
            seen.add(s)
            found.append(s)

    catalog_candidates: List[Path] = []
    cfg_file = codex_home / "config.toml"
    if cfg_file.is_file():
        try:
            in_section = False
            for raw_line in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("["):
                    in_section = True
                    continue
                if in_section:
                    continue
                m_model = re.match(r'^model\s*=\s*["\']([^"\']+)["\']', line)
                if m_model:
                    add(m_model.group(1))
                m_cat = re.match(r'^model_catalog_json\s*=\s*["\']([^"\']+)["\']', line)
                if m_cat:
                    p = Path(m_cat.group(1))
                    catalog_candidates.append(p if p.is_absolute() else (codex_home / p))
        except Exception:
            pass

    catalog_candidates.append(codex_home / "models_cache.json")
    for cat_path in catalog_candidates:
        if not cat_path.is_file():
            continue
        try:
            data = json.loads(cat_path.read_text(encoding="utf-8", errors="replace"))
            items = data.get("models") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    if item.get("hidden") is True or str(item.get("visibility") or "").lower() == "hide":
                        continue
                    add(item.get("slug") or item.get("id") or item.get("model") or item.get("name"))
                elif isinstance(item, str):
                    add(item)
            if len(found) > 1:
                break
        except Exception:
            continue
    return found


def _extract_app_server_models(models_msgs: List[Any], codex_home: Optional[Path] = None) -> List[str]:
    """Extract visible model IDs from codex app-server model/list responses with local fallback."""
    found: List[str] = []
    seen = set()

    def add(mid: Any) -> None:
        s = str(mid or "").strip()
        if s and s != "cli-default" and s not in seen:
            seen.add(s)
            found.append(s)

    for msg in models_msgs:
        if not isinstance(msg, dict):
            continue
        res = msg.get("result")
        if not isinstance(res, dict):
            continue
        items = res.get("data")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("hidden") is True:
                continue
            add(item.get("id") or item.get("model"))

    if codex_home is not None:
        local_models = _read_codex_home_fallback_models(codex_home)
        if not found:
            for mid in local_models:
                add(mid)
        elif local_models:
            # Ensure the user's configured default model in config.toml is included
            add(local_models[0])
    return found


class CodexCliMixin:

    def _query_app_server_quota(self, codex_bin: str, slot: AccountSlot) -> Dict[str, Any]:
        """Speak JSON-RPC over stdio to `codex app-server` to read live account, quota & models."""
        Path(slot.codex_home).mkdir(parents=True, exist_ok=True)
        env = self._slot_env(slot)

        try:
            session = _CodexAppServer(codex_bin, env)
        except Exception as exc:
            return {"ok": False, "error": f"无法启动 codex app-server: {exc}"}

        proc = session.proc
        try:
            session.initialize(timeout=5.0, require_reply=False)
            session.send({"id": 2, "method": "account/read", "params": {}})
            session.send({"id": 3, "method": "account/rateLimits/read", "params": {}})
            session.send({"id": 4, "method": "model/list", "params": {"limit": 200}})
            session.wait_for(2, 3, timeout=6.0)
            if 4 not in session.responses:
                session.wait_for(4, timeout=0.8)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            try:
                if proc.stdin:
                    proc.stdin.close()
                proc.wait(timeout=1.2)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass

        return {
            "ok": True,
            "account_msg": session.responses.get(2, {}),
            "limits_msg": session.responses.get(3, {}),
            "models_msg": session.responses.get(4, {}),
        }

    def fetch_oauth_slot_models(self, slot_id: str) -> Dict[str, Any]:
        """Fetch live models for local-default / OAuth Codex slot via `codex app-server` model/list."""
        with self._mutex:
            slot = self.slots.get(slot_id)
        if not slot:
            return {"ok": False, "error": f"槽位不存在: {slot_id}"}

        codex_home = Path(slot.codex_home)
        codex_home.mkdir(parents=True, exist_ok=True)
        codex_bin = discover_codex_binary()
        models_msgs: List[Any] = []
        rpc_err = ""

        if codex_bin:
            env = self._slot_env(slot)
            try:
                session = _CodexAppServer(codex_bin, env)
            except Exception as exc:
                rpc_err = f"无法启动 codex app-server: {exc}"
                session = None
            if session is not None:
                proc = session.proc
                try:
                    session.initialize(timeout=5.0, require_reply=False)
                    cursor: Optional[str] = None
                    for page in range(5):
                        req_id = 10 + page
                        params: Dict[str, Any] = {"limit": 200}
                        if cursor:
                            params["cursor"] = cursor
                        session.send({"id": req_id, "method": "model/list", "params": params})
                        if not session.wait_for(req_id, timeout=6.0):
                            if page == 0:
                                rpc_err = "codex app-server model/list 超时"
                            break
                        msg = session.responses.get(req_id, {})
                        models_msgs.append(msg)
                        res = msg.get("result") if isinstance(msg, dict) else None
                        cursor = res.get("nextCursor") if isinstance(res, dict) else None
                        if not cursor:
                            break
                except Exception as exc:
                    rpc_err = str(exc)
                finally:
                    try:
                        if proc.stdin:
                            proc.stdin.close()
                        proc.terminate()
                        proc.wait(timeout=1.5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass

        found = _extract_app_server_models(models_msgs, codex_home)
        if not found:
            detail = rpc_err or ("未检测到本机 Codex CLI" if not codex_bin else "未从本机 Codex 探测到可用模型")
            return {"ok": False, "models": [], "error": detail}

        with self._mutex:
            slot = self.slots.get(slot_id)
            if slot:
                slot.available_models = found
                if (codex_home / "auth.json").is_file() or any(
                    isinstance(m, dict) and isinstance((m.get("result") or {}).get("data"), list) and (m["result"]["data"])
                    for m in models_msgs
                ):
                    slot.logged_in = True
                    if not slot.plan_type or slot.plan_type == "未登录":
                        jwt_email, jwt_plan = _decode_jwt_email_and_plan(codex_home / "auth.json")
                        slot.email = slot.email or jwt_email
                        slot.plan_type = jwt_plan or "PRO"
                slot.last_checked_at = time.time()
                self._save_state()
                dname = slot.display_name
            else:
                dname = slot_id
        return {
            "ok": True,
            "models": found,
            "count": len(found),
            "message": f"已为「{dname}」刷新出 {len(found)} 个可用模型",
        }


    def refresh_slot(self, slot_id: str) -> Dict[str, Any]:
        with self._mutex:
            slot = self.slots.get(slot_id)
        if not slot:
            return {"ok": False, "error": f"槽位不存在: {slot_id}"}

        Path(slot.codex_home).mkdir(parents=True, exist_ok=True)
        today_tok, week_tok, life_tok = self._scan_slot_token_history(slot)

        # API Slots (Official OpenAI API / Third-Party OpenAI-compatible API)
        if slot.auth_mode in ("openai_api", "custom_api"):
            has_key = bool(slot.api_key.strip())
            norm_base = _normalize_api_base_url(slot.api_base_url, slot.auth_mode)
            host = _extract_host(norm_base) if norm_base else ""
            probe_err = ""
            if has_key and norm_base:
                res = self.fetch_api_models(
                    base_url=norm_base,
                    api_key=slot.api_key,
                    auth_mode=slot.auth_mode,
                    slot_id=slot_id,
                )
                if not res.get("ok"):
                    probe_err = str(res.get("error") or "")
            with self._mutex:
                slot.logged_in = has_key and bool(norm_base)
                slot.email = host
                slot.plan_type = (
                    ("OPENAI API" if slot.auth_mode == "openai_api" else "第三方 API")
                    if slot.logged_in
                    else "未配置 Key"
                )
                slot.weekly_used_pct = 0.0
                slot.weekly_remaining_pct = 100.0 if slot.logged_in else 0.0
                slot.weekly_resets_at = "API 按量计费" if slot.logged_in else "未配置"
                slot.today_tokens = today_tok + slot.session_in_tokens + slot.session_out_tokens
                slot.week_tokens = week_tok + slot.session_in_tokens + slot.session_out_tokens
                slot.lifetime_tokens = life_tok + slot.session_in_tokens + slot.session_out_tokens
                slot.last_checked_at = time.time()
                slot.last_error = probe_err
                if slot.logged_in:
                    self._write_slot_api_config(slot)
                self._save_state()
                result = {
                    "ok": not bool(probe_err),
                    "error": probe_err if probe_err else "",
                    "message": f"API 槽位 '{slot.display_name}' 已刷新（可用模型 {len(slot.available_models)} 个）" if not probe_err else "",
                }
            if slot.logged_in and hasattr(self, "refresh_slot_balance"):
                try:
                    self.refresh_slot_balance(slot_id, force=True)
                except Exception:
                    pass
            return result

        auth_file = Path(slot.codex_home) / "auth.json"
        jwt_email, jwt_plan = _decode_jwt_email_and_plan(auth_file)

        codex_bin = discover_codex_binary()
        logged_in = auth_file.is_file()
        email = jwt_email or slot.email
        plan_type = jwt_plan or slot.plan_type or "PRO"
        weekly_used = slot.weekly_used_pct
        weekly_reset = slot.weekly_resets_at
        five_h_used = slot.five_hour_used_pct
        five_h_reset = slot.five_hour_resets_at
        last_err = ""
        probed_models: List[str] = []

        if codex_bin:
            # Quick login status probe if auth.json isn't obvious
            try:
                st_proc = subprocess.run(
                    [codex_bin, "login", "status"],
                    env=self._slot_env(slot),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    check=False,
                )
                if st_proc.returncode == 0:
                    logged_in = True
            except Exception:
                pass

            if logged_in:
                rpc = self._query_app_server_quota(codex_bin, slot)
                if rpc.get("ok"):
                    probed_models = _extract_app_server_models([rpc.get("models_msg")], Path(slot.codex_home))
                    acc_res = (rpc.get("account_msg") or {}).get("result") or {}
                    account_obj = acc_res.get("account") if isinstance(acc_res, dict) else {}
                    if isinstance(account_obj, dict):
                        email = account_obj.get("email") or email
                        pt = account_obj.get("planType") or account_obj.get("type")
                        if pt:
                            plan_type = str(pt).upper()

                    lim_res = (rpc.get("limits_msg") or {}).get("result") or {}
                    rl = lim_res.get("rateLimits") if isinstance(lim_res, dict) else None
                    if not isinstance(rl, dict) and isinstance(lim_res, dict):
                        by_id = lim_res.get("rateLimitsByLimitId") or {}
                        if isinstance(by_id, dict):
                            rl = by_id.get("codex") or next(iter(by_id.values()), None)

                    if isinstance(rl, dict):
                        if rl.get("planType"):
                            plan_type = str(rl["planType"]).upper()
                        buckets = [b for b in (rl.get("primary"), rl.get("secondary")) if isinstance(b, dict)]
                        for b in buckets:
                            mins = int(b.get("windowDurationMins") or 0)
                            used = float(b.get("usedPercent") or 0.0)
                            rst = _format_reset_ts(b.get("resetsAt"))
                            if mins >= 1440 or len(buckets) == 1:
                                weekly_used = max(0.0, min(100.0, used))
                                weekly_reset = rst
                            elif mins > 0:
                                five_h_used = max(0.0, min(100.0, used))
                                five_h_reset = rst
                else:
                    last_err = str(rpc.get("error") or "")
                    probed_models = _extract_app_server_models([], Path(slot.codex_home))
        else:
            last_err = "未检测到本机 Codex 可执行文件（仍可使用纯 Antigravity 原生蜂群模式）"
            if logged_in:
                probed_models = _extract_app_server_models([], Path(slot.codex_home))

        with self._mutex:
            slot.logged_in = logged_in
            if logged_in:
                slot.email = email or ""
                slot.plan_type = plan_type or "PRO"
                slot.weekly_used_pct = round(weekly_used, 1)
                slot.weekly_remaining_pct = round(max(0.0, 100.0 - weekly_used), 1)
                slot.weekly_resets_at = weekly_reset or "待刷新"
                slot.five_hour_used_pct = round(five_h_used, 1) if five_h_used is not None else None
                slot.five_hour_resets_at = five_h_reset
                if probed_models:
                    slot.available_models = probed_models
            else:
                slot.email = ""
                slot.plan_type = "未登录"
                slot.weekly_used_pct = 0.0
                slot.weekly_remaining_pct = 0.0
                slot.weekly_resets_at = "未登录"
                slot.five_hour_used_pct = None
                slot.five_hour_resets_at = ""
            slot.today_tokens = today_tok + slot.session_in_tokens + slot.session_out_tokens
            slot.week_tokens = week_tok + slot.session_in_tokens + slot.session_out_tokens
            slot.lifetime_tokens = life_tok + slot.session_in_tokens + slot.session_out_tokens
            slot.last_checked_at = time.time()
            slot.last_error = last_err
            self._save_state()
            return {"ok": True, "slot": asdict(slot)}


    def refresh_all_slots(self) -> Dict[str, Any]:
        with self._mutex:
            sids = list(self.slots.keys())
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(6, len(sids)))) as pool:
            list(pool.map(self.refresh_slot, sids))
        return self.get_dashboard_snapshot()
