"""顾问关口账本、路由建议与蜂群快照。"""
import json
import math
import os
import posixpath
import re
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import PLUGIN_ROOT, make_error, validate_enum

ALLOWED_GATES = ("auto_judge", "visual_or_tone", "major_plan_fork", "rework_arbitration")
_GATE_KEYWORDS = (
    ("rework_arbitration", "2 轮返工后仲裁", (
        "返工", "卡壳", "死循环", "连续失败", "两轮", "2轮", "2 轮", "仲裁", "反复报错", "回滚",
        "rework", "stuck", "arbitration", "regression", "loop", "deadlock",
    )),
    ("visual_or_tone", "视觉/调性定调", (
        "视觉", "审美", "调性", "配色", "排版", "交互", "体验", "布局", "风格", "文案语气", "页面设计", "UI", "UX",
        "动效", "设计稿", "界面", "主题", "visual", "tone", "aesthetic", "layout", "theme", "typography", "design",
    )),
    ("major_plan_fork", "重大架构分叉", (
        "架构", "重构", "分叉", "选型", "迁移", "数据库", "协议", "安全", "权限", "并发", "权衡", "核心接口", "拆分",
        "方案对比", "architecture", "refactor", "migration", "protocol", "security", "trade-off", "tradeoff", "fork",
    )),
)
_ASCII_GATE_PATTERNS = {
    kw: re.compile(rf"(?<![A-Za-z0-9_]){re.escape(kw)}(?![A-Za-z0-9_])", re.IGNORECASE | re.ASCII)
    for _, _, keywords in _GATE_KEYWORDS
    for kw in keywords if kw.isascii()
}


def assess_advisor_gate(
    user_goal: str,
    verified_facts: str = "",
    option_a: str = "",
    option_b: str = "",
) -> Dict[str, Any]:
    """Zero-token local heuristic deciding whether a task merits scarce Claude advisor review."""
    text = "\n".join(part for part in (user_goal, verified_facts, option_a, option_b) if part).strip()
    lower = text.lower()
    for gate_id, label, keywords in _GATE_KEYWORDS:
        hits = [
            kw for kw in keywords
            if (_ASCII_GATE_PATTERNS[kw].search(text) if kw.isascii() else kw.lower() in lower)
        ]
        if hits:
            return {
                "needed": True,
                "resolved_gate": gate_id,
                "resolved_label": label,
                "matched_signals": hits[:4],
                "reason": f"自判命中【{label}】信号（{', '.join(hits[:3])}），建议请稀缺顾问把关。",
            }
    opt_a = (option_a or "").strip()
    opt_b = (option_b or "").strip()
    placeholder_opts = {"", "见上述上下文", "请提出更优替代方案"}
    if opt_a not in placeholder_opts and opt_b not in placeholder_opts and opt_a != opt_b:
        return {
            "needed": True,
            "resolved_gate": "major_plan_fork",
            "resolved_label": "重大架构分叉",
            "matched_signals": ["dual_options"],
            "reason": "检测到明确的 A/B 双候选方案权衡，自判归类为【重大架构分叉】交由顾问把关。",
        }
    return {
        "needed": False,
        "resolved_gate": "auto_judge",
        "resolved_label": "智能自判（无需把关）",
        "matched_signals": [],
        "reason": "未检测到视觉定调、重大架构分叉或返工仲裁等高杠杆信号，常规任务由总指挥直接推进即可，已省下稀缺顾问配额。",
    }
_BRIEF = ("关口 {{GATE_TYPE}}\n老板目标：{{USER_GOAL}}\n已核验事实：\n{{VERIFIED_FACTS}}\n"
          "方案 A：{{OPTION_A}}\n方案 B：{{OPTION_B}}\n无需工具，限 500 字给出推荐、风险与下一步。")
_NODES = (("hub", "调度中枢", "#5489ff", "#9adfff", 1.2),
          ("executor", "主力施工", "#22b898", "#a0efce", 1.0),
          ("advisor", "稀缺顾问", "#d78051", "#ffd0a0", 0.9))


