"""Run the isolated stdio acceptance suite. Python 3.10+, Git, and (for T6) Node."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from concurrent.futures import Future
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
MODEL_TOOLS = {
    "open_swarm_console", "dispatch_swarm_tasks", "codex_review_changes",
    "manage_territory_lock", "get_swarm_task_status",
}
SECRET = "sk-test-secret-key-9999"
METRICS = ("cold_start_ms", "tools_list_ms", "snap_full_bytes", "snap_unchanged_bytes",
           "model_tools_count", "model_schema_chars")
FORBIDDEN_DATA_PATHS = (".gemini/antigravity/plugin_data", ".gemini/swarm-company-data")


def elapsed_ms(start):
    return round((time.perf_counter() - start) * 1000, 2)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Report:
    def __init__(self):
        self.metrics = dict.fromkeys(METRICS)
        self.total = 0
        self.failures = []
        self.skipped = []

    def check(self, name, condition, detail=""):
        self.total += 1
        if condition:
            print("PASS", name, flush=True)
        else:
            message = f"{name}: {detail}" if detail else name
            self.failures.append(message.replace(SECRET, "[redacted]"))
            print("FAIL", self.failures[-1], flush=True)

    def run(self, name, fn, *args):
        try:
            fn(self, *args)
        except Exception as exc:
            self.check(name, False, f"{type(exc).__name__}: {exc}")

    def finish(self):
        print(json.dumps(dict(total=self.total, passed=self.total - len(self.failures),
                              failed=len(self.failures), failures=self.failures,
                              skipped=self.skipped, **self.metrics), ensure_ascii=False, indent=2))
        return int(bool(self.failures))


@contextmanager
def isolated(temp):
    data, home = temp / "data", temp / "home"
    codex = home / ".codex"
    for path in (data, codex):
        normalized = path.resolve().as_posix().casefold()
        if not path.resolve().is_relative_to(temp) or any(fragment in normalized for fragment in FORBIDDEN_DATA_PATHS):
            raise RuntimeError("Unsafe temporary data directory")
    for path in (data, codex, home / "appdata", home / "local"):
        path.mkdir(parents=True, exist_ok=True)
    keep = {"SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE", "OS", "PATH",
            "PROCESSOR_ARCHITECTURE", "LANG", "LC_ALL"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(SWARM_DATA_DIR=str(data), SWARM_PLUGIN_ROOT=str(ROOT), CODEX_HOME=str(codex),
               HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / "local"),
               APPDATA=str(home / "appdata"), TMP=str(temp), TEMP=str(temp), TMPDIR=str(temp),
               XDG_CONFIG_HOME=str(home), XDG_CACHE_HOME=str(home), GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
               NO_PROXY="*", CODEX_BIN=sys.executable, SWARM_AGY_BIN=sys.executable)
    # The built-in slot probes "codex login status" at boot. Point it at the
    # interpreter in an empty cwd so it cannot start a live account client.
    old_cwd = Path.cwd()
    old_bytecode = sys.dont_write_bytecode
    with patch.dict(os.environ, env, clear=True):
        os.chdir(temp)
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(SERVER))
        try:
            assert Path(os.environ["SWARM_DATA_DIR"]).resolve() == data
            assert Path.home().resolve() / ".codex" == codex
            yield
        finally:
            sys.path.remove(str(SERVER))
            sys.dont_write_bytecode = old_bytecode
            os.chdir(old_cwd)


class Stdio:
    """Multiplex replies by id while answering server-initiated roots/list."""

    def __init__(self, env=None):
        self.pending = {}
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.seq = 0
        self.roots = ()
        self.root_calls = 0
        self.catalog = []
        self.start = time.perf_counter()
        self.proc = subprocess.Popen([sys.executable, "-B", str(SERVER / "mcp_server.py")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def send(self, msg):
        with self.write_lock:
            self.proc.stdin.write((encode({"jsonrpc": "2.0", **msg}) + "\n").encode())
            self.proc.stdin.flush()

    def read(self):
        error = EOFError("MCP stdout closed")
        try:
            for line in self.proc.stdout:
                msg = json.loads(line)
                if msg.get("method") == "roots/list":
                    roots = [{"uri": p.as_uri(), "name": p.name} for p in self.roots]
                    self.root_calls += 1
                    self.send({"id": msg["id"], "result": {"roots": roots}})
                else:
                    with self.lock:
                        reply = self.pending.pop(msg["id"])
                    if "error" in msg:
                        reply.set_exception(RuntimeError(str(msg["error"])))
                    else:
                        reply.set_result((msg["result"], len(line)))
        except Exception as exc:
            error = exc
        finally:
            with self.lock:
                for reply in self.pending.values():
                    reply.set_exception(error)
                self.pending.clear()

    def request(self, method, params):
        with self.lock:
            self.seq += 1
            seq = self.seq
            reply = self.pending[seq] = Future()
        self.send({"id": seq, "method": method, "params": params})
        return reply

    def submit(self, name, **args):
        return self.request("tools/call", {"name": name, "arguments": args})

    def call(self, name, **args):
        return self.submit(name, **args).result(timeout=20)[0]

    def ok(self, name, **args):
        reply = self.call(name, **args)
        if reply.get("isError"):
            raise ValueError(f"{name}: {reply['content'][0]['text'][:250]}")
        return reply["structuredContent"]

    def dashboard(self):
        return self.ok("app_get_dashboard")

    @contextmanager
    def git_keepalive(self):
        # Git for Windows can wait on its inherited stdin while the MCP reader
        # is blocked on the same pipe. A standard MCP ping keeps the pipe moving.
        if os.name != "nt":
            yield
            return
        stop = threading.Event()
        errors = []

        def heartbeat():
            try:
                while not stop.wait(.15):
                    self.request("ping", {}).result(timeout=3)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
        if errors:
            raise RuntimeError("stdio ping failed") from errors[0]

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.reader.join(timeout=2)
        self.proc.stdout.close()


def t1(r, rpc):
    init, _ = rpc.request("initialize", {
        "protocolVersion": "2025-06-18", "clientInfo": {"name": "e2e", "version": "1"},
        "capabilities": {"roots": {"listChanged": True}, "extensions": {"io.modelcontextprotocol/ui": {}}},
    }).result(timeout=20)
    r.metrics["cold_start_ms"] = elapsed_ms(rpc.start)
    version = json.loads((ROOT / "plugin.json").read_bytes())["version"]
    r.check("T1 initialize version", init["serverInfo"]["version"] == version)
    rpc.send({"method": "notifications/initialized"})
    start = time.perf_counter()
    listed, _ = rpc.request("tools/list", {}).result(timeout=15)
    r.metrics["tools_list_ms"] = elapsed_ms(start)
    rpc.catalog = listed["tools"]
    visible = [t for t in rpc.catalog if "model" in
               t.get("_meta", {}).get("ui", {}).get("visibility", ["model", "app"])]
    names = [t["name"] for t in visible]
    r.metrics.update(model_tools_count=len(names),
                     model_schema_chars=sum(len(encode(t["inputSchema"])) for t in visible))
    r.check("T1 model-visible tools", len(names) == 5 and set(names) == MODEL_TOOLS, names)
    sources = [*SERVER.rglob("*.py"), *(p for p in (ROOT / "ui/src").rglob("*") if p.is_file())]
    old = [str(p.relative_to(ROOT)) for p in sources if re.search(
        rb"(?<![\d.])1\.(?:2\.0|3\.1)(?![\d.])", p.read_bytes())]
    r.check("T1 obsolete versions", not old, old)


def t2(r, rpc, ws):
    names = [t["name"] for t in rpc.catalog]
    r.check("T2 15 distinct tools", len(set(names)) == len(names) == 15)

    def rejected(label, name, args, code=True):
        res = rpc.call(name, **args)
        payload = res["structuredContent"]
        op = payload.get("operation", payload)
        r.check(f"T2 {name} {label}", res.get("isError") is True and
                (not code or op.get("error_code") == "INVALID_ARGUMENT"))

    for name in names:
        rejected("unknown top-level key", name, {"__bogus__": 1})
    for name in ("app_manage_state_doc", "app_manage_slot", "app_manage_task_or_lock",
                 "manage_territory_lock"):
        args = {"action": "bogus_act"}
        if name == "manage_territory_lock":
            args["task_id"] = "test"
        rejected("unknown action", name, args)
    rejected("unknown setting", "app_update_settings", {"settings": {"bogus": 1}})
    for field in ({"mode": "bogus_mode"}, {"bogus": 1}, {"complexity": "bogus"},
                  {"reasoning_effort": "bogus_effort"}, {"model": ""}, {"model": 123}):
        task = {"title": "negative", "prompt": "negative", "owned_paths": ["a"], **field}
        rejected(f"invalid task {field}", "dispatch_swarm_tasks",
                 {"workspace_dir": str(ws), "tasks": [task]})
    for name, args in [
        ("app_run_direct_task", {"payload": {"bogus": 1}}),
        ("app_run_direct_task", {"payload": {"mode": "bogus"}}),
        ("app_run_direct_task", {"payload": {"mode": "check", "wait": "false"}}),
        ("open_swarm_console", {"state_action": "bogus"}),
        ("open_swarm_console", {"service_tier": "bogus"}),
        ("app_save_api_slot", {"auth_mode": "bogus", "slot_id": "test"}),
        ("app_fetch_api_models", {"auth_mode": "bogus"}),
    ]:
        rejected(f"invalid {args}", name, args)
    for action in ("scan_init", "remove_recent"):
        rejected(f"empty {action}", "app_manage_state_doc", {"action": action, "workspace_dir": ""}, False)
    rejected("empty tasks", "dispatch_swarm_tasks", {"workspace_dir": str(ws), "tasks": []})
    rejected("empty slot", "app_save_api_slot", {"slot_id": ""}, False)
    missing_workspace = str(ws.parent / "does-not-exist")
    for label, name, args in [
        ("settings is an array", "app_update_settings", {"settings": []}),
        ("invalid parallel worker cap", "app_update_settings", {"settings": {"max_parallel_workers": "bogus"}}),
        ("payload is an array", "app_run_direct_task", {"payload": []}),
        ("release nonexistent lock", "manage_territory_lock", {"action": "verify_release", "task_id": "nonexistent"}),
        ("empty review workspace", "codex_review_changes", {"workspace_dir": ""}),
        ("nonexistent review workspace", "codex_review_changes", {"workspace_dir": missing_workspace}),
        ("nonexistent lock workspace", "manage_territory_lock", {
            "action": "acquire", "task_id": "nonexistent", "workspace_dir": missing_workspace,
            "owned_paths": ["fixture.txt"],
        }),
        ("transcript empty target_id", "app_manage_task_or_lock", {"action": "get_task_transcript", "target_id": ""}),
        ("transcript non-str target_id", "app_manage_task_or_lock", {"action": "get_task_transcript", "target_id": 123}),
        ("transcript negative offset", "app_manage_task_or_lock", {"action": "get_task_transcript", "target_id": "t1", "offset": -1}),
        ("transcript bool offset", "app_manage_task_or_lock", {"action": "get_task_transcript", "target_id": "t1", "offset": True}),
        ("transcript zero max_bytes", "app_manage_task_or_lock", {"action": "get_task_transcript", "target_id": "t1", "max_bytes": 0}),
        ("transcript huge max_bytes", "app_manage_task_or_lock", {"action": "get_task_transcript", "target_id": "t1", "max_bytes": 524289}),
        ("transcript bool max_bytes", "app_manage_task_or_lock", {"action": "get_task_transcript", "target_id": "t1", "max_bytes": False}),
        ("cancel_task rejects offset", "app_manage_task_or_lock", {"action": "cancel_task", "target_id": "t1", "offset": 0}),
    ]:
        rejected(label, name, args)
    missing_tr = rpc.call("app_manage_task_or_lock", action="get_task_transcript", target_id="task-does-not-exist")
    r.check("T2 get_task_transcript nonexistent task returns NOT_FOUND",
            missing_tr.get("isError") is True and error_code(missing_tr) == "NOT_FOUND")
    for label, bad_args in (("array", []), ("empty string", ""), ("non-object string", "bad")):
        res, _ = rpc.request("tools/call", {"name": "open_swarm_console", "arguments": bad_args}).result(timeout=15)
        r.check(f"T2 reject non-object arguments ({label})", res.get("isError") is True and
                error_code(res) == "INVALID_ARGUMENT")


def until(fn, ready, timeout=5):
    deadline = time.monotonic() + timeout
    while True:
        result = fn()
        if ready(result):
            return result
        if time.monotonic() >= deadline:
            raise TimeoutError("expected state did not arrive")
        time.sleep(.025)


def t3(r, rpc, ws):
    def manage(action, path=""):
        return rpc.ok("app_manage_state_doc", action=action, workspace_dir=str(path))

    def change_roots(paths):
        previous = rpc.root_calls
        rpc.roots = paths
        rpc.send({"method": "notifications/roots/list_changed"})
        return until(rpc.dashboard, lambda s: rpc.root_calls > previous and
                     list(map(Path, s["ide_workspaces"])) == list(paths))

    # The first initialized notification has empty roots. Seed the recent list
    # without binding anything, then deliver the first nonempty IDE roots.
    until(lambda: rpc.root_calls, bool)
    histories = [ws.parent / f"history-{i}" for i in range(12)]
    for p in histories:
        p.mkdir()
    entries = [ROOT, ROOT.with_name(ROOT.name.upper()) if os.name == "nt" else ROOT, *histories]
    snap = rpc.ok("app_update_settings", settings={"recent_workspaces": list(map(str, entries))})
    r.check("T3 settings recent normalization and cap",
            list(map(Path, snap["settings"]["recent_workspaces"])) == [ROOT, *histories[:9]])
    snap = change_roots((ws, ROOT))
    r.check("T3 roots prefer recent intersection including plugin", Path(snap["settings"]["active_workspace_dir"]) == ROOT)
    snap = change_roots((ws, ROOT, histories[0]))
    r.check("T3 new IDE folder preserves binding", Path(snap["settings"]["active_workspace_dir"]) == ROOT
            and list(map(Path, snap["newly_opened_workspaces"])) == [histories[0]])
    r.check("T3 dismiss new folder", manage("dismiss_new_ws")["newly_opened_workspaces"] == [])
    for p in histories:
        manage("inspect", p)
    newest = histories[-1]
    alternate = newest.with_name(newest.name.upper()) if os.name == "nt" else newest
    snap = manage("inspect", alternate)
    r.check("T3 binding recent normalization and cap",
            list(map(Path, snap["settings"]["recent_workspaces"])) == list(reversed(histories[-10:])))
    r.check("T3 missing", manage("inspect", ws)["operation"]["status"] == "missing")
    ledger = ws / "docs/STATE.md"
    ledger.parent.mkdir()
    shutil.copyfile(ROOT / "templates/STATE.md", ledger)
    r.check("T3 repository template", manage("inspect", ws)["operation"]["status"] == "template")
    op = manage("scan_init", ws)["operation"]
    r.check("T3 scan_init ready", op["status"] == "ready" and op["created_or_updated"])
    missing = ws.parent / "does-not-exist"
    res = rpc.call("app_manage_state_doc", action="inspect", workspace_dir=str(missing))
    snap = res["structuredContent"]
    r.check("T3 invalid workspace", res["isError"] is True and snap["operation"]["status"] == "invalid_workspace"
            and str(missing) not in snap["settings"]["recent_workspaces"] and Path(snap["settings"]["active_workspace_dir"]) == ws)
    content = ledger.read_text(encoding="utf-8") + ("\n验收记录：账本增量传输。" * 950)
    ledger.write_text(content, encoding="utf-8")

    def snapshot(**args):
        msg, size = rpc.submit("app_get_dashboard", **args).result(timeout=10)
        if msg["isError"]:
            raise ValueError("dashboard failed")
        return msg["structuredContent"]["project_state"], size

    full, a = snapshot()
    mtime = full["mtime_ns"]
    r.check("T3 full ledger", full["content"] == content and mtime > 0 and full["unchanged"] is False)
    delta, b = snapshot(known_state_mtime_ns=mtime)
    r.metrics.update(snap_full_bytes=a, snap_unchanged_bytes=b)
    r.check("T3 unchanged ledger and wire byte ratio", delta["unchanged"] is True and delta["content"] == ""
            and delta["mtime_ns"] == mtime and b < .4 * a, f"{b}/{a}")
    content += "\nchanged"
    ledger.write_text(content, encoding="utf-8")
    os.utime(ledger, ns=(mtime, mtime + 2_000_000_000))
    changed, _ = snapshot(known_state_mtime_ns=mtime)
    r.check("T3 stale mtime returns new full ledger", changed["content"] == content and
            changed["unchanged"] is False and changed["mtime_ns"] != mtime)


def folder_picker(r, ws):
    import state_manager
    from codex_pool import CodexSwarmPool

    pool = CodexSwarmPool(ws.parent / "picker-data")
    for selected in (True, False):
        chosen = str(ws) if selected else ""
        answer = subprocess.CompletedProcess([], 0, f"PICKED:{chosen}\n", "")
        with patch.object(state_manager.subprocess, "run", return_value=answer):
            start = pool.manage_project_state_doc("pick_folder_async")
            snap = until(pool.get_dashboard_snapshot, lambda s: s["folder_pick"]["done"])
        pick = snap["folder_pick"]
        op = pick["result"]
        r.check(f"T3 async picker {'selected' if selected else 'cancelled'}", start["picking"] is True
                and start["pick_id"] == pick["pick_id"] and pick["picking"] is False
                and op["selected"] is selected and op["cancelled"] is (not selected)
                and (selected or op["message"] == "已取消") and Path(snap["settings"]["active_workspace_dir"]) == ws)


@contextmanager
def http_stub():
    hits = []
    credit = {"total_granted": 100, "total_available": 45}
    models = {"data": [{"id": "e2e-model"}]}
    token = "/api/usage/token"
    billing = "/v1/dashboard/billing/"
    routes = {
        "/new" + token: {"data": {"total_granted": 100, "total_available": 80}},
        "/v1usage/v1/usage": {"isValid": True, "remaining": 18.5, "unit": "USD", "quota": {"limit": 50, "used": 31.5}},
        "/v1only/v1/usage": {"isValid": True, "remaining": 12.25},
        "/billing" + billing + "subscription": {"hard_limit_usd": 100},
        "/billing" + billing + "usage": {"total_usage": 9500},
        "/credit" + billing + "credit_grants": credit,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = urlsplit(self.path).path
            hits.append(path)
            data = models if path.endswith("/v1/models") else routes.get(path)
            authorized = self.headers.get("Authorization") == f"Bearer {SECRET}"
            status = 404 if data is None else (200 if authorized else 401)
            body = encode(data if status == 200 else {"error": "unavailable"}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{http.server_port}", hits, credit
        finally:
            http.shutdown()
            thread.join()


def t4(r, rpc):
    with http_stub() as (origin, hits, credit):
        def save(slot, suffix=""):
            rpc.ok("app_save_api_slot", slot_id=slot, auth_mode="custom_api",
                   api_base_url=f"{origin}/{slot}{suffix}", api_key=SECRET)

        def refresh(slot):
            start = len(hits)
            snap = rpc.ok("app_manage_slot", action="refresh", slot_id=slot)
            item = next(s for s in snap["slots"] if s["slot_id"] == slot)
            if not snap["operation"]["ok"] or "e2e-model" not in item["available_models"]:
                raise ValueError(f"{slot}: models refresh failed")
            probes = [p.removeprefix("/" + slot) for p in hits[start:]
                      if p.startswith(f"/{slot}/") and not p.endswith("/models")]
            return item, probes

        token = "/api/usage/token"
        v1_usage = "/v1/usage"
        sub = "/v1/dashboard/billing/subscription"
        usage = "/v1/dashboard/billing/usage"
        grants = "/v1/dashboard/billing/credit_grants"
        for suffix in ("", "/v1"):
            save("new", suffix)
            item, probes = refresh("new")
            r.check(f"T4 New API base {suffix or '(root)'}", probes == [token] and
                    item["quota_protocol"] == "new_api" and item["balance_remaining"] == 80)
        _, probes = refresh("new")
        r.check("T4 remembered New API", probes == [token])
        save("v1usage", "/v1")
        item, probes = refresh("v1usage")
        r.check("T4 relay /v1/usage with quota limit", probes == [token, v1_usage] and
                item["quota_protocol"] == "v1_usage" and item["balance_remaining"] == 18.5
                and item["balance_total"] == 50 and item["balance_unit"] == "USD" and item["balance_low"] is False)
        _, probes = refresh("v1usage")
        r.check("T4 remembered v1_usage", probes == [v1_usage])
        save("v1only", "")
        item, probes = refresh("v1only")
        r.check("T4 relay /v1/usage remaining-only without total", probes == [token, v1_usage] and
                item["quota_protocol"] == "v1_usage" and item["balance_remaining"] == 12.25
                and item["balance_total"] is None and item["balance_text"] == "12.25 USD" and item["balance_low"] is False)
        save("billing", "/v1")
        item, probes = refresh("billing")
        r.check("T4 subscription plus usage below 10%", probes == [token, v1_usage, sub, usage] and
                item["quota_protocol"] == "billing_sub" and item["balance_remaining"] == 5
                and item["balance_total"] == 100 and item["balance_low"] is True)
        _, probes = refresh("billing")
        r.check("T4 remembered subscription first", probes == [sub, usage])
        save("credit", "/v1")
        item, probes = refresh("credit")
        r.check("T4 credit grants normal", probes == [token, v1_usage, sub, grants] and
                item["quota_protocol"] == "credit_grants" and item["balance_remaining"] == 45
                and item["balance_low"] is False)
        credit["total_available"] = 0
        item, probes = refresh("credit")
        r.check("T4 zero credit and remembered protocol", probes == [grants] and
                item["balance_remaining"] == 0 and item["balance_low"] is True)
        save("unsupported", "/v1")
        item, probes = refresh("unsupported")
        models = rpc.ok("app_fetch_api_models", slot_id="unsupported")["operation"]
        r.check("T4 all quota endpoints 404, models available", probes == [token, v1_usage, sub, grants]
                and item["balance_status"] == "unsupported" and item["balance_text"] == "余额接口未开放"
                and models["ok"] is True and models["models"] == ["e2e-model"])
        r.check("T4 no duplicate v1", all("/v1/v1" not in p for p in hits))
        snap = rpc.call("app_get_dashboard")
        r.check("T4 dashboard key redaction", snap["isError"] is False and SECRET not in encode(snap))


def wait_tasks(*args):
    return subprocess.run([sys.executable, "-B", str(SERVER / "wait_tasks.py"), *args],
                          capture_output=True, encoding="utf-8", timeout=6)


def t5(r, rpc, ws):
    from prompt_compiler import compile_worker_prompt

    ws.mkdir()
    subprocess.run(["git", "init", "--quiet", str(ws)], check=True, timeout=10)
    doc = ws / "docs/STATE.md"
    doc.parent.mkdir()
    contract = "## Contract widgets\n" + "validate widgets inputs and outputs.\n" * 28 + "END-CONTRACT"
    ledger = ("# Integration ledger\n## Earlier\n" + "a" * 6900 + "\n" + contract +
              "\n## Later\n" + "z" * 6400)
    doc.write_text(ledger, encoding="utf-8")
    instructions = "<instructions>Check widgets</instructions>"
    compiled = compile_worker_prompt(instructions, ["left.txt"], str(ws))
    compiled_nested = compile_worker_prompt("Implement feature", ["left.txt"], str(ws), allow_nested_subagents=True)
    r.check("T5 instructions-only prompt preserved once",
            compiled.count("<instructions>") == 1 and instructions in compiled)
    r.check("T5 anti-stall 2-round cap and no heavy self-test guardrails",
            all(tok in text for text in (compiled, compiled_nested) for tok in (
                "[BLOCKED_BY_TEST]", "最多允许定位修补 2 轮", "严禁超纲自行拼装脚本复刻全套项目打包一致性校验")))
    body = ("# Role & Objective\nImplement widgets\n<territory_lock>old</territory_lock>\n"
            "<instructions>Check widgets</instructions>\n<output_contract>Report</output_contract>")
    rpc.ok("app_update_settings", settings={"codex_enabled": False})

    def dispatch(owned):
        task = {"title": owned, "prompt": body, "mode": "work", "owned_paths": [owned]}
        return rpc.submit("dispatch_swarm_tasks", workspace_dir=str(ws), tasks=[task])

    files = ["left.txt", "right.txt"]
    futures = [dispatch(f) for f in files]
    batches = []
    ids = []
    for name, future in zip(files, futures):
        reply, _ = future.result(timeout=20)
        batch = reply["structuredContent"]
        item = batch["admissions"][0]
        r.check(f"T5 native admission {name}", reply["isError"] is False and batch["codex_enabled"] is False
                and item["execution_route"] == "antigravity_native_subagent" and item["owned_paths_locked"] == [name])
        r.check(f"T5 native release instructions {name}", all(
            "manage_territory_lock" in step and "verify_and_release_lock" not in step
            for step in (batch["next_step_instruction"], item["next_step_instruction"])))
        batches.append(batch)
        ids.append(item["task_id"])
    first, second = ids
    locks = {lock["task_id"]: lock["owned_paths"] for lock in rpc.dashboard()["locks"]}
    r.check("T5 both live locks", first != second and locks == dict(zip(ids, ([f] for f in files))))
    denied, _ = dispatch(files[0]).result(timeout=10)
    collision = denied["structuredContent"]["admissions"][0]
    r.check("T5 overlap rejected", denied["isError"] is True and collision["ok"] is False
            and first in collision["error"] and len(rpc.dashboard()["locks"]) == 2)
    for i, batch in enumerate(batches):
        prompt = batch["admissions"][0]["compiled_subagent_prompt"]
        r.check(f"T5 relevant complete middle section {i+1}", contract in prompt and
                "a" * 6900 not in prompt and "z" * 6400 not in prompt)
        r.check(f"T5 ledger bloat warning {i+1}", bool(batch.get("ledger_bloat_warning")))
        r.check(f"T5 single structured envelope {i+1}", all(prompt.count(tag) == 1 for tag in
                ("# Role & Objective", "<territory_lock>", "<instructions>", "<output_contract>")))
    for name in files:
        (ws / name).write_text(name, encoding="utf-8")

    def release(task_id):
        return rpc.call("manage_territory_lock", action="verify_release", task_id=task_id)

    def verify_clean(task_id, name):
        res = release(task_id)
        audit = res["structuredContent"]
        r.check(f"T5 isolated release {name}", res["isError"] is False and audit["released"] is True
                and audit["changed_files"] == [name] and audit["boundary_violations"] == []
                and audit["audit_degraded"] is False)

    verify_clean(first, files[0])
    # Use the server's persisted task records. A long poll interval detects any
    # accidental initial sleep without imposing a hardware-specific low limit.
    args = ["--any", "--task-ids", *ids]
    start = time.perf_counter()
    waited = wait_tasks(*args, "--interval", "10")
    r.metrics["wait_any_ms"] = elapsed_ms(start)
    result = json.loads(waited.stdout)
    next_args = ["--state-file", str(Path(os.environ["SWARM_DATA_DIR"]) / "pool_state.json"),
                 *args, "--seen", first]
    cmd = ["python", str(SERVER / "wait_tasks.py"), *next_args]
    expected = subprocess.list2cmdline(cmd) if os.name == "nt" else shlex.join(cmd)
    r.check("T5 wait --any mixed tasks", waited.returncode == 0 and result["ok"] and result["mode"] == "any"
            and not result["all_done"] and [t["task_id"] for t in result["newly_finished"]] == [first]
            and result["still_running"] == [second] and result["next_wait_command"] == expected)
    verify_clean(second, files[1])
    finished = json.loads(wait_tasks(*next_args).stdout)
    r.check("T5 next wait skips seen", finished["all_done"] and finished["next_wait_command"] == ""
            and [t["task_id"] for t in finished["newly_finished"]] == [second])
    r.check("T5 unknown CLI option", wait_tasks(*args, "--__bogus__").returncode != 0)
    reply, _ = dispatch(files[0]).result(timeout=10)
    third = reply["structuredContent"]["admissions"][0]["task_id"]
    (ws / "outside.txt").write_text("out of scope", encoding="utf-8")
    res = release(third)
    audit = res["structuredContent"]
    r.check("T5 out-of-territory change", res["isError"] is True and audit["released"] is True
            and audit["boundary_violations"] == ["outside.txt"] and audit["changed_files"] == ["outside.txt"]
            and not rpc.dashboard()["locks"])
    (ws / "sub_pkg").mkdir()
    warn_reply = rpc.call("dispatch_swarm_tasks", workspace_dir=str(ws), tasks=[
        {"title": "five-files", "prompt": "p", "mode": "work", "owned_paths": ["f1.py", "f2.py", "f3.py", "f4.py", "f5.py"]},
        {"title": "dir-territory", "prompt": "p", "mode": "work", "owned_paths": ["sub_pkg"]},
        {"title": "four-med", "prompt": "p", "mode": "work", "owned_paths": ["m1.py", "m2.py", "m3.py", "m4.py"], "complexity": "medium"},
        {"title": "four-high-clean", "prompt": "p", "mode": "work", "owned_paths": ["h1.py", "h2.py", "h3.py", "h4.py"], "complexity": "high"},
    ])
    warn_sc = warn_reply.get("structuredContent", {})
    adms = warn_sc.get("admissions", [])
    r.check("T5 non-blocking split_warnings without override",
            warn_reply.get("isError") is False and warn_sc.get("ok") is True and len(adms) == 4
            and bool(warn_sc.get("split_warnings"))
            and any("> 4" in w for w in adms[0].get("split_warnings", []))
            and any("目录级宽泛领地" in w and "sub_pkg" in w for w in adms[1].get("split_warnings", []))
            and any("420s/660s" in w for w in adms[2].get("split_warnings", []))
            and "split_warnings" not in adms[3], warn_sc)
    rpc.ok("app_manage_task_or_lock", action="clear_locks")


def stale(r):
    import config
    with patch.object(config, "_latest_code_mtime", return_value=config.BOOT_CODE_MTIME + 2):
        meta = config.get_server_runtime_meta(force_refresh=True)
    r.check("T5 stale server process", meta["stale_process"] is True and
            meta["latest_code_mtime"] > meta["boot_code_mtime"])
    with tempfile.TemporaryDirectory(prefix="swarm_meta_decouple_") as td:
        fake_root = Path(td)
        (fake_root / "server").mkdir()
        (fake_root / "ui").mkdir()
        py_file = fake_root / "server/app.py"
        ui_file = fake_root / "ui/console.html"
        py_file.write_text("x = 1\n", encoding="utf-8")
        ui_file.write_text("<html></html>\n", encoding="utf-8")
        t0 = 1_700_000_000.0
        os.utime(py_file, (t0, t0))
        os.utime(ui_file, (t0, t0))
        with patch.object(config, "PLUGIN_ROOT", fake_root), patch.object(config, "BOOT_CODE_MTIME", t0):
            meta0 = config.get_server_runtime_meta(force_refresh=True)
            os.utime(ui_file, (t0 + 15.0, t0 + 15.0))
            meta_ui = config.get_server_runtime_meta(force_refresh=True)
            os.utime(py_file, (t0 + 30.0, t0 + 30.0))
            meta_py = config.get_server_runtime_meta(force_refresh=True)
        r.check("T5 UI bundle update does not trigger backend stale_process",
                meta0["stale_process"] is False and meta_ui["stale_process"] is False
                and meta_ui["stale_backend"] is False and meta_ui["ui_mtime"] >= t0 + 14.5
                and meta_py["stale_process"] is True and meta_py["stale_backend"] is True,
                (meta0, meta_ui, meta_py))


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.ids = []
        self.scripts = []
        self.inline = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if key == "id":
                self.ids.append(value)
        if tag == "script" and "src" not in dict(attrs):
            self.inline = True
            self.scripts.append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self.inline = False

    def handle_data(self, data):
        if self.inline:
            self.scripts[-1] += data


def handler_body(js, element):
    # Match the listener's closing line at its own indentation, so nested
    # callbacks and subsequent listeners cannot contribute to the assertion.
    pattern = (r'''(?m)^([ \t]*)document\.getElementById\(["']''' + re.escape(element) +
               r'''["']\)\.addEventListener\(.*?=>\s*\{(.*?)^\1\}\);''')
    match = re.search(pattern, js, re.S)
    if not match:
        raise ValueError(f"event handler missing: {element}")
    return match[2]


def t6(r, temp):
    ui = ROOT / "ui"
    bundle = ui / "console.html"
    src = ui / "src"
    sources = [p for p in src.rglob("*") if p.is_file()]
    r.check("T6 bundle exists and up to date", bundle.is_file() and
            bundle.stat().st_mtime_ns >= max(p.stat().st_mtime_ns for p in sources))
    orbit_source = src / "js/orbit_view.js"
    drawer_source = src / "js/task_drawer.js"
    r.check("T6 orbit and drawer sources included in source scan",
            orbit_source.is_file() and orbit_source in sources and drawer_source.is_file() and drawer_source in sources)
    html = bundle.read_bytes()
    manifest = ROOT / "plugin.json"
    manifest_data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    version = manifest_data["version"].encode("utf-8")
    hardcoded = [str(p.relative_to(ROOT)) for p in sources if version in p.read_bytes()]
    r.check("T6 no current version literal in sources", not hardcoded, hardcoded)
    copy = temp / "ui"
    shutil.copytree(src, copy / "src")
    shutil.copyfile(ui / "build.py", copy / "build.py")
    temp_manifest = temp / "plugin.json"
    shutil.copyfile(manifest, temp_manifest)
    build = [sys.executable, "-B", str(copy / "build.py"), "--no-check"]
    subprocess.run(build, check=True, capture_output=True, timeout=15)
    rebuilt = copy / "console.html"
    r.check("T6 byte-identical rebuild in temp", rebuilt.read_bytes() == html)
    test_version = "9.9.9-test"
    manifest_data["version"] = test_version
    temp_manifest.write_text(encode(manifest_data), encoding="utf-8")
    subprocess.run(build, check=True, capture_output=True, timeout=15)
    injected = rebuilt.read_bytes()
    test_literal = test_version.encode("utf-8")
    r.check("T6 version injection from temporary manifest", test_literal in injected
            and b"{{PLUGIN_VERSION}}" not in injected and injected == html.replace(version, test_literal))
    dom = Document(html.decode("utf-8-sig"))
    duplicates = [k for k, n in Counter(dom.ids).items() if n > 1]
    r.check("T6 unique DOM IDs", bool(dom.ids) and not duplicates, duplicates)
    js = "\n".join(dom.scripts)
    refs = {m[2] for m in re.finditer(r"""\bgetElementById\s*\(\s*(["'])(.*?)\1\s*\)""", js)}
    dangling = sorted(refs - set(dom.ids))
    r.check("T6 literal DOM references", bool(refs) and not dangling, dangling)
    strategy = (src / "js/strategy_view.js").read_text(encoding="utf-8-sig")
    save = handler_body(strategy, "saveStrategyBtn")
    r.check("T6 F4 strategy save", "app_update_settings" in save and "codex_enabled" not in save)
    switch = handler_body(strategy, "codexEnabledChk")
    r.check("T6 F4 switch persists directly", "codex_enabled" in switch and "app_update_settings" in switch)
    r.check("T6 F4 single codex switch only", "quickToggleEngineBtn" not in dom.ids and "quickToggleEngineBtn" not in js)
    r.check("T6 F4 real review models and 4 iqc-auditor tiers",
            "Gemini Pro (Antigravity 高配只读 IQC)" not in js
            and "antigravity::gemini-inherit" in js
            and "antigravity::gemini-pro" in js
            and "antigravity::gemini-flash" in js
            and "antigravity::gemini-flash-lite" in js
            and "lastModelOptionsKey" in js)
    refresh_models_btn = handler_body(strategy, "refreshStrategyModelsBtn")
    r.check("T6 F4 strategy refresh models button",
            "refreshStrategyModelsBtn" in dom.ids and "app_refresh_all" in refresh_models_btn)
    html_text = html.decode("utf-8-sig")
    r.check("T6 F4 reasoning effort includes max ultra persistent",
            all(f'value="{lvl}"' in html_text for lvl in ("max", "ultra", "persistent")))
    r.check("T6 F4 advisor gate includes auto_judge", 'value="auto_judge"' in html_text)
    drawer_ids = (
        "taskTranscriptDrawer", "taskTranscriptBackdrop", "transcriptStatusPill", "transcriptElapsedText",
        "transcriptCancelBtn", "transcriptCloseBtn", "transcriptDrawerTitle", "transcriptMetaLine",
        "transcriptTaskSwitcher", "transcriptModeChatBtn", "transcriptModeRawBtn", "transcriptAutoScrollChk",
        "transcriptScrollWrap", "transcriptChatList", "transcriptRawPre", "transcriptFooterHint",
    )
    r.check("T6 transcript drawer DOM IDs and 3 entry points",
            all(did in dom.ids for did in drawer_ids)
            and "data-task-transcript" in (src / "js/live_bar.js").read_text(encoding="utf-8-sig")
            and "data-task-transcript" in (src / "js/ledger_monitor.js").read_text(encoding="utf-8-sig")
            and "data-orbit-transcript" in (src / "js/orbit_view.js").read_text(encoding="utf-8-sig")
            and 'action === "get_task_transcript"' in (src / "js/transport.js").read_text(encoding="utf-8-sig"))
    r.check("T6 frontend decoupled ui_mtime banner prompt",
            "initialUiMtime" in html_text and "ui_mtime" in html_text
            and "前端面板静态产物已更新，刷新或重新打开控制台即可加载最新界面，无需重载后端插件。" in html_text)
    for button in ("letGeminiDispatchBtn", "scanAndInitStateBtn", "resumeByStateBtn"):
        block = handler_body(js, button)
        gate = re.search(r"await\s+ensureWorkspaceForAction\(\)\s*;\s*if\s*\(!ready\)\s*return", block)
        effect = re.search(r"await\s+(sendToGemini|callServerTool)\(", block)
        r.check(f"T6 F5 workspace before {button}", gate and effect and gate.end() <= effect.start())
    r.check("T6 inline JavaScript exists", any(script.strip() for script in dom.scripts))
    for i, script in enumerate(dom.scripts, 1):
        checked = subprocess.run(["node", "--check"], input=script.encode(), capture_output=True, timeout=10)
        r.check(f"T6 node --check inline {i}", checked.returncode == 0, checked.stderr.decode(errors="replace"))


def agy_stub(temp, logged_in=True):
    """Create an isolated cross-platform fake agy executable."""
    script = temp / "agy_stub.py"
    source = r'''import json, os, pathlib, sys
if any(os.environ.get(key) for key in ("SSH_CLIENT", "SSH_CONNECTION", "SSH_TTY")):
    print("SSH environment leaked", file=sys.stderr)
    sys.exit(17)
args = sys.argv[1:]
if args == ["models"]:
    if __LOGIN__:
        print("claude-opus-5-5-high\tClaude Opus 5.5 (High)")
        print("gemini-4-neon-high\tGemini 4 Neon (High)")
    else:
        print("Error: Please sign in", file=sys.stderr)
        sys.exit(1)
elif args[:1] == ["usage"]:
    if not __LOGIN__:
        print("Error: Please sign in", file=sys.stderr)
        sys.exit(1)
    print("warning: usage snapshot")
    print(json.dumps({"status":"SUCCESS","command":{"data":{"groups":[
      {"name":"gemini","buckets":[{"id":"gemini-5h","remaining_fraction":0.95},{"id":"gemini-weekly","remaining_fraction":0.68}]},
      {"name":"claude","buckets":[{"id":"3p-5h","remaining_fraction":1.0,"reset_time":"1970-01-01T00:00:00Z"},{"id":"3p-weekly","remaining_fraction":0.42}]}
    ]}}}))
elif any(arg.startswith("--print=") for arg in args):
    with open(os.environ["AGY_INVOCATIONS"], "a", encoding="utf-8") as log:
        log.write(json.dumps(args) + "\n")
    prompt = next(arg[8:] for arg in args if arg.startswith("--print="))
    mode = args[args.index("--mode") + 1] if "--mode" in args else ""
    if mode == "accept-edits":
        pathlib.Path("agy-owned.txt").write_text("written by isolated agy stub", encoding="utf-8")
    print(json.dumps({"conversation_id":"agy-e2e-session","status":"SUCCESS",
      "response":"Stub completed: " + prompt[:40],"usage":{"input_tokens":123,"output_tokens":45}}))
else:
    print("unsupported invocation", file=sys.stderr)
    sys.exit(2)
'''.replace("__LOGIN__", "True" if logged_in else "False")
    script.write_text(source, encoding="utf-8")
    return str(script)


def error_code(reply):
    payload = reply.get("structuredContent", {})
    operation = payload.get("operation", payload)
    return operation.get("error_code")


def t7_t8(r, temp):
    script = agy_stub(temp, logged_in=True)
    env = os.environ.copy()
    env.update(SWARM_AGY_BIN=script, SSH_CLIENT="1.2.3.4 1 2",
               SSH_CONNECTION="1.2.3.4 1 5.6.7.8 22", SSH_TTY="/dev/pts/0",
               SWARM_DATA_DIR=str(temp / "agy-data"),
               AGY_INVOCATIONS=str(temp / "agy-invocations.jsonl"))
    rpc = Stdio(env=env)
    try:
        rpc.request("initialize", {
            "protocolVersion": "2025-06-18", "clientInfo": {"name": "e2e", "version": "1"},
            "capabilities": {"roots": {"listChanged": True}, "extensions": {"io.modelcontextprotocol/ui": {}}},
        }).result(timeout=20)
        rpc.send({"method": "notifications/initialized"})
        _t7_t8_body(r, rpc, temp)
    finally:
        rpc.close()


def _t7_t8_body(r, rpc, temp):
    tools, _ = rpc.request("tools/list", {}).result(timeout=15)
    catalog = tools["tools"]
    visible = [tool for tool in catalog if "model" in tool.get("_meta", {}).get("ui", {}).get("visibility", ["model", "app"])]
    app_tools = [tool for tool in catalog if "app" in tool.get("_meta", {}).get("ui", {}).get("visibility", [])]
    r.check("T7 five model tools and ten app tools", len(visible) == 5 and
            len(app_tools) == 10 and any(tool["name"] == "app_manage_tribody" for tool in app_tools))

    refreshed = rpc.call("app_manage_tribody", action="refresh_agy")
    snap = refreshed["structuredContent"]
    agy = snap.get("agy_status", {})
    r.check("T7 agy refresh and normalized quota", refreshed.get("isError") is False and
            agy.get("logged_in") is True and agy.get("claude", {}).get("five_hour_resets_at") == "" and
            any(item.get("value") == "agy::claude-opus-5-5-high" for item in snap.get("model_options", [])) and
            snap.get("tribody", {}).get("quotas", {}).get("advisor", {}).get("weekly_remaining_pct") == 42.0 and
            len(snap.get("tribody", {}).get("orbit", {}).get("nodes", [])) == 3)

    settings = rpc.call("app_update_settings", settings={
        "work_slot_id": "agy", "work_model": "claude-opus-5-5-high",
        "review_slot_id": "agy", "review_model": "claude-opus-5-5-high",
        "advisor_slot_id": "agy", "advisor_model": "claude-opus-5-5-high",
    })
    saved = settings["structuredContent"].get("settings", {})
    r.check("T7 select agy review and advisor", settings.get("isError") is False and
            saved.get("review_slot_id") == "agy" and saved.get("review_model") == "claude-opus-5-5-high" and
            saved.get("advisor_slot_id") == "agy" and saved.get("advisor_model") == "claude-opus-5-5-high")
    invalid_settings = rpc.call("app_update_settings", settings={"must_consult_projects": "wrong"})
    r.check("T7 reject invalid must_consult_projects", invalid_settings.get("isError") is True and
            error_code(invalid_settings) == "INVALID_ARGUMENT")

    ws = temp / "agy-workspace"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs/STATE.md").write_text("# E2E project state\n\n" + "Verified isolated project facts.\n" * 8,
                                     encoding="utf-8")
    subprocess.run(["git", "init", "--quiet", str(ws)], check=True, timeout=10)
    # The lock audit fingerprints staged files at acquisition, so no commit is needed.
    subprocess.run(["git", "-C", str(ws), "add", "docs/STATE.md"], check=True, timeout=10)
    with rpc.git_keepalive():
        work_reply, _ = rpc.submit("dispatch_swarm_tasks", workspace_dir=str(ws), wait=True, tasks=[{
            "title": "agy isolated work", "prompt": "write the owned file", "mode": "work",
            "owned_paths": ["agy-owned.txt"], "slot_id": "agy",
        }]).result(timeout=125)
    work = work_reply.get("structuredContent", {})
    task = work.get("task", {})
    r.check("T7 agy work lock audit output and tokens", work_reply.get("isError") is False and
            task.get("engine") == "agy" and task.get("session_id") == "agy-e2e-session" and
            task.get("in_tokens", 0) > 0 and task.get("out_tokens", 0) > 0 and
            task.get("boundary_violations") == [] and task.get("changed_files") == ["agy-owned.txt"] and
            (ws / "agy-owned.txt").is_file() and not rpc.dashboard().get("locks"), encode(work))
    agy_tr_reply = rpc.call("app_manage_task_or_lock", action="get_task_transcript", target_id=task.get("task_id", ""))
    agy_tr = agy_tr_reply.get("structuredContent", {})
    r.check("T7 agy transcript lightweight payload and stdout.json final extraction",
            agy_tr_reply.get("isError") is False and agy_tr.get("ok") is True
            and "slots" not in agy_tr and "tribody" not in agy_tr and "project_state" not in agy_tr
            and "Stub completed:" in agy_tr.get("final_text", "")
            and any(ev.get("kind") == "final" for ev in agy_tr.get("events", [])), encode(agy_tr))
    review_reply = rpc.call("codex_review_changes", workspace_dir=str(ws), extra_requirements="review", changed_files=["agy-owned.txt"])
    review_task = review_reply.get("structuredContent", {}).get("task", {})
    r.check("T7 agy review plan execution", review_reply.get("isError") is False and
            review_task.get("engine") == "agy" and review_task.get("session_id") == "agy-e2e-session")
    invocations = [json.loads(line) for line in (temp / "agy-invocations.jsonl").read_text(encoding="utf-8").splitlines()]
    work_args = next((args for args in invocations if "--mode" in args and args[args.index("--mode") + 1] == "accept-edits"), [])
    review_args = next((args for args in invocations if "--mode" in args and args[args.index("--mode") + 1] == "plan"), [])
    r.check("T7 agy CLI model and mode arguments", "--model" in work_args and
            work_args[work_args.index("--model") + 1] == "claude-opus-5-5-high" and
            "--model" in review_args and review_args[review_args.index("--model") + 1] == "claude-opus-5-5-high")

    # T8 strict argument boundary checks.
    invalid_cases = [
        ("unknown key", {"action": "refresh_agy", "bogus": 1}),
        ("unknown action", {"action": "bogus"}),
        ("unknown gate", {"action": "reserve_gate", "event_id": "bad-gate", "gate": "bogus"}),
        ("non-boolean override", {"action": "reserve_gate", "event_id": "bad-bool", "gate": "visual_or_tone", "override": "yes"}),
        ("empty question", {"action": "create_decision", "question": "", "options": ["A"]}),
        ("missing decision", {"action": "resolve_decision", "decision_id": "missing-decision", "chosen": "A"}),
    ]
    for label, args in invalid_cases:
        reply = rpc.call("app_manage_tribody", **args)
        r.check(f"T8 reject {label}", reply.get("isError") is True and error_code(reply) == "INVALID_ARGUMENT")

    gate = "visual_or_tone"
    for number in range(1, 4):
        reserved = rpc.call("app_manage_tribody", action="reserve_gate", event_id=f"gate-{number}", gate=gate)
        r.check(f"T8 reserve gate {number}", reserved.get("isError") is False and
                reserved.get("structuredContent", {}).get("operation", {}).get("ok") is True)
    duplicate = rpc.call("app_manage_tribody", action="reserve_gate", event_id="gate-1", gate=gate)
    r.check("T8 duplicate event rejected", duplicate.get("isError") is True and error_code(duplicate) == "DUPLICATE_EVENT")
    exhausted = rpc.call("app_manage_tribody", action="reserve_gate", event_id="gate-4", gate=gate)
    r.check("T8 fourth gate exhausted", exhausted.get("isError") is True and error_code(exhausted) == "GATE_BUDGET_EXHAUSTED")
    override = rpc.call("app_manage_tribody", action="reserve_gate", event_id="gate-override", gate=gate, override=True)
    r.check("T8 override records forced gate", override.get("isError") is False and
            override.get("structuredContent", {}).get("operation", {}).get("override") is True)
    brief = rpc.call("app_manage_tribody", action="consult_advisor", gate=gate,
                     user_goal="choose tone", verified_facts="facts verified", option_a="A", option_b="B",
                     execute=False, override=True)
    r.check("T8 compile advisor brief", brief.get("isError") is False and
            "facts verified" in encode(brief.get("structuredContent", {})))
    rpc.ok("app_update_settings", settings={"advisor_model": ""})
    used_before = rpc.dashboard().get("tribody", {}).get("gates", {}).get("used")
    no_model = rpc.call("app_manage_tribody", action="consult_advisor", gate=gate,
                        user_goal="goal", verified_facts="facts", option_a="A", option_b="B",
                        execute=True, model_id="", override=True)
    used_after = rpc.dashboard().get("tribody", {}).get("gates", {}).get("used")
    r.check("T8 execute advisor requires model without consuming gate", no_model.get("isError") is True and
            error_code(no_model) == "INVALID_ARGUMENT" and used_before == used_after)
    created = rpc.call("app_manage_tribody", action="create_decision", question="Choose an option", options=["A", "B"])
    decision = created.get("structuredContent", {}).get("operation", {}).get("decision", {})
    decision_id = decision.get("decision_id", "")
    resolved = rpc.call("app_manage_tribody", action="resolve_decision", decision_id=decision_id, chosen="A")
    before_dismiss = rpc.dashboard()
    dismissed = rpc.call("app_manage_tribody", action="dismiss_decision", decision_id=decision_id)
    decisions = before_dismiss.get("tribody", {}).get("decisions", [])
    r.check("T8 decision create resolve dismiss dashboard", created.get("isError") is False and
            resolved.get("isError") is False and dismissed.get("isError") is False and
            any(item.get("decision_id") == decision_id and item.get("status") == "resolved" for item in decisions))

    # T8 auto-advisor mode="consult" end-to-end checks.
    bad_consult_gate = rpc.call("dispatch_swarm_tasks", workspace_dir="", wait=True, tasks=[{
        "title": "missing gate", "prompt": "check", "mode": "consult",
    }])
    bad_consult_bool = rpc.call("dispatch_swarm_tasks", workspace_dir="", wait=True, tasks=[{
        "title": "bad override", "prompt": "check", "mode": "consult", "gate": gate, "override": "yes",
    }])
    r.check("T8 consult rejects missing gate or non-bool override",
            bad_consult_gate.get("isError") is True and error_code(bad_consult_gate) == "INVALID_ARGUMENT" and
            bad_consult_bool.get("isError") is True and error_code(bad_consult_bool) == "INVALID_ARGUMENT")

    used_before_skip = rpc.dashboard().get("tribody", {}).get("gates", {}).get("used")
    skip_no_model = rpc.call("dispatch_swarm_tasks", workspace_dir="", wait=True, tasks=[{
        "title": "auto consult no model", "prompt": "Option A vs B", "mode": "consult", "gate": gate,
    }])
    sc_no_model = skip_no_model.get("structuredContent", {})
    r.check("T8 consult skips cleanly without advisor model",
            skip_no_model.get("isError") is False and sc_no_model.get("skipped") is True and
            sc_no_model.get("skip_reason") == "advisor_model_not_selected" and
            rpc.dashboard().get("tribody", {}).get("gates", {}).get("used") == used_before_skip)

    rpc.ok("app_update_settings", settings={"advisor_slot_id": "agy", "advisor_model": "claude-opus-5-5-high", "auto_advisor_enabled": False})
    skip_disabled = rpc.call("dispatch_swarm_tasks", workspace_dir="", wait=True, tasks=[{
        "title": "auto consult off", "prompt": "Option A vs B", "mode": "consult", "gate": gate,
    }])
    sc_disabled = skip_disabled.get("structuredContent", {})
    r.check("T8 consult skips cleanly when auto_advisor disabled",
            skip_disabled.get("isError") is False and sc_disabled.get("skipped") is True and
            sc_disabled.get("skip_reason") == "auto_advisor_disabled" and
            rpc.dashboard().get("tribody", {}).get("gates", {}).get("used") == used_before_skip)

    rpc.ok("app_update_settings", settings={"auto_advisor_enabled": True, "must_consult_projects": []})
    # Budget is already exhausted by earlier 3+ gates in this 5h window, so normal consult smoothly skips.
    skip_budget = rpc.call("dispatch_swarm_tasks", workspace_dir="", wait=True, tasks=[{
        "title": "auto consult exhausted", "prompt": "Option A vs B", "mode": "consult", "gate": gate,
    }])
    sc_budget = skip_budget.get("structuredContent", {})
    r.check("T8 consult smooth skip on gate budget exhausted",
            skip_budget.get("isError") is False and sc_budget.get("skipped") is True and
            sc_budget.get("skip_reason") == "GATE_BUDGET_EXHAUSTED")

    # The unbound bucket is exhausted. A path variant must still spend B's third gate.
    start = time.perf_counter()
    ws_b = temp / "project-b"
    ws_b.mkdir()
    for number in range(1, 4):
        project = str(ws_b).upper() + os.sep if number == 3 else str(ws_b)
        reply = rpc.call("app_manage_tribody", action="reserve_gate", event_id=f"projb-{number}",
                         gate=gate, workspace_dir=project)
        op = reply.get("structuredContent", {}).get("operation", {})
        r.check(f"T8 project B independent gate {number}", reply.get("isError") is False and
                op.get("allowed") is True and op.get("override") is False and
                op.get("budget", {}).get("used") == number, op)
    fourth = rpc.call("app_manage_tribody", action="reserve_gate", event_id="projb-4",
                      gate=gate, workspace_dir=str(ws_b))
    r.check("T8 normalized project B fourth gate exhausted", fourth.get("isError") is True and
            error_code(fourth) == "GATE_BUDGET_EXHAUSTED")
    ws_c = temp / "project-c"
    ws_c.mkdir()
    consult = rpc.call("dispatch_swarm_tasks", workspace_dir=str(ws_c), wait=True, tasks=[{
        "title": "proj-c consult", "prompt": "Option A vs B", "mode": "consult", "gate": "major_plan_fork",
    }])
    result = consult.get("structuredContent", {})
    r.check("T8 project C runs consult without override", consult.get("isError") is False and
            result.get("skipped") is False and result.get("override") is False and
            result.get("task", {}).get("status") == "completed", result)
    r.metrics["cross_project_ms"] = elapsed_ms(start)

    # Matching must_consult_projects auto-overrides and runs read-only agy plan mode.
    rpc.ok("app_update_settings", settings={"must_consult_projects": [ws.name]})
    ran_consult = rpc.call("dispatch_swarm_tasks", workspace_dir=str(ws), wait=True, tasks=[{
        "title": "critical project consult", "prompt": "Compare two architecture options",
        "mode": "consult", "gate": "major_plan_fork",
    }])
    sc_ran = ran_consult.get("structuredContent", {})
    r.check("T8 consult auto-runs on critical project override",
            ran_consult.get("isError") is False and sc_ran.get("skipped") is False and
            sc_ran.get("override") is True and sc_ran.get("advisor_model") == "claude-opus-5-5-high" and
            sc_ran.get("task", {}).get("engine") == "agy" and
            sc_ran.get("task", {}).get("status") == "completed")

    # auto_judge gate: skips routine edits with 0 gate consumption, classifies high-leverage requests.
    used_before_judge = rpc.ok("app_get_dashboard")["tribody"]["gates"]["used"]
    skip_judge = rpc.call("dispatch_swarm_tasks", workspace_dir="", wait=True, tasks=[{
        "title": "修一个拼写错误", "prompt": "把按钮文案里的错别字改掉",
        "mode": "consult", "gate": "auto_judge",
    }])
    sc_judge_skip = skip_judge.get("structuredContent", {})
    used_after_judge = rpc.ok("app_get_dashboard")["tribody"]["gates"]["used"]
    r.check("T8 auto_judge skips routine task without consuming gate",
            skip_judge.get("isError") is False and sc_judge_skip.get("skipped") is True and
            sc_judge_skip.get("skip_reason") == "auto_judge_not_needed" and
            sc_judge_skip.get("assessment", {}).get("needed") is False and
            used_after_judge == used_before_judge)

    visual_judge = rpc.call("app_manage_tribody", action="consult_advisor", gate="auto_judge",
                            user_goal="确定控制台深浅主题配色与排版视觉调性", override=True, execute=False)
    op_visual = visual_judge.get("structuredContent", {}).get("operation", {})
    r.check("T8 auto_judge classifies visual tone request and compiles brief",
            visual_judge.get("isError") is False and op_visual.get("ok") is True and
            op_visual.get("resolved_gate") == "visual_or_tone" and
            op_visual.get("assessment", {}).get("needed") is True and
            "visual_or_tone" in op_visual.get("brief", ""))

    summary_reply = rpc.call("open_swarm_console", refresh_quotas=False)
    summary_text = summary_reply.get("content", [{}])[0].get("text", "")
    r.check("T8 console summary includes auto advisor status",
            "自动顾问：开启" in summary_text and "claude-opus-5-5-high" in summary_text)


