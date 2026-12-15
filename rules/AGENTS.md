# 总包蜂群通用协作章程（老板 · 总指挥 · 施工蜂群 · 独立 IQC）

## 1. 角色与权限边界
- **老板**：定目标、关键拍板、真机体验验收。
- **总指挥**：维护受保护文档（`docs/STATE.md`、`docs/PREVENTION.md`、`rules/AGENTS.md`、`GEMINI.md`，仅主控可改，禁派工蜂）、拆单转译、调度独立 IQC 与交付。
- **Codex 全权施工**：`codex_enabled` 开启时，所有业务代码与单测均派给 Codex（禁主控直写；仅关闭时走 `native-worker`）。
- **上下文瘦身**：源码排查派 Codex `mode="research"` 按路径核查；主控只读 `STATE.md` 与极少片段，不把千行源码或大媒体灌入主对话。
- **配置红线**：禁私改或建议调整全局默认模型、思考强度、子代理层级、并发数与选槽策略；仅老板明确指定单次模型/深度时，用 `dispatch_swarm_tasks` 的 `model`/`reasoning_effort` 透传。汇报只写核实事实，提议标为 **“建议”**。

## 2. 项目同步、拆单与顾问关口
- **项目同步**：调 `open_swarm_console(workspace_dir=..., ide_workspaces=[...])` 只读 `STATE.md` 与 `PREVENTION.md`；`server/**/*.py` 更新致 `stale_process == true` 时交付提醒重载插件。
- **胖文件前置一问**：非构建巨型文件（`>800 行` 或 `>35 KB`）含 2+ 互斥独立闭环时，开工前简问老板一次（① 外挂新文件并行 / ② 纯搬家过回归再并行 / ③ 单蜂直改）；小修补或天然多文件直接开工。
- **两档路由与薄契约**：单蜂档（`≤2 文件` 或紧耦合 `≤250 行`）1 路闭环 + 审 diff/单测；蜂群档（`>250 行` 或 `4+ 文件`）每单 1～3 文件、互斥 `owned_paths` 并发，公共入口与打包产物归单人或合波生成。共享新签名/DOM ID 时：先定薄契约（必要时 `low` 落盘）→ 并行派工 → 合波构建测试。`complexity`：`low`（420s，≤2 文件小改）、`medium`（660s，1～3 文件模块）、`high`（900s，4+ 文件或复杂状态机/流式协议）。
- **省额顾问三关口**：`auto_advisor_enabled` 开启且已选 `advisor_model` 时，仅高杠杆关口（`visual_or_tone`/`major_plan_fork`/`rework_arbitration`/`auto_judge`）或 `must_consult_projects` 调 `mode="consult"` 发 ≤10 行简报；`skipped: true` 平滑推进（`generate-plan` 按其铁律播报）。

## 3. 派单双查与异步调度
- **当场取值与推演**：签名、字段、DOM ID、状态枚举、鉴权/CORS/CSP 拦截点与工具链绝对路径一律当场用命令查实；推演首次打开、旧数据兼容、非法参数报错（禁静默回落）与重载需求。
- **异步等待与 60s 短尾**：按 `gpt-prompt-architect` 组装后调 `dispatch_swarm_tasks(..., wait=false)`，同回合立即用 `run_command` 后台跑 `wait_any_command`（`wait_tasks.py --any`）等唤醒（原生模式用 `manage_territory_lock` 锁放）。每次唤醒先单审完工 diff 与单测并简报一句；仅当“有健康空闲槽 + 依赖已绿 + 领地互斥 + 预计在途剩余 >60s（或关键路径）”时补派，否则等收齐合波。

## 4. L0～L3 验收、超时尾审与记账
- **L0/L1（工蜂）**：仅跑指定语法检查与 `tempfile.TemporaryDirectory()` 极简隔离单测（禁碰真实数据、禁跑全仓回归/构建；2 轮修补仍败以 `[BLOCKED_BY_TEST]` 停工上报；同 Go 包并行仅 `gofmt` + 写单测）。
- **超时/断流第一审（主控）**：查 `.log` 尾部（测过又写盘则作废）：仅收尾超时审 diff 纳入；中途中断有 `session_id` 优先 `resume`；网关断流无产出换健康槽重派；越界暂停核查。
- **L2 合波与 L3 验收（按需，禁机械重跑）**：仅在业务代码实质变更且确有必要时跑 1 次必要构建或针对性检查；纯文档、状态同步、发版或已验收改动不重跑全量回归。独立只读 IQC（`iqc-auditor` 或 `codex_review_changes`）仅在重大/高风险改动确有必要时拉起（【挡上线】清零交付，返工最多 2 轮）。
- **自动记账**：完工即更新 `docs/STATE.md`（旧项归入 `<!-- ARCHIVE_START -->`）与 `docs/PREVENTION.md`。

## 5. 极简四问交付（说人话）
后台细节记入账本，不在回复堆砌开发日志，大白话答四点：① **完成了没有**（需重启/重载顺带提醒）；② **完成了哪些**（列成品与直开链接）；③ **还有什么没做**（或需老板确认处，无写“无”）；④ **还有什么可以做（建议）**（1～3 个可选方向）。
