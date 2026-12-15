# 项目防错清单 (docs/PREVENTION.md)

> 每次派单前、IQC 审查时、里程碑交付前逐条核对；新增踩坑追加至表尾，已修复项标注日期。

## 一、运行与交付
1. **[已修复 2026-12-10]** 后端代码更新后常驻 MCP 进程未重载导致新按钮打旧后端 → 快照已注入 `server_meta.stale_process`，过期时控制台顶部亮琥珀黄条提醒重载插件，交付必报重载提示。
2. **[已修复 2026-12-10]** 未知参数 / 未知 `action` / 未知 `mode` / 非对象或错误值类型静默回落（甚至绕过账本门禁与领地锁） → 全 14 个工具与 `update_settings` / `start_task` 已接入严格键名、枚举与值类型校验，100% 返回 `INVALID_ARGUMENT`（`isError: true`）。
3. **[已修复 2026-12-10]** 原生文件夹弹窗被主窗口遮挡 → Windows 下已改用 `1x1` 可见微透明顶置锚点窗口 + `SetForegroundWindow` 及 PowerShell `TopMost Form` owner，并列入老板真机确认清单。
4. **[已修复 2026-12-10]** 选文件夹同步阻塞 `tools/call` 最长 180 秒 → 已改为 `pick_folder_async` 非阻塞拉起 + 复用面板轮询消费结果。
5. **[已修复 2026-12-10]** 修改 `ui/src` 后漏跑 `ui/build.py` → `scripts/e2e_verify.py` T6 已强制断言 `mtime(ui/console.html) >= max(mtime(ui/src/**))` 且字节级一致。

## 二、验证与 IQC
6. **[已修复 2026-12-10]** 只做静态检查或 mock 单测未跑真实进程（且 Windows 下自定义子代理 `commandExecutionPolicy: sandbox` 无终端命令工具） → 已新增 `scripts/e2e_verify.py`（100 项真实 `stdio` 子进程 + 本地 HTTP 桩断言），并将 `agents/iqc-auditor.md` 更新为 `commandExecutionPolicy: auto` 配合只读红线。
7. **[已修复 2026-12-10]** 缺少用户视角验收表 → 已建立 F1~F7 “操作 → 期望现象”逐条验收表与《老板真机确认清单》。

## 三、派单与契约
8. **[已修复 2026-12-10]** 账本或工单写了未核实的数字/手算差值（如“移除 12 个”实为 13 个）导致工蜂停工 → 写入 `STATE.md` 或工单的签名、DOM ID 一律当场用命令取值，只列目标清单不手算差值数量。
9. **[已修复 2026-12-10]** 同波次并行任务跨层依赖未落盘接口（如前端工蜂主动读后端 `mcp_server.py` 校验新接口）导致停工 → 严格按“底座 → 后端服务 → MCP 网关 → 前端调用 → E2E”分波派发。
10. **[已修复 2026-12-10]** 受保护文件（`STATE.md` / `PREVENTION.md` / `AGENTS.md`）派给工蜂被锁拒绝 → 派单前过滤，一律由总指挥亲自修改。
11. **[已修复 2026-12-10]** 并行工蜂上报的 `changed_files` 混入兄弟工蜂文件 → `territory_lock.py` 审计已剔除仅属活跃 `sibling_owned` 的改动。
12. **[已修复 2026-12-10]** 账本活跃区过长被盲切头尾腰斩契约，且结构化工单（含单 `<instructions>` 工单）被二次套壳 → `prompt_compiler.py` 已改为按任务相关性选完整章节 + `>8000` 字瘦身提醒 + 已含 `# Role & Objective` 或 `<instructions>` 免套壳。

