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
- **当前状态**：**M3 已验收交付**（高并发模块化拆分 + 独立 IQC 终审通过 + `territory_lock.py` 高并发与防漏报安全加固）。后续功能迭代请直接修改 `server/pool/*` 或 `ui/src/*`（修改前端后运行 `python ui/build.py` 生成产物）。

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

## 3. 并行工蜂文件领地划分表（M3 高并发波次 — 全部完工）
| 波次 | 工蜂代号 | 专属可写路径白名单 (`owned_paths`) | 任务摘要 | 状态 |
| :--- | :--- | :--- | :--- | :--- |
| Wave 1 | `be-models` | `server/pool/__init__.py`, `server/pool/models.py` | 拆出数据结构、脱敏与 URL 辅助工具 | 已完成 |
| Wave 1 | `be-cli` | `server/pool/codex_cli.py` | 拆出 Codex 二进制探测、JWT、`CodexCliMixin` | 已完成 |
| Wave 1 | `be-telemetry` | `server/pool/telemetry.py` | 拆出 JSONL Token 扫描、日志尾行与 `TelemetryMixin` | 已完成 |
| Wave 1 | `fe-shell-build` | `ui/src/templates/shell.html`, `ui/build.py` | 拆出 HTML 模板骨架并编写零依赖拼装脚本 | 已完成 |
| Wave 2 | `be-proxy` | `server/pool/proxy_net.py` | 拆出自适应直连/代理回退与 `ApiSlotMixin` | 已完成 |
| Wave 2 | `be-oauth` | `server/pool/oauth_flow.py` | 拆出 Copy Link OAuth 监听与 `OAuthFlowMixin` | 已完成 |
| Wave 2 | `be-runner` | `server/pool/task_runner.py` | 拆出选槽、动态分档、执行与 `TaskRunnerMixin` | 已完成 |
| Wave 2 | `fe-styles` | `ui/src/styles/tokens.css`, `ui/src/styles/layout.css` | 拆出方案 1 全部 CSS 样式 | 已完成 |
| Wave 2 | `fe-js-1..6` | `ui/src/js/{transport,live_bar,slots_view,strategy_view,ledger_monitor,main}.js` | 拆出全部 6 个前端 JS 功能模块 | 已完成 |
| 收口 | `be-facade` + 安全加固 | `server/codex_pool.py`, `server/territory_lock.py` | 瘦身薄门面 100% 兼容 + 修复高并发锁竞争与 2 项 IQC 越界漏报漏洞 | 已完成 |

## 4. 本阶段 IQC 逐条验收标准（已由 Gemini 原生只读 `iqc-auditor` 复核【通过】）
- [x] 所有子模块均严格位于各自 `owned_paths`，零越界、未篡改 `docs/STATE.md`。
- [x] `python -B -m py_compile` 覆盖 `server/codex_pool.py`、`server/pool/*.py` 及 `ui/build.py` 全部零报错。
- [x] `python ui/build.py` 成功生成 `ui/console.html`（93,517 bytes），103 个 DOM ID / 33 个 JS 函数 / 26 个事件监听与原版 100% 一致，`node --check` 零报错。
- [x] 端到端回归测试：`CodexSwarmPool` 全部核心方法（`get_dashboard_snapshot` 含 `live_status`、`_resolve_adaptive_proxy`、`start_task(mode="review")` 走 `antigravity_native_iqc`、`dispatch_parallel_swarm` 默认异步返回 `wait_command`）100% 通过且零明文 `api_key` 泄露；`TerritoryLockManager` 10 并发与删除账本/`git mv`/非 ASCII 路径/降级审计 4 项安全边界测试全通过。

## 5. 当前里程碑交接摘要
- **[M3 已验收交付]**：
  - 将原 94KB 单体 `server/codex_pool.py` 无损拆分为 `server/pool/` 下 6 个职责清晰的独立子模块（`models` / `proxy_net` / `codex_cli` / `oauth_flow` / `telemetry` / `task_runner`），原文件瘦身为 ~250 行薄门面保持 100% 向后兼容。
  - 将原 93KB 单体 `ui/console.html` 无损拆分为 `ui/src/` 下 2 CSS + 1 HTML 模板 + 6 JS 模块，并新增零依赖 `ui/build.py` 自动拼装并执行 `node --check` 校验。
  - 在 10 路高并发实战与独立只读 IQC 终审中同步加固并发执行引擎与领地锁：
    - `server/pool/task_runner.py`：非 `research` 工蜂自动读取 `$CODEX_HOME/config.toml` 并对已定义 MCP 注入 `-c mcp_servers.<name>.enabled=false`，避免拉起无关 MCP 僵尸孙进程；Windows 下 `Popen` 启用 `CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`，并引入 `_wait_subprocess_with_hang_guard` 小步轮询（`-o` 交付报告落盘非空且日志连续 18s 无新增即 `_kill_process_tree` 清场返回，彻底消灭完工假死）；`dispatch_parallel_swarm` 整批只拍一次基线共享给全批工蜂。
    - `server/territory_lock.py`：引入 `git --no-optional-locks -c core.quotePath=false` 消灭高并发 `.git/index.lock` 竞争与非 ASCII 路径漏报；只要 `.git` 存在严禁静默降级 `os.walk` 或回退空基线 `{}`；新增 `DELETED_SENTINEL` 与 `git mv` 双路径审计防止删除账本/移走领地外文件漏报；Git 故障降级时显式返回 `audit_degraded` 拦截静默放行。

<!-- ARCHIVE_START -->
## 6. 历史里程碑归档（不注入工蜂上下文）
- **[M2 已验收交付]**：新增零 Token 本地等待脚本 `server/wait_tasks.py`，`dispatch_swarm_tasks` 默认切换为 `wait=false` 异步秒回 `task_ids` 与 `wait_command`；修复 `server/territory_lock.py` 并发领地基线同步与 `codex exec resume` 参数顺序；在 `rules/AGENTS.md` 固化“默认按功能拆多模块支持 4~10 路高并发开发”与零空转等待铁律。
- **[M1 已验收交付]**：两路 GPT 工蜂并行完成 `server/codex_pool.py`（自适应直连优先/代理自动回退 + `live_status` 实时遥测）与 `ui/console.html`（方案 1 Linear 深空工业风重构 + 全局实时状态栏与 1.5s/5s 防打断自动轮询）；经 Gemini 原生只读 `iqc-auditor` 审查并修复死代理回退缺陷，全量通过。
- **[M0 基础安装与功能完善]**：完成插件 Windows Python 适配、SEP-1865 握手修复、假数据清除、OAuth Copy Link 不弹窗取链、官方/第三方 API 接入与 `/models` 拉取、动态思考强度、Gemini 原生终审路由、项目 `STATE.md` 扫描与硬护栏。