def t7_logged_out(r, temp):
    script = agy_stub(temp, logged_in=False)
    env = os.environ.copy()
    env.update(SWARM_AGY_BIN=script, SSH_CLIENT="1.2.3.4 1 2",
               SSH_CONNECTION="1.2.3.4 1 5.6.7.8 22",
               SWARM_DATA_DIR=str(temp / "agy-logged-out-data"))
    rpc = Stdio(env=env)
    try:
        rpc.request("initialize", {"protocolVersion": "2025-06-18", "clientInfo": {"name": "e2e", "version": "1"}, "capabilities": {}}).result(timeout=20)
        rpc.send({"method": "notifications/initialized"})
        reply = rpc.call("app_manage_tribody", action="refresh_agy")
        status = reply.get("structuredContent", {}).get("agy_status", {})
        remaining = [status.get(group, {}).get(key) for group in ("gemini", "claude")
                     for key in ("five_hour_remaining_pct", "weekly_remaining_pct")]
        r.check("T7 logged-out status has no fabricated quota", status.get("logged_in") is False and
                all(value is None for value in remaining) and
                "请先" in reply.get("structuredContent", {}).get("operation", {}).get("error", ""))
    finally:
        rpc.close()


def t9_http(r, temp):
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = os.environ.copy()
    http_home = temp / "http-home"
    env.update(SWARM_DATA_DIR=str(temp / "http-data"), SWARM_PLUGIN_ROOT=str(ROOT),
               HOME=str(http_home), USERPROFILE=str(http_home), CODEX_HOME=str(http_home / ".codex"),
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    Path(env["SWARM_DATA_DIR"]).mkdir(parents=True)
    Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([sys.executable, "-B", str(SERVER / "mcp_server.py"), "--standalone-http", str(port),
                             "--no-browser", "--read-only-lan"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        import urllib.error
        import urllib.request
        base = f"http://127.0.0.1:{port}"
        def get(path):
            with urllib.request.urlopen(base + path, timeout=5) as response:
                return response.status, response.read()
        ready = until(lambda: get("/api/lan-info"), lambda value: value[0] == 200, timeout=8)
        for path in ("/", "/orbit", "/widget"):
            status, body = get(path)
            r.check(f"T9 GET {path} HTML", status == 200 and b"<html" in body.lower())
        status, body = get("/manifest.webmanifest")
        r.check("T9 PWA manifest", status == 200 and json.loads(body)["display"] == "standalone")
        status, body = get("/favicon.svg")
        r.check("T9 favicon SVG", status == 200 and b"<svg" in body)
        lan_status = json.loads(ready[1])
        r.check("T9 loopback LAN info", lan_status.get("read_only_lan") is True and
                lan_status.get("client_read_only") is False)
        state_status, state_body = get("/api/state")
        r.check("T9 state includes tribody", state_status == 200 and b'"tribody"' in state_body)
        request = urllib.request.Request(base + "/api/tool", data=b"{bad", headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(request, timeout=5)
            bad_status = 200
        except urllib.error.HTTPError as exc:
            bad_status = exc.code
        r.check("T9 malformed POST is HTTP 400", bad_status == 400)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    # Exercise the actual nested Handler with a simulated non-loopback client.
    sys.path.insert(0, str(SERVER))
    try:
        import mcp_server
        from codex_pool import CodexSwarmPool
        holder = {}
        original_server = mcp_server.http.server.ThreadingHTTPServer

        class CapturedServer(original_server):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                holder["server"] = self

        handler_pool = CodexSwarmPool(temp / "handler-data")
        handler_dispatcher = mcp_server.SwarmMcpDispatcher(handler_pool)
        with patch.object(mcp_server.http.server, "ThreadingHTTPServer", CapturedServer), \
                patch.object(mcp_server, "_is_loopback_ip", lambda ip: False):
            thread = threading.Thread(
                target=mcp_server.run_standalone_http,
                args=(handler_dispatcher, 0),
                kwargs={"open_browser": False, "lan": True, "read_only_lan": True},
                daemon=True,
            )
            thread.start()
            until(lambda: holder.get("server"), bool, timeout=5)
            handler_port = holder["server"].server_address[1]
            handler_base = f"http://127.0.0.1:{handler_port}"
            import urllib.error
            import urllib.request

            def post_handler(name, arguments):
                request = urllib.request.Request(
                    handler_base + "/api/tool", data=encode({"name": name, "arguments": arguments}).encode(),
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                try:
                    with urllib.request.urlopen(request, timeout=5) as response:
                        return response.status, json.loads(response.read())
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read())

            from pool.models import SwarmTaskItem
            ro_log = handler_pool.logs_root / "task-lan-ro.log"
            ro_log.parent.mkdir(parents=True, exist_ok=True)
            ro_log.write_text("codex\n实时进展只读查看正常\n", encoding="utf-8")
            handler_pool.tasks["task-lan-ro"] = SwarmTaskItem(
                task_id="task-lan-ro", title="LAN RO Test", mode="work", engine="codex",
                slot_id="local-default", slot_label="本机", model="gpt-6.3-astra", service_tier="fast",
                reasoning_effort="high", workspace_dir=str(temp), owned_paths=["a.txt"],
                state_doc_path="docs/STATE.md", status="running", created_at=time.time(),
                started_at=time.time(), log_path=str(ro_log),
            )
            write_status, write_body = post_handler("app_update_settings", {"settings": {"advisor_model": "x"}})
            cancel_status, cancel_body = post_handler("app_manage_task_or_lock", {"action": "cancel_task", "target_id": "task-lan-ro"})
            tr_status, tr_body = post_handler("app_manage_task_or_lock", {"action": "get_task_transcript", "target_id": "task-lan-ro"})
            dashboard_status, dashboard_body = post_handler("app_get_dashboard", {})
            r.check("T9 non-loopback write blocked with READ_ONLY_LAN", write_status == 403 and
                    write_body.get("error_code") == "READ_ONLY_LAN" and cancel_status == 403 and
                    cancel_body.get("error_code") == "READ_ONLY_LAN")
            r.check("T9 non-loopback get_task_transcript allowed and lightweight",
                    tr_status == 200 and tr_body.get("isError") is not True
                    and tr_body.get("structuredContent", {}).get("ok") is True
                    and "slots" not in tr_body.get("structuredContent", {})
                    and "实时进展只读查看正常" in tr_body.get("structuredContent", {}).get("raw_chunk", ""))
            r.check("T9 non-loopback dashboard remains allowed", dashboard_status == 200 and
                    dashboard_body.get("isError") is not True)
            holder["server"].shutdown()
            thread.join(timeout=5)
            holder["server"].server_close()
        r.check("T9 loopback IP classifications", mcp_server._is_loopback_ip("127.0.0.1") and
                mcp_server._is_loopback_ip("::1") and mcp_server._is_loopback_ip("::ffff:127.0.0.1") and
                not mcp_server._is_loopback_ip("192.0.2.10"))
        bad_http = subprocess.run([sys.executable, "-B", str(SERVER / "mcp_server.py"), "--standalone-http", "0"],
                                  env=env, capture_output=True, text=True, timeout=10)
        bad_prev = subprocess.run([sys.executable, "-B", str(ROOT / "install.py"), "--preview", "--port", "-1"],
                                  env=env, capture_output=True, text=True, timeout=10)
        r.check("T9 invalid HTTP port rejected immediately", bad_http.returncode != 0 and bad_prev.returncode != 0)
    finally:
        sys.path.remove(str(SERVER))


def t10(r):
    notices = ROOT / "THIRD_PARTY_NOTICES.md"
    brief = ROOT / "templates/ADVISOR_GATE_BRIEF.md"
    manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8-sig"))
    html = (ROOT / "ui/console.html").read_text(encoding="utf-8-sig")
    notice_text = notices.read_text(encoding="utf-8") if notices.is_file() else ""
    brief_text = brief.read_text(encoding="utf-8") if brief.is_file() else ""
    r.check("T10 MIT notice and advisor brief artifacts", notices.is_file() and
            "AFangTeam/TriBody-Agents" in notice_text and "MIT License" in notice_text and
            brief.is_file() and "{{GATE_TYPE}}" in brief_text and "{{OPTION_A}}" in brief_text)
    prompts = manifest.get("suggestedPrompts", [])
    r.check("T10 suggestedPrompts official range", 1 <= len(prompts) <= 3)
    required = ("AFangTeam/TriBody-Agents", "orbitCanvas", "tribodyQuotaStrip", "advisorGateCard",
                "decisionsCard", "cmdPaletteDialog", "autoAdvisorChk", "advisorAutoStatus",
                "mustConsultProjectsInput", 'id="advisorMaxCallsInput"', "已用额度")
    r.check("T10 console v1.5 assets and attribution", all(token in html for token in required) and
            "detailEl.hidden = false" in html,
            [token for token in required if token not in html])
    r.check("T10 console drops the legacy gate balance label", "关口余" not in html)
    sys.path.insert(0, str(SERVER))
    try:
        from pool.agy_cli import _is_local_proxy_reachable
        from pool.codex_cli import _extract_app_server_models
        from codex_pool import CodexSwarmPool
        r.check("T10 malformed local proxy port handled safely",
                _is_local_proxy_reachable({"HTTPS_PROXY": "http://127.0.0.1:bad"}) is False)
        with tempfile.TemporaryDirectory(prefix="swarm_oauth_models_") as td:
            td_path = Path(td)
            fake_home = td_path / "codex_home"
            fake_home.mkdir()
            (fake_home / "config.toml").write_text('model = "auto/gpt-6.2-sol"\n', encoding="utf-8")
            (fake_home / "models_cache.json").write_text(json.dumps({
                "models": [
                    {"slug": "auto/gpt-6.3-astra", "visibility": "list"},
                    {"slug": "hidden-model", "visibility": "hide"},
                ]
            }), encoding="utf-8")
            extracted = _extract_app_server_models([
                {"result": {"data": [
                    {"id": "auto/gpt-6.3-astra", "hidden": False},
                    {"id": "secret-hidden", "hidden": True},
                ]}}
            ], fake_home)
            r.check("T10 oauth model extraction merges config and filters hidden",
                    "auto/gpt-6.3-astra" in extracted and "auto/gpt-6.2-sol" in extracted
                    and "secret-hidden" not in extracted and "hidden-model" not in extracted, extracted)
            pool = CodexSwarmPool(data_dir=td_path / "pool")
            pool.refresh_agy_status_async = lambda *a, **kw: False
            slot = pool.slots["local-default"]
            slot.codex_home = str(fake_home)
            slot.logged_in = True
            slot.available_models = ["auto/gpt-6.3-astra", "auto/gpt-6.2-sol"]
            upd_m = pool.update_slot_model("local-default", "auto/gpt-6.2-sol")
            snap = pool.get_dashboard_snapshot()
            opt_vals = {o["value"] for o in snap.get("model_options", [])}
            r.check("T10 local-default telemetry uses live models not hardcoded stubs",
                    upd_m.get("ok") is True and "local-default::auto/gpt-6.2-sol" in opt_vals
                    and "local-default::cli-default" in opt_vals and "local-default::gpt-5.4" not in opt_vals,
                    sorted(opt_vals))
            rst_m = pool.update_slot_model("local-default", "cli-default")
            r.check("T10 local-default reset to cli-default clears api_model",
                    rst_m.get("ok") is True and pool.slots["local-default"].api_model == "")

            # GPT model auto-pool routing across OAuth + API slots by live quota/balance
            from pool.models import AccountSlot, _resolve_slot_model_for_target
            pool.slots["api-empty"] = AccountSlot(
                slot_id="api-empty", display_name="耗尽API", codex_home=str(td_path / "e"),
                auth_mode="custom_api", logged_in=True, api_base_url="https://a.test/v1", api_key="sk-a",
                api_model="gpt-6.3-astra", available_models=["gpt-6.3-astra", "gpt-image-2"],
                balance_status="ok", balance_remaining=0.0, balance_total=10.0, balance_low=True,
            )
            pool.slots["api-rich"] = AccountSlot(
                slot_id="api-rich", display_name="充足API", codex_home=str(td_path / "r"),
                auth_mode="custom_api", logged_in=True, api_base_url="https://b.test/v1", api_key="sk-b",
                api_model="gpt-6.3-astra", available_models=["gpt-6.3-astra", "gpt-6.1-sol"],
                balance_status="ok", balance_remaining=8.0, balance_total=10.0, balance_low=False,
            )
            pool.slots["local-default"].weekly_remaining_pct = 90.0
            pool.slots["local-default"].available_models = ["auto/gpt-6.2-sol", "auto/claude-opus-5-5"]
            pool_snap = pool.get_dashboard_snapshot()
            pool_opts = {o["value"]: o for o in pool_snap.get("model_options", []) if o.get("slot_id") == "auto"}
            r.check("T10 GPT auto-pool excludes image and claude, counts usable slots",
                    "auto::gpt-6.3-astra" in pool_opts
                    and "1/2 槽位" in pool_opts["auto::gpt-6.3-astra"]["label"]
                    and "auto::gpt-6.2-sol" in pool_opts
                    and "auto::gpt-image-2" not in pool_opts
                    and "auto::claude-opus-5-5" not in pool_opts,
                    sorted(pool_opts.keys()))
            picked_rich, reason_rich = pool.pick_best_slot("auto", "", required_model="gpt-6.3-astra")
            r.check("T10 GPT auto-pool skips depleted slot and picks funded slot",
                    picked_rich is not None and picked_rich.slot_id == "api-rich" and "gpt-6.3-astra" in reason_rich,
                    (picked_rich.slot_id if picked_rich else None, reason_rich))
            picked_oauth, _ = pool.pick_best_slot("auto", "", required_model="gpt-6.2-sol")
            r.check("T10 GPT auto-pool maps canonical model to local-default auto/ prefix",
                    picked_oauth is not None and picked_oauth.slot_id == "local-default"
                    and _resolve_slot_model_for_target(picked_oauth, "gpt-6.2-sol") == "auto/gpt-6.2-sol")
            picked_none, reason_none = pool.pick_best_slot("auto", "", required_model="gpt-99-nonexistent")
            r.check("T10 GPT auto-pool rejects unsupported model explicitly",
                    picked_none is None and "未找到支持模型" in reason_none, reason_none)
            eff_ok = pool.update_settings({"work_reasoning_effort": "persistent", "review_reasoning_effort": "ultra"})
            eff_bad = pool.update_settings({"work_reasoning_effort": "bogus_effort"})
            r.check("T10 reasoning effort accepts max/ultra/persistent and rejects unknown",
                    eff_ok.get("ok") is True
                    and pool._resolve_reasoning_effort("work") == "persistent"
                    and pool._resolve_reasoning_effort("review") == "ultra"
                    and eff_bad.get("ok") is False and eff_bad.get("error_code") == "INVALID_ARGUMENT")
    finally:
        sys.path.remove(str(SERVER))


def _t11_gates(r, temp):
    from advisor_gate import AdvisorGateStore
    from codex_pool import CodexSwarmPool
    from mcp_server import SwarmMcpDispatcher

    now = time.time()
    state = temp / "tribody_state.json"
    state.write_text(encode({"gates": [], "decisions": [], "overflow_ts": [now - 10, now - 20, now - 30]}),
                     encoding="utf-8")
    store = AdvisorGateStore(state)
    gate = "visual_or_tone"
    blocked = store.reserve_gate("legacy", gate, advisor_pct=80.0, project="")
    r.check("T11 legacy overflow exhausts only the unbound bucket",
            blocked.get("error_code") == "GATE_BUDGET_EXHAUSTED" and blocked["budget"]["used"] == 3, blocked)
    allowed = store.reserve_gate("new", gate, advisor_pct=80.0, project="proj-x")
    r.check("T11 legacy overflow leaves project X its own budget",
            allowed.get("allowed") is True and allowed["budget"]["remaining"] == 2, allowed)
    low = store.reserve_gate("low", gate, advisor_pct=20.0, project="proj-y")
    r.check("T11 low quota trips circuit breaker on a fresh project",
            low.get("error_code") == "ADVISOR_CIRCUIT_BREAKER" and low["budget"]["used"] == 0, low)

    pool = CodexSwarmPool(data_dir=temp / "advisor-limit-data")
    key = "advisor_max_calls_per_5h"
    project = str(temp / "advisor-limit-project")
    Path(project).mkdir()
    with pool._executor:
        r.check("T11 advisor limit defaults to 3", pool.settings.get(key) == 3, pool.settings.get(key))
        for value in (0, 51, True, "3"):
            result = pool.update_settings({key: value})
            r.check(f"T11 reject advisor limit {value!r}",
                    result.get("ok") is False and result.get("error_code") == "INVALID_ARGUMENT", result)

        updated = pool.update_settings({key: 5})
        r.check("T11 set advisor limit to 5", updated.get("ok") is True, updated)
        dispatcher = SwarmMcpDispatcher(pool)
        status = {"installed": True, "logged_in": True}
        high = {"five_hour_remaining_pct": 80.0, "weekly_remaining_pct": 80.0}
        with patch.object(pool, "get_agy_status", return_value={**status, "claude": high}):
            for number in range(1, 7):
                reply = dispatcher.call_tool("app_manage_tribody", {
                    "action": "reserve_gate", "event_id": f"limit-{number}", "gate": gate, "workspace_dir": project,
                })
                payload = reply["structuredContent"]
                op = payload.get("operation", payload)
                if number <= 5:
                    r.check(f"T11 advisor reservation {number}/5",
                            reply["isError"] is False and op.get("allowed") is True, op)
                else:
                    r.check("T11 sixth reservation exhausts the configured project limit",
                            reply["isError"] is True and op.get("error_code") == "GATE_BUDGET_EXHAUSTED" and
                            op.get("budget", {}).get("configured_limit") == 5, op)

        updated = pool.update_settings({key: 1})
        r.check("T11 set advisor limit to 1", updated.get("ok") is True, updated)
        settings = {**pool.settings, "active_workspace_dir": project}
        unknown = pool.tribody.build_tribody_snapshot({**status, "claude": {}}, [], [], [], settings)["gates"]
        r.check("T11 unknown quota respects advisor limit of 1", unknown.get("limit") == 1, unknown)
        quota = {"five_hour_remaining_pct": 20.0, "weekly_remaining_pct": 20.0}
        low = pool.tribody.build_tribody_snapshot({**status, "claude": quota}, [], [], [], settings)["gates"]
        r.check("T11 circuit breaker preserves configured advisor limit",
                low.get("limit") == 0 and low.get("mode") == "circuit_breaker" and
                low.get("configured_limit") == 1, low)


def _t11_task_overrides(r):
    # A standalone worker can inherit TMP/TEMP under the live task log tree.
    for key in ("TMPDIR", "TEMP", "TMP"):
        path = Path(os.environ.get(key, "")).as_posix().casefold()
        if any(fragment in path for fragment in FORBIDDEN_DATA_PATHS):
            raise RuntimeError(f"Unsafe temporary directory in {key}")
    with tempfile.TemporaryDirectory(prefix="swarm_overrides_") as folder, isolated(Path(folder).resolve()):
        from codex_pool import CodexSwarmPool
        from mcp_server import SwarmMcpDispatcher
        from pool.models import AccountSlot, ALLOWED_REASONING_EFFORTS

        pool = CodexSwarmPool(data_dir=Path(os.environ["SWARM_DATA_DIR"]))
        dispatcher = SwarmMcpDispatcher(pool)
        tools = dispatcher.list_tools(client_supports_ui=False)
        schema = next(t["inputSchema"] for t in tools if t["name"] == "dispatch_swarm_tasks")
        props = schema["properties"]["tasks"]["items"]["properties"]
        r.check("T11 five tools with task overrides", len(tools) == 5 and
                props["model"] == {"type": "string"} and
                props["reasoning_effort"] == {"type": "string", "enum": list(ALLOWED_REASONING_EFFORTS)})

        model, agy = "gpt-6.3-astra", "claude-opus-5-5-high"
        pinned = pool.slots["local-default"]
        pinned.logged_in = True
        pinned.available_models = ["auto/gpt-6.2-sol"]
        pinned.weekly_remaining_pct = 100.0
        pool.slots["astra"] = AccountSlot(slot_id="astra", display_name="Astra", logged_in=True,
                                          codex_home=str(pool.slots_root / "astra"),
                                          available_models=[model], weekly_remaining_pct=80.0)
        pool.settings.update(codex_enabled=True, use_cli_default_model=False, work_slot_id=pinned.slot_id,
                             work_model="gpt-6.2-sol", work_reasoning_effort="persistent", review_reasoning_effort="low")
        defaults = dict(pool.settings)
        effort = pool._resolve_reasoning_effort
        r.check("T11 explicit effort precedes check and role settings",
                effort("check", effort_override="ultra") == "ultra" and
                effort("review", effort_override="persistent") == "persistent")
        r.check("T11 auto effort bypasses fixed settings",
                [effort("work", c, effort_override="auto") for c in ("low", "medium", "high")] ==
                ["low", "medium", "high"] and effort("check", "high", "auto") == "low" and
                effort("review", "low", "auto") == "high" and effort("research", "high", "auto") == "medium")
        r.check("T11 omitted effort preserves defaults",
                (effort("work"), effort("review"), effort("check")) == ("persistent", "low", "low"))

        task = dict(title="override", prompt="check", mode="check")
        codex = dict(task, model=model, reasoning_effort="ultra")
        with pool._executor, patch.object(pool._executor, "submit", return_value=Future()), \
                patch.object(pool, "_sync_wait_cap_sec", 0, create=True), \
                patch("pool.task_runner.discover_codex_binary", return_value=sys.executable), \
                patch("pool.task_runner.discover_agy_binary", return_value=sys.executable):
            for field in ({"reasoning_effort": "bogus_effort"}, {"model": ""}, {"model": 123},
                          {"model": "  "}, {"model": "agy:: "}):
                reply = dispatcher.call_tool("dispatch_swarm_tasks", dict(workspace_dir="", tasks=[dict(task, **field)]))
                r.check(f"T11 rejects {field}", reply["isError"] and
                        reply["structuredContent"].get("error_code") == "INVALID_ARGUMENT")
            for kwargs in (dict(reasoning_effort_override="bogus_effort"), dict(model_override="agy:: ")):
                res = pool.start_task("invalid", "check", "", mode="check", **kwargs)
                r.check(f"T11 start_task rejects {kwargs}", res.get("error_code") == "INVALID_ARGUMENT")

            batch = [codex, dict(task, model="agy::" + agy, reasoning_effort="ultra"), task]
            reply = dispatcher.call_tool("dispatch_swarm_tasks", dict(workspace_dir="", tasks=batch))
            admissions = reply["structuredContent"]["admissions"]
            r.check("T11 mixed batch admitted", not reply["isError"] and len(admissions) == len(batch))
            expected = [("codex", "astra", model, "ultra"), ("agy", "agy", agy, "ultra"),
                        ("codex", pinned.slot_id, "auto/gpt-6.2-sol", "low")]
            for admission, target in zip(admissions, expected):
                item = pool.tasks[admission["task_id"]]
                r.check(f"T11 task and admission agree on {target[1]}",
                        (item.engine, item.slot_id, item.model, item.reasoning_effort) == target and
                        (admission["slot_id"], admission["model"], admission["reasoning_effort"]) == target[1:])
            r.check("T11 batch preserves console settings", pool.settings == defaults)

            mapped = pool.start_task("mapped", "check", "", mode="check", model_override=" gpt-6.2-sol ")
            cli = pool.start_task("cli", "check", "", mode="check", model_override="cli-default")
            r.check("T11 explicit slot model mapping and CLI default",
                    mapped["model"] == "auto/gpt-6.2-sol" and cli["model"] == "cli-default")
            with patch.object(pool, "get_agy_status", return_value={}):
                consult = pool.start_task("advisor", "check", "", mode="consult", gate="visual_or_tone",
                                          model_override="agy::" + agy, reasoning_effort_override="ultra")
                r.check("T11 Agy advisor receives overrides",
                        (consult["slot_id"], consult["model"], consult["reasoning_effort"]) == ("agy", agy, "ultra"))
            with patch.dict(pool.settings, use_cli_default_model=True):
                reply = dispatcher.call_tool("dispatch_swarm_tasks", dict(workspace_dir="", tasks=[codex], wait=True))
                res = reply["structuredContent"]
                r.check("T11 sync handoff preserves overrides with CLI defaults",
                        res.get("async") and res["task"]["slot_id"] == "astra" and
                        res["model"] == model and res["reasoning_effort"] == "ultra")
            with patch.dict(pool.settings, work_slot_id="agy", work_model=agy):
                default = pool.start_task("default", "check", "", mode="check")
                forced = pool.start_task("forced", "check", "", mode="check", model_override=model,
                                         reasoning_effort_override=" ULTRA ")
                r.check("T11 Agy default and explicit Codex routing",
                        (default["slot_id"], default["model"], default["reasoning_effort"]) == ("agy", agy, "low")
                        and (forced["slot_id"], forced["model"], forced["reasoning_effort"]) == ("astra", model, "ultra"))


def _t11_routing(r, pool, ws):
    from pool.models import AccountSlot, _slot_quota_score
    from pool.task_runner import _is_explicit_gateway_failure, _resolve_codex_timeout

    r.check("T11 tiered codex timeouts",
            (_resolve_codex_timeout("check", "high"), _resolve_codex_timeout("work", "low"),
             _resolve_codex_timeout("work", "medium"), _resolve_codex_timeout("work", "high"))
            == (60.0, 420.0, 660.0, 900.0))

    model = "gpt-6.3-astra"

    def api_slot(name, remaining, total, default=False):
        return AccountSlot(slot_id=name, display_name=name, codex_home=str(pool.slots_root / name),
                           auth_mode="custom_api", logged_in=True, is_default=default,
                           api_model=model, available_models=[model], balance_status="ok",
                           balance_remaining=remaining, balance_total=total)

    a = api_slot("relay-a", 50.0, None, default=True)
    b = api_slot("relay-b", 5.506, 10.0)
    r.check("T11 funded API quota scores", _slot_quota_score(a) == 85.0 and
            round(_slot_quota_score(b), 2) == 55.06)
    # Put the non-default slot first so a tie cannot pass by insertion order.
    with patch.dict(pool.slots, {b.slot_id: b, a.slot_id: a}, clear=True):
        first, _ = pool.pick_best_slot("auto", "", required_model=model, reserve_active=True)
        r.check("T11 auto reserves relay-a first", first is a and (a.active_tasks, b.active_tasks) == (1, 0))
        second, _ = pool.pick_best_slot("auto", "", required_model=model, reserve_active=True)
        r.check("T11 auto reserves idle relay-b next", second is b and (a.active_tasks, b.active_tasks) == (1, 1))

        held, msg, lock = pool.locks.acquire_lock("holder", "e2e", "codex", str(ws), ["conflict.txt"])
        r.check("T11 hold live Git territory lock", held and lock.is_git_repo, msg)
        if held:
            try:
                before = set(pool.tasks)
                conflict = pool.start_task(title="conflict", prompt="write conflict.txt", workspace_dir=str(ws),
                                           mode="work", owned_paths=["conflict.txt"], wait=True)
                r.check("T11 overlapping territory rejected", conflict.get("ok") is False and
                        "领地冲突" in conflict.get("error", ""), conflict)
                r.check("T11 failed reservation restores active counts and leaves no task",
                        (a.active_tasks, b.active_tasks) == (1, 1) and set(pool.tasks) == before and
                        [item["task_id"] for item in pool.locks.list_locks()] == ["holder"])
            finally:
                pool.locks.force_release("holder")

        a.active_tasks = b.active_tasks = 0
        a.balance_low = True
        b.active_tasks = 1
        picked, _ = pool.pick_best_slot("auto", "", required_model=model)
        r.check("T11 low balance ranks behind healthy slots", picked is b)
        a.balance_low = False
        b.active_tasks = 0
        b.balance_remaining = 8.5
        picked, _ = pool.pick_best_slot("auto", "", required_model=model)
        r.check("T11 default breaks equal quota ties", picked is a)
        b.balance_remaining = 5.506

        start = time.monotonic()
        pool._mark_slot_gateway_degraded("relay-a", 60.0)
        picked, _ = pool.pick_best_slot("auto", "", required_model=model)
        r.check("T11 gateway cooldown avoids relay-a for 60s", picked is b and
                start + 60 <= pool._slot_degraded_until["relay-a"] <= time.monotonic() + 60)
        pool._mark_slot_gateway_degraded("relay-b", 60.0)
        picked, _ = pool.pick_best_slot("auto", "", required_model=model)
        r.check("T11 all degraded still routes to relay-a", picked is a)

    for label, log_in, err_in, expected in (
        ("anchored 502", "ERROR: 502 Bad Gateway", "", True),
        ("anchored reconnect", "ERROR: Reconnecting... 4/5", "", True),
        ("body cancelled does not mask real error", "prompt: cancelled\n用户取消\nERROR: 502 Bad Gateway", "", True),
        ("diff and source text ignored", '+ "502 Bad Gateway"\n- "Reconnecting..."\n  ERROR: 502\n502 Bad Gateway', "", False),
        ("unit test failure ignored", "AssertionError: unit test failed", "", False),
        ("cancel error prefix ignored", "ERROR: Reconnecting... 4/5", "用户取消", False),
        ("manual cancel prefix ignored", "ERROR: Reconnecting... 4/5", "已由用户在控制台手动终止", False),
    ):
        r.check(f"T11 gateway classification {label}",
                _is_explicit_gateway_failure(log_in, err_in, timed_out=False, has_output_or_changes=False) is expected)


def codex_stub(temp):
    """Run a real CLI process and record its PID, argv and stdin outside the Git workspaces."""
    script = temp / "codex_stub.py"
    script.write_text(r'''import json, os, sys, time
from pathlib import Path

args = sys.argv[1:]
prompt = sys.stdin.read()
log = Path(__file__).with_suffix(".json")
log.write_text(json.dumps(dict(pid=os.getpid(), argv=args, stdin=prompt)), encoding="utf-8")
ws = Path(args[args.index("-C") + 1]) if "-C" in args else Path.cwd()
out = Path(args[args.index("-o") + 1])
if "timeout-ok" in prompt or "timeout-bad" in prompt:
    bad = "timeout-bad" in prompt
    print("session id: sess-timeout-bad" if bad else "session id: sess-timeout-ok", flush=True)
    (ws / ("unowned.txt" if bad else "owned.txt")).write_text("timeout", encoding="utf-8")
    time.sleep(10)
elif "stream-retry-heal" in prompt:
    print("session id: sess-retry-heal", flush=True)
    print("ERROR: Reconnecting... 1/5", flush=True)
    print("ERROR: Reconnecting... 2/5", flush=True)
    print("+ ERROR: Reconnecting... 4/5", flush=True)
    time.sleep(0.6)
    out.write_text("Recovered after retry", encoding="utf-8")
elif "stream-abort-4-5" in prompt:
    print("session id: sess-stream-4-5", flush=True)
    print("ERROR: Reconnecting... 4/5", flush=True)
    (ws / "owned.txt").write_text("stream-abort", encoding="utf-8")
    time.sleep(10)
elif "hang-guard" in prompt:
    (ws / "owned.txt").write_text("guard", encoding="utf-8")
    out.write_text("Final answer ready", encoding="utf-8")
    time.sleep(10)
else:
    print("session id: sess-research-r1", flush=True)
    out.write_text("Research R2" if "resume" in args else "Research R1", encoding="utf-8")
''', encoding="utf-8")
    if os.name == "nt":
        cmd = script.with_suffix(".cmd")
        cmd.write_text(f'@echo off\n"{sys.executable}" -B "{script}" %*\n', encoding="utf-8")
    else:
        cmd = script.with_suffix(".sh")
        cmd.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, "-B", str(script)]) + ' "$@"\n',
                       encoding="utf-8")
        cmd.chmod(0o755)
    return str(cmd), script.with_suffix(".json")


def _process_exited(pid):
    # On Windows os.kill(pid, 0) would terminate the process being tested.
    if os.name == "nt":
        import _winapi
        try:
            handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, pid)
        except OSError as exc:
            if exc.winerror == 87:  # ERROR_INVALID_PARAMETER for a PID that no longer exists
                return True
            raise
        try:
            return _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0
        finally:
            _winapi.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def _t11_workers(r, pool, ws, log):
    slot = pool.slots["local-default"]

    def work(case):
        log.unlink(missing_ok=True)
        result = pool.start_task(title=case, prompt=case, workspace_dir=str(ws), mode="work",
                                 owned_paths=["owned.txt"], wait=True)
        task = result.get("task", {})
        r.check(f"T11 {case} stub process exited", log.is_file() and
                _process_exited(json.loads(log.read_text(encoding="utf-8"))["pid"]), result)
        r.check(f"T11 {case} released territory and active slot",
                pool.locks.list_locks() == [] and slot.active_tasks == 0, task)
        return task

    pool._codex_timeout_sec = 1.2
    task = work("timeout-ok")
    r.check("T11 timeout fails and preserves session routing", task.get("status") == "failed" and
            "超时" in task.get("error", "") and task.get("session_id") == "sess-timeout-ok" and
            pool._session_slot_map.get("sess-timeout-ok") == slot.slot_id, task)
    r.check("T11 timeout audits allowed changes", task.get("changed_files") == ["owned.txt"] and
            task.get("boundary_violations") == [], task)

    task = work("timeout-bad")
    r.check("T11 boundary violation takes priority over timeout", task.get("status") == "boundary_violation" and
            task.get("session_id") == "sess-timeout-bad" and "unowned.txt" in task.get("boundary_violations", []), task)

    pool._codex_timeout_sec = 30.0
    pool._codex_hang_idle_sec = 0.8
    start = time.perf_counter()
    task = work("hang-guard")
    duration = elapsed_ms(start)
    r.check("T11 idle guard completes before stub wakes", duration < 8000 and
            task.get("status") == "completed" and task.get("hang_guard_triggered") is True, (duration, task))
    r.check("T11 idle guard keeps final answer and audit", task.get("summary") == "Final answer ready" and
            task.get("changed_files") == ["owned.txt"] and task.get("boundary_violations") == [], task)

    pool._codex_hang_idle_sec = 18.0
    task = work("stream-retry-heal")
    r.check("T11 early retries and diff line do not abort healing task",
            task.get("status") == "completed" and task.get("summary") == "Recovered after retry" and
            not pool._is_slot_temporarily_degraded(slot.slot_id), task)

    start = time.perf_counter()
    task = work("stream-abort-4-5")
    duration = elapsed_ms(start)
    r.check("T11 anchored 4/5 stream error aborts early with audit and cooldown",
            duration < 5000 and task.get("status") == "failed" and
            task.get("session_id") == "sess-stream-4-5" and
            task.get("changed_files") == ["owned.txt"] and
            "Reconnecting... 4/5" in task.get("error", "") and
            pool._is_slot_temporarily_degraded(slot.slot_id), (duration, task))
    pool._degraded_slots().clear()
    pool._codex_timeout_sec = None


