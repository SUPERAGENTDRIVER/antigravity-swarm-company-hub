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

- **锁定目标项目与账本**：先确认目标 `workspace_dir`，通过 `open_swarm_console(workspace_dir=...)` 对齐控制台与该项目的 `docs/STATE.md` 及 `docs/PREVENTION.md`。
- **Codex 全权施工、胖文件前置询问与两档拆单**：`codex_enabled` 开启时取消“主控直办档”，所有业务代码与单测一律派给 Codex。判定“单蜂档/蜂群档”前先核查“胖文件前置拆分询问”：仅对非构建产物的巨型源码/测试文件（如 `>800 行` 或 `>35 KB`）且含 **2 块以上可独立验收、可划分互斥领地的闭环**、并行收益覆盖拆分与合波成本时，开工前向老板简短问一次（同一里程碑同一瓶颈只问一次），写清瓶颈文件、可并行路数、所需波次与仍须串行步骤，给 ① 新文件外挂并行 / ② 先拆老文件再并行（搬家波严禁混入新功能且须先过基线回归） / ③ 不拆单蜂直接改 三选一，支持老板直接指定拆分粒度与工蜂数。随后按两档派工：**单蜂档**（`≤2 文件` 或紧耦合单模块 `≤250 行`）由单蜂闭环；**蜂群档**（`>250 行` 或跨模块 4+ 文件）按可独立验收闭环多路并发（常态每单 1～3 源码文件、新增 `≤400` 行）。涉及 4+ 文件共享未落盘 DOM ID、函数签名或数据结构时执行三步法：① 先明确薄契约（需落盘业务代码契约时作为第 1 波派 1 路 `low` 工蜂落盘验证） → ② 按互不重叠的 1～3 个源码文件多路并行派工（构建打包产物归合波生成，严禁列入工蜂 `owned_paths`） → ③ 合波阶段统一执行 1 次构建与全量测试。绑定互不重叠的 `owned_paths`，严禁含 `docs/STATE.md`、`docs/PREVENTION.md`、`rules/AGENTS.md`。
- **客观 `complexity` 定档表**：
  - `low`（420s）：单文件或 `≤2 文件` 的局部小改与单测补丁；
  - `medium`（660s）：1～3 个文件的常规独立模块实现；
  - `high`（900s）：4+ 文件跨模块修改，或单文件但涉及复杂流式解析器、状态机、多分支协议联调。
- **单文件聚焦与依赖分波**：有跨文件接口或 DOM 依赖的任务必须分波派发（提供契约波先落盘，依赖波后执行）。
- **事实当场核验（铁律）**：写入工单的真实文件名、DOM ID、函数签名、字段类型一律当场用命令取值，禁止凭记忆或手算差值数量。
- **派单前双查与工具链 PATH 前置**：除接口签名、DOM ID 可当场用命令取值外，派单前必须查实真实状态枚举值（例如 `"complete"` 与 `"done"` 的实际约定）以及所有路由、鉴权、中间件、CORS、CSP 拦截点。已探明的非默认工具链（Node、Go、Python 等）必须把绝对路径前置写入工单。
- **缺阻塞性业务决策时先问老板**：涉及业务逻辑分叉或不可逆删改时，先提 1-3 个简明问题拍板后再派单。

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
- [唯一极简 L0/L1 验证命令：显式写死唯一一条单文件语法检查 + 最小隔离单测命令，严禁超纲自造全仓/打包重建校验]
- [2 轮修补止损熔断：若定向单测失败，最多允许修补 2 轮；连续 2 轮仍未通过必须立即停止改码，在汇报首行以 `[BLOCKED_BY_TEST]` 写明失败断言、已试改法与根因判断交回主控裁决]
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
- 编写正常路径与异常/边界路径的针对性隔离单测，并运行单测试文件及单包快速语法/类型检查。严禁跑全仓回归与完整打包 `build`；同 Go 包并行期仅运行 `gofmt` 与编写单测，收齐后由主控执行包测试门禁。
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
- 派单前核对 4 项关键参数：`workspace_dir` 指向目标项目根目录、`owned_paths` 互不重叠且不含受保护账本/规则、`complexity` 按常规 `medium`/核心 `high` 填写、`wait=false` 异步派发并在**同一回合立即启动后台 `wait_any_command`（`wait_tasks.py --any`）增量等待**。
- **带 60s 短尾保护的滚动补位**：`wait_tasks.py --any --seen` 每次唤醒先错峰单审刚完工那路的 `git diff` 与单测。仅当同时满足“有可用健康空闲槽、前置依赖已审绿、写入范围互斥、预计在途剩余空窗 >60s，或属当前里程碑关键路径必需任务”时立即补派，否则速审后续等收齐合波。
- 测试约定：工单中要求工蜂仅做本领地语法冒烟与隔离临时目录单测（严禁读写用户真实数据，全链路交由 IQC 统一执行）。
