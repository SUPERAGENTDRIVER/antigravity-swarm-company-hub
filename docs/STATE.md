# 状态主账本 (swarm-company-hub v1.5.0)
> 总指挥唯一写；工蜂与IQC只读。当前状态：**v1.5.0 三体融合 + 工蜂实时进展按需抽屉 + 防工蜂卡慢与规范拆单升级 + 配套 `generate-plan` Skill 入库已就绪**（独立只读 IQC 真机终审【通过】、0 挡上线，全量真实进程 E2E `238/238` 通过）。
> 验证命令（强制独立临时 `SWARM_DATA_DIR`）：`python -B ui/build.py`、`python -B scripts/e2e_verify.py`。
> 合规红线：严禁伪造额度、严禁读未公开端口/Keyring、严禁更改用户既有默认策略、模型工具上限死守 5 个、保留 `AFangTeam/TriBody-Agents` MIT 署名。

## 1. L0 单一事实源与错误约定 (`server/config.py`)
- `PLUGIN_ROOT`, `PLUGIN_VERSION`(唯一读`plugin.json`=`1.5.0`,前端由`ui/build.py`替换`{{PLUGIN_VERSION}}`), `SERVER_BOOT_TS`, `BOOT_CODE_MTIME`（`_latest_code_mtime()` 仅扫描 `server/**/*.py`，与前端产物解耦）。
- `get_server_runtime_meta(force_refresh=False)`：返回 `stale_process` / `stale_backend`（仅后端 `.py` 更新时为 `True`）及独立 `ui_mtime`（读取 `ui/console.html` 修改时间，不存在返 `0.0`）。
- `resolve_data_dir()->Path`: `SWARM_DATA_DIR` -> `~/.gemini/antigravity/plugin_data/swarm-company-hub` -> `~/.gemini/swarm-company-data`。
- `make_error(code,msg,**extra)->{"ok":False,"error_code":code,"error":msg,...}`；全入口严格未知键名/类型/枚举校验返 `INVALID_ARGUMENT`（MCP层 `isError:True`）。

## 2. L1 官方 `agy` CLI 通道 (`server/pool/agy_cli.py`)
- `discover_agy_binary()->Optional[str]`：支持 `SWARM_AGY_BIN`，Windows 仅探测 `agy.exe`（跳过 `.cmd`/`.bat`/`.ps1`）并加载相邻 `agy-proxy` 有效代理；`_build_agy_env()` 剔除 `SSH_*` 防误判并设 `PYTHONUTF8=1`。
- `AgyCliMixin`（内存 TTL 缓存，零后台线程）：`fetch_agy_models(force=False)`（TTL 300s）、`fetch_agy_usage(force=False)`（TTL 60s，归一化 `1970-01-01T00:00:00Z`）、`get_agy_status(force=False)`、`build_agy_exec_command(...)`（超 12000 字写 `.prompt.md`，`check`/`review`/`research` 用 `--mode plan`，`work`/`resume` 用 `--mode accept-edits`，支持 `--resume <id>`）。

## 3. L2 顾问三关口、待拍板与星盘投影 (`server/advisor_gate.py`)
- `ALLOWED_GATES = ("auto_judge", "visual_or_tone", "major_plan_fork", "rework_arbitration")`；`assess_advisor_gate(user_goal, verified_facts, option_a, option_b)->Dict` 零 Token 本地研判是否命中高杠杆关口，常规任务返回 `needed=False`（0 扣配额跳过），命中时自动归类到具体关口。
- `AdvisorGateStore(state_file: Path)`（持久化至 `data_dir / "tribody_state.json"`，线程安全原子写）：
  - `get_gate_budget(advisor_pct: Optional[float]=None, now_ts: Optional[float]=None, project: str="")->Dict`：5h(18000s)滚动窗口按规范化 `_path(project)` 独立统计单项目关口余量（空 `project` 归入未绑定桶，兼容旧 `overflow_ts`，跨项目互不连坐）；`advisor_pct is None`→limit=2，`<30%`→limit=0(`circuit_breaker` 全局熔断)，否则 limit=3(`normal`)；返回 `{"limit","used","remaining","window_hours":5.0,"mode","recent"}`。
  - `reserve_gate(event_id, gate, reason="", override=False, advisor_pct=None, project="")->Dict`：幂等去重；未知 gate 返 `INVALID_ARGUMENT`；按 `_path(project)` 核算 5h 3 次，耗尽且 `not override` 拒放（`<30%` 返 `ADVISOR_CIRCUIT_BREAKER`，否则 `GATE_BUDGET_EXHAUSTED`）；`override=True` 强制放行。
  - `evaluate_routing(gemini_pct, executor_pct, claude_pct, must_consult_projects=None, project="")->Dict`：向 `get_gate_budget(claude_pct, project=project)` 透传当前项目，返回 `{"tier","summary","must_consult","gate_budget"}`。
  - `create_decision(question, options, recommended="", task_id="")` / `resolve_decision(decision_id, chosen)` / `dismiss_decision(decision_id)` / `list_decisions(include_resolved=False)`。
  - `compile_advisor_brief(gate, user_goal, verified_facts, option_a, option_b)->str`：套用 `templates/ADVISOR_GATE_BRIEF.md` 生成 ≤500 字回复约束的极简无工具简报。
  - `build_tribody_snapshot(agy_status, slots, tasks, locks, settings)->Dict`：输出 `{"quotas":{"hub","executor","advisor"},"routing","gates","decisions","orbit":{"nodes","links","events"}}`（三环与 3D 星盘 100% 源自真实状态）。