def _t11_research(r, pool, git_ws, log):
    from pool.task_runner import _collect_disabled_mcp_overrides

    subprocess.run(["git", "init", "--quiet", str(git_ws)], check=True, timeout=10)
    home = pool.slots["local-default"].codex_home
    (Path(home) / "config.toml").write_text(
        '[mcp_servers.node_repl]\ncommand = "dummy"\n[mcp_servers.nature-academic-search]\ncommand = "dummy"\n',
        encoding="utf-8")
    node = "mcp_servers.node_repl.enabled=false"
    nature = "mcp_servers.nature-academic-search.enabled=false"
    log.unlink(missing_ok=True)
    first = pool.start_task(title="R1", prompt="分析本地 task_runner.py 选槽逻辑", workspace_dir=str(git_ws),
                            mode="research", wait=True)
    task = first.get("task", {})
    r.check("T11 research R1 captures session and output", task.get("status") == "completed" and
            task.get("session_id") == "sess-research-r1" and task.get("summary") == "Research R1", first)
    invocation = json.loads(log.read_text(encoding="utf-8"))
    prompt = invocation["stdin"]
    args = invocation["argv"]
    r.check("T11 local research uses search on demand", "根据任务实际需要使用联网检索" in prompt and
            "请附上权威来源链接并用中文总结核心结论" not in prompt, prompt)
    r.check("T11 local research disables unrelated MCPs", node in args and nature in args and "read-only" in args, args)
    overrides = _collect_disabled_mcp_overrides(home, mode="research", prompt="检索 PubMed 最新临床试验 DOI")
    r.check("T11 academic research only enables relevant MCP", nature not in overrides and node in overrides, overrides)

    log.unlink()
    second = pool.start_task(title="R2", prompt="继续核查超时分支", workspace_dir=str(git_ws), mode="research",
                             resume_session_id="sess-research-r1", wait=True)
    task = second.get("task", {})
    r.check("T11 research R2 reads resumed final answer", task.get("status") == "completed" and
            task.get("summary") == "Research R2", second)
    invocation = json.loads(log.read_text(encoding="utf-8"))
    args = invocation["argv"]
    r.check("T11 research resumes read-only with output file", args[:3] == ["exec", "resume", "sess-research-r1"]
            and 'sandbox_mode="read-only"' in args and "-o" in args and "继续核查超时分支" in invocation["stdin"], args)
    for command in (["status", "--porcelain"], ["diff"]):
        output = subprocess.check_output(["git", *command], cwd=git_ws, text=True, encoding="utf-8", timeout=10)
        r.check(f"T11 clean research git {' '.join(command)}", output == "", output)


