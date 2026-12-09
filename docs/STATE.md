# 项目状态与接口契约主账本 (swarm-company-hub)

> **读写权限铁律**：本文件是跨会话、跨模型交接的唯一事实基准。
> - **Gemini 总指挥（唯一写入者）**：维护架构、契约、领地与里程碑状态。
> - **施工工蜂 & IQC 巡检员（严格只读）**：严禁修改本文件。

## 1. 项目概况与当前里程碑
- **项目根目录**：`~/.gemini/config/plugins/swarm-company-hub`
- **业务目标**：将 Google Antigravity 打造为“老板—总指挥—并行施工蜂群—独立只读 IQC”的软件总包协作平台，支持多账号 Codex OAuth（含指纹浏览器 Copy Link）与官方/第三方 API 混合负载均衡、文件领地互斥锁与 `docs/STATE.md` 单一状态账本。
- **技术栈**：纯 Python 3.10+ 标准库 MCP/HTTP 服务端（零第三方依赖）+ 独立自包含 HTML/CSS/JS 前端控制台（SEP-1865 MCP Apps 协议）。
- **现行核心文件（M3 模块化架构，天然支持 6~10 路并行迭代）**：
  - 后端薄门面与核心池包：`server/codex_pool.py`（~250 行薄门面） + `server/pool/{__init__,models,proxy_net,codex_cli,oauth_flow,telemetry,task_runner}.py`（6 个职责隔离模块）
  - 后端支撑服务：`server/mcp_server.py`、`server/territory_lock.py`（高并发 `--no-optional-locks` + 账本保护防漏报）、`server/state_manager.py`、`server/prompt_compiler.py`、`server/wait_tasks.py`
  - 前端源码与拼装产物：`ui/src/styles/{tokens,layout}.css`、`ui/src/templates/shell.html`、`ui/src/js/{transport,live_bar,slots_view,strategy_view,ledger_monitor,main}.js` → 由 `ui/build.py` 自动拼装输出自包含 `ui/console.html`
  - 规则与代理：`rules/AGENTS.md`、`agents/iqc-auditor.md`、`agents/native-worker.md`、`skills/gpt-prompt-architect/SKILL.md`
- **构建与检查命令**：
  - 前端构建与 JS 语法校验：`python ui/build.py`（自动拼装 `ui/console.html` 并执行 `node --check`）
  - 后端 Python 语法检查：`python -B -m py_compile server/codex_pool.py server/mcp_server.py server/prompt_compiler.py server/state_manager.py server/territory_lock.py server/wait_tasks.py server/pool/*.py ui/build.py`
- **当前状态**：**M4 已验收交付（v1.3.1）**（顶部常驻项目文件夹选择器 + 系统原生文件夹弹窗 + 自动抓取 `docs/STATE.md` + 三层自动识别 IDE 当前打开工作区 + `sync_project_workspace` 双向同步 + 「让 Gemini 调度」/「扫描建档」动态项目联动 + 独立只读 Gemini IQC 复核通过）。后续前端改动完成后需运行 `python ui/build.py` 生成产物。

## 2. 已锁死的跨模块接口契约（工蜂严禁私改）

### 2.1 MCP App 前端 ↔ 后端 RPC 协议（严禁破坏）
- SEP-1865 握手：`ui/initialize` 的 `appCapabilities` 必须严格为 `{ "availableDisplayModes": ["inline"] }`（禁止出现 `aux_pane`/`global`），并响应宿主的 `ping` 请求。
- 严禁在前端包含任何假账号 `demoState` 回退数据。
- 既有 App 工具调用契约保持不变：`app_get_dashboard`、`app_refresh_all`、`app_update_settings`、`app_manage_slot`（含 `add/remove/set_default/login/login_link/cancel_login/logout/refresh/fetch_models/update_model`）、`app_fetch_api_models`、`app_save_api_slot`、`app_run_direct_task`、`app_manage_task_or_lock`、`app_manage_state_doc`。
- 发送消息给左侧 Gemini 统一使用 `ui/message`，`params.content` 必须为数组 `[{ "type": "text", "text": "..." }]`。

