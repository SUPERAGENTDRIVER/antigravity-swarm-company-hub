# 状态主账本 (swarm-company-hub v1.4.0)
> 总指挥唯一写；工蜂与IQC只读。当前状态：**v1.4.0 整体重构已验收交付**（独立只读 IQC 真实进程全链路 `100/100` 终审【通过】，【挡上线】清零）。
> 验证命令（强制独立临时 `SWARM_DATA_DIR`）：`python -B ui/build.py`、`python -B scripts/e2e_verify.py`。

## 1. L0 单一事实源与错误约定 (`server/config.py`)
- `PLUGIN_ROOT`, `PLUGIN_VERSION`(唯一读`plugin.json`，前端由`ui/build.py`替换`{{PLUGIN_VERSION}}`), `SERVER_BOOT_TS`, `BOOT_CODE_MTIME`。
- `resolve_data_dir()->Path`: `SWARM_DATA_DIR` -> `~/.gemini/antigravity/plugin_data/swarm-company-hub` -> `~/.gemini/swarm-company-data`。
- `get_server_runtime_meta()->dict`: 2s缓存查 `server/**/*.py` 与 `ui/console.html` 最大mtime，返 `{"version","boot_ts","boot_time_str","boot_code_mtime","latest_code_mtime","stale_process"}`。
- `make_error(code,msg,**extra)->{"ok":False,"error_code":code,"error":msg,...}`；`validate_known_keys` 与 `validate_enum` 对未知参数/非法类型/非法枚举一律返 `INVALID_ARGUMENT`（MCP层 `isError:True`）。

## 2. L1 账本、选夹与编译器 (`state_manager.py` & `prompt_compiler.py`)
- `pick_workspace_directory`: Win用 `1x1` 可见微透明顶置锚点(`-alpha 0.01,-topmost True`+`SetForegroundWindow`)及PS `TopMost Form` owner；异步非阻塞 `start_async_folder_pick` / `get_async_folder_pick_status(consume=True)`。
- `inspect_state_doc(ws,rel="docs/STATE.md",known_mtime_ns=0)`: 返 `mtime_ns:int,unchanged:bool`；命中缓存免读盘返空文本（轮询体积缩减 90%+）。
- `extract_relevant_state_sections`: 按`##/###`标题打分选完整相关章节禁盲切；`check_state_bloat(>8000)` 提醒瘦身；`compile_worker_prompt` 对已含 `# Role & Objective` 或 `<instructions>` 的工单禁二次套壳。

## 3. L2 领地锁与 L4 增量等待 (`territory_lock.py` & `wait_tasks.py`)
- `acquire_lock` 强制校验 `workspace_dir` 非空且真实存在；`audit_and_release` 从本工蜂 `changed_files` 剔除仅属活跃 `sibling_owned` 的文件。
- `wait_tasks.py`: 复用 `config.resolve_data_dir()`；在途集合含 `running|queued|pending_sync|native_delegated`；`--any` + `--seen` 任一新完成即退并生成 `next_wait_command`。

## 4. L3 适配池与 F3 余额 (`server/pool/*` & `codex_pool.py`)
- `AccountSlot` 含 `quota_protocol`, `balance_status`, `balance_remaining`, `balance_total`, `balance_unit`, `balance_low`, `balance_updated_at`, `balance_text`（100% 兼容迁移旧 `pool_state.json`）。
- `proxy_net.py`: `http_get_json_adaptive` 直连优先/代理回退；编辑更换 URL/Key 自动重置旧余额缓存。
- `billing.py`: `split_api_roots`(防`/v1/v1`)；`probe_slot_balance` 记忆协议按序探 ① `/api/usage/token` → ② `/v1/usage` → ③ `/v1/dashboard/billing/subscription`+`usage` → ④ `/v1/dashboard/billing/credit_grants`，断连 `status==0` 短路；`<10%`或`<=0`置 `balance_low=True`(不改选槽)；刷新及派单前 60s TTL 非阻塞顺带查。
- `telemetry.py`: 锁内仅拷内存，锁外做文件 I/O，对 `live_tail` 与 `last_error` 全量 API Key 脱敏。
- `codex_pool.py` & `task_runner.py`: 插件目录一视同仁；`set_ide_workspaces` 仅未绑时自动绑(优先 `recent_workspaces∩ide_workspaces` 首项)，已绑新开入 `newly_opened_workspaces`；`update_settings` 全字段严格值类型与范围校验；`start_task` 严格枚举校验封堵绕锁漏洞。

## 5. L4 MCP 5 工具与 L5 控制台 (`mcp_server.py` & `ui/src/*`)
- 5 模型工具（Schema 共 1,672 字，全入口严格未知参数与类型校验）：`open_swarm_console`, `dispatch_swarm_tasks`, `codex_review_changes`, `manage_territory_lock`(`acquire|verify_release`), `get_swarm_task_status`；9 App 工具同样白名单校验。
- `shell.html` 共 116 个唯一 DOM ID；支持 `pick_folder_async` 轮询(取消提示`"已取消"`)、绑定 `missing|template` 自动 `scan_init` 并通知 Gemini 补全(F1.6)、`known_state_mtime_ns` 自动刷账本(F1.7)、新开工作区蓝条(F2.3)、余额卡片与低额标红(F3)、双开关即时同步且保存策略禁带 `codex_enabled`(F4)、三按钮前置选夹/绑定(F5)及进程过期黄条。

<!-- ARCHIVE_START -->
## 6. 历史里程碑归档（不注入工蜂上下文）
- **[v1.4.0 整体重构 · 2026-12-10]**：完成四阶段全面体检、六层架构重构、模型工具 9→5 精简、F1~F7 全规格闭环、引擎提速 1~7、`scripts/e2e_verify.py` 100 项真实进程 E2E 验收套件与通用 `rules/AGENTS.md` + `agents/iqc-auditor.md` 固化；经 1 轮返工清零首轮 IQC 5 项边界挡上线问题，二轮真机进程 IQC 复审【通过】（本地回滚点：`backup-pre-v1.4-refactor`）。
- **[M0~M4 v1.0~v1.3.1]**：多号池、OAuth Copy Link、自适应代理、模块拆分、顶栏 `#workspaceBar` 初版。