def _t11_transcript(r, pool, ws):
    from pool.models import AccountSlot, SwarmTaskItem

    pool.slots["api-secret"] = AccountSlot(
        slot_id="api-secret", display_name="SecretSlot", codex_home=str(pool.slots_root / "sec"),
        auth_mode="custom_api", logged_in=True, api_base_url="https://sec.test/v1", api_key=SECRET,
    )
    tid = "task-transcript-e2e"
    log_path = pool.logs_root / f"{tid}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    sample_log = (
        f"user\n<instructions>\n请排查 + blocked by policy 与密钥 {SECRET}\n</instructions>\n"
        f"codex\n正在检查进展气泡🚀并脱敏 {SECRET}\n"
        "exec\npython -B -m unittest\nsucceeded in 42ms:\nOK\n"
        "apply patch\n*** Update File: demo.py\n  raise RuntimeError('failed: blocked by policy')\n"
        "- ERROR: 502 Bad Gateway\n+ clean_line = 1\napply_patch completed\n"
        "ERROR: Reconnecting... 2/5\n"
        f"tokens used\n1,024\n最终交付回执完成 {SECRET}\n"
    )
    log_path.write_text(sample_log, encoding="utf-8")
    log_path.with_suffix(".out.md").write_text(f"最终交付回执完成 {SECRET}\n", encoding="utf-8")
    pool.tasks[tid] = SwarmTaskItem(
        task_id=tid, title="对话流解析测试", mode="work", engine="codex",
        slot_id="api-secret", slot_label="SecretSlot", model="gpt-6.3-astra", service_tier="fast",
        reasoning_effort="high", workspace_dir=str(ws), owned_paths=["demo.py"],
        state_doc_path="docs/STATE.md", status="completed", created_at=time.time() - 5,
        started_at=time.time() - 4, finished_at=time.time() - 1, log_path=str(log_path),
        error=f"网关密钥 {SECRET}",
    )

    full = pool.get_task_transcript(tid, offset=0, max_bytes=65536)
    kinds = [ev["kind"] for ev in full.get("events", [])]
    exec_ev = next((ev for ev in full.get("events", []) if ev["kind"] == "exec"), {})
    r.check("T11 transcript 6 event kinds without false splits and full key redaction",
            full.get("ok") is True and full.get("truncated") is False
            and kinds == ["prompt", "message", "exec", "patch", "error", "final"]
            and "succeeded in 42ms" in exec_ev.get("meta", "")
            and SECRET not in encode(full) and "[REDACTED]" in full.get("raw_chunk", ""),
            (kinds, full))

    offset = 0
    pages = []
    final_count_before_last = 0
    while True:
        page = pool.get_task_transcript(tid, offset=offset, max_bytes=11)
        if SECRET in encode(page) or page["next_offset"] < offset or (page["truncated"] and page["next_offset"] == offset):
            raise RuntimeError(f"Unsafe paging at offset={offset}: {page}")
        if page["truncated"]:
            final_count_before_last += sum(1 for ev in page["events"] if ev["kind"] == "final")
        pages.append(page["raw_chunk"])
        offset = page["next_offset"]
        if not page["truncated"]:
            break
    joined = "".join(pages)
    r.check("T11 transcript small-chunk UTF-8 and cross-boundary key redaction",
            len(pages) > 10 and "\ufffd" not in joined and SECRET not in joined
            and "进展气泡🚀" in joined and final_count_before_last == 0)