### 2.2 本次新增：实时遥测与自适应直连/代理回退契约（`server/codex_pool.py`）
1. **自适应网络路由（直连优先 → 自动回退代理）**：
   - 为 `custom_api` / `openai_api` 端点提供轻量探测与短期缓存（120s TTL）：优先尝试无代理直连（2.5s 超时，收到任意 HTTP 状态码即视为可达）；直连失败时自动回退至继承的代理（优先 `127.0.0.1:17890`，其次 `127.0.0.1:7890`）。
   - 同时应用于 `_slot_env(slot)`（为 `codex exec` 子进程决定是否清除或保留 `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`）和 `fetch_api_models()`。
2. **实时遥测数据结构（`get_dashboard_snapshot()`）**：
在 `CodexSwarmPool.get_dashboard_snapshot()` 返回字典中，保持所有既有顶层键不变，新增顶层键 `live_status`：
```json
{
  "live_status": {
    "server_time": 1796614000.12,
    "updated_at_str": "2026/12/07 11:25:00",
    "running_count": 1,
    "is_busy": true,
    "workers": [
      {
        "task_id": "task-xxxx",
        "title": "工蜂任务名",
        "mode": "work",
        "engine": "codex",
        "slot_id": "sidruneai",
        "slot_label": "sidruneai (cn.sidrune.ai)",
        "model": "gpt-6.2-sol",
        "reasoning_effort": "high",
        "elapsed_seconds": 12.4,
        "live_tail": "最新非空日志摘要（≤180字符）"
      }
    ]
  }
}
```
同时，在 `tasks[]` 每项序列化字典中**动态附加**（不改动 `SwarmTaskItem` dataclass 字段，避免破坏旧 `pool_state.json` 兼容）：
- `elapsed_seconds` (`float`)：运行中为 `round(max(0.0, now - t.started_at), 1)`，已结束为 `round(max(0.0, t.finished_at - t.started_at), 1)`（若 `started_at <= 0` 则为 `0.0`）。
- `live_tail` (`str`)：运行中且 `t.log_path` 存在时，安全读取日志尾部最多 4KB，提取最后 1~2 行非空可读文本（过滤 ANSI 转义符、折叠空白、截断 ≤180 字符）；非运行中为 `""`。

### 2.3 方案 1 视觉规范（Linear / Vercel 极简深空工业风）
- 色彩体系：根背景 `#09090B`、表面/卡片 `#111114`、次级子表面 `#0C0C0E`、极细 1px 边框 `#27272A`（悬浮 `#3F3F46`）、主文字 `#FAFAFA`、次级文字 `#A1A1AA`、弱文字 `#71717A`、唯一主强调电光蓝 `#3B82F6`（hover `#2563EB`）、健康绿 `#22C55E`、警示琥珀 `#F59E0B`、报错红 `#EF4444`。
- 核心视觉组件：
  1. 精炼顶部控制栏（标题 + 呼吸绿点连接状态 + 引擎切换 + 刷新 + 主启动按钮）+ 下划线式 3 标签页（`账号与接入`、`调度策略与直连`、`账本与监控`）。
  2. **全局实时状态栏（Live Status Bar）**：固定展示在标签栏上方/下方醒目位置；空闲时显示轻量单行健康摘要 + 策略速览；**当 `live_status.is_busy === true` 时自动展开高频实时运行条**（动态脉冲点 + 运行中工蜂数 + 每个正在跑的 GPT 工蜂标题、槽位、模型、思考强度、实时已耗时 `Xs`、实时日志尾行 `live_tail` + 一键跳转监控/终止按钮），并开启 **1.5 秒自动轮询**（空闲降频为 5 秒轻量轮询，保证不手动刷新也能实时看到 GPT 调用进度）。
  3. 槽位卡片（带圆角图标徽标、状态点、简洁下拉模型切换、Copy Link OAuth 链接块、单行高对比度配额条）。
  4. 策略页「Model Routing」卡片：左选模型（含 `<model>-<slotId>` 与 `Gemini 本身` 原生 IQC）+ 右选思考强度（`auto/low/medium/high/xhigh`）同一行并排，搭配精致滑块式开关（Toggle Switch）。
  5. 底部极简系统状态栏（参考方案 1 设计稿底部：`● System Healthy | v1.2.0 | Last Updated: HH:MM:SS`）。

