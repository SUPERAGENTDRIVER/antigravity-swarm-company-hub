# 更新日志（Changelog）

本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [1.6.0] - 2026-12-15

### 新增
- **零 Token 本地实时进程监工与有界跨引擎自动兜底（`server/pool/exec_watchdog.py`）**：
  - 纯 Python 标准库按字节增量扫描子进程输出，不消耗任何模型额度；穿透 Windows/POSIX 包装链（如 `cmd.exe -> node.exe -> codex.exe`）并过滤 `conhost.exe`，准确识别是否有真实外部工具子进程在干活。
  - 实时拦截流式协议异常（含带 ISO 时间戳的 `codex_core::util: OutputTextDelta without active item`）、4/5 不可逆断流、401/403/429 配额鉴权失败、500–504 网关异常、无子进程静默僵死（首包 75s / 中途 105s）、工蜂重复报错死循环与 `>4MB` 日志雪崩，并按严重度分级冷却故障槽（600s / 180s / 90s）。
  - 在确认零脏写、零越界的前提下，同一 `task_id` 原地最多自动接管 2 次（硬封顶防循环）：先切健康备用 Codex 槽，仍不可用时再降级至本机官方 `agy` 省额高性价比 Gemini 模型（优先 `gemini-4-neon-high`，校验 5h/周真实剩余额度），完整保留脱敏后的 `[SWARM-WATCHDOG]` 诊断轨迹。
  - 在工单编译器与子代理提示词中补充 `-NoProfile`、禁整文件打印 `>50KB` 大文件、同错 2 次即通过 `[BLOCKED_BY_ERROR]`/`[BLOCKED_BY_TEST]` 停工止损的护栏。
- **清透星象仪双态 UI 设计系统与物理粒子引擎（`ui/src/js/particles_fx.js` 等）**：
  - 重构浅色白昼星象仪 / 深色哑光石墨双态点阵画布、首屏骨架防黑屏闪烁、居中悬浮胶囊导航坞、Double-Bezel 卡片与透底 3D 星象仪视图。
  - 新增零依赖单 Canvas 粒子交互层（呼吸微星尘鼠标引力、点击多形态粒子爆发、主按钮磁吸微尘与卡片柔和聚光），顶栏提供持久化开关，切后台、开启减少动态效果或静止 4 秒自动停帧休眠。
- **控制台「插件与技能」分类总控（`server/skill_packs.py`、`ui/src/js/plugin_view.js`）**：
  - 新增第 4 个标签页，按需懒加载（不进入高频轮询、不占用池锁），支持 9 大分类总开关与科研 5 个细分学科独立开关，内置核心底座防误关保护与局域网只读禁写。

### 修复与优化
- **修复会话实时 Token 统计虚高与重复叠加**：重启加载状态时归零 `session_in/out_tokens`，刷新槽位时不再将内存会话计数二次叠加进 `.jsonl` 历史扫描值，并在控制台新增「清零」基线按钮。
- **协作规则与后端提示词全面智能化瘦身（省 Token）**：
  - 移除 `task_runner.py` 完工返回值里强制催调 IQC 的提示文案，消除“每次完工机械拉起只读巡检”的额外消耗；
  - 重写 `rules/AGENTS.md`、`agents/iqc-auditor.md`、`agents/native-worker.md` 与 `skills/gpt-prompt-architect/SKILL.md`，去掉过时的行数/秒数死阈值与保姆式规则，改为**按改动风险自主决定最小有效验证**（文档/小改免测，功能改动自选轻量验证即止，仅高风险或用户要求时拉起 IQC），并放开约 30 行以内直观小修由主控直接修改；
  - 瘦身 `server/prompt_compiler.py` 每次派单注入的硬护栏约 44%，并修复结构化工单可能将同一段护栏重复灌入两遍的问题。
- **补齐核心模块隔离单元测试**：新增 `tests/` 目录（涵盖进程监工、跨引擎故障接管、止损护栏、会话 Token 计数与插件分类管理）。

## [1.5.2] - 2026-12-14

### 新增
- **单任务临时指定模型与思考深度**：在 `dispatch_swarm_tasks` 的单个任务项开放可选 `model`（支持 GPT 模型自动选槽、指定槽位、`agy::` 前缀）与 `reasoning_effort`（支持 `auto` / `low` / `medium` / `high` / `xhigh` / `max` / `ultra` / `persistent`）。只在当前这一单生效，不改动控制台里的全局默认设置，非法参数直接返回 `INVALID_ARGUMENT`。
- **新增 `generate-video` 多模型视频导演圆桌技能（`skills/generate-video/`）**：用于制作产品介绍片、演示片等视频内容。支持「先圆桌定调再出片（模式 A）」和「先自由出第一版再看片精修（模式 B）」，Gemini 负责观众留存视角，GPT/Codex 负责看参考片与交付可播放 MP4，Claude 按需把关视觉调性。
- **补充 V4 完整功能介绍视频**：随 `v1.5.2` Release 提供 1080p 完整演示视频，并在 README 顶部增加视频封面入口。