def _t11_p0_gates(r, pool):
    from advisor_gate import assess_advisor_gate

    store = pool.tribody
    words = ("build", "require", "suite", "guide", "uid", "linux", "flux", "build_ui")
    results = [pool.start_task(word, word, "", mode="consult", gate="auto_judge") for word in words]
    r.check("T11 P0 embedded UI/UX signals skip dispatch without spending budget",
            all(assess_advisor_gate(word)["needed"] is False for word in words) and
            all(res.get("skip_reason") == "auto_judge_not_needed" for res in results) and
            store.get_gate_budget()["used"] == 0 and not pool.tasks, results)
    cases = {"调整UI配色": "visual_or_tone", "UI/UX review": "visual_or_tone",
             "architecture trade-off": "major_plan_fork"}
    hits = {goal: assess_advisor_gate(goal) for goal in cases}
    r.check("T11 P0 standalone and Chinese-adjacent advisor signals",
            all(hits[goal]["needed"] is True and hits[goal]["resolved_gate"] == gate for goal, gate in cases.items())
            and "UI" in hits["调整UI配色"]["matched_signals"], hits)

    first = store.reserve_gate("first", "visual_or_tone")
    second = store.reserve_gate("second", "major_plan_fork")
    released = store.release_gate_reservation("first")
    remaining = store.get_gate_budget()
    r.check("T11 P0 exact reservation rollback preserves the second event",
            first.get("allowed") and second.get("allowed") and second["budget"]["remaining"] == 0 and
            released.get("released") is True and remaining["remaining"] == remaining["used"] == 1 and
            remaining["recent"] == [second["record"]], (released, remaining))
    with patch.object(pool._executor, "submit", side_effect=RuntimeError("stub submit rejected")):
        failed = pool.start_task("UI", "UI", "", mode="consult", gate="visual_or_tone", wait=True)
    r.check("T11 P0 unstarted advisor submission refunds only its own event",
            failed.get("ok") is False and failed.get("error") == "stub submit rejected" and
            failed["gate"]["budget"]["used"] == 2 and store.get_gate_budget() == remaining, failed)


