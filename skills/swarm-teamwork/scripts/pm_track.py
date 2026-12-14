#!/usr/bin/env python3
"""Project schedule, governance, verification ledger, and PROGRESS.md CLI.

Uses Python 3.10+ standard library only with zero external dependencies.
Works on Windows PowerShell and POSIX shells from any working directory.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from pm_track_lib import (  # noqa: E402
    CLOSED_MILESTONE_STATUSES,
    DROPPED_MILESTONE_STATUSES,
    EPSILON,
    GC_CORE_FILES,
    MODEL_STAT_KEYS,
    RESERVED_WORKER_NAMES,
    RETIRED_TASK_STATUSES,
    SCHEMA_VERSION,
    UPGRADEABLE_VARIANT_EVIDENCE,
    VALID_INTEGRITY_MODES,
    VALID_MILESTONE_STATUSES,
    VALID_RAID_KINDS,
    VALID_RAID_SEVERITIES,
    VALID_TASK_STATUSES,
    VALID_WAVES,
    VALID_WORKSPACES,
    WORKER_NAME_RE,
    append_replan_log,
    atomic_write_text,
    build_worker_tree_lines,
    check_task_done_requirements,
    cmd_activate_milestone,
    cmd_add_milestone,
    cmd_add_raid,
    cmd_add_task,
    cmd_add_worker,
    cmd_check_quota,
    cmd_close_milestone,
    cmd_close_raid,
    cmd_complete_task,
    cmd_drop_milestone,
    cmd_gc,
    cmd_init,
    cmd_kill_worker,
    cmd_model_stats,
    cmd_prepare_isolated_review,
    cmd_record_signoff,
    cmd_render,
    cmd_run_verify,
    cmd_set_profile,
    cmd_set_seq,
    cmd_set_task_status,
    cmd_supersede_task,
    cmd_switch_model,
    cmd_update_task,
    cmd_validate,
    cmd_vendor_cooldown,
    compute_cpm,
    compute_dag_ancestors,
    compute_model_stats,
    compute_pert,
    detect_cycles_kahn,
    empty_model_stat_entry,
    escape_md_cell,
    escape_mermaid_label,
    file_lock,
    format_md_code,
    get_guards_path,
    infer_model_vendor,
    is_cooldown_active,
    is_glob_pattern,
    is_milestone_closed,
    is_milestone_dropped,
    is_safe_repo_relpath,
    is_strictly_within,
    is_task_retired,
    is_unsafe_root_dir,
    is_valid_worker_name,
    list_linked_worktrees,
    load_local_catalog_models,
    load_schedule,
    mermaid_node_id,
    normalize_path,
    parse_cooldown_expiry,
    parse_csv_list,
    path_matches_scope,
    record_seq_snapshot,
    render_progress_markdown,
    resolve_worker_model,
    run_git_cmd,
    sanitize_filename_part,
    save_schedule,
    scopes_overlap,
    sync_runtime_guards,
    utc_now,
    validate_schedule,
)


def build_parser() -> argparse.ArgumentParser:
    file_parent = argparse.ArgumentParser(add_help=False)
    file_parent.add_argument(
        "-f",
        "--file",
        dest="sub_file",
        default=argparse.SUPPRESS,
        help="Path to schedule JSON state file (default: schedule.json).",
    )

    parser = argparse.ArgumentParser(
        prog="pm_track.py",
        description="Manage project schedule, governance checks, verification logs, and PROGRESS.md.",
    )
    parser.add_argument(
        "-f",
        "--file",
        default="schedule.json",
        help="Path to schedule JSON state file (default: schedule.json).",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", parents=[file_parent], help="Initialize schedule.json.")
    p_init.add_argument("--project", required=True, help="Project name.")
    p_init.add_argument("--profile", required=True, help="Selected process profile.")
    p_init.add_argument("--depth", type=int, choices=(1, 2, 3), required=True, help="Hierarchy depth (1, 2, or 3).")
    p_init.add_argument("--wip-author", type=int, default=3, help="Max concurrent in_progress tasks (default: 3).")
    p_init.add_argument("--wip-review", type=int, default=2, help="Max concurrent in_review tasks (default: 2).")
    p_init.add_argument(
        "--integrity-mode",
        choices=VALID_INTEGRITY_MODES,
        default="development",
        help="Verification strictness mode (default: development).",
    )
    p_init.add_argument(
        "--ssh-host",
        default=None,
        help="Optional default SSH host for remote git verification and gc checks.",
    )
    p_init.add_argument(
        "--repo-dir",
        default=None,
        help="Optional default repository directory for git verification and gc checks.",
    )
    p_init.set_defaults(handler=cmd_init)

    p_ms = sub.add_parser("add-milestone", parents=[file_parent], help="Add a milestone.")
    p_ms.add_argument("--id", required=True, help="Milestone ID (for example M1).")
    p_ms.add_argument("--title", required=True, help="Milestone title.")
    p_ms.add_argument("--active", action="store_true", help="Mark milestone as active.")
    p_ms.add_argument(
        "--status",
        choices=VALID_MILESTONE_STATUSES,
        default=None,
        help="Optional explicit milestone status.",
    )
    p_ms.set_defaults(handler=cmd_add_milestone)

    p_cms = sub.add_parser("close-milestone", parents=[file_parent], help="Close a milestone.")
    p_cms.add_argument("--id", required=True, help="Milestone ID to close.")
    p_cms.add_argument("--force", action="store_true", help="Force close even with open high RAID or active workers.")
    p_cms.add_argument("--seq", type=int, default=None, help="Optional board sequence number to update burnup history.")
    p_cms.set_defaults(handler=cmd_close_milestone)

    p_ams = sub.add_parser("activate-milestone", parents=[file_parent], help="Activate an open milestone.")
    p_ams.add_argument("--id", required=True, help="Milestone ID to activate.")
    p_ams.add_argument(
        "--deactivate-others",
        action="store_true",
        help="Deactivate other open milestones without closing them.",
    )
    p_ams.add_argument("--reason", default="milestone activation", help="Reason for activation.")
    p_ams.set_defaults(handler=cmd_activate_milestone)

    p_dms = sub.add_parser("drop-milestone", parents=[file_parent], help="Drop an open milestone and cancel its remaining tasks.")
    p_dms.add_argument("--id", required=True, help="Milestone ID to drop.")
    p_dms.add_argument("--reason", required=True, help="Reason for dropping the milestone.")
    p_dms.add_argument(
        "--detach-deps",
        action="store_true",
        help="Remove dependencies on cancelled milestone tasks from external non-retired tasks.",
    )
    p_dms.set_defaults(handler=cmd_drop_milestone)

    p_task = sub.add_parser("add-task", parents=[file_parent], help="Add a task.")
    p_task.add_argument("--id", required=True, help="Task ID (for example T-01).")
    p_task.add_argument("--milestone", required=True, help="Milestone ID.")
    p_task.add_argument("--title", required=True, help="Task title.")
    p_task.add_argument("--owner-worker", required=True, help="Owning worker name.")
    p_task.add_argument(
        "--files",
        default="",
        help="Comma-separated relative file paths, directory prefixes, or glob patterns.",
    )
    p_task.add_argument("--deps", default="", help="Comma-separated dependency task IDs.")
    p_task.add_argument("--optimistic", type=float, default=1.0, help="PERT optimistic duration (O).")
    p_task.add_argument("--likely", type=float, default=2.0, help="PERT most likely duration (M).")
    p_task.add_argument("--pessimistic", type=float, default=3.0, help="PERT pessimistic duration (P).")
    p_task.add_argument("--wave", choices=VALID_WAVES, default="active", help="Planning wave (active or future).")
    p_task.set_defaults(handler=cmd_add_task)

    p_utask = sub.add_parser("update-task", parents=[file_parent], help="Update fields of an active non-done task.")
    p_utask.add_argument("--id", required=True, help="Task ID.")
    p_utask.add_argument("--title", default=None, help="New task title.")
    p_utask.add_argument("--milestone", default=None, help="New milestone ID.")
    p_utask.add_argument("--owner-worker", default=None, help="New owning worker name.")
    p_utask.add_argument(
        "--files",
        default=None,
        help="Comma-separated relative file paths, directory prefixes, or glob patterns (replaces existing list).",
    )
    p_utask.add_argument("--deps", default=None, help="Comma-separated dependency task IDs (replaces existing list).")
    p_utask.add_argument("--optimistic", type=float, default=None, help="New PERT optimistic duration (O).")
    p_utask.add_argument("--likely", type=float, default=None, help="New PERT most likely duration (M).")
    p_utask.add_argument("--pessimistic", type=float, default=None, help="New PERT pessimistic duration (P).")
    p_utask.add_argument("--wave", choices=VALID_WAVES, default=None, help="New planning wave.")
    p_utask.add_argument("--reason", default="plan update", help="Reason for the update (default: plan update).")
    p_utask.set_defaults(handler=cmd_update_task)

    p_stask = sub.add_parser("supersede-task", parents=[file_parent], help="Retire a task as superseded or cancelled.")
    p_stask.add_argument("--id", required=True, help="Task ID to retire.")
    p_stask.add_argument(
        "--status",
        choices=("superseded", "cancelled"),
        default="superseded",
        help="Retired status (default: superseded).",
    )
    p_stask.add_argument("--reason", required=True, help="Reason for retiring the task.")
    p_stask.add_argument("--replaced-by", default=None, help="Optional replacement task ID.")
    p_stask.add_argument(
        "--rewire-deps",
        action="store_true",
        help="Replace this task with --replaced-by in downstream non-retired tasks.",
    )
    p_stask.add_argument(
        "--detach-deps",
        action="store_true",
        help="Remove this task from downstream non-retired tasks.",
    )
    p_stask.set_defaults(handler=cmd_supersede_task)

    p_prof = sub.add_parser("set-profile", parents=[file_parent], help="Update the project process profile.")
    p_prof.add_argument("--profile", required=True, help="New process profile name.")
    p_prof.add_argument("--reason", required=True, help="Reason for profile change.")
    p_prof.set_defaults(handler=cmd_set_profile)

    p_status = sub.add_parser("set-task-status", parents=[file_parent], help="Update task status with governance checks.")
    p_status.add_argument("--id", required=True, help="Task ID.")
    p_status.add_argument(
        "--status",
        choices=VALID_TASK_STATUSES,
        required=True,
        help="New task status (use supersede-task for superseded or cancelled).",
    )
    p_status.add_argument("--commit", default=None, help="Optional git commit SHA.")
    p_status.add_argument(
        "--reopen",
        action="store_true",
        help="Allow moving a done task back to a non-done status (requires --reason).",
    )
    p_status.add_argument(
        "--reason",
        default=None,
        help="Reason for reopening a done task (required with --reopen).",
    )
    p_status.add_argument(
        "--cascade",
        action="store_true",
        help="When reopening a done task, also reset transitive done downstream tasks to todo.",
    )
    p_status.set_defaults(handler=cmd_set_task_status)

    p_verify = sub.add_parser("run-verify", parents=[file_parent], help="Run or record verification evidence with SHA-256 log.")
    p_verify.add_argument("--task", required=True, help="Task ID.")
    p_verify.add_argument("--cmd", default=None, help="Optional shell command to execute (or label when used with --verify-log).")
    p_verify.add_argument("--verify-log", default=None, help="Optional path to an existing non-empty verification log file to hash and record.")
    p_verify.add_argument("--log-dir", default="logs", help="Directory to store verification logs (default: logs).")
    p_verify.add_argument("--cwd", default=None, help="Optional working directory for command execution.")
    p_verify.add_argument("--label", default="check", help="Check label used in log filename (default: check).")
    p_verify.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="Command timeout in seconds (default: 300.0; 0 disables timeout).",
    )
    p_verify.add_argument(
        "--check-files",
        action="store_true",
        help="Verify modified files stay within task file ownership via git.",
    )
    p_verify.add_argument("--repo-dir", default=None, help="Optional git repository directory for --check-files.")
    p_verify.add_argument("--base", default=None, help="Optional git base ref for --check-files diff.")
    p_verify.add_argument("--patch", default=None, help="Optional patch file to inspect for --check-files.")
    p_verify.add_argument("--ssh-host", default=None, help="Optional SSH host for remote git --check-files.")
    p_verify.set_defaults(handler=cmd_run_verify)

    p_sign = sub.add_parser("record-signoff", parents=[file_parent], help="Record independent verifier sign-off.")
    p_sign.add_argument("--task", required=True, help="Task ID.")
    p_sign.add_argument("--verifier", required=True, help="Verifier worker name (must differ from owner_worker).")
    p_sign.add_argument("--verdict", choices=("pass", "fail"), required=True, help="Review verdict.")
    p_sign.add_argument("--review-file", default=None, help="Optional path to review report.")
    p_sign.add_argument("--round", type=int, default=None, help="Optional review round number.")
    p_sign.set_defaults(handler=cmd_record_signoff)

    p_comp = sub.add_parser(
        "complete-task",
        parents=[file_parent],
        help="Atomically record passing sign-off, mark task done, and optionally kill worker, set seq, and render.",
    )
    p_comp.add_argument("--id", required=True, help="Task ID.")
    p_comp.add_argument("--verifier", required=True, help="Verifier worker name (must differ from owner_worker).")
    p_comp.add_argument(
        "--verdict",
        choices=("pass", "fail"),
        default="pass",
        help="Review verdict (must be pass; default: pass).",
    )
    p_comp.add_argument("--review-file", default=None, help="Optional path to review report.")
    p_comp.add_argument("--round", type=int, default=None, help="Optional review round number.")
    p_comp.add_argument("--commit", default=None, help="Optional git commit SHA.")
    p_comp.add_argument(
        "--kill-worker",
        action="store_true",
        help="Mark the owning worker killed if safe and no other active tasks remain.",
    )
    p_comp.add_argument("--seq", type=int, default=None, help="Optional board sequence number to update burnup history.")
    p_comp.add_argument("--render-out", default=None, help="Optional output path to render PROGRESS.md atomically.")
    p_comp.add_argument("--verify-log", default=None, help="Optional path to an existing verification log file to record atomically.")
    p_comp.add_argument("--verify-cmd", default=None, help="Optional command label recorded with --verify-log.")
    p_comp.add_argument(
        "--check-files",
        action="store_true",
        help="Verify modified files stay within task file ownership via git before completing.",
    )
    p_comp.add_argument("--repo-dir", default=None, help="Optional git repository directory for --check-files.")
    p_comp.add_argument("--base", default=None, help="Optional git base ref for --check-files diff.")
    p_comp.add_argument("--patch", default=None, help="Optional patch file to inspect for --check-files.")
    p_comp.add_argument("--ssh-host", default=None, help="Optional SSH host for remote git --check-files.")
    p_comp.set_defaults(handler=cmd_complete_task)

    p_worker = sub.add_parser("add-worker", parents=[file_parent], help="Register a swarm worker.")
    p_worker.add_argument("--name", required=True, help="Worker name (<=24 chars, lowercase).")
    p_worker.add_argument("--parent", required=True, help="Parent name ('coordinator' for tier 1, or active parent at tier - 1).")
    p_worker.add_argument("--tier", type=int, choices=(1, 2, 3), required=True, help="Hierarchy tier (1, 2, or 3).")
    p_worker.add_argument("--role", required=True, help="Worker role description.")
    p_worker.add_argument("--model", required=True, help="Assigned model name.")
    p_worker.add_argument("--workspace", choices=VALID_WORKSPACES, required=True, help="Workspace mode.")
    p_worker.add_argument("--milestone", default=None, help="Optional milestone ID this worker is assigned to.")
    p_worker.add_argument("--force", action="store_true", help="Override active vendor cooldown check.")
    p_worker.add_argument("--conversation-id", default=None, help="Optional worker conversation ID.")
    p_worker.add_argument("--isolated-review", action="store_true", help="Register worker as an isolated review session.")
    p_worker.add_argument("--allow-read", default="", help="Comma-separated paths readable by an isolated review worker.")
    p_worker.add_argument("--allow-write", default="", help="Comma-separated paths writable by an isolated review worker.")
    p_worker.set_defaults(handler=cmd_add_worker)

    p_kill = sub.add_parser("kill-worker", parents=[file_parent], help="Mark a worker killed with orphan guard.")
    p_kill.add_argument("--name", required=True, help="Worker name.")
    p_kill.add_argument("--force", action="store_true", help="Force kill even if active child workers exist.")
    p_kill.set_defaults(handler=cmd_kill_worker)

    p_switch = sub.add_parser("switch-model", parents=[file_parent], help="Record an active worker model switch.")
    p_switch.add_argument("--name", required=True, help="Worker name.")
    p_switch.add_argument("--model", required=True, help="New assigned model name.")
    p_switch.add_argument("--reason", required=True, help="Reason for switching model.")
    p_switch.add_argument("--force", action="store_true", help="Override active vendor cooldown check.")
    p_switch.set_defaults(handler=cmd_switch_model)

    p_cd = sub.add_parser("vendor-cooldown", parents=[file_parent], help="Set or clear a vendor quota cooldown.")
    p_cd.add_argument("--vendor", required=True, help="Vendor identifier (normalized lowercase).")
    p_cd.add_argument("--until", default=None, help="ISO timestamp or duration string (required unless --clear).")
    p_cd.add_argument("--reason", default="quota cooldown", help="Reason for cooldown (default: quota cooldown).")
    p_cd.add_argument("--clear", action="store_true", help="Clear the cooldown entry for this vendor.")
    p_cd.set_defaults(handler=cmd_vendor_cooldown)

    p_raid = sub.add_parser("add-raid", parents=[file_parent], help="Add a RAID register entry.")
    p_raid.add_argument("--id", required=True, help="RAID item ID.")
    p_raid.add_argument("--kind", choices=VALID_RAID_KINDS, required=True, help="RAID category.")
    p_raid.add_argument("--severity", choices=VALID_RAID_SEVERITIES, required=True, help="Severity level.")
    p_raid.add_argument("--title", required=True, help="Short description.")
    p_raid.add_argument("--owner", required=True, help="Responsible worker or coordinator.")
    p_raid.add_argument("--milestone", default=None, help="Optional milestone ID.")
    p_raid.set_defaults(handler=cmd_add_raid)

    p_craid = sub.add_parser("close-raid", parents=[file_parent], help="Close a RAID register entry.")
    p_craid.add_argument("--id", required=True, help="RAID item ID.")
    p_craid.add_argument("--resolution", required=True, help="Resolution summary.")
    p_craid.set_defaults(handler=cmd_close_raid)

    p_seq = sub.add_parser("set-seq", parents=[file_parent], help="Update last_milestone_seq and record burnup snapshot.")
    p_seq.add_argument("--seq", type=int, required=True, help="Latest milestone board sequence number.")
    p_seq.set_defaults(handler=cmd_set_seq)

    p_val = sub.add_parser("validate", parents=[file_parent], help="Validate all schedule invariants.")
    p_val.set_defaults(handler=cmd_validate)

    p_ren = sub.add_parser("render", parents=[file_parent], help="Render PROGRESS.md from schedule.json.")
    p_ren.add_argument("--out", default="PROGRESS.md", help="Output Markdown path (default: PROGRESS.md).")
    p_ren.set_defaults(handler=cmd_render)

    p_gc = sub.add_parser("gc", parents=[file_parent], help="Garbage-collect obsolete task and worker artifacts.")
    p_gc.add_argument("--artifact-dir", required=True, help="Artifact root directory containing patches/briefs/reviews/logs/tmp/snapshots/archive.")
    p_gc.add_argument("--dry-run", action="store_true", help="Report removable and archivable paths without modifying files or schedule.json.")
    p_gc.add_argument(
        "--archive-closed-milestones",
        action="store_true",
        help="Archive logs and log subdirectories, stage reports, snapshots, wave reviews and briefs, and tagged DECISIONS.md/CONTRACTS.md sections for closed or dropped milestones into archive/<milestone>/.",
    )
    p_gc.add_argument("--seq", type=int, default=None, help="Optional board sequence number to update burnup history.")
    p_gc.add_argument(
        "--repo-dir",
        default=None,
        help="Optional git repository path to prune stale git worktrees (unless --dry-run is set) and check for leftover linked worktrees.",
    )
    p_gc.add_argument(
        "--ssh-host",
        default=None,
        help="Optional SSH host for remote git worktree pruning and listing.",
    )
    p_gc.set_defaults(handler=cmd_gc)

    p_ms_stats = sub.add_parser(
        "model-stats",
        parents=[file_parent],
        help="Compute empirical per-model statistics and optionally merge into model-catalog.json.",
    )
    p_ms_stats.add_argument("--catalog", default=None, help="Optional path to model-catalog.json to update local_stats.")
    p_ms_stats.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Output format (default: json).",
    )
    p_ms_stats.set_defaults(handler=cmd_model_stats)

    p_quota = sub.add_parser(
        "check-quota",
        parents=[file_parent],
        help="Inspect model quotas by vendor, update cooldowns, and compute pause window.",
    )
    p_quota.add_argument("--models-json", required=True, help="JSON string or file path with swarm models and quotas.")
    p_quota.add_argument(
        "--min-pct",
        type=float,
        default=5.0,
        help="Threshold remaining percentage at or below which a vendor enters cooldown (default: 5.0).",
    )
    p_quota.add_argument("--catalog", default=None, help="Optional path to model-catalog.json for vendor mapping.")
    p_quota.add_argument(
        "--clear-recovered",
        action="store_true",
        help="Remove expired vendor cooldown entries.",
    )
    p_quota.set_defaults(handler=cmd_check_quota)

    p_iso = sub.add_parser(
        "prepare-isolated-review",
        parents=[file_parent],
        help="Copy anonymized deliverable artifacts for an isolated review worker and register session rules.",
    )
    p_iso.add_argument("--task", required=True, help="Task ID.")
    p_iso.add_argument("--artifact-dir", required=True, help="Artifact root directory.")
    p_iso.add_argument("--sources", required=True, help="Comma-separated deliverable file paths to copy and anonymize.")
    p_iso.add_argument("--worker", default=None, help="Optional worker name to register as an isolated review session.")
    p_iso.add_argument("--conversation-id", default=None, help="Optional conversation ID for isolated review session.")
    p_iso.add_argument("--extra-allow-read", default="", help="Optional comma-separated extra readable paths.")
    p_iso.set_defaults(handler=cmd_prepare_isolated_review)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    state_file = getattr(args, "sub_file", args.file)
    state_path = Path(state_file)
    try:
        return int(args.handler(args, state_path))
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except json.JSONDecodeError as exc:
        print(f"Error: Invalid JSON in {state_path}: {exc}", file=sys.stderr)
        return 1
    except TimeoutError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
