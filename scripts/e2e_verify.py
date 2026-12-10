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
               NO_PROXY="*", CODEX_BIN=sys.executable)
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

    def __init__(self):
        self.pending = {}
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.seq = 0
        self.roots = ()
        self.root_calls = 0
        self.catalog = []
        self.start = time.perf_counter()
        self.proc = subprocess.Popen([sys.executable, "-B", str(SERVER / "mcp_server.py")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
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
    r.check("T2 14 distinct tools", len(set(names)) == len(names) == 14)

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
    for field in ({"mode": "bogus_mode"}, {"bogus": 1}, {"complexity": "bogus"}):
        task = {"title": "negative", "prompt": "negative", "owned_paths": ["a"], **field}
        rejected(f"invalid task {next(iter(field))}", "dispatch_swarm_tasks",
                 {"workspace_dir": str(ws), "tasks": [task]})
    for name, args in [
        ("app_run_direct_task", {"payload": {"bogus": 1}}),
        ("app_run_direct_task", {"payload": {"mode": "bogus"}}),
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
    ]:
        rejected(label, name, args)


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
    r.check("T5 instructions-only prompt preserved once",
            compiled.count("<instructions>") == 1 and instructions in compiled)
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


def stale(r):
    import config
    with patch.object(config, "_latest_code_mtime", return_value=config.BOOT_CODE_MTIME + 2):
        meta = config.get_server_runtime_meta(force_refresh=True)
    r.check("T5 stale server process", meta["stale_process"] is True and
            meta["latest_code_mtime"] > meta["boot_code_mtime"])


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
    for button in ("letGeminiDispatchBtn", "scanAndInitStateBtn", "resumeByStateBtn"):
        block = handler_body(js, button)
        gate = re.search(r"await\s+ensureWorkspaceForAction\(\)\s*;\s*if\s*\(!ready\)\s*return", block)
        effect = re.search(r"await\s+(sendToGemini|callServerTool)\(", block)
        r.check(f"T6 F5 workspace before {button}", gate and effect and gate.end() <= effect.start())
    r.check("T6 inline JavaScript exists", any(script.strip() for script in dom.scripts))
    for i, script in enumerate(dom.scripts, 1):
        checked = subprocess.run(["node", "--check"], input=script.encode(), capture_output=True, timeout=10)
        r.check(f"T6 node --check inline {i}", checked.returncode == 0, checked.stderr.decode(errors="replace"))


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
    except Exception as exc:
        r.check("suite setup/cleanup", False, str(exc))
    return r.finish()


if __name__ == "__main__":
    sys.exit(main())

