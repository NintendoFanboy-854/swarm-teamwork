"""Model switching, vendor cooldowns, artifact garbage collection, and model statistics."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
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
    infer_model_vendor,
    is_cooldown_active,
    is_milestone_closed,
    is_milestone_dropped,
    is_strictly_within,
    is_task_retired,
    is_unsafe_root_dir,
    load_local_catalog_models,
    load_schedule,
    normalize_path,
    parse_cooldown_expiry,
    parse_csv_list,
    record_seq_snapshot,
    resolve_worker_model,
    run_git_cmd,
    sanitize_filename_part,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)

ISOLATED_DISALLOWED_EXTS = {
    ".py",
    ".pyc",
    ".cpp",
    ".cc",
    ".c",
    ".h",
    ".hpp",
    ".rs",
    ".go",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".java",
    ".cs",
    ".glsl",
    ".vert",
    ".frag",
    ".comp",
    ".hlsl",
    ".sh",
    ".ps1",
    ".bat",
    ".cmake",
    ".patch",
    ".diff",
    ".log",
    ".jsonl",
}

ISOLATED_DISALLOWED_FILENAMES = {
    "cmakelists.txt",
    "makefile",
    "schedule.json",
    "progress.md",
    "contracts.md",
    "decisions.md",
    "plan.md",
    "request.md",
}

_WAVE_H2_RE = re.compile(
    r"^##\s+(?:\[([A-Za-z0-9_-]+)\]|Wave\s+([A-Za-z0-9_-]+)\b|([A-Za-z0-9_-]+)\s*:)",
    re.IGNORECASE,
)
_WAVE_HTML_OPEN_RE = re.compile(r"<!--\s*wave:\s*([A-Za-z0-9_-]+)\s*-->", re.IGNORECASE)
_WAVE_HTML_CLOSE_RE = re.compile(r"<!--\s*/wave:\s*([A-Za-z0-9_-]+)\s*-->", re.IGNORECASE)
_KNOWN_VENDORS = {"anthropic", "google", "openai"}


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
        if old_model == new_model:
            print(
                f"Error: Worker '{args.name}' is already using model '{new_model}'.",
                file=sys.stderr,
            )
            return 1

        if not getattr(args, "force", False):
            catalog_models = load_local_catalog_models()
            vendor = infer_model_vendor(new_model, catalog_models)
            cooldowns = data.get("vendor_cooldowns", {})
            if vendor and isinstance(cooldowns, dict) and vendor in cooldowns:
                cd_entry = cooldowns[vendor]
                if is_cooldown_active(cd_entry):
                    until_desc = cd_entry.get("expires_at") or cd_entry.get("until") or "unknown"
                    print(
                        f"Error: Cannot switch worker '{args.name}' to model '{new_model}': "
                        f"vendor '{vendor}' is in active cooldown until {until_desc}. "
                        "Select another vendor model or pass --force.",
                        file=sys.stderr,
                    )
                    return 1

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
            data.pop("paused_until", None)
            detail = "cleared" if existed else "cleared (not set)"
            append_replan_log(data, "vendor-cooldown", vendor, detail, reason)
            save_schedule(state_path, data)
            sync_runtime_guards(state_path, data)
            print(f"Cleared vendor cooldown for '{vendor}'.")
        else:
            until_val = str(args.until).strip()
            now = utc_now()
            expires_at = parse_cooldown_expiry(until_val)
            entry: dict[str, Any] = {
                "until": until_val,
                "reason": reason,
                "updated_at": now,
            }
            if expires_at is not None:
                entry["expires_at"] = expires_at
            cooldowns[vendor] = entry
            append_replan_log(
                data,
                "vendor-cooldown",
                vendor,
                f"cooldown until {until_val}",
                reason,
            )
            save_schedule(state_path, data)
            sync_runtime_guards(state_path, data)
            print(f"Set vendor cooldown for '{vendor}' until '{until_val}'.")
    return 0


def list_linked_worktrees(
    repo_dir: str | Path, ssh_host: str | None = None
) -> list[str]:
    """Return linked git worktrees beyond the primary checkout (read-only)."""
    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        if shutil.which("ssh") is None:
            return []
    else:
        repo_path = Path(str(repo_dir))
        if not repo_path.exists() or not repo_path.is_dir():
            return []
        if shutil.which("git") is None:
            return []
    proc = run_git_cmd(repo_dir, ["worktree", "list", "--porcelain"], ssh_host=host or None)
    if proc.returncode != 0:
        return []
    stdout_text = proc.stdout.decode("utf-8", errors="replace")
    worktrees = [
        line[len("worktree ") :].strip()
        for line in stdout_text.splitlines()
        if line.startswith("worktree ")
    ]
    return worktrees[1:]


def _extract_wave_sections_from_doc(
    doc_name: str,
    text: str,
    milestones: dict[str, Any],
    inactive_ms: set[str],
    open_ms: set[str],
    open_ms_patterns: list[re.Pattern[str]],
) -> tuple[str, list[tuple[str, str, str]]]:
    """Extract inactive-milestone tagged sections from DECISIONS.md or CONTRACTS.md.

    Returns (updated_text, extracted_chunks) where each chunk is (mid, safe_ms, chunk_text).
    """
    ms_by_lower = {mid.lower(): mid for mid in milestones}
    extracted: list[tuple[str, str, str]] = []

    # Pass 1: Level-2 sections (^## [MID]..., ^## Wave MID..., ^## MID:...)
    lines = text.splitlines(keepends=True)
    out_lines: list[str] = []
    in_fence = False
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            out_lines.append(line)
            idx += 1
            continue
        if not in_fence:
            match = _WAVE_H2_RE.match(line)
            if match:
                raw_mid = match.group(1) or match.group(2) or match.group(3) or ""
                mid = ms_by_lower.get(raw_mid.lower())
                if (
                    mid is not None
                    and mid in inactive_ms
                    and mid not in open_ms
                    and not any(pat.search(line) for pat in open_ms_patterns)
                ):
                    sec_lines = [line]
                    sec_in_fence = False
                    idx += 1
                    while idx < total:
                        nxt = lines[idx]
                        nxt_stripped = nxt.lstrip()
                        if nxt_stripped.startswith("```") or nxt_stripped.startswith("~~~"):
                            sec_in_fence = not sec_in_fence
                            sec_lines.append(nxt)
                            idx += 1
                            continue
                        if not sec_in_fence and (
                            nxt.startswith("## ") or nxt.startswith("# ")
                        ):
                            break
                        sec_lines.append(nxt)
                        idx += 1
                    safe_ms = sanitize_filename_part(mid)
                    chunk = "".join(sec_lines).strip()
                    extracted.append((mid, safe_ms, chunk))
                    placeholder = f"> Archived {mid} section to archive/{safe_ms}/{doc_name}.\n"
                    if idx < total:
                        placeholder += "\n"
                    out_lines.append(placeholder)
                    continue
        out_lines.append(line)
        idx += 1

    intermediate = "".join(out_lines)

    # Pass 2: HTML comment blocks (<!-- wave: MID --> ... <!-- /wave: MID -->) outside fences
    lines2 = intermediate.splitlines(keepends=True)
    out_lines2: list[str] = []
    in_fence = False
    idx = 0
    total2 = len(lines2)
    while idx < total2:
        line = lines2[idx]
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            out_lines2.append(line)
            idx += 1
            continue
        if not in_fence:
            open_match = _WAVE_HTML_OPEN_RE.search(line)
            if open_match:
                raw_mid = open_match.group(1)
                mid = ms_by_lower.get(raw_mid.lower())
                if mid is not None and mid in inactive_ms and mid not in open_ms:
                    block_lines = [line]
                    found_close = False
                    close_match = _WAVE_HTML_CLOSE_RE.search(line[open_match.end() :])
                    if close_match and close_match.group(1).lower() == raw_mid.lower():
                        found_close = True
                        end_idx = idx
                    else:
                        scan = idx + 1
                        while scan < total2:
                            block_lines.append(lines2[scan])
                            cm = _WAVE_HTML_CLOSE_RE.search(lines2[scan])
                            if cm and cm.group(1).lower() == raw_mid.lower():
                                found_close = True
                                end_idx = scan
                                break
                            scan += 1
                    if found_close:
                        safe_ms = sanitize_filename_part(mid)
                        chunk = "".join(block_lines).strip()
                        extracted.append((mid, safe_ms, chunk))
                        out_lines2.append(
                            f"> Archived {mid} section to archive/{safe_ms}/{doc_name}.\n"
                        )
                        idx = end_idx + 1
                        continue
        out_lines2.append(line)
        idx += 1

    return "".join(out_lines2), extracted


def _plan_and_apply_gc(
    data: dict[str, Any],
    artifact_dir: Path,
    state_path: Path,
    args: argparse.Namespace,
) -> tuple[list[str], list[str], list[str], list[str], list[str]]:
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

    def is_tree_actively_referenced(path: Path) -> bool:
        if is_actively_referenced(path):
            return True
        if path.is_dir() and not path.is_symlink():
            for sub in path.rglob("*"):
                if sub.is_file() and is_actively_referenced(sub):
                    return True
        return False

    all_safe_tids = sorted(
        ((sanitize_filename_part(tid), tid) for tid in tasks),
        key=lambda p: (-len(p[0]), p[0], p[1]),
    )
    all_safe_workers = {sanitize_filename_part(wname) for wname in workers}
    all_safe_milestones = sorted(
        ((sanitize_filename_part(mid), mid) for mid in milestones),
        key=lambda p: (-len(p[0]), p[0], p[1]),
    )

    def match_owner_tid(fname: str) -> str | None:
        for safe_tid, tid in all_safe_tids:
            if fname.startswith(f"{safe_tid}-"):
                return tid
        return None

    def match_log_owner_tid(name: str) -> str | None:
        for safe_tid, tid in all_safe_tids:
            if (
                name == safe_tid
                or name.startswith(f"{safe_tid}-")
                or name.startswith(f"{safe_tid}_")
                or name.startswith(f"{safe_tid}.")
            ):
                return tid
        return None

    def match_milestone_prefix(name: str) -> tuple[str, str] | None:
        lower = name.lower()
        for safe_ms, mid in all_safe_milestones:
            s_low = safe_ms.lower()
            if (
                lower == s_low
                or lower.startswith(f"{s_low}-")
                or lower.startswith(f"{s_low}_")
                or lower.startswith(f"{s_low}.")
            ):
                return safe_ms, mid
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
    doc_updates: list[tuple[Path, str, list[tuple[str, str, str]]]] = []

    if args.archive_closed_milestones:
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

        # 1. Archive non-task milestone-prefixed files in reviews/*.md and briefs/*.md
        if inactive_ms:
            all_safe_tid_set = {s for s, _ in all_safe_tids}
            for sub_dir, sub_name in ((reviews_dir, "reviews"), (briefs_dir, "briefs")):
                if not sub_dir.is_dir():
                    continue
                for md_file in sorted(sub_dir.glob("*.md"), key=lambda p: p.name):
                    if not (md_file.is_file() and not md_file.is_symlink()):
                        continue
                    if not is_strictly_within(md_file, sub_dir):
                        continue
                    src_key = md_file.resolve().as_posix()
                    if src_key in seen_removed or src_key in seen_archived_src:
                        continue
                    if is_actively_referenced(md_file):
                        continue
                    if match_owner_tid(md_file.name) is not None:
                        continue
                    if md_file.stem in all_safe_tid_set or md_file.stem in all_safe_workers:
                        continue
                    if any(open_pat.search(md_file.name) for open_pat in open_ms_patterns):
                        continue
                    matched_ms = match_milestone_prefix(md_file.name)
                    if matched_ms is None:
                        continue
                    safe_ms, mid = matched_ms
                    if mid not in inactive_ms:
                        continue
                    dest_file = archive_dir / safe_ms / sub_name / md_file.name
                    if not is_strictly_within(dest_file, archive_dir):
                        continue
                    seen_archived_src.add(src_key)
                    archive_moves.append((md_file, dest_file, sub_name[:-1]))

        # 2. Scan ALL files (any extension) and subdirectories under logs_dir
        if logs_dir.is_dir():
            for log_entry in sorted(logs_dir.iterdir(), key=lambda p: p.name):
                if log_entry.is_symlink():
                    continue
                if not (log_entry.is_file() or log_entry.is_dir()):
                    continue
                if not is_strictly_within(log_entry, logs_dir):
                    continue
                if is_tree_actively_referenced(log_entry):
                    continue
                target_safe_ms: str | None = None
                owner_tid = match_log_owner_tid(log_entry.name)
                if owner_tid is not None:
                    ms_id = str(tasks[owner_tid].get("milestone", ""))
                    if ms_id in inactive_ms:
                        target_safe_ms = sanitize_filename_part(ms_id)
                elif inactive_ms:
                    pref_match = match_milestone_prefix(log_entry.name)
                    if pref_match is not None:
                        pref_safe_ms, pref_mid = pref_match
                        if pref_mid in inactive_ms and not any(
                            open_pat.search(log_entry.name) for open_pat in open_ms_patterns
                        ):
                            target_safe_ms = pref_safe_ms
                    elif not any(
                        open_pat.search(log_entry.name) for open_pat in open_ms_patterns
                    ):
                        for _, safe_ms, pattern in ms_patterns:
                            if pattern.search(log_entry.name):
                                target_safe_ms = safe_ms
                                break
                if target_safe_ms is None:
                    continue
                dest_entry = archive_dir / target_safe_ms / "logs" / log_entry.name
                if not is_strictly_within(dest_entry, archive_dir):
                    continue
                src_key = log_entry.resolve().as_posix()
                if src_key not in seen_archived_src:
                    seen_archived_src.add(src_key)
                    archive_moves.append((log_entry, dest_entry, "log"))

        # 3. Stage reports in artifact_dir root
        if inactive_ms:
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

        # 4. Snapshots under snapshots_dir
        if snapshots_dir.is_dir() and inactive_ms:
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

        # 5. Tagged closed-wave sections in DECISIONS.md and CONTRACTS.md
        if inactive_ms:
            for doc_name in ("DECISIONS.md", "CONTRACTS.md"):
                doc_path = artifact_dir / doc_name
                if not (doc_path.exists() and doc_path.is_file() and not doc_path.is_symlink()):
                    continue
                if not is_strictly_within(doc_path, artifact_dir):
                    continue
                try:
                    original_text = doc_path.read_text(encoding="utf-8")
                except OSError:
                    continue
                updated_text, chunks = _extract_wave_sections_from_doc(
                    doc_name,
                    original_text,
                    milestones,
                    inactive_ms,
                    open_ms,
                    open_ms_patterns,
                )
                if chunks and updated_text != original_text:
                    doc_updates.append((doc_path, updated_text, chunks))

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

    docs_compacted: list[str] = []
    if args.dry_run:
        removed_out = [p.as_posix() for p in removed_files] + [p.as_posix() for p in removed_dirs]
        archived_out = [dst.as_posix() for _, dst, _ in archive_moves]
        for doc_path, _, chunks in doc_updates:
            docs_compacted.append(doc_path.as_posix())
            seen_doc_dests: set[str] = set()
            for _, safe_ms, _ in chunks:
                dest_doc = archive_dir / safe_ms / doc_path.name
                dest_posix = dest_doc.as_posix()
                if dest_posix not in seen_doc_dests:
                    seen_doc_dests.add(dest_posix)
                    archived_out.append(dest_posix)
    else:
        removed_out = []
        archived_out = []
        archived_log_count = 0
        archived_report_count = 0
        archived_snapshot_count = 0
        archived_extra_count = 0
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
                else:
                    archived_extra_count += 1
            except OSError as exc:
                failures.append(
                    f"Failed to archive '{src.as_posix()}' to '{dst.as_posix()}': {exc}"
                )
        for doc_path, updated_text, chunks in doc_updates:
            try:
                chunks_by_dest: dict[Path, list[str]] = {}
                for _, safe_ms, chunk_text in chunks:
                    dest_doc = archive_dir / safe_ms / doc_path.name
                    if not is_strictly_within(dest_doc, archive_dir):
                        continue
                    chunks_by_dest.setdefault(dest_doc, []).append(chunk_text)
                for dest_doc, dest_chunks in chunks_by_dest.items():
                    dest_doc.parent.mkdir(parents=True, exist_ok=True)
                    existing = ""
                    if dest_doc.exists() and dest_doc.is_file():
                        existing = dest_doc.read_text(encoding="utf-8").rstrip()
                    appended_body = "\n\n".join(c.strip() for c in dest_chunks if c.strip())
                    combined = (
                        f"{existing}\n\n{appended_body}\n" if existing else f"{appended_body}\n"
                    )
                    atomic_write_text(dest_doc, combined)
                    archived_out.append(dest_doc.as_posix())
                atomic_write_text(doc_path, updated_text)
                docs_compacted.append(doc_path.as_posix())
            except OSError as exc:
                failures.append(f"Failed to compact '{doc_path.as_posix()}': {exc}")

        state_changed = False
        if args.seq is not None:
            record_seq_snapshot(data, args.seq)
            state_changed = True
        if removed_out or archived_out or docs_compacted:
            arch_parts = [f"{archived_log_count} log(s)"]
            if archived_report_count:
                arch_parts.append(f"{archived_report_count} report(s)")
            if archived_snapshot_count:
                arch_parts.append(f"{archived_snapshot_count} snapshot(s)")
            if archived_extra_count:
                arch_parts.append(f"{archived_extra_count} artifact(s)")
            if docs_compacted:
                arch_parts.append(f"{len(docs_compacted)} doc(s) compacted")
            append_replan_log(
                data,
                action="gc",
                target=artifact_dir.as_posix(),
                detail=f"removed {len(removed_out)} item(s), archived {', '.join(arch_parts)}",
                reason="artifact garbage collection",
            )
            state_changed = True
        if state_changed:
            save_schedule(state_path, data)

    return removed_out, archived_out, docs_compacted, warnings, failures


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
        current_seq = int(data.get("last_milestone_seq", 0))
        if not args.dry_run and args.seq is not None and args.seq < current_seq:
            print(
                f"Error: --seq {args.seq} cannot be less than current last_milestone_seq ({current_seq}).",
                file=sys.stderr,
            )
            return 1
        default_ssh_host = str(data.get("ssh_host") or "").strip() or None
        default_repo_dir = str(data.get("repo_dir") or "").strip() or None
        removed_out, archived_out, docs_compacted, warnings, failures = _plan_and_apply_gc(
            data, artifact_dir, state_path, args
        )

    raw_ssh_arg = getattr(args, "ssh_host", None)
    eff_ssh_host = (
        str(raw_ssh_arg).strip()
        if raw_ssh_arg and str(raw_ssh_arg).strip()
        else default_ssh_host
    )
    eff_repo_dir = (
        str(args.repo_dir).strip()
        if args.repo_dir and str(args.repo_dir).strip()
        else default_repo_dir
    )

    linked_worktrees: list[str] = []
    if eff_repo_dir:
        if not args.dry_run:
            if eff_ssh_host:
                if shutil.which("ssh") is not None:
                    run_git_cmd(eff_repo_dir, ["worktree", "prune"], ssh_host=eff_ssh_host)
            else:
                repo_path = Path(eff_repo_dir)
                if repo_path.exists() and repo_path.is_dir() and shutil.which("git") is not None:
                    run_git_cmd(repo_path, ["worktree", "prune"])
        linked_worktrees = list_linked_worktrees(eff_repo_dir, ssh_host=eff_ssh_host)
        if linked_worktrees:
            repo_display = (
                eff_repo_dir.replace("\\", "/")
                if eff_ssh_host
                else Path(eff_repo_dir).as_posix()
            )
            warnings.append(
                f"Found {len(linked_worktrees)} leftover linked git worktree(s) in "
                f"{repo_display}: {', '.join(linked_worktrees)}."
            )

    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    for failure in failures:
        print(f"Error: {failure}", file=sys.stderr)

    payload = {
        "dry_run": bool(args.dry_run),
        "removed": removed_out,
        "archived": archived_out,
        "docs_compacted": docs_compacted,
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


def _parse_pct_value(entry: dict[str, Any]) -> float | None:
    """Extract remaining quota percentage (0..100) from a model or quota entry."""
    for key in (
        "quota_remaining_pct",
        "remaining_pct",
        "quota_pct",
        "pct",
        "remaining",
        "quota_remaining",
    ):
        val = entry.get(key)
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, str):
            cleaned = val.strip().rstrip("%").strip()
            if cleaned:
                try:
                    return float(cleaned)
                except ValueError:
                    continue
    for key in ("remaining_fraction", "quota_fraction"):
        val = entry.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val) * 100.0
    return None


def _parse_resets_value(entry: dict[str, Any]) -> str:
    """Extract a quota reset timestamp or duration string from a model or quota entry."""
    for key in ("quota_resets", "resets", "reset_in", "resets_at", "reset_at", "until"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _resolve_quota_vendor(
    name: str, entry: dict[str, Any] | None, catalog_models: dict[str, Any]
) -> str:
    if isinstance(entry, dict):
        raw_v = str(entry.get("vendor") or "").strip().lower()
        if raw_v and raw_v != "unknown":
            return raw_v
    inferred = infer_model_vendor(name, catalog_models)
    if inferred:
        return inferred
    low = str(name or "").strip().lower()
    if low in _KNOWN_VENDORS:
        return low
    return ""


def _extract_vendor_quotas(
    raw_payload: Any, catalog_models: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Group model and quota records by vendor, tracking max remaining pct and reset strings."""
    grouped: dict[str, dict[str, Any]] = {}

    def _record(vendor: str, pct: float | None, resets: str) -> None:
        if not vendor:
            return
        bucket = grouped.setdefault(
            vendor, {"max_pct": None, "pcts": [], "resets": []}
        )
        if pct is not None:
            bucket["pcts"].append(pct)
            if bucket["max_pct"] is None or pct > bucket["max_pct"]:
                bucket["max_pct"] = pct
        if resets:
            bucket["resets"].append(resets)

    if isinstance(raw_payload, list):
        for item in raw_payload:
            if not isinstance(item, dict):
                continue
            mid = str(
                item.get("model") or item.get("id") or item.get("name") or item.get("model_id") or ""
            ).strip()
            vendor = _resolve_quota_vendor(mid, item, catalog_models)
            _record(vendor, _parse_pct_value(item), _parse_resets_value(item))
        return grouped

    if not isinstance(raw_payload, dict):
        return grouped

    quotas_obj = raw_payload.get("quotas")
    quotas_by_key: dict[str, dict[str, Any]] = {}
    if isinstance(quotas_obj, dict):
        for qk, qv in quotas_obj.items():
            if isinstance(qv, dict):
                quotas_by_key[str(qk)] = qv
    elif isinstance(quotas_obj, list):
        for item in quotas_obj:
            if not isinstance(item, dict):
                continue
            key = str(
                item.get("model")
                or item.get("id")
                or item.get("name")
                or item.get("vendor")
                or ""
            ).strip()
            if key:
                quotas_by_key[key] = item

    models_obj = raw_payload.get("models")
    seen_quota_keys: set[str] = set()
    if isinstance(models_obj, list):
        for item in models_obj:
            if isinstance(item, str):
                mid = item.strip()
                q_entry = quotas_by_key.get(mid)
                if q_entry is not None:
                    seen_quota_keys.add(mid)
                vendor = _resolve_quota_vendor(mid, q_entry, catalog_models)
                pct = _parse_pct_value(q_entry) if q_entry else None
                resets = _parse_resets_value(q_entry) if q_entry else ""
                _record(vendor, pct, resets)
            elif isinstance(item, dict):
                mid = str(
                    item.get("model")
                    or item.get("id")
                    or item.get("name")
                    or item.get("model_id")
                    or ""
                ).strip()
                q_entry = quotas_by_key.get(mid)
                if q_entry is not None:
                    seen_quota_keys.add(mid)
                vendor = _resolve_quota_vendor(mid, item, catalog_models)
                if not vendor and q_entry is not None:
                    vendor = _resolve_quota_vendor(mid, q_entry, catalog_models)
                pct = _parse_pct_value(item)
                if pct is None and q_entry is not None:
                    pct = _parse_pct_value(q_entry)
                resets = _parse_resets_value(item)
                if not resets and q_entry is not None:
                    resets = _parse_resets_value(q_entry)
                _record(vendor, pct, resets)
    elif isinstance(models_obj, dict):
        for mid, item in models_obj.items():
            item_dict = item if isinstance(item, dict) else {}
            q_entry = quotas_by_key.get(str(mid))
            if q_entry is not None:
                seen_quota_keys.add(str(mid))
            vendor = _resolve_quota_vendor(str(mid), item_dict, catalog_models)
            pct = _parse_pct_value(item_dict)
            if pct is None and q_entry is not None:
                pct = _parse_pct_value(q_entry)
            resets = _parse_resets_value(item_dict)
            if not resets and q_entry is not None:
                resets = _parse_resets_value(q_entry)
            _record(vendor, pct, resets)

    for qk, qv in quotas_by_key.items():
        if qk in seen_quota_keys:
            continue
        vendor = _resolve_quota_vendor(qk, qv, catalog_models)
        _record(vendor, _parse_pct_value(qv), _parse_resets_value(qv))

    return grouped


