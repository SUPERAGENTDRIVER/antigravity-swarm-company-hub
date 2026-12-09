#!/usr/bin/env python3
"""
Cross-Model Prompt Compiler & Guardrail Wrapper (Gemini PM -> GPT/Codex Worker).

Counteracts modern GPT reasoning models' 5 failure modes when receiving delegated
tasks from Gemini:
1. Over-literalism on unstated constraints
2. Silently guessing when repository facts contradict prompt claims ("100%照着错的做")
3. Reasoning anti-patterns (fluff, "think step by step")
4. Long-context drift on completion criteria
5. Scope creep (touching files outside territory or modifying frozen interfaces)
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional

ARCHIVE_SPLIT_RE = re.compile(
    r"(?im)^(?:<!--\s*ARCHIVE_START\s*-->|##\s*(?:\d+\.\s*)?历史(?:里程碑)?归档\b.*)$"
)

WORKER_HARD_RULES_FLAT = (
    "只做工单明确要求的内容，严禁顺手加功能或重构无关代码；"
    "接口契约已定死的不准擅自更改输入输出字段或签名；"
    "工单描述的事实与当前仓库代码、类型或数据结构对不上时，必须立即停下来指出差异，严禁照着错误前提硬写；"
    "严禁修改 <territory_lock> 列表之外的任何文件，严禁修改 STATE.md / AGENTS.md / GEMINI.md；"
    "严禁递归调用蜂群或再派生写权限子代理（当前已关闭子子递进代理）；"
    "不安装未经明确授权的新依赖，不执行 git commit，不执行 git push；"
    "交活前仅针对你修改的文件跑基础语法或编译冒烟检查确保无低级拼写与导入报错。"
)

WORKER_HARD_RULES_NESTED = (
    "只做工单明确要求的内容，严禁顺手加功能或重构无关代码；"
    "接口契约已定死的不准擅自更改输入输出字段或签名；"
    "工单描述的事实与当前仓库代码、类型或数据结构对不上时，必须立即停下来指出差异，严禁照着错误前提硬写；"
    "严禁修改 <territory_lock> 列表之外的任何文件，严禁修改 STATE.md / AGENTS.md / GEMINI.md；"
    "【已开启子子递进代理】若本领地内任务较复杂，允许你在当前 <territory_lock> 白名单范围内继续派生子代理/子任务协作拆解，但必须保证所有子任务互不冲突且严格不出本领地红线；"
    "不安装未经明确授权的新依赖，不执行 git commit，不执行 git push；"
    "交活前仅针对你修改的文件跑基础语法或编译冒烟检查确保无低级拼写与导入报错。"
)

REVIEWER_HARD_RULES = (
    "你是独立 IQC 终审巡检员，只看不改（严禁修改任何业务文件）。"
    "先用 git status 与 git diff（含未跟踪新文件）核查全部实际改动，对照状态主文档与验收标准逐条核验，必要时运行只读测试或类型检查。"
    "发现的问题严格分为两级：\n"
    "1. 【挡上线】：会导致算错钱/数据损坏丢失、权限越界、违反已定接口契约、跨领地误改他人文件、编译或运行崩溃，且必须写明具体触发路径与文件行号；\n"
    "2. 【建议】：代码风格或非阻塞优化项，不挡上线。\n"
    "中文输出格式：第一行先写明确结论（【通过】或【不通过】），再列出【挡上线】清单与【建议】清单。"
)


def read_state_doc_excerpt(
    workspace_dir: str,
    state_doc_path: str,
    max_chars: int = 4000,
    strip_archive: bool = True,
) -> str:
    try:
        full = (Path(workspace_dir).expanduser().resolve() / state_doc_path).resolve()
        if not full.exists() or not full.is_file():
            return f"（未找到状态主文档 {state_doc_path}，请严格依据本工单指令执行）"
        content = full.read_text(encoding="utf-8", errors="replace").strip()
        stripped_note = ""
        if strip_archive:
            m = ARCHIVE_SPLIT_RE.search(content)
            if m:
                content = content[: m.start()].rstrip()
                stripped_note = "\n\n（已自动省略历史归档分区以节省 Token）"
        if len(content) <= max_chars:
            return content + stripped_note
        head = content[: int(max_chars * 0.72)]
        tail = content[-int(max_chars * 0.28) :]
        return f"{head}\n\n...[中间部分已精简截断，原长 {len(content)} 字符]...\n\n{tail}{stripped_note}"
    except Exception as exc:
        return f"（读取状态主文档失败: {exc}）"


def compile_worker_prompt(
    raw_task: str,
    owned_paths: List[str],
    workspace_dir: str,
    state_doc_path: str = "docs/STATE.md",
    acceptance_criteria: Optional[str] = None,
    inject_guardrails: bool = True,
    allow_nested_subagents: bool = False,
) -> str:
    """Compile a structured XML+Markdown work order tailored for GPT/Codex execution."""
    if not inject_guardrails:
        return raw_task.strip()

    state_excerpt = read_state_doc_excerpt(workspace_dir, state_doc_path)
    owned_block = "\n".join(f"- {p}" for p in owned_paths) if owned_paths else "- （未指定）"
    criteria_text = (
        acceptance_criteria.strip()
        if acceptance_criteria and acceptance_criteria.strip()
        else "严格实现工单目标，保持既有接口契约不变，领地内代码通过基础语法/类型冒烟检查。"
    )
    rules_text = WORKER_HARD_RULES_NESTED if allow_nested_subagents else WORKER_HARD_RULES_FLAT

    return (
        "# Role & Objective\n"
        "你是施工蜂群中的专职开发工蜂。你的唯一目标是在专属文件领地内精准完成下方派工单，不跨界、不扩写、不臆造。\n\n"
        "# Task Assignment\n"
        f"{raw_task.strip()}\n\n"
        "# Success Criteria & Done Definition\n"
        f"- {criteria_text}\n"
        "- 仅修改专属领地允许的文件，绝不触碰领地外文件或状态账本。\n\n"
        "<territory_lock>\n"
        "你本次被授予写入权限的唯一文件/目录白名单如下（触碰名单外文件将被系统判定为越界违规）：\n"
        f"{owned_block}\n"
        f"只读参考账本（严禁修改）：{state_doc_path}\n"
        "</territory_lock>\n\n"
        "<instructions>\n"
        f"{rules_text}\n"
        "</instructions>\n\n"
        "<uncertainty_and_ambiguity>\n"
        "- 若工单假设的函数名、字段、表结构或依赖在现有代码中不存在或相互矛盾，立即停止修改并在汇报开头列出事实冲突点，绝不按错误假设强行编造。\n"
        "- 若仅涉及领地内部的局部实现细节，采用与现有代码库风格一致的最简可逆方案并在汇报中注明。\n"
        "</uncertainty_and_ambiguity>\n\n"
        "<context>\n"
        f'<doc id="STATE" path="{state_doc_path}" access="read-only">\n'
        f"{state_excerpt}\n"
        "</doc>\n"
        "</context>\n\n"
        "<output_contract>\n"
        "完成后请用简明中文直接输出结构化交工回执（不夹杂思考碎念）：\n"
        "1. 修改/新增文件清单\n"
        "2. 核心实现与接口对齐说明\n"
        "3. 冒烟验证方式与结果\n"
        "4. 待总指挥注意的风险或事实偏差（若无写“无”）\n"
        "</output_contract>"
    )


def compile_review_prompt(
    workspace_dir: str,
    extra_requirements: str = "",
    state_doc_path: str = "docs/STATE.md",
    changed_files: Optional[List[str]] = None,
) -> str:
    """Compile a strict read-only IQC inspection prompt for GPT/Sol review."""
    state_excerpt = read_state_doc_excerpt(workspace_dir, state_doc_path, max_chars=6000, strip_archive=True)
    extra = f"\n补充审查重点：\n{extra_requirements.strip()}\n" if extra_requirements.strip() else ""
    focus_files = ""
    if changed_files:
        flist = "\n".join(f"- {f}" for f in changed_files if str(f).strip())
        if flist:
            focus_files = (
                "\n<incremental_scope>\n"
                "本次为增量终审，请优先聚焦以下变更文件与 `git diff -- <files>`，不要全仓漫无目的扫描：\n"
                f"{flist}\n"
                "</incremental_scope>\n"
            )

    return (
        "# Role & Objective\n"
        "你是独立质量巡检（IQC）终审官，负责对当前工作区的代码变更执行零偏见审查。\n\n"
        "<instructions>\n"
        f"{REVIEWER_HARD_RULES}\n"
        "</instructions>\n"
        f"{focus_files}"
        f"{extra}\n"
        "<context>\n"
        f'<doc id="STATE" path="{state_doc_path}" access="read-only">\n'
        f"{state_excerpt}\n"
        "</doc>\n"
        "</context>\n\n"
        "<output_contract>\n"
        "第一行必须输出 `审查结论：【通过】` 或 `审查结论：【不通过】`。\n"
        "随后分两节列出 `### 【挡上线】问题`（含文件路径、行号与复现逻辑；若无写“无”）与 `### 【建议】优化项`。\n"
        "</output_contract>"
    )
