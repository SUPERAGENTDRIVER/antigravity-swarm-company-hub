"""Token history scanning and dashboard telemetry for the Codex pool."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .models import _mask_api_key, AccountSlot
from .codex_cli import discover_codex_binary
from config import get_server_runtime_meta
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


class TelemetryMixin:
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
                    # OAuth subscription slot default + common Codex models
                    for m in ("cli-default", "gpt-5.4", "gpt-5.3-codex", "gpt-5.2-codex", "o3"):
                        model_options.append(
                            {
                                "value": f"{s.slot_id}::{m}",
                                "label": f"{'默认模型' if m == 'cli-default' else m}-{s.slot_id}",
                                "slot_id": s.slot_id,
                                "slot_name": s.display_name,
                                "model": m,
                                "group": f"{s.display_name} (OAuth · {s.plan_type})",
                            }
                        )

                pending = self._pending_logins.get(s.slot_id)
                if pending and pending.get("proc"):
                    item["pending_auth_url"] = pending.get("auth_url", "")
                    item["pending_login_id"] = pending.get("login_id", "")
                else:
                    item["pending_auth_url"] = ""
                    item["pending_login_id"] = ""
                slots_list.append(item)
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
        }