def cmd_check_quota(args: argparse.Namespace, state_path: Path) -> int:
    raw_input = str(args.models_json or "").strip()
    if not raw_input:
        print("Error: --models-json must be non-empty.", file=sys.stderr)
        return 1
    min_pct = float(args.min_pct)
    if min_pct < 0.0:
        print("Error: --min-pct must be non-negative.", file=sys.stderr)
        return 1

    raw_text = raw_input
    try:
        candidate_file = Path(raw_input)
        if candidate_file.exists() and candidate_file.is_file():
            raw_text = candidate_file.read_text(encoding="utf-8")
    except OSError:
        pass

    try:
        models_payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(f"Error: Invalid JSON in --models-json: {exc}", file=sys.stderr)
        return 1

    catalog_path = Path(args.catalog) if getattr(args, "catalog", None) else None
    catalog_models = load_local_catalog_models(catalog_path)
    grouped = _extract_vendor_quotas(models_payload, catalog_models)

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    exhausted_vendors: list[str] = []
    cleared_vendors: list[str] = []
    vendor_summary: dict[str, Any] = {}

    with file_lock(state_path):
        data = load_schedule(state_path)
        cooldowns = data.setdefault("vendor_cooldowns", {})

        if getattr(args, "clear_recovered", False):
            for vendor_key in sorted(list(cooldowns.keys())):
                if not is_cooldown_active(cooldowns[vendor_key], now_iso):
                    cooldowns.pop(vendor_key, None)
                    cleared_vendors.append(vendor_key)

        for vendor in sorted(grouped):
            info = grouped[vendor]
            max_pct = info["max_pct"]
            resets_list: list[str] = info["resets"]
            vendor_summary[vendor] = {
                "max_remaining_pct": max_pct,
                "resets": resets_list,
            }
            if max_pct is None or max_pct > min_pct:
                continue

            exhausted_vendors.append(vendor)
            best_until = ""
            best_expires: str | None = None
            for r_str in resets_list:
                parsed_exp = parse_cooldown_expiry(r_str, now_dt=now_dt)
                if parsed_exp is not None:
                    if best_expires is None or parsed_exp < best_expires:
                        best_expires = parsed_exp
                        best_until = r_str
                elif not best_until:
                    best_until = r_str
            if not best_until:
                best_until = "1h"
                best_expires = parse_cooldown_expiry(best_until, now_dt=now_dt)

            existing = cooldowns.get(vendor)
            keep_existing = False
            if isinstance(existing, dict) and is_cooldown_active(existing, now_iso):
                existing_exp = str(existing.get("expires_at") or "").strip() or (
                    parse_cooldown_expiry(str(existing.get("until") or ""), now_dt=now_dt) or ""
                )
                if existing_exp:
                    if best_expires is None or existing_exp >= best_expires:
                        keep_existing = True

            if not keep_existing:
                new_entry: dict[str, Any] = {
                    "until": best_until,
                    "reason": f"quota remaining {max_pct:g}% <= {min_pct:g}%",
                    "updated_at": now_iso,
                }
                if best_expires is not None:
                    new_entry["expires_at"] = best_expires
                cooldowns[vendor] = new_entry

        discovered_vendors = sorted(grouped.keys())
        active_cooldowns = sorted(
            v for v, cd in cooldowns.items() if is_cooldown_active(cd, now_iso)
        )
        all_exhausted = bool(discovered_vendors) and all(
            v in cooldowns and is_cooldown_active(cooldowns[v], now_iso)
            for v in discovered_vendors
        )

        paused_until: str | None = None
        sleep_seconds: int | None = None
        if all_exhausted:
            candidate_expiries: list[str] = []
            for v in discovered_vendors:
                cd = cooldowns[v]
                exp = str(cd.get("expires_at") or "").strip()
                if not exp:
                    parsed = parse_cooldown_expiry(str(cd.get("until") or ""), now_dt=now_dt)
                    if parsed:
                        exp = parsed
                if exp:
                    candidate_expiries.append(exp)
            if candidate_expiries:
                paused_until = min(candidate_expiries)
                data["paused_until"] = paused_until
                target_dt = datetime.strptime(paused_until, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc
                )
                sleep_seconds = max(0, int((target_dt - now_dt).total_seconds()))
            else:
                data.pop("paused_until", None)
        else:
            data.pop("paused_until", None)

        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)

    result = {
        "vendors": vendor_summary,
        "exhausted_vendors": exhausted_vendors,
        "cleared_vendors": cleared_vendors,
        "active_cooldowns": active_cooldowns,
        "all_vendors_exhausted": all_exhausted,
        "paused_until": paused_until,
        "sleep_seconds": sleep_seconds,
    }
    print(json.dumps(result, indent=2))
    return 0