### 2.4 M3 模块化拆分契约（严禁破坏既有接口与数据格式）
1. **后端 `server/pool/` 模块边界（全部相对导入或同目录导入，兼容 `sys.path.insert(0, server_dir)`）**：
   - `server/pool/models.py`：导出 `SLOT_ID_RE`, `DEFAULT_OPENAI_API_BASE`, `_mask_api_key`, `_normalize_api_base_url`, `_ensure_v1_path`, `_extract_host`, `_toml_escape`, `AccountSlot`, `SwarmTaskItem`。
   - `server/pool/proxy_net.py`：导出 `_PROXY_PROBE_CACHE`, `_proxy_fallback_candidates`, `_probe_proxy_route`, `_resolve_adaptive_proxy`, `ApiSlotMixin`（提供 `_slot_env`, `_write_slot_api_config`, `fetch_api_models`, `save_api_slot`, `update_slot_model`）。
   - `server/pool/codex_cli.py`：导出 `discover_codex_binary`, `_decode_jwt_email_and_plan`, `_format_reset_ts`, `_kill_process_tree`, `CodexCliMixin`（提供 `_query_app_server_quota`, `refresh_slot`, `refresh_all_slots`）。
   - `server/pool/oauth_flow.py`：导出 `OAuthFlowMixin`（提供 `cancel_slot_login`, `start_slot_login_link`, `trigger_slot_login`, `logout_slot`）。
   - `server/pool/telemetry.py`：导出 `_read_log_tail`, `TelemetryMixin`（提供 `_scan_slot_token_history`, `_extract_tokens_from_jsonl`, `get_dashboard_snapshot`）。
   - `server/pool/task_runner.py`：导出 `TaskRunnerMixin`（提供 `pick_best_slot`, `_resolve_reasoning_effort`, `manage_project_state_doc`, `_check_state_doc_gate`, `start_task`, `_run_codex_subprocess`, `dispatch_parallel_swarm`, `get_tasks_status`, `cancel_task`）。
   - `server/codex_pool.py`（薄门面）：组合 `class CodexSwarmPool(ApiSlotMixin, CodexCliMixin, OAuthFlowMixin, TelemetryMixin, TaskRunnerMixin)`，保留 `__init__`, `_load_state`, `_save_state`, `_ensure_builtin_slot`, `add_slot`, `remove_slot`, `set_default_slot`, `update_settings` 以及对外符号重导出（`discover_codex_binary`, `_resolve_adaptive_proxy`, `_read_log_tail`, `AccountSlot`, `SwarmTaskItem`, `CodexSwarmPool`）。
2. **前端 `ui/src/` 模块边界 + `ui/build.py` 构建拼装**：
   - `ui/src/styles/tokens.css` + `ui/src/styles/layout.css`：完整无损拆分方案 1 深空工业风全部 CSS。
   - `ui/src/templates/shell.html`：完整 HTML 文档骨架，包含 `/* {{INLINE_CSS}} */` 与 `/* {{INLINE_JS}} */` 占位符。
   - `ui/src/js/` 6 个模块按固定顺序拼装进入同一个 `(function () { ... })();` IIFE：`transport.js` → `live_bar.js` → `slots_view.js` → `strategy_view.js` → `ledger_monitor.js` → `main.js`（各模块不得额外包裹孤立 IIFE 以保证同作用域函数互调，严禁改变任何 DOM ID、RPC 方法名或 SEP-1865 协议细节）。
   - `ui/build.py`：零依赖 Python 脚本，读取 `ui/src/` 按顺序拼装生成 `ui/console.html` 并运行 `node --check` 验语法。

### 2.5 本次新增（M4）：项目文件夹选择、自动抓取账本与模型双向同步契约
1. **原生文件夹选择（`server/state_manager.py`）**：
   - 新增导出 `pick_workspace_directory(initial_dir: str = "", title: str = "选择目标项目文件夹") -> Dict[str, Any]`：
     - 使用模块级非阻塞互斥锁防止并发弹出多个系统窗口（占用时返回 `{"ok": False, "busy": True, "error": "..."}`）。
     - 在独立子进程运行 `tkinter.filedialog.askdirectory`（隐藏根窗口、`topmost=True`、Windows 下 `CREATE_NO_WINDOW`、超时 180s），并在 `tkinter` 不可用时按系统回退（Windows PowerShell `FolderBrowserDialog` / macOS `osascript` / Linux `zenity`/`kdialog`）。
     - 选中目录返回 `{"ok": True, "selected": True, "cancelled": False, "workspace_dir": "<resolved_abs_path>", "message": "..."}`；用户取消返回 `{"ok": True, "selected": False, "cancelled": True, "workspace_dir": "", "message": "已取消选择文件夹"}`。
   - `inspect_state_doc` 保持 100% 向后兼容，新增字段 `"project_name"`（有效目录为 `ws_path.name`，否则 `""`）。
