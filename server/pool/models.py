"""Shared data models and basic utilities for the Codex pool."""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from typing import List, Optional


SLOT_ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$")


DEFAULT_OPENAI_API_BASE = "https://api.openai.com/v1"


def _mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return "*" * len(k)
    return f"{k[:6]}...{k[-4:]}"


def _normalize_api_base_url(base_url: str, auth_mode: str = "custom_api") -> str:
    raw = (base_url or "").strip().rstrip("/")
    if not raw:
        return DEFAULT_OPENAI_API_BASE if auth_mode == "openai_api" else ""
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    return raw


def _ensure_v1_path(base_url: str) -> str:
    """Append /v1 when a provider URL has an empty path (e.g. https://cn.sidrune.ai -> https://cn.sidrune.ai/v1)."""
    if not base_url:
        return ""
    try:
        parsed = urllib.parse.urlparse(base_url)
        if not (parsed.path or "").strip("/"):
            return base_url.rstrip("/") + "/v1"
    except Exception:
        pass
    return base_url.rstrip("/")


def _extract_host(url: str) -> str:
    try:
        parsed = urllib.parse.urlparse(url)
        return parsed.netloc or url
    except Exception:
        return url


def _toml_escape(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace('"', '\\"')


@dataclass
class AccountSlot:
    slot_id: str
    display_name: str
    codex_home: str
    is_builtin_default: bool = False
    is_default: bool = False
    auth_mode: str = "oauth"  # "oauth" | "openai_api" | "custom_api"
    api_base_url: str = ""
    api_key: str = ""
    api_model: str = ""
    available_models: List[str] = field(default_factory=list)
    logged_in: bool = False
    email: str = ""
    plan_type: str = "未登录"
    weekly_used_pct: float = 0.0
    weekly_remaining_pct: float = 0.0
    weekly_resets_at: str = "未登录"
    five_hour_used_pct: Optional[float] = None
    five_hour_resets_at: str = ""
    session_in_tokens: int = 0
    session_out_tokens: int = 0
    today_tokens: int = 0
    week_tokens: int = 0
    lifetime_tokens: int = 0
    active_tasks: int = 0
    last_checked_at: float = 0.0
    last_error: str = ""
    quota_protocol: str = ""
    balance_status: str = "unknown"
    balance_remaining: Optional[float] = None
    balance_total: Optional[float] = None
    balance_unit: str = ""
    balance_low: bool = False
    balance_updated_at: float = 0.0
    balance_text: str = ""


@dataclass
class SwarmTaskItem:
    task_id: str
    title: str
    mode: str  # "work" | "review" | "research" | "resume" | "check"
    engine: str  # "codex" | "native"
    slot_id: str
    slot_label: str
    model: str
    service_tier: str
    reasoning_effort: str
    workspace_dir: str
    owned_paths: List[str]
    state_doc_path: str
    status: str  # "queued" | "running" | "completed" | "failed" | "cancelled" | "boundary_violation" | "native_delegated"
    created_at: float
    started_at: float = 0.0
    finished_at: float = 0.0
    session_id: str = ""
    in_tokens: int = 0
    out_tokens: int = 0
    changed_files: List[str] = field(default_factory=list)
    boundary_violations: List[str] = field(default_factory=list)
    summary: str = ""
    error: str = ""
    log_path: str = ""
