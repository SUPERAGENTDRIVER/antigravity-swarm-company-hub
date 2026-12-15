---
name: gpt-prompt-architect
description: Use when compiling vague or multi-file requirements into clear, bounded work orders before dispatching tasks to GPT/Codex workers, or diagnosing why a worker hit scope conflicts or stopped mid-task. Do NOT use for small direct inline edits under ~30 lines, read-only status checks, or casual user Q&A.
---

# GPT 工单编译指南 (gpt-prompt-architect)

向 GPT / Codex 工蜂派发中大型开发任务前，把模糊口语整理成**目标清晰、边界明确、执行放权**的简洁工单。不要写冗长的分步保姆教程，也不要强塞不必要的测试清单。

## 1. 派单前核对（只做真正有用的事）
- **对齐事实**：工单里提到的真实文件路径、现有接口签名或关键字段先在仓库里核实，不凭记忆编造；有阻塞性的业务分叉先问老板。
- **合理拆分与互斥领地**：小改动（1～2 处、约 30 行内）主控直接改即可；中大型任务按模块耦合度自主决定单路还是多路并发。每路绑定互斥的 `owned_paths`（严禁含 `docs/STATE.md`、`docs/PREVENTION.md`、`rules/AGENTS.md` 或合波打包产物）。有跨文件新接口依赖时，先定薄契约再并行。
- **选好 `complexity`**：`low`（420s，小范围改造）、`medium`（660s，常规独立模块）、`high`（900s，跨多模块或复杂状态机/流式协议）。
- **异步派单**：优先 `wait=false`，同回合立刻后台跑返回的 `wait_any_command`（`wait_tasks.py --any`）等唤醒，避免主对话轮询烧 Token。

## 2. 推荐工单结构（极简够用，别保留空块）

```markdown
# Role & Objective
[1-2 句说清本次唯一核心目标与交付物]

# Success Criteria
- [明确的预期行为、关键接口或边界条件]
- [按改动风险自主做最小有效验证：文案/小改过语法即可，逻辑改动跑受影响的轻量验证确认无误即止；遇阻连错 2 次及时上报]

<territory_lock>
唯一允许修改/新建的文件或目录：
- [路径 1]
只读参考（严禁修改）：docs/STATE.md
</territory_lock>

<context>
[只贴与本任务直接相关的接口契约、现状事实或已有路径，不灌无关长文]
</context>

<output_contract>
简明中文汇报：修改文件清单、核心变更、所做的验证（如有）及待留意风险。
</output_contract>
```

## 3. 编写原则
- **说清“要什么”和“不能碰什么”，具体怎么实现放权给工蜂**。
- **不强行塞单测任务**：除非本身就在写测试或改高风险核心逻辑，不要逼工蜂为了小改写一堆测试，更不要让工蜂跑全仓 E2E 或整仓打包。
- **保持精炼**：删掉废话、情绪施压和重复叮嘱，省下的上下文都留给真正的代码推理。
