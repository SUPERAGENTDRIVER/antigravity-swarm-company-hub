"""Shared plugin configuration, runtime metadata, and argument validation."""

import json
import os
import stat
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional


PLUGIN_ROOT: Path = Path(__file__).resolve().parent.parent
SERVER_BOOT_TS: float = time.time()


def _read_plugin_version() -> str:
    try:
        manifest = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "0.0.0"

    version = manifest.get("version") if isinstance(manifest, dict) else None
    return version if isinstance(version, str) else "0.0.0"


def _latest_code_mtime() -> float:
    server_dir = PLUGIN_ROOT / "server"
    if not server_dir.is_dir():
        return 0.0
    python_files = (
        path for path in server_dir.rglob("*.py")
        if "__pycache__" not in path.relative_to(server_dir).parts
    )
    latest_mtime = 0.0
    for path in python_files:
        try:
            file_stat = path.stat()
        except OSError:
            continue
        if stat.S_ISREG(file_stat.st_mode):
            latest_mtime = max(latest_mtime, file_stat.st_mtime)
    return latest_mtime


def _ui_bundle_mtime() -> float:
    bundle = PLUGIN_ROOT / "ui" / "console.html"
    try:
        file_stat = bundle.stat()
    except OSError:
        return 0.0
    return float(file_stat.st_mtime) if stat.S_ISREG(file_stat.st_mode) else 0.0


PLUGIN_VERSION: str = _read_plugin_version()
BOOT_CODE_MTIME: float = _latest_code_mtime()
_code_mtime_cache: Optional[tuple[float, float]] = None


def resolve_data_dir() -> Path:
    raw = os.environ.get("SWARM_DATA_DIR", "").strip()
    if raw and "${" not in raw:
        return Path(raw).expanduser().resolve()

    gemini_dir = Path.home() / ".gemini"
    plugin_data_dir = gemini_dir / "antigravity" / "plugin_data"
    if plugin_data_dir.is_dir():
        return (plugin_data_dir / "swarm-company-hub").resolve()
    return (gemini_dir / "swarm-company-data").resolve()


def get_server_runtime_meta(force_refresh: bool = False) -> Dict[str, Any]:
    global _code_mtime_cache

    now = time.monotonic()
    cached = _code_mtime_cache
    if force_refresh or cached is None or now - cached[0] >= 2.0:
        cached = (now, _latest_code_mtime())
        _code_mtime_cache = cached
    latest_code_mtime = cached[1]
    stale_backend = bool(latest_code_mtime > BOOT_CODE_MTIME + 0.5)

    return {
        "version": PLUGIN_VERSION,
        "boot_ts": SERVER_BOOT_TS,
        "boot_time_str": datetime.fromtimestamp(SERVER_BOOT_TS).strftime("%H:%M:%S"),
        "boot_code_mtime": BOOT_CODE_MTIME,
        "latest_code_mtime": latest_code_mtime,
        "stale_process": stale_backend,
        "stale_backend": stale_backend,
        "ui_mtime": _ui_bundle_mtime(),
    }


def make_error(code: str, msg: str, **extra: Any) -> Dict[str, Any]:
    return {"ok": False, "error_code": code, "error": msg, **extra}


def validate_known_keys(
    payload: Any, allowed: Iterable[str], ctx: str = "参数"
) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return make_error("INVALID_ARGUMENT", f"{ctx} 必须为 JSON 对象")

    unknown = sorted(set(payload.keys()) - set(allowed))
    if unknown:
        return make_error(
            "INVALID_ARGUMENT", f"{ctx} 包含未知参数: {', '.join(str(k) for k in unknown)}"
        )
    return None


def validate_enum(val: Any, allowed: Iterable[str], name: str) -> Optional[Dict[str, Any]]:
    allowed_set = set(allowed)
    if not isinstance(val, str) or val not in allowed_set:
        return make_error(
            "INVALID_ARGUMENT", f"非法 {name}: '{val}'（允许值: {', '.join(sorted(allowed_set))}）"
        )
    return None
