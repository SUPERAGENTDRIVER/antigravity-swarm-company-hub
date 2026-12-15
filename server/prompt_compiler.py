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
from html import escape
from pathlib import Path
from typing import List, Optional, Tuple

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
    "优先使用工单下发的已验证工具链可执行路径，避免在受限环境中反复探测环境。"
    "交活前仅允许执行工单显式指定的极简 L0/L1 定向验证命令（单文件语法检查 + 最小隔离单测，覆盖正常+异常/边界），"
    "严禁超纲自行拼装脚本复刻全套项目打包一致性校验（如复制整仓重建校验）、严禁运行全仓 E2E 回归套件、严禁替主控生成最终打包构建产物。"
    "测试必须使用独立临时目录，严禁读写用户真实数据。隔离测试临时目录的创建与清理一律使用 Python tempfile.TemporaryDirectory() 自动管理，严禁拼装 Remove-Item -Recurse 或 rm -rf 命令触发 Codex 安全策略拦截。"
    "若定向单测失败，最多允许定位修补 2 轮；连续 2 轮仍未通过必须立即停止循环改码，保留当前代码并在最终回复首行以 [BLOCKED_BY_TEST] 写明失败断言、已尝试改法与根因判断交回主控裁决，严禁在单蜂内无限返工耗满超时。"
    "Windows 下调用 PowerShell 必须携带 -NoProfile（优先直接使用已验证 Python -B），避免加载用户 profile.ps1 触发受限语言模式重复报错。"
    "严禁将 >50KB 的大文件、长 JSON 或打包产物整文件打印到标准输出，必须按行号或字段切片读取以防上下文雪崩浪费 Token。"
    "任意非测试命令、环境调用或工具报错连续重复出现 2 次仍未解决时，必须立即停止循环试错，在回复首行以 [BLOCKED_BY_ERROR] 写明原始报错与根因交回主控裁决，严禁反复重试空转。"
    "同编译包（如同一 Go package）多工蜂并行期间，仅可修改专属独立文件、执行格式化（如 gofmt）与编写单测，"
    "严禁擅自改动未授权的公共入口、注册表或共享类型。包级联测由主控收齐各工蜂改动后统一执行。"
)

WORKER_HARD_RULES_NESTED = (
    "只做工单明确要求的内容，严禁顺手加功能或重构无关代码；"
    "接口契约已定死的不准擅自更改输入输出字段或签名；"
    "工单描述的事实与当前仓库代码、类型或数据结构对不上时，必须立即停下来指出差异，严禁照着错误前提硬写；"
    "严禁修改 <territory_lock> 列表之外的任何文件，严禁修改 STATE.md / AGENTS.md / GEMINI.md；"
    "【已开启子子递进代理】若本领地内任务较复杂，允许你在当前 <territory_lock> 白名单范围内继续派生子代理/子任务协作拆解，但必须保证所有子任务互不冲突且严格不出本领地红线；"
    "不安装未经明确授权的新依赖，不执行 git commit，不执行 git push；"
    "优先使用工单下发的已验证工具链可执行路径，避免在受限环境中反复探测环境。"
    "交活前仅允许执行工单显式指定的极简 L0/L1 定向验证命令（单文件语法检查 + 最小隔离单测，覆盖正常+异常/边界），"
    "严禁超纲自行拼装脚本复刻全套项目打包一致性校验（如复制整仓重建校验）、严禁运行全仓 E2E 回归套件、严禁替主控生成最终打包构建产物。"
    "测试必须使用独立临时目录，严禁读写用户真实数据。隔离测试临时目录的创建与清理一律使用 Python tempfile.TemporaryDirectory() 自动管理，严禁拼装 Remove-Item -Recurse 或 rm -rf 命令触发 Codex 安全策略拦截。"
    "若定向单测失败，最多允许定位修补 2 轮；连续 2 轮仍未通过必须立即停止循环改码，保留当前代码并在最终回复首行以 [BLOCKED_BY_TEST] 写明失败断言、已尝试改法与根因判断交回主控裁决，严禁在单蜂内无限返工耗满超时。"
    "Windows 下调用 PowerShell 必须携带 -NoProfile（优先直接使用已验证 Python -B），避免加载用户 profile.ps1 触发受限语言模式重复报错。"
    "严禁将 >50KB 的大文件、长 JSON 或打包产物整文件打印到标准输出，必须按行号或字段切片读取以防上下文雪崩浪费 Token。"
    "任意非测试命令、环境调用或工具报错连续重复出现 2 次仍未解决时，必须立即停止循环试错，在回复首行以 [BLOCKED_BY_ERROR] 写明原始报错与根因交回主控裁决，严禁反复重试空转。"
    "同编译包（如同一 Go package）多工蜂并行期间，仅可修改专属独立文件、执行格式化（如 gofmt）与编写单测，"
    "严禁擅自改动未授权的公共入口、注册表或共享类型。包级联测由主控收齐各工蜂改动后统一执行。"
)