2. **最近项目持久化与账本多动作（`server/codex_pool.py` + `server/pool/task_runner.py`）**：
   - `CodexSwarmPool.settings` 新增 `"recent_workspaces": []`（最多保留 10 条规范化去重绝对路径），`update_settings` 的 `allowed_keys` 加入 `"recent_workspaces"`。
   - `TaskRunnerMixin.manage_project_state_doc(action, workspace_dir="", state_doc_path="", overwrite=False)` 支持 5 种动作：
     - `"inspect"`：存在有效目录则规范化保存为 `active_workspace_dir` 并置顶写入 `recent_workspaces`（≤10 条），返回 `inspect_state_doc` 结果；目录不存在时不污染 `recent_workspaces`。
     - `"scan_init"`：先校验并持久化有效目录，再调用 `scan_and_init_state_doc`。
     - `"pick_folder"`：调用 `pick_workspace_directory(initial_dir=ws)`；若 `selected=True`，持久化 `active_workspace_dir` 与 `recent_workspaces` 后执行 `inspect_state_doc` 并附加 `selected=True, cancelled=False` 返回；取消或失败则不改动既有绑定。
     - `"clear"`：清空 `active_workspace_dir = ""` 并落盘，返回 `inspect_state_doc("", rel)` 附 `message`。
     - `"remove_recent"`：从 `recent_workspaces` 移除指定路径并落盘，返回 `{"ok": True, "recent_workspaces": [...], "message": "..."}`。
3. **MCP 工具双向同步（`server/mcp_server.py`）**：
   - 新增模型工具 `sync_project_workspace`：入参 `workspace_dir`（必填）、`action`（`inspect` | `scan_init`，默认 `inspect`）、`state_doc_path`（默认 `docs/STATE.md`）、`overwrite`（默认 `false`）。调用 `pool.manage_project_state_doc`，返回包含账本状态与活跃区摘要的中文文本及结构化快照。
   - 增强 `open_swarm_console`：支持可选 `workspace_dir`，非空时先执行 `manage_project_state_doc("inspect", workspace_dir=...)` 同步目标项目。
   - `app_manage_state_doc` 透传上述 5 种 `action`；`serverInfo.version` 升级为 `"1.3.1"`。
4. **三层自动识别 IDE 当前打开工作区契约（M4 Wave 2 新增）**：
   - **层 1（MCP 协议自动拉取 `roots/list`）**：`server/mcp_server.py` 的 `StdioMcpServer` 支持 server→client 双向 JSON-RPC（`_pending_client_reqs`）；`initialize` 探测客户端 `capabilities.roots`，收到 `notifications/initialized` 与 `notifications/roots/list_changed` 后异步发起 `roots/list`，将 `file://` URI 规范化为本地路径并调用 `pool.set_ide_workspaces(paths, auto_select=True)`。
   - **层 2（Gemini 主对话自动同步兜底 + 自动避开插件目录）**：
     - `server/codex_pool.py` 新增运行态属性 `self.ide_workspaces: List[str] = []` 与 `set_ide_workspaces(paths, auto_select=True)`：规范化去重有效目录；当 `auto_select=True` 且当前 `active_workspace_dir` 为空、不存在或停留在插件自身目录（`swarm-company-hub`）而 `ide_workspaces` 存在非插件业务目录时，自动优先切换为首个业务工作区并同步更新 `recent_workspaces`。
     - `server/pool/telemetry.py` 的 `get_dashboard_snapshot()` 新增顶层字段 `"ide_workspaces": list(self.ide_workspaces)`。
     - `server/mcp_server.py` 的 `open_swarm_console` 与 `sync_project_workspace` 新增可选数组参数 `ide_workspaces: List[str]`（`sync_project_workspace` 允许仅传 `ide_workspaces` 或 `workspace_dir` 之一）。
   - **层 3（顶部下拉框分组展示 + 自动实时同步）**：
     - 保留 `ui/src/templates/shell.html` 既有全部 DOM ID（99 个）零删改；在顶栏下方、`#liveStatusBar` 上方新增常驻 `#workspaceBar`，固定 DOM ID：`#globalWorkspaceBadge`、`#globalWorkspaceInput`、`#recentWorkspaceSelect`、`#pickWorkspaceBtn`、`#bindWorkspaceBtn`、`#clearWorkspaceBtn`、`#jumpToLedgerBtn`；Tab 3 同步新增 `#tabPickWorkspaceBtn`；底部版本号 `v1.3.1`。
     - `ui/src/js/transport.js`：`callServerTool(name, args, timeoutMs = 30000)` 支持可选 `timeoutMs`；`makeEmptyState` 补齐 `active_workspace_dir` / `recent_workspaces` / `ide_workspaces`；`appInfo.version` 为 `"1.3.1"`。
     - `ui/src/js/ledger_monitor.js`：提供同作用域函数 `getActiveWorkspacePath()`、`bindWorkspacePath(ws, opts)`、`pickWorkspaceFolder()`、`clearWorkspaceBinding()`；`#recentWorkspaceSelect` 按 `<optgroup label="当前打开的工作区">`（来自 `snap.ide_workspaces`）与 `<optgroup label="最近管理过的项目">`（来自 `cfg.recent_workspaces` 去重）两组展示；`#scanAndInitStateBtn` 无路径时先触发 `pickWorkspaceFolder()`；`#resumeByStateBtn` 未选项目时不误指插件路径。
     - `ui/src/js/main.js`：`renderDashboard` 在检测到 `active_workspace_dir` / `ide_workspaces` / `project_state` 状态变化时自动调用 `renderLedger(snap)`；`#letGeminiDispatchBtn` 准确联动当前所选项目或未选项目待命指令。

