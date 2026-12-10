#!/usr/bin/env python3
"""
Zero-Token Local Task Waiter for `swarm-company-hub`.

Polls local `pool_state.json` until all specified swarm tasks finish, or a new
task finishes with `--any`, then prints a compact JSON summary and exits.
Makes ZERO LLM or network calls.

Usage:
  python wait_tasks.py --task-ids task-aaaa task-bbbb [--state-file PATH] [--timeout 600]
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List


IN_FLIGHT_STATUSES = {"running", "queued", "pending_sync", "native_delegated"}


def resolve_default_state_file() -> Path:
    try:
        from config import resolve_data_dir
    except ModuleNotFoundError as exc:
        if exc.name != "config":
            raise
    else:
        return resolve_data_dir() / "pool_state.json"

    env_dir = os.environ.get("SWARM_DATA_DIR", "").strip()
    if env_dir and "${" not in env_dir:
        return Path(env_dir).expanduser().resolve() / "pool_state.json"
    plugin_data = Path.home() / ".gemini" / "antigravity" / "plugin_data" / "swarm-company-hub"
    if plugin_data.is_dir():
        return plugin_data / "pool_state.json"
    return Path.home() / ".gemini" / "swarm-company-data" / "pool_state.json"


def load_tasks(state_file: Path) -> Dict[str, Dict[str, Any]]:
    try:
        if not state_file.is_file():
            return {}
        raw = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
        tasks = raw.get("recent_tasks")
        return tasks if isinstance(tasks, dict) else {}
    except Exception:
        return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="纯本地零 Token 等待蜂群后台任务完工")
    parser.add_argument("--task-ids", nargs="+", required=True, help="要等待的任务 ID 列表")
    parser.add_argument("--state-file", type=str, default="", help="pool_state.json 路径（可选，默认自动探测）")
    parser.add_argument("--interval", type=float, default=0.8, help="本地轮询间隔秒数（默认 0.8）")
    parser.add_argument("--timeout", type=float, default=900.0, help="最长等待秒数（默认 900）")
    parser.add_argument("--any", action="store_true", help="任一未在 --seen 中的任务完成即立即返回")
    parser.add_argument("--seen", nargs="*", default=[], help="前序轮次已报告完成的任务 ID 列表")
    args = parser.parse_args()

    state_file = Path(args.state_file).expanduser().resolve() if args.state_file else resolve_default_state_file()
    target_ids: List[str] = [tid.strip() for tid in args.task_ids if tid and tid.strip()]
    seen_set = {s.strip() for s in (args.seen or []) if s and s.strip()}
    interval = max(0.3, min(10.0, float(args.interval)))
    deadline = time.time() + max(5.0, float(args.timeout))

    while True:
        tasks_map = load_tasks(state_file)
        still_running: List[str] = []
        summary_items: List[Dict[str, Any]] = []

        for tid in target_ids:
            item = tasks_map.get(tid)
            if not item:
                # Task might not have flushed to disk yet; treat as pending briefly
                still_running.append(tid)
                summary_items.append({"task_id": tid, "status": "pending_sync"})
                continue
            st = str(item.get("status") or "unknown")
            if st in IN_FLIGHT_STATUSES:
                still_running.append(tid)
            summary_items.append(
                {
                    "task_id": tid,
                    "title": item.get("title", ""),
                    "slot_id": item.get("slot_id", ""),
                    "model": item.get("model", ""),
                    "status": st,
                    "session_id": item.get("session_id", ""),
                    "changed_files": item.get("changed_files", []),
                    "boundary_violations": item.get("boundary_violations", []),
                    "error": item.get("error", ""),
                    "summary": str(item.get("summary") or "")[:600],
                }
            )

        if args.any:
            newly_finished = [
                item for item in summary_items
                if item["status"] not in IN_FLIGHT_STATUSES
                and item["task_id"] not in seen_set
            ]
            if newly_finished or not still_running:
                next_seen = sorted(seen_set | {item["task_id"] for item in newly_finished})
                next_wait_command = ""
                if still_running:
                    command_args = [
                        "python", str(Path(__file__).resolve()),
                        "--state-file", str(state_file), "--any",
                        "--task-ids", *target_ids, "--seen", *next_seen,
                    ]
                    next_wait_command = (
                        subprocess.list2cmdline(command_args)
                        if os.name == "nt" else shlex.join(command_args)
                    )
                out = {
                    "ok": all(item["status"] == "completed" for item in newly_finished),
                    "timed_out": False,
                    "mode": "any",
                    "all_done": len(still_running) == 0,
                    "newly_finished": newly_finished,
                    "still_running": still_running,
                    "next_wait_command": next_wait_command,
                    "state_file": str(state_file),
                    "tasks": summary_items,
                }
                print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
                return 0

        if not still_running:
            out = {
                "ok": all(x["status"] == "completed" for x in summary_items),
                "timed_out": False,
                "state_file": str(state_file),
                "tasks": summary_items,
            }
            print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
            return 0

        if time.time() >= deadline:
            out = {
                "ok": False,
                "timed_out": True,
                "still_running": still_running,
                "state_file": str(state_file),
                "tasks": summary_items,
            }
            print(json.dumps(out, ensure_ascii=False, indent=2), flush=True)
            return 2

        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
