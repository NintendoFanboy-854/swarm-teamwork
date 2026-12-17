#!/usr/bin/env python3
"""Deterministic local runtime deployer for the swarm-teamwork plugin."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

sys.dont_write_bytecode = True

_IS_WINDOWS = os.name == "nt"

_RUNTIME_ROOT_FILES: tuple[str, ...] = (
    "plugin.json",
    "README.md",
    "README.zh-CN.md",
    "LICENSE",
    "hooks.json",
)
_RUNTIME_ROOT_DIRS: tuple[str, ...] = ("assets", "skills")
_EXCLUDED_DIR_NAMES = frozenset({"tests", "__pycache__", ".git", ".venv"})
_EXCLUDED_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db"})
_EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo"})
_DEV_ROOT_CANDIDATES: tuple[str, ...] = (
    ".git",
    ".gitignore",
    ".gitattributes",
    "AGENTS.md",
    "docs",
    "scripts",
    "skills/swarm-teamwork/scripts/tests",
)


def collect_runtime_bundle(repo_root: Path) -> list[str]:
    """Collect sorted POSIX relative paths belonging to the shipped runtime plugin bundle."""
    root = repo_root.resolve()
    collected: list[str] = []

    for fname in _RUNTIME_ROOT_FILES:
        fpath = root / fname
        if fpath.is_file() and not fpath.is_symlink():
            collected.append(fname)

    for dname in _RUNTIME_ROOT_DIRS:
        base_dir = root / dname
        if not base_dir.is_dir() or base_dir.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(base_dir, topdown=True, followlinks=False):
            cur = Path(dirpath)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in _EXCLUDED_DIR_NAMES and not (cur / d).is_symlink()
            )
            for fname in sorted(filenames):
                if fname in _EXCLUDED_FILE_NAMES:
                    continue
                fpath = cur / fname
                if fpath.is_symlink() or fpath.suffix.lower() in _EXCLUDED_SUFFIXES:
                    continue
                if not fpath.is_file():
                    continue
                rel = fpath.relative_to(root).as_posix()
                rel_parts = set(Path(rel).parts)
                if rel_parts & _EXCLUDED_DIR_NAMES:
                    continue
                collected.append(rel)

    return sorted(set(collected))


def verify_source_tree(repo_root: Path, *, run_tests: bool = True) -> dict[str, str]:
    """Validate manifest, shell wrapper line endings, unit tests, and bytecode cleanliness."""
    root = repo_root.resolve()
    manifest_path = root / "plugin.json"
    if not manifest_path.is_file():
        raise ValueError(f"Missing required plugin manifest: {manifest_path}")
    raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw_manifest, dict):
        raise ValueError("plugin.json must contain a JSON object.")
    name = str(raw_manifest.get("name") or "").strip()
    version = str(raw_manifest.get("version") or "").strip()
    if not name or not version:
        raise ValueError("plugin.json must define non-empty 'name' and 'version' fields.")

    sh_path = root / "skills" / "swarm-teamwork" / "scripts" / "run_guard.sh"
    if sh_path.is_file():
        if b"\r" in sh_path.read_bytes():
            raise ValueError(f"POSIX wrapper contains CR bytes (must be pure LF): {sh_path}")

    cmd_path = root / "skills" / "swarm-teamwork" / "scripts" / "run_guard.cmd"
    if cmd_path.is_file():
        cmd_bytes = cmd_path.read_bytes()
        if b"\n" in cmd_bytes.replace(b"\r\n", b""):
            raise ValueError(f"Windows wrapper contains bare LF bytes (must be pure CRLF): {cmd_path}")

    if run_tests:
        scripts_dir = root / "skills" / "swarm-teamwork" / "scripts"
        tests_dir = scripts_dir / "tests"
        if not tests_dir.is_dir():
            raise ValueError(f"Missing unit test directory: {tests_dir}")
        with tempfile.TemporaryDirectory(prefix="st_deploy_verify_") as tmp_dir:
            env = dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            env["SWARM_TEAMWORK_GUARDS_PATH"] = str(Path(tmp_dir) / "runtime-guards.json")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    str(tests_dir),
                    "-p",
                    "test_*.py",
                    "-t",
                    str(scripts_dir),
                ],
                cwd=str(root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(f"Pre-deploy unit tests failed (rc={proc.returncode}):\n{detail}")

        stray_bytecode: list[str] = []
        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            dirnames[:] = [d for d in dirnames if d != ".git"]
            cur = Path(dirpath)
            if "__pycache__" in dirnames:
                stray_bytecode.append((cur / "__pycache__").relative_to(root).as_posix())
            for fname in filenames:
                if Path(fname).suffix.lower() in _EXCLUDED_SUFFIXES:
                    stray_bytecode.append((cur / fname).relative_to(root).as_posix())
        if stray_bytecode:
            raise RuntimeError(
                f"Stray Python bytecode artifacts found in source tree: {', '.join(sorted(stray_bytecode))}"
            )

    return {"name": name, "version": version}


def compute_target_diff(
    repo_root: Path, rel_files: list[str], target_dir: Path
) -> tuple[list[str], list[str], list[str], int]:
    """Compare source runtime bundle against target_dir and return (add, update, prune, total_bytes)."""
    root = repo_root.resolve()
    would_add: list[str] = []
    would_update: list[str] = []
    total_bytes = 0
    expected_set = set(rel_files)

    for rel in rel_files:
        src_bytes = (root / rel).read_bytes()
        total_bytes += len(src_bytes)
        dst = target_dir / rel
        if not dst.is_file():
            would_add.append(rel)
        elif dst.read_bytes() != src_bytes:
            would_update.append(rel)

    would_prune: list[str] = []
    if target_dir.is_dir():
        for dirpath, dirnames, filenames in os.walk(target_dir, topdown=True, followlinks=False):
            cur = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if not (cur / d).is_symlink())
            for fname in sorted(filenames):
                fpath = cur / fname
                if fpath.is_symlink() or not fpath.is_file():
                    continue
                rel = fpath.relative_to(target_dir).as_posix()
                if rel not in expected_set:
                    would_prune.append(rel)

    return sorted(would_add), sorted(would_update), sorted(would_prune), total_bytes


def _sync_in_place(stage_dir: Path, rel_files: list[str], target: Path) -> None:
    """Update target in place via atomic per-file replacement when Windows locks directory rename."""
    target.mkdir(parents=True, exist_ok=True)
    expected_set = set(rel_files)
    pid = os.getpid()

    # Write payload files before root manifests (hooks.json, plugin.json) so hooks never see missing targets.
    ordered_files = sorted(
        rel_files,
        key=lambda rel: (1 if rel in _RUNTIME_ROOT_FILES else 0, rel),
    )
    for rel in ordered_files:
        src = stage_dir / rel
        dst = target / rel
        src_bytes = src.read_bytes()
        if dst.is_file() and not dst.is_symlink():
            try:
                if dst.read_bytes() == src_bytes:
                    continue
            except OSError:
                pass
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp_dst = dst.parent / f".{dst.name}.tmp.{pid}"
        try:
            tmp_dst.write_bytes(src_bytes)
            if dst.suffix.lower() == ".sh":
                try:
                    os.chmod(tmp_dst, 0o755)
                except OSError:
                    pass
            os.replace(tmp_dst, dst)
        finally:
            if tmp_dst.exists():
                try:
                    tmp_dst.unlink()
                except OSError:
                    pass

    # Prune obsolete files and empty directories bottom-up without touching the watched root directory.
    for dirpath, dirnames, filenames in os.walk(target, topdown=False, followlinks=False):
        cur = Path(dirpath)
        for fname in filenames:
            fpath = cur / fname
            if fpath.is_symlink():
                continue
            rel = fpath.relative_to(target).as_posix()
            if rel not in expected_set:
                fpath.unlink()
        if cur != target:
            try:
                if not any(cur.iterdir()):
                    cur.rmdir()
            except OSError:
                pass


def apply_bundle(repo_root: Path, rel_files: list[str], target_dir: Path) -> str:
    """Stage the runtime bundle into a sibling directory and swap it into target_dir."""
    root = repo_root.resolve()
    target = target_dir.resolve()
    if target == root or target.is_relative_to(root) or root.is_relative_to(target):
        raise ValueError(f"Refusing to deploy into overlapping path: target={target}, source={root}")

    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    stage_dir = parent / f".swarm-teamwork-stage-{pid}"
    backup_dir = parent / f".swarm-teamwork-prev-{pid}"

    for stale in (stage_dir, backup_dir):
        if stale.exists():
            shutil.rmtree(stale)

    stage_dir.mkdir(parents=True, exist_ok=False)
    try:
        for rel in rel_files:
            src = root / rel
            dst = stage_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
            if dst.suffix.lower() == ".sh":
                try:
                    os.chmod(dst, 0o755)
                except OSError:
                    pass

        staged_manifest = json.loads((stage_dir / "plugin.json").read_text(encoding="utf-8"))
        if not isinstance(staged_manifest, dict) or not staged_manifest.get("name"):
            raise ValueError("Staged plugin.json failed JSON validation.")

        had_existing = target.exists()
        if had_existing:
            try:
                target.rename(backup_dir)
            except OSError as exc:
                if not _IS_WINDOWS or getattr(exc, "winerror", None) not in (5, 32):
                    raise
                _sync_in_place(stage_dir, rel_files, target)
                return "in-place-sync"
        try:
            stage_dir.rename(target)
        except Exception:
            if had_existing and backup_dir.exists() and not target.exists():
                backup_dir.rename(target)
            raise
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        return "atomic-swap"
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="deploy_local.py",
        description="Verify and atomically deploy the swarm-teamwork runtime bundle to a local plugin directory.",
        allow_abbrev=False,
    )
    default_target = Path.home() / ".gemini" / "config" / "plugins" / "swarm-teamwork"
    parser.add_argument(
        "--target",
        default=str(default_target),
        help=f"Destination plugin install directory (default: {default_target}).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Stage and atomically swap the verified runtime bundle into --target.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect and report changes without modifying --target (default when --apply is omitted).",
    )
    parser.add_argument(
        "--skip-verify",
        action="store_true",
        help="Skip running unit tests before reporting or applying (manifest and line-ending checks still run).",
    )
    args = parser.parse_args(argv)

    if args.apply and args.dry_run:
        print("Error: --apply and --dry-run cannot be used together.", file=sys.stderr)
        return 2

    repo_root = Path(__file__).resolve().parents[1]
    target_dir = Path(args.target).expanduser().resolve()

    try:
        meta = verify_source_tree(repo_root, run_tests=not args.skip_verify)
        rel_files = collect_runtime_bundle(repo_root)
        would_add, would_update, would_prune, total_bytes = compute_target_diff(
            repo_root, rel_files, target_dir
        )
        deploy_strategy: str | None = None
        if args.apply:
            deploy_strategy = apply_bundle(repo_root, rel_files, target_dir)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    excluded_present = [rel for rel in _DEV_ROOT_CANDIDATES if (repo_root / rel).exists()]
    report: dict[str, Any] = {
        "mode": "apply" if args.apply else "dry-run",
        "repo_root": repo_root.as_posix(),
        "target_dir": target_dir.as_posix(),
        "name": meta["name"],
        "version": meta["version"],
        "runtime_file_count": len(rel_files),
        "total_bytes": total_bytes,
        "excluded_dev_roots_present": excluded_present,
        "would_add": would_add,
        "would_update": would_update,
        "would_prune": would_prune,
    }
    if deploy_strategy is not None:
        report["deploy_strategy"] = deploy_strategy
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