def _t11_p0_territory(r, pool, ws):
    locks = pool.locks
    unsafe = ("../escape.py", r"C:\abs.py", r"C:rel.py", r"\\server\share\a.py", "Docs/STATE.md")
    accepted = [path for path in unsafe if locks.acquire_lock("bad", "bad", "codex", str(ws), [path])[0]]
    r.check("T11 P0 reject traversal, drive, UNC and ledger aliases", not accepted and not locks.list_locks(),
            accepted)

    ok, msg, base = locks.capture_workspace_baseline(str(ws))
    # Change only the on-disk generation, leaving this manager's cached counter untouched.
    path = pool.data_dir / "territory_locks.json"
    disk = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"locks": {}, "generation": 0}
    valid = ok and isinstance(base, tuple) and len(base) == 4 and isinstance(base[3], int)
    r.check("T11 P0 baseline carries the persisted generation", valid and base[3] == disk["generation"], msg)
    if not valid:
        return
    (ws / "prior.py").write_text("prior", encoding="utf-8")
    disk["generation"] += 1
    path.write_text(encode(disk), encoding="utf-8")
    held, msg, record = locks.acquire_lock("next", "next", "codex", str(ws), ["next.py"], shared_baseline=base)
    (ws / "next.py").write_text("next", encoding="utf-8")
    audit = locks.audit_and_release("next")
    r.check("T11 P0 external generation invalidates shared baseline before new edits",
            held and "prior.py" not in base[1] and
            "prior.py" in record.baseline_snapshots and audit["released"] and
            audit["changed_files"] == ["next.py"] and audit["boundary_violations"] == [], (msg, audit))


