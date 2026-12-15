"""Token history scanning and dashboard telemetry for the Codex pool."""

from __future__ import annotations

import codecs
import datetime as dt
import json
import os
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .models import (
    AccountSlot,
    _canonical_gpt_model,
    _is_gpt_model_name,
    _mask_api_key,
    _slot_has_usable_quota,
)
from .codex_cli import discover_codex_binary
from config import get_server_runtime_meta, make_error
from state_manager import get_async_folder_pick_status, inspect_state_doc


def _read_log_tail(log_path: str, max_bytes: int = 4096, max_chars: int = 180) -> str:
    try:
        with open(log_path, "rb") as log_file:
            log_file.seek(0, os.SEEK_END)
            log_file.seek(max(0, log_file.tell() - max_bytes))
            text = log_file.read(max_bytes).decode("utf-8", errors="replace")
        text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)
        lines = []
        for line in text.splitlines():
            line = "".join(ch for ch in line if ch.isprintable() or ch.isspace())
            line = " ".join(line.split())
            if line:
                lines.append(line)
        tail = " | ".join(lines[-2:])
        if len(tail) > max_chars:
            tail = "..." + tail[-(max_chars - 3):] if max_chars > 3 else "." * max(0, max_chars)
        return tail
    except Exception:
        return ""


_TRANSCRIPT_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_TRANSCRIPT_ERROR = re.compile(
    r"^(?:ERROR:|Reconnecting\.{3}|\[?\d{4}-\d\d-\d\d[T ][\d:.+Z-]+\]?\s+ERROR\b"
    r"|Traceback \(most recent call last\)|\w*(?:Error|Exception):|failed(?: to\b|:)|fatal:)"
    r"|\b(?:Rejected\(|blocked by policy\b)",
    re.IGNORECASE,
)
_CODEX_MARKER = re.compile(
    r"^[ \t]*(?:(?:user|codex)[ \t]*\r?$|OpenAI Codex\b|tokens used\b|apply patch\b|patch:|diff --git "
    r"|<(?:context|instructions|environment_context|territory_lock)\b)|\b(?:succeeded in|exited)\b",
    re.MULTILINE,
)
_EXEC_RESULT = re.compile(r"\b(?:succeeded in|exited)\b.*$", re.IGNORECASE)
_PATCH_FILE = re.compile(r"^(?:\*\*\* (?:Update|Add|Delete) File: |[AMD] +|\+\+\+ (?:b/)?)(.+)")


def _read_transcript_chunk(
    log_path: Path, offset: int, max_bytes: int, api_keys: List[str]
) -> Tuple[int, int, int, str]:
    secrets = [k.encode("utf-8") for k in api_keys if k]
    max_secret_len = max((len(s) for s in secrets), default=0)
    try:
        with log_path.open("rb") as log:
            size = log.seek(0, os.SEEK_END)
            start = offset if 0 <= offset <= size else 0
            log.seek(start)
            budget = min(max(0, max_bytes), size - start)
            raw = log.read(budget)
            peek_extra = log.read(max(0, max_secret_len - len(raw))) if (raw and secrets and len(raw) < max_secret_len) else b""
    except FileNotFoundError:
        return 0, 0, 0, ""

    # Keep a possible key prefix on the same page as the rest of the key.
    truncated = start + len(raw) < size
    if raw and truncated and secrets:
        full_probe = raw + peek_extra
        for secret in secrets:
            if full_probe.startswith(secret) and len(raw) < len(secret):
                return start, start + len(secret), size, "[REDACTED]"
        pending = 0
        for secret in secrets:
            if raw.endswith(secret):
                break
            for n in range(min(len(secret) - 1, len(raw)), pending, -1):
                if raw.endswith(secret[:n]):
                    pending = n
                    break
        if pending and pending < len(raw):
            raw = raw[:-pending]

    # With final=False the decoder leaves an incomplete UTF-8 sequence for the next poll.
    text, consumed = codecs.utf_8_decode(raw, "replace", not truncated)
    return start, start + consumed, size, text