## 3. 并行工蜂文件领地划分表（M4 高并发波次 — 全部完工）
| 波次 | 工蜂代号 | 专属可写路径白名单 (`owned_paths`) | 任务摘要 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| Wave 1 | `m4-be-state` | `server/state_manager.py`, `server/codex_pool.py` | 原生文件夹弹窗 `pick_workspace_directory`、`project_name` 与 `recent_workspaces` 设置持久化 | 已完成 |
| Wave 1 | `m4-be-mcp` | `server/pool/task_runner.py`, `server/mcp_server.py` | 扩展 `manage_project_state_doc` 5 动作、新增 `sync_project_workspace`、增强 `open_swarm_console` 与 `1.3.1` 版本 | 已完成 |
| Wave 1 | `m4-fe-main` | `ui/src/js/main.js` | `#letGeminiDispatchBtn` 联动当前所选项目并支持未选项目待命指令 | 已完成 |
| Wave 2 | `m4w2-be-pool` | `server/codex_pool.py`, `server/pool/telemetry.py` | `ide_workspaces` 自动识别存储、避开插件目录优先切业务工作区及快照透出 | 已完成 |
| Wave 2 | `m4w2-be-mcp` | `server/mcp_server.py` | MCP 协议双向 `roots/list` + `notifications/roots/list_changed` 自动拉取与工具 `ide_workspaces` 参数 | 已完成 |
| Wave 2 | `m4w2-fe-shell` | `ui/src/templates/shell.html`, `ui/src/styles/layout.css` | 顶部常驻 `#workspaceBar` 与 Tab 3 选文件夹按钮及深空工业风样式、版本号 `v1.3.1` | 已完成 |
| Wave 2 | `m4w2-fe-ledger` | `ui/src/js/transport.js`, `ui/src/js/ledger_monitor.js`, `ui/src/js/main.js` | `callServerTool` 超时、分组下拉（当前打开工作区 + 最近项目）、三处联动与轮询自动同步 | 已完成 |
| 收口 | 总指挥直办 | `rules/AGENTS.md`, `skills/gpt-prompt-architect/SKILL.md`, `plugin.json`, `ui/console.html` | 完善规则与 SKILL 文档、版本号 `1.3.1`、吸收 IQC 精选建议加固边界、执行 `python ui/build.py` 与全量回归验收 | 已完成 |