def _p0_task(tid, ws, status, created):
    from pool.models import SwarmTaskItem

    return SwarmTaskItem(task_id=tid, title=tid, mode="work", engine="codex", slot_id="local-default",
                         slot_label="stub", model="cli-default", service_tier="fast", reasoning_effort="low",
                         workspace_dir=str(ws), owned_paths=[tid + ".py"], state_doc_path="docs/STATE.md",
                         status=status, created_at=created, started_at=created)


def _t11_p0_retention(r, pool, ws):
    now = time.time()
    pool._stale_native_delegated_sec = 600
    active = {"task-running": "running", "task-queued": "queued", "task-native": "native_delegated"}
    for tid, status in active.items():
        pool.tasks[tid] = _p0_task(tid, ws, status, now - (120 if tid == "task-native" else 1200))
    pool.tasks["task-stale"] = _p0_task("task-stale", ws, "native_delegated", now - 1200)
    recent = [f"task-done-{i}" for i in range(60)]
    for i, tid in enumerate(recent):
        pool.tasks[tid] = _p0_task(tid, ws, "completed", now - i)
    pool._save_state()
    saved = json.loads(pool.state_file.read_text(encoding="utf-8"))["recent_tasks"]
    r.check("T11 P0 persist running, queued and fresh native tasks beyond 60",
            all(saved.get(tid, {}).get("status") == status for tid, status in active.items()), list(saved))
    r.check("T11 P0 stale native loses protection without truncating recent history",
            set(saved) == set(recent) | set(active), list(saved))

    root = pool.logs_root
    old = now - 15 * 86400

    def seed(path, stamp):
        path.write_text("keep", encoding="utf-8")
        os.utime(path, (stamp, stamp))
        return path

    def group(tid, stamp):
        files = [seed(root / (tid + suffix), stamp) for suffix in (".log", ".out.md", ".stdout.json", ".prompt.md")]
        tmp = root / "_tmp" / tid
        tmp.mkdir(parents=True)
        seed(tmp / "nested.txt", stamp)
        os.utime(tmp, (stamp, stamp))
        return files + [tmp]

    held, msg, _ = pool.locks.acquire_lock("task-locked", "holder", "codex", str(ws), ["locked.py"])
    try:
        protected = [p for tid in (*active, recent[-1], "task-locked") for p in group(tid, old)]
        protected += [seed(root / (tid + ".log"), old) for tid in recent[:-1]]
        unknown = [seed(root / name, old) for name in ("manual.log", "task-stale.notes")]
        expired = group("task-stale", old)
        orphan = root / "_tmp" / "task-orphan"
        orphan.mkdir()
        seed(orphan / "leftover", old)
        os.utime(orphan, (old, old))
        pool._prune_task_logs(force=True)
        r.check("T11 P0 expire all four managed suffixes and orphan tmp trees",
                not any(p.exists() for p in expired + [orphan]))
        overflow = group("task-overflow", now - 3600)
        newest = [seed(root / f"task-live-{i}.log", now - i) for i in range(120)]
        pool._prune_task_logs(force=True)
        r.check("T11 P0 evict group 121 as a unit while retaining 120 newer groups",
                not any(p.exists() for p in overflow) and all(p.is_file() for p in newest))
        r.check("T11 P0 retain active, recent and locked logs and temporary contents",
                held and all((p / "nested.txt" if p.is_dir() else p).is_file() for p in protected), msg)
        r.check("T11 P0 leave unmanaged log names untouched",
                all(p.is_file() and p.read_text(encoding="utf-8") == "keep" for p in unknown))
    finally:
        pool.locks.force_release("task-locked")