## 四、一致性与安全
13. **[已修复 2026-12-12]** Codex 引擎开关顶栏（`#quickToggleEngineBtn`）与策略页（`#codexEnabledChk`）双入口冲突 → 已彻底移除顶栏 `#quickToggleEngineBtn`，仅保留策略页「启用外部 Codex / API 蜂群」（`#codexEnabledChk`）单一入口；每次快照渲染在非保存态自动同步其勾选状态，失败/离线精确回滚并遵守局域网只读态，策略页「保存全部策略」仍不包含 `codex_enabled`，并已补入 `e2e_verify.py` 回归断言（`T6 F4 single codex switch only`）。
14. **[已修复 2026-12-10]** 版本号散落多处不一致 → 后端 `config.py` 与前端 `ui/build.py`（替换 `{{PLUGIN_VERSION}}`）均以 `plugin.json` 为唯一来源（临时目录测试 `build.py` 需同步拷入 `plugin.json`）。
15. **[已修复 2026-12-10]** 行尾 CRLF/LF 混用 → 已新增 `.gitattributes` 并将全仓统一为 LF。
16. **[已修复 2026-12-10]** 测试误触真实账号数据风险 & 插件目录被特殊排除 → `e2e_verify.py` 已加物理路径断言强制使用临时 `SWARM_DATA_DIR`；已删除 `_is_plugin_self_dir` 对插件目录一视同仁。
17. **[已修复 2026-12-10]** 工具合并改名后内部提示文案残留旧工具名（如 `verify_and_release_lock`） → 工具改名时必全仓搜索旧名并补入 E2E 回归断言。

## 五、权限、等待与沟通
18. **[已固化 2026-12-10]** 严守授权边界：绝不修改或建议调整模型、思考强度、子子递进代理、并发数、选槽策略；总结只写老板说过的内容，建议单独标为“建议”。
19. **[已修复 2026-12-10]** 异步派单后若同一回合漏绑后台 `wait_tasks.py --any` 命令会导致会话无法自动唤醒 → 已写入 `rules/AGENTS.md` 与 `SKILL.md` 硬铁律：调用异步派单同一回合必须立即执行后台 `wait_any_command` 增量等待并逐路简报。
20. **[已修复 2026-12-10]** 部分现代兼容 API 网关（如 Sub2API 等标准 `/v1/usage` 兼容接口）使用 `GET /v1/usage`（含 `remaining`、`unit` 与可选 `quota`/`subscription` 总额），且可能不返回 `total` 字段 → `billing.py` 已补全 `v1_usage` 协议探测及纯 `remaining` 格式化兜底。

