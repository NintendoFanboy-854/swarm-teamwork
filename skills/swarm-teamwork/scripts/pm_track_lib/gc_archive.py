"""Artifact garbage collection, closed-wave archiving, and git worktree checks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any

from .storage import (
    GC_CORE_FILES, INACTIVE_TASK_STATUSES, _format_md_code, append_replan_log, atomic_write_text,
    file_lock, is_cooldown_active, is_milestone_closed, is_milestone_dropped, is_strictly_within,
    is_task_inactive, is_unsafe_root_dir, load_local_catalog_models, load_schedule, normalize_path,
    record_seq_snapshot, run_git_cmd, sanitize_filename_part, save_schedule, utc_now,
)
from .validation import compute_dag_blocking, compute_worker_reuse_facts

_WAVE_H2_RE = re.compile(
    r"^##\s+(?:\[([A-Za-z0-9_-]+)\]|Wave\s+([A-Za-z0-9_-]+)\b|([A-Za-z0-9_-]+)\s*:)",
    re.IGNORECASE,
)
_WAVE_HTML_OPEN_RE = re.compile(r"<!--\s*wave:\s*([A-Za-z0-9_-]+)\s*-->", re.IGNORECASE)
_WAVE_HTML_CLOSE_RE = re.compile(r"<!--\s*/wave:\s*([A-Za-z0-9_-]+)\s*-->", re.IGNORECASE)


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
                        if not sec_in_fence and (nxt.startswith("## ") or nxt.startswith("# ")):
                            break
                        sec_lines.append(nxt)
                        idx += 1
                    safe_ms = sanitize_filename_part(mid)
                    extracted.append((mid, safe_ms, "".join(sec_lines).strip()))
                    placeholder = f"> Archived {mid} section to archive/{safe_ms}/{doc_name}.\n"
                    if idx < total:
                        placeholder += "\n"
                    out_lines.append(placeholder)
                    continue
        out_lines.append(line)
        idx += 1

    intermediate = "".join(out_lines)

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
                        extracted.append((mid, safe_ms, "".join(block_lines).strip()))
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
        mid for mid, m in milestones.items() if is_milestone_closed(m) or is_milestone_dropped(m)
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
        for cand in (Path(ref_str), artifact_dir / ref_str):
            try:
                protected_abs.add(cand.resolve().as_posix())
            except OSError:
                pass

    for task in tasks.values():
        if (
            task.get("status") != "done"
            and not is_task_inactive(task)
            and task.get("milestone") not in inactive_ms
        ):
            for rev in task.get("reviews", []):
                if isinstance(rev, dict):
                    _register_protected(rev.get("review_file"))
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

    gc_task_statuses = {"done"} | INACTIVE_TASK_STATUSES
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
        if tasks[tid].get("status") not in gc_task_statuses:
            continue
        safe_tid = sanitize_filename_part(tid)
        if patches_dir.is_dir():
            queue_file(patches_dir / f"{safe_tid}.patch", patches_dir)
        if briefs_dir.is_dir():
            queue_file(briefs_dir / f"{safe_tid}.md", briefs_dir)

    if reviews_dir.is_dir():
        for rev_file in sorted(reviews_dir.glob("*.md"), key=lambda p: p.name):
            owner_tid = match_owner_tid(rev_file.name)
            if owner_tid is None or tasks[owner_tid].get("status") not in gc_task_statuses:
                continue
            if is_actively_referenced(rev_file):
                continue
            queue_file(rev_file, reviews_dir)

    for wname in sorted(workers):
        if workers[wname].get("status") != "killed":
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
                    if is_actively_referenced(md_file) or match_owner_tid(md_file.name) is not None:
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

        if logs_dir.is_dir():
            for log_entry in sorted(logs_dir.iterdir(), key=lambda p: p.name):
                if log_entry.is_symlink() or not (log_entry.is_file() or log_entry.is_dir()):
                    continue
                if not is_strictly_within(log_entry, logs_dir) or is_tree_actively_referenced(log_entry):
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
                    elif not any(open_pat.search(log_entry.name) for open_pat in open_ms_patterns):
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
                    doc_name, original_text, milestones, inactive_ms, open_ms, open_ms_patterns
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
                "pass --seq <N> on close-milestone, complete-task, or gc to keep completion history current."
            )

    docs_compacted: list[str] = []
    if args.dry_run:
        removed_out = [p.as_posix() for p in removed_files] + [p.as_posix() for p in removed_dirs]
        archived_out = [dst.as_posix() for _, dst, _ in archive_moves]
        for doc_path, _, chunks in doc_updates:
            docs_compacted.append(doc_path.as_posix())
            seen_doc_dests: set[str] = set()
            for _, safe_ms, _ in chunks:
                dest_posix = (archive_dir / safe_ms / doc_path.name).as_posix()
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
                    if is_strictly_within(dest_doc, archive_dir):
                        chunks_by_dest.setdefault(dest_doc, []).append(chunk_text)
                for dest_doc, dest_chunks in chunks_by_dest.items():
                    dest_doc.parent.mkdir(parents=True, exist_ok=True)
                    existing = (
                        dest_doc.read_text(encoding="utf-8").rstrip()
                        if dest_doc.exists() and dest_doc.is_file()
                        else ""
                    )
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


def _read_git_head(repo_dir: str | Path, ssh_host: str | None = None) -> str | None:
    """Read current Git HEAD commit SHA locally or over SSH, or return None."""
    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        if shutil.which("ssh") is None:
            return None
    else:
        repo_path = Path(str(repo_dir))
        if not repo_path.exists() or not repo_path.is_dir() or shutil.which("git") is None:
            return None
    proc = run_git_cmd(repo_dir, ["rev-parse", "HEAD"], ssh_host=host or None)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").strip() or None


def cmd_handoff(args: argparse.Namespace, state_path: Path) -> int:
    """Generate a plain Markdown handoff snapshot for session recovery."""
    with file_lock(state_path):
        data = load_schedule(state_path)

    eff_ssh = (
        str(getattr(args, "ssh_host", None) or "").strip()
        or str(data.get("ssh_host") or "").strip()
    ) or None
    eff_repo = (
        str(getattr(args, "repo_dir", None) or "").strip()
        or str(data.get("repo_dir") or "").strip()
    ) or None
    cat_arg = getattr(args, "catalog", None)
    if cat_arg:
        load_local_catalog_models(Path(cat_arg), strict=True)

    head_sha = _read_git_head(eff_repo, ssh_host=eff_ssh) if eff_repo else None
    worktrees = list_linked_worktrees(eff_repo, ssh_host=eff_ssh) if eff_repo else []

    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    issues: dict[str, Any] = data.get("issues", {})
    cooldowns: dict[str, Any] = data.get("vendor_cooldowns", {})
    quotas: dict[str, Any] = data.get("vendor_quotas", {})
    inactive_ms = {
        mid for mid, m in milestones.items() if is_milestone_closed(m) or is_milestone_dropped(m)
    }

    open_task_ids = sorted(
        tid
        for tid, t in tasks.items()
        if not is_task_inactive(t) and t.get("milestone") not in inactive_ms
    )
    open_set = set(open_task_ids)
    deps_map = {
        tid: [d for d in tasks[tid].get("deps", []) if d in open_set] for tid in open_task_ids
    }
    blocking = compute_dag_blocking(open_task_ids, deps_map)

    pending_ids = [
        tid
        for tid in open_task_ids
        if tasks[tid].get("status") in ("in_progress", "in_review", "blocked", "todo")
    ]
    pending_ids.sort(
        key=lambda tid: (
            -blocking.get(tid, (0, 0))[0],
            -blocking.get(tid, (0, 0))[1],
            0 if tasks[tid].get("status") in ("in_progress", "in_review", "blocked") else 1,
            tid,
        )
    )

    dead_ends_by_scope: dict[str, list[dict[str, Any]]] = {}
    for iid in sorted(issues):
        item = issues[iid]
        if isinstance(item, dict) and item.get("kind") == "dead_end":
            scope_key = str(item.get("scope") or "general").strip() or "general"
            dead_ends_by_scope.setdefault(scope_key, []).append(item)

    worker_facts = compute_worker_reuse_facts(data)

    project = str(data.get("project") or "Unnamed Project")
    now = utc_now()
    lines: list[str] = [
        f"# Session Handoff: {project}",
        "",
        f"Generated at `{now}` from {_format_md_code(state_path.as_posix())}.",
        "",
        "## Repository State",
        "",
        f"- Git HEAD: {_format_md_code(head_sha) if head_sha else 'none (not a git repository)'}",
        f"- Repository directory: {_format_md_code(eff_repo) if eff_repo else 'none'}",
    ]
    if worktrees:
        lines.append("- Linked worktrees: " + ", ".join(_format_md_code(wt) for wt in worktrees))
    else:
        lines.append("- Linked worktrees: none")

    code_rules = data.get("code_rules") if isinstance(data.get("code_rules"), dict) else {}
    last_mass = code_rules.get("last_repo_mass") if isinstance(code_rules.get("last_repo_mass"), dict) else None
    if last_mass:
        mass_desc = (
            f"source files {last_mass.get('source_files', 0)}, "
            f"source lines {last_mass.get('source_lines', 0)}, "
            f"test files {last_mass.get('test_files', 0)}, "
            f"test lines {last_mass.get('test_lines', 0)}, "
            f"estimated tokens {last_mass.get('estimated_tokens', 0)}"
        )
        net_delta = last_mass.get("net_delta")
        if isinstance(net_delta, dict):
            mass_desc += (
                f" (delta: source files {int(net_delta.get('source_files', 0)):+d}, "
                f"source lines {int(net_delta.get('source_lines', 0)):+d}, "
                f"test lines {int(net_delta.get('test_lines', 0)):+d}, "
                f"estimated tokens {int(net_delta.get('estimated_tokens', 0)):+d})"
            )
        lines.append(f"- Repository files and lines: {mass_desc}")

    anchor = data.get("request_anchor") if isinstance(data.get("request_anchor"), dict) else {}
    reqs = data.get("requirements") if isinstance(data.get("requirements"), dict) else {}
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    locked_goal = str(anchor.get("core_goal") or "").strip() if anchor.get("locked") else ""
    if locked_goal and anchor.get("provisional"):
        locked_goal += " (provisional pending user-check)"
    unconfirmed_ms = sorted(
        mid for mid, ms in milestones.items()
        if isinstance(ms, dict) and not is_milestone_dropped(ms)
        and ms.get("needs_user_check") is True and not ms.get("intent_confirmed")
    )
    lines.extend(["", "## Request Anchor and Requirements", ""])
    lines.append(f"- Locked Core Goal: {locked_goal if locked_goal else 'unlocked'}")
    if unconfirmed_ms:
        lines.append(
            "- Unconfirmed user-check milestones: " + ", ".join(_format_md_code(m) for m in unconfirmed_ms)
        )
    if reqs:
        active_must = [
            (rid, r) for rid, r in sorted(reqs.items())
            if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "must"
        ]
        active_wont = [
            (rid, r) for rid, r in sorted(reqs.items())
            if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "wont"
        ]
        if active_must:
            lines.append("- Active MUST requirements:")
            for rid, r in active_must:
                lines.append(f"  - {_format_md_code(rid)}: {str(r.get('title', '')).strip()}")
        if active_wont:
            lines.append("- Active WONT exclusions:")
            for rid, r in active_wont:
                lines.append(f"  - {_format_md_code(rid)}: {str(r.get('title', '')).strip()}")
    if sources:
        lines.extend(["", "## External Sources", ""])
        lines.append("| ID | Tier | Verified | Title | Locator |")
        lines.append("| :--- | :---: | :---: | :--- | :--- |")
        for sid in sorted(sources):
            src = sources[sid]
            if not isinstance(src, dict):
                continue
            ver_s = "yes" if src.get("verified") else "no"
            t_s = str(src.get("title", "")).replace("|", "\\|").replace("\n", " ").strip()
            lines.append(
                f"| {_format_md_code(sid)} | {src.get('tier', '-')} | {ver_s} | {t_s} | {_format_md_code(str(src.get('locator', '')))} |"
            )

    lines.extend(["", "## Active, Blocked, and Pending Tasks", ""])
    if not pending_ids:
        lines.append("No active, blocked, in-review, or pending tasks.")
    else:
        lines.append("| Task | Status | Milestone | Owner | Kind | Blocks | Depth | Dependencies |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :---: | :---: | :--- |")
        for tid in pending_ids:
            t = tasks[tid]
            b_cnt, c_dep = blocking.get(tid, (0, 0))
            deps_str = ", ".join(t.get("deps", [])) or "-"
            lines.append(
                f"| {_format_md_code(tid)} "
                f"| {_format_md_code(str(t.get('status', 'todo')))} "
                f"| {_format_md_code(str(t.get('milestone', '')))} "
                f"| {_format_md_code(str(t.get('owner_worker', '')))} "
                f"| {_format_md_code(str(t.get('kind', 'feature')))} "
                f"| {b_cnt} | {c_dep} | {_format_md_code(deps_str)} |"
            )

    lines.extend(["", "## Disproved Dead Ends", ""])
    if not dead_ends_by_scope:
        lines.append("No disproved dead ends recorded.")
    else:
        for scope_key in sorted(dead_ends_by_scope):
            lines.append(f"### Scope: {scope_key}")
            lines.append("")
            for item in dead_ends_by_scope[scope_key]:
                title = str(item.get("title") or "").replace("\n", " ").strip()
                owner = str(item.get("owner") or "-")
                lines.append(f"- {_format_md_code(str(item.get('id', '')))} ({owner}): {title}")
            lines.append("")

    lines.extend(["## Vendor Cooldowns and Quotas", ""])
    paused_until = str(data.get("paused_until") or "").strip()
    if paused_until:
        lines.append(f"- Global pause window until: {_format_md_code(paused_until)}")
    all_vendors = sorted(set(cooldowns.keys()) | set(quotas.keys()))
    if not all_vendors:
        lines.append("No vendor cooldowns or quota snapshots recorded.")
    else:
        lines.append("| Vendor | Quota Remaining | Cooldown Active | Cooldown Until | Reason |")
        lines.append("| :--- | :---: | :---: | :--- | :--- |")
        for vendor in all_vendors:
            q = quotas.get(vendor) if isinstance(quotas.get(vendor), dict) else {}
            cd = cooldowns.get(vendor) if isinstance(cooldowns.get(vendor), dict) else {}
            pct = q.get("max_remaining_pct")
            pct_str = f"{float(pct):g}%" if isinstance(pct, (int, float)) else "-"
            cd_act = "yes" if cd and is_cooldown_active(cd, now) else "no"
            cd_until = str(cd.get("expires_at") or cd.get("until") or "-") if cd else "-"
            cd_reason = str(cd.get("reason") or "-").replace("|", "\\|").replace("\n", " ") if cd else "-"
            lines.append(
                f"| {_format_md_code(vendor)} | {pct_str} | {cd_act} | {_format_md_code(cd_until)} | {cd_reason} |"
            )

    lines.extend(["", "## Active Worker Reuse Facts", ""])
    if not worker_facts:
        lines.append("No active workers currently registered.")
    else:
        lines.append("| Worker | Role | Model | Tasks Handled | Reused After Rejection | Transcript (KB) |")
        lines.append("| :--- | :--- | :--- | :---: | :---: | :---: |")
        for wname, st in sorted(worker_facts.items()):
            reused_str = "yes" if st["reused_after_rejection"] else "no"
            kb_str = f"{st['transcript_kb']:g}" if st["transcript_kb"] is not None else "-"
            lines.append(
                f"| {_format_md_code(wname)} "
                f"| {_format_md_code(st['role'])} "
                f"| {_format_md_code(st['model'])} "
                f"| {st['tasks_handled']} "
                f"| {reused_str} "
                f"| {kb_str} |"
            )

    lines.extend(["", "## First Recovery Command", ""])
    state_ref = state_path.as_posix()
    first_cmd = f"python -B scripts/pm_track.py --file {state_ref} validate"
    lines.append("```text")
    lines.append(first_cmd)
    lines.append("```")
    lines.append("")

    out_path = Path(getattr(args, "out", "HANDOFF.md") or "HANDOFF.md")
    atomic_write_text(out_path, "\n".join(lines))
    print(f"Wrote handoff snapshot to {out_path}.")
    return 0
