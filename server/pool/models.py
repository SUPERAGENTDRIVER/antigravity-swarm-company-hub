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
    """Append /v1 when a provider URL has an empty path (e.g. https://your-relay.example.com -> https://your-relay.example.com/v1)."""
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
    hang_guard_triggered: bool = False
    sandbox_bypassed: bool = False
    sibling_touched: List[str] = field(default_factory=list)
    watchdog_triggered: bool = False
    failover_count: int = 0
    failover_history: List[str] = field(default_factory=list)


_NON_CODE_MODEL_TOKENS = (
    "gpt-image", "-image", "dall-e", "tts", "whisper", "embedding", "moderation", "realtime", "audio",
)
EXPLICIT_REASONING_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")
ALLOWED_REASONING_EFFORTS = ("auto",) + EXPLICIT_REASONING_EFFORTS


def _canonical_gpt_model(name: str) -> str:
    """Normalize provider-prefixed GPT model IDs (e.g. 'auto/gpt-6.2-sol' -> 'gpt-6.2-sol')."""
    raw = str(name or "").strip()
    if not raw or raw == "cli-default":
        return ""
    if "/" in raw:
        raw = raw.rsplit("/", 1)[-1].strip()
    return raw


def _is_gpt_model_name(name: str) -> bool:
    """Return True if model ID belongs to GPT/Codex/o-series coding models (excluding image/audio)."""
    canon = _canonical_gpt_model(name).lower()
    if not canon:
        return False
    if any(tok in canon for tok in _NON_CODE_MODEL_TOKENS):
        return False
    return (
        canon.startswith("gpt-")
        or canon.startswith("codex")
        or canon in ("o1", "o3", "o4")
        or canon.startswith(("o1-", "o3-", "o4-"))
    )


def _slot_known_models(slot: AccountSlot) -> List[str]:
    models: List[str] = []
    for m in list(slot.available_models or []) + ([slot.api_model] if slot.api_model else []):
        s = str(m or "").strip()
        if s and s != "cli-default" and s not in models:
            models.append(s)
    return models


def _resolve_slot_model_for_target(slot: AccountSlot, target_model: str) -> Optional[str]:
    """Find the concrete model ID on `slot` that serves `target_model`, or None if unsupported."""
    target = str(target_model or "").strip()
    if not target or target == "cli-default":
        return None
    known = _slot_known_models(slot)
    if not known:
        return None
    if target in known:
        return target
    auto_prefixed = f"auto/{target}"
    if auto_prefixed in known:
        return auto_prefixed
    target_lower = target.lower()
    for m in known:
        if m.lower() == target_lower:
            return m
    for m in known:
        if m.lower() == auto_prefixed.lower():
            return m
    canon_target = _canonical_gpt_model(target).lower()
    if canon_target:
        for m in known:
            if _canonical_gpt_model(m).lower() == canon_target:
                return m
    return None


def _slot_has_usable_quota(slot: AccountSlot, reserve_pct: float = 3.0) -> bool:
    """Return True if the slot currently has usable balance/quota."""
    if not slot.logged_in:
        return False
    if slot.auth_mode in ("openai_api", "custom_api"):
        if slot.balance_status == "ok" and slot.balance_remaining is not None and slot.balance_remaining <= 0:
            return False
        return True
    if slot.weekly_remaining_pct <= reserve_pct:
        return False
    if slot.five_hour_used_pct is not None and slot.five_hour_used_pct >= (100.0 - reserve_pct):
        return False
    return True


def _slot_quota_score(slot: AccountSlot) -> float:
    """Compute a 0..100 quota health score across both OAuth and API slots."""
    if slot.auth_mode in ("openai_api", "custom_api"):
        st = slot.balance_status
        if st == "unlimited":
            return 98.0
        if st == "ok":
            rem = slot.balance_remaining
            tot = slot.balance_total
            if rem is not None and rem <= 0:
                return -100.0
            if tot is not None and tot > 0 and rem is not None:
                pct = max(0.0, min(100.0, (float(rem) / float(tot)) * 100.0))
                return pct - (25.0 if slot.balance_low else 0.0)
            return 25.0 if slot.balance_low else 85.0
        return 40.0 if st == "error" else 75.0
    score = float(slot.weekly_remaining_pct)
    if slot.five_hour_used_pct is not None:
        score = min(score, max(0.0, 100.0 - float(slot.five_hour_used_pct)))
    return score
