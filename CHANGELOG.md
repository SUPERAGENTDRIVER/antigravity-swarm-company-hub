# 更新日志（Changelog）

本项目遵循 [语义化版本](https://semver.org/lang/zh-CN/)，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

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