## 六、v1.5.0 官方 Agy CLI 与三体视觉防错
21. **[已修复 2026-12-10]** 宿主子进程继承 `SSH_CLIENT`/`SSH_CONNECTION` 导致官方 `agy.exe` 误判 SSH 会话读不到本机 Windows 凭据登录态，且 Windows 下 `shutil.which("agy")` 可能命中 `.cmd` 触发换行截断 → `agy_cli.py` 调用子进程前强制剔除 `SSH_*` 并仅匹配 `.exe`（安全加载 `agy-proxy` 代理键值）。
22. **[已修复 2026-12-10]** `consult_advisor` 先扣 5h 稀缺顾问关口配额再校验 `model_id` / `agy` 可用性会导致参数报错时误扣配额 → 已将全部参数、模型、CLI 与路径校验前移至 `reserve_gate` 之前并补入 E2E `gates.used` 不变回归断言。
23. **[已修复 2026-12-10]** MCP Stdio/HTTP 入口对非 `dict` `arguments` 执行 `dict(args or {})` 导致空数组/空串静默回落或 `-32000` 异常，及 `--standalone-http <= 0` 静默跌入 Stdio 阻塞 → 全入口已改为严格 `isinstance(args, dict)` 返回 `INVALID_ARGUMENT`，端口越界立即非 0 退出。
24. **[已修复 2026-12-10]** 3D 星盘详情容器 `#orbitDetailCard` 初始带 `hidden` 而渲染脚本未切换 `detailEl.hidden = false`（且内层套娃 `.orbit-detail`）→ 已修复显隐与点击空白收起、去除嵌套套娃并纳入 E2E 检查。
25. **[已固化 2026-12-10]** 派单前必须先实查目标文件现有结构（如 `e2e_verify.py` 实际编号 `T1~T6`）且将 Mixin 装配类（`codex_pool.py`）与依赖方（`task_runner.py`）严格分波，避免停工返工；只读语法检验改用 `ast.parse` 避免 `py_compile` 显式写 `.pyc`。
26. **[已修复 2026-12-11]** `%LOCALAPPDATA%\agy-proxy\cli-proxy.env` 残留已关闭的本地代理端口（如 `127.0.0.1:17890`）时，`agy_cli.py` 无条件注入会阻断原本直连可用的 `agy.exe` → 已新增 `250ms` 本地代理端口探活（不可达自动跳过尝试下一文件或走系统直连，且 `parsed.port` 受 `ValueError` 保护），并在非零退出时透出首行脱敏 `stderr`。
27. **[已修复 2026-12-11]** 插件自定义子代理 `agents/native-worker.md` 与 `agents/iqc-auditor.md` 未在 YAML 显式声明 `tools:` 白名单，导致加载时回落为仅读文件无写/命令工具 → 已按官方 `subagents.md` 规范显式补全精确工具名（`native-worker` 含 `read_file`/`edit_file`/`write_file`/`run_command`/`send_message`，`iqc-auditor` 含只读 `read_file`/`run_command`/`send_message`）。
28. **[已修复 2026-12-12]** `agents/iqc-auditor.md` 同时声明 `mainAgent: true` 与固定 `model: pro`，导致客户端底部模型胶囊被锁定无法自选模型 → 已按老板确认移除固定 `model: pro`（缺省等价 `inherit`，主对话由底部胶囊自由选型，子代理仍可由调用方传参控制）。
29. **[已修复 2026-12-12]** 「全局终审模型（REVIEW / IQC）」下拉框原顶部硬编码旧名 `Gemini Pro / Gemini Flash` 且首次打开面板异步拉回 `agy models` 后未热刷新，且缺失 `flash_lite` 档位 → 已置顶展示 `Antigravity CLI · Gemini / Claude` 真实具体模型 + 新增 `lastModelOptionsKey` 热刷新与首次拉取 `1500ms` 快轮询，同时在下方分组完整提供 `iqc-auditor` 全部 4 档位（`inherit`/`pro`/`flash`/`flash_lite`）并在 `task_runner.py` 补全 `gemini-flash-lite → flash_lite` 映射，补入 E2E `T6 F4 real review models and 4 iqc-auditor tiers` 断言。
30. **[已修复 2026-12-12]** 「本机默认」（OAuth）槽位缺少真实模型探测（`_CodexAppServer` 未指定 UTF-8 编码且未调 `model/list`、`telemetry.py` 硬编码过时的 `gpt-5.4/o3`、卡片无「刷新模型」与默认模型下拉、策略页无快捷刷新按钮）→ 已在 `codex_cli.py` 接入 `codex app-server model/list`（含分页、UTF-8 解码与 `config.toml`/`model_catalog_json`/`models_cache.json` 兜底），在 `mcp_server.py` 路由 `fetch_models` 至 OAuth 槽位，`telemetry.py` 全面改用真实探测列表，`task_runner.py` 尊重本机默认槽位卡片选定的默认模型，前端卡片与策略页均新增「刷新模型 / 刷新全部模型」按钮并补入 4 项 E2E 回归断言。
31. **[已修复 2026-12-12]** 多账号场景下选具体槽位模型会死锁单账号，耗尽余额时无法自动切换到其他支持同一 GPT 模型的有额度账号 → 已在 `models.py`、`telemetry.py`、`task_runner.py`、`strategy_view.js` 新增 **「GPT 模型池 · 自动路由有额度账号」**（`auto::<canon>`），自动归并 OAuth/API 跨槽位等价 GPT 代码模型（排除生图等非代码模型、自动映射 `auto/` 前缀），派单时按真实余额/5h+周配额与空闲并发自动选槽并在无支持槽位时明确报错，补入 4 项 E2E 回归断言。
32. **[已修复 2026-12-12]** 思考强度白名单与前端下拉框仍停留在 `xhigh`，未同步本机 Codex 6.2/6.3 实际支持的 `max`、`ultra`、`persistent`（如 `gpt-6.3-astra` 的持续深思模式）→ 已在 `models.py` 统一定义 `ALLOWED_REASONING_EFFORTS`，全链路接入 `codex_pool.py` / `task_runner.py` / `agy_cli.py` 与前端 `#workEffortSelect` / `#reviewEffortSelect`，并补入 2 项 E2E 回归断言。
33. **[已修复 2026-12-12]** 稀缺顾问关口原仅支持手工三选一，缺少“自行判断是否需要把关”选项 → 已新增 `auto_judge` 关口（前端默认选中，MCP 与面板全链路打通），在扣 5h 配额前先执行零成本本地 `assess_advisor_gate` 研判：常规小改返回 `skipped=True`（0 扣额不烧 Claude），命中视觉/架构分叉/双方案/返工仲裁信号时自动归类放行，并补入 3 项 E2E 回归断言。

