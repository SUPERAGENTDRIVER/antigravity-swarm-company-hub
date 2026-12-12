#!/usr/bin/env python3
"""
Cross-platform One-Click Installer & Helper for `swarm-company-hub`.
Supports Windows, macOS, and Linux with zero third-party Python packages.

Usage:
  python install.py                     # 安装插件至全局 Antigravity（自动绑定本机 Python 路径）
  python install.py --disable-codex     # 安装并将初始模式设为『关闭外部 Codex（纯原生蜂群）』
  python install.py --init-state ./app  # 在指定项目目录初始化 docs/STATE.md 状态主账本
  python install.py --preview           # 在本地浏览器 http://127.0.0.1:8765 打开独立控制台
  python install.py --preview --lan --read-only-lan  # 允许局域网副屏 / iPad 只读监工
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
SERVER_DIR = HERE / "server"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from config import resolve_data_dir as _plugin_data_dir


PLUGIN_NAME = "swarm-company-hub"
IGNORE_PATTERNS = shutil.ignore_patterns(".git", "__pycache__", "*.pyc", "*.pyo", "*.zip", ".DS_Store")


def ensure_initial_mode(codex_enabled: bool) -> None:
    data_dir = _plugin_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    state_file = data_dir / "pool_state.json"
    data = {}
    if state_file.is_file():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    settings = data.setdefault("settings", {})
    settings["codex_enabled"] = codex_enabled
    state_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _bind_python_in_plugin_mcp(plugin_dir: Path) -> None:
    """Bind the current working Python interpreter into `<plugin_dir>/mcp_config.json`
    so Windows machines with broken Store `python3` stubs work out-of-the-box.
    """
    mcp_path = plugin_dir / "mcp_config.json"
    if not mcp_path.is_file():
        return
    try:
        cfg = json.loads(mcp_path.read_text(encoding="utf-8"))
    except Exception:
        return
    servers = cfg.get("mcpServers")
    if isinstance(servers, dict) and isinstance(servers.get("gpt-swarm-hub"), dict):
        servers["gpt-swarm-hub"]["command"] = sys.executable or "python"
        mcp_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def install_plugin_globally(sync_global_rules: bool = False) -> None:
    target_dir = (Path.home() / ".gemini" / "config" / "plugins" / PLUGIN_NAME).resolve()
    agy_bin = shutil.which("agy")
    installed_via_cli = False

    if agy_bin and HERE.resolve() != target_dir:
        print(f"[1/3] 检测到 Antigravity CLI ({agy_bin})，尝试执行标准插件安装...")
        proc = subprocess.run(
            [agy_bin, "plugin", "install", str(HERE)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and target_dir.exists():
            installed_via_cli = True
            print("  ✓ 已通过 `agy plugin install` 安装成功。")
        else:
            print("  ! CLI 直接安装返回提示，自动切换为目录直装模式...")

    if not installed_via_cli:
        if HERE.resolve() == target_dir:
            print(f"[1/3] 当前目录已是全局插件目录 {target_dir}，跳过自覆盖复制。")
        else:
            print(f"[1/3] 正在复制插件文件至 {target_dir} ...")
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            if target_dir.exists():
                shutil.rmtree(target_dir)
            shutil.copytree(HERE, target_dir, ignore=IGNORE_PATTERNS)

    _bind_python_in_plugin_mcp(target_dir)
    print(f"  ✓ 已自动绑定本机 Python 解释器至插件 mcp_config.json: {sys.executable}")

    if sync_global_rules:
        global_agents_md = Path.home() / ".gemini" / "AGENTS.md"
        rule_text = (target_dir / "rules" / "AGENTS.md").read_text(encoding="utf-8")
        marker = "# 总包蜂群通用协作章程"
        legacy_marker = "# 总包公司蜂群协作章程"
        if global_agents_md.is_file():
            existing = global_agents_md.read_text(encoding="utf-8")
            if marker not in existing and legacy_marker not in existing:
                global_agents_md.write_text(existing.rstrip() + "\n\n" + rule_text, encoding="utf-8")
                print(f"[2/3] 已将总包公司章程追加至全局 {global_agents_md}")
            else:
                print(f"[2/3] 全局 {global_agents_md} 已包含总包公司章程，跳过重复追加。")
        else:
            global_agents_md.parent.mkdir(parents=True, exist_ok=True)
            global_agents_md.write_text(rule_text, encoding="utf-8")
            print(f"[2/3] 已写入全局规则 {global_agents_md}")
    else:
        print("[2/3] 插件内置 rules/AGENTS.md 已随插件自动生效（如需同步写入 ~/.gemini/AGENTS.md 可加 --sync-global-rules）。")

    # Self-test MCP server
    server_py = target_dir / "server" / "mcp_server.py"
    chk = subprocess.run([sys.executable, str(server_py), "--self-test"], capture_output=True, text=True, check=False)
    if chk.returncode == 0:
        print(f"[3/3] 服务端自检通过: {chk.stdout.strip()}")
    else:
        print(f"[3/3] 服务端自检返回异常: {chk.stderr}")

    print("\n🎉 安装完成！重启或刷新 Antigravity 后：")
    print("  1. 直接对 Gemini 说：『打开蜂群控制台』，即可唤起深空工业风实时控制面板。")
    print("  2. 随时可在控制台接入 OAuth（含 Copy Link）或官方/第三方 API，并一键切换混合/原生蜂群。")


def init_project_state(project_dir: str) -> None:
    proj = Path(project_dir).expanduser().resolve()
    docs_dir = proj / "docs"
    docs_dir.mkdir(parents=True, exist_ok=True)
    dst = docs_dir / "STATE.md"
    if dst.exists():
        print(f"目标项目已存在 {dst}，未覆盖。")
        return
    shutil.copy2(HERE / "templates" / "STATE.md", dst)
    print(f"✓ 已在项目初始化唯一状态账本: {dst}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Swarm Company Hub 一键部署工具")
    parser.add_argument("--disable-codex", action="store_true", help="将初始默认状态设为『关闭外部 Codex（纯 Antigravity 原生蜂群）』")
    parser.add_argument("--sync-global-rules", action="store_true", help="同时将总章程写入 ~/.gemini/AGENTS.md")
    parser.add_argument("--init-state", type=str, default="", help="在指定项目目录生成 docs/STATE.md 初始账本")
    parser.add_argument("--preview", action="store_true", help="启动本地浏览器独立控制台 http://127.0.0.1:8765")
    parser.add_argument("--port", type=int, default=8765, help="独立控制台端口（默认 8765）")
    parser.add_argument("--lan", action="store_true", help="独立预览模式下监听 0.0.0.0，允许同局域网副屏 / iPad 访问")
    parser.add_argument("--read-only-lan", action="store_true", help="与 --lan 联用，局域网远端客户端仅允许只读监工（写操作返回 403）")
    args = parser.parse_args()
    if args.preview and not (1 <= args.port <= 65535):
        print("--port 端口必须为 1 到 65535 之间的整数", file=sys.stderr)
        sys.exit(2)

    if args.init_state:
        init_project_state(args.init_state)
        return

    if args.preview:
        server_py = HERE / "server" / "mcp_server.py"
        command = [sys.executable, str(server_py), "--standalone-http", str(args.port)]
        if args.lan:
            command.append("--lan")
        if args.read_only_lan:
            command.append("--read-only-lan")
        if os.name == "nt":
            raise SystemExit(subprocess.run(command, check=False).returncode)
        os.execv(sys.executable, command)
        return

    ensure_initial_mode(codex_enabled=not args.disable_codex)
    install_plugin_globally(sync_global_rules=args.sync_global_rules)


if __name__ == "__main__":
    main()
