#!/usr/bin/env python3
"""Isolated unit tests for prompt_compiler guardrails and native agent definitions."""

from __future__ import annotations

import inspect
import re
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import prompt_compiler


def _split_frontmatter(markdown_text: str) -> tuple[str, str]:
    match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n(.*)\Z", markdown_text, re.S)
    if not match:
        raise AssertionError("Markdown file is missing valid YAML frontmatter delimited by ---")
    return match.group(1), match.group(2)


class TestPromptCompilerGuardrails(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name)
        docs_dir = self.workspace / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        (docs_dir / "STATE.md").write_text(
            "# 状态主账本 (test)\n\n"
            "## 1. 模块说明\n"
            "- prompt_compiler 负责编译工单。\n\n"
            "<!-- ARCHIVE_START -->\n"
            "## 历史归档\n"
            "- 旧记录\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_public_signatures_preserved(self) -> None:
        worker_params = list(inspect.signature(prompt_compiler.compile_worker_prompt).parameters.keys())
        self.assertEqual(
            worker_params,
            [
                "raw_task",
                "owned_paths",
                "workspace_dir",
                "state_doc_path",
                "acceptance_criteria",
                "inject_guardrails",
                "allow_nested_subagents",
            ],
        )
        review_params = list(inspect.signature(prompt_compiler.compile_review_prompt).parameters.keys())
        self.assertEqual(
            review_params,
            [
                "workspace_dir",
                "extra_requirements",
                "state_doc_path",
                "changed_files",
                "sandbox_bypassed_tasks",
                "sibling_touched_files",
            ],
        )

    def test_worker_prompt_flat_and_nested_unstructured(self) -> None:
        required_tokens = [
            "-NoProfile",
            "profile.ps1",
            ">50KB",
            "[BLOCKED_BY_ERROR]",
            "[BLOCKED_BY_TEST]",
            "tempfile.TemporaryDirectory()",
            "Remove-Item -Recurse",
            "<territory_lock>",
            "<instructions>",
        ]
        for allow_nested, mode_marker in [
            (False, "当前已关闭子子递进代理"),
            (True, "【已开启子子递进代理】"),
        ]:
            with self.subTest(allow_nested=allow_nested):
                compiled = prompt_compiler.compile_worker_prompt(
                    raw_task="升级 prompt_compiler 护栏",
                    owned_paths=["server/prompt_compiler.py"],
                    workspace_dir=str(self.workspace),
                    allow_nested_subagents=allow_nested,
                )
                for token in required_tokens:
                    self.assertIn(token, compiled)
                self.assertIn(mode_marker, compiled)
                self.assertIn("- server/prompt_compiler.py", compiled)

    def test_worker_prompt_flat_and_nested_structured(self) -> None:
        structured_raw = (
            "# Role & Objective\n"
            "只修改目标模块。\n\n"
            "# Success Criteria & Done Definition\n"
            "<territory_lock>\n旧领地\n</territory_lock>\n"
            "- 通过单测。\n\n"
            "<swarm_guardrail>\n旧护栏\n</swarm_guardrail>\n"
        )
        required_tokens = [
            "-NoProfile",
            "profile.ps1",
            ">50KB",
            "[BLOCKED_BY_ERROR]",
            "[BLOCKED_BY_TEST]",
            "tempfile.TemporaryDirectory()",
            "Remove-Item -Recurse",
            "<territory_lock>",
            "<swarm_guardrail>",
            "<instructions>",
        ]
        for allow_nested, mode_marker in [
            (False, "当前已关闭子子递进代理"),
            (True, "【已开启子子递进代理】"),
        ]:
            with self.subTest(allow_nested=allow_nested):
                compiled = prompt_compiler.compile_worker_prompt(
                    raw_task=structured_raw,
                    owned_paths=["server/prompt_compiler.py", "tests/test_prompt_guardrails.py"],
                    workspace_dir=str(self.workspace),
                    allow_nested_subagents=allow_nested,
                )
                for token in required_tokens:
                    self.assertIn(token, compiled)
                self.assertIn(mode_marker, compiled)
                self.assertNotIn("旧领地", compiled)
                self.assertNotIn("旧护栏", compiled)
                self.assertEqual(compiled.count("<territory_lock>"), 1)
                self.assertEqual(compiled.count("<swarm_guardrail>"), 1)

    def test_worker_prompt_edge_cases(self) -> None:
        bypassed = prompt_compiler.compile_worker_prompt(
            raw_task="  raw task only  ",
            owned_paths=[],
            workspace_dir=str(self.workspace),
            inject_guardrails=False,
        )
        self.assertEqual(bypassed, "raw task only")

        with tempfile.TemporaryDirectory() as empty_ws:
            compiled = prompt_compiler.compile_worker_prompt(
                raw_task="空目录边界测试",
                owned_paths=[],
                workspace_dir=empty_ws,
            )
            self.assertIn("未找到状态主文档", compiled)
            self.assertIn("- （未指定）", compiled)
            self.assertIn("-NoProfile", compiled)
            self.assertIn("[BLOCKED_BY_ERROR]", compiled)
            self.assertIn("[BLOCKED_BY_TEST]", compiled)
            self.assertIn("tempfile.TemporaryDirectory()", compiled)

    def test_review_prompt_guardrails_and_optional_notices(self) -> None:
        compiled = prompt_compiler.compile_review_prompt(
            workspace_dir=str(self.workspace),
            extra_requirements="重点复核 PowerShell 规则",
            changed_files=["server/prompt_compiler.py"],
            sandbox_bypassed_tasks=["task-001"],
            sibling_touched_files=["ui/console.html"],
        )
        for token in [
            "-NoProfile",
            ">50KB",
            "watchdog_triggered",
            "failover",
            "hang_guard_triggered",
            "连续 2 次",
            "<incremental_scope>",
            "<sandbox_risk_notice>",
            "<sibling_overlap_notice>",
            "审查结论：【通过】",
            "审查结论：【不通过】",
        ]:
            self.assertIn(token, compiled)

        with tempfile.TemporaryDirectory() as empty_ws:
            minimal = prompt_compiler.compile_review_prompt(workspace_dir=empty_ws)
            self.assertIn("-NoProfile", minimal)
            self.assertIn("watchdog_triggered", minimal)
            self.assertIn("failover", minimal)
            self.assertNotIn("<incremental_scope>", minimal)
            self.assertNotIn("<sandbox_risk_notice>", minimal)
            self.assertNotIn("<sibling_overlap_notice>", minimal)


class TestNativeAgentDefinitions(unittest.TestCase):
    def test_native_worker_frontmatter_and_guardrails(self) -> None:
        content = (REPO_ROOT / "agents" / "native-worker.md").read_text(encoding="utf-8")
        frontmatter, body = _split_frontmatter(content)

        expected_fm_lines = [
            "name: native-worker",
            "model: inherit",
            "mainAgent: false",
            "subagent: true",
            "  - read_file",
            "  - edit_file",
            "  - write_file",
            "  - run_command",
            "  - send_message",
            "commandExecutionPolicy: auto",
            "inheritMcp: false",
        ]
        for line in expected_fm_lines:
            self.assertIn(line, frontmatter)

        for token in [
            "## 施工铁律",
            "-NoProfile",
            "profile.ps1",
            ">50KB",
            "[BLOCKED_BY_ERROR]",
            "[BLOCKED_BY_TEST]",
        ]:
            self.assertIn(token, body)

    def test_iqc_auditor_frontmatter_and_guardrails(self) -> None:
        content = (REPO_ROOT / "agents" / "iqc-auditor.md").read_text(encoding="utf-8")
        frontmatter, body = _split_frontmatter(content)

        expected_fm_lines = [
            "name: iqc-auditor",
            "mainAgent: true",
            "subagent: true",
            "  - read_file",
            "  - run_command",
            "  - send_message",
            "commandExecutionPolicy: auto",
            "inheritMcp: false",
        ]
        for line in expected_fm_lines:
            self.assertIn(line, frontmatter)
        self.assertNotIn("edit_file", frontmatter)
        self.assertNotIn("write_file", frontmatter)

        for token in [
            "-NoProfile",
            "profile.ps1",
            ">50KB",
            "连续出现 2 次",
            "审查结论：【通过】",
            "审查结论：【不通过】",
        ]:
            self.assertIn(token, body)


if __name__ == "__main__":
    unittest.main()
