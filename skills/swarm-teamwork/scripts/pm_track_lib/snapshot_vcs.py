"""Snapshot-based file change tracking and frozen-path checks for non-Git projects."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .storage import (
    atomic_write_text,
    compute_file_sha256,
    normalize_path,
    path_matches_scope,
    sanitize_filename_part,
    utc_now,
)

__all__ = [
    "SNAPSHOT_SKIP_DIRS",
    "capture_repo_snapshot",
    "get_task_snapshot_path",
    "save_task_pre_snapshot",
    "diff_task_snapshot",
    "find_frozen_violations",
]

SNAPSHOT_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".venv",
        "venv",
        "node_modules",
    }
)


def capture_repo_snapshot(
    repo_dir: Path,
    *,
    artifact_dir: Path | None = None,
    denied_paths: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Walk repo_dir and return a normalized path map of file sizes and SHA-256 digests."""
    root = repo_dir.resolve()
    art_root = artifact_dir.resolve() if artifact_dir is not None else None
    prune_art_root = (
        art_root
        if art_root is not None and art_root != root and art_root.is_relative_to(root)
        else None
    )

    rel_denied: list[str] = []
    abs_denied: list[Path] = []
    for raw_dp in denied_paths or []:
        if not isinstance(raw_dp, str) or not raw_dp.strip():
            continue
        dp = raw_dp.strip()
        dp_path = Path(dp)
        if dp_path.is_absolute():
            try:
                abs_denied.append(dp_path.resolve())
            except OSError:
                continue
        else:
            norm_dp = normalize_path(dp)
            if norm_dp:
                rel_denied.append(norm_dp)

    files: dict[str, dict[str, Any]] = {}
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        cur = Path(dirpath)
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in SNAPSHOT_SKIP_DIRS:
                continue
            dpath = cur / d
            if dpath.is_symlink():
                continue
            try:
                d_resolved = dpath.resolve()
            except OSError:
                continue
            if prune_art_root is not None and (
                d_resolved == prune_art_root or d_resolved.is_relative_to(prune_art_root)
            ):
                continue
            rel_dir = normalize_path(dpath.relative_to(root).as_posix())
            if rel_dir and any(path_matches_scope(rel_dir, sc) for sc in rel_denied):
                continue
            if abs_denied and any(
                d_resolved == ad or d_resolved.is_relative_to(ad) for ad in abs_denied
            ):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = cur / fname
            if fpath.is_symlink():
                continue
            if fpath.suffix.lower() in (".pyc", ".pyo"):
                continue
            if not fpath.is_file():
                continue
            rel_posix = normalize_path(fpath.relative_to(root).as_posix())
            if not rel_posix:
                continue
            if any(path_matches_scope(rel_posix, sc) for sc in rel_denied):
                continue
            if abs_denied:
                try:
                    f_resolved = fpath.resolve()
                except OSError:
                    continue
                if any(f_resolved == ad or f_resolved.is_relative_to(ad) for ad in abs_denied):
                    continue
            try:
                st = fpath.stat()
                digest = compute_file_sha256(fpath)
            except OSError:
                continue
            files[rel_posix] = {"size": st.st_size, "sha256": digest}

    return files


def get_task_snapshot_path(state_path: Path, task_id: str) -> Path:
    """Return the pre-task snapshot manifest path for task_id."""
    return state_path.resolve().parent / "snapshots" / f"{sanitize_filename_part(task_id)}-pre.json"


def save_task_pre_snapshot(
    state_path: Path, data: dict[str, Any], task_id: str
) -> Path | None:
    """Capture and persist a pre-task snapshot manifest when vcs is set to snapshot."""
    vcs = str(data.get("vcs") or "git").strip().lower()
    raw_repo = str(data.get("repo_dir") or "").strip()
    if vcs != "snapshot" or not raw_repo:
        return None
    repo_path = Path(raw_repo)
    if not repo_path.is_dir():
        raise OSError(f"Repository directory does not exist: {repo_path}")

    raw_denied = data.get("denied_paths")
    denied_list = (
        [str(p) for p in raw_denied if isinstance(p, str) and p.strip()]
        if isinstance(raw_denied, list)
        else None
    )
    files = capture_repo_snapshot(
        repo_path,
        artifact_dir=state_path.resolve().parent,
        denied_paths=denied_list,
    )
    snap_path = get_task_snapshot_path(state_path, task_id)
    payload = {
        "task": task_id,
        "repo_dir": repo_path.resolve().as_posix(),
        "captured_at": utc_now(),
        "files": files,
    }
    atomic_write_text(snap_path, json.dumps(payload, indent=2, sort_keys=False) + "\n")
    return snap_path


def diff_task_snapshot(
    pre_manifest_path: Path,
    repo_dir: Path,
    *,
    artifact_dir: Path | None = None,
    denied_paths: list[str] | None = None,
) -> list[str]:
    """Return sorted repo-relative paths added, removed, or modified since pre_manifest_path."""
    payload = json.loads(pre_manifest_path.read_text(encoding="utf-8"))
    raw_pre = payload.get("files", {}) if isinstance(payload, dict) else {}
    pre_files: dict[str, Any] = raw_pre if isinstance(raw_pre, dict) else {}
    cur_files = capture_repo_snapshot(
        repo_dir,
        artifact_dir=artifact_dir,
        denied_paths=denied_paths,
    )

    changed: list[str] = []
    for path_key in sorted(set(pre_files.keys()) | set(cur_files.keys())):
        if path_key not in pre_files or path_key not in cur_files:
            changed.append(path_key)
            continue
        pre_entry = pre_files.get(path_key)
        cur_entry = cur_files.get(path_key)
        pre_sha = pre_entry.get("sha256") if isinstance(pre_entry, dict) else None
        cur_sha = cur_entry.get("sha256") if isinstance(cur_entry, dict) else None
        if pre_sha != cur_sha:
            changed.append(path_key)
    return changed


def find_frozen_violations(touched_paths: list[str], frozen_paths: list[str]) -> list[str]:
    """Return sorted unique normalized paths from touched_paths that match any frozen_paths scope."""
    frozen_clean = [
        norm
        for fp in (frozen_paths or [])
        if isinstance(fp, str) and str(fp).strip() and (norm := normalize_path(str(fp)))
    ]
    if not frozen_clean:
        return []
    hits: set[str] = set()
    for raw_p in touched_paths or []:
        norm_p = normalize_path(str(raw_p))
        if norm_p and any(path_matches_scope(norm_p, fp) for fp in frozen_clean):
            hits.add(norm_p)
    return sorted(hits)
