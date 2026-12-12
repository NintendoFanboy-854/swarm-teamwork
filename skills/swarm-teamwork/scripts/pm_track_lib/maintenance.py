"""Model switching, vendor cooldowns, artifact garbage collection, and model statistics."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from .render import format_md_code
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
    is_task_retired,
    is_unsafe_root_dir,
    load_schedule,
    normalize_path,
    record_seq_snapshot,
    resolve_worker_model,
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
        stdin=subprocess.DEVNULL,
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
) -> tuple[list[str], list[str], list[str], list[str]]:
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

    inactive_ms = {
        mid
        for mid, m in milestones.items()
        if is_milestone_closed(m) or is_milestone_dropped(m)
    }
    open_ms = {
        mid
        for mid, m in milestones.items()
        if not is_milestone_closed(m) and not is_milestone_dropped(m)
    }

    protected_abs: set[str] = set()
    protected_rel: set[str] = set()

    def _register_protected(raw_ref: Any) -> None:
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            return
        ref_str = raw_ref.strip()
        norm_ref = normalize_path(ref_str)
        if norm_ref:
            protected_rel.add(norm_ref)
        try:
            protected_abs.add(Path(ref_str).resolve().as_posix())
        except OSError:
            pass
        try:
            protected_abs.add((artifact_dir / ref_str).resolve().as_posix())
        except OSError:
            pass

    for task in tasks.values():
        if (
            task.get("status") != "done"
            and not is_task_retired(task)
            and task.get("milestone") not in inactive_ms
        ):
            for s in task.get("signoffs", []):
                if isinstance(s, dict):
                    _register_protected(s.get("review_file"))
            for v in task.get("verifications", []):
                if isinstance(v, dict):
                    _register_protected(v.get("log_path"))

    def is_actively_referenced(path: Path) -> bool:
        try:
            resolved = path.resolve().as_posix()
        except OSError:
            resolved = ""
        if resolved and resolved in protected_abs:
            return True
        try:
            rel = normalize_path(path.resolve().relative_to(artifact_dir.resolve()).as_posix())
            if rel and rel in protected_rel:
                return True
        except (ValueError, OSError):
            pass
        return False

    all_safe_tids = sorted(
        ((sanitize_filename_part(tid), tid) for tid in tasks),
        key=lambda p: (-len(p[0]), p[0], p[1]),
    )

    def match_owner_tid(fname: str) -> str | None:
        for safe_tid, tid in all_safe_tids:
            if fname.startswith(f"{safe_tid}-"):
                return tid
        return None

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
        for rev_file in sorted(reviews_dir.glob("*.md"), key=lambda p: p.name):
            owner_tid = match_owner_tid(rev_file.name)
            if owner_tid is None:
                continue
            if tasks[owner_tid].get("status") not in gc_task_statuses:
                continue
            if is_actively_referenced(rev_file):
                continue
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

    archive_moves: list[tuple[Path, Path, str]] = []
    seen_archived_src: set[str] = set()

    if args.archive_closed_milestones:
        if logs_dir.is_dir():
            for log_file in sorted(logs_dir.glob("*.log"), key=lambda p: p.name):
                if not (log_file.is_file() and not log_file.is_symlink()):
                    continue
                if not is_strictly_within(log_file, logs_dir):
                    continue
                if is_actively_referenced(log_file):
                    continue
                owner_tid = match_owner_tid(log_file.name)
                if owner_tid is None:
                    continue
                ms_id = str(tasks[owner_tid].get("milestone", ""))
                if ms_id not in inactive_ms:
                    continue
                safe_ms = sanitize_filename_part(ms_id)
                dest_file = archive_dir / safe_ms / "logs" / log_file.name
                if not is_strictly_within(dest_file, archive_dir):
                    continue
                src_key = log_file.resolve().as_posix()
                if src_key not in seen_archived_src:
                    seen_archived_src.add(src_key)
                    archive_moves.append((log_file, dest_file, "log"))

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
            open_ms_patterns = [
                re.compile(
                    rf"(?:^|[^A-Za-z0-9]){re.escape(mid)}(?:[^A-Za-z0-9]|$)",
                    re.IGNORECASE,
                )
                for mid in sorted(open_ms, key=lambda m: (-len(m), m))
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
                if any(open_pat.search(entry.name) for open_pat in open_ms_patterns):
                    continue
                for _, safe_ms, pattern in ms_patterns:
                    if pattern.search(entry.name):
                        dest_file = archive_dir / safe_ms / entry.name
                        if not is_strictly_within(dest_file, archive_dir):
                            break
                        src_key = entry.resolve().as_posix()
                        if src_key not in seen_archived_src:
                            seen_archived_src.add(src_key)
                            archive_moves.append((entry, dest_file, "report"))
                        break

        if snapshots_dir.is_dir() and inactive_ms:
            all_safe_milestones = sorted(
                ((sanitize_filename_part(mid), mid) for mid in milestones),
                key=lambda p: (-len(p[0]), p[0], p[1]),
            )
            for child in sorted(snapshots_dir.iterdir(), key=lambda p: p.name):
                if not (child.is_dir() and not child.is_symlink()):
                    continue
                if not is_strictly_within(child, snapshots_dir):
                    continue
                matched_pair: tuple[str, str] | None = None
                for safe_ms, mid in all_safe_milestones:
                    if child.name == safe_ms or child.name.startswith(f"{safe_ms}-"):
                        matched_pair = (safe_ms, mid)
                        break
                if matched_pair is None:
                    continue
                safe_ms, mid = matched_pair
                if mid not in inactive_ms:
                    continue
                dest_snap = archive_dir / safe_ms / "snapshots" / child.name
                if not is_strictly_within(dest_snap, archive_dir):
                    continue
                src_key = child.resolve().as_posix()
                if src_key not in seen_archived_src:
                    seen_archived_src.add(src_key)
                    archive_moves.append((child, dest_snap, "snapshot"))

    warnings: list[str] = []
    failures: list[str] = []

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

    if args.dry_run:
        removed_out = [p.as_posix() for p in removed_files] + [p.as_posix() for p in removed_dirs]
        archived_out = [dst.as_posix() for _, dst, _ in archive_moves]
    else:
        removed_out = []
        archived_out = []
        archived_log_count = 0
        archived_report_count = 0
        archived_snapshot_count = 0
        for fpath in removed_files:
            try:
                fpath.unlink()
                removed_out.append(fpath.as_posix())
            except OSError as exc:
                failures.append(f"Failed to remove file '{fpath.as_posix()}': {exc}")
        for dpath in removed_dirs:
            try:
                shutil.rmtree(dpath)
                removed_out.append(dpath.as_posix())
            except OSError as exc:
                failures.append(f"Failed to remove directory '{dpath.as_posix()}': {exc}")
        for src, dst, kind in archive_moves:
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists() and dst.is_dir():
                    shutil.rmtree(dst)
                shutil.move(str(src), str(dst))
                archived_out.append(dst.as_posix())
                if kind == "log":
                    archived_log_count += 1
                elif kind == "report":
                    archived_report_count += 1
                elif kind == "snapshot":
                    archived_snapshot_count += 1
            except OSError as exc:
                failures.append(
                    f"Failed to archive '{src.as_posix()}' to '{dst.as_posix()}': {exc}"
                )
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

    return removed_out, archived_out, warnings, failures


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

    with file_lock(state_path):
        data = load_schedule(state_path)
        removed_out, archived_out, warnings, failures = _plan_and_apply_gc(
            data, artifact_dir, state_path, args
        )

    linked_worktrees: list[str] = []
    if args.repo_dir:
        repo_path = Path(str(args.repo_dir).strip())
        if (
            not args.dry_run
            and repo_path.exists()
            and repo_path.is_dir()
            and shutil.which("git") is not None
        ):
            subprocess.run(
                ["git", "-C", str(repo_path), "worktree", "prune"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        linked_worktrees = list_linked_worktrees(repo_path)
        if linked_worktrees:
            warnings.append(
                f"Found {len(linked_worktrees)} leftover linked git worktree(s) in "
                f"{repo_path.as_posix()}: {', '.join(linked_worktrees)}."
            )

    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    for failure in failures:
        print(f"Error: {failure}", file=sys.stderr)

    payload = {
        "dry_run": bool(args.dry_run),
        "removed": removed_out,
        "archived": archived_out,
        "warnings": warnings,
        "linked_worktrees": linked_worktrees,
        "errors": failures,
    }
    print(json.dumps(payload, indent=2))
    return 1 if failures else 0


def empty_model_stat_entry() -> dict[str, int]:
    """Return a zero-initialized per-model statistics dictionary."""
    return {key: 0 for key in MODEL_STAT_KEYS}


def _latest_task_author_snapshot(task: dict[str, Any]) -> str | None:
    """Return the latest non-empty author_model or owner_model snapshot on a task."""
    candidates: list[tuple[str, int, str]] = []
    order = 0
    for v in task.get("verifications", []):
        if isinstance(v, dict):
            raw = str(v.get("owner_model") or "").strip()
            if raw:
                candidates.append((str(v.get("timestamp") or "").strip(), order, raw))
                order += 1
    for s in task.get("signoffs", []):
        if isinstance(s, dict):
            raw = str(s.get("author_model") or "").strip()
            if raw:
                candidates.append((str(s.get("timestamp") or "").strip(), order, raw))
                order += 1
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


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
        verifications = task.get("verifications", [])
        signoffs = task.get("signoffs", [])
        recorded_rej = int(task.get("rejection_rounds", 0))

        if is_task_retired(task) and not verifications and not signoffs and recorded_rej == 0:
            continue

        owner = str(task.get("owner_worker", "")).strip()
        worker = workers.get(owner) if owner else None
        worker_dict = worker if isinstance(worker, dict) else None
        status = task.get("status", "todo")

        if status == "todo" and (not owner or worker_dict is None):
            unassigned_todo_tasks += 1
            continue

        task_ts = task.get("updated_at") or task.get("created_at")
        model_id = (
            str(task.get("completed_model") or "").strip()
            or _latest_task_author_snapshot(task)
            or resolve_worker_model(worker_dict, str(task_ts) if task_ts else None)
            or "unknown"
        )

        entry = stats.setdefault(model_id, empty_model_stat_entry())
        entry["tasks_total"] += 1

        fail_signoffs = sum(
            1
            for s in signoffs
            if isinstance(s, dict) and s.get("verdict") == "fail"
        )
        task_rejections = max(fail_signoffs, recorded_rej)
        entry["total_rejection_rounds"] += task_rejections

        if status == "done":
            entry["tasks_done"] += 1
            if task_rejections == 0:
                entry["first_pass_done"] += 1

        for v in verifications:
            if not isinstance(v, dict):
                continue
            v_ts = v.get("timestamp")
            v_owner_model = (
                str(v.get("owner_model") or "").strip()
                or resolve_worker_model(worker_dict, str(v_ts) if v_ts else None)
                or model_id
            )
            v_owner_entry = stats.setdefault(v_owner_model, empty_model_stat_entry())
            v_owner_entry["verify_runs"] += 1
            if v.get("exit_code") != 0:
                v_owner_entry["verify_failures"] += 1

        for s in signoffs:
            if not isinstance(s, dict):
                continue
            verifier_name = str(s.get("verifier", "")).strip()
            verifier_worker = workers.get(verifier_name) if verifier_name else None
            verifier_dict = verifier_worker if isinstance(verifier_worker, dict) else None
            s_ts = s.get("timestamp")
            v_model_id = str(s.get("verifier_model") or "").strip() or resolve_worker_model(
                verifier_dict, str(s_ts) if s_ts else None
            )
            if not v_model_id:
                continue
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
    schedule_path: str | None = None,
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

    target_key = project_key
    if schedule_path is not None and project_key in by_project:
        existing_entry = by_project[project_key]
        existing_path = existing_entry.get("schedule_path")
        if existing_path and str(existing_path) != schedule_path:
            digest = hashlib.sha256(schedule_path.encode("utf-8")).hexdigest()[:8]
            target_key = f"{project_key}#{digest}"

    project_record: dict[str, Any] = {
        **{k: int(summary.get(k, 0)) for k in MODEL_STAT_KEYS},
        "updated_at": now,
    }
    if schedule_path is not None:
        project_record["schedule_path"] = schedule_path
    by_project[target_key] = project_record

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
    with file_lock(state_path):
        data = load_schedule(state_path)
    stats, unassigned_todo_tasks = compute_model_stats(data)
    catalog_updated: list[str] = []
    unmatched_models: list[str] = []

    if args.catalog:
        catalog_path = Path(args.catalog)
        if catalog_path.exists():
            project_key = str(data.get("project") or state_path.stem).strip() or "default"
            schedule_path = state_path.resolve().as_posix()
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
                            catalog_models[model_id],
                            project_key,
                            summary,
                            now,
                            schedule_path=schedule_path,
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
                    f"| {format_md_code(model_id)} "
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
            joined = ", ".join(format_md_code(m) for m in unmatched_models)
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