## 4. L3 蜂群池融合与执行 (`codex_pool.py` / `task_runner.py` / `telemetry.py`)
- `CodexSwarmPool` 混入 `AgyCliMixin`，挂载 `self.tribody = AdvisorGateStore(self.data_dir / "tribody_state.json")`。
- `settings` 增量键（绝不改任何既有键默认值）：`advisor_slot_id: ""`, `advisor_model: ""`, `auto_advisor_enabled: True`, `must_consult_projects: []`（全纳入 `update_settings` 白名单与类型校验）；`work_reasoning_effort` / `review_reasoning_effort` 统一引用 `models.py` 单一事实源 `ALLOWED_REASONING_EFFORTS = ("auto", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")`。
- `task_runner.py` & `models.py`：
  - `SwarmTaskItem` 增量支持 `hang_guard_triggered: bool = False`（`-o` 输出非空且静默 18s 触发残留句柄清理时标记）。
  - `pick_best_slot(..., reserve_active: bool = False)`：同一 `self._mutex` 内先按 `_slot_has_usable_quota(s, reserve)` 过滤有额度槽（无则回退已登录），再按 `(is_temporarily_degraded(s), bool(s.balance_low), s.active_tasks, -_slot_quota_score(s), -int(s.is_default))` 优先健康空闲槽，`reserve_active=True` 原子预占 `active_tasks += 1`（`start_task` `try/finally` 回滚）；仅行首锚定匹配 `err_file` 尾部独立 `ERROR:` 行或 `error_text` 网关故障（忽略正文 `cancelled` 及 diff）设 60s 降权。
  - 分层超时 + 断流早停 + 超时审计：`check=60s / low=420s / medium=660s / high=900s`（保留 `_codex_timeout_sec`）；增量读 `err_file`，仅行首匹配 `^ERROR:\s*(?:Reconnecting\.\.\.\s*[45]/5\b|.*stream disconnected before completion)` 早停（`1/5`~`3/5` 与 diff 行不早停，无静态无输出强杀）；超时/早停杀净进程树后解析 `session_id` 并 `audit_and_release`；`mode="research"` 按需联网、屏蔽无关外部 MCP、支持 `resume_session_id` 只读续接（`-c sandbox_mode="read-only"` + `-o`）；子进程设 `PYTHONUTF8=1`。
  - `mode="consult"` & Agy 执行：`mode="consult"` 置于 Agy/Codex 分支前（零领地锁、按项目计关口、`auto_judge` 零成本自判、命中 `must_consult_projects` 自动 `override=True`）；`agy` 槽位走 `_start_agy_task` + `_run_agy_subprocess`。
  - 非阻塞拆单与定档软提醒（`_collect_split_warnings`）+ 防死循环硬护栏：`mode="work"` 命中 `len(owned_paths)>4`、目录级 `owned_paths` 或 `4+` 文件配 `low`/`medium` 时正常放行并在单任务顶层及批量 `admissions`/顶层附带 `split_warnings`（不改 Schema、不混用 `override`、零项目路径硬编码）；`prompt_compiler.py` 硬护栏禁止工蜂超纲复刻整仓/打包校验并规定单测失败最多修补 2 轮即以 `[BLOCKED_BY_TEST]` 停工交主控裁决。