### 优化与安全清理
- **全仓脱敏与说明文档重写**：清理了代码注释、前端占位提示、E2E 测试用例和文档里残留的具体第三方服务名称示例，统一改为通用占位名；重写 `README.md`，明确列出插件能做的具体功能、协议合规边界、安全与隐私机制，以及当前维护状态。
- **全量 E2E 回归扩展至 305 项全绿**（模型侧 MCP 工具仍严格保持 5 个）。

## [1.5.1] - 2026-12-12

### 新增与体验优化
- **Claude 顾问每项目调用上限可直接在面板调整**：策略页顾问卡片新增「每项目 5h 调用上限（次）」输入框（默认 `3` 次，支持 `1–50` 整数实时保存与非法值提示回滚；局域网只读模式自动禁写），配置经 `settings.advisor_max_calls_per_5h` 全链路透传至派单、手动请示与快照。
- **顾问状态显示更直观，告别令人困惑的 `关口余 0/0`**：卡片右上角与顶部三体额度环统一改为展示 **「已调用 X 次 · 已用额度 Y%（余 Z%）」**（额度未同步时显示 `额度待同步`，低额 `<30%` 触发保护时保留红标与低额熔断提示，不再把上限显示成 `0/0`）。

### 稳定性与架构加固
- **更精准的自动顾问判断（少误触发、不白烧额度）**：修复英文短词（如 `UI` / `UX`）误匹配 `build`、`require`、`guide`、`linux` 等普通词的问题，同时保留 `"调整UI配色"` 等中英混排识别；未成功启动执行时精确退还本次预留次数。
- **并发防撞车与路径安全增强**：文件领地锁拦截路径穿越、盘符/UNC、目录联接与大小写别名绕过；跨进程锁变更自动失效重建共享基线；并发兄弟任务修改文件单独审计透出，不再互相误报。
- **长任务与日志长期运行不卡不胀**：任务状态持久化始终保护所有活跃在途任务不被历史截断挤掉；后台低频自动清理超 14 天或 120 组以外的旧日志与临时目录；每个子进程使用独立隔离临时目录退出自动清理。
- **超时、取消与 Windows 沙箱透明化**：统一 Agy 与 Codex 分层超时及 110s 同步转异步保护；取消写任务后先等旧进程退出并审计再释放文件锁（附 30s 兜底清理）；Windows 下按版本缓存沙箱探测结果，并在降级绕过沙箱时全链路透出风险提示给终审官。
- **全量 E2E 回归扩展至 282 项全绿**（模型侧工具继续严守 5 个 / `1,815` 字 Schema 零增长）。

## [1.5.0] - 2026-12-12

### 新增
- **配套三模型圆桌 Skill（`skills/generate-plan/`）**：随插件内置 `SKILL.md` 与 `templates.md`，支持以 Gemini 主控、GPT（`mode="research"` 只读源码证据包直喂 + `resume_session_id` 热续接 + `wait_tasks.py --any` 异步唤醒）内圈打磨、Claude（`mode="consult"` + `# 稀缺顾问关口简报`）外圈阶段裁决与终审拍板，每轮原文卡片直出且支持老板随时追改回流。
- **官方 `agy` CLI 通道与三体协同星盘（`server/pool/agy_cli.py`、`server/advisor_gate.py`、`ui/src/js/orbit_view.js`）**：
  - 合规接入本地 `agy.exe`（剥离 `SSH_*` 防误判、250ms 本地代理探活），支持策略直选 `Agy` 真实模型与读取 `agy usage --json` 5h/周余量。
  - 新增 2D-Canvas 3D 协同星盘（`THIRD_PARTY_NOTICES.md` 保留 `AFangTeam/TriBody-Agents` MIT 署名）、三体 SVG 圆形额度环、待拍板队列、仿菜单栏浮层（`M`）与 `⌘K` 指令面板。
- **稀缺顾问三关口护栏与 `auto_judge`**：支持按规范化项目路径隔离 5h 滚动 3 次配额（`<30%` 全局熔断）、`auto_judge` 零成本本地研判常规改码自动跳过，以及 `templates/ADVISOR_GATE_BRIEF.md` 极简简报模板。
- **工蜂实时进展按需抽屉（`ui/src/js/task_drawer.js` + `get_task_transcript`）**：运行条、监控列表与星盘详情「看进展」三处入口；关闭 0 请求，展开且 `running` 时每 1.5s 按字节偏移增量读取（UTF-8 边界保护 + 全槽位 `api_key` 跨页前瞻脱敏），支持多工蜂切换与对话流/原始日志双视图。
- **GPT 模型池自动路由与真实 OAuth 模型探测**：新增 `codex app-server model/list` 探测与刷新、跨账号归并的 **「GPT 模型池 · 自动路由有额度账号」（`auto::<canon>`）**，以及全部 8 档思考强度（含 `max`、`ultra`、`persistent`）。
- **局域网副屏 / iPad 只读监工与全屏视图**：`install.py --preview --lan --read-only-lan` 支持 `/orbit` 与 `/widget` 路由，非本机 loopback 仅放行只读看板与进展抽屉，写操作返回 `HTTP 403 READ_ONLY_LAN`。

