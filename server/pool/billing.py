"""API balance protocol probing and short-lived balance caching."""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import replace
from typing import Any, Dict, Set, Tuple

from .models import AccountSlot, _normalize_api_base_url
from .proxy_net import http_get_json_adaptive


def split_api_roots(base_url: str, auth_mode: str = "custom_api") -> Tuple[str, str]:
    norm = _normalize_api_base_url(base_url, auth_mode).rstrip("/")
    if not norm:
        return "", ""
    if norm.lower().endswith("/v1"):
        root_base = norm[:-3].rstrip("/")
    else:
        root_base = norm
    return root_base, root_base + "/v1"


def _extract_v1_usage_balance(data: Dict[str, Any]) -> Tuple[str, Any, Any, str]:
    """Parse Sub2API / relay `/v1/usage` payloads (`remaining`, optional `quota`/`subscription` limit, `unit`)."""
    body = data.get("data") if isinstance(data.get("data"), dict) else data
    if bool(body.get("unlimited_quota") or body.get("unlimited")):
        return "unlimited", None, None, ""

    quota_obj = body.get("quota") if isinstance(body.get("quota"), dict) else {}
    sub_obj = body.get("subscription") if isinstance(body.get("subscription"), dict) else {}

    raw_rem = None
    for src, key in (
        (body, "remaining"),
        (body, "balance"),
        (body, "available"),
        (quota_obj, "remaining"),
        (sub_obj, "remaining"),
    ):
        if key in src and src[key] is not None:
            raw_rem = src[key]
            break

    rem = None
    if raw_rem is not None:
        rem = round(float(raw_rem), 4)
    else:
        for obj in (quota_obj, sub_obj):
            if obj.get("limit") is not None and obj.get("used") is not None:
                rem = round(max(0.0, float(obj["limit"]) - float(obj["used"])), 4)
                break
    if rem is None:
        raise ValueError("missing remaining balance")

    tot = None
    for src, key in (
        (body, "total"),
        (body, "limit"),
        (body, "quota_limit"),
        (quota_obj, "limit"),
        (sub_obj, "limit"),
    ):
        val = src.get(key)
        if val is not None:
            parsed_tot = float(val)
            if parsed_tot > 0:
                tot = round(parsed_tot, 4)
                break

    if tot is None:
        for src, key in ((body, "used"), (quota_obj, "used"), (sub_obj, "used")):
            val = src.get(key)
            if val is not None and float(val) > 0:
                tot = round(rem + float(val), 4)
                break

    if tot is not None and tot >= 1e8:
        return "unlimited", None, None, ""

    unit = str(body.get("unit") or body.get("currency") or "USD")
    return "ok", rem, tot, unit