REVIEWER_HARD_RULES = (
    "你是独立 IQC 终审巡检员，只看不改（严禁修改任何业务文件）。"
    "先用 git status 与 git diff（含未跟踪新文件）核查全部实际改动，对照状态主文档与验收标准逐条核验，必要时运行只读测试或类型检查。"
    "对曾超时续接（resume）或触发静默句柄清理（hang_guard_triggered）的任务，重点核查改动完整性，"
    "并对照日志确认最后一次测试通过后是否存在二次写入。若有二次写入，此前测试作废，须针对最终改动重新实测。"
    "对标记了 watchdog_triggered 或发生过故障接管（failover）的任务，额外核查切换前后是否存在跨领地脏写或半截残余修改。"
    "审查执行 PowerShell 命令同样必须携带 -NoProfile（优先使用已验证 Python -B），严禁整文件打印 >50KB 大文件或打包产物，遇同一环境报错连续 2 次即停止盲试并直接记录现象出结论。"
    "发现的问题严格分为两级：\n"
    "1. 【挡上线】：会导致算错钱/数据损坏丢失、权限越界、违反已定接口契约、跨领地误改他人文件、编译或运行崩溃，且必须写明具体触发路径与文件行号；\n"
    "2. 【建议】：代码风格或非阻塞优化项，不挡上线。\n"
    "中文输出格式：第一行先写明确结论（【通过】或【不通过】），再列出【挡上线】清单与【建议】清单。"
)


def check_state_bloat(active_chars: int, limit: int = 8000) -> str:
    """Return a short reminder when the active state document grows too large."""
    if active_chars > limit:
        return (
            f"状态主账本当前有效内容为 {active_chars} 字符，已超过 {limit} 字符。"
            "请总指挥将旧里程碑移入 <!-- ARCHIVE_START --> 归档瘦身。"
        )
    return ""


def _state_keywords(owned_paths: Optional[List[str]], task_text: str) -> set[str]:
    keywords: set[str] = set()
    identifier_re = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{2,}")
    for value in owned_paths or []:
        path = Path(str(value).replace("\\", "/"))
        parts = [part for part in path.parts if part not in ("/", "")]
        for part in parts:
            keywords.update(match.lower() for match in identifier_re.findall(part))
            stem = Path(part).stem
            keywords.update(match.lower() for match in identifier_re.findall(stem))
    keywords.update(match.lower() for match in identifier_re.findall(task_text or ""))
    keywords.update(match.lower() for match in re.findall(r"(?i)\bF[1-7]\b", task_text or ""))
    return keywords


