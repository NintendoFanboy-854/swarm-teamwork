"""Model switching, vendor cooldowns, artifact garbage collection, and model statistics."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from .render import escape_md_cell
from .storage import (
    GC_CORE_FILES,
    MODEL_STAT_KEYS,
    RETIRED_TASK_STATUSES,
    UPGRADEABLE_VARIANT_EVIDENCE,
    append_replan_log,
    atomic_write_text,
    file_lock,
    is_milestone_closed,
    is_milestone_dropped,
    is_strictly_within,
    is_unsafe_root_dir,
    load_schedule,
    record_seq_snapshot,
    sanitize_filename_part,
    save_schedule,
    utc_now,
)


def cmd_switch_model(args: argparse.Namespace, state_path: Path) -> int:
    new_model = args.model.strip()
    reason = args.reason.strip()
    if not new_model:
        print("Error: --model must be non-empty.", file=sys.stderr)
        return 1
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1

    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.get("workers", {})
        if args.name not in workers:
            print(f"Error: Worker '{args.name}' not found.", file=sys.stderr)
            return 1

        worker = workers[args.name]
        if worker.get("status") == "killed":
            print(
                f"Error: Cannot switch model for killed worker '{args.name}'.",
                file=sys.stderr,
            )
            return 1

        old_model = str(worker.get("model", ""))
        now = utc_now()
        worker.setdefault("model_history", []).append(
            {
                "from_model": old_model,
                "to_model": new_model,
                "reason": reason,
                "timestamp": now,
            }
        )
        worker["model"] = new_model
        append_replan_log(
            data,
            "switch-model",
            args.name,
            f"{old_model} -> {new_model}",
            reason,
        )
        save_schedule(state_path, data)
    print(f"Switched worker '{args.name}' model: '{old_model}' -> '{new_model}'.")
    return 0


def cmd_vendor_cooldown(args: argparse.Namespace, state_path: Path) -> int:
    vendor = args.vendor.strip().lower()
    if not vendor:
        print("Error: --vendor must be non-empty.", file=sys.stderr)
        return 1
    if not args.clear:
        if args.until is None or not str(args.until).strip():
            print(
                "Error: --until is required unless --clear is specified.",
                file=sys.stderr,
            )
            return 1
    reason = (
        args.reason.strip()
        if args.reason and str(args.reason).strip()
        else "quota cooldown"
    )

    with file_lock(state_path):
        data = load_schedule(state_path)
        cooldowns = data.setdefault("vendor_cooldowns", {})
        if args.clear:
            existed = vendor in cooldowns
            cooldowns.pop(vendor, None)
            detail = "cleared" if existed else "cleared (not set)"
            append_replan_log(data, "vendor-cooldown", vendor, detail, reason)
            save_schedule(state_path, data)
            print(f"Cleared vendor cooldown for '{vendor}'.")
        else:
            until_val = str(args.until).strip()
            now = utc_now()
            cooldowns[vendor] = {
                "until": until_val,
                "reason": reason,
                "updated_at": now,
            }
            append_replan_log(
                data,
                "vendor-cooldown",
                vendor,
                f"cooldown until {until_val}",
                reason,
            )
            save_schedule(state_path, data)
            print(f"Set vendor cooldown for '{vendor}' until '{until_val}'.")
    return 0


def list_linked_worktrees(repo_dir: Path) -> list[str]:
    """Return linked git worktrees beyond the primary checkout (read-only)."""
    if not repo_dir.exists() or not repo_dir.is_dir():
        return []
    if shutil.which("git") is None:
        return []
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    worktrees = [
        line[len("worktree ") :].strip()
        for line in proc.stdout.splitlines()
        if line.startswith("worktree ")
    ]
    return worktrees[1:]


def _plan_and_apply_gc(
    data: dict[str, Any],
    artifact_dir: Path,
    state_path: Path,
    args: argparse.Namespace,
) -> tuple[list[str], list[str], list[str]]:
    """Collect removable/archivable paths and optionally apply changes."""
    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})

    patches_dir = artifact_dir / "patches"
    briefs_dir = artifact_dir / "briefs"
    reviews_dir = artifact_dir / "reviews"
    logs_dir = artifact_dir / "logs"
    tmp_dir = artifact_dir / "tmp"
    snapshots_dir = artifact_dir / "snapshots"
    archive_dir = artifact_dir / "archive"

    gc_task_statuses = {"done"} | RETIRED_TASK_STATUSES
    removed_files: list[Path] = []
    removed_dirs: list[Path] = []
    seen_removed: set[str] = set()

    def queue_file(path: Path, expected_parent: Path) -> None:
        if path.exists() and (path.is_file() or path.is_symlink()):
            if not is_strictly_within(path, expected_parent):
                return
            key = path.resolve().as_posix()
            if key not in seen_removed:
                seen_removed.add(key)
                removed_files.append(path)

    for tid in sorted(tasks):
        task = tasks[tid]
        if task.get("status") not in gc_task_statuses:
            continue
        safe_tid = sanitize_filename_part(tid)
        if patches_dir.is_dir():
            queue_file(patches_dir / f"{safe_tid}.patch", patches_dir)
        if briefs_dir.is_dir():
            queue_file(briefs_dir / f"{safe_tid}.md", briefs_dir)
        if reviews_dir.is_dir():
            for rev_file in sorted(reviews_dir.glob(f"{safe_tid}-*.md")):
                queue_file(rev_file, reviews_dir)

    for wname in sorted(workers):
        worker = workers[wname]
        if worker.get("status") != "killed":
            continue
        safe_worker = sanitize_filename_part(wname)
        if briefs_dir.is_dir():
            queue_file(briefs_dir / f"{safe_worker}.md", briefs_dir)
        if tmp_dir.is_dir():
            worker_tmp = tmp_dir / safe_worker
            if (
                worker_tmp.exists()
                and worker_tmp.is_dir()
                and not worker_tmp.is_symlink()
                and is_strictly_within(worker_tmp, tmp_dir)
            ):
                key = worker_tmp.resolve().as_posix()
                if key not in seen_removed:
                    seen_removed.add(key)
                    removed_dirs.append(worker_tmp)

    archive_moves: list[tuple[Path, Path]] = []
    seen_archived_src: set[str] = set()
    archived_log_count = 0
    archived_report_count = 0
    archived_snapshot_count = 0

    if args.archive_closed_milestones:
        inactive_ms = {
            mid
            for mid, m in milestones.items()
            if is_milestone_closed(m) or is_milestone_dropped(m)
        }

        if logs_dir.is_dir():
            for tid in sorted(tasks):
                task = tasks[tid]
                ms_id = str(task.get("milestone", ""))
                if ms_id not in inactive_ms:
                    continue
                safe_tid = sanitize_filename_part(tid)
                safe_ms = sanitize_filename_part(ms_id)
                dest_dir = archive_dir / safe_ms / "logs"
                for log_file in sorted(logs_dir.glob(f"{safe_tid}-*.log")):
                    if not (log_file.is_file() and not log_file.is_symlink()):
                        continue
                    if not is_strictly_within(log_file, logs_dir):
                        continue
                    dest_file = dest_dir / log_file.name
                    if not is_strictly_within(dest_file, archive_dir):
                        continue
                    src_key = log_file.resolve().as_posix()
                    if src_key not in seen_archived_src:
                        seen_archived_src.add(src_key)
                        archive_moves.append((log_file, dest_file))
                        archived_log_count += 1

        if inactive_ms:
            ordered_ms = sorted(inactive_ms, key=lambda m: (-len(m), m))
            ms_patterns = [
                (
                    mid,
                    sanitize_filename_part(mid),
                    re.compile(
                        rf"(?:^|[^A-Za-z0-9]){re.escape(mid)}(?:[^A-Za-z0-9]|$)",
                        re.IGNORECASE,
                    ),
                )
                for mid in ordered_ms
            ]
            resolved_state = state_path.resolve() if state_path.exists() else None
            for entry in sorted(artifact_dir.iterdir(), key=lambda p: p.name):
                if not (entry.is_file() and not entry.is_symlink()):
                    continue
                lower_name = entry.name.lower()
                if lower_name in GC_CORE_FILES or lower_name.endswith(".lock"):
                    continue
                if resolved_state is not None and entry.resolve() == resolved_state:
                    continue
                if not is_strictly_within(entry, artifact_dir):
                    continue
                for _, safe_ms, pattern in ms_patterns:
                    if pattern.search(entry.name):
                        dest_file = archive_dir / safe_ms / entry.name
                        if not is_strictly_within(dest_file, archive_dir):
                            break
                        src_key = entry.resolve().as_posix()
                        if src_key not in seen_archived_src:
                            seen_archived_src.add(src_key)
                            archive_moves.append((entry, dest_file))
                            archived_report_count += 1
                        break

        if snapshots_dir.is_dir() and inactive_ms:
            for mid in sorted(inactive_ms):
                safe_ms = sanitize_filename_part(mid)
                for child in sorted(snapshots_dir.iterdir(), key=lambda p: p.name):
                    if not (child.is_dir() and not child.is_symlink()):
                        continue
                    if not (child.name == safe_ms or child.name.startswith(f"{safe_ms}-")):
                        continue
                    if not is_strictly_within(child, snapshots_dir):
                        continue
                    dest_snap = archive_dir / safe_ms / "snapshots" / child.name
                    if not is_strictly_within(dest_snap, archive_dir):
                        continue
                    src_key = child.resolve().as_posix()
                    if src_key not in seen_archived_src:
                        seen_archived_src.add(src_key)
                        archive_moves.append((child, dest_snap))
                        archived_snapshot_count += 1

    removed_out = [p.as_posix() for p in removed_files] + [p.as_posix() for p in removed_dirs]
    archived_out = [dst.as_posix() for _, dst in archive_moves]
    warnings: list[str] = []

    if args.seq is None:
        has_progress = any(
            is_milestone_closed(m)
            or bool(m.get("active"))
            or str(m.get("status", "")).lower() == "active"
            for m in milestones.values()
        ) or any(t.get("status") == "done" for t in tasks.values())
        if int(data.get("last_milestone_seq", 0)) == 0 and has_progress:
            warnings.append(
                "last_milestone_seq is still 0 while milestones or done tasks exist; "
                "pass --seq <N> or run 'set-seq --seq <N>' to keep PROGRESS.md burnup current."
            )

    if not args.dry_run:
        for fpath in removed_files:
            fpath.unlink()
        for dpath in removed_dirs:
            shutil.rmtree(dpath)
        for src, dst in archive_moves:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists() and dst.is_dir():
                shutil.rmtree(dst)
            shutil.move(str(src), str(dst))
        if args.seq is not None:
            record_seq_snapshot(data, args.seq)
        arch_parts = [f"{archived_log_count} log(s)"]
        if archived_report_count:
            arch_parts.append(f"{archived_report_count} report(s)")
        if archived_snapshot_count:
            arch_parts.append(f"{archived_snapshot_count} snapshot(s)")
        append_replan_log(
            data,
            action="gc",
            target=artifact_dir.as_posix(),
            detail=f"removed {len(removed_out)} item(s), archived {', '.join(arch_parts)}",
            reason="artifact garbage collection",
        )
        save_schedule(state_path, data)

    return removed_out, archived_out, warnings


def cmd_gc(args: argparse.Namespace, state_path: Path) -> int:
    raw_dir = str(args.artifact_dir).strip()
    if not raw_dir:
        print("Error: --artifact-dir must be non-empty.", file=sys.stderr)
        return 1
    if args.seq is not None and args.seq < 0:
        print("Error: --seq must be non-negative.", file=sys.stderr)
        return 1

    artifact_dir = Path(raw_dir)
    if not artifact_dir.exists() or not artifact_dir.is_dir():
        print(
            f"Error: Artifact directory does not exist or is not a directory: {artifact_dir}",
            file=sys.stderr,
        )
        return 1
    if is_unsafe_root_dir(artifact_dir):
        print(
            f"Error: Refusing to run gc on filesystem or drive root: {artifact_dir.resolve()}",
            file=sys.stderr,
        )
        return 1

    if args.dry_run:
        data = load_schedule(state_path)
        removed_out, archived_out, warnings = _plan_and_apply_gc(
            data, artifact_dir, state_path, args
        )
    else:
        with file_lock(state_path):
            data = load_schedule(state_path)
            removed_out, archived_out, warnings = _plan_and_apply_gc(
                data, artifact_dir, state_path, args
            )

    linked_worktrees: list[str] = []
    if args.repo_dir:
        repo_path = Path(str(args.repo_dir).strip())
        linked_worktrees = list_linked_worktrees(repo_path)
        if linked_worktrees:
            warnings.append(
                f"Found {len(linked_worktrees)} leftover linked git worktree(s) in "
                f"{repo_path.as_posix()}: {', '.join(linked_worktrees)}."
            )

    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)

    payload = {
        "dry_run": bool(args.dry_run),
        "removed": removed_out,
        "archived": archived_out,
        "warnings": warnings,
        "linked_worktrees": linked_worktrees,
    }
    print(json.dumps(payload, indent=2))
    return 0


def empty_model_stat_entry() -> dict[str, int]:
    """Return a zero-initialized per-model statistics dictionary."""
    return {key: 0 for key in MODEL_STAT_KEYS}


def compute_model_stats(data: dict[str, Any]) -> tuple[dict[str, dict[str, int]], int]:
    """Join tasks and sign-offs with workers to compute per-model empirical statistics.

    Returns (stats_by_model_id, unassigned_todo_tasks).
    """
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})
    stats: dict[str, dict[str, int]] = {}
    unassigned_todo_tasks = 0

    for tid in sorted(tasks):
        task = tasks[tid]
        owner = str(task.get("owner_worker", "")).strip()
        worker = workers.get(owner) if owner else None
        status = task.get("status", "todo")

        if status == "todo" and (not owner or not isinstance(worker, dict)):
            unassigned_todo_tasks += 1
            continue

        raw_model = worker.get("model") if isinstance(worker, dict) else None
        model_id = str(raw_model).strip() if raw_model else "unknown"

        entry = stats.setdefault(model_id, empty_model_stat_entry())
        entry["tasks_total"] += 1

        signoffs = task.get("signoffs", [])
        fail_signoffs = sum(
            1
            for s in signoffs
            if isinstance(s, dict) and s.get("verdict") == "fail"
        )
        recorded_rej = int(task.get("rejection_rounds", 0))
        task_rejections = max(fail_signoffs, recorded_rej)
        entry["total_rejection_rounds"] += task_rejections

        if status == "done":
            entry["tasks_done"] += 1
            if task_rejections == 0:
                entry["first_pass_done"] += 1

        for v in task.get("verifications", []):
            if not isinstance(v, dict):
                continue
            entry["verify_runs"] += 1
            if v.get("exit_code") != 0:
                entry["verify_failures"] += 1

        for s in signoffs:
            if not isinstance(s, dict):
                continue
            verifier_name = str(s.get("verifier", "")).strip()
            if not verifier_name:
                continue
            verifier_worker = workers.get(verifier_name)
            if not isinstance(verifier_worker, dict):
                continue
            raw_v_model = verifier_worker.get("model")
            if not raw_v_model or not str(raw_v_model).strip():
                continue
            v_model_id = str(raw_v_model).strip()
            v_entry = stats.setdefault(v_model_id, empty_model_stat_entry())
            v_entry["reviews_total"] += 1
            if s.get("verdict") == "fail":
                v_entry["reviews_rejected"] += 1

    return {k: stats[k] for k in sorted(stats)}, unassigned_todo_tasks


def _merge_catalog_model_stats(
    model_entry: dict[str, Any],
    project_key: str,
    summary: dict[str, int],
    now: str,
) -> None:
    """Merge project stats idempotently into catalog model_entry['local_stats']."""
    existing_local = model_entry.get("local_stats")
    by_project: dict[str, dict[str, Any]] = {}

    if isinstance(existing_local, dict):
        existing_by_project = existing_local.get("by_project")
        if isinstance(existing_by_project, dict):
            for proj, pstats in existing_by_project.items():
                if isinstance(pstats, dict):
                    by_project[str(proj)] = dict(pstats)
        elif any(k in existing_local for k in MODEL_STAT_KEYS):
            legacy_entry: dict[str, Any] = {
                k: int(existing_local.get(k, 0)) for k in MODEL_STAT_KEYS
            }
            if existing_local.get("updated_at"):
                legacy_entry["updated_at"] = existing_local["updated_at"]
            by_project["_legacy"] = legacy_entry

    by_project[project_key] = {
        **{k: int(summary.get(k, 0)) for k in MODEL_STAT_KEYS},
        "updated_at": now,
    }

    totals = empty_model_stat_entry()
    for pstats in by_project.values():
        for key in MODEL_STAT_KEYS:
            totals[key] += int(pstats.get(key, 0))

    model_entry["local_stats"] = {
        **totals,
        "by_project": by_project,
        "updated_at": now,
    }

    has_observed_activity = (
        totals["tasks_done"] > 0
        or totals["verify_runs"] > 0
        or totals["reviews_total"] > 0
    )
    raw_evidence = model_entry.get("variant_evidence")
    evidence_str = str(raw_evidence).strip() if raw_evidence is not None else ""
    if has_observed_activity and (
        not evidence_str or evidence_str in UPGRADEABLE_VARIANT_EVIDENCE
    ):
        model_entry["variant_evidence"] = "local_observed"


def cmd_model_stats(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    stats, unassigned_todo_tasks = compute_model_stats(data)
    catalog_updated: list[str] = []
    unmatched_models: list[str] = []

    if args.catalog:
        catalog_path = Path(args.catalog)
        if catalog_path.exists():
            project_key = str(data.get("project") or state_path.stem).strip() or "default"
            with file_lock(catalog_path):
                try:
                    with catalog_path.open("r", encoding="utf-8") as handle:
                        catalog = json.load(handle)
                except json.JSONDecodeError as exc:
                    print(
                        f"Error: Invalid JSON in catalog {catalog_path}: {exc}",
                        file=sys.stderr,
                    )
                    return 1
                if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), dict):
                    print(
                        f"Error: Catalog {catalog_path} must be a JSON object with a 'models' object.",
                        file=sys.stderr,
                    )
                    return 1

                now = utc_now()
                catalog_models = catalog["models"]
                for model_id, summary in stats.items():
                    if model_id in catalog_models and isinstance(catalog_models[model_id], dict):
                        _merge_catalog_model_stats(
                            catalog_models[model_id], project_key, summary, now
                        )
                        catalog_updated.append(model_id)
                    else:
                        unmatched_models.append(model_id)

                text = json.dumps(catalog, indent=2, sort_keys=False) + "\n"
                atomic_write_text(catalog_path, text)

    if args.format == "markdown":
        lines: list[str] = ["## Model Empirical Statistics", ""]
        if not stats:
            lines.append("No model statistics recorded.")
        else:
            lines.append(
                "| Model | Tasks Total | Tasks Done | First-Pass Done | Rejection Rounds | Verify Runs | Verify Failures | Reviews Total | Reviews Rejected |"
            )
            lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
            for model_id, s in stats.items():
                lines.append(
                    f"| `{escape_md_cell(model_id)}` "
                    f"| {s['tasks_total']} "
                    f"| {s['tasks_done']} "
                    f"| {s['first_pass_done']} "
                    f"| {s['total_rejection_rounds']} "
                    f"| {s['verify_runs']} "
                    f"| {s['verify_failures']} "
                    f"| {s['reviews_total']} "
                    f"| {s['reviews_rejected']} |"
                )
        if unassigned_todo_tasks:
            lines.append("")
            lines.append(f"Unassigned todo tasks (skipped): {unassigned_todo_tasks}.")
        if unmatched_models:
            lines.append("")
            joined = ", ".join(f"`{escape_md_cell(m)}`" for m in unmatched_models)
            lines.append(f"Unmatched catalog models (skipped): {joined}.")
        print("\n".join(lines))
    else:
        payload = {
            "models": stats,
            "unassigned_todo_tasks": unassigned_todo_tasks,
            "catalog_updated": catalog_updated,
            "unmatched_models": unmatched_models,
        }
        print(json.dumps(payload, indent=2))
    return 0