## 七、蜂群提速与质量保障升级防错
34. **[已修复 2026-12-12]** `advisor_gate.py` `_budget()` 未按归一化 `_path(project)` 过滤且 `overflow_ts` 无项目归属，导致前一个项目用满 3 次后切换到全新项目立即被 `GATE_BUDGET_EXHAUSTED` 连坐拦截 → 已按 `_path(project)` 独立统计 5h 3 次（空项目归入 `""` 兜底桶、兼容旧 `overflow_ts` 并用 `overflow_records` 记录项目桶），保留 `<30%` 全局熔断。
35. **[已修复 2026-12-12]** `pick_best_slot` 线性扣分令无总额 API 槽（85+4-18=71）压死健康空闲槽（55）且与 `active_tasks += 1` 跨锁分离引发并发扎堆 → 已改在同一 `self._mutex` 内按五维字典序选健康空闲槽并支持 `reserve_active=True` 原子预占（`start_task` `try/finally` 回滚），仅对明确上游网关故障设 60s 轻量降权（全降权回退）。
36. **[已修复 2026-12-12]** `_is_explicit_gateway_failure` 拼接整份 `log_text` 做宽泛子串匹配，导致工单/源码含 `cancelled` 时短路真网关故障、含 `502`/`Reconnecting...` 时误降权健康槽 → 已改为仅按 `error_text` 取消前缀排除，且仅对 `err_file` 尾部非 diff 的独立 `ERROR:` 行及 `error_text` 做行首锚定正则匹配。
37. **[已修复 2026-12-12]** `900s` 超时直接 `force_release` 丢弃 `session_id` 与领地审计，且遇不可逆 `4/5` 断流需干等到 `900s` → 已实现超时后先杀净进程树再提取 `session_id` 与 `audit_and_release`、温和分层总超时（`60/420/660/900s`）、增量行首锚定 `4/5`/`5/5`/`stream disconnected before completion` 安全早停（`1/5`~`3/5` 与 diff 文本绝不早停），以及 `hang_guard_triggered` 标记。
38. **[已修复 2026-12-12]** `mode="research"` 原强制要求附外链、豁免重型无关外部 MCP 且不支持 `resume_session_id` 只读续接，在 Windows `unelevated` 沙箱下易因 PowerShell 受限模式拖慢圆桌 → 已改为按需联网提示、默认屏蔽无关外部 MCP（显式提及/学术词放行）、打通 `research` 只读 `resume`（`sandbox_mode="read-only"` + `-o`），并在 `generate-plan` 落地源码证据包直喂与 `wait=false` 异步唤醒。
39. **[已修复 2026-12-12]** 工蜂在隔离测试中拼装 `Remove-Item -Recurse` / `rm -rf` 易触发 Codex 安全策略拦截导致尾部空转超时 → 已在 `prompt_compiler.py` 同步平铺与嵌套硬护栏强制要求使用 Python `tempfile.TemporaryDirectory()` 自动管理隔离临时目录。