def extract_relevant_state_sections(
    ws: str,
    rel: str = "docs/STATE.md",
    owned_paths: Optional[List[str]] = None,
    task_text: str = "",
    max_chars: int = 6500,
) -> Tuple[str, int]:
    """Read active state text and select complete sections relevant to a task."""
    try:
        full = (Path(ws).expanduser().resolve() / rel).resolve()
        if not full.exists() or not full.is_file():
            message = f"（未找到状态主文档 {rel}，请严格依据本工单指令执行）"
            return message, len(message)
        active_content = full.read_text(encoding="utf-8", errors="replace").strip()
    except Exception as exc:
        message = f"（读取状态主文档失败: {exc}）"
        return message, len(message)

    archive_match = ARCHIVE_SPLIT_RE.search(active_content)
    if archive_match:
        active_content = active_content[: archive_match.start()].rstrip()
    active_chars = len(active_content)
    if active_chars <= max_chars:
        return active_content, active_chars

    heading_matches = list(re.finditer(r"(?m)^(?=#{2,3}\s+)", active_content))
    sections: List[str] = []
    if heading_matches:
        sections.append(active_content[: heading_matches[0].start()].rstrip())
        for index, match in enumerate(heading_matches):
            end = heading_matches[index + 1].start() if index + 1 < len(heading_matches) else active_chars
            sections.append(active_content[match.start() : end].rstrip())
    else:
        sections = [active_content]

    if not sections[0] and len(sections) > 1:
        sections = sections[1:]

    titles = [next((line.strip() for line in section.splitlines() if line.startswith("##")), "# 文档概况") for section in sections]
    keywords = _state_keywords(owned_paths, task_text)

    def section_score(section: str) -> int:
        words = {word.lower() for word in re.findall(r"[A-Za-z_][A-Za-z0-9_.-]{2,}|\bF[1-7]\b", section, re.I)}
        return len(keywords & words)

    selected = {0}
    ranked = sorted(
        range(1, len(sections)),
        key=lambda index: (section_score(sections[index]), -index),
        reverse=True,
    )

    def assemble(chosen: set[int]) -> str:
        parts: List[str] = []
        for index, section in enumerate(sections):
            if index in chosen:
                if section:
                    parts.append(section)
            else:
                parts.append(f"[已按任务相关性省略无关章节: {titles[index]}]")
        return "\n\n".join(parts)

    # Keep the overview and account for omission markers before selecting sections.
    if len(assemble(selected)) > max_chars and len(sections[0]) > max_chars:
        marker = "\n...[概况章节过长，已在节末安全截断]"
        sections[0] = sections[0][: max(0, max_chars - len(marker))].rstrip() + marker
    for index in ranked:
        if section_score(sections[index]) <= 0:
            continue
        omitted_text = f"[已按任务相关性省略无关章节: {titles[index]}]"
        available_chars = max_chars - len(assemble(selected)) + len(omitted_text)
        section = sections[index]
        if len(section) > max_chars:
            marker = "\n...[单节超过上限，已在节末安全截断]"
            if available_chars <= len(marker):
                continue
            section = section[: available_chars - len(marker)].rstrip() + marker
        elif len(section) > available_chars:
            continue
        original_section = sections[index]
        sections[index] = section
        candidate = selected | {index}
        if len(assemble(candidate)) <= max_chars:
            selected = candidate
        else:
            sections[index] = original_section

    # A single oversized section is truncated only at its end and marked.
    if len(sections) == 1 and len(sections[0]) > max_chars:
        marker = "\n...[单节超过上限，已在节末安全截断]"
        return sections[0][: max(0, max_chars - len(marker))].rstrip() + marker, active_chars
    return assemble(selected), active_chars


