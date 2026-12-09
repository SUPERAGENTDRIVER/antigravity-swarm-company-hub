<p align="center"><img src="assets/logo.png" width="112" alt="Swarm Company Console logo"></p>

# Swarm Company Console (`swarm-company-hub` v1.3.0)

[![Release](https://img.shields.io/github/v/release/SUPERAGENTDRIVER/antigravity-swarm-company-hub)](https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Antigravity Plugin](https://img.shields.io/badge/Antigravity-Plugin-6f42c1)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab)

> **快速安装**：`agy plugin install https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub`

这套插件把 **Google Antigravity** 打造成一家管理严密的“软件总包公司”，支持 **4~10 路高并发并行施工**、**零 Token 本地等待唤醒**、**多账号 OAuth / 第三方 API 混合调度**与**独立只读 Gemini IQC 终审**：

- **你是甲方老板**：只提业务目标、在关键分叉处拍板、看最终效果验收。
- **Gemini 主模型是项目经理兼总架构师**：唯一维护 `docs/STATE.md` 状态主账本，锁死跨模块接口契约与互不重叠的文件领地。
- **施工蜂群支持一键双模切换**：
  - **开启外部 Codex 蜂群时**：支持多账号隔离 `CODEX_HOME` OAuth（含指纹浏览器 **Copy Link** 不弹窗取链）与官方/第三方 OpenAI 兼容 API（自动补 `/v1`、自适应直连优先 + 本地代理自动回退、`/models` 一键拉取模型）；写码工蜂自动禁用无关全局 MCP 并启用 Windows 防假死自动清场。
  - **关闭外部 Codex 蜂群时**：零外部依赖，无缝切换为 Antigravity 原生 `native-worker` 并行子代理 + 文件领地互斥锁施工。
- **独立只读 IQC 终审（`iqc-auditor` / `codex_review_changes`）**：默认由 Gemini 原生只读子代理对照 `docs/STATE.md` 与 `git diff` 验货，严格分 **【挡上线】** 与 **【建议】** 两级报告，最多 2 轮精准返工熔断。

---

## 一、环境准备

1. **必需环境**：
   - **Google Antigravity**（桌面端 App / IDE / `agy` CLI）
   - **Python 3.10+**（纯 Python 标准库编写，**无需 `pip install` 任何第三方依赖**，Windows / macOS / Linux 解压即用）
2. **可选环境（仅当开启外部 Codex 蜂群或重建前端产物时需要）**：
   - Codex CLI：`npm i -g @openai/codex`（或安装 ChatGPT 桌面端）
   - Node.js（仅运行 `python ui/build.py` 校验前端 JS 语法时使用）

---

## 二、一分钟安装步骤

### 方式 0：Antigravity CLI 直接从 GitHub 安装（最简单）

```bash
agy plugin install https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub
```

> MCP 服务默认用 `python` 命令启动。macOS / Linux 如果只有 `python3`，安装后把插件目录下 `mcp_config.json` 的 `"command"` 改为 `python3`，或者在插件目录里运行一次 `python3 install.py`，它会自动绑定本机 Python 的绝对路径。

### 下载 Release 安装包（方式 A / B 使用）

到 [Releases 页面](https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases/latest) 下载 `swarm-company-hub-v1.3.0.zip`，解压后打开终端进入 `swarm-company-hub/` 目录：

### 方式 A：一键安装脚本（推荐，自动适配 Windows/macOS/Linux Python 路径）

```bash
# 默认安装（自动将当前 Python 绝对路径写入插件 mcp_config.json，避免 Windows python3 占位坑）
python install.py

# 若你想初始默认关闭外部 Codex（仅用纯 Antigravity 原生蜂群 + 领地锁 + IQC）：
python install.py --disable-codex
```

*(macOS / Linux 若无 `python` 命令，改用 `python3 install.py` 即可。)*

### 方式 B：手动解压直放（免运行脚本）

直接将 `swarm-company-hub/` 文件夹整体复制到 `~/.gemini/config/plugins/swarm-company-hub/`，并确认其中 `mcp_config.json` 的 `"command"` 是本机可用的 Python 命令（Windows 通常为 `python` 或完整路径，macOS/Linux 通常为 `python3`），随后重启或刷新 Antigravity 即可自动生效。

### 方式 C：本地浏览器独立预览控制台

```bash
python install.py --preview
```

访问 `http://127.0.0.1:8765` 即可独立管理账号池、测试 API 拉取模型、查看任务与领地锁。

---

## 三、核心特性一览

1. **Linear 深空工业风三标签页控制台（SEP-1865 MCP App）**：
   - **账号与接入**：支持本机默认 OAuth、新增多账号 OAuth（含 Copy Link 适配指纹浏览器）以及官方/第三方兼容 API 接入与在线拉取 `/models`。
   - **调度策略与直连**：独立配置「写码写活模型 + 思考强度」与「全局终审模型（含 Gemini 原生 `iqc-auditor`）+ 思考强度」、并发上限（默认不限制）、子子递进开关、账本硬护栏及直连测试派单。
   - **账本与监控**：一键扫描项目代码生成 `docs/STATE.md`、一键仅凭账本无缝续接、实时监控工蜂队列与文件领地互斥锁。
   - **全局实时运行条（Live Status Bar）**：工蜂运行时自动展开高频 1.5s 轮询（空闲降频 5s），实时展示每个工蜂的模型、耗时、最新脱敏日志尾行，支持一键跳转监控或终止。
2. **零 Token 本地异步等待（`server/wait_tasks.py`）**：
   - `dispatch_swarm_tasks` 默认异步秒回 `task_ids` 与 `wait_command`，总指挥在后台跑本地 Python 脚本静默等完工后自动唤醒，彻底告别主对话循环轮询烧上下文 Token。
3. **高并发防误报领地互斥锁（`server/territory_lock.py`）**：
   - 全程 `git --no-optional-locks -c core.quotePath=false status --porcelain -uall`，同批次共享预拍基线，彻底根治 10 路并发 `.git/index.lock` 抢锁误报；同时严防删除 `STATE.md`、`git mv` 移出领地、中文路径修改与降级静默放行。
4. **工蜂防假死保护（`server/pool/task_runner.py`）**：
   - 自动禁用写码工蜂配置中的无关全局 MCP 服务，Windows 下独立进程组 + `-o` 交付报告落盘静默 18s 自动清场，绝不拖死整批并发。

---

## 四、模块化目录结构（支持 6~10 路高并发二开）

```text
swarm-company-hub/
├── plugin.json                  # Antigravity 插件清单 (v1.3.0)
├── assets/logo.png              # 插件图标
├── LICENSE / CHANGELOG.md       # MIT 许可证与版本更新日志
├── mcp_config.json              # MCP 服务启动声明
├── install.py                   # 跨平台一键安装 / 预览 / 初始化账本脚本
├── README.md                    # 安装与使用说明
├── rules/AGENTS.md              # 总包公司蜂群协作章程（自动生效）
├── agents/
│   ├── iqc-auditor.md           # 独立只读 IQC 终审官子代理
│   └── native-worker.md         # 纯 Antigravity 原生施工工蜂子代理
├── skills/gpt-prompt-architect/ # Gemini → GPT 零歧义工单编译技能
├── templates/STATE.md           # 项目唯一状态账本标准模板
├── server/
│   ├── mcp_server.py            # 多线程 MCP Stdio + SEP-1865 + 本地 HTTP 服务
│   ├── codex_pool.py            # 多账号蜂群池薄门面（100% 向后兼容）
│   ├── pool/                    # 6 个职责隔离后端子模块
│   │   ├── models.py            # 数据结构、Key 脱敏与 URL 规范化
│   │   ├── proxy_net.py         # 自适应直连优先 / 代理回退与 API 槽位管理
│   │   ├── codex_cli.py         # Codex 二进制探测、JWT 与配额查询
│   │   ├── oauth_flow.py        # Copy Link OAuth 1455 监听与登录流
│   │   ├── telemetry.py         # Token 扫描、日志脱敏与 live_status 快照
│   │   └── task_runner.py       # 负载均衡调度、禁用 MCP 与防假死执行引擎
│   ├── territory_lock.py        # 高并发文件领地互斥锁与防漏报审计器
│   ├── prompt_compiler.py       # 跨模型防幻觉工单护栏包装器
│   ├── state_manager.py         # 项目 STATE.md 扫描建档与校验器
│   └── wait_tasks.py            # 零 Token 本地轮询等待脚本
├── ui/
│   ├── build.py                 # 零依赖前端拼装与 node --check 校验脚本
│   ├── console.html             # 自动拼装生成的自包含单文件控制台
│   └── src/                     # 前端模块化源码（2 CSS + 1 HTML + 6 JS）
└── scripts/
    └── package.py               # 一键生成干净可分发 ZIP 安装包
```

### 二次开发与重新打包

```bash
# 修改 ui/src/* 后重新拼装 ui/console.html 并校验 JS 语法
python ui/build.py

# 生成干净可分发的跨平台 ZIP 发布包（自动排除 .git / __pycache__ 并泛化本机路径）
python scripts/package.py --output ./dist/swarm-company-hub-v1.3.0.zip
```

### 发布新版本（维护者）

1. 修改 `plugin.json` 的 `version`，在 `CHANGELOG.md` 顶部补上本版更新内容。
2. 打包：`python scripts/package.py --output ./dist/swarm-company-hub-v<版本>.zip`
3. 提交并推送：`git commit -am "chore(release): v<版本>" && git push`
4. 发布 Release：`gh release create v<版本> ./dist/swarm-company-hub-v<版本>.zip --title "v<版本>" --notes-file <本版说明>.md`

---

## 许可证

[MIT](LICENSE)