def _read_transcript_final(log_path: Path, engine: str, summary: str) -> str:
    try:
        if engine == "agy":
            data = json.loads(log_path.with_suffix(".stdout.json").read_text(encoding="utf-8-sig"))
            value = data.get("response") if isinstance(data, dict) else None
        else:
            value = log_path.with_suffix(".out.md").read_text(encoding="utf-8-sig")
        if isinstance(value, str) and value.strip():
            return value.strip()
    except (OSError, ValueError):
        pass
    return summary or ""


def _parse_transcript_events(
    raw_chunk: str, task_meta: Dict[str, Any], final_text: str = ""
) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    titles = {
        "prompt": "任务指令", "message": "模型消息", "exec": "执行命令",
        "patch": "文件变更", "error": "错误", "final": "最终回复",
    }

    def emit(kind: str, body: str, title: str = "", meta: str = "") -> None:
        if body or title or meta:
            events.append({
                "kind": kind, "title": title or titles[kind], "body": body, "meta": meta,
                "collapsed": kind in ("prompt", "exec", "patch"),
            })

    kind = "message"
    title = meta = ""
    lines: List[str] = []
    codex = task_meta.get("engine") != "agy" and _CODEX_MARKER.search(raw_chunk) is not None
    count_pending = False

    def switch(new_kind: str) -> None:
        nonlocal kind, title, meta
        emit(kind, "\n".join(lines).strip(), title, meta)
        lines.clear()
        kind, title, meta = new_kind, "", ""

    for line in raw_chunk.splitlines():
        marker = line.strip()
        if kind == "final":
            # The CLI prints a token count on its own line before the answer.
            if count_pending and not marker:
                continue
            if count_pending:
                count_pending = False
                if re.fullmatch(r"[\d,]+", marker):
                    continue
            lines.append(line)
            continue
        if (
            kind != "prompt"
            and not (codex and (line.startswith(("+", "-")) or (kind == "patch" and line.startswith(" "))))
            and _TRANSCRIPT_ERROR.search(marker)
        ):
            switch(kind if kind == "exec" else "message")
            emit("error", marker)
            continue
        if not codex:
            lines.append(line)
            continue
        if marker in ("user", "codex", "exec"):
            switch({"user": "prompt", "codex": "message", "exec": "exec"}[marker])
            continue
        if re.fullmatch(r"tokens used:?(?:\s+[\d,]+)?", marker):
            switch("final")
            count_pending = marker.rstrip(":") == "tokens used"
            continue
        if re.match(r"<(?:context|instructions|environment_context|territory_lock)\b", marker):
            if kind != "prompt":
                switch("prompt")
        elif marker.startswith(("apply patch", "patch:")):
            detail = marker.removeprefix("apply patch").removeprefix("patch:").lstrip(": ")
            if re.match(r"(?:completed|succeeded|exited|failed)\b", detail):
                if kind != "patch":
                    switch("patch")
                meta = detail
            else:
                switch("patch")
                title = detail
            continue
        elif marker.startswith("diff --git "):
            if kind != "patch" or any(item.startswith("diff --git ") for item in lines):
                switch("patch")
            title = marker.rsplit(" b/", 1)[-1]
        elif kind == "patch":
            match = _PATCH_FILE.match(marker)
            if match and not title:
                title = match.group(1)
            if re.match(r"(?:(?:apply_patch\S*)\s+)?(?:completed|succeeded in|exited|failed)\b", marker):
                meta = marker
                continue
        elif kind == "exec" and marker and not meta:
            result = _EXEC_RESULT.search(marker)
            if result and (not title or result.start() == 0):
                title = title or marker[:result.start()].strip()
                meta = result.group()
                continue
            if not title:
                title = marker
                continue
        lines.append(line)

    switch("message")
    if final_text and task_meta.get("status") != "running" and (not events or events[-1]["kind"] != "final"):
        emit("final", final_text)
    return events