## 八、工蜂进展抽屉与防卡慢拆单防错
40. **[已修复 2026-12-12]** 多文件前端任务（如 10 个文件连同打包产物 `ui/console.html`）整包派给单只工蜂并配 `complexity="medium"`（660s），或工蜂超纲自造整仓拷贝打包校验、遇单测断言失败无限循环改码耗满超时 → 已落地「共享契约前置拆单三步法」（4+ 文件先落盘 ≤30 行薄契约再按 1～3 源码文件并行派工，`ui/console.html` 归主控合波统一构建）、客观 `complexity` 定档表、`task_runner.py` 非阻塞 `split_warnings` 软提醒（不改入参 Schema、不混用 `override`、零单项目路径硬编码），以及 `prompt_compiler.py` 禁超纲重型自测 + 最多 2 轮修补 `[BLOCKED_BY_TEST]` 止损熔断。
41. **[已修复 2026-12-12]** `server/config.py` 原 `_latest_code_mtime()` 混入 `ui/console.html`，导致仅更新前端 UI 也误触发 `stale_process=True` 催促重载后端插件 → 已解耦为仅扫描 `server/**/*.py` 计算 `stale_process`/`stale_backend`，新增 `ui_mtime` 供 `live_bar.js` 在仅前端更新时显示蓝色轻量“刷新界面即可、无需重载后端”提示。
42. **[已修复 2026-12-12]** `get_task_transcript` 按极小 `max_bytes` 字节分页时若切在 `api_key` 前缀可能跨页泄漏密钥，且 `patch` 结束后紧跟的顶格 CLI `ERROR: Reconnecting...` 若一刀切豁免会被折叠吞入 `patch` → 已在 `_read_transcript_chunk` 加入 `peek_extra` 前瞻整串密钥消费与末尾前缀留页保护，在 `_parse_transcript_events` 仅豁免 `prompt` 及 `patch` 内 `+`/`-`/` ` 代码行，并仅在尾页（`not truncated`）归并兜底 `final`。