def read_state_doc_excerpt(
    workspace_dir: str,
    state_doc_path: str,
    max_chars: int = 4000,
    strip_archive: bool = True,
) -> str:
    content, _ = extract_relevant_state_sections(
        workspace_dir,
        state_doc_path,
        None,
        "",
        max_chars,
    )
    try:
        full = (Path(workspace_dir).expanduser().resolve() / state_doc_path).resolve()
        source = full.read_text(encoding="utf-8", errors="replace") if full.is_file() else ""
        archive_match = ARCHIVE_SPLIT_RE.search(source)
        if archive_match:
            if strip_archive:
                content += "\n\n（已自动省略历史归档分区以节省 Token）"
            else:
                content += "\n\n" + source[archive_match.start() :].strip()
    except Exception:
        pass
    return content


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

    raw = raw_task.strip()
    criteria_source = acceptance_criteria or ""
    state_excerpt, _ = extract_relevant_state_sections(
        workspace_dir,
        state_doc_path,
        owned_paths,
        f"{raw_task}\n{criteria_source}",
    )
    owned_block = "\n".join(f"- {p}" for p in owned_paths) if owned_paths else "- （未指定）"
    criteria_text = (
        acceptance_criteria.strip()
        if acceptance_criteria and acceptance_criteria.strip()
        else "严格实现工单目标，保持既有接口契约不变，领地内代码通过基础语法/类型冒烟检查。"
    )
    rules_text = WORKER_HARD_RULES_NESTED if allow_nested_subagents else WORKER_HARD_RULES_FLAT

    is_structured = ("# Role & Objective" in raw) or ("<instructions>" in raw)
    if is_structured:
        structured_rules_text = rules_text.replace("<territory_lock>", "领地清单")
        territory = (
            "<territory_lock>\n"
            "唯一允许新建/修改的文件或目录：\n"
            f"{owned_block}\n"
            f"只读参考账本（严禁修改）：{state_doc_path}\n"
            "</territory_lock>"
        )
        lock_pattern = re.compile(r"<territory_lock>.*?</territory_lock>", re.S)
        if lock_pattern.search(raw):
            raw = lock_pattern.sub("", raw, count=1).strip()
            raw = lock_pattern.sub("", raw).strip()
            success_heading = re.search(r"(?m)^# Success Criteria.*$", raw)
            if success_heading:
                insert_at = raw.find("\n", success_heading.start())
                if insert_at >= 0:
                    raw = raw[: insert_at + 1] + territory + "\n" + raw[insert_at + 1 :]
                else:
                    raw += "\n\n" + territory
            else:
                raw += "\n\n" + territory
        else:
            success_heading = re.search(r"(?m)^# Success Criteria.*$", raw)
            if success_heading:
                insert_at = raw.find("\n", success_heading.start())
                if insert_at >= 0:
                    raw = raw[: insert_at + 1] + territory + "\n" + raw[insert_at + 1 :]
                else:
                    raw += "\n\n" + territory
            else:
                raw += "\n\n" + territory

        if "<context>" not in raw:
            raw += (
                "\n\n<context>\n"
                f'<doc id="STATE" path="{state_doc_path}" access="read-only">\n'
                f"{escape(state_excerpt, quote=False)}\n"
                "</doc>\n"
                "</context>"
            )
        if "<instructions>" not in raw:
            raw += f"\n\n<instructions>\n{structured_rules_text}\n</instructions>"
        if "<output_contract>" not in raw:
            raw += (
                "\n\n<output_contract>\n"
                "完成后请用简明中文汇报修改文件、核心实现、验证结果及风险。\n"
                "</output_contract>"
            )
        guardrail = f"<swarm_guardrail>\n{structured_rules_text}\n</swarm_guardrail>"
        raw = re.sub(r"<swarm_guardrail>.*?</swarm_guardrail>", "", raw, flags=re.S).strip()
        raw += "\n\n" + guardrail
        return raw

    return (
        "# Role & Objective\n"
        "你是施工蜂群中的专职开发工蜂。你的唯一目标是在专属文件领地内精准完成下方派工单，不跨界、不扩写、不臆造。\n\n"
        "# Task Assignment\n"
        f"{raw}\n\n"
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
    sandbox_bypassed_tasks: Optional[List[str]] = None,
    sibling_touched_files: Optional[List[str]] = None,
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

    notices = ""
    if sandbox_bypassed_tasks:
        tasks = "\n".join(f"- {escape(task, quote=False)}" for task in sandbox_bypassed_tasks)
        notices += (
            "\n<sandbox_risk_notice>\n"
            "以下任务标记为 sandbox_bypassed=True：\n"
            f"{tasks}\n"
            "请逐项核查，确认无工作区外副作用，并在终审报告中明确提示“Windows 写沙箱已绕过（已暴露、未消除）”。\n"
            "</sandbox_risk_notice>\n"
        )
    if sibling_touched_files:
        files = "\n".join(f"- {escape(path, quote=False)}" for path in sibling_touched_files)
        notices += (
            "\n<sibling_overlap_notice>\n"
            "以下兄弟领地文件在并发期间发生变动（sibling_touched）：\n"
            f"{files}\n"
            "请逐一核查各文件的 diff 归属是否符合任务职责边界。\n"
            "</sibling_overlap_notice>\n"
        )

    return (
        "# Role & Objective\n"
        "你是独立质量巡检（IQC）终审官，负责对当前工作区的代码变更执行零偏见审查。\n\n"
        "<instructions>\n"
        f"{REVIEWER_HARD_RULES}\n"
        "</instructions>\n"
        f"{focus_files}"
        f"{notices}"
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