- `telemetry.py`：
  - `get_dashboard_snapshot` 返回 `agy_status` 与 `tribody`，追加 `agy::<id>` 与 **「GPT 模型池 · 自动路由有额度账号」**（`auto::<canon>`）分组；OAuth 槽位改用 `codex app-server model/list` + 本地缓存真实探测模型并支持 `fetch_models` / `cli-default`。
  - `get_task_transcript(task_id: str, offset: int = 0, max_bytes: int = 65536) -> Dict`：按字节 `offset` 增量读取 `task_logs/<task_id>.log`（及 `.out.md` / `agy` `.stdout.json`），对全部槽位 `api_key` 脱敏，解析为结构化事件列表（`prompt`/`message`/`exec`/`patch`/`error`/`final`）并附 `raw_chunk`、`next_offset`、`file_size`、`truncated`、`status`、`elapsed_seconds`、`final_text` 与 `task` 元信息（不存在返 `NOT_FOUND`）。

## 5. L4 MCP 网关、副屏 HTTP 与 CLI (`mcp_server.py` / `install.py`)
- **模型侧 MCP 工具死守 5 个（Schema 1,815 字，`dispatch_swarm_tasks` 支持 `mode="consult"` + `gate` + `override`）**；App 工具 10 个（`app_manage_task_or_lock` 支持只读 `action="get_task_transcript"` + `offset` + `max_bytes`，轻量直返不含全量快照），总计 15 工具不变；全入口拒绝非 dict `arguments` 返 `INVALID_ARGUMENT`。
- `run_standalone_http(dispatcher, port, open_browser=True, lan=False, read_only_lan=False)`（端口越界 `not 1..65535` 非 0 退出）：默认绑 `"127.0.0.1"`，`lan=True` 绑 `"0.0.0.0"`；`read_only_lan=True` 非 loopback 时仅放行 `app_get_dashboard` 与 `app_manage_task_or_lock(action="get_task_transcript")`，其余写请求返 `HTTP 403 READ_ONLY_LAN`；GET 路由含 `/`、`/orbit`、`/widget`、`/manifest.webmanifest`、`/api/lan-info`；`install.py --preview` 透传 `--lan` 与 `--read-only-lan`。

## 6. L5 控制台 UI 升级与构建产物归属 (`ui/src/*` & `ui/build.py`)
- **本项目打包构建产物归属**：`ui/console.html`（`208,320` 字节，唯一静态 DOM ID 共 `185` 个）为派生打包产物，归主控在 L2 合波后统一运行 `python -B ui/build.py` 生成，工蜂 `owned_paths` 只领 `ui/src/**` 源码。
- 新增 `ui/src/js/task_drawer.js`（进展抽屉 `#taskTranscriptDrawer`）：`#liveWorkers`、`#tasksFeedContainer`、`#orbitDetailCard` 三处「看进展」入口；多工蜂切换胶囊、对话流/原始日志双视图、自动滚动、`prompt`/`exec`/`patch` 默认折叠保态、`message`/`error`/`final` 气泡；关闭 0 请求，仅打开且 `running` 每 `1500ms` 按 `next_offset` 增量拉取；适配双主题与只读态（禁用 `#transcriptCancelBtn`）。
- 新增 `ui/src/js/orbit_view.js`（MIT 署名，2D Canvas 3D 星盘，`document.hidden` 自动休眠，点击星球/卫星控制 `#orbitDetailCard` 与抽屉联动）。
- `live_bar.js` 更新提示解耦：`stale_process===true` 亮琥珀色后端重载提醒；仅 `ui_mtime > initialUiMtime + 0.5` 亮蓝色“刷新界面即可、无需重载后端”提示。
- 策略与状态控件（`#autoAdvisorChk`、`#advisorAutoStatus`、`#mustConsultProjectsInput`、`#advisorModelSelect`、`#refreshStrategyModelsBtn`、唯一 `#codexEnabledChk`、OAuth 模型探测、`#reviewModelSelect` 真实 Agy 模型 + 4 档 `iqc-auditor`）；`transport.js` 同步主题、识别 `/orbit` 与 `/widget` 并只读放行 `get_task_transcript`。