def _bundled_verifier_playbook_path() -> str | None:
    """Return resolved POSIX path to bundled verifier-playbook.md if present."""
    candidate = Path(__file__).resolve().parents[2] / "references" / "verifier-playbook.md"
    if candidate.exists() and candidate.is_file():
        return candidate.resolve().as_posix()
    return None


def cmd_prepare_isolated_review(args: argparse.Namespace, state_path: Path) -> int:
    raw_dir = str(args.artifact_dir or "").strip()
    if not raw_dir:
        print("Error: --artifact-dir must be non-empty.", file=sys.stderr)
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
            f"Error: Refusing to prepare isolated review in filesystem or drive root: {artifact_dir.resolve()}",
            file=sys.stderr,
        )
        return 1

    raw_sources = parse_csv_list(args.sources, normalize_paths=False)
    if not raw_sources:
        print("Error: --sources must include at least one file path.", file=sys.stderr)
        return 1

    source_paths: list[Path] = []
    for raw_src in raw_sources:
        src_path = Path(raw_src)
        if not src_path.exists() or not src_path.is_file():
            print(f"Error: Source file not found: {raw_src}", file=sys.stderr)
            return 1
        lower_name = src_path.name.lower()
        lower_ext = src_path.suffix.lower()
        if lower_name in ISOLATED_DISALLOWED_FILENAMES or lower_ext in ISOLATED_DISALLOWED_EXTS:
            print(
                f"Error: Disallowed source or control file for isolated review: '{src_path.name}'.",
                file=sys.stderr,
            )
            return 1
        source_paths.append(src_path)

    worker_name = (
        str(args.worker).strip() if getattr(args, "worker", None) else ""
    )
    conv_id = (
        str(args.conversation_id).strip()
        if getattr(args, "conversation_id", None)
        else ""
    )
    extra_reads = parse_csv_list(
        getattr(args, "extra_allow_read", ""), normalize_paths=False
    )

    with file_lock(state_path):
        data = load_schedule(state_path)
        tasks = data.get("tasks", {})
        if args.task not in tasks:
            print(f"Error: Task '{args.task}' not found.", file=sys.stderr)
            return 1

        safe_tid = sanitize_filename_part(args.task)
        isolated_dir = artifact_dir / "isolated" / safe_tid
        if not is_strictly_within(isolated_dir, artifact_dir):
            print(
                f"Error: Computed isolated directory escapes artifact root: {isolated_dir}",
                file=sys.stderr,
            )
            return 1

        if isolated_dir.exists():
            shutil.rmtree(isolated_dir)
        isolated_dir.mkdir(parents=True, exist_ok=True)

        manifest_items: list[dict[str, Any]] = []
        for idx, src_path in enumerate(source_paths, start=1):
            ext = src_path.suffix
            anon_name = f"item_{idx:02d}{ext}"
            dest_path = isolated_dir / anon_name
            raw_bytes = src_path.read_bytes()
            dest_path.write_bytes(raw_bytes)
            manifest_items.append(
                {
                    "index": idx,
                    "filename": anon_name,
                    "bytes": len(raw_bytes),
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                }
            )

        manifest_path = isolated_dir / "manifest.json"
        manifest_payload = {"items": manifest_items}
        atomic_write_text(
            manifest_path, json.dumps(manifest_payload, indent=2, sort_keys=False) + "\n"
        )

        allowed_read_paths = [
            isolated_dir.resolve().as_posix(),
            (artifact_dir / "briefs" / f"{safe_tid}.md").resolve().as_posix(),
        ]
        verifier_playbook = _bundled_verifier_playbook_path()
        if verifier_playbook and verifier_playbook not in allowed_read_paths:
            allowed_read_paths.append(verifier_playbook)
        for extra in extra_reads:
            resolved_extra = Path(extra).resolve().as_posix()
            if resolved_extra not in allowed_read_paths:
                allowed_read_paths.append(resolved_extra)

        reviews_dir_posix = (artifact_dir / "reviews").resolve().as_posix()
        tmp_root_posix = (artifact_dir / "tmp").resolve().as_posix()
        staged_review: dict[str, Any] = {
            "task": args.task,
            "artifact_dir": artifact_dir.resolve().as_posix(),
            "isolated_dir": isolated_dir.resolve().as_posix(),
            "allowed_read_paths": list(allowed_read_paths),
            "reviews_dir": reviews_dir_posix,
            "tmp_root": tmp_root_posix,
        }
        if worker_name:
            staged_review["worker"] = worker_name
        data.setdefault("isolated_reviews", {})[args.task] = staged_review

        registered_session = False
        if worker_name and conv_id:
            safe_worker = sanitize_filename_part(worker_name)
            allowed_write_paths = [
                reviews_dir_posix,
                (artifact_dir / "tmp" / safe_worker).resolve().as_posix(),
            ]
            now = utc_now()
            data.setdefault("isolated_sessions", {})[conv_id] = {
                "worker": worker_name,
                "task": args.task,
                "allowed_read_paths": list(allowed_read_paths),
                "allowed_write_paths": list(allowed_write_paths),
                "updated_at": now,
            }
            worker_rec = data.get("workers", {}).get(worker_name)
            if isinstance(worker_rec, dict):
                worker_rec["conversation_id"] = conv_id
                worker_rec["isolated_review"] = True
                worker_rec["allowed_read_paths"] = list(allowed_read_paths)
                worker_rec["allowed_write_paths"] = list(allowed_write_paths)
            registered_session = True

        save_schedule(state_path, data)
        if registered_session:
            sync_runtime_guards(state_path, data)

    summary = {
        "task": args.task,
        "isolated_dir": isolated_dir.as_posix(),
        "manifest_path": manifest_path.as_posix(),
        "item_count": len(manifest_items),
        "items": manifest_items,
        "registered_session": registered_session,
    }
    print(json.dumps(summary, indent=2))
    return 0