def probe_slot_balance(slot: AccountSlot, timeout: float = 3.0) -> Dict[str, Any]:
    if slot.auth_mode not in ("openai_api", "custom_api") or not slot.api_key.strip():
        return {"ok": True, "skipped": True}

    root_base, v1_base = split_api_roots(slot.api_base_url, slot.auth_mode)
    headers = {"Authorization": f"Bearer {slot.api_key.strip()}"}
    order = ["new_api", "v1_usage", "billing_sub", "credit_grants"]
    if slot.quota_protocol in order:
        order.remove(slot.quota_protocol)
        order.insert(0, slot.quota_protocol)

    unsupported = False
    for protocol in order:
        balance_status = "ok"
        rem = None
        tot = None
        unit = ""
        if protocol == "new_api":
            url = f"{root_base}/api/usage/token"
        elif protocol == "v1_usage":
            url = f"{v1_base}/usage"
        elif protocol == "billing_sub":
            url = f"{v1_base}/dashboard/billing/subscription"
        else:
            url = f"{v1_base}/dashboard/billing/credit_grants"
        status, data, _ = http_get_json_adaptive(
            url, headers=headers, base_for_proxy=root_base, timeout=timeout
        )
        if status == 0:
            break
        if status != 200 or not isinstance(data, dict):
            continue

        try:
            if protocol == "new_api":
                body = data.get("data") if isinstance(data.get("data"), dict) else data
                if not any(key in body for key in ("unlimited_quota", "total_available", "total_granted")):
                    continue
                if bool(body.get("unlimited_quota")):
                    balance_status = "unlimited"
                else:
                    if "total_available" in body:
                        rem = float(body.get("total_available"))
                    else:
                        rem = float(body.get("total_granted")) - float(body.get("total_used"))
                    tot = float(body.get("total_granted", rem))
                    unit = str(body.get("currency") or body.get("unit") or "额度")
            elif protocol == "v1_usage":
                balance_status, rem, tot, unit = _extract_v1_usage_balance(data)
            elif protocol == "billing_sub":
                if "hard_limit_usd" not in data and "system_hard_limit_usd" not in data:
                    continue
                limit = data.get("hard_limit_usd")
                tot = float(limit if limit is not None else data.get("system_hard_limit_usd") or 0.0)
                if tot >= 1e8:
                    balance_status = "unlimited"
                    tot = None
                else:
                    today = dt.date.today()
                    start = (today - dt.timedelta(days=99)).isoformat()
                    end = (today + dt.timedelta(days=1)).isoformat()
                    u_status, u_data, _ = http_get_json_adaptive(
                        f"{v1_base}/dashboard/billing/usage?start_date={start}&end_date={end}",
                        headers=headers,
                        base_for_proxy=root_base,
                        timeout=timeout,
                    )
                    if u_status == 0:
                        break
                    used = 0.0
                    if u_status == 200 and isinstance(u_data, dict) and "total_usage" in u_data:
                        try:
                            used = float(u_data.get("total_usage") or 0.0) / 100.0
                        except (TypeError, ValueError, OverflowError):
                            pass
                    rem = round(max(0.0, tot - used), 4)
                    tot = round(tot, 4)
                    unit = "USD"
            else:
                if "total_available" not in data or "total_granted" not in data:
                    continue
                rem = round(float(data.get("total_available") or 0.0), 4)
                tot = round(float(data.get("total_granted") or 0.0), 4)
                unit = str(data.get("currency") or "USD")
        except (TypeError, ValueError, OverflowError):
            continue

        low = balance_status == "ok" and (rem <= 0 or (tot is not None and tot > 0 and rem / tot < 0.10))
        if balance_status == "unlimited":
            text = "无限额"
        elif tot is not None:
            text = f"{rem:g} / {tot:g} {unit}"
        else:
            text = f"{rem:g} {unit}"
        slot.quota_protocol = protocol
        return {
            "ok": True,
            "quota_protocol": protocol,
            "balance_status": balance_status,
            "balance_remaining": rem,
            "balance_total": tot,
            "balance_unit": unit,
            "balance_low": low,
            "balance_updated_at": time.time(),
            "balance_text": text,
        }

    else:
        unsupported = True

    return {
        "ok": unsupported,
        "quota_protocol": slot.quota_protocol,
        "balance_status": "unsupported" if unsupported else "error",
        "balance_remaining": None if unsupported else slot.balance_remaining,
        "balance_total": None if unsupported else slot.balance_total,
        "balance_unit": "" if unsupported else slot.balance_unit,
        "balance_low": False if unsupported else slot.balance_low,
        "balance_updated_at": time.time(),
        "balance_text": "余额接口未开放" if unsupported else "余额查询不可达",
    }


class BillingMixin:
    def refresh_slot_balance(self, slot_id: str, force: bool = False, ttl_sec: float = 60.0) -> Dict[str, Any]:
        with self._mutex:
            slot = self.slots.get(slot_id)
            if slot is None:
                return {"ok": False, "error": f"槽位不存在: {slot_id}"}
            if slot.auth_mode not in ("openai_api", "custom_api") or not slot.api_key.strip():
                return {"ok": True, "skipped": True}
            slot_copy = replace(slot)
            if not force and slot.balance_updated_at > 0 and time.time() - slot.balance_updated_at < ttl_sec:
                return {
                    "ok": slot.balance_status != "error",
                    "quota_protocol": slot.quota_protocol,
                    "balance_status": slot.balance_status,
                    "balance_remaining": slot.balance_remaining,
                    "balance_total": slot.balance_total,
                    "balance_unit": slot.balance_unit,
                    "balance_low": slot.balance_low,
                    "balance_updated_at": slot.balance_updated_at,
                    "balance_text": slot.balance_text,
                }

        res = probe_slot_balance(slot_copy, timeout=3.0)
        with self._mutex:
            current = self.slots.get(slot_id)
            if current is not slot or (
                current.auth_mode, current.api_base_url, current.api_key
            ) != (slot_copy.auth_mode, slot_copy.api_base_url, slot_copy.api_key):
                return {"ok": True, "skipped": True}
            if res.get("quota_protocol"):
                current.quota_protocol = res["quota_protocol"]
            for name in (
                "balance_status", "balance_remaining", "balance_total", "balance_unit",
                "balance_low", "balance_updated_at", "balance_text",
            ):
                setattr(current, name, res[name])
            self._save_state()
        return res

    def maybe_refresh_slot_balance_async(self, slot_id: str, ttl_sec: float = 60.0) -> bool:
        def refresh_once() -> None:
            try:
                self.refresh_slot_balance(slot_id, force=True)
            finally:
                with self._mutex:
                    self._balance_inflight.discard(slot_id)

        with self._mutex:
            if not hasattr(self, "_balance_inflight"):
                self._balance_inflight: Set[str] = set()
            slot = self.slots.get(slot_id)
            if (
                slot is None
                or slot.auth_mode not in ("openai_api", "custom_api")
                or not slot.api_key.strip()
                or time.time() - slot.balance_updated_at < ttl_sec
                or slot_id in self._balance_inflight
            ):
                return False
            self._balance_inflight.add(slot_id)
            try:
                self._executor.submit(refresh_once)
            except Exception:
                self._balance_inflight.discard(slot_id)
                raise
        return True
