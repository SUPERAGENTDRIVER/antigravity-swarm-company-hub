"""Adaptive proxy routing and API slot operations for the Codex pool."""

from __future__ import annotations

import http.client
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import PLUGIN_VERSION

from .models import (
    SLOT_ID_RE,
    DEFAULT_OPENAI_API_BASE,
    _normalize_api_base_url,
    _ensure_v1_path,
    _extract_host,
    _toml_escape,
    AccountSlot,
)


_PROXY_PROBE_CACHE: Dict[str, Tuple[float, str]] = {}


def _proxy_fallback_candidates(fallback_proxies: Optional[List[str]] = None) -> List[str]:
    candidates: List[str] = []
    for px in [
        os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy", ""),
        os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy", ""),
        os.environ.get("ALL_PROXY") or os.environ.get("all_proxy", ""),
        *(fallback_proxies or []),
        "http://127.0.0.1:17890",
        "http://127.0.0.1:7890",
    ]:
        px = px.strip()
        if px and px not in candidates:
            candidates.append(px)
    return candidates


def _probe_proxy_route(origin: str, proxy_url: str, ctx: ssl.SSLContext) -> bool:
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(proxies), urllib.request.HTTPSHandler(context=ctx)
        )
        with opener.open(urllib.request.Request(origin, method="GET"), timeout=2.5):
            return True
    except urllib.error.HTTPError as exc:
        exc.close()
        return True
    except Exception:
        return False


def _resolve_adaptive_proxy(base_url: str, fallback_proxies: Optional[List[str]] = None) -> str:
    if not base_url:
        return ""
    parsed = urllib.parse.urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    cached = _PROXY_PROBE_CACHE.get(origin)
    if cached and time.time() - cached[0] < 120:
        return cached[1]

    ctx = ssl.create_default_context()
    for px in ["", *_proxy_fallback_candidates(fallback_proxies)]:
        if _probe_proxy_route(origin, px, ctx):
            _PROXY_PROBE_CACHE[origin] = (time.time(), px)
            return px
    return ""


def http_get_json_adaptive(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    base_for_proxy: str = "",
    timeout: float = 3.0,
) -> Tuple[int, Any, str]:
    """Fetch JSON with adaptive proxy routing and one reconnect attempt."""
    proxy_base = base_for_proxy or url
    request_headers = {
        "Accept": "application/json",
        "User-Agent": f"swarm-company-hub/{PLUGIN_VERSION}",
    }
    request_headers.update({name.title(): value for name, value in (headers or {}).items()})

    def open_request(proxy_url: str) -> Tuple[int, str]:
        proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else {}
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler(proxies), urllib.request.HTTPSHandler(context=ctx)
        )
        req = urllib.request.Request(url, headers=request_headers, method="GET")
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")

    try:
        ctx = ssl.create_default_context()
        proxy_url = _resolve_adaptive_proxy(proxy_base)
        try:
            status, raw_body = open_request(proxy_url)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, OSError):
            parsed = urllib.parse.urlparse(proxy_base)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            _PROXY_PROBE_CACHE.pop(origin, None)
            fallback_candidates = [""] if proxy_url else _proxy_fallback_candidates()
            for fallback_proxy in fallback_candidates:
                if _probe_proxy_route(origin, fallback_proxy, ctx):
                    _PROXY_PROBE_CACHE[origin] = (time.time(), fallback_proxy)
                    status, raw_body = open_request(fallback_proxy)
                    break
            else:
                raise
    except urllib.error.HTTPError as he:
        raw_body = ""
        err_json = None
        with he:
            try:
                raw_body = he.read().decode("utf-8", errors="replace")
                err_json = json.loads(raw_body)
            except (OSError, http.client.HTTPException, ValueError, RecursionError):
                pass
        preview = raw_body[:200]
        return int(he.code), err_json, f"HTTP {he.code} ({url}): {preview or he.reason}"
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return 0, None, f"请求失败 ({url}): {exc}"

    try:
        return status, json.loads(raw_body), ""
    except (ValueError, RecursionError):
        return status, None, f"非 JSON 响应 ({url})"