## 九、P0 架构隐患治理与协作瘦身防错
43. **[已修复 2026-12-12]** `advisor_gate.py` 直接用 `kw.lower() in lower` 匹配 `"UI"`/`"UX"` 等英文短词导致 `build`/`require`/`suite`/`guide`/`linux` 误烧 Claude 顾问配额，且 Python 默认 `\b` 会把中文当 `\w` 误杀 `"调整UI配色"` → 已改为中英文分层匹配（ASCII 词用预编译 `(?<![A-Za-z0-9_])kw(?![A-Za-z0-9_])`，中文保持子串），并新增 `release_gate_reservation(event_id)` 仅在未启动提交失败时精准撤销。
44. **[已修复 2026-12-12]** Windows 沙箱探针调用 `[codex_bin, "--version"]` 时若命中 `.cmd`/`.bat` 包装脚本（如 `codex_stub.cmd`）且未传 `stdin=subprocess.DEVNULL`，会在读 `stdin` 时死等阻塞并在超时后因孙进程握住管道挂死 → `_probe_windows_codex_workspace_write` 已限制仅对 `.exe` 运行探针、全探针子进程显式传 `stdin=subprocess.DEVNULL`、并按 `(codex_bin, ver)` / `(codex_bin, mtime_ns)` 缓存结果。
45. **[已修复 2026-12-12]** Codex `cancel_task()` 原先在子进程尚未退出时立即 `force_release`，存在旧进程继续写盘与新工蜂提前抢锁竞态；而若单纯等 `finally` 又存在 Windows 孙进程残留导致永久挂锁隐患 → 已改为取消活跃写任务时延迟交由工作线程审计解锁，并配 `30s` 守护计时器兜底重试杀树与带审计释放（严守先池锁后领地锁顺序防死锁）。
46. **[已修复 2026-12-12]** `codex_pool.py` 原 `recent_tasks[:60]` 截断可能挤掉在途任务导致 `wait_tasks.py` 失联，且 `task_logs/` 与子进程临时目录只增不减；若无条件把 `native_delegated` 视为永久在途又会导致清理被永久绕过 → 已改为持久化保留“最近 60 条 ∪ 活跃在途任务（`native_delegated` 设 24h 陈旧阈值）”，并新增锁外低频 `_prune_task_logs`（处理 RLock 重入、跳过重解析点、回收受管日志与 `logs_root/_tmp/<task_id>`）。
47. **[已修复 2026-12-12]** Agy 通道原先写死 `proc.wait(timeout=900)` 且单任务 `wait=True` 用无上限 `future.result()` 易触发 MCP 180s 超时失联并诱发顾问重派计费 → 已将 Agy 接入参数化轮询与分层超时（含顾问 `180s`，不套用 Codex 断流/18s 规则），单任务 `wait=True` 统一 `110s` 转异步返回 `task_id` 且**绝不撤销关口记录**。
48. **[已固化 2026-12-12]** 新协作铁律：`codex_enabled` 开启时所有业务代码与单测一律派 Codex 执行（取消主控 Gemini 直办档）；源码深读与体检优先派 Codex `mode="research"`；`generate-plan` 对话框仅直出【核心立场】与 `.out.md` 链接，不再复述几百行长文。
49. **[已修复 2026-12-12]** 底层存储类（如 `AdvisorGateStore`）独立于 `CodexSwarmPool.settings`，若 E2E 测试修改 `pool.update_settings(...)` 后却直接调底层 `pool.tribody.reserve_gate(...)` 而不经由 `SwarmMcpDispatcher` / `build_tribody_snapshot` 透传层，会落入默认参数误测失败 → 凡验证全局 `settings` 生效的 E2E 断言一律走真实调度/快照入口（`SwarmMcpDispatcher.call_tool` 与 `build_tribody_snapshot`）。
50. **[已修复 2026-12-13]** 老板在对话中明确指定单次任务的模型或思考深度（如 `gpt-6.3-astra` + `ultra`）时，原先 `dispatch_swarm_tasks` 缺少单任务覆盖字段导致无法按指定派发 → 已在不新增 MCP 工具、不篡改全局默认设置的前提下，于 `dispatch_swarm_tasks` 开放可选 `model` 与 `reasoning_effort` 单任务覆盖参数（支持 GPT 自动选槽、`agy::` 前缀、`ALLOWED_REASONING_EFFORTS` 全档位与 `INVALID_ARGUMENT` 严格校验），修改后端 `.py` 后需提醒老板重载插件以令 MCP 新 Schema 生效。
51. **[已修复 2026-12-13]** 新增编排类 Skill（如 `skills/generate-video/`）若仅靠文档目视检查易遗漏真实 MCP 契约细节（写任务热续接必须用 `mode="resume"` 而非 `mode="work"`、写模式必填非空相对路径 `owned_paths`、全新独立输出目录需先 `open_swarm_console(state_action="scan_init")` 过 `STATE.md` 硬护栏）→ 经独立只读 IQC 真机调用 `SwarmMcpDispatcher` 实测抓出并 1 轮热续接清零，后续新增编排 Skill 均须由 IQC 实测透传与写/续接参数闭环。
52. **[已固化 2026-12-14]** 在插件自身源码目录修改 `plugin.json` 会触发 Antigravity 自动热重载常驻 MCP 进程，导致同波并发工蜂被标记中断 → 后续升级本插件版本号时，务必单独放在收尾波次修改 `plugin.json`，严禁与同批其他并发工蜂混在同一波次执行。
53. **[已修复 2026-12-14]** 开源发布前检查发现代码注释、前端占位示例、测试槽位名与防错文档残留个人使用过的第三方 API 域名/名称示例 → 已全仓脱敏替换为 `relay-api` / `your-relay.example.com` 等通用占位名，后续每次发版前必须执行全仓 URL、密钥、路径与第三方名称脱敏扫描。
54. **[已固化 2026-12-14]** 控制台新增「插件与技能」分类与科研 5 细分总开关时，若混入高频 `app_get_dashboard` 轮询、复用 `CodexSwarmPool._mutex` 或用 `subprocess.PIPE` 调 `agy.exe`，极易在 Windows 下因孙进程握住管道引发界面无响应 → 已隔离为独立 `SkillPackManager`（`app_manage_tribody` 提前返回、未打开页签 0 扫描、临时文件收输出无 `PIPE` + `5s` 超时、非重解析点同盘 `~/.skill-vault/` 休眠）；同时常驻 `rules/AGENTS.md` 脱水精简时保留 7 组主控防漏加载门禁，归档目录统一置于扫描路径外的 `~/Skill-Backups/`。
55. **[已修复 2026-12-15]** `AccountSlot.session_in_tokens / session_out_tokens` 随 `pool_state.json` 持久化但 `_load_state()` 仅清零了 `active_tasks` 未清零 `session_*`，导致新会话打开即显示历史累计 `19.80M`，且 `codex_cli.py` 刷新槽位时又将 `session_*` 二次叠加进已含最新记录的 `.jsonl` 扫描结果 → 已在 `_load_state()` 强制归零会话计数、新增 `reset_session_tokens()` 与前端 `#resetSessionTokensBtn` 基线清零，并在 `codex_cli.py` 改为 `life_tok > 0` 时直接采用 `.jsonl` 真实扫描值（仅无 `.jsonl` 时以内存会话值兜底），补入 `tests/test_session_tokens.py` 4 项隔离单测。
56. **[已固化 2026-12-15]** 前端动态创建的辅助节点（如粒子层 `.particles-canvas`）若在 JS 中使用 `document.getElementById("动态ID")` 字面量，会被 `e2e_verify.py` T6 `literal DOM references` 静态扫描判定为悬空 ID；且多对话同时处理同一仓库时若主控在友军工蜂持锁期间直接手改 `docs/STATE.md` 或派生 `ui/console.html`，会触发友军 `audit_and_release` 基线哈希告警 → 动态节点一律持有自身引用或用 `querySelector`，多对话并发时先查 `territory_locks.json` 待同仓锁释放后再执行合波构建与受保护账本更新。
57. **[已修复 2026-12-15]** `task_runner.py` 原先进程早停硬编码 `if raw_line[:6].lower() != b"error:": continue` 且 `hang_guard` 仅在 `out_file > 0` 后生效，导致带 ISO 时间戳的 `ERROR codex_core::util: OutputTextDelta without active item`（兼容网关 Responses API 漏发 `output_item.added` 致文本增量被丢弃空转 420s）与首包/中途无子进程静默僵死完全漏检，且非零退出截最后 20 行易被大段命令 stdout 淹没 → 已外挂 `server/pool/exec_watchdog.py` 实现全类别零 Token 实时监工、分级槽位冷却（协议/配额故障隔离 `600s`）、顶格真实报错回溯提取及同一 `task_id` 最多 2 跳有界自动接管（备用健康 Codex 槽 → Agy `gemini-4-neon-high` 省额兜底，严格校验 `five_hour_remaining_pct`/`weekly_remaining_pct`）。
58. **[已修复 2026-12-15]** Windows/POSIX 下 `npm i -g @openai/codex` 安装形态的 `codex.CMD` / `.cmd` / `.sh` 启动包装链会形成 `cmd.exe -> node.exe -> codex.exe`（及伴生 `conhost.exe`），若 `has_child_processes(proc.pid)` 仅查顶层 `proc.pid` 是否有直接子进程会恒返回 `True`，导致无工具子进程时的 `idle_stall` 静默早停在生产环境永久失效 → 经独立 IQC 真机复现抓出后，已重构为单次进程快照过滤 `conhost.exe` 并穿透外壳包装链定位最深层 `codex`/`codex.exe`（或单层外壳主进程），仅判定真实引擎是否派生了活跃外部工具子进程，并补入真实 `.cmd` 包装桩集成回归单测。
59. **[已修复 2026-12-15]** 历史版本在 `task_runner.py`（`iqc_reminder`）、`prompt_compiler.py`（`WORKER_HARD_RULES`）、`agents/iqc-auditor.md`、`skills/gpt-prompt-architect/SKILL.md`、`rules/AGENTS.md` 与 `templates/STATE.md` 中层层叠加了“完工立即委派 IQC / 必须跑真实全链路测试 / 默认必写正反向单测”的强硬提示词，导致文档更新、小改动和发版任务也被反复诱导跑全量回归和 IQC 严重浪费 Token → 已全链路清理为按需校验（常规改动不强制写测试、不自动拉起 IQC、不跑全量回归），并将后端每次派单硬护栏瘦身约 44%。