### 变更与优化
- **蜂群提速与防卡慢升级**：
  - `pick_best_slot` 改为同一互斥锁内五维字典序择优与原子预占 `reserve_active`，仅对行首锚定的独立网关故障设 60s 轻量降权。
  - 分层总超时（`check=60s` / `low=420s` / `medium=660s` / `high=900s`），支持行首 `4/5` 不可逆断流安全早停、超时后保留 `session_id` 与领地审计，以及 `hang_guard_triggered` 标记。
  - `mode="research"` 改为按需联网、默认屏蔽无关外部 MCP 并支持只读 `resume_session_id`；`prompt_compiler.py` 强制隔离测试使用 `tempfile.TemporaryDirectory()`、禁止超纲整仓打包自测并设定单测最多 2 轮修补 `[BLOCKED_BY_TEST]` 止损熔断。
  - `task_runner.py` 新增非阻塞 `split_warnings` 拆单/定档软提醒；`rules/AGENTS.md` 与 `skills/gpt-prompt-architect/SKILL.md` 固化经济规模三档路由与共享契约前置拆单三步法。
  - `server/config.py` 与 `ui/src/js/live_bar.js` 将后端 `stale_process` 与前端 `ui_mtime` 解耦提醒；移除顶栏重复引擎按钮，统一保留策略页 `#codexEnabledChk` 单一开关；移除 `agents/iqc-auditor.md` 固定模型锁并补全 `iqc-auditor` 4 档位与 `tools:` 白名单。

## [1.4.0] - 2026-12-10

### 新增
- **六层模块化架构与全量真实进程 E2E 验收套件（`scripts/e2e_verify.py`）**：覆盖 MCP Stdio 握手、参数严格校验、账本增量传输、多协议 API 配额探测、异步 `wait_tasks.py --any` 等待、领地锁与前端产物一致性校验。
- **核心底层模块化**：新增 `server/config.py`（版本与元数据单一事实源）、`server/pool/billing.py`（支持 `/v1/usage`、Subscription、Credit Grants 等多协议兼容站探测）、`.gitattributes`（全仓统一 LF 行尾）与 `docs/PREVENTION.md` 防错清单。

### 变更
- **模型工具精简与严格校验**：模型侧 MCP 工具由 9 个精简死守为 5 个，全入口严格校验未知键名/枚举/类型并返回 `INVALID_ARGUMENT`（`isError: true`）。
- **异步选目录与账本增量传输**：文件夹选择器改为非阻塞异步拉起；控制台快照根据状态变更返回精简增量。

## [1.3.0] - 2026-12-09

首个公开发布版本。

### 新增
- 发布配套：`LICENSE`（MIT）、`CHANGELOG.md`、插件 Logo（`assets/logo.png`）、`suggestedPrompts` 起步提示词，以及 `author` / `homepage` / `repository` 清单字段。
- 支持直接从 GitHub 安装：`agy plugin install https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub`。
- 便携 ZIP 打包脚本 `scripts/package.py` 与跨平台一键安装脚本 `install.py`。

### 变更
- `mcp_config.json` 的启动命令改为通用的 `python`（`install.py` 安装时会自动绑定为本机 Python 的绝对路径）。
- 把 `codex_pool.py` 与 `console.html` 拆成多个可并行开发的模块（后端 `server/pool/` 下 6 个子模块，前端 `ui/src/` 下源码）。

### 修复
- 写码工蜂自动禁用无关的全局 MCP 服务；Windows 下增加防假死自动清场；同一批次共享 git 基线。
- 已完工工蜂的领地文件指纹同步到仍在运行的同批工蜂的锁基线，避免误报。

## 早期开发（未单独发布版本号） - 2026-12-07

### 新增
- 零 Token 本地等待脚本 `server/wait_tasks.py`；`dispatch_swarm_tasks` 默认改为异步派工。
- Linear 深色风格控制台、全局实时运行状态条、遥测，以及“直连优先、失败回退代理”的自适应网络策略。

### 修复
- Codex 执行提示词改为通过 UTF-8 stdin 传入，规避 Windows cmd 截断与 8191 字符上限。
- 自定义 API 自动补全 `/v1`；MCP stdio 改为非阻塞；等待时长上限设为 110 秒。
- 派工准入失败时恢复回退返回值。