class ApiSlotMixin:
    def _slot_env(self, slot: AccountSlot) -> Dict[str, str]:
        env = dict(os.environ)
        env["CODEX_HOME"] = slot.codex_home
        env["SWARM_WORKER_DEPTH"] = "1"
        env["SWARM_ALLOW_NESTED_SUBAGENTS"] = "1" if self.settings.get("allow_nested_subagents", False) else "0"
        if slot.auth_mode in ("openai_api", "custom_api") and slot.api_key:
            env["SWARM_SLOT_API_KEY"] = slot.api_key
            env["OPENAI_API_KEY"] = slot.api_key
            if slot.api_base_url:
                env["OPENAI_BASE_URL"] = _ensure_v1_path(_normalize_api_base_url(slot.api_base_url, slot.auth_mode))
            env.pop("CODEX_API_KEY", None)
        else:
            env.pop("OPENAI_API_KEY", None)
            env.pop("CODEX_API_KEY", None)
            env.pop("SWARM_SLOT_API_KEY", None)
        if slot.auth_mode in ("openai_api", "custom_api"):
            base_url = _normalize_api_base_url(slot.api_base_url, slot.auth_mode)
            if base_url:
                px = _resolve_adaptive_proxy(base_url)
                for pk in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NODE_USE_ENV_PROXY"):
                    env.pop(pk, None)
                if px:
                    env.update({"HTTP_PROXY": px, "HTTPS_PROXY": px, "ALL_PROXY": px, "NODE_USE_ENV_PROXY": "1"})
        return env

    def _write_slot_api_config(self, slot: AccountSlot) -> None:
        """Write isolated $CODEX_HOME/config.toml for official or third-party API slots (no plaintext key on disk)."""
        if slot.auth_mode not in ("openai_api", "custom_api"):
            return
        home_dir = Path(slot.codex_home)
        home_dir.mkdir(parents=True, exist_ok=True)
        lines: List[str] = ["# Managed by swarm-company-hub (API Slot)"]
        if slot.api_model:
            lines.append(f'model = "{_toml_escape(slot.api_model)}"')
        if slot.auth_mode == "custom_api":
            base_url = _ensure_v1_path(_normalize_api_base_url(slot.api_base_url, "custom_api"))
            lines.append('model_provider = "custom_api"')
            lines.append("")
            lines.append("[model_providers.custom_api]")
            lines.append(f'name = "{_toml_escape(slot.display_name or slot.slot_id)}"')
            lines.append(f'base_url = "{_toml_escape(base_url)}"')
            lines.append('env_key = "SWARM_SLOT_API_KEY"')
            lines.append('wire_api = "responses"')
        else:
            base_url = _ensure_v1_path(_normalize_api_base_url(slot.api_base_url, "openai_api"))
            if base_url and base_url != DEFAULT_OPENAI_API_BASE:
                lines.append('model_provider = "openai_custom"')
                lines.append("")
                lines.append("[model_providers.openai_custom]")
                lines.append(f'name = "{_toml_escape(slot.display_name or "OpenAI API")}"')
                lines.append(f'base_url = "{_toml_escape(base_url)}"')
                lines.append('env_key = "SWARM_SLOT_API_KEY"')
                lines.append('wire_api = "responses"')
        (home_dir / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def fetch_api_models(
        self,
        base_url: str = "",
        api_key: str = "",
        auth_mode: str = "custom_api",
        slot_id: str = "",
    ) -> Dict[str, Any]:
        """Fetch available model IDs from an OpenAI-compatible /models endpoint."""
        resolved_base = (base_url or "").strip()
        resolved_key = (api_key or "").strip()
        resolved_mode = auth_mode or "custom_api"

        if slot_id:
            with self._mutex:
                existing = self.slots.get(slot_id)
            if existing:
                if not resolved_base:
                    resolved_base = existing.api_base_url
                if not resolved_key:
                    resolved_key = existing.api_key
                if existing.auth_mode in ("openai_api", "custom_api"):
                    resolved_mode = existing.auth_mode

        norm_base = _normalize_api_base_url(resolved_base, resolved_mode)
        if not norm_base:
            return {"ok": False, "error": "请先填写 API Base URL（例如 https://api.openai.com/v1）", "models": []}
        if not resolved_key:
            return {"ok": False, "error": "请先填写 API Key", "models": []}

        # Build candidate /models URLs (auto-handle missing /v1 suffix)
        candidates: List[str] = []
        if norm_base.endswith("/models"):
            candidates.append(norm_base)
        else:
            parsed = urllib.parse.urlparse(norm_base)
            path_clean = (parsed.path or "").rstrip("/")
            if not path_clean:
                candidates.append(f"{norm_base}/v1/models")
                candidates.append(f"{norm_base}/models")
            else:
                candidates.append(f"{norm_base}/models")
                if not path_clean.endswith("/v1"):
                    candidates.append(f"{norm_base}/v1/models")

        last_err = ""
        models_found: List[str] = []
        used_url = candidates[0]

        for url in candidates:
            used_url = url
            status, data, last_err = http_get_json_adaptive(
                url,
                headers={"Authorization": f"Bearer {resolved_key}"},
                base_for_proxy=norm_base,
                timeout=15.0,
            )
            if last_err:
                if status in (401, 403):
                    break
                continue

            items: List[Any] = []
            if isinstance(data, dict):
                if isinstance(data.get("data"), list):
                    items = data["data"]
                elif isinstance(data.get("models"), list):
                    items = data["models"]
            elif isinstance(data, list):
                items = data

            parsed_ids: List[str] = []
            for it in items:
                if isinstance(it, str) and it.strip():
                    parsed_ids.append(it.strip())
                elif isinstance(it, dict):
                    mid = it.get("id") or it.get("name") or it.get("model")
                    if isinstance(mid, str) and mid.strip():
                        parsed_ids.append(mid.strip())

            models_found = sorted(set(parsed_ids))
            break

        if last_err:
            return {"ok": False, "error": last_err, "models": [], "endpoint": used_url}

        if slot_id:
            with self._mutex:
                slot = self.slots.get(slot_id)
                if slot and slot.auth_mode in ("openai_api", "custom_api"):
                    slot.available_models = models_found
                    if not slot.api_model and models_found:
                        slot.api_model = models_found[0]
                        self._write_slot_api_config(slot)
                    slot.last_checked_at = time.time()
                    slot.last_error = ""
                    self._save_state()

        return {
            "ok": True,
            "models": models_found,
            "count": len(models_found),
            "endpoint": used_url,
            "message": f"成功从 {_extract_host(used_url)} 获取 {len(models_found)} 个可用模型",
        }

    def save_api_slot(
        self,
        slot_id: str,
        display_name: str = "",
        auth_mode: str = "custom_api",
        api_base_url: str = "",
        api_key: str = "",
        api_model: str = "",
        available_models: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Create or update an official OpenAI API or third-party OpenAI-compatible API slot."""
        sid = (slot_id or "").strip().lower()
        if not SLOT_ID_RE.match(sid):
            return {"ok": False, "error": "槽位 ID 仅允许小写字母、数字和连字符（长度 2-32）"}
        if sid == "local-default":
            return {"ok": False, "error": "本机默认槽位专用于 ~/.codex OAuth，请为 API 填写独立槽位 ID（如 openai-api 或 relay-1）"}

        mode = "openai_api" if auth_mode == "openai_api" else "custom_api"
        norm_base = _normalize_api_base_url(api_base_url, mode)
        if not norm_base:
            return {"ok": False, "error": "第三方 API 必须填写 Base URL（例如 https://your-relay.com/v1）"}

        with self._mutex:
            existing = self.slots.get(sid)
            final_key = (api_key or "").strip() or (existing.api_key if existing else "")
            if not final_key:
                return {"ok": False, "error": "请填写 API Key"}

            slot_dir = (self.slots_root / sid).resolve()
            slot_dir.mkdir(parents=True, exist_ok=True)
            final_models = (
                [str(m).strip() for m in available_models if str(m).strip()]
                if available_models is not None
                else (list(existing.available_models) if existing else [])
            )
            final_model = (api_model or "").strip() or (existing.api_model if existing else "")
            if not final_model and final_models:
                final_model = final_models[0]
            if final_model and final_model not in final_models:
                final_models = [final_model] + final_models

            host = _extract_host(norm_base)
            plan_label = "OPENAI API" if mode == "openai_api" else "第三方 API"
            dname = (display_name or "").strip() or (existing.display_name if existing else sid)

            if existing:
                slot = existing
                if norm_base != existing.api_base_url or final_key != existing.api_key:
                    slot.quota_protocol = ""
                    slot.balance_status = "unknown"
                    slot.balance_remaining = None
                    slot.balance_total = None
                    slot.balance_unit = ""
                    slot.balance_low = False
                    slot.balance_updated_at = 0.0
                    slot.balance_text = ""
                slot.display_name = dname
                slot.auth_mode = mode
                slot.api_base_url = norm_base
                slot.api_key = final_key
                slot.api_model = final_model
                slot.available_models = final_models
            else:
                slot = AccountSlot(
                    slot_id=sid,
                    display_name=dname,
                    codex_home=str(slot_dir),
                    is_builtin_default=False,
                    is_default=False,
                    auth_mode=mode,
                    api_base_url=norm_base,
                    api_key=final_key,
                    api_model=final_model,
                    available_models=final_models,
                )
                self.slots[sid] = slot

            slot.logged_in = True
            slot.email = host
            slot.plan_type = plan_label
            slot.weekly_used_pct = 0.0
            slot.weekly_remaining_pct = 100.0
            slot.weekly_resets_at = "API 按量计费"
            slot.last_checked_at = time.time()
            slot.last_error = ""
            self._write_slot_api_config(slot)
            self._save_state()

        return {
            "ok": True,
            "slot_id": sid,
            "message": f"已保存并接入 {plan_label} 槽位 '{dname}'（端点: {host}，模型: {final_model or '待选'}）",
        }

    def update_slot_model(self, slot_id: str, model: str) -> Dict[str, Any]:
        m = (model or "").strip()
        if not m:
            return {"ok": False, "error": "模型名称不能为空"}
        with self._mutex:
            slot = self.slots.get(slot_id)
            if not slot:
                return {"ok": False, "error": f"槽位不存在: {slot_id}"}
            if m == "cli-default" and slot.auth_mode not in ("openai_api", "custom_api"):
                slot.api_model = ""
                self._save_state()
                return {"ok": True, "message": f"槽位 '{slot.display_name}' 已恢复跟随 CLI 默认模型"}
            slot.api_model = m
            if m not in slot.available_models:
                slot.available_models = [m] + list(slot.available_models)
            if slot.auth_mode in ("openai_api", "custom_api"):
                self._write_slot_api_config(slot)
            self._save_state()
        return {"ok": True, "message": f"槽位 '{slot.display_name}' 默认模型已切换为 {m}"}