class TelemetryMixin:
    def get_task_transcript(self, task_id: str, offset: int = 0, max_bytes: int = 65536) -> Dict[str, Any]:
        with self._mutex:
            t = self.tasks.get(task_id)
            if t is None:
                return make_error("NOT_FOUND", f"找不到任务: '{task_id}'")
            api_keys = [s.api_key for s in self.slots.values() if s.api_key]
            end_time = time.time() if t.status == "running" else t.finished_at
            elapsed = round(max(0.0, end_time - t.started_at), 1) if t.started_at > 0 else 0.0
            task_meta = {
                "task_id": t.task_id, "title": t.title, "mode": t.mode, "engine": t.engine,
                "slot_id": t.slot_id, "slot_label": t.slot_label, "model": t.model,
                "reasoning_effort": t.reasoning_effort, "status": t.status, "session_id": t.session_id,
                "elapsed_seconds": elapsed, "in_tokens": t.in_tokens, "out_tokens": t.out_tokens,
                "changed_files": list(t.changed_files), "boundary_violations": list(t.boundary_violations),
                "hang_guard_triggered": t.hang_guard_triggered, "error": t.error,
                "watchdog_triggered": t.watchdog_triggered,
                "failover_count": t.failover_count,
                "failover_history": list(t.failover_history),
            }
            log_path = Path(t.log_path) if t.log_path else self.logs_root / f"{t.task_id}.log"
            summary = t.summary

        api_keys.sort(key=len, reverse=True)

        def clean(text: str) -> str:
            text = _TRANSCRIPT_ANSI.sub("", text)
            for key in api_keys:
                text = text.replace(key, "[REDACTED]")
            return text

        task_meta["error"] = clean(task_meta["error"] or "")
        read_offset, next_offset, file_size, text = _read_transcript_chunk(log_path, offset, max_bytes, api_keys)
        raw_chunk = clean(text)
        status = task_meta["status"]
        final_text = ""
        if status != "running":
            final_text = clean(_read_transcript_final(log_path, task_meta["engine"], summary))
        truncated = next_offset < file_size
        events = _parse_transcript_events(raw_chunk, task_meta, final_text if not truncated else "")
        if events and events[-1]["kind"] == "final" and not final_text:
            final_text = events[-1]["body"]
        return {
            "ok": True, "task_id": task_meta["task_id"], "status": status, "elapsed_seconds": elapsed,
            "task": task_meta, "offset": read_offset, "next_offset": next_offset, "file_size": file_size,
            "truncated": truncated, "raw_chunk": raw_chunk,
            "events": events, "final_text": final_text,
        }

    def _scan_slot_token_history(self, slot: AccountSlot) -> Tuple[int, int, int]:
        """Aggregate today / 7-day / lifetime tokens from $CODEX_HOME/sessions/**/*.jsonl."""
        sessions_dir = Path(slot.codex_home) / "sessions"
        if not sessions_dir.is_dir():
            return 0, 0, 0

        now = dt.datetime.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        week_start = (now - dt.timedelta(days=7)).timestamp()

        today_sum = 0
        week_sum = 0
        life_sum = 0

        for root, _, files in os.walk(sessions_dir):
            for fn in files:
                if not fn.endswith(".jsonl"):
                    continue
                fpath = os.path.join(root, fn)
                try:
                    st = os.stat(fpath)
                except OSError:
                    continue

                cached = self._jsonl_cache.get(fpath)
                if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                    mtime_ts, file_in, file_out = cached[2], cached[3], cached[4]
                else:
                    file_in, file_out = self._extract_tokens_from_jsonl(fpath)
                    mtime_ts = st.st_mtime
                    self._jsonl_cache[fpath] = (st.st_mtime_ns, st.st_size, mtime_ts, file_in, file_out)

                total = file_in + file_out
                life_sum += total
                if mtime_ts >= week_start:
                    week_sum += total
                if mtime_ts >= today_start:
                    today_sum += total

        return today_sum, week_sum, life_sum

    @staticmethod
    def _extract_tokens_from_jsonl(fpath: str) -> Tuple[int, int]:
        max_total_in = 0
        max_total_out = 0
        sum_step_in = 0
        sum_step_out = 0
        try:
            with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if "token" not in line and "usage" not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    # Codex session JSONL stores either cumulative total_token_usage or per-turn usage
                    payload = obj.get("payload", obj) if isinstance(obj, dict) else {}
                    if not isinstance(payload, dict):
                        continue
                    info = payload.get("info") or payload
                    if isinstance(info, dict):
                        tot = info.get("total_token_usage") or info.get("tokenUsage", {}).get("total")
                        if isinstance(tot, dict):
                            ti = int(tot.get("input_tokens") or tot.get("inputTokens") or 0)
                            to = int(tot.get("output_tokens") or tot.get("outputTokens") or 0)
                            max_total_in = max(max_total_in, ti)
                            max_total_out = max(max_total_out, to)
                            continue
                    usage = payload.get("usage")
                    if isinstance(usage, dict):
                        sum_step_in += int(usage.get("input_tokens") or usage.get("inputTokens") or 0)
                        sum_step_out += int(usage.get("output_tokens") or usage.get("outputTokens") or 0)
        except OSError:
            pass

        if max_total_in > 0 or max_total_out > 0:
            return max_total_in, max_total_out
        return sum_step_in, sum_step_out

    def get_dashboard_snapshot(self, known_state_mtime_ns: int = 0) -> Dict[str, Any]:
        with self._mutex:
            now = time.time()
            updated_at_str = dt.datetime.fromtimestamp(now).strftime("%Y/%m/%d %H:%M:%S")
            settings_copy = dict(self.settings)
            ide_ws_copy = list(getattr(self, "ide_workspaces", []) or [])
            newly_ws_copy = list(getattr(self, "newly_opened_workspaces", []) or [])
            slots_list = []
            discovered_models_set = set()
            model_options: List[Dict[str, str]] = []
            gpt_pool_slots: Dict[str, List[Tuple[str, bool]]] = {}
            reserve_pct = float(self.settings.get("min_reserve_quota_pct", 3.0))
            api_keys = [s.api_key for s in self.slots.values() if s.api_key]
            for s in self.slots.values():
                item = asdict(s)
                # Never expose plaintext API key to UI snapshot
                raw_key = item.pop("api_key", "")
                item["has_api_key"] = bool(raw_key)
                item["api_key_masked"] = _mask_api_key(raw_key)
                last_error = item.get("last_error")
                if isinstance(last_error, str) and last_error:
                    for api_key in api_keys:
                        last_error = last_error.replace(api_key, "[REDACTED]")
                    item["last_error"] = last_error
                slot_models: List[str] = []
                for m in s.available_models:
                    if m and m not in slot_models:
                        slot_models.append(m)
                        discovered_models_set.add(m)
                if s.api_model:
                    if s.api_model not in slot_models:
                        slot_models.insert(0, s.api_model)
                    discovered_models_set.add(s.api_model)

                if s.auth_mode in ("openai_api", "custom_api") and s.logged_in:
                    for m in slot_models:
                        model_options.append(
                            {
                                "value": f"{s.slot_id}::{m}",
                                "label": f"{m}-{s.slot_id}",
                                "slot_id": s.slot_id,
                                "slot_name": s.display_name,
                                "model": m,
                                "group": f"{s.display_name} ({s.plan_type})",
                            }
                        )
                elif s.logged_in:
                    # OAuth / local-default slot: CLI default + live discovered models
                    oauth_models = ["cli-default"] + [m for m in slot_models if m != "cli-default"]
                    for m in oauth_models:
                        model_options.append(
                            {
                                "value": f"{s.slot_id}::{m}",
                                "label": f"{'跟随 CLI 默认' if m == 'cli-default' else m}-{s.slot_id}",
                                "slot_id": s.slot_id,
                                "slot_name": s.display_name,
                                "model": m,
                                "group": f"{s.display_name} (OAuth · {s.plan_type})",
                            }
                        )

                if s.logged_in:
                    slot_usable = _slot_has_usable_quota(s, reserve_pct)
                    seen_canon = set()
                    for m in slot_models:
                        if not _is_gpt_model_name(m):
                            continue
                        canon = _canonical_gpt_model(m)
                        if not canon or canon in seen_canon:
                            continue
                        seen_canon.add(canon)
                        gpt_pool_slots.setdefault(canon, []).append((s.slot_id, slot_usable))

                pending = self._pending_logins.get(s.slot_id)
                if pending and pending.get("proc"):
                    item["pending_auth_url"] = pending.get("auth_url", "")
                    item["pending_login_id"] = pending.get("login_id", "")
                else:
                    item["pending_auth_url"] = ""
                    item["pending_login_id"] = ""
                slots_list.append(item)
            if gpt_pool_slots:
                pool_opts: List[Dict[str, str]] = []
                for canon in sorted(gpt_pool_slots.keys(), key=lambda name: (-len(gpt_pool_slots[name]), name)):
                    entries = gpt_pool_slots[canon]
                    usable_cnt = sum(1 for _, ok in entries if ok)
                    total_cnt = len(entries)
                    pool_opts.append(
                        {
                            "value": f"auto::{canon}",
                            "label": f"{canon} · 自动选有额度账号 ({usable_cnt}/{total_cnt} 槽位)",
                            "slot_id": "auto",
                            "slot_name": "自动路由有额度账号",
                            "model": canon,
                            "group": "GPT 模型池 · 自动路由有额度账号",
                        }
                    )
                model_options = pool_opts + model_options
            tasks_list = []
            workers = []
            worker_fields = (
                "task_id", "title", "mode", "engine", "slot_id", "slot_label", "model",
                "reasoning_effort", "elapsed_seconds", "live_tail",
            )
            running_log_paths = {}
            for index, t in enumerate(sorted(self.tasks.values(), key=lambda x: x.created_at, reverse=True)):
                if index >= 40 and t.status != "running":
                    continue
                item = asdict(t)
                end_time = now if t.status == "running" else t.finished_at
                item["elapsed_seconds"] = round(max(0.0, end_time - t.started_at), 1) if t.started_at > 0 else 0.0
                item["live_tail"] = ""
                if t.status == "running":
                    running_log_paths[t.task_id] = t.log_path
                if index < 40:
                    tasks_list.append(item)
                if t.status == "running":
                    workers.append({key: item[key] for key in worker_fields})
            live_status = {
                "server_time": now,
                "updated_at_str": updated_at_str,
                "running_count": len(workers),
                "is_busy": bool(workers),
                "workers": workers,
            }
            sess_in = sum(s.session_in_tokens for s in self.slots.values())
            sess_out = sum(s.session_out_tokens for s in self.slots.values())
            today_tot = sum(s.today_tokens for s in self.slots.values())
            week_tot = sum(s.week_tokens for s in self.slots.values())
            life_tot = sum(s.lifetime_tokens for s in self.slots.values())
            connected_count = sum(1 for s in self.slots.values() if s.logged_in)
            active_tasks = sum(s.active_tasks for s in self.slots.values())
            active_agy_tasks = sum(
                1 for task in self.tasks.values()
                if task.status == "running" and task.engine == "agy"
            )

            active_ws = str(settings_copy.get("active_workspace_dir") or "")
            active_state_rel = str(settings_copy.get("state_doc_path") or "docs/STATE.md")

            summary = {
                "total_slots": len(slots_list),
                "connected_slots": connected_count,
                "active_tasks": active_tasks,
                "session_total_tokens": sess_in + sess_out,
                "session_in_tokens": sess_in,
                "session_out_tokens": sess_out,
                "today_tokens": today_tot,
                "week_tokens": week_tot,
                "lifetime_tokens": life_tot,
            }

        codex_bin = discover_codex_binary()
        locks_list = self.locks.list_locks()
        summary["active_tasks"] += active_agy_tasks
        summary["active_tasks"] += sum(1 for lock in locks_list if lock.get("engine") == "native")

        task_items_by_id = {item["task_id"]: item for item in tasks_list}
        worker_items_by_id = {item["task_id"]: item for item in workers}
        for task_id, log_path in running_log_paths.items():
            live_tail = _read_log_tail(log_path)
            for api_key in api_keys:
                live_tail = live_tail.replace(api_key, "[REDACTED]")
            live_tail = live_tail[:180]
            if task_id in task_items_by_id:
                task_items_by_id[task_id]["live_tail"] = live_tail
            if task_id in worker_items_by_id:
                worker_items_by_id[task_id]["live_tail"] = live_tail
        project_state = inspect_state_doc(
            active_ws,
            active_state_rel,
            known_mtime_ns=int(known_state_mtime_ns or 0),
        )
        folder_pick = get_async_folder_pick_status(consume=True)
        if (
            folder_pick.get("done")
            and isinstance(folder_pick.get("result"), dict)
            and folder_pick["result"].get("selected")
        ):
            chosen_ws = str(folder_pick["result"].get("workspace_dir") or "")
            if chosen_ws:
                op_bind = self.manage_project_state_doc("inspect", workspace_dir=chosen_ws)
                with self._mutex:
                    settings_copy = dict(self.settings)
                project_state = op_bind
                folder_pick["result"].update(op_bind)
        server_meta = get_server_runtime_meta()

        get_agy_status = getattr(self, "get_agy_status", None)
        if callable(get_agy_status):
            agy_status = get_agy_status(force=False, refresh_if_stale=False)
        else:
            agy_status = {
                "installed": False,
                "logged_in": False,
                "binary": "",
                "models": [],
                "gemini": {},
                "claude": {},
                "error": "",
                "updated_at": 0,
            }

        if agy_status.get("installed") and float(agy_status.get("updated_at") or 0) <= 0:
            refresh_agy_status_async = getattr(self, "refresh_agy_status_async", None)
            if callable(refresh_agy_status_async):
                refresh_agy_status_async(force=False)

        for agy_model in agy_status.get("models") or []:
            mid = agy_model.get("id")
            if not mid:
                continue
            label = agy_model.get("label") or mid
            group_label = (
                "Antigravity CLI · Claude（本机 Agy 额度）"
                if agy_model.get("group") == "claude"
                else "Antigravity CLI · Gemini（本机 Agy 额度）"
            )
            model_options.append(
                {
                    "value": f"agy::{mid}",
                    "label": f"{label} [Agy]",
                    "slot_id": "agy",
                    "slot_name": "Antigravity CLI",
                    "model": mid,
                    "group": group_label,
                }
            )
            discovered_models_set.add(mid)

        tribody = None
        tribody_store = getattr(self, "tribody", None)
        build_tribody_snapshot = getattr(tribody_store, "build_tribody_snapshot", None)
        if callable(build_tribody_snapshot):
            tribody = build_tribody_snapshot(
                agy_status=agy_status,
                slots=slots_list,
                tasks=tasks_list,
                locks=locks_list,
                settings=settings_copy,
            )

        return {
            "codex_binary": codex_bin or "",
            "codex_installed": bool(codex_bin),
            "settings": settings_copy,
            "ide_workspaces": ide_ws_copy,
            "newly_opened_workspaces": newly_ws_copy,
            "project_state": project_state,
            "server_meta": server_meta,
            "folder_pick": folder_pick,
            "summary": summary,
            "slots": slots_list,
            "discovered_models": sorted(discovered_models_set),
            "model_options": model_options,
            "locks": locks_list,
            "tasks": tasks_list,
            "live_status": live_status,
            "agy_status": agy_status,
            "tribody": tribody,
        }
