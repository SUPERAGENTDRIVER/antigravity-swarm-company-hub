#!/usr/bin/env python3
"""
Package `swarm-company-hub` into a clean, portable, privacy-safe ZIP release archive.
- Excludes `.git/`, `__pycache__/`, `*.pyc`, temporary files, and any runtime user data.
- Rewrites `mcp_config.json` inside the archive to use portable `"python"` (auto-bound by `install.py`
  to the target machine's exact `sys.executable` on install) without touching the local installed copy.
- Sanitizes machine-specific paths in `docs/STATE.md` inside the archive.
- Runs `ui/build.py` and Python bytecode syntax checks before packaging.
"""

from __future__ import annotations

import argparse
import json
import py_compile
import re
import subprocess
import sys
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "dist", "build", "node_modules"}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".zip", ".log", ".tmp", ".bak"}
USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\`\s]+\\\.gemini\\config\\plugins\\swarm-company-hub")


def _load_version() -> str:
    manifest = json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))
    return str(manifest.get("version") or "1.0.0")


def _preflight_checks() -> None:
    # 1. Rebuild & verify frontend bundle
    build_py = ROOT / "ui" / "build.py"
    subprocess.run([sys.executable, str(build_py)], check=True)

    # 2. Syntax-check all Python files (in-memory without writing .pyc into repo)
    for py_file in sorted(ROOT.rglob("*.py")):
        if any(part in EXCLUDE_DIRS for part in py_file.parts):
            continue
        source = py_file.read_text(encoding="utf-8")
        compile(source, str(py_file), "exec")


def _portable_mcp_config() -> bytes:
    cfg = json.loads((ROOT / "mcp_config.json").read_text(encoding="utf-8"))
    servers = cfg.get("mcpServers")
    if isinstance(servers, dict) and isinstance(servers.get("gpt-swarm-hub"), dict):
        servers["gpt-swarm-hub"]["command"] = "python"
    return (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _sanitized_state_md() -> bytes:
    text = (ROOT / "docs" / "STATE.md").read_text(encoding="utf-8")
    text = USER_PATH_RE.sub("~/.gemini/config/plugins/swarm-company-hub", text)
    return text.encode("utf-8")


def build_archive(output_path: Path) -> int:
    _preflight_checks()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    top_folder = "swarm-company-hub"
    count = 0

    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for fp in sorted(ROOT.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(ROOT)
            if any(part in EXCLUDE_DIRS for part in rel.parts):
                continue
            if fp.suffix.lower() in EXCLUDE_SUFFIXES:
                continue

            arcname = f"{top_folder}/{rel.as_posix()}"
            if rel.as_posix() == "mcp_config.json":
                zf.writestr(arcname, _portable_mcp_config())
            elif rel.as_posix() == "docs/STATE.md":
                zf.writestr(arcname, _sanitized_state_md())
            else:
                zf.write(fp, arcname)
            count += 1

    return count


def main() -> None:
    version = _load_version()
    default_out = Path.home() / "Desktop" / f"swarm-company-hub-v{version}.zip"
    parser = argparse.ArgumentParser(description="Build portable release ZIP for swarm-company-hub")
    parser.add_argument("--output", "-o", type=str, default=str(default_out), help="Output ZIP path")
    args = parser.parse_args()

    out_path = Path(args.output).expanduser().resolve()
    file_count = build_archive(out_path)
    size_kb = out_path.stat().st_size / 1024.0
    print(f"PACKAGED_OK: {out_path} ({file_count} files, {size_kb:.1f} KB)")


if __name__ == "__main__":
    main()
