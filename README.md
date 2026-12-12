<p align="center"><img src="assets/logo.png" width="112" alt="Swarm Company Console logo"></p>

# Swarm Company Console (`swarm-company-hub` v1.5.1)

[![Release](https://img.shields.io/github/v/release/SUPERAGENTDRIVER/antigravity-swarm-company-hub)](https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Antigravity Plugin](https://img.shields.io/badge/Antigravity-Plugin-6f42c1)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab)

> **一行命令安装**：`agy plugin install https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub`

**一句话介绍**：把 **Google Antigravity** 变成一支分工明确的 AI 软件外包团队——**你当老板提需求、拍板，主 AI 负责拆任务管进度，多个 GPT/API 账号或原生子代理并行写代码且互不覆盖文件，最后由独立的质检 AI 真机验收。**

### 它能帮你解决什么痛点？
- **一个 AI 干大活太慢、上下文容易爆** → 自动把需求拆成互不冲突的小模块，**多个 AI 同时并行写代码**，并带文件隔离锁，防止同时改乱同一个文件。
- **单账号额度不够用 / 中转站偶尔抽风** → 支持把多个 Codex 账号和 OpenAI 兼容 API 放进同一个池子，**自动挑健康且有余额的账号顶上**，某个账号报错会自动绕开。
- **还没想清楚方案就直接瞎改代码** → 内置 `generate-plan` **三模型方案评审会**，写代码前让 Gemini、GPT、Claude 多轮挑刺打磨方案，每轮原话直接给你看，你拍板再开工。
- **后台跑任务像黑盒，不知道卡在哪了** → 控制台随时点开 **「看进展」抽屉** 实时看每个 AI 的思考与日志，还支持用 **iPad / 局域网副屏只读监工**。
- **AI 自己写完自己说“没问题”不靠谱** → 每次完工后交给**独立只读质检员（IQC）** 跑真实入口测试，把问题分成 **【挡上线】** 和 **【建议】** 两级，挡上线问题清零才交付。
- **没有外部 Codex / API 也能用** → 在面板里一键切换为**纯 Antigravity 原生并行模式**，零外部依赖照样享受任务拆解、文件隔离锁与独立质检。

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

到 [Releases 页面](https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases/latest) 下载 `swarm-company-hub-v1.5.1.zip`，解压后打开终端进入 `swarm-company-hub/` 目录：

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

### 方式 C：本地浏览器独立预览控制台（支持局域网副屏 / iPad 只读监工）

```bash
# 本机独立预览控制台
python install.py --preview

# 允许同局域网副屏 / iPad 只读监工（远端仅放行看板与进展抽屉，写操作返回 403 READ_ONLY_LAN）
python install.py --preview --lan --read-only-lan
```

访问 `http://127.0.0.1:8765`（以及全屏星盘 `/orbit`、紧凑状态条 `/widget`）即可独立管理账号池、测试 API 拉取模型、查看任务与实时进展抽屉。

---

## 三、核心特性一览

1. **三体融合深空工业风控制台（SEP-1865 MCP App · 死守 5 模型工具）**：
   - **三体 3D 协同星盘（`ui/src/js/orbit_view.js`）与圆形额度环**：轻量 2D-Canvas 实时轨道投影（`document.hidden` 自动休眠，MIT 署名源自 `AFangTeam/TriBody-Agents`），同步展示 `hub`/`executor`/`advisor` 真实配额与点击详情。
   - **账号与接入**：本机默认 OAuth（`codex app-server model/list` 真实探测 + 刷新）、新增多账号 OAuth（Copy Link）、兼容 API 多协议配额探测（`/v1/usage`、Subscription、Credit Grants、`/models`）以及跨账号「GPT 模型池 · 自动路由有额度账号」。
   - **稀缺顾问防烧保护（`server/advisor_gate.py`）**：按项目隔离的 5h 滚动上限（默认 3 次，面板可直接调整 1–50 次；低额 `<30%` 自动熔断保护）、常规小改零消耗跳过（`auto_judge`）、实时显示已调用次数与已用额度，以及「待拍板队列」。
   - **工蜂实时进展按需抽屉（`ui/src/js/task_drawer.js`）**：运行条、监控列表与星盘详情「看进展」三处入口；抽屉关闭 0 请求，展开且 `running` 时每 1.5s 按字节偏移增量拉取 `get_task_transcript`，支持多工蜂切换、对话流/原始日志双视图及全槽位 `api_key` 脱敏。
   - **仿菜单栏浮层（`M`）、`⌘K` 指令面板与更新解耦**：`stale_process`（仅 `server/**/*.py` 变更）与 `ui_mtime`（仅前端变更）分离提醒，并支持 SEP-1865 宿主深浅主题自动同步。
2. **配套双技能（`skills/`）**：
   - **`generate-plan`（`skills/generate-plan/`）**：三模型多轮收敛圆桌（`SKILL.md` + `templates.md`）。Phase 0 由主控提炼源码证据包直喂 GPT；内圈 GPT（`mode="research"` 只读 `resume_session_id` 热续接 + `wait_tasks.py --any` 异步唤醒）与 Gemini 多轮拉锯；外圈 Claude（`mode="consult"` + `# 稀缺顾问关口简报`）阶段裁决与终审拍板，支持随时追改回流直到老板拍板。
   - **`gpt-prompt-architect`（`skills/gpt-prompt-architect/`）**：Gemini → GPT 零歧义工单编译器，固化经济规模三档路由、共享契约前置拆单三步法、客观 `complexity` 定档表与 60s 短尾保护滚动补位。
3. **零 Token 本地异步等待与防卡慢提速（`server/wait_tasks.py` & `server/pool/task_runner.py`）**：
   - `dispatch_swarm_tasks` 异步秒回 `task_ids` 与 `wait_any_command`，配合后台 `wait_tasks.py --any` 增量唤醒逐路审 diff。
   - 支持按需联网提示、写码/只读研究默认屏蔽无关外部 MCP、行首锚定 `4/5` 断流早停、60s 轻量网关降权、分层超时（`60/420/660/900s`）保留 `session_id` 与领地审计、非阻塞 `split_warnings` 软提醒及单测 2 轮止损 `[BLOCKED_BY_TEST]` 熔断。
4. **高并发防误报领地互斥锁（`server/territory_lock.py`）**：
   - 全程 `git --no-optional-locks -c core.quotePath=false status --porcelain -uall`，同批次共享预拍基线，剔除兄弟工蜂 `sibling_owned` 改动，严防删除 `STATE.md`、`git mv` 移出领地、中文路径修改与降级静默放行。

---

## 四、模块化目录结构

```text
swarm-company-hub/
├── plugin.json                         # Antigravity 插件清单 (v1.5.1)
├── assets/logo.png                     # 插件图标
├── LICENSE / THIRD_PARTY_NOTICES.md    # MIT 许可证与第三方归属声明
├── CHANGELOG.md                        # 版本更新日志
├── mcp_config.json                     # MCP 服务启动声明
├── install.py                          # 跨平台一键安装 / 预览 (--lan --read-only-lan) / 初始化账本
├── README.md                           # 安装与使用说明
├── rules/AGENTS.md                     # 总包蜂群通用协作章程（自动生效）
├── agents/
│   ├── iqc-auditor.md                  # 独立只读 IQC 终审官子代理
│   └── native-worker.md                # 纯 Antigravity 原生施工工蜂子代理
├── skills/
│   ├── generate-plan/                  # 三模型多轮收敛圆桌配套技能
│   │   ├── SKILL.md
│   │   └── templates.md
│   └── gpt-prompt-architect/           # Gemini → GPT 零歧义工单编译技能
│       └── SKILL.md
├── templates/
│   ├── STATE.md                        # 项目唯一状态账本标准模板
│   └── ADVISOR_GATE_BRIEF.md           # 稀缺顾问关口极简简报模板
├── server/
│   ├── mcp_server.py                   # 多线程 MCP Stdio + SEP-1865 + 本地/LAN HTTP 服务
│   ├── codex_pool.py                   # 多账号蜂群池薄门面
│   ├── config.py                       # 单一事实源、版本与前后端更新状态探测
│   ├── advisor_gate.py                 # 稀缺顾问三关口、auto_judge、待拍板与星盘投影
│   ├── pool/                           # 后端执行与通道子模块
│   │   ├── agy_cli.py                  # 官方 Agy CLI 探测、代理探活与模型/配额读取
│   │   ├── billing.py                  # 多协议兼容站余额/配额探测
│   │   ├── codex_cli.py                # Codex 二进制探测、app-server 模型探测与 JWT 配额
│   │   ├── models.py                   # 数据结构、思考强度白名单、自动模型池归并与脱敏
│   │   ├── oauth_flow.py               # Copy Link OAuth 1455 监听与登录流
│   │   ├── proxy_net.py                # 自适应直连优先 / 代理回退与 API 槽位管理
│   │   ├── task_runner.py              # 五维自动选槽、断流早停、research 续接与防假死引擎
│   │   └── telemetry.py                # Token 扫描、逐字节进展流解析与 live_status 快照
│   ├── territory_lock.py               # 高并发文件领地互斥锁与防漏报审计器
│   ├── prompt_compiler.py              # 跨模型防幻觉工单护栏与止损熔断包装器
│   ├── state_manager.py                # 项目 STATE.md 扫描建档与校验器
│   └── wait_tasks.py                   # 零 Token 本地 --any 增量等待脚本
├── ui/
│   ├── build.py                        # 零依赖前端拼装与 node --check 校验脚本
│   ├── console.html                    # 自动拼装生成的自包含单文件控制台
│   └── src/                            # 前端模块化源码（2 CSS + 1 HTML + 8 JS）
└── scripts/
    ├── e2e_verify.py                   # 隔离临时数据目录的全量真实进程 E2E 验收套件（282 项）
    └── package.py                      # 一键生成干净可分发 ZIP 安装包
```

### 二次开发、验证与重新打包

```bash
# 修改 ui/src/* 后重新拼装 ui/console.html 并校验 JS 语法
python -B ui/build.py

# 运行全量隔离环境真实进程 E2E 验收（强制使用临时 SWARM_DATA_DIR，不触碰本机真实数据）
python -B scripts/e2e_verify.py

# 生成干净可分发的跨平台 ZIP 发布包（自动排除 .git / __pycache__ 并泛化本机路径）
python scripts/package.py --output ./dist/swarm-company-hub-v1.5.1.zip
```

### 发布新版本（维护者）

1. 修改 `plugin.json` 的 `version`，在 `CHANGELOG.md` 顶部补上本版更新内容。
2. 运行 `python -B scripts/e2e_verify.py` 验证全量通过并打包：`python scripts/package.py --output ./dist/swarm-company-hub-v<版本>.zip`。
3. 提交并推送：`git commit -am "chore(release): v<版本>" && git push`。
4. 发布 Release：`gh release create v<版本> ./dist/swarm-company-hub-v<版本>.zip --title "v<版本>" --notes-file <本版说明>.md`。

---

## 许可证

[MIT](LICENSE)（第三方视觉与星盘投影署名见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）
