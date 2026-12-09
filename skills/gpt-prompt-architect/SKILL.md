---
name: gpt-prompt-architect
description: Use when compiling vague or conversational requirements into zero-ambiguity work orders before dispatching tasks to GPT/Codex workers, or diagnosing why a GPT worker misunderstood boundaries, hallucinated interfaces, or stopped mid-task. Do NOT use for small direct inline edits under 30 lines, read-only status checks, or casual user Q&A.
---

# GPT 跨模型工单转译器 (gpt-prompt-architect)

Gemini 与 GPT（如 GPT-6 / GPT-5 推理系列 Astra、Sol、Terra）的底层对齐习惯存在显著差异。将工单派发给外部 GPT 工蜂前，必须按以下五步把口语需求编译为**无歧义、自包含、锁死边界**的结构化工单，对冲现代 GPT 的五大失效模式：
1. **过度字面化**（隐含前提未写明就漏做或死抠字面）；
2. **模糊词静默锁定单一解释**（遇到事实冲突不提问也不停，100% 照着错误前提硬写）；
3. **规则冲突与提示词过载**（客套话与推理反模式干扰推理预算）；
4. **长上下文首尾衰减**（读完长背景后遗忘输出契约与禁令）；
5. **主动性失衡**（擅自顺手重构无关文件，或停在半路等确认）。

## Step 1：拆解交付物并核对目标项目事实

- **锁定目标项目与账本（防错目录铁律）**：先确认本次任务对应的目标 `workspace_dir`（严禁将插件目录 `~/.gemini/config/plugins/swarm-company-hub` 误当作业务项目），通过 `sync_project_workspace` 对齐控制台与该项目的 `docs/STATE.md`。
- **一单只做一个闭环交付物**：互不依赖的模块拆成多张工单并行派发，每张工单绑定互不重叠的 `owned_paths`（专属可写文件/目录白名单，禁止包含 `docs/STATE.md` 与 `rules/AGENTS.md`）。
- **派单前事实核验（铁律）**：核对目标项目 `docs/STATE.md` 与源码中的真实文件名、DOM ID、函数签名、数据库字段与依赖版本——GPT 工蜂拿到错误前提时会照错硬写或触发防幻觉停工。若多个工蜂同波次并行依赖彼此新增的接口或 DOM ID，必须在 `<uncertainty_and_ambiguity>` 中显式注明“由同波次并行队友按 `docs/STATE.md` 契约同步新增，不得因此判定事实冲突停工”。
- **缺阻塞性业务决策时先问老板**：涉及业务逻辑分叉、金额规则或不可逆删改时，先向用户提 1-3 个带默认建议的问题拍板后再派单；局部技术细节直接给定合理默认方案。

## Step 2：按目标模型选择编译模式

- **统一推理模式（默认，适用于开启 `reasoning_effort: medium/high/xhigh` 的施工与审查模型）**：
  - 结果与契约导向：写清最终目标、输入输出数据结构、硬性红线与可验证的完成标准。
  - **严禁写死琐碎分步思维手册**，严禁出现“请一步步思考（think step by step）”、“深呼吸”或“展示推理过程”。
  - 优先零样本；仅当输出格式极其特殊时给 1 个极简结构示例。
- **快速非推理模式（仅用于 `reasoning_effort: low/none` 的批量抽取或机械转换）**：
  - 字面显性化，将执行步骤拆入 `# Steps`，并附 1-2 个输入输出校准示例。

## Step 3：使用 Markdown 标题 + XML 边界标签组装工单

按需选用以下标准块（不要保留空标签）：

```markdown
# Role & Objective
[1-2 句定义工蜂职责与本次唯一核心交付物]

# Success Criteria & Done Definition
- [可验证的验收标准 1：如接口入参/出参精确结构、状态码、边界行为]
- [只实现工单明确要求的功能，严禁顺手扩写或重构无关代码]

<territory_lock>
唯一允许新建/修改的文件或目录：
- [路径 1]
- [路径 2]
只读参考账本（严禁修改）：docs/STATE.md
</territory_lock>

<instructions>
- 使用肯定、直接的祈使句写出业务规则与条件分支（若 A 发生则执行 B）。
- 接口已在 docs/STATE.md 定死的部分严禁私自改名或增删必填字段。
- 交活前在领地内运行语法/类型冒烟检查，确保无拼写与导入报错。
</instructions>

<uncertainty_and_ambiguity>
- 自动后台施工规则：严禁编造不存在的表字段、API 或第三方包。若工单描述与仓库现有代码事实冲突，立即停止修改并在汇报首行指出冲突点与缺失项。
- 领地内部的非关键实现细节采用与现有代码一致的最简方案，并在汇报中一句话说明。
</uncertainty_and_ambiguity>

<tool_and_persistence_rules>
- 严禁触碰 <territory_lock> 之外的任何文件；严禁安装未经授权的新依赖；严禁执行 git commit 或 git push。
</tool_and_persistence_rules>

<context>
<doc id="STATE" title="项目状态与接口契约">
[摘取与本工单直接相关的 STATE.md 接口定义与上下文，勿整库倾倒无关日志]
</doc>
</context>

<output_contract>
用中文自包含交付（不夹杂思考碎念）：
1. 实际新增/修改的文件列表
2. 核心实现与契约对齐点
3. 本地语法/冒烟验证命令与结果
4. 发现的风险或事实偏差（无则写“无”）
</output_contract>
```

当 `<context>` 较长时，在工单末尾用 2 行重申核心交付物与 `<territory_lock>` 红线，防止长上下文衰减。

## Step 4：派发前静默剪枝与参数核对

- 删除无效客套与情绪施压（如“请你务必认真”、“给你小费”、全大写感叹号、“穷尽一切可能”）。
- 消解自相矛盾的规则（例如要求修改某个模块却未将其路径列入 `owned_paths`）。
- 派单前核对 4 项关键参数：`workspace_dir` 指向目标项目根目录、`owned_paths` 互不重叠且不含只读账本、`complexity` 按常规 `medium`/核心 `high` 填写、`wait=false` 异步派发并用 `wait_command` 后台零 Token 等待。