def compile_advisor_brief(gate: str, user_goal: str, verified_facts: str = "",
                          option_a: str = "", option_b: str = "") -> str:
    try:
        template = (PLUGIN_ROOT / "templates" / "ADVISOR_GATE_BRIEF.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        template = _BRIEF
    fields = dict(GATE_TYPE=gate, USER_GOAL=user_goal, VERIFIED_FACTS="\n".join(verified_facts.splitlines()[:10]),
                  OPTION_A=option_a, OPTION_B=option_b)
    return re.sub(r"\{\{(GATE_TYPE|USER_GOAL|VERIFIED_FACTS|OPTION_A|OPTION_B)\}\}",
                  lambda match: fields[match[1]], template)


def _utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def _budget(state, pct, now, project="", max_calls=3):
    base_limit = max_calls
    if not isinstance(base_limit, int) or isinstance(base_limit, bool) or not 1 <= base_limit <= 50:
        base_limit = 3
    if pct is None:
        limit, mode = min(2, base_limit), "unknown_quota"
    elif pct < 30:
        limit, mode = 0, "circuit_breaker"
    else:
        limit, mode = base_limit, "normal"
    proj_key = _path(project)
    cutoff = now - 18000
    window = [r for r in reversed(state.get("gates", []))
              if cutoff < r["ts"] <= now and _path(r.get("project") or "") == proj_key]
    overflow_used = 0
    for field in ("overflow_records", "overflow_ts"):
        for item in state.get(field, []):
            if isinstance(item, dict):
                if cutoff < item.get("ts", 0) <= now and _path(item.get("project") or "") == proj_key:
                    overflow_used += 1
            # 旧版纯时间戳无法归属具体项目，只计入未绑定桶。
            elif field == "overflow_ts" and proj_key == "" and isinstance(item, (int, float)) and cutoff < item <= now:
                overflow_used += 1
    used = len(window) + overflow_used
    return dict(limit=limit, used=used, remaining=max(0, limit - used),
                window_hours=5.0, mode=mode, recent=window[:10], configured_limit=base_limit)


def _path(value):
    s = str(value or "").strip().replace("\\", "/")
    return posixpath.normpath(s).rstrip("/").casefold() if s else ""


def _project_matches(project, rule):
    if not rule or not project:
        return False
    if "/" in rule and "/" in project:
        return rule == project
    return posixpath.basename(rule) == posixpath.basename(project)


def _num(value):
    return type(value) in (float, int) and math.isfinite(value)


def _pct(value):
    return value if _num(value) and 0 <= value <= 100 else None


def _agy_quota(status, group, label):
    data = status.get(group) or {}
    five = _pct(data.get("five_hour_remaining_pct"))
    week = _pct(data.get("weekly_remaining_pct"))
    use_week = week is not None and (five is None or group == "claude" and week < five)
    remaining = week if use_week else five
    login = data.get("logged_in", status.get("logged_in"))
    state = "unavailable"
    if status.get("installed") is not False:
        if login is False:
            state = "unauthenticated"
        elif remaining is not None:
            state = "ok"
    return dict(label=label, provider="Antigravity", five_hour_remaining_pct=five, weekly_remaining_pct=week,
                remaining_pct=remaining, resets_at=data.get("weekly_resets_at" if use_week else "five_hour_resets_at") or "",
                logged_in=bool(login), status=state)


def _executor_quota(slots, settings):
    connected = [s for s in slots if s.get("logged_in")]
    oauth = [s for s in connected if s.get("auth_mode", "oauth") == "oauth"]
    values, resets = [], []
    for slot in oauth:
        pct, reset = _pct(slot.get("weekly_remaining_pct")), slot.get("weekly_resets_at")
        if pct is None or reset in ("待刷新", "未登录"):
            continue
        values.append(pct)
        if reset and reset != "未知":
            resets.append(reset)
    if not oauth:
        for slot in connected:
            left, total = slot.get("balance_remaining"), slot.get("balance_total")
            if _num(left) and _num(total) and 0 <= left <= total and total > 0:
                values.append(100 * (left / total))
    return dict(label="Executor · 施工蜂群", provider="Codex / API" if settings.get("codex_enabled", True) else "Native",
                remaining_pct=max(values, default=None), avg_remaining_pct=sum(values) / len(values) if values else None,
                resets_at=min(resets, default=""), connected_slots=len(connected), total_slots=len(slots),
                active_tasks=sum(s.get("active_tasks", 0) for s in connected))


def _body(task):
    if task.get("engine") == "agy" and "claude" in (task.get("model") or "").lower():
        return "advisor"
    if task.get("mode") == "review" and task.get("slot_id") == "antigravity-native":
        return "hub"
    return "executor"


def _orbit(quotas, tasks, locks, gates, now):
    by_id = {t["task_id"]: t for t in tasks if t.get("task_id")}
    live = {k: t for k, t in by_id.items() if t.get("status") == "running"}
    for lock in locks:
        if lock.get("engine") == "native" and lock.get("task_id"):
            key = lock["task_id"]
            live[key] = {**lock, **by_id.get(key, {})}
            by_id[key] = live[key]
    satellites = {k: [] for k in quotas}
    for key, task in live.items():
        start = task.get("started_at") or task.get("acquired_at")
        elapsed = max(0, now - start) if start else task.get("held_seconds", 0)
        satellites[_body(task)].append(dict(id=key, label=task.get("title") or task.get("worker_name") or key,
            task_id=key, mode=task.get("mode", ""), model=task.get("model", ""),
            elapsed_seconds=elapsed if "acquired_at" in task else task.get("elapsed_seconds", elapsed)))
    nodes = []
    for key, role, color, accent, radius in _NODES:
        quota, workers = quotas[key], satellites[key]
        pct = quota["remaining_pct"]
        pressure = "unknown" if pct is None else "critical" if pct < 20 else "warning" if pct < 30 else "normal"
        nodes.append(dict(id=key, name=quota["label"], provider=quota["provider"], role_zh=role,
                          color=color, accent=accent, radius=radius, remaining_pct=pct, pressure=pressure,
                          active=bool(workers), concurrent=len(workers), satellites=workers[:8]))

    events = []
    def event(key, source, target, kind, label, ts, running=False):
        events.append(dict(id=f"{kind}-{key}", source=source, target=target, kind=kind, label=label,
                           ts=ts, active=running or (ts > 0 and 0 <= now - ts <= 180)))

    def latest(t):
        return t.get("finished_at") or t.get("started_at") or t.get("acquired_at") or t.get("created_at") or 0

    for task in sorted(by_id.values(), key=latest, reverse=True)[:12]:
        key, body = task["task_id"], _body(task)
        if body == "hub" or task.get("status") == "queued":
            continue
        label = task.get("title") or task.get("worker_name") or key
        start = task.get("started_at") or task.get("acquired_at") or task.get("created_at") or 0
        event(key, "hub", body, "consult" if body == "advisor" else "dispatch", label, start, key in live)
        if task.get("status") == "completed":
            event(key, body, "hub", "receipt", label, task.get("finished_at") or 0)
    for gate in gates[-12:]:
        event(gate["event_id"], "hub", "advisor", "gate", gate["gate"], gate["ts"])
    events.sort(key=lambda e: e["ts"], reverse=True)
    links = {}
    for e in events:
        pair = (e["source"], e["target"])
        link = links.setdefault(pair, dict(source=pair[0], target=pair[1], active=False))
        link["active"] |= e["active"]
    return dict(nodes=nodes, links=list(links.values()), events=events[:12])


class AdvisorGateStore:
    # 同一进程内，指向同一账本的不同实例也必须串行执行读改写。
    _lock = threading.RLock()
    compile_advisor_brief = staticmethod(compile_advisor_brief)

    def __init__(self, state_file: Path):
        self.state_file = Path(state_file)

    def _read(self):
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"gates": [], "decisions": []}

    def _save(self, state):
        parent = self.state_file.parent
        parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=parent, delete=False)
        try:
            with tmp:
                json.dump(state, tmp, ensure_ascii=False)
            os.replace(tmp.name, self.state_file)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    def get_gate_budget(self, advisor_pct: Optional[float] = None, now_ts: Optional[float] = None,
                        project: str = "", max_calls: int = 3) -> Dict[str, Any]:
        with self._lock:
            return _budget(self._read(), advisor_pct, time.time() if now_ts is None else now_ts,
                           project=project, max_calls=max_calls)

    def reserve_gate(self, event_id: str, gate: str, reason: str = "", override: bool = False,
                     advisor_pct: Optional[float] = None, project: str = "", max_calls: int = 3) -> Dict[str, Any]:
        error = validate_enum(gate, ALLOWED_GATES, "gate")
        if error:
            return error
        event_id = event_id.strip() or "gate-" + uuid.uuid4().hex[:8]
        with self._lock:
            state, now = self._read(), time.time()
            records = state["gates"]
            if any(r["event_id"] == event_id for r in records):
                return make_error("DUPLICATE_EVENT", "此事件已预留关口", allowed=False)
            budget = _budget(state, advisor_pct, now, project=project, max_calls=max_calls)
            if not budget["remaining"] and not override:
                code = "ADVISOR_CIRCUIT_BREAKER" if budget["limit"] == 0 else "GATE_BUDGET_EXHAUSTED"
                return make_error(code, "顾问额度触发熔断" if not budget["limit"] else "本窗口关口已用尽",
                                  allowed=False, budget=budget)
            rec = dict(event_id=event_id, gate=gate, reason=reason, override=bool(override), project=project,
                       at=_utc(now), ts=now)
            records.append(rec)
            # 保留被挤出明细的项目归属，直到滚动窗口过期。
            if len(records) > 200 or "overflow_records" in state:
                overflow = state.get("overflow_records", [])
                overflow.extend({"ts": r["ts"], "project": _path(r.get("project") or "")}
                                for r in records[:-200])
                state["overflow_records"] = [item for item in overflow if item["ts"] > now - 18000]
            if "overflow_ts" in state:
                state["overflow_ts"] = [ts for ts in state["overflow_ts"]
                                        if (ts.get("ts", 0) if isinstance(ts, dict) else ts) > now - 18000]
            state["gates"] = records[-200:]
            self._save(state)
            return dict(ok=True, allowed=True, override=bool(override), record=rec,
                        budget=_budget(state, advisor_pct, now, project=project, max_calls=max_calls))

    def release_gate_reservation(self, event_id: str) -> Dict[str, Any]:
        with self._lock:
            if not isinstance(event_id, str) or not event_id:
                return dict(ok=True, released=False, event_id="")
            state = self._read()
            records = state["gates"]
            retained = [r for r in records if r.get("event_id") != event_id]
            released = len(retained) != len(records)
            if released:
                state["gates"] = retained
                self._save(state)
            return dict(ok=True, released=released, event_id=event_id)

    def evaluate_routing(self, gemini_pct: Optional[float], executor_pct: Optional[float], claude_pct: Optional[float],
                         must_consult_projects: Optional[List[str]] = None, project: str = "",
                         max_calls: int = 3) -> Dict[str, Any]:
        if executor_pct is not None and executor_pct < 20:
            tier, summary = "executor_recovery", "执行池额度偏低，轻量活直办，重活暂缓"
        elif gemini_pct is not None and gemini_pct < 30:
            tier, summary = "hub_thin", "中枢余量偏低，进入瘦身中枢模式"
        elif claude_pct is not None and claude_pct < 30:
            tier, summary = "advisor_breaker", "Claude 顾问触发低额熔断，仅手动覆盖放行"
        elif gemini_pct is None and executor_pct is None and claude_pct is None:
            tier, summary = "unknown_conservative", "等待额度同步，常规保守三轨"
        else:
            tier, summary = "standard_3track", "常规三轨：Gemini 调度 + Codex/API 主力施工 + Claude 三关口把关"
        project = _path(project)
        consult = any(_project_matches(project, _path(p)) for p in must_consult_projects or [])
        return dict(tier=tier, summary=summary + ("。重要项目直请顾问生效" if consult else ""),
                    must_consult=consult, gate_budget=self.get_gate_budget(claude_pct, project=project, max_calls=max_calls))

    def create_decision(self, question: str, options: List[str], recommended: str = "", task_id: str = "") -> Dict[str, Any]:
        if not isinstance(question, str) or not question.strip():
            return make_error("INVALID_ARGUMENT", "question 必须为非空字符串")
        if not isinstance(options, list) or not 1 <= len(options) <= 6 or not all(isinstance(s, str) and s.strip() for s in options):
            return make_error("INVALID_ARGUMENT", "options 必须含 1 至 6 个非空字符串")
        with self._lock:
            state = self._read()
            item = dict(decision_id="dec-" + uuid.uuid4().hex[:8], question=question.strip(), options=[s.strip() for s in options],
                        recommended=recommended, task_id=task_id, status="pending", created_at=_utc(time.time()))
            state["decisions"] = (state["decisions"] + [item])[-50:]
            self._save(state)
            return dict(ok=True, decision=item)

    def _update_decision(self, decision_id, **changes):
        with self._lock:
            state = self._read()
            for item in state["decisions"]:
                if item["decision_id"] == decision_id:
                    item.update(changes)
                    self._save(state)
                    return dict(ok=True, decision=item)
            return make_error("INVALID_ARGUMENT", "找不到该决策")

    def resolve_decision(self, decision_id: str, chosen: str) -> Dict[str, Any]:
        if not isinstance(chosen, str) or not chosen.strip():
            return make_error("INVALID_ARGUMENT", "chosen 必须为非空字符串")
        return self._update_decision(decision_id, status="resolved", chosen=chosen.strip(), resolved_at=_utc(time.time()))

    def dismiss_decision(self, decision_id: str) -> Dict[str, Any]:
        return self._update_decision(decision_id, status="dismissed")

    def list_decisions(self, include_resolved: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            items = self._read()["decisions"][::-1]
            if include_resolved:
                return items
            resolved = sorted((i for i in items if i["status"] == "resolved"), key=lambda i: i.get("resolved_at") or "", reverse=True)
            recent = {i["decision_id"] for i in resolved[:5]}
            return [i for i in items if i["status"] == "pending" or i["decision_id"] in recent]

    def build_tribody_snapshot(self, agy_status: Dict[str, Any], slots: List[Dict[str, Any]], tasks: List[Dict[str, Any]],
                               locks: List[Dict[str, Any]], settings: Dict[str, Any]) -> Dict[str, Any]:
        hub = _agy_quota(agy_status, "gemini", "Hub · Gemini")
        advisor = _agy_quota(agy_status, "claude", "Advisor · Claude")
        executor = _executor_quota(slots, settings)
        quotas = dict(hub=hub, executor=executor, advisor=advisor)
        with self._lock:
            routing = self.evaluate_routing(hub["remaining_pct"], executor["remaining_pct"], advisor["remaining_pct"],
                                            settings.get("must_consult_projects"), settings.get("active_workspace_dir") or "",
                                            max_calls=settings.get("advisor_max_calls_per_5h", 3))
            decisions = self.list_decisions()
            gates = self._read()["gates"]
        return dict(quotas=quotas, routing=routing, gates=routing["gate_budget"], decisions=decisions,
                    orbit=_orbit(quotas, tasks, locks, gates, time.time()))
