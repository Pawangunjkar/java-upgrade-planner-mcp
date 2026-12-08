"""
Isolated repository work-copy management under UPGRADE_WORK_DIR.

Author: Pawan Gunjkar (pawangunjkar@gmail.com)

The user's repository is never modified. Maven and OpenRewrite always run on a
filtered copy inside UPGRADE_WORK_DIR/<job-id>/repo identified by a marker file.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from java_upgrade_planner_mcp.safety import SafetyError, resolve_allowed

if TYPE_CHECKING:
    from java_upgrade_planner_mcp.context import UpgradeContext

MARKER_FILENAME = ".java-upgrade-planner-workcopy"
MAX_WORKCOPY_FILES = 50_000
MAX_WORKCOPY_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB

_SKIP_DIRS = frozenset({
    ".git",
    "target",
    "build",
    "out",
    "node_modules",
    ".idea",
    ".gradle",
})


@dataclass(frozen=True)
class WorkCopy:
    """Metadata for a created repository copy."""

    job_id: str
    job_dir: Path
    repo_dir: Path
    marker_file: Path
    source_repo: Path
    files_copied: int
    bytes_copied: int


def _is_within_dir(candidate: Path, base: Path) -> bool:
    try:
        candidate.resolve().relative_to(base.resolve())
        return True
    except (OSError, ValueError):
        return False


def _should_skip_jar(rel_posix: str) -> bool:
    low = rel_posix.lower()
    if low.endswith(".class"):
        return True
    if low.endswith(".jar"):
        return not (low.startswith(".mvn/wrapper/") or "/.mvn/wrapper/" in low)
    return False


def _format_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 ** 3):.2f} GB"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def _top_folder_summary(folder_bytes: dict[str, int], folder_counts: dict[str, int]) -> str:
    ranked = sorted(
        folder_bytes.keys(),
        key=lambda k: (-folder_bytes[k], -folder_counts.get(k, 0), k),
    )[:5]
    parts = [f"{name}/ ({folder_counts.get(name, 0):,} files, {_format_size(folder_bytes[name])})" for name in ranked]
    return ", ".join(parts) if parts else "(root)"


def create_workcopy(
    repo_path: str | Path,
    job_id: str,
    ctx: "UpgradeContext",
    *,
    max_files: int = MAX_WORKCOPY_FILES,
    max_bytes: int = MAX_WORKCOPY_BYTES,
) -> WorkCopy:
    """Copy `repo_path` into `UPGRADE_WORK_DIR/<job_id>/repo`, enforcing limits and marker safety."""
    source_root = resolve_allowed(repo_path, ctx.settings.allowed_roots)
    if not source_root.is_dir():
        raise SafetyError(f"❌ Repository path is not a directory: {source_root}")

    is_junction = getattr(os.path, "isjunction", lambda _p: False)

    to_copy: list[tuple[Path, Path, int]] = []  # (src, rel_path, size)
    total_bytes = 0
    folder_bytes: dict[str, int] = {}
    folder_counts: dict[str, int] = {}

    for dirpath, dirnames, filenames in os.walk(source_root, followlinks=False):
        cur_dir = Path(dirpath)
        if not _is_within_dir(cur_dir, source_root):
            dirnames[:] = []
            continue

        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in _SKIP_DIRS:
                continue
            dpath = cur_dir / d
            if dpath.is_symlink() or is_junction(str(dpath)):
                if not _is_within_dir(dpath, source_root):
                    continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = cur_dir / fname
            if fpath.is_symlink() and not _is_within_dir(fpath, source_root):
                continue
            rel = fpath.relative_to(source_root)
            rel_posix = rel.as_posix()
            if _should_skip_jar(rel_posix):
                continue

            try:
                fsize = fpath.stat().st_size
            except OSError:
                continue

            top_key = rel.parts[0] if len(rel.parts) > 1 else "."
            folder_bytes[top_key] = folder_bytes.get(top_key, 0) + fsize
            folder_counts[top_key] = folder_counts.get(top_key, 0) + 1
            total_bytes += fsize
            to_copy.append((fpath, rel, fsize))

            if len(to_copy) > max_files:
                raise SafetyError(
                    f"❌ Refusing to copy repository '{source_root}': file count exceeded {max_files:,} limit. "
                    f"Biggest folders: {_top_folder_summary(folder_bytes, folder_counts)}."
                )
            if total_bytes > max_bytes:
                raise SafetyError(
                    f"❌ Refusing to copy repository '{source_root}': size exceeded {_format_size(max_bytes)} limit. "
                    f"Biggest folders: {_top_folder_summary(folder_bytes, folder_counts)}."
                )

    work_dir = ctx.settings.work_dir
    work_dir.mkdir(parents=True, exist_ok=True)
    job_dir = (work_dir / job_id).resolve()
    repo_dir = job_dir / "repo"
    if job_dir.exists():
        raise SafetyError(f"❌ Work-copy folder already exists: {job_dir}")

    repo_dir.mkdir(parents=True, exist_ok=True)
    marker_file = job_dir / MARKER_FILENAME
    marker_payload = {
        "job_id": job_id,
        "source_repo": str(source_root),
        "created_utc": datetime.now(tz=timezone.utc).isoformat(),
    }
    marker_file.write_text(json.dumps(marker_payload, indent=2), encoding="utf-8")

    for src, rel, _ in to_copy:
        dst = repo_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    cleanup_old_workcopies(ctx, keep=ctx.settings.keep_workcopies, protected_job_ids={job_id})

    return WorkCopy(
        job_id=job_id,
        job_dir=job_dir,
        repo_dir=repo_dir,
        marker_file=marker_file,
        source_repo=source_root,
        files_copied=len(to_copy),
        bytes_copied=total_bytes,
    )


def cleanup_old_workcopies(
    ctx: "UpgradeContext",
    *,
    keep: Optional[int] = None,
    protected_job_ids: Optional[set[str]] = None,
) -> list[Path]:
    """Delete oldest marked work-copy folders beyond `keep`. Never touches unmarked folders."""
    work_dir = ctx.settings.work_dir
    if not work_dir.exists():
        return []

    limit = keep if keep is not None else ctx.settings.keep_workcopies
    protected = protected_job_ids or set()
    marked: list[tuple[float, Path]] = []

    for child in work_dir.iterdir():
        if not child.is_dir():
            continue
        marker = child / MARKER_FILENAME
        if not marker.is_file():
            continue
        if child.name in protected:
            continue
        try:
            mtime = marker.stat().st_mtime
        except OSError:
            mtime = 0.0
        marked.append((mtime, child))

    # Sort newest first so we keep the newest `limit` copies (accounting for protected ones too)
    marked.sort(key=lambda item: -item[0])
    available_slots = max(0, limit - len([p for p in protected if (work_dir / p / MARKER_FILENAME).is_file()]))
    to_delete = [path for _, path in marked[available_slots:]]

    deleted: list[Path] = []
    for path in to_delete:
        try:
            shutil.rmtree(path, ignore_errors=False)
            deleted.append(path)
        except OSError:
            pass
    return deleted
