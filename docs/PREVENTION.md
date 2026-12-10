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
13. **[已修复 2026-12-10]** Codex 引擎开关顶栏与策略页双入口打架 → 两个开关拨动均立即保存，策略页「保存全部策略」已彻底移除 `codex_enabled`。
14. **[已修复 2026-12-10]** 版本号散落多处不一致 → 后端 `config.py` 与前端 `ui/build.py`（替换 `{{PLUGIN_VERSION}}`）均以 `plugin.json` 为唯一来源（临时目录测试 `build.py` 需同步拷入 `plugin.json`）。
15. **[已修复 2026-12-10]** 行尾 CRLF/LF 混用 → 已新增 `.gitattributes` 并将全仓统一为 LF。
16. **[已修复 2026-12-10]** 测试误触真实账号数据风险 & 插件目录被特殊排除 → `e2e_verify.py` 已加物理路径断言强制使用临时 `SWARM_DATA_DIR`；已删除 `_is_plugin_self_dir` 对插件目录一视同仁。
17. **[已修复 2026-12-10]** 工具合并改名后内部提示文案残留旧工具名（如 `verify_and_release_lock`） → 工具改名时必全仓搜索旧名并补入 E2E 回归断言。

## 五、权限、等待与沟通
18. **[已固化 2026-12-10]** 严守授权边界：绝不修改或建议调整模型、思考强度、子子递进代理、并发数、选槽策略；总结只写老板说过的内容，建议单独标为“建议”。
19. **[已修复 2026-12-10]** 异步派单后若同一回合漏绑后台 `wait_tasks.py --any` 命令会导致会话无法自动唤醒 → 已写入 `rules/AGENTS.md` 与 `SKILL.md` 硬铁律：调用异步派单同一回合必须立即执行后台 `wait_any_command` 增量等待并逐路简报。
20. **[已修复 2026-12-10]** 部分现代中转站（Sub2API / Magpie 自动探测兼容站，如 `nb.yyqzd.cn`、`cn.sidrune.ai`）使用 `GET /v1/usage`（含 `remaining`、`unit` 与可选 `quota`/`subscription` 总额），且可能不返回 `total` 字段 → `billing.py` 已补全 `v1_usage` 协议探测及纯 `remaining` 格式化兜底。
