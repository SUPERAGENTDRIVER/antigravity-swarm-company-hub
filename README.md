<p align="center"><img src="assets/logo.png" width="96" alt="Swarm Company Console"></p>

# Swarm Company Hub（`v1.6.0`）

[![Release](https://img.shields.io/github/v/release/SUPERAGENTDRIVER/antigravity-swarm-company-hub)](https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Antigravity Plugin](https://img.shields.io/badge/Antigravity-Plugin-6f42c1)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab)

一个跑在 **Google Antigravity** 里的本地调度插件，用 Python 标准库写完，不需要装任何第三方依赖。

平时写大一点的功能，单靠一个 AI 对话从头写到尾，上下文长了容易忘前文、速度慢，闲置的 Codex 订阅或备用 API 也用不上。这个插件做的事情很直接：**让主对话里的模型只管拆任务、盯进度、管文档，把具体写代码和跑测试的活拆给多个后台任务并行做，用文件锁拦住互相覆盖，最后再交给独立的只读质检把关。**

```bash
agy plugin install https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub
```

---

## 完整功能演示视频（V4 · 4分59秒 · 1080p）

<p align="center">
  <a href="https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases/download/v1.5.2/swarm_company_hub_v4_intro.mp4">
    <img src="assets/intro-video-cover.png" alt="点击观看 Swarm Company Hub V4 完整介绍视频" width="840">
  </a>
</p>

> 点击上方封面图即可直接打开 / 下载 1080p 演示视频（[Release 附件直链](https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases/download/v1.5.2/swarm_company_hub_v4_intro.mp4)）。视频内所有账号、配额与日志均为离线脱敏演示数据。

---

## 当前版本与更新状态

- **最新版本**：`v1.6.0`（2026-12-15 发布）— **持续维护中，日常开发可用**
- **最近更新了什么（`v1.5.2` → `v1.6.0`）**：
  - **本地零 Token 实时进程监工与故障自动接管**：后台新增纯 Python 标准库监工模块，不消耗大模型额度，实时盯着子进程输出，碰到 `OutputTextDelta without active item` 流式协议错乱、4/5 断流、401/403/429 配额鉴权失败、500–504 网关异常、无工具子进程僵死或日志暴涨时直接止损并分级冷却故障账号；在确认零脏写的前提下，同一任务最多自动接管 2 次（先切健康备用 Codex 槽，不行再降级到官方 `agy` 省额 Gemini 模型如 `gemini-4-neon-high` 顶上），减少死等和无效 Token 消耗。
  - **控制台界面重构、交互粒子效果与实时 Token 统计修复**：重做浅色/深色双态微点阵画布、首屏骨架防闪烁、悬浮胶囊导航和透底 3D 星象仪视图；新增零依赖轻量粒子引擎（支持鼠标微星尘、点击爆发、按钮磁吸，顶栏可一键开关，后台切页或开启减少动态效果自动停帧）；修复会话实时 Token 启动未清零和重复叠加的问题，并加上一键「清零」按钮。
  - **控制台新增「插件与技能」分类总控 + 协作提示词全面智能化瘦身**：可在第 4 个标签页直接按 9 大分类和科研 5 个学科开关插件与本地技能（通过同盘安全休眠目录切换，核心底座带防误关保护）；移除了完工强制催调 IQC、强制全量回归、固定行数/秒数微管理与后端护栏双重重复灌入（护栏长度压减约 44%），改为由 AI **按改动风险自主决定最小有效验证**，同时放开 1～2 处、约 30 行以内的极小改动由主控直接修改，大幅减少无效 Token 消耗。
- 完整历史更新记录见 [CHANGELOG.md](CHANGELOG.md) 与 [Releases](https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases)。

---

## 一、它具体能做什么？

1. **拆任务并行写代码，带文件锁防写乱**
   - 把改动按模块分成互不重叠的文件清单（`owned_paths`），同时派给多路后台任务去写。
   - 写之前加锁，写完自动对照 `git status` 审计有没有改到范围之外的文件；如果多路任务同时申请同一个文件，会直接拦住。
2. **把多个 Codex 账号和兼容 API 放进同一个池子自动轮换，故障自动止损接管**
   - 支持本机已登录的 Codex OAuth、多个 OAuth 账号、OpenAI 官方 Key，以及支持标准 `/v1` 接口的兼容 API。
   - 自动根据剩余额度和当前并发挑空闲且健康的账号顶上；后台跑着纯本地零 Token 进程监工，遇到流式协议报错（如 `OutputTextDelta without active item`）、4/5 断流、401/429 额度受限、502 网关故障或无子进程僵死会及时终止并分级冷却故障槽。
   - 如果任务还没产生脏写，同一 `task_id` 最多自动接管 2 次：先切到健康备用 Codex 槽，实在不可用时再降级到本机官方 `agy` 的省额 Gemini 模型（如 `gemini-4-neon-high`）兜底，避免干等超时或反复报错烧 Token。
3. **没有外部账号也能用（纯原生模式）**
   - 在控制台关掉「启用外部 Codex / API 蜂群」，插件会退回到纯 Antigravity 原生子代理并行模式，依然保留文件领地锁、状态账本和独立质检。
4. **写代码前先让多个模型把方案吵明白（`generate-plan`）**
   - 碰到拿不准的架构改动，可以先开一轮多模型方案评审：Gemini 整理源码事实，GPT 只读挑方案漏洞，Claude 只在关键视觉/架构分叉点介入裁决。每一轮的真实原话直接贴出来，你拍板了再动代码。
   - 顾问调用带每项目 5 小时上限（默认 3 次，面板里可按 `1–50` 自由改）和低额 `<30%` 自动熔断，平时改小 Bug 会本地跳过，不白烧贵模型额度。
5. **多模型协作做演示视频（`generate-video`）**
   - 给参考片或项目素材，支持「圆桌先定调再出片」和「先出第一版再看片精修」两种节奏，成片跑完可按时间点定点返工。
6. **单次任务临时指定模型与思考深度**
   - 派单时可以只给某一个任务单独传 `model` 或 `reasoning_effort`，不改动全局策略。
7. **独立只读质检（IQC）**
   - 代码写完后不靠写代码的 AI 自己给自己打勾，交给只读视角的质检代理拉起真实入口跑全链路测试、核对 `git diff`，把问题分成「必须修」和「建议项」，必须修的问题清零再交付。
8. **本地双态控制台、粒子交互、插件分类开关与局域网只读副屏**
   - 控制台支持浅色/深色双态主题与可一键关闭的轻量粒子交互，可以直接看各个账号余量、会话实时 Token（支持一键清零）、任务状态、透底 3D 星象仪视图和实时日志抽屉（不点开不发请求，点开后增量拉取输出）。
   - 内置「插件与技能」管理页签，按分类开关官方插件与本地技能（带核心底座保护）。
   - 用 `--preview --lan --read-only-lan` 启动后，可以用同一局域网里的 iPad 或副屏盯着后台跑，远端强制只读。

---

## 二、是否违反协议？合规吗？

直接说清楚边界：

- **没有破解、逆向、抓包或绕过计费**：插件不修改 Antigravity 或 Codex 客户端，不读取未公开的本地调试端口，也不去翻系统 Keyring。
- **全部走官方公开命令行和标准 API**：
  - 调用 Antigravity 模型和查询配额，走本机已安装的官方 `agy` CLI（如 `agy usage --json`、`agy models` 等公开命令）；
  - 调用 Codex 走你本机已登录的官方 `codex` CLI；
  - 接第三方兼容 API，只请求你自己在面板里填入的 Base URL 和 Key（标准 OpenAI 接口及常见余额查询路径）。
- **关于多账号和第三方 API 的提醒**：
  - 本插件只是一个**本地任务调度与文件隔离工具**，不提供、不内置、也不代理任何账号或额度。
  - 如果你选择把多个账号或第三方 API 中转站接入账号池轮换使用，请自行确认符合 Google、OpenAI 或对应服务商的使用条款（ToS）。由此产生的风控或合规责任由使用者自行评估和承担。

---

## 三、安全吗？会不会泄露代码和密钥？

- **纯本地运行，零遥测、零外传**：全部后端用 Python 3.10+ 标准库实现，没有第三方 pip 依赖，也没有统计上报、更新埋点或作者自建服务器。你的代码和提示词只会发给你自己配置的 CLI 或 API 接口。
- **密钥与运行数据单独存放，不进代码仓库**：账号状态、API Key、任务日志默认保存在本机独立插件数据目录（`~/.gemini/antigravity/plugin_data/swarm-company-hub/`），和你的项目目录、插件源码完全隔离。
- **日志读取内置脱敏**：控制台和实时进展抽屉在读取任务日志时，会对已配置的槽位 `api_key` 做打码替换，避免密钥顺着日志或报错信息回显出来。
- **文件隔离锁 + 路径越界拦截 + 故障切换前零脏写预检**：写任务只能操作分配给它的相对路径，代码里拦截了 `..` 路径穿越、盘符/UNC 路径、符号链接逃逸和大小写别名绕过；任务结束（或中途取消）后会先确认子进程退出，再对照 Git 检查实际改动文件；自动故障接管前也会先预检确认没有脏写和越界才会切槽重试。
- **局域网副屏强制只读**：开启 `--read-only-lan` 后，所有非 `127.0.0.1` 的请求只放行看板读取和日志查看，任何改配置、派单、删账号或终止任务的请求都会直接返回 `HTTP 403`。
- **坦诚说一下使用风险**：
  - 任何让 AI 自动改本地文件的工具都有改坏代码的可能。另外，在当前部分版本的 Windows Codex CLI 中，工作区写入沙箱可能退化为只读，本插件探明该情况后会自动兼容并在返回结果和质检报告里明确标出 `sandbox_bypassed`。
  - **强烈建议**：只在已经初始化 Git 的项目目录里使用，养成看 `git diff` 再提交的习惯，不要直接拿没有备份的生产环境跑自动改写。

---

## 四、安装与使用

### 环境要求

- **必需**：Google Antigravity（桌面端或 `agy` CLI）+ **Python 3.10+**（无需 `pip install`）
- **可选**：若要启用外部 Codex 蜂群，需先安装 Codex CLI（`npm i -g @openai/codex` 或 ChatGPT 桌面端）；若要二次修改前端源码重新打包，需要 Node.js 做 JS 语法检查。

### 安装方式

**方式 1：用 `agy` 命令行直接安装（推荐）**

```bash
agy plugin install https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub
```

> 默认用 `python` 启动 MCP 服务。macOS / Linux 如果只有 `python3`，安装后可以在插件目录里运行一次 `python3 install.py` 自动绑定当前 Python 路径，或手动把 `mcp_config.json` 里的 `"command"` 改成 `"python3"`。

**方式 2：下载 Release 压缩包安装**

到 [Releases 页面](https://github.com/SUPERAGENTDRIVER/antigravity-swarm-company-hub/releases/latest) 下载 `swarm-company-hub-v1.6.0.zip`，解压进入 `swarm-company-hub/` 目录后执行：

```bash
# 默认安装（自动写入本机 Python 绝对路径）
python install.py

# 如果只想用纯 Antigravity 原生并行模式（默认关闭外部 Codex）
python install.py --disable-codex
```

*(macOS / Linux 换用 `python3 install.py` 即可。)*

**方式 3：不打开 Antigravity，单独在浏览器打开控制台**

```bash
# 本机打开控制台（默认 http://127.0.0.1:8765）
python install.py --preview

# 允许同局域网设备只读监工（适合 iPad / 副屏，远端禁止一切写操作）
python install.py --preview --lan --read-only-lan
```

打开后除了主面板，还支持全屏星盘视图 `/orbit` 和紧凑状态条 `/widget`。

### 升级提醒

升级插件（特别是更新了后端 Python 代码后），**请重载 Antigravity 插件或重启客户端**，新的后端逻辑和工具参数才会生效。如果控制台顶部亮起黄色重载提示，也是在提醒这件事。

---

## 五、目录结构与二次开发

<details>
<summary>点击展开目录结构与本地验证 / 打包命令</summary>

```text
swarm-company-hub/
├── plugin.json                         # 插件清单（单一版本源）
├── assets/
│   ├── logo.png                        # 插件图标
│   └── intro-video-cover.png           # V4 介绍视频封面图
├── LICENSE / THIRD_PARTY_NOTICES.md    # MIT 协议与第三方署名
├── CHANGELOG.md                        # 版本更新记录
├── mcp_config.json                     # MCP 服务启动配置
├── install.py                          # 安装、本地预览与局域网只读副屏入口
├── rules/AGENTS.md                     # 多代理协作规则
├── agents/
│   ├── iqc-auditor.md                  # 独立只读质检子代理
│   └── native-worker.md                # 纯原生模式施工子代理
├── skills/
│   ├── generate-plan/                  # 多模型方案评审技能
│   ├── generate-video/                 # 多模型视频导演圆桌技能
│   └── gpt-prompt-architect/           # 工单整理技能
├── templates/
│   ├── STATE.md                        # 项目状态账本模板
│   └── ADVISOR_GATE_BRIEF.md           # 顾问关口简报模板
├── server/
│   ├── mcp_server.py                   # MCP Stdio 与本地 HTTP 服务
│   ├── codex_pool.py                   # 账号池与调度门面
│   ├── config.py                       # 版本与运行态路径配置
│   ├── advisor_gate.py                 # 顾问关口限流、待拍板与轨道快照
│   ├── territory_lock.py               # 文件隔离锁与 Git 越界审计
│   ├── prompt_compiler.py              # 工单护栏与止损熔断
│   ├── skill_packs.py                  # 插件与技能分类开关管理
│   ├── state_manager.py                # 项目 STATE.md 扫描与校验
│   ├── wait_tasks.py                   # 本地零 Token 异步等待脚本
│   └── pool/                           # CLI/API 通道、配额、进程监工、任务执行与日志流
├── ui/
│   ├── build.py                        # 零依赖前端拼装与语法校验脚本
│   ├── console.html                    # 拼装生成的单文件控制台
│   └── src/                            # 前端模块化源码（含粒子引擎、星象仪与插件页）
├── tests/                              # 隔离单元测试（进程监工、故障兜底、Token 计数与插件管理）
└── scripts/
    ├── e2e_verify.py                   # 隔离临时目录的真实进程 E2E 测试套件（305 项）
    └── package.py                      # 生成干净可分发 ZIP 包
```

本地修改与验证命令（E2E 测试强制使用临时 `SWARM_DATA_DIR`，不会碰你的本机账号数据）：

```bash
# 修改 ui/src/* 后重新拼装 ui/console.html
python -B ui/build.py

# 按需跑真实进程 E2E 验证
python -B scripts/e2e_verify.py

# 打一个干净的跨平台发布包（自动剔除 .git / 缓存并泛化路径）
python scripts/package.py --output ./dist/swarm-company-hub-v1.6.0.zip
```

</details>

---

## 许可证

本项目采用 [MIT](LICENSE) 许可证开源。控制台星盘轨道投影的轻量视觉模式参考了 `AFangTeam/TriBody-Agents`（MIT），完整署名见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
