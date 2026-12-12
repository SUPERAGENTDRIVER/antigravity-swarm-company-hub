#!/usr/bin/env python3
"""
File Territory Mutex Lock & Workspace Diff Boundary Auditor.

Prevents concurrent worker agents (either GPT/Codex workers or native Antigravity
subagents) from overwriting each other's files or corrupting the single-writer
project state ledger (docs/STATE.md).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union


PROTECTED_PM_ONLY_FILENAMES = {
    "state.md",
    "project_state.md",
    "agents.md",
    "gemini.md",
}
DELETED_SENTINEL = "__DELETED__"

_Snapshot = Dict[str, Optional[str]]
_LegacyBaseline = Tuple[bool, _Snapshot, _Snapshot]
_Baseline = Tuple[bool, _Snapshot, _Snapshot, int]


def resolve_workspace_directory(workspace_dir: object) -> Optional[Path]:
    if not isinstance(workspace_dir, str) or not workspace_dir.strip():
        return None
    try:
        workspace = Path(workspace_dir.strip()).expanduser().resolve()
        return workspace if workspace.is_dir() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _norm_rel_path(path_str: str) -> str:
    cleaned = path_str.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = cleaned.lstrip("/")
    return cleaned.rstrip("/") if cleaned != "" else "."


def _resolved_owned_path(workspace: Path, rel_path: str) -> str:
    """Resolve the existing prefix strictly, retaining any new path components."""
    target = workspace / rel_path
    parent = target
    while True:
        try:
            parent.lstat()
            break
        except FileNotFoundError:
            if parent == workspace:
                raise
            parent = parent.parent
    resolved = parent.resolve(strict=True).relative_to(workspace)
    return (resolved / target.relative_to(parent)).as_posix()


def _comparison_path(path_str: str) -> str:
    normalized = _norm_rel_path(path_str)
    return normalized.casefold() if os.name == "nt" else normalized


def _paths_overlap(a: str, b: str) -> bool:
    """Return True if relative file/directory paths a and b overlap."""
    na = _comparison_path(a)
    nb = _comparison_path(b)
    if na in (".", "*") or nb in (".", "*"):
        return True
    if na == nb:
        return True
    if na.startswith(nb + "/") or nb.startswith(na + "/"):
        return True
    return False


def _is_within_owned(rel_file: str, owned_paths: List[str]) -> bool:
    nf = _comparison_path(rel_file)
    for owned in owned_paths:
        no = _comparison_path(owned)
        if no in (".", "*"):
            return True
        if nf == no or nf.startswith(no + "/"):
            return True
    return False


def _is_protected_ledger(rel_path: str, state_doc_path: str) -> bool:
    np = _norm_rel_path(rel_path).lower()
    ns = _norm_rel_path(state_doc_path).lower()
    if np == ns:
        return True
    basename = np.rsplit("/", 1)[-1]
    return basename in PROTECTED_PM_ONLY_FILENAMES


def _file_fingerprint(full_path: Path) -> Optional[str]:
    try:
        if not full_path.exists() or full_path.is_dir():
            return None
        st = full_path.stat()
        if st.st_size > 5 * 1024 * 1024:
            return f"size:{st.st_size}:mtime:{st.st_mtime_ns}"
        h = hashlib.sha256()
        with full_path.open("rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


@dataclass
class TerritoryLockRecord:
    lock_id: str
    task_id: str
    worker_name: str
    engine: str  # "codex" | "native"
    workspace_dir: str
    owned_paths: List[str]
    state_doc_path: str
    acquired_at: float
    baseline_snapshots: Dict[str, Optional[str]] = field(default_factory=dict)
    protected_baselines: Dict[str, Optional[str]] = field(default_factory=dict)
    is_git_repo: bool = False


class TerritoryLockManager:
    """Thread-safe file territory lock table with persisted recovery state."""

    def __init__(self, storage_path: Path) -> None:
        self._storage_path = storage_path
        self._mutex = threading.RLock()
        self._locks: Dict[str, TerritoryLockRecord] = {}
        with self._mutex:
            self._generation = 0
            self._load()

    def _load(self) -> None:
        if not self._storage_path.exists():
            return
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
            self._generation = int(raw.get("generation") or 0)
            for lid, item in raw.get("locks", {}).items():
                if not isinstance(item, dict):
                    continue
                item.setdefault("protected_baselines", {})
                self._locks[lid] = TerritoryLockRecord(**item)
        except Exception:
            self._locks = {}

    def _sync_generation_from_disk(self) -> int:
        """Merge releases observed by other managers. Caller holds _mutex."""
        try:
            raw = json.loads(self._storage_path.read_text(encoding="utf-8"))
            disk_gen = int(raw.get("generation") or 0)
        except (OSError, ValueError, TypeError, AttributeError, OverflowError):
            return self._generation
        self._generation = max(self._generation, disk_gen)
        return self._generation

    def _save_after_release(self) -> None:
        self._sync_generation_from_disk()
        self._generation += 1
        self._save()

    def _save(self) -> None:
        try:
            self._storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "updated_at": time.time(),
                "generation": self._generation,
                "locks": {k: asdict(v) for k, v in self._locks.items()},
            }
            tmp = self._storage_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._storage_path)
        except OSError:
            pass

    @staticmethod
    def _scan_protected_files(workspace: Path, state_doc_path: str) -> Dict[str, Optional[str]]:
        """Capture direct disk fingerprints of protected ledger/rule files (even when Git clean)."""
        candidates = {
            _norm_rel_path(state_doc_path),
            "docs/STATE.md",
            "STATE.md",
            "AGENTS.md",
            "GEMINI.md",
            "rules/AGENTS.md",
        }
        out: Dict[str, Optional[str]] = {}
        for rel in sorted(candidates):
            if not rel or rel == ".":
                continue
            fp = _file_fingerprint(workspace / rel)
            if fp is not None:
                out[rel] = fp
        return out

    @staticmethod
    def _scan_git_dirty_state(workspace: Path) -> Optional[Dict[str, Optional[str]]]:
        """Return fingerprints of Git dirty/untracked files using `git --no-optional-locks -c core.quotePath=false status --porcelain -uall`.
        Uses `--no-optional-locks` to avoid `.git/index.lock` contention when 10+ concurrent workers
        audit territories simultaneously, disables octal path quoting for non-ASCII paths, records
        both old and new paths on renames, and stores `DELETED_SENTINEL` for deleted paths so they
        never compare equal to an absent clean baseline (`None`).
        Returns None only if the directory is not a Git repository or git consistently fails.
        """
        git_dir = workspace / ".git"
        if not git_dir.exists():
            return None
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for attempt in range(5):
            try:
                proc = subprocess.run(
                    ["git", "--no-optional-locks", "-c", "core.quotePath=false", "status", "--porcelain", "-uall"],
                    cwd=str(workspace),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    check=False,
                    creationflags=creationflags,
                )
                if proc.returncode == 0:
                    snapshots: Dict[str, Optional[str]] = {}
                    for line in proc.stdout.splitlines():
                        if len(line) < 4:
                            continue
                        raw_path = line[3:].strip()
                        paths_to_record: List[str] = []
                        if " -> " in raw_path:
                            old_p, new_p = raw_path.split(" -> ", 1)
                            paths_to_record.extend([old_p.strip(), new_p.strip()])
                        else:
                            paths_to_record.append(raw_path)
                        for p_item in paths_to_record:
                            norm = _norm_rel_path(p_item.strip('"'))
                            if not norm or norm == ".":
                                continue
                            fp = _file_fingerprint(workspace / norm)
                            snapshots[norm] = fp if fp is not None else DELETED_SENTINEL
                    return snapshots
            except Exception:
                pass
            if attempt < 4:
                time.sleep(0.15 * (attempt + 1))
        return None

    @staticmethod
    def _scan_workspace_state(
        workspace: Path,
        force_git_only: bool = False,
    ) -> Tuple[bool, Optional[Dict[str, Optional[str]]]]:
        """Capture fingerprints of dirty/untracked files (Git) or regular workspace files (non-Git)."""
        snapshots: Dict[str, Optional[str]] = {}
        if not workspace.exists():
            return False, snapshots

        git_snap = TerritoryLockManager._scan_git_dirty_state(workspace)
        if git_snap is not None:
            return True, git_snap
        if force_git_only:
            # Never mix a Git baseline with a non-Git os.walk snapshot or pretend all dirty files were deleted!
            return True, None

        # Fallback for non-Git directories: fingerprint regular files (excluding heavy dirs)
        skip_dirs = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", ".next"}
        count = 0
        for root, dirs, files in os.walk(workspace):
            dirs[:] = [d for d in dirs if d not in skip_dirs]
            for fn in files:
                count += 1
                if count > 4000:
                    break
                full = Path(root) / fn
                rel = _norm_rel_path(str(full.relative_to(workspace)))
                snapshots[rel] = _file_fingerprint(full)
            if count > 4000:
                break
        return False, snapshots

    def capture_workspace_baseline(
        self,
        workspace_dir: str,
        state_doc_path: str = "docs/STATE.md",
    ) -> Tuple[bool, str, Optional[_Baseline]]:
        """Capture workspace file baseline once (can be shared across a parallel batch).
        For Git repositories (`.git` exists), NEVER falls back to `os.walk` or an empty `{}` baseline.
        """
        # A release during the scan must invalidate this snapshot for later reuse.
        with self._mutex:
            gen = self._sync_generation_from_disk()
        ws_path = Path(workspace_dir).expanduser().resolve()
        has_git = (ws_path / ".git").exists()
        is_git, baseline = self._scan_workspace_state(ws_path, force_git_only=has_git)
        if has_git and baseline is None:
            return (
                False,
                "Git 仓库状态扫描失败（可能存在外部索引锁竞争或 git 命令异常），已拒绝降级或空基线加锁以防误报越界，请稍后重试。",
                None,
            )
        if baseline is None:
            baseline = {}
        protected_baselines = self._scan_protected_files(ws_path, state_doc_path)
        return True, "ok", (is_git, baseline, protected_baselines, gen)

    def acquire_lock(
        self,
        task_id: str,
        worker_name: str,
        engine: str,
        workspace_dir: str,
        owned_paths: List[str],
        state_doc_path: str = "docs/STATE.md",
        shared_baseline: Optional[Union[_LegacyBaseline, _Baseline]] = None,
    ) -> Tuple[bool, str, Optional[TerritoryLockRecord]]:
        workspace = resolve_workspace_directory(workspace_dir)
        if workspace is None:
            return False, f"目标工作区目录不存在或为空: '{workspace_dir}'", None
        if not isinstance(owned_paths, list) or not all(isinstance(p, str) for p in owned_paths):
            return False, "owned_paths 必须为字符串数组", None
        ws_resolved = str(workspace)
        cleaned_paths: List[str] = []
        for raw in owned_paths:
            raw = raw.strip()
            if not raw:
                continue
            parts = raw.replace("\\", "/").split("/")
            if (
                raw.startswith(("/", "\\"))
                or ":" in raw
                or Path(raw).is_absolute()
                or ".." in parts
                or (os.name == "nt" and any(part != "." and part.endswith((" ", ".")) for part in parts))
            ):
                return False, f"领地路径必须是工作区内的安全相对路径: '{raw}'", None
            p = Path(_norm_rel_path(raw)).as_posix()
            if p in (".", "*"):
                return (
                    False,
                    "禁止将整个项目根目录（'.' 或 '*'）锁给单个工蜂；请按模块目录或具体文件拆分领地。",
                    None,
                )
            try:
                resolved = _resolved_owned_path(workspace, p)
            except (OSError, RuntimeError, ValueError):
                return False, f"领地路径无法解析或超出工作区: '{p}'", None
            if resolved == ".":
                return False, f"禁止通过别名锁定整个项目根目录: '{p}'", None
            if _is_protected_ledger(p, state_doc_path) or _is_protected_ledger(resolved, state_doc_path):
                return (
                    False,
                    f"领地违规：'{p}' 属于总指挥唯一写入的状态账本或全局规则文件，工蜂与 IQC 仅允许只读访问。",
                    None,
                )
            cleaned_paths.append(p)
        if not cleaned_paths:
            return (
                False,
                "必须为工蜂显式指定专属可写文件或目录列表（owned_paths 不能为空），禁止无边界全局撒网写文件。",
                None,
            )

        with self._mutex:
            for existing in self._locks.values():
                if existing.workspace_dir != ws_resolved:
                    continue
                if existing.task_id == task_id:
                    continue
                for p_new in cleaned_paths:
                    for p_old in existing.owned_paths:
                        if _paths_overlap(p_new, p_old):
                            return (
                                False,
                                (
                                    f"文件领地冲突：'{p_new}' 与正在运行的工蜂 '{existing.worker_name}' "
                                    f"(任务 {existing.task_id}, 持有 '{p_old}') 重叠，已拦截以防互相覆盖。"
                                ),
                                None,
                            )

            if shared_baseline is not None and len(shared_baseline) == 4:
                if self._sync_generation_from_disk() != shared_baseline[3]:
                    shared_baseline = None
            if shared_baseline is not None:
                is_git, base_map, prot_map = shared_baseline[:3]
                baseline = dict(base_map)
                protected_baselines = dict(prot_map)
            else:
                ok_snap, snap_err, captured = self.capture_workspace_baseline(ws_resolved, state_doc_path)
                if not ok_snap or captured is None:
                    return False, snap_err, None
                is_git, baseline, protected_baselines, _ = captured
            # A fresh scan can take time, and legacy tuples carry no generation.
            if shared_baseline is None or len(shared_baseline) == 3:
                self._sync_generation_from_disk()
            lock_id = f"lock-{task_id}"
            record = TerritoryLockRecord(
                lock_id=lock_id,
                task_id=task_id,
                worker_name=worker_name,
                engine=engine,
                workspace_dir=ws_resolved,
                owned_paths=cleaned_paths,
                state_doc_path=_norm_rel_path(state_doc_path),
                acquired_at=time.time(),
                baseline_snapshots=baseline,
                protected_baselines=protected_baselines,
                is_git_repo=is_git,
            )
            self._locks[lock_id] = record
            self._save()
            return True, "领地锁定成功", record

    def audit_and_release(
        self,
        task_id: str,
        keep_lock: bool = False,
    ) -> Dict[str, object]:
        lock_id = f"lock-{task_id}"
        with self._mutex:
            record = self._locks.get(lock_id)
            if not record:
                return {
                    "found": False,
                    "changed_files": [],
                    "sibling_touched": [],
                    "boundary_violations": [],
                    "ledger_tampered": False,
                    "released": False,
                }

            ws = Path(record.workspace_dir)
            _, after = self._scan_workspace_state(ws, force_git_only=record.is_git_repo)
            audit_degraded = False
            audit_warning = ""
            degraded_protected_changed: Set[str] = set()

            if after is None:
                # Git status persistently failed: enter explicit degraded audit mode.
                # Verify protected ledger files and owned paths directly, detect deletions,
                # and surface `audit_degraded=True` so callers never silently treat an unverified
                # workspace as clean.
                audit_degraded = True
                audit_warning = (
                    "git status 连续失败，领地审计已降级为受保护账本与专属领地局部核验，"
                    "无法保证领地外其他文件未被改动，请人工执行 git status 确认。"
                )
                after = dict(record.baseline_snapshots)

                # 1. Detect deletions of previously dirty files inside owned_paths
                for rel in list(record.baseline_snapshots.keys()):
                    if _is_within_owned(rel, record.owned_paths):
                        fp = _file_fingerprint(ws / rel)
                        after[rel] = fp if fp is not None else DELETED_SENTINEL

                # 2. Scan currently existing files inside owned_paths
                for owned in record.owned_paths:
                    target = ws / owned
                    if target.is_file():
                        after[owned] = _file_fingerprint(target)
                    elif target.is_dir():
                        for fp_path in target.rglob("*"):
                            if fp_path.is_file():
                                rel_fp = _norm_rel_path(str(fp_path.relative_to(ws)))
                                after[rel_fp] = _file_fingerprint(fp_path)

                # 3. Directly verify all protected ledger/rule files against acquire-time fingerprints
                current_protected = self._scan_protected_files(ws, record.state_doc_path)
                for p_rel in set(record.protected_baselines.keys()) | set(current_protected.keys()):
                    if record.protected_baselines.get(p_rel) != current_protected.get(p_rel):
                        degraded_protected_changed.add(p_rel)

            # Collect territories legitimately owned by sibling concurrent locks in the same workspace
            sibling_owned: List[str] = []
            for other_lid, other in self._locks.items():
                if other_lid == lock_id:
                    continue
                if other.workspace_dir == record.workspace_dir:
                    sibling_owned.extend(other.owned_paths)

            changed: Set[str] = set(degraded_protected_changed)
            all_keys = set(record.baseline_snapshots.keys()) | set(after.keys())
            for rel in all_keys:
                if record.baseline_snapshots.get(rel) != after.get(rel):
                    changed.add(rel)

            changed_sorted = sorted(changed)
            reported_changed: List[str] = []
            sibling_touched: List[str] = []
            violations: List[str] = []
            ledger_tampered = False

            for rel in changed_sorted:
                if _is_protected_ledger(rel, record.state_doc_path):
                    reported_changed.append(rel)
                    ledger_tampered = True
                    violations.append(rel)
                elif _is_within_owned(rel, record.owned_paths):
                    reported_changed.append(rel)
                elif sibling_owned and _is_within_owned(rel, sibling_owned):
                    sibling_touched.append(rel)
                else:
                    reported_changed.append(rel)
                    violations.append(rel)

            if not keep_lock:
                # Sync this worker's legitimate owned changes into active sibling locks' baselines
                # so sibling workers finishing later don't false-flag our valid edits as their violations,
                # while still catching if a sibling actually tampers with our files afterwards.
                for other_lid, other in self._locks.items():
                    if other_lid == lock_id or other.workspace_dir != record.workspace_dir:
                        continue
                    for rel in changed_sorted:
                        if _is_within_owned(rel, record.owned_paths) and not _is_protected_ledger(rel, record.state_doc_path):
                            other.baseline_snapshots[rel] = after.get(rel)
                self._locks.pop(lock_id, None)
                self._save_after_release()

            return {
                "found": True,
                "lock_id": lock_id,
                "task_id": record.task_id,
                "worker_name": record.worker_name,
                "owned_paths": record.owned_paths,
                "changed_files": reported_changed,
                "sibling_touched": sibling_touched,
                "boundary_violations": violations,
                "ledger_tampered": ledger_tampered,
                "audit_degraded": audit_degraded,
                "audit_warning": audit_warning,
                "released": not keep_lock,
            }

    def force_release(self, lock_id_or_task_id: str) -> bool:
        with self._mutex:
            lock_id = lock_id_or_task_id
            if lock_id not in self._locks:
                lock_id = f"lock-{lock_id_or_task_id}"
            if self._locks.pop(lock_id, None) is None:
                return False
            self._save_after_release()
            return True

    def clear_all_locks(self) -> int:
        with self._mutex:
            count = len(self._locks)
            if count:
                self._locks.clear()
                self._save_after_release()
            return count

    def list_locks(self) -> List[Dict[str, object]]:
        with self._mutex:
            now = time.time()
            out = []
            for rec in sorted(self._locks.values(), key=lambda r: r.acquired_at, reverse=True):
                d = asdict(rec)
                d.pop("baseline_snapshots", None)
                d.pop("protected_baselines", None)
                d["held_seconds"] = round(max(0.0, now - rec.acquired_at), 1)
                out.append(d)
            return out