<!-- ARCHIVE_START -->
## 7. 历史里程碑归档（不注入工蜂上下文）
- **[工蜂实时进展按需抽屉 + 4 项防卡慢与规范拆单升级 · 2026-12-12]**：合并完成并经独立只读 IQC 真机终审【通过】（`scripts/e2e_verify.py` `238/238` 全绿，死守 5 模型工具 / `1,815` 字 Schema + 10 App 工具 = 15 工具不变）：① 后端 `telemetry.py` + `mcp_server.py` 在 `app_manage_task_or_lock` 新增只读 `action="get_task_transcript"`（字节 `offset` 增量读取、UTF-8 边界保护、全槽位 `api_key` 跨页前瞻脱敏、6 类结构化事件 `prompt`/`message`/`exec`/`patch`/`error`/`final` 与 Agy `.stdout.json` 提取、轻量直返无快照、`--read-only-lan` 精准放行并 403 拦截写动作）；② 前端 `task_drawer.js` + `shell.html` + `layout.css` + 三处「看进展」入口（`#liveWorkers`/`#tasksFeedContainer`/`#orbitDetailCard`），抽屉关闭 0 请求、仅打开且 `running` 1.5s 增量轮询、`appendChild` 折叠保态、双视图、双主题与只读禁用终止按钮；③ 落地 4 项防卡慢升级（`prompt_compiler.py` 禁超纲重型打包自测 + 单测最多 2 轮修补 `[BLOCKED_BY_TEST]` 熔断、`task_runner.py` 非阻塞 `split_warnings`、`config.py` + `live_bar.js` 前后端 `stale_process` 与 `ui_mtime` 解耦、`AGENTS.md` + `SKILL.md` 固化「共享契约前置拆单三步法」与客观 `complexity` 定档表，登记 `ui/console.html` 归主控合波构建）。
- **[蜂群提速与质量保障全局升级 + 精准收紧 · 2026-12-12]**：完成三大任务与 3 项收紧修复并经两轮独立只读 IQC【通过】（`scripts/e2e_verify.py` `220/220` 全绿，模型工具死守 5 个 / `1,815` 字 Schema）：① `advisor_gate.py` 按规范化 `_path(project)` 隔离 5h 3 次顾问关口（空桶受限流、兼容 `overflow_ts`、保留 `<30%` 熔断）；② `/generate-plan` 与 `task_runner.py` 改为按需联网、默认屏蔽无关外部 MCP、打通 `research` 只读 `resume_session_id`（`sandbox_mode="read-only"` + `-o`）、Phase 0 源码证据包直喂与异步 `wait_tasks.py --any`；③ `task_runner.py` / `models.py` / `prompt_compiler.py` / `AGENTS.md` / `gpt-prompt-architect` / `iqc-auditor.md` 落地 `auto` 五维字典序选槽与同锁原子预占、`60s` 轻量网关降权（行首锚定 `ERROR:` 正则防正文 `cancelled`/源码 diff 误判）、`4/5` 不可逆断流安全早停、温和分层超时（`60/420/660/900s`）、超时杀净后保留 `session_id` 与领地审计、`hang_guard_triggered`、`PYTHONUTF8=1`、`tempfile.TemporaryDirectory()` 清理护栏、经济拆单与 L0~L3 门禁。
- **[v1.5.0 轻量化三体融合升级 · 2026-12-10]**：合规接入 Google 官方 `agy` CLI 通道（支持策略直选 Agy Claude 5.5 / Gemini 4 额度、真读 `agy usage --json` 5h/周余量、自动清 `SSH_*` 防误判）、稀缺顾问 5h 三关口与极简简报护栏、待拍板队列、任务 4 阶段电量条、轻量 2D-Canvas 3D 协同星盘（MIT 署名 `AFangTeam/TriBody-Agents`）、三体 SVG 圆形额度环、SEP-1865 宿主深浅主题同步、仿菜单栏浮层（`M`）、`⌘K` 指令面板及 `--lan --read-only-lan` 副屏/iPad 只读监工；严守 5 模型工具 / 1,672 字 Schema 零增长，经 1 轮精准返工清零首轮 IQC 6 项代码【挡上线】+ 6 项【建议】，全量真实进程 E2E `147/147` 全绿通过（本地回滚点：`backup-v1.4.0`）。
- **[v1.4.0 整体重构 · 2026-12-10]**：完成四阶段全面体检、六层架构重构、模型工具 9→5 精简、F1~F7 全规格闭环、引擎提速 1~7、`scripts/e2e_verify.py` 100 项真实进程 E2E 验收套件与通用 `rules/AGENTS.md` + `agents/iqc-auditor.md` 固化；经二轮真机进程 IQC 复审【通过】（本地回滚点：`backup-v1.4.0`）。
- **[M0~M4 v1.0~v1.3.1]**：多号池、OAuth Copy Link、自适应代理、模块拆分、顶栏 `#workspaceBar` 初版。