def _t11_p0_timeouts(r, pool, ws):
    from mcp_server import SwarmMcpDispatcher
    from pool.task_runner import _resolve_task_timeout

    tiers = (_resolve_task_timeout("check", "high"), _resolve_task_timeout("research", is_consult=True),
             *(_resolve_task_timeout("work", level) for level in ("low", "medium", "high")))
    r.check("T11 P0 shared check, advisor and worker timeouts", tiers == (60, 180, 420, 660, 900), tiers)
    # The check must time out before its normal exit. Record the actual default wait without sleeping 110s.
    with patch.object(pool, "_agy_timeout_sec", 0.8, create=True), \
            patch.object(Future, "result", autospec=True, side_effect=Future.result) as waited:
        result = pool.start_task("timeout", "timeout", str(ws), mode="check", preferred_slot_id="agy", wait=True)
    task = result.get("task", {})
    r.check("T11 P0 single task uses the 110s default sync cap",
            waited.called and waited.call_args.kwargs.get("timeout") == 110, waited.call_args)
    r.check("T11 P0 Agy timeout fails the task with a diagnostic",
            result.get("ok") is False and task.get("engine") == "agy" and task.get("status") == "failed"
            and "超时" in task.get("error", ""), result)
    pid = pool.data_dir / "check.pid"
    r.check("T11 P0 Agy timeout reaps the real stub", pid.is_file() and
            _process_exited(int(pid.read_text(encoding="utf-8"))) and task.get("task_id") not in pool._running_procs)

    dispatcher = SwarmMcpDispatcher(pool)
    consult = dict(title="UI", prompt="UI/UX review", mode="consult", gate="auto_judge", slot_id="agy")
    with patch.object(pool, "_sync_wait_cap_sec", 0.4, create=True):
        reply = dispatcher.call_tool("dispatch_swarm_tasks", dict(workspace_dir=str(ws), tasks=[consult], wait=True))
    res = reply["structuredContent"]
    tid = res.get("task_id")
    r.check("T11 P0 slow single advisor returns a live async task",
            not reply["isError"] and res.get("ok") is True and res.get("still_running") is True and
            res.get("async") is True and tid and res["task"]["task_id"] == tid and
            res["task"]["status"] == "running" and res["running_task_ids"] == [tid], res)
    if not tid:
        return
    budget = pool.tribody.get_gate_budget(project=str(ws))
    r.check("T11 P0 sync cap preserves the exact advisor event",
            budget["used"] == 1 and budget["recent"] == [res["gate"]["record"]], budget)
    final = until(lambda: pool.get_tasks_status([tid])["tasks"][0], lambda item: item["finished_at"], timeout=3)
    r.check("T11 P0 async advisor finishes naturally without refund or duplication",
            final["status"] == "completed" and final["summary"] == "advisor finished" and
            pool.tribody.get_gate_budget(project=str(ws)) == budget and tid not in pool._running_procs and
            _process_exited(int((pool.data_dir / "advisor.pid").read_text(encoding="utf-8"))), final)


def _t11_p0_cancel(r, pool, ws):
    from pool import task_runner

    tid = "task-cancel"
    item = _p0_task(tid, ws, "running", time.time())
    held, msg, _ = pool.locks.acquire_lock(tid, "blocked", "codex", str(ws), item.owned_paths)
    if not held:
        raise RuntimeError(msg)
    pool.tasks[tid] = item
    pool._cancel_force_release_grace_sec = 0.3
    # Stand in for a blocked worker with no finally path. The first tree kill misses a live descendant.
    proc = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(10)"], cwd=ws)
    pool._running_procs[tid] = proc
    attempts = []
    kill_tree = task_runner._kill_process_tree

    def miss_first(handle):
        attempts.append(time.monotonic())
        if len(attempts) > 1:
            kill_tree(handle)

    try:
        with patch.object(task_runner, "_kill_process_tree", side_effect=miss_first), \
                patch.object(pool.locks, "force_release", wraps=pool.locks.force_release) as forced:
            start = time.monotonic()
            cancelled = pool.cancel_task(tid)
            r.check("T11 P0 cancellation keeps the write lock during grace",
                    cancelled.get("ok") and item.status == "cancelled" and proc.poll() is None and
                    [lock["task_id"] for lock in pool.locks.list_locks()] == [tid] and not forced.called, cancelled)
            (ws / item.owned_paths[0]).write_text("late edit", encoding="utf-8")
            until(pool.locks.list_locks, lambda locks: not locks, timeout=2)
            until(lambda: pool.get_tasks_status([tid])["tasks"][0],
                  lambda task: task["changed_files"] and proc.poll() is not None, timeout=1)
            r.check("T11 P0 timer audits late changes before releasing without force",
                    pool.locks.list_locks() == [] and item.changed_files == item.owned_paths and
                    item.boundary_violations == [] and not forced.called, item)
            r.check("T11 P0 grace expiry retries termination and leaves no process",
                    len(attempts) == 2 and attempts[1] - start >= 0.28 and
                    proc.poll() is not None and _process_exited(proc.pid), attempts)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=2)
        pool._running_procs.pop(tid, None)


def _t11_p0_review(r, pool, ws, temp):
    from codex_pool import discover_codex_binary
    from mcp_server import SwarmMcpDispatcher
    from prompt_compiler import compile_review_prompt

    # isolated() runs in temp with CODEX_BIN=python, so "codex exec ..." runs this local script.
    if Path.cwd() != temp or discover_codex_binary() != sys.executable:
        raise RuntimeError("Expected isolated Python Codex launcher")
    (temp / "exec").write_text(r'''import json, os, sys, time
from pathlib import Path

sys.stdin.read()
ws = Path(sys.argv[sys.argv.index("-C") + 1])
out = Path(sys.argv[sys.argv.index("-o") + 1])
env = {k: os.environ[k] for k in ("TMP", "TEMP", "TMPDIR", "GOTMPDIR")}
(Path(env["TMP"]) / "probe").write_text("temporary")
(ws / "owned.py").write_text("worker")
deadline = time.monotonic() + 2
while not (ws / "sibling.py").exists() and time.monotonic() < deadline:
    time.sleep(0.01)
out.write_text(json.dumps(dict(env=env, pid=os.getpid(), argv=sys.argv)), encoding="utf-8")
''', encoding="utf-8")

    pool._windows_sandbox_probe_override = False
    held, msg, _ = pool.locks.acquire_lock("sibling", "B", "codex", str(ws), ["sibling.py"])
    if not held:
        raise RuntimeError(msg)
    try:
        with patch("pool.task_runner.platform") as platform:
            platform.system.return_value = "Windows"
            result = pool.start_task("worker A", "write owned.py", str(ws), mode="work",
                                     owned_paths=["owned.py"], wait=False)
        tid = result.get("task_id")
        if not tid:
            raise RuntimeError(f"Stub dispatch failed: {result}")
        # Worker A holds its own lock and waits for B's edit before it exits.
        (ws / "sibling.py").write_text("sibling", encoding="utf-8")
        task = until(lambda: pool.get_tasks_status([tid])["tasks"][0],
                     lambda item: item["finished_at"] and tid not in pool._running_procs, timeout=3)
        r.check("T11 P0 sibling edit is audited separately from worker A",
                task["status"] == "completed" and task["changed_files"] == ["owned.py"] and
                task["boundary_violations"] == [] and task["sibling_touched"] == ["sibling.py"], task)
    finally:
        pool.locks.audit_and_release("sibling")

    probe = json.loads(task["summary"])
    r.check("T11 P0 sandbox bypass visible on dispatch, task and actual CLI",
            result.get("ok") is True and result.get("sandbox_bypassed") is True and
            task.get("sandbox_bypassed") is True and "--dangerously-bypass-approvals-and-sandbox" in probe["argv"],
            (result, task))
    tmp = pool.logs_root / "_tmp" / tid
    r.check("T11 P0 all child temp variables isolated and directory removed on exit",
            probe["env"] == dict.fromkeys(("TMP", "TEMP", "TMPDIR", "GOTMPDIR"), str(tmp)) and
            _process_exited(probe["pid"]) and not tmp.exists(), probe)

    def notices(prompt):
        return ("<sandbox_risk_notice>" in prompt and "sandbox_bypassed=True" in prompt and tid in prompt and
                "<sibling_overlap_notice>" in prompt and "sibling.py" in prompt)

    prompt = compile_review_prompt(str(ws), **pool._review_context(str(ws)))
    r.check("T11 P0 review compiler names bypassed worker and sibling change", notices(prompt), prompt)
    reply = SwarmMcpDispatcher(pool).call_tool("codex_review_changes", {"workspace_dir": str(ws)})
    review = reply["structuredContent"]
    r.check("T11 P0 MCP review surfaces both notices and bypass metadata",
            not reply["isError"] and review.get("sandbox_bypassed") is True and
            review.get("sandbox_bypassed_tasks") == [f"{tid} (worker A)"] and
            notices(review.get("compiled_subagent_prompt", "")), review)


def _t11_p0_hardening(r, temp):
    from codex_pool import CodexSwarmPool

    ws = temp / "p0-work"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs/STATE.md").write_text("# P0 workspace\n" + "Verified isolated project facts.\n" * 8,
                                      encoding="utf-8")
    pool = CodexSwarmPool(data_dir=temp / "p0-data")
    stub = pool.data_dir / "agy.py"
    stub.write_text(r'''import json, os, sys, time
from pathlib import Path

advisor = "claude-opus-5-5-high" in sys.argv
Path(__file__).with_name("advisor.pid" if advisor else "check.pid").write_text(str(os.getpid()))
time.sleep(0.8 if advisor else 6)
print(json.dumps({"status": "SUCCESS", "response": "advisor finished" if advisor else "unexpected exit"}))
''', encoding="utf-8")
    pool.settings.update(advisor_slot_id="agy", advisor_model="claude-opus-5-5-high")
    with patch.dict(os.environ, {"SWARM_AGY_BIN": str(stub)}), pool._executor:
        r.run("T11 P0 advisor gates", _t11_p0_gates, pool)
        with patch.dict(pool.tasks, clear=True):
            r.run("T11 P0 retention", _t11_p0_retention, pool, ws)
        r.run("T11 P0 territory", _t11_p0_territory, pool, ws)
        r.run("T11 P0 timeouts", _t11_p0_timeouts, pool, ws)
        r.run("T11 P0 cancellation", _t11_p0_cancel, pool, ws)
        r.run("T11 P0 review", _t11_p0_review, pool, ws, temp)


def t11(r, temp):
    from codex_pool import CodexSwarmPool, discover_codex_binary

    start = time.perf_counter()
    _t11_gates(r, temp)
    ws = temp / "codex-work"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs/STATE.md").write_text("# E2E project state\n\n" + "Verified isolated project facts.\n" * 8,
                                     encoding="utf-8")
    subprocess.run(["git", "init", "--quiet", str(ws)], check=True, timeout=10)
    pool = CodexSwarmPool(data_dir=temp / "codex-data")
    stub_cmd, log = codex_stub(temp)
    with patch.dict(os.environ, {"CODEX_BIN": stub_cmd}), pool._executor:
        if discover_codex_binary() != stub_cmd:
            raise RuntimeError("Isolated Codex stub not selected")
        _t11_routing(r, pool, ws)
        _t11_workers(r, pool, ws, log)
        _t11_research(r, pool, temp / "codex-research", log)
        _t11_transcript(r, pool, ws)
    _t11_p0_hardening(r, temp)
    r.metrics["t11_ms"] = elapsed_ms(start)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-ui-bundle", action="store_true", help="skip T6 frontend checks")
    args = parser.parse_args()
    r = Report()
    try:
        # Reject misconfigured temp roots before TemporaryDirectory creates a child.
        for key in ("TMPDIR", "TEMP", "TMP"):
            if os.environ.get(key) and any(fragment in Path(os.environ[key]).resolve().as_posix().casefold()
                                           for fragment in FORBIDDEN_DATA_PATHS):
                raise RuntimeError(f"Unsafe temporary directory in {key}")
        with tempfile.TemporaryDirectory(prefix="swarm_e2e_") as folder:
            temp = Path(folder).resolve()
            with isolated(temp):
                ws = temp / "workspace"
                ws.mkdir()
                rpc = Stdio()
                try:
                    r.run("T1 stdio startup", t1, rpc)
                    r.run("T2 argument validation", t2, rpc, ws)
                    r.run("T3 workspace and ledger", t3, rpc, ws)
                    r.run("T3 async picker", folder_picker, ws)
                    r.run("T4 quota protocols", t4, rpc)
                    with rpc.git_keepalive():
                        r.run("T5 native dispatch and wait", t5, rpc, temp / "native-repo")
                    r.run("T5 runtime metadata", stale)
                finally:
                    rpc.close()
                if args.skip_ui_bundle:
                    r.skipped.append("T6")
                    print("SKIP T6 (--skip-ui-bundle)")
                else:
                    r.run("T6 frontend", t6, temp)
                r.run("T7 Agy CLI channel", t7_t8, temp)
                r.run("T7 logged-out Agy status", t7_logged_out, temp)
                r.run("T9 standalone HTTP and read-only LAN", t9_http, temp)
                r.run("T10 v1.5 artifacts and manifest", t10)
                r.run("T11 task overrides", _t11_task_overrides)
                r.run("T11 swarm speed and quality upgrades", t11, temp)
    except Exception as exc:
        r.check("suite setup/cleanup", False, str(exc))
    return r.finish()


if __name__ == "__main__":
    sys.exit(main())

