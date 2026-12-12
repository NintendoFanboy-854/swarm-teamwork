"""Core milestone, task, worker, verification, RAID, and render command handlers."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from typing import Any

from .render import render_progress_markdown
from .storage import (
    CLOSED_MILESTONE_STATUSES,
    DROPPED_MILESTONE_STATUSES,
    RETIRED_TASK_STATUSES,
    SCHEMA_VERSION,
    append_replan_log,
    atomic_write_text,
    file_lock,
    is_milestone_closed,
    is_milestone_dropped,
    is_safe_repo_relpath,
    is_task_retired,
    is_valid_worker_name,
    load_schedule,
    normalize_path,
    parse_csv_list,
    record_seq_snapshot,
    sanitize_filename_part,
    save_schedule,
    utc_now,
)
from .validation import (
    check_task_done_requirements,
    detect_cycles_kahn,
    validate_schedule,
)


def _find_unsafe_file_paths(raw_files: str | None) -> list[str]:
    """Return any non-empty CSV entries that fail repository-relative path safety checks."""
    if not raw_files:
        return []
    bad: list[str] = []
    for part in raw_files.split(","):
        stripped = part.strip()
        if stripped and not is_safe_repo_relpath(stripped):
            bad.append(stripped)
    return bad


_HUNK_HEADER_RE = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

_GIT_C_ESCAPES: dict[int, int] = {
    ord("a"): 0x07,
    ord("b"): 0x08,
    ord("t"): 0x09,
    ord("n"): 0x0A,
    ord("v"): 0x0B,
    ord("f"): 0x0C,
    ord("r"): 0x0D,
    ord('"'): 0x22,
    ord("\\"): 0x5C,
}


def _unquote_git_path(raw: bytes) -> str:
    """Decode a raw or Git C-quoted path token into a UTF-8 string."""
    if len(raw) >= 2 and raw.startswith(b'"') and raw.endswith(b'"'):
        inner = raw[1:-1]
        out = bytearray()
        i = 0
        n = len(inner)
        while i < n:
            b = inner[i]
            if b == ord("\\") and i + 1 < n:
                nxt = inner[i + 1]
                if nxt in _GIT_C_ESCAPES:
                    out.append(_GIT_C_ESCAPES[nxt])
                    i += 2
                elif ord("0") <= nxt <= ord("7"):
                    end = min(i + 4, n)
                    j = i + 1
                    while j < end and ord("0") <= inner[j] <= ord("7"):
                        j += 1
                    out.append(int(inner[i + 1 : j], 8) & 0xFF)
                    i = j
                else:
                    out.append(nxt)
                    i += 2
            else:
                out.append(b)
                i += 1
        return out.decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _extract_unified_header_path(raw: bytes, strip_prefix: str) -> str | None:
    """Extract and unquote the path from a unified diff '--- ' or '+++ ' header value."""
    if not raw:
        return None
    if raw.startswith(b'"'):
        i = 1
        end_idx = len(raw)
        while i < len(raw):
            if raw[i] == ord("\\"):
                i += 2
                continue
            if raw[i] == ord('"'):
                end_idx = i + 1
                break
            i += 1
        token = raw[:end_idx]
    else:
        token = raw.split(b"\t", 1)[0]
    decoded = _unquote_git_path(token)
    if not decoded or decoded == "/dev/null":
        return None
    if decoded.startswith(strip_prefix):
        decoded = decoded[len(strip_prefix) :]
    return decoded or None


def _parse_patch_header_paths(raw: bytes) -> list[str]:
    """Extract rename/copy and unified diff header paths from a patch file."""
    paths: list[str] = []
    lines = [line.rstrip(b"\r") for line in raw.split(b"\n")]
    in_git_header = False
    old_rem = 0
    new_rem = 0
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        if old_rem > 0 or new_rem > 0:
            if line.startswith(b" ") or line == b"":
                old_rem = max(0, old_rem - 1)
                new_rem = max(0, new_rem - 1)
                idx += 1
                continue
            if line.startswith(b"-"):
                old_rem = max(0, old_rem - 1)
                idx += 1
                continue
            if line.startswith(b"+"):
                new_rem = max(0, new_rem - 1)
                idx += 1
                continue
            if line.startswith(b"\\"):
                idx += 1
                continue
            old_rem = 0
            new_rem = 0

        hunk_match = _HUNK_HEADER_RE.match(line)
        if hunk_match:
            old_rem = int(hunk_match.group(2)) if hunk_match.group(2) is not None else 1
            new_rem = int(hunk_match.group(4)) if hunk_match.group(4) is not None else 1
            in_git_header = False
            idx += 1
            continue

        if line.startswith(b"diff --git "):
            in_git_header = True
            idx += 1
            continue

        if line == b"GIT binary patch":
            in_git_header = False
            idx += 1
            continue

        if in_git_header:
            matched_ext = False
            for prefix in (b"rename from ", b"rename to ", b"copy from ", b"copy to "):
                if line.startswith(prefix):
                    extracted = _unquote_git_path(line[len(prefix) :])
                    if extracted:
                        paths.append(extracted)
                    matched_ext = True
                    break
            if matched_ext:
                idx += 1
                continue

        if (
            line.startswith(b"--- ")
            and idx + 1 < total
            and lines[idx + 1].startswith(b"+++ ")
        ):
            old_path = _extract_unified_header_path(line[4:], "a/")
            new_path = _extract_unified_header_path(lines[idx + 1][4:], "b/")
            if old_path:
                paths.append(old_path)
            if new_path:
                paths.append(new_path)
            idx += 2
            continue

        idx += 1
    return paths


def _parse_git_numstat_z(raw: bytes) -> list[str]:
    """Parse NUL-delimited output of 'git apply --numstat -z' into file paths."""
    paths: list[str] = []
    tokens = raw.split(b"\x00")
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if not tok:
            idx += 1
            continue
        parts = tok.split(b"\t", 2)
        if len(parts) < 3:
            idx += 1
            continue
        path_part = parts[2]
        if path_part == b"":
            if idx + 1 < len(tokens) and tokens[idx + 1]:
                paths.append(tokens[idx + 1].decode("utf-8", errors="replace"))
            if idx + 2 < len(tokens) and tokens[idx + 2]:
                paths.append(tokens[idx + 2].decode("utf-8", errors="replace"))
            idx += 3
        else:
            paths.append(path_part.decode("utf-8", errors="replace"))
            idx += 1
    return paths


def _parse_git_status_z(raw: bytes) -> list[str]:
    """Parse NUL-delimited output of 'git status --porcelain=v1 -z' into file paths."""
    paths: list[str] = []
    tokens = raw.split(b"\x00")
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if not tok or len(tok) < 4:
            idx += 1
            continue
        xy = tok[:2].decode("ascii", errors="replace")
        path_str = tok[3:].decode("utf-8", errors="replace")
        if path_str:
            paths.append(path_str)
        if "R" in xy or "C" in xy:
            if idx + 1 < len(tokens) and tokens[idx + 1]:
                paths.append(tokens[idx + 1].decode("utf-8", errors="replace"))
            idx += 2
        else:
            idx += 1
    return paths


def _run_verify_file_check(
    *,
    allowed_files: set[str],
    repo_path: Path,
    base_ref: str | None,
    patch_file: str | None,
    state_path: Path,
    log_dir: Path,
) -> tuple[bool, str]:
    """Check modified files against task ownership via git and return (passed, report)."""
    if shutil.which("git") is None:
        return False, "[pm_track --check-files] FAILED: git executable not found on PATH."

    if patch_file is not None:
        patch_path = Path(patch_file)
        if not patch_path.exists() or not patch_path.is_file():
            return (
                False,
                f"[pm_track --check-files] FAILED: patch file not found: {patch_file}",
            )
        cmd = ["git"]
        if repo_path.exists() and repo_path.is_dir():
            cmd.extend(["-C", str(repo_path)])
        cmd.extend(["apply", "--numstat", "-z", str(patch_path.resolve())])
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if proc.returncode != 0:
            err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
            return (
                False,
                f"[pm_track --check-files] FAILED: git apply --numstat failed: {err_msg}",
            )
        raw_paths = _parse_git_numstat_z(proc.stdout or b"")
        try:
            patch_bytes = patch_path.read_bytes()
        except OSError as exc:
            return (
                False,
                f"[pm_track --check-files] FAILED: could not read patch file '{patch_file}': {exc}",
            )
        raw_paths.extend(_parse_patch_header_paths(patch_bytes))
    else:
        rev_proc = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--show-toplevel"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if rev_proc.returncode != 0:
            err_msg = rev_proc.stderr.decode("utf-8", errors="replace").strip()
            return (
                False,
                f"[pm_track --check-files] FAILED: git rev-parse failed in '{repo_path.as_posix()}': {err_msg}",
            )
        git_root = Path(rev_proc.stdout.decode("utf-8", errors="replace").strip()).resolve()

        status_proc = subprocess.run(
            [
                "git",
                "-C",
                str(git_root),
                "status",
                "--porcelain=v1",
                "-z",
                "--untracked-files=all",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if status_proc.returncode != 0:
            err_msg = status_proc.stderr.decode("utf-8", errors="replace").strip()
            return (
                False,
                f"[pm_track --check-files] FAILED: git status failed: {err_msg}",
            )
        candidate_paths = _parse_git_status_z(status_proc.stdout or b"")

        if base_ref:
            diff_proc = subprocess.run(
                ["git", "-C", str(git_root), "diff", "--name-only", "--no-renames", "-z", base_ref],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )
            if diff_proc.returncode != 0:
                err_msg = diff_proc.stderr.decode("utf-8", errors="replace").strip()
                return (
                    False,
                    f"[pm_track --check-files] FAILED: git diff against '{base_ref}' failed: {err_msg}",
                )
            for token in (diff_proc.stdout or b"").split(b"\x00"):
                if token:
                    candidate_paths.append(token.decode("utf-8", errors="replace"))

        resolved_state = state_path.resolve()
        resolved_lock = (state_path.parent / f"{state_path.name}.lock").resolve()
        resolved_log_dir = log_dir.resolve()
        raw_paths = []
        for rel_p in candidate_paths:
            try:
                abs_p = (git_root / rel_p).resolve()
            except OSError:
                abs_p = None
            if abs_p is not None:
                if abs_p == resolved_state or abs_p == resolved_lock:
                    continue
                if abs_p == resolved_log_dir or abs_p.is_relative_to(resolved_log_dir):
                    continue
            raw_paths.append(rel_p)

    touched_norm = sorted({norm for p in raw_paths if (norm := normalize_path(p))})
    unauthorized = [p for p in touched_norm if p not in allowed_files]
    if unauthorized:
        return (
            False,
            "[pm_track --check-files] FAILED: unauthorized file(s) outside task ownership: "
            + ", ".join(unauthorized),
        )
    return (
        True,
        f"[pm_track --check-files] PASSED: {len(touched_norm)} touched file(s) within task ownership.",
    )


def cmd_init(args: argparse.Namespace, state_path: Path) -> int:
    if args.wip_author < 1 or args.wip_review < 1:
        print("Error: --wip-author and --wip-review must be at least 1.", file=sys.stderr)
        return 1
    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "project": args.project,
        "profile": args.profile,
        "depth": args.depth,
        "wip_author": args.wip_author,
        "wip_review": args.wip_review,
        "integrity_mode": args.integrity_mode,
        "last_milestone_seq": 0,
        "milestones": {},
        "tasks": {},
        "workers": {},
        "raid": {},
        "burnup_history": [],
        "replan_log": [],
        "vendor_cooldowns": {},
    }
    with file_lock(state_path):
        save_schedule(state_path, data)
    print(f"Initialized schedule at {state_path} for project '{args.project}'.")
    return 0


def cmd_add_milestone(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.setdefault("milestones", {})
        if args.id in milestones:
            print(f"Error: Milestone '{args.id}' already exists.", file=sys.stderr)
            return 1
        status = args.status if args.status else ("active" if args.active else "planned")
        active_flag = (
            bool(args.active)
            if status not in CLOSED_MILESTONE_STATUSES and status not in DROPPED_MILESTONE_STATUSES
            else False
        )
        if status == "active":
            active_flag = True
        milestones[args.id] = {
            "id": args.id,
            "title": args.title,
            "active": active_flag,
            "status": status,
        }
        save_schedule(state_path, data)
    print(f"Added milestone '{args.id}' ({status}).")
    return 0


def cmd_close_milestone(args: argparse.Namespace, state_path: Path) -> int:
    if args.seq is not None and args.seq < 0:
        print("Error: --seq must be non-negative.", file=sys.stderr)
        return 1
    stale_seq_warning = False
    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        if args.id not in milestones:
            print(f"Error: Milestone '{args.id}' not found.", file=sys.stderr)
            return 1
        if is_milestone_dropped(milestones[args.id]):
            print(
                f"Error: Cannot close milestone '{args.id}' because it is already dropped.",
                file=sys.stderr,
            )
            return 1

        blockers: list[str] = []
        for rid, item in sorted(data.get("raid", {}).items()):
            if (
                item.get("milestone") == args.id
                and item.get("status") == "open"
                and item.get("severity") == "high"
            ):
                blockers.append(f"open high-severity RAID '{rid}'")

        tasks = data.get("tasks", {})
        for tid, t in sorted(tasks.items()):
            if (
                t.get("milestone") == args.id
                and t.get("status") != "done"
                and not is_task_retired(t)
            ):
                blockers.append(f"incomplete task '{tid}' ({t.get('status')})")

        closed_or_dropped_other = {
            mid
            for mid, m in milestones.items()
            if mid == args.id or is_milestone_closed(m) or is_milestone_dropped(m)
        }
        ms_non_retired_tasks = [
            t
            for t in tasks.values()
            if t.get("milestone") == args.id and not is_task_retired(t)
        ]
        ms_owners = {
            t.get("owner_worker")
            for t in ms_non_retired_tasks
            if t.get("owner_worker")
        }
        ms_in_flight_owners = {
            t.get("owner_worker")
            for t in ms_non_retired_tasks
            if t.get("status") in ("in_progress", "in_review") and t.get("owner_worker")
        }
        other_active_task_owners = {
            t.get("owner_worker")
            for t in tasks.values()
            if t.get("milestone") not in closed_or_dropped_other
            and t.get("status") != "done"
            and not is_task_retired(t)
            and t.get("owner_worker")
        }
        for wname, worker in sorted(data.get("workers", {}).items()):
            if worker.get("status") == "active" and (
                worker.get("milestone") == args.id
                or wname in ms_in_flight_owners
                or (
                    worker.get("milestone") is None
                    and wname in ms_owners
                    and wname not in other_active_task_owners
                )
            ):
                blockers.append(f"active worker '{wname}'")

        if blockers and not args.force:
            print(
                f"Error: Cannot close milestone '{args.id}': {', '.join(blockers)}. "
                "Resolve them first or pass --force.",
                file=sys.stderr,
            )
            return 1

        milestones[args.id]["active"] = False
        milestones[args.id]["status"] = "closed"
        if args.seq is not None:
            record_seq_snapshot(data, args.seq)
        elif int(data.get("last_milestone_seq", 0)) == 0:
            stale_seq_warning = True
        save_schedule(state_path, data)
    if stale_seq_warning:
        print(
            f"WARNING: last_milestone_seq is still 0 after closing milestone '{args.id}'. "
            "Pass --seq <N> or run 'set-seq --seq <N>' to keep burnup history current.",
            file=sys.stderr,
        )
    print(f"Closed milestone '{args.id}'.")
    return 0


def cmd_activate_milestone(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        if args.id not in milestones:
            print(f"Error: Milestone '{args.id}' not found.", file=sys.stderr)
            return 1

        ms = milestones[args.id]
        if is_milestone_closed(ms) or is_milestone_dropped(ms):
            print(
                f"Error: Cannot activate milestone '{args.id}' because its status is '{ms.get('status')}'.",
                file=sys.stderr,
            )
            return 1

        ms["active"] = True
        ms["status"] = "active"

        deactivated: list[str] = []
        if args.deactivate_others:
            for other_id, other_ms in sorted(milestones.items()):
                if other_id == args.id:
                    continue
                if is_milestone_closed(other_ms) or is_milestone_dropped(other_ms):
                    continue
                if other_ms.get("active") or other_ms.get("status") == "active":
                    other_ms["active"] = False
                    if other_ms.get("status") == "active":
                        other_ms["status"] = "planned"
                    deactivated.append(other_id)

        detail = "active=True, status=active"
        if deactivated:
            detail += f"; deactivated {', '.join(deactivated)}"
        reason = args.reason.strip() if args.reason and args.reason.strip() else "milestone activation"
        append_replan_log(data, "activate-milestone", args.id, detail, reason)
        save_schedule(state_path, data)
    print(f"Activated milestone '{args.id}'.")
    return 0


def cmd_drop_milestone(args: argparse.Namespace, state_path: Path) -> int:
    reason = args.reason.strip()
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1
    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        if args.id not in milestones:
            print(f"Error: Milestone '{args.id}' not found.", file=sys.stderr)
            return 1

        ms = milestones[args.id]
        if is_milestone_closed(ms):
            print(
                f"Error: Cannot drop milestone '{args.id}' because it is already closed/completed "
                f"(status '{ms.get('status')}').",
                file=sys.stderr,
            )
            return 1
        if is_milestone_dropped(ms):
            print(f"Error: Milestone '{args.id}' is already dropped.", file=sys.stderr)
            return 1

        tasks = data.get("tasks", {})
        done_in_ms = sorted(
            tid
            for tid, t in tasks.items()
            if t.get("milestone") == args.id and t.get("status") == "done"
        )
        if done_in_ms:
            print(
                f"Error: Cannot drop milestone '{args.id}' because it contains done tasks: "
                f"{', '.join(done_in_ms)}.",
                file=sys.stderr,
            )
            return 1

        ms_non_retired_tasks = {
            tid: t
            for tid, t in tasks.items()
            if t.get("milestone") == args.id and not is_task_retired(t)
        }
        ms_non_retired_ids = set(ms_non_retired_tasks.keys())

        inactive_other_milestones = {
            mid
            for mid, m in milestones.items()
            if mid == args.id or is_milestone_closed(m) or is_milestone_dropped(m)
        }
        ms_owners = {
            t.get("owner_worker")
            for t in ms_non_retired_tasks.values()
            if t.get("owner_worker")
        }
        ms_in_flight_owners = {
            t.get("owner_worker")
            for t in ms_non_retired_tasks.values()
            if t.get("status") in ("in_progress", "in_review") and t.get("owner_worker")
        }
        other_active_task_owners = {
            t.get("owner_worker")
            for t in tasks.values()
            if t.get("milestone") not in inactive_other_milestones
            and t.get("status") != "done"
            and not is_task_retired(t)
            and t.get("owner_worker")
        }

        active_workers = sorted(
            wname
            for wname, w in data.get("workers", {}).items()
            if w.get("status") == "active"
            and (
                w.get("milestone") == args.id
                or wname in ms_in_flight_owners
                or (
                    w.get("milestone") is None
                    and wname in ms_owners
                    and wname not in other_active_task_owners
                )
            )
        )
        if active_workers:
            print(
                f"Error: Cannot drop milestone '{args.id}' while active workers are assigned: "
                f"{', '.join(active_workers)}.",
                file=sys.stderr,
            )
            return 1

        external_dependents: dict[str, list[str]] = {}
        for tid, t in sorted(tasks.items()):
            if tid in ms_non_retired_ids or is_task_retired(t):
                continue
            hit_deps = [d for d in t.get("deps", []) if d in ms_non_retired_ids]
            if hit_deps:
                external_dependents[tid] = hit_deps

        if external_dependents and not args.detach_deps:
            details = ", ".join(
                f"{tid} (depends on {', '.join(deps)})"
                for tid, deps in external_dependents.items()
            )
            print(
                f"Error: Cannot drop milestone '{args.id}' because external non-retired tasks "
                f"depend on its tasks: {details}. Pass --detach-deps to detach them.",
                file=sys.stderr,
            )
            return 1

        now = utc_now()
        if external_dependents and args.detach_deps:
            for tid in external_dependents:
                tasks[tid]["deps"] = [
                    d for d in tasks[tid].get("deps", []) if d not in ms_non_retired_ids
                ]
                tasks[tid]["updated_at"] = now

        cancelled_ids = sorted(ms_non_retired_ids)
        for tid in cancelled_ids:
            tasks[tid]["status"] = "cancelled"
            tasks[tid]["retired_reason"] = f"Milestone '{args.id}' dropped: {reason}"
            tasks[tid].setdefault("replaced_by", None)
            tasks[tid]["updated_at"] = now

        ms["active"] = False
        ms["status"] = "dropped"
        ms["dropped_reason"] = reason

        detail_parts = ["status -> dropped"]
        if cancelled_ids:
            detail_parts.append(f"cancelled tasks: {', '.join(cancelled_ids)}")
        if external_dependents:
            detail_parts.append(f"detached deps on: {', '.join(sorted(external_dependents))}")
        append_replan_log(data, "drop-milestone", args.id, "; ".join(detail_parts), reason)
        save_schedule(state_path, data)
    print(f"Dropped milestone '{args.id}' ({len(cancelled_ids)} task(s) cancelled).")
    return 0


def cmd_add_task(args: argparse.Namespace, state_path: Path) -> int:
    if args.optimistic < 0 or args.likely < 0 or args.pessimistic < 0:
        print("Error: PERT estimates must be non-negative.", file=sys.stderr)
        return 1
    if not (args.optimistic <= args.likely <= args.pessimistic):
        print(
            "Error: PERT estimates must satisfy optimistic <= likely <= pessimistic.",
            file=sys.stderr,
        )
        return 1
    unsafe_files = _find_unsafe_file_paths(args.files)
    if unsafe_files:
        print(
            f"Error: Unsafe file path(s) in --files: {', '.join(unsafe_files)}. "
            "Paths must be relative inside the repository without '..' or drive prefixes.",
            file=sys.stderr,
        )
        return 1
    files = parse_csv_list(args.files, normalize_paths=True)
    deps = parse_csv_list(args.deps, normalize_paths=False)

    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        tasks = data.setdefault("tasks", {})
        if args.id in tasks:
            print(f"Error: Task '{args.id}' already exists.", file=sys.stderr)
            return 1
        if args.milestone not in milestones:
            print(f"Error: Milestone '{args.milestone}' does not exist.", file=sys.stderr)
            return 1
        target_ms = milestones[args.milestone]
        if is_milestone_closed(target_ms) or is_milestone_dropped(target_ms):
            print(
                f"Error: Cannot add task '{args.id}' to milestone '{args.milestone}' "
                f"because its status is '{target_ms.get('status')}'.",
                file=sys.stderr,
            )
            return 1

        now = utc_now()
        tasks[args.id] = {
            "id": args.id,
            "milestone": args.milestone,
            "title": args.title,
            "owner_worker": args.owner_worker,
            "files": files,
            "deps": deps,
            "optimistic": float(args.optimistic),
            "likely": float(args.likely),
            "pessimistic": float(args.pessimistic),
            "wave": args.wave,
            "status": "todo",
            "commit": None,
            "verifications": [],
            "signoffs": [],
            "rejection_rounds": 0,
            "created_at": now,
            "updated_at": now,
        }
        save_schedule(state_path, data)
    print(f"Added task '{args.id}' under milestone '{args.milestone}'.")
    return 0


def cmd_set_task_status(args: argparse.Namespace, state_path: Path) -> int:
    new_status = args.status
    if new_status in RETIRED_TASK_STATUSES:
        print(
            f"Error: Cannot set status '{new_status}' via set-task-status. "
            "Use 'supersede-task' so dependency checks and replan_log are enforced.",
            file=sys.stderr,
        )
        return 1

    inherit_warning: str | None = None
    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        tasks = data.get("tasks", {})
        workers = data.get("workers", {})
        if args.id not in tasks:
            print(f"Error: Task '{args.id}' not found.", file=sys.stderr)
            return 1

        task = tasks[args.id]
        current_status = task.get("status", "todo")

        if is_task_retired(task):
            print(
                f"Error: Cannot change status of retired task '{args.id}' "
                f"(status '{current_status}').",
                file=sys.stderr,
            )
            return 1

        reopened = False
        reopen_reason = ""
        if current_status == "done" and new_status != "done":
            reopen_reason = args.reason.strip() if args.reason else ""
            if not getattr(args, "reopen", False) or not reopen_reason:
                print(
                    f"Error: Cannot move done task '{args.id}' back to '{new_status}' "
                    "without --reopen and a non-empty --reason.",
                    file=sys.stderr,
                )
                return 1
            blocked_downstream = sorted(
                tid
                for tid, t in tasks.items()
                if tid != args.id
                and not is_task_retired(t)
                and args.id in t.get("deps", [])
                and t.get("status") in ("in_progress", "in_review", "done")
            )
            if blocked_downstream:
                print(
                    f"Error: Cannot reopen task '{args.id}' because downstream dependent "
                    f"task(s) are already in_progress, in_review, or done: {', '.join(blocked_downstream)}.",
                    file=sys.stderr,
                )
                return 1
            reopened = True

        dropped_milestones = {
            mid for mid, m in milestones.items() if is_milestone_dropped(m)
        }

        if new_status in ("in_progress", "in_review"):
            for dep_id in task.get("deps", []):
                dep_task = tasks.get(dep_id)
                if dep_task is None:
                    print(
                        f"Error: Cannot move task '{args.id}' to '{new_status}': "
                        f"dependency '{dep_id}' does not exist.",
                        file=sys.stderr,
                    )
                    return 1
                if dep_task.get("status") != "done":
                    print(
                        f"Error: Cannot move task '{args.id}' to '{new_status}': "
                        f"dependency '{dep_id}' is '{dep_task.get('status')}', not 'done'.",
                        file=sys.stderr,
                    )
                    return 1

            my_files = {
                norm
                for raw in task.get("files", [])
                if (norm := normalize_path(str(raw)))
            }
            if my_files:
                active_overlaps: list[str] = []
                for other_id, other in sorted(tasks.items()):
                    if other_id == args.id:
                        continue
                    if is_task_retired(other):
                        continue
                    if other.get("milestone") in dropped_milestones:
                        continue
                    if other.get("status") not in ("in_progress", "in_review"):
                        continue
                    other_files = {
                        norm
                        for raw in other.get("files", [])
                        if (norm := normalize_path(str(raw)))
                    }
                    shared = sorted(my_files & other_files)
                    if shared:
                        active_overlaps.append(
                            f"{other_id} ({other.get('status')}): {', '.join(shared)}"
                        )
                if active_overlaps:
                    print(
                        f"Error: Cannot move task '{args.id}' to '{new_status}' due to active "
                        f"file ownership overlap with {'; '.join(active_overlaps)}.",
                        file=sys.stderr,
                    )
                    return 1

        if new_status == "in_progress" and current_status != "in_progress":
            wip_author = int(data.get("wip_author", 3))
            active_count = sum(1 for t in tasks.values() if t.get("status") == "in_progress")
            if active_count + 1 > wip_author:
                print(
                    f"Error: Authoring WIP limit reached ({active_count}/{wip_author}). "
                    f"Cannot move task '{args.id}' to 'in_progress'.",
                    file=sys.stderr,
                )
                return 1

        if new_status == "in_review" and current_status != "in_review":
            wip_review = int(data.get("wip_review", 2))
            review_count = sum(1 for t in tasks.values() if t.get("status") == "in_review")
            if review_count + 1 > wip_review:
                print(
                    f"Error: Review WIP limit reached ({review_count}/{wip_review}). "
                    f"Cannot move task '{args.id}' to 'in_review'.",
                    file=sys.stderr,
                )
                return 1

        if new_status == "done":
            done_errors = check_task_done_requirements(data, task)
            if done_errors:
                print(f"Error: Cannot transition task '{args.id}' to 'done':", file=sys.stderr)
                for err in done_errors:
                    print(f"  - {err}", file=sys.stderr)
                return 1

        if new_status == "in_progress" and current_status != "in_progress":
            owner_name = str(task.get("owner_worker", "")).strip()
            owner_w = workers.get(owner_name) if owner_name else None
            if (
                task.get("files")
                and isinstance(owner_w, dict)
                and owner_w.get("status") == "active"
                and owner_w.get("workspace") == "inherit"
            ):
                other_inherit_tasks: list[str] = []
                for other_id, other in sorted(tasks.items()):
                    if other_id == args.id:
                        continue
                    if other.get("status") != "in_progress":
                        continue
                    if other.get("milestone") in dropped_milestones:
                        continue
                    if not other.get("files"):
                        continue
                    other_owner = str(other.get("owner_worker", "")).strip()
                    other_w = workers.get(other_owner) if other_owner else None
                    if (
                        isinstance(other_w, dict)
                        and other_w.get("status") == "active"
                        and other_w.get("workspace") == "inherit"
                    ):
                        other_inherit_tasks.append(f"{other_id} ({other_owner})")
                if other_inherit_tasks:
                    concurrent = ", ".join([f"{args.id} ({owner_name})", *other_inherit_tasks])
                    inherit_warning = (
                        "WARNING: Multiple 'workspace: inherit' write tasks are concurrently "
                        f"'in_progress' ({concurrent}). Ensure each worker uses an isolated "
                        "remote or linked git worktree."
                    )

        task["status"] = new_status
        if new_status == "done":
            owner_name = str(task.get("owner_worker", "")).strip()
            owner_w = workers.get(owner_name) if owner_name else None
            if isinstance(owner_w, dict):
                raw_model = owner_w.get("model")
                if raw_model and str(raw_model).strip():
                    task["completed_model"] = str(raw_model).strip()
        if reopened:
            task.pop("completed_model", None)
            append_replan_log(
                data,
                "reopen-task",
                args.id,
                f"done -> {new_status}",
                reopen_reason,
            )
        if args.commit is not None:
            task["commit"] = args.commit
        task["updated_at"] = utc_now()
        save_schedule(state_path, data)
    if inherit_warning:
        print(inherit_warning, file=sys.stderr)
    print(f"Task '{args.id}' status set to '{new_status}'.")
    return 0


def cmd_update_task(args: argparse.Namespace, state_path: Path) -> int:
    if args.title is not None and not args.title.strip():
        print("Error: --title must be non-empty.", file=sys.stderr)
        return 1
    if args.owner_worker is not None and not args.owner_worker.strip():
        print("Error: --owner-worker must be non-empty.", file=sys.stderr)
        return 1
    if args.files is not None:
        unsafe_files = _find_unsafe_file_paths(args.files)
        if unsafe_files:
            print(
                f"Error: Unsafe file path(s) in --files: {', '.join(unsafe_files)}. "
                "Paths must be relative inside the repository without '..' or drive prefixes.",
                file=sys.stderr,
            )
            return 1

    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        tasks = data.get("tasks", {})
        if args.id not in tasks:
            print(f"Error: Task '{args.id}' not found.", file=sys.stderr)
            return 1

        task = tasks[args.id]
        current_status = task.get("status", "todo")
        if current_status == "done" or is_task_retired(task):
            print(
                f"Error: Cannot update task '{args.id}' because its status is '{current_status}'.",
                file=sys.stderr,
            )
            return 1

        new_milestone = args.milestone if args.milestone is not None else task.get("milestone")
        if args.milestone is not None:
            if new_milestone not in milestones:
                print(f"Error: Milestone '{new_milestone}' does not exist.", file=sys.stderr)
                return 1
            target_ms = milestones[new_milestone]
            if is_milestone_closed(target_ms) or is_milestone_dropped(target_ms):
                print(
                    f"Error: Cannot move task '{args.id}' to milestone '{new_milestone}' "
                    f"(status '{target_ms.get('status')}').",
                    file=sys.stderr,
                )
                return 1

        new_opt = float(args.optimistic) if args.optimistic is not None else float(task.get("optimistic", 1.0))
        new_likely = float(args.likely) if args.likely is not None else float(task.get("likely", 2.0))
        new_pess = float(args.pessimistic) if args.pessimistic is not None else float(task.get("pessimistic", 3.0))
        if any(v is not None for v in (args.optimistic, args.likely, args.pessimistic)):
            if new_opt < 0 or new_likely < 0 or new_pess < 0:
                print("Error: PERT estimates must be non-negative.", file=sys.stderr)
                return 1
            if not (new_opt <= new_likely <= new_pess):
                print(
                    "Error: PERT estimates must satisfy optimistic <= likely <= pessimistic.",
                    file=sys.stderr,
                )
                return 1

        new_deps = (
            parse_csv_list(args.deps, normalize_paths=False)
            if args.deps is not None
            else list(task.get("deps", []))
        )
        if args.deps is not None:
            if args.id in new_deps:
                print(f"Error: Task '{args.id}' cannot depend on itself.", file=sys.stderr)
                return 1
            for dep_id in new_deps:
                if dep_id not in tasks:
                    print(
                        f"Error: Dependency task '{dep_id}' does not exist.",
                        file=sys.stderr,
                    )
                    return 1
                if is_task_retired(tasks[dep_id]):
                    print(
                        f"Error: Cannot depend on retired task '{dep_id}' "
                        f"(status '{tasks[dep_id].get('status')}').",
                        file=sys.stderr,
                    )
                    return 1

            non_retired_ids = sorted(tid for tid, t in tasks.items() if not is_task_retired(t))
            non_retired_set = set(non_retired_ids)
            candidate_deps_map = {
                tid: (
                    [d for d in new_deps if d in non_retired_set]
                    if tid == args.id
                    else [d for d in tasks[tid].get("deps", []) if d in non_retired_set]
                )
                for tid in non_retired_ids
            }
            _, cycle_nodes, _ = detect_cycles_kahn(non_retired_ids, candidate_deps_map)
            if cycle_nodes:
                print(
                    f"Error: Updating dependencies on '{args.id}' introduces a DAG cycle "
                    f"involving: {', '.join(cycle_nodes)}.",
                    file=sys.stderr,
                )
                return 1

        new_files = (
            parse_csv_list(args.files, normalize_paths=True)
            if args.files is not None
            else list(task.get("files", []))
        )
        if args.files is not None:
            other_file_owners: dict[str, list[str]] = {}
            for tid, other in sorted(tasks.items()):
                if tid == args.id:
                    continue
                if other.get("status") == "done" or is_task_retired(other):
                    continue
                for raw_file in other.get("files", []):
                    norm = normalize_path(str(raw_file))
                    if norm:
                        other_file_owners.setdefault(norm, []).append(tid)
            overlaps = [
                f"'{path_str}' (owned by {', '.join(other_file_owners[path_str])})"
                for path_str in new_files
                if path_str in other_file_owners
            ]
            if overlaps:
                print(
                    f"Error: File ownership overlap for task '{args.id}': {'; '.join(overlaps)}.",
                    file=sys.stderr,
                )
                return 1

        changes: list[str] = []
        if args.title is not None and args.title != task.get("title"):
            changes.append(f"title: {task.get('title')} -> {args.title}")
            task["title"] = args.title
        if args.milestone is not None and new_milestone != task.get("milestone"):
            changes.append(f"milestone: {task.get('milestone')} -> {new_milestone}")
            task["milestone"] = new_milestone
        if args.owner_worker is not None and args.owner_worker != task.get("owner_worker"):
            changes.append(f"owner_worker: {task.get('owner_worker')} -> {args.owner_worker}")
            task["owner_worker"] = args.owner_worker
        if args.files is not None and new_files != task.get("files", []):
            changes.append(f"files: {task.get('files', [])} -> {new_files}")
            task["files"] = new_files
        if args.deps is not None and new_deps != task.get("deps", []):
            changes.append(f"deps: {task.get('deps', [])} -> {new_deps}")
            task["deps"] = new_deps
        if args.optimistic is not None and new_opt != float(task.get("optimistic", 1.0)):
            changes.append(f"optimistic: {task.get('optimistic')} -> {new_opt}")
            task["optimistic"] = new_opt
        if args.likely is not None and new_likely != float(task.get("likely", 2.0)):
            changes.append(f"likely: {task.get('likely')} -> {new_likely}")
            task["likely"] = new_likely
        if args.pessimistic is not None and new_pess != float(task.get("pessimistic", 3.0)):
            changes.append(f"pessimistic: {task.get('pessimistic')} -> {new_pess}")
            task["pessimistic"] = new_pess
        if args.wave is not None and args.wave != task.get("wave"):
            changes.append(f"wave: {task.get('wave')} -> {args.wave}")
            task["wave"] = args.wave

        task["updated_at"] = utc_now()
        detail = "; ".join(changes) if changes else "no field changes"
        reason = args.reason.strip() if args.reason and args.reason.strip() else "plan update"
        append_replan_log(data, "update-task", args.id, detail, reason)
        save_schedule(state_path, data)
    print(f"Updated task '{args.id}': {detail}.")
    return 0


def cmd_supersede_task(args: argparse.Namespace, state_path: Path) -> int:
    reason = args.reason.strip()
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1
    if args.rewire_deps and args.detach_deps:
        print(
            "Error: --rewire-deps and --detach-deps cannot be used together.",
            file=sys.stderr,
        )
        return 1
    if args.rewire_deps and not args.replaced_by:
        print(
            "Error: --rewire-deps requires --replaced-by.",
            file=sys.stderr,
        )
        return 1

    with file_lock(state_path):
        data = load_schedule(state_path)
        tasks = data.get("tasks", {})
        if args.id not in tasks:
            print(f"Error: Task '{args.id}' not found.", file=sys.stderr)
            return 1

        task = tasks[args.id]
        current_status = task.get("status", "todo")
        if current_status == "done":
            print(
                f"Error: Cannot retire task '{args.id}' because it is already 'done'.",
                file=sys.stderr,
            )
            return 1
        if is_task_retired(task):
            print(
                f"Error: Task '{args.id}' is already retired (status '{current_status}').",
                file=sys.stderr,
            )
            return 1

        if args.replaced_by is not None:
            if args.replaced_by == args.id:
                print(
                    f"Error: Task '{args.id}' cannot be replaced by itself.",
                    file=sys.stderr,
                )
                return 1
            if args.replaced_by not in tasks:
                print(
                    f"Error: Replacement task '{args.replaced_by}' does not exist.",
                    file=sys.stderr,
                )
                return 1
            if is_task_retired(tasks[args.replaced_by]):
                print(
                    f"Error: Replacement task '{args.replaced_by}' is retired "
                    f"(status '{tasks[args.replaced_by].get('status')}').",
                    file=sys.stderr,
                )
                return 1

        downstream = sorted(
            tid
            for tid, t in tasks.items()
            if tid != args.id
            and not is_task_retired(t)
            and args.id in t.get("deps", [])
        )

        rewired_map: dict[str, list[str]] = {}
        if args.rewire_deps and args.replaced_by:
            for tid in downstream:
                new_dep_list: list[str] = []
                seen: set[str] = set()
                for d in tasks[tid].get("deps", []):
                    mapped = args.replaced_by if d == args.id else d
                    if mapped not in seen:
                        seen.add(mapped)
                        new_dep_list.append(mapped)
                rewired_map[tid] = new_dep_list

            remaining_ids = sorted(
                tid for tid, t in tasks.items() if tid != args.id and not is_task_retired(t)
            )
            remaining_set = set(remaining_ids)
            candidate_deps_map = {
                tid: [
                    d
                    for d in (rewired_map[tid] if tid in rewired_map else tasks[tid].get("deps", []))
                    if d in remaining_set
                ]
                for tid in remaining_ids
            }
            _, cycle_nodes, _ = detect_cycles_kahn(remaining_ids, candidate_deps_map)
            if cycle_nodes:
                print(
                    f"Error: Rewiring dependencies from '{args.id}' to '{args.replaced_by}' "
                    f"introduces a DAG cycle involving: {', '.join(cycle_nodes)}.",
                    file=sys.stderr,
                )
                return 1
        elif args.detach_deps:
            for tid in downstream:
                rewired_map[tid] = [d for d in tasks[tid].get("deps", []) if d != args.id]
        elif downstream:
            print(
                f"Error: Cannot retire task '{args.id}' because non-retired downstream task(s) "
                f"depend on it: {', '.join(downstream)}. Pass --rewire-deps with --replaced-by, "
                "or pass --detach-deps.",
                file=sys.stderr,
            )
            return 1

        now = utc_now()
        for tid, updated_deps in rewired_map.items():
            tasks[tid]["deps"] = updated_deps
            tasks[tid]["updated_at"] = now

        task["status"] = args.status
        task["retired_reason"] = reason
        task["replaced_by"] = args.replaced_by
        task["updated_at"] = now

        detail_parts = [f"status -> {args.status}"]
        if args.replaced_by:
            detail_parts.append(f"replaced_by={args.replaced_by}")
        if downstream and args.rewire_deps:
            detail_parts.append(f"rewired deps on {', '.join(downstream)}")
        elif downstream and args.detach_deps:
            detail_parts.append(f"detached deps on {', '.join(downstream)}")
        append_replan_log(data, "supersede-task", args.id, "; ".join(detail_parts), reason)
        save_schedule(state_path, data)
    print(f"Marked task '{args.id}' as '{args.status}'.")
    return 0


def cmd_set_profile(args: argparse.Namespace, state_path: Path) -> int:
    new_profile = args.profile.strip()
    reason = args.reason.strip()
    if not new_profile:
        print("Error: --profile must be non-empty.", file=sys.stderr)
        return 1
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1

    with file_lock(state_path):
        data = load_schedule(state_path)
        old_profile = str(data.get("profile", ""))
        data["profile"] = new_profile
        append_replan_log(
            data,
            "set-profile",
            "project",
            f"{old_profile} -> {new_profile}",
            reason,
        )
        save_schedule(state_path, data)
    print(f"Updated project profile: '{old_profile}' -> '{new_profile}'.")
    return 0


def cmd_run_verify(args: argparse.Namespace, state_path: Path) -> int:
    timeout_val = float(getattr(args, "timeout", 300.0))
    if timeout_val < 0:
        print("Error: --timeout must be non-negative.", file=sys.stderr)
        return 1

    with file_lock(state_path):
        data_check = load_schedule(state_path)
        tasks_check = data_check.get("tasks", {})
        if args.task not in tasks_check:
            print(f"Error: Task '{args.task}' not found.", file=sys.stderr)
            return 1
        allowed_files = {
            norm
            for raw in tasks_check[args.task].get("files", [])
            if (norm := normalize_path(str(raw)))
        }

    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    safe_task = sanitize_filename_part(args.task)
    safe_label = sanitize_filename_part(args.label)
    attempt = 1
    while True:
        suffix = "" if attempt == 1 else f"-{attempt}"
        candidate = log_dir / f"{safe_task}-{safe_label}{suffix}.log"
        try:
            with candidate.open("xb"):
                pass
            log_file = candidate
            break
        except FileExistsError:
            attempt += 1

    cwd = args.cwd if args.cwd else None
    popen_kwargs: dict[str, Any] = {
        "shell": True,
        "cwd": cwd,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    timed_out = False
    proc = subprocess.Popen(args.cmd, **popen_kwargs)
    effective_timeout = None if timeout_val == 0 else timeout_val
    try:
        stdout_bytes, _ = proc.communicate(timeout=effective_timeout)
        raw_output = stdout_bytes or b""
        exit_code = int(proc.returncode)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                proc.kill()
        partial_before = exc.output or b""
        if isinstance(partial_before, str):
            partial_before = partial_before.encode("utf-8", errors="replace")
        try:
            tail_bytes, _ = proc.communicate(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            tail_bytes = b""
        tail_bytes = tail_bytes or b""
        if partial_before and tail_bytes.startswith(partial_before):
            combined = tail_bytes
        else:
            combined = partial_before + tail_bytes
        timeout_note = (
            f"\n[pm_track] Command timed out after {timeout_val:.2f}s (exit 124).\n"
        ).encode("utf-8")
        raw_output = combined + timeout_note
        exit_code = 124

    file_check_passed: bool | None = None
    if getattr(args, "check_files", False):
        repo_dir_arg = getattr(args, "repo_dir", None)
        repo_path = Path(repo_dir_arg) if repo_dir_arg else (Path(cwd) if cwd else Path.cwd())
        passed, report = _run_verify_file_check(
            allowed_files=allowed_files,
            repo_path=repo_path,
            base_ref=getattr(args, "base", None),
            patch_file=getattr(args, "patch", None),
            state_path=state_path,
            log_dir=log_dir,
        )
        file_check_passed = passed
        raw_output = raw_output + f"\n{report}\n".encode("utf-8")
        if not passed and exit_code == 0:
            exit_code = 1

    with log_file.open("wb") as handle:
        handle.write(raw_output)

    log_sha256 = hashlib.sha256(raw_output).hexdigest()
    now = utc_now()
    record: dict[str, Any] = {
        "label": args.label,
        "cmd": args.cmd,
        "exit_code": int(exit_code),
        "log_path": log_file.as_posix(),
        "log_sha256": log_sha256,
        "timestamp": now,
    }
    if timed_out:
        record["timed_out"] = True
    if file_check_passed is not None:
        record["file_check_passed"] = file_check_passed

    with file_lock(state_path):
        data = load_schedule(state_path)
        tasks = data.get("tasks", {})
        if args.task not in tasks:
            print(f"Error: Task '{args.task}' not found.", file=sys.stderr)
            return 1
        task = tasks[args.task]
        record["after_signoff_count"] = len(task.get("signoffs", []))
        workers = data.get("workers", {})
        owner_name = str(task.get("owner_worker", "")).strip()
        owner_w = workers.get(owner_name) if owner_name else None
        if isinstance(owner_w, dict):
            raw_model = owner_w.get("model")
            if raw_model and str(raw_model).strip():
                record["owner_model"] = str(raw_model).strip()
        task.setdefault("verifications", []).append(record)
        task["updated_at"] = now
        save_schedule(state_path, data)

    summary = {"task": args.task, **record}
    print(json.dumps(summary, indent=2))
    return int(exit_code)


def cmd_record_signoff(args: argparse.Namespace, state_path: Path) -> int:
    verifier = args.verifier.strip()
    if not verifier:
        print("Error: --verifier must be non-empty.", file=sys.stderr)
        return 1

    with file_lock(state_path):
        data = load_schedule(state_path)
        tasks = data.get("tasks", {})
        workers = data.get("workers", {})
        if args.task not in tasks:
            print(f"Error: Task '{args.task}' not found.", file=sys.stderr)
            return 1

        task = tasks[args.task]
        owner_name = str(task.get("owner_worker", "")).strip()
        if verifier == owner_name:
            print(
                f"Error: Self-signoff rejected for task '{args.task}'. "
                f"Verifier '{verifier}' matches owner_worker.",
                file=sys.stderr,
            )
            return 1

        signoffs = task.setdefault("signoffs", [])
        round_num = args.round if args.round is not None else len(signoffs) + 1
        review_path = normalize_path(args.review_file) if args.review_file else None
        now = utc_now()

        entry: dict[str, Any] = {
            "verifier": verifier,
            "verdict": args.verdict,
            "review_file": review_path,
            "round": int(round_num),
            "timestamp": now,
        }
        verifier_w = workers.get(verifier)
        if isinstance(verifier_w, dict):
            raw_v_model = verifier_w.get("model")
            if raw_v_model and str(raw_v_model).strip():
                entry["verifier_model"] = str(raw_v_model).strip()
        owner_w = workers.get(owner_name) if owner_name else None
        if isinstance(owner_w, dict):
            raw_a_model = owner_w.get("model")
            if raw_a_model and str(raw_a_model).strip():
                entry["author_model"] = str(raw_a_model).strip()

        signoffs.append(entry)

        if args.verdict == "fail":
            task["rejection_rounds"] = int(task.get("rejection_rounds", 0)) + 1
        else:
            task["rejection_rounds"] = 0

        task["updated_at"] = now
        rej = int(task["rejection_rounds"])
        save_schedule(state_path, data)

    loop_breaker = rej >= 3
    result = {
        "task": args.task,
        "verifier": verifier,
        "verdict": args.verdict,
        "round": int(round_num),
        "consecutive_rejection_rounds": rej,
        "loop_breaker_triggered": loop_breaker,
    }
    print(json.dumps(result, indent=2))
    if loop_breaker:
        print(
            f"WARNING: Task '{args.task}' reached {rej} consecutive rejection rounds. "
            "Stop the author-verifier loop and diagnose root cause before retrying.",
            file=sys.stderr,
        )
    return 0


def cmd_complete_task(args: argparse.Namespace, state_path: Path) -> int:
    verifier = args.verifier.strip()
    if not verifier:
        print("Error: --verifier must be non-empty.", file=sys.stderr)
        return 1
    if args.verdict != "pass":
        print(
            "Error: complete-task requires --verdict pass. "
            "Use 'record-signoff' for failing reviews.",
            file=sys.stderr,
        )
        return 1
    if args.seq is not None and args.seq < 0:
        print("Error: --seq must be non-negative.", file=sys.stderr)
        return 1

    worker_killed = False
    worker_kill_skipped_reason: str | None = None

    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        tasks = data.get("tasks", {})
        workers = data.get("workers", {})
        if args.id not in tasks:
            print(f"Error: Task '{args.id}' not found.", file=sys.stderr)
            return 1

        task = tasks[args.id]
        if is_task_retired(task):
            print(
                f"Error: Cannot complete retired task '{args.id}' "
                f"(status '{task.get('status')}').",
                file=sys.stderr,
            )
            return 1

        owner_name = str(task.get("owner_worker", "")).strip()
        if verifier == owner_name:
            print(
                f"Error: Self-signoff rejected for task '{args.id}'. "
                f"Verifier '{verifier}' matches owner_worker.",
                file=sys.stderr,
            )
            return 1

        signoffs = task.setdefault("signoffs", [])
        round_num = args.round if args.round is not None else len(signoffs) + 1
        review_path = normalize_path(args.review_file) if args.review_file else None
        now = utc_now()

        entry: dict[str, Any] = {
            "verifier": verifier,
            "verdict": "pass",
            "review_file": review_path,
            "round": int(round_num),
            "timestamp": now,
        }
        verifier_w = workers.get(verifier)
        if isinstance(verifier_w, dict):
            raw_v_model = verifier_w.get("model")
            if raw_v_model and str(raw_v_model).strip():
                entry["verifier_model"] = str(raw_v_model).strip()
        owner_w = workers.get(owner_name) if owner_name else None
        if isinstance(owner_w, dict):
            raw_a_model = owner_w.get("model")
            if raw_a_model and str(raw_a_model).strip():
                entry["author_model"] = str(raw_a_model).strip()

        signoffs.append(entry)
        task["rejection_rounds"] = 0

        done_errors = check_task_done_requirements(data, task)
        if done_errors:
            print(f"Error: Cannot complete task '{args.id}':", file=sys.stderr)
            for err in done_errors:
                print(f"  - {err}", file=sys.stderr)
            return 1

        task["status"] = "done"
        task["updated_at"] = now
        if args.commit is not None:
            task["commit"] = args.commit
        if isinstance(owner_w, dict):
            raw_model = owner_w.get("model")
            if raw_model and str(raw_model).strip():
                task["completed_model"] = str(raw_model).strip()

        if args.kill_worker:
            if not isinstance(owner_w, dict):
                worker_killed = False
                worker_kill_skipped_reason = (
                    f"Worker '{owner_name}' is not registered in workers."
                    if owner_name
                    else "Task has no registered owner_worker."
                )
            elif owner_w.get("status") != "active":
                worker_killed = False
                worker_kill_skipped_reason = (
                    f"Worker '{owner_name}' is already '{owner_w.get('status')}'."
                )
            else:
                active_children = sorted(
                    wname
                    for wname, w in workers.items()
                    if w.get("status") == "active" and w.get("parent") == owner_name
                )
                if active_children:
                    print(
                        f"Error: Cannot kill worker '{owner_name}' while active child workers exist: "
                        f"{', '.join(active_children)}. Aborting complete-task without saving.",
                        file=sys.stderr,
                    )
                    return 1
                dropped_milestones = {
                    mid for mid, m in milestones.items() if is_milestone_dropped(m)
                }
                other_owned = sorted(
                    tid
                    for tid, t in tasks.items()
                    if tid != args.id
                    and t.get("owner_worker") == owner_name
                    and t.get("status") != "done"
                    and not is_task_retired(t)
                    and t.get("milestone") not in dropped_milestones
                )
                if other_owned:
                    worker_killed = False
                    worker_kill_skipped_reason = (
                        f"Worker '{owner_name}' still owns active task(s): {', '.join(other_owned)}."
                    )
                else:
                    owner_w["status"] = "killed"
                    owner_w["killed_at"] = now
                    worker_killed = True
                    worker_kill_skipped_reason = None

        if args.seq is not None:
            record_seq_snapshot(data, args.seq)

        markdown: str | None = None
        if args.render_out:
            try:
                markdown = render_progress_markdown(data)
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1

        save_schedule(state_path, data)
        if args.render_out and markdown is not None:
            atomic_write_text(Path(args.render_out), markdown)

    summary = {
        "task": args.id,
        "status": "done",
        "verifier": verifier,
        "verdict": "pass",
        "round": int(round_num),
        "commit": task.get("commit"),
        "owner_worker": owner_name,
        "worker_killed": worker_killed,
        "worker_kill_skipped_reason": worker_kill_skipped_reason,
        "seq": args.seq,
        "rendered_to": Path(args.render_out).as_posix() if args.render_out else None,
    }
    print(json.dumps(summary, indent=2))
    return 0


def cmd_add_worker(args: argparse.Namespace, state_path: Path) -> int:
    if not is_valid_worker_name(args.name):
        print(
            f"Error: Invalid worker name '{args.name}'. "
            "Must match ^[a-z0-9][a-z0-9_-]{0,23}$ (<=24 chars) and not be reserved.",
            file=sys.stderr,
        )
        return 1
    if args.tier not in (1, 2, 3):
        print("Error: --tier must be 1, 2, or 3.", file=sys.stderr)
        return 1
    if args.tier == 1 and args.parent != "coordinator":
        print(
            f"Error: Tier 1 worker '{args.name}' must have --parent coordinator.",
            file=sys.stderr,
        )
        return 1

    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.setdefault("workers", {})

        if args.name in workers:
            print(f"Error: Worker '{args.name}' already exists.", file=sys.stderr)
            return 1

        if args.tier != 1:
            parent_worker = workers.get(args.parent)
            if parent_worker is None or parent_worker.get("status") != "active":
                print(
                    f"Error: Tier {args.tier} worker '{args.name}' requires an existing active parent "
                    f"worker at tier {args.tier - 1}; '{args.parent}' is missing or inactive.",
                    file=sys.stderr,
                )
                return 1
            if parent_worker.get("tier") != args.tier - 1:
                print(
                    f"Error: Parent '{args.parent}' is tier {parent_worker.get('tier')}, "
                    f"expected tier {args.tier - 1} for tier {args.tier} worker '{args.name}'.",
                    file=sys.stderr,
                )
                return 1

        if args.milestone and args.milestone not in data.get("milestones", {}):
            print(f"Error: Milestone '{args.milestone}' does not exist.", file=sys.stderr)
            return 1

        workers[args.name] = {
            "name": args.name,
            "parent": args.parent,
            "tier": int(args.tier),
            "role": args.role,
            "model": args.model,
            "workspace": args.workspace,
            "milestone": args.milestone,
            "status": "active",
            "added_at": utc_now(),
            "killed_at": None,
        }
        save_schedule(state_path, data)
    print(f"Added worker '{args.name}' (tier {args.tier}, parent '{args.parent}').")
    return 0


def cmd_kill_worker(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.get("workers", {})
        if args.name not in workers:
            print(f"Error: Worker '{args.name}' not found.", file=sys.stderr)
            return 1

        worker = workers[args.name]
        if worker.get("status") == "killed":
            print(f"Worker '{args.name}' is already killed.")
            return 0

        active_children = sorted(
            wname
            for wname, w in workers.items()
            if w.get("status") == "active" and w.get("parent") == args.name
        )
        if active_children and not args.force:
            print(
                f"Error: Cannot kill worker '{args.name}' while active child workers exist: "
                f"{', '.join(active_children)}. Kill child workers first or pass --force.",
                file=sys.stderr,
            )
            return 1

        worker["status"] = "killed"
        worker["killed_at"] = utc_now()
        save_schedule(state_path, data)
    if active_children:
        print(
            f"Force-killed worker '{args.name}'. Remaining active child workers requiring "
            f"coordinator cleanup: {', '.join(active_children)}."
        )
    else:
        print(f"Killed worker '{args.name}'.")
    return 0


def cmd_add_raid(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
        raid = data.setdefault("raid", {})
        if args.id in raid:
            print(f"Error: RAID item '{args.id}' already exists.", file=sys.stderr)
            return 1
        if args.milestone and args.milestone not in data.get("milestones", {}):
            print(f"Error: Milestone '{args.milestone}' does not exist.", file=sys.stderr)
            return 1

        raid[args.id] = {
            "id": args.id,
            "kind": args.kind,
            "severity": args.severity,
            "title": args.title,
            "owner": args.owner,
            "milestone": args.milestone,
            "status": "open",
            "resolution": None,
            "created_at": utc_now(),
            "closed_at": None,
        }
        save_schedule(state_path, data)
    print(f"Added RAID item '{args.id}' ({args.kind}/{args.severity}).")
    return 0


def cmd_close_raid(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
        raid = data.get("raid", {})
        if args.id not in raid:
            print(f"Error: RAID item '{args.id}' not found.", file=sys.stderr)
            return 1
        raid[args.id]["status"] = "closed"
        raid[args.id]["resolution"] = args.resolution
        raid[args.id]["closed_at"] = utc_now()
        save_schedule(state_path, data)
    print(f"Closed RAID item '{args.id}'.")
    return 0


def cmd_set_seq(args: argparse.Namespace, state_path: Path) -> int:
    if args.seq < 0:
        print("Error: --seq must be non-negative.", file=sys.stderr)
        return 1
    with file_lock(state_path):
        data = load_schedule(state_path)
        snapshot = record_seq_snapshot(data, args.seq)
        save_schedule(state_path, data)
    print(json.dumps(snapshot, indent=2))
    return 0


def cmd_validate(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
    errors = validate_schedule(data)
    if errors:
        print(f"Validation failed with {len(errors)} error(s):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print("OK: All validation checks passed.")
    return 0


def cmd_render(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
    try:
        markdown = render_progress_markdown(data)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    out_path = Path(args.out)
    atomic_write_text(out_path, markdown)
    print(f"Rendered progress report to {out_path}.")
    return 0
