"""Isolated App routing, CLI boundary and skill vault tests."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

from server import mcp_server


class SkillPackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, HOME=tmp.name, USERPROFILE=tmp.name, SWARM_DATA_DIR=tmp.name,
                         SSH_CLIENT="test", SSH_CONNECTION="test", SSH_TTY="test")
        env.start()
        self.addCleanup(env.stop)
        self.states = {"genomics": True}
        self.calls = []
        self.exe = str(self.home / "stub.exe")
        stub = patch.object(subprocess, "Popen", side_effect=self.popen)
        self.spawn = stub.start()
        self.addCleanup(stub.stop)
        self.dispatch = mcp_server.SwarmMcpDispatcher(object())
        self.manager = self.dispatch.skill_packs
        self.manager.agy_bin = self.exe
        self.addCleanup(self.manager._worker.shutdown)

    def popen(self, cmd, **options):
        self.assertEqual(cmd[:2], [self.exe, "plugin"])
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertFalse(options["shell"])
        self.assertTrue(options["close_fds"])
        self.assertEqual(options["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertFalse({"SSH_TTY", "SSH_CONNECTION", "SSH_CLIENT"} & options["env"].keys())
        for key in ("stdout", "stderr"):
            self.assertTrue(Path(options[key].name).is_file())
        action, name = cmd[2:]
        self.calls.append((action, name))
        if action == "list":
            self.assertEqual(name, "--json")
            rows = [dict(name=k, enabled=v) for k, v in self.states.items()]
            options["stdout"].write(json.dumps({"plugins": rows}).encode())
        else:
            self.assertIn(action, ("enable", "disable"))
            self.states[name] = action == "enable"
        return Mock(wait=Mock(return_value=0))

    def call(self, action, **args):
        result = self.dispatch.call_tool("app_manage_tribody", dict(action=action, **args))
        data = result["structuredContent"]
        self.assertEqual(result["isError"], not data["ok"])
        return data

    def finish(self, start, expected="completed"):
        self.assertEqual(start["status"], "running")
        self.assertTrue(start["operation_id"].startswith("packop-"))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            result = self.call("pack_status", operation_id=start["operation_id"])
            if result["status"] != "running":
                self.assertEqual(result["status"], expected, result["error"])
                self.assertTrue(result["ok"])
                self.assertEqual(len(result["categories"]), 9)
                return result
            time.sleep(0.01)
        self.fail("未收到操作终态")

    def test_tool_contract_and_inventory_cache(self):
        tools = self.dispatch.list_tools()
        visible = [t for t in tools if "model" in t.get("_meta", {}).get("ui", {}).get("visibility", ["model"])]
        self.assertEqual((len(visible), len(tools) - len(visible), len(tools)), (5, 10, 15))
        self.assertEqual(sum(len(json.dumps(t["inputSchema"], ensure_ascii=False, separators=(",", ":")))
                             for t in visible), 1951)
        self.assertEqual(visible, self.dispatch.list_tools(False))
        for action in ("pack_inventory", "pack_apply", "pack_status"):
            self.assertFalse(mcp_server._is_read_only_allowed_tool("app_manage_tribody", {"action": action}))
        inventory = self.call("pack_inventory")
        self.assertEqual(inventory, self.call("pack_inventory"))
        self.assertEqual(len(self.calls), 1)
        self.call("pack_inventory", override=True)
        self.assertEqual(len(self.calls), 2)
        science = inventory["categories"][0]
        self.assertTrue(science["expanded_by_default"])
        self.assertEqual((science["id"], science["state"], science["enabled_count"]), ("science", "partial", 1))
        self.assertEqual([i["skill_count"] for i in science["items"]], [18, 16, 14, 11, 1])

    def test_invalid_and_protected(self):
        for args in ({}, {"target_id": "ctf"}, {"enabled": 0, "target_id": "ctf"},
                     {"target_id": "skill:gemini:mm-../escape", "enabled": False},
                     {"target_id": "plugin:unknown", "enabled": True}):
            self.assertEqual(self.call("pack_apply", **args)["error_code"], "INVALID_ARGUMENT")
        for key in ("core-system", "creative-academic", "plugin:migrated-settings", "skill:agents:ego-browser"):
            self.assertEqual(self.call("pack_apply", target_id=key, enabled=False)["error_code"], "PROTECTED_ITEM")
        self.assertEqual(self.call("pack_status", operation_id=" ")["error_code"], "INVALID_ARGUMENT")
        self.assertEqual(self.call("pack_status", operation_id="missing")["error_code"], "NOT_FOUND")
        self.spawn.assert_not_called()

    def test_busy_poll_and_science(self):
        entered, release = threading.Event(), threading.Event()

        def hold(cmd, **options):
            entered.set()
            self.assertTrue(release.wait(2))
            return self.popen(cmd, **options)

        self.spawn.side_effect = hold
        try:
            start = self.call("pack_apply", target_id="science", enabled=True)
            self.assertTrue(entered.wait(1))
            self.assertEqual(self.call("pack_apply", target_id="ctf", enabled=False)["error_code"], "BUSY")
            self.assertEqual(self.call("pack_status", operation_id=start["operation_id"])["status"], "running")
            self.assertEqual(self.spawn.call_count, 1)
        finally:
            release.set()
        done = self.finish(start)
        self.assertEqual((done["completed_count"], done["total_count"]), (5, 5))
        self.assertEqual(done["categories"][0]["state"], "on")
        self.finish(self.call("pack_apply", target_id="plugin:chemistry", enabled=False))
        self.assertFalse(self.states["chemistry"])

    def test_pair_conflict_rollback_and_restore(self):
        agents = self.home / ".agents/skills"
        claude = self.home / ".claude/skills"
        vault = self.home / ".skill-vault"
        conflict = vault / "claude-skills/ctf-crypto"
        paths = [agents / "solve-challenge", agents / "ctf-crypto", claude / "ctf-crypto"]
        for path in [*paths, conflict]:
            path.mkdir(parents=True)
        self.finish(self.call("pack_apply", target_id="ctf", enabled=False), "failed")
        self.assertTrue(all(p.is_dir() for p in [*paths, conflict]))
        conflict.rmdir()
        self.finish(self.call("pack_apply", target_id="skill:agents:ctf-crypto", enabled=False))
        self.assertTrue(conflict.is_dir() and (vault / "agents-skills/ctf-crypto").is_dir())
        self.assertTrue(paths[0].is_dir())
        self.finish(self.call("pack_apply", target_id="ctf", enabled=True))
        self.assertTrue(all(p.is_dir() for p in paths))

    def test_browser_group_preserves_readonly_tools(self):
        plugin_skills = self.home / ".gemini/config/plugins/chrome-devtools-plugin/skills"
        for i in range(6):
            (plugin_skills / str(i)).mkdir(parents=True)
        (plugin_skills / "README.md").touch()
        (plugin_skills / "0/nested").mkdir()
        skill = self.home / ".gemini/config/plugins/migrated-settings/skills/chrome-devtools-browser"
        external = self.home / ".agents/skills/ego-browser"
        for path in (skill, external):
            path.mkdir(parents=True)
        done = self.finish(self.call("pack_apply", target_id="browser-tools", enabled=False))
        group = next(c for c in done["categories"] if c["id"] == "browser-tools")
        plugin = next(i for i in group["items"] if i["id"] == "plugin:chrome-devtools-plugin")
        self.assertEqual(plugin["skill_count"], 6)
        self.assertEqual(group["state"], "off")
        self.assertEqual(sum(i["locked"] for i in group["items"]), 4)
        self.assertTrue((self.home / ".skill-vault/migrated-skills" / skill.name).is_dir())
        self.assertTrue(external.is_dir())
        self.assertEqual(self.calls, [("disable", "chrome-devtools-plugin"), ("list", "--json")])

    def test_dynamic_math_and_link_refusal(self):
        skill = self.home / ".gemini/config/skills/mm-test"
        skill.mkdir(parents=True)
        self.finish(self.call("pack_apply", target_id="math-modeling", enabled=False))
        self.assertTrue((self.home / ".skill-vault/gemini-skills/mm-test").is_dir())
        self.finish(self.call("pack_apply", target_id="skill:gemini:mm-test", enabled=True))
        self.assertTrue(skill.is_dir())
        with patch.object(Path, "is_junction", lambda p: p == skill, create=True):
            self.finish(self.call("pack_apply", target_id="math-modeling", enabled=False), "failed")
        with patch.object(Path, "is_symlink", lambda p: p == self.home / ".skill-vault"):
            self.finish(self.call("pack_apply", target_id="math-modeling", enabled=False), "failed")
        self.assertTrue(skill.is_dir())

    def test_timeout_kills_child(self):
        cleanup = tempfile.TemporaryDirectory.cleanup

        def busy_handle(tmp):
            cleanup(tmp)
            raise PermissionError("[WinError 32]")

        proc = Mock()
        proc.wait.side_effect = subprocess.TimeoutExpired("stub", 5)
        self.spawn.side_effect = None
        self.spawn.return_value = proc
        with patch.object(tempfile.TemporaryDirectory, "cleanup", busy_handle), patch.object(
            subprocess, "run", side_effect=OSError("taskkill unavailable")
        ):
            failed = self.finish(self.call("pack_apply", target_id="plugin:genomics", enabled=False), "failed")
        self.assertIn("执行超时", failed["error"])
        self.spawn.assert_called_once()
        self.assertEqual(proc.wait.call_args_list, [call(timeout=5.0), call(timeout=2.0)])
        proc.kill.assert_called_once_with()


class RealProcessTimeoutTests(unittest.TestCase):
    def test_timeout_preserved_without_second_cli_call(self):
        commands = []
        errors = []

        class BlockingManager(mcp_server.SkillPackManager):
            def _build_agy_cmd(self, *args):
                commands.append(args)
                return [sys.executable, "-I", "-B", "-S", "-c", "import time; time.sleep(10)"]

            def _agy(self, *args):
                try:
                    return super()._agy(*args)
                except Exception as exc:
                    errors.append(exc)
                    raise

        with tempfile.TemporaryDirectory() as home:
            manager = BlockingManager(home_dir=Path(home))
            manager.cli_timeout = 0.3
            with manager._worker:
                start = manager.handle_action(dict(action="pack_apply", target_id="plugin:genomics", enabled=False))
            status = manager.handle_action(dict(action="pack_status", operation_id=start["operation_id"]))
            self.assertEqual(commands, [("disable", "genomics")])
            self.assertIsInstance(errors[0], TimeoutError)
            self.assertIsInstance(errors[0].__cause__, subprocess.TimeoutExpired)
            self.assertEqual(status["status"], "failed")
            self.assertIn("执行超时", status["error"])
            self.assertNotIn("WinError 32", status["error"])