## 4. 本阶段 IQC 逐条验收标准（已由 Gemini 原生只读 `iqc-auditor` 复核【通过】）
- [x] 全部工蜂均严格在各自 `owned_paths` 内施工，零越界、未篡改 `docs/STATE.md`。
- [x] `python -B -m py_compile` 覆盖全部后端 Python 文件与 `ui/build.py` 零报错。
- [x] `python ui/build.py` 成功生成 `ui/console.html` 且 `node --check` 零报错；109 个 DOM ID 全部唯一，86 处 `getElementById` 引用 100% 对齐无悬空。
- [x] 后端回归测试全通过：`manage_project_state_doc` 5 动作（含 `remove_recent` 空入参保护）、`inspect_state_doc` 路径越界拦截、`recent_workspaces` 去重截断、`set_ide_workspaces` 避开插件目录优先切业务工作区、`pick_workspace_directory` 防重入锁与 Tk 空元组兜底、以及 MCP 双向 `roots/list`（含空列表清空）。
- [x] 规则与技能检查：`rules/AGENTS.md`、`skills/gpt-prompt-architect/SKILL.md` 与 `plugin.json`（`1.3.1`）完整一致无冲突。

## 5. 当前里程碑交接摘要
- **[M4 已验收交付 · v1.3.1]**：
  - 彻底解决控制台无法选定目标项目目录、无法自动抓取对应 `docs/STATE.md` 及按钮写死旧路径问题。
  - **三层自动识别 IDE 工作区**：MCP 协议双向 `roots/list` + `notifications/roots/list_changed` 自动拉取、`open_swarm_console` / `sync_project_workspace` 支持 `ide_workspaces` 兜底（自动避开插件自身目录优先切业务项目）、控制台顶部常驻 `#workspaceBar` 分组下拉展示「当前打开的工作区」与「最近管理过的项目」。
  - **原生文件夹选择与三处联动**：新增跨平台独立子进程系统文件夹弹窗按钮（「选择文件夹」），选中即自动抓取目标项目 `docs/STATE.md` 并同步顶栏、Tab 2 直连与 Tab 3 账本预览；优化「让 Gemini 调度」「扫描代码库生成 / 完善 STATE.md」「仅凭账本续接任务」三按钮在有路径与无路径下的指令逻辑。
  - **规则与 SKILL 完善**：更新 `rules/AGENTS.md` 与 `skills/gpt-prompt-architect/SKILL.md`，固化项目路径定位、双向同步账本与并行派工防误停规范，版本号统一升级至 `1.3.1`。

<!-- ARCHIVE_START -->
## 6. 历史里程碑归档（不注入工蜂上下文）
- **[M3 已验收交付]**：将原 94KB 单体 `server/codex_pool.py` 无损拆分为 `server/pool/` 下 6 个职责清晰子模块（`models`/`proxy_net`/`codex_cli`/`oauth_flow`/`telemetry`/`task_runner`）+ 薄门面；将原 93KB `ui/console.html` 拆分为 `ui/src/`（2 CSS + 1 HTML + 6 JS）与零依赖 `ui/build.py`；同步完成 `task_runner.py` 禁用无关 MCP 覆写 + 完工防假死守卫与 `territory_lock.py` 高并发 `--no-optional-locks` / `DELETED_SENTINEL` / `git mv` / `audit_degraded` 安全加固，独立只读 Gemini IQC 复核通过。
- **[M2 已验收交付]**：新增零 Token 本地等待脚本 `server/wait_tasks.py`，`dispatch_swarm_tasks` 默认切换为 `wait=false` 异步秒回 `task_ids` 与 `wait_command`；修复 `server/territory_lock.py` 并发领地基线同步与 `codex exec resume` 参数顺序；在 `rules/AGENTS.md` 固化“默认按功能拆多模块支持 4~10 路高并发开发”与零空转等待铁律。
- **[M1 已验收交付]**：两路 GPT 工蜂并行完成 `server/codex_pool.py`（自适应直连优先/代理自动回退 + `live_status` 实时遥测）与 `ui/console.html`（方案 1 Linear 深空工业风重构 + 全局实时状态栏与 1.5s/5s 防打断自动轮询）；经 Gemini 原生只读 `iqc-auditor` 审查并修复死代理回退缺陷，全量通过。
- **[M0 基础安装与功能完善]**：完成插件 Windows Python 适配、SEP-1865 握手修复、假数据清除、OAuth Copy Link 不弹窗取链、官方/第三方 API 接入与 `/models` 拉取、动态思考强度、Gemini 原生终审路由、项目 `STATE.md` 扫描与硬护栏。
