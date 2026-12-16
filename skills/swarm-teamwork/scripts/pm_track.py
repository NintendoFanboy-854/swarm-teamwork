#!/usr/bin/env python3
"""Project schedule, validation, verification log, and PROGRESS.md CLI.

Uses Python 3.10+ standard library only with zero external dependencies.
Works on Windows PowerShell and POSIX shells from any working directory.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

if sys.version_info < (3, 10):
    sys.exit("Error: swarm-teamwork requires Python 3.10+.")

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from pm_track_lib import (  # noqa: E402
    CLOSED_MILESTONE_STATUSES,
    DROPPED_MILESTONE_STATUSES,
    EPSILON,
    GC_CORE_FILES,
    INACTIVE_TASK_STATUSES,
    MODEL_STAT_KEYS,
    RESERVED_WORKER_NAMES,
    RESOURCE_LOCK_NAME_RE,
    SCHEMA_VERSION,
    SNAPSHOT_SKIP_DIRS,
    UPGRADEABLE_VARIANT_EVIDENCE,
    VALID_DIMENSION_TIERS,
    VALID_INTEGRITY_MODES,
    VALID_ISSUE_KINDS,
    VALID_MILESTONE_STATUSES,
    VALID_PROBE_KINDS,
    VALID_REQ_KINDS,
    VALID_REQ_STATUSES,
    VALID_SOURCE_TIERS,
    VALID_TASK_KINDS,
    VALID_TASK_STATUSES,
    VALID_VCS_MODES,
    VALID_WORKSPACES,
    WORKER_NAME_RE,
    analyze_code_structure,
    append_replan_log,
    atomic_write_text,
    build_worker_tree_lines,
    capture_repo_snapshot,
    check_artifact_dir_schema,
    check_catalog_schema,
    check_schedule_schema,
    check_task_done_requirements,
    cmd_activate_milestone,
    cmd_add_issue,
    cmd_add_milestone,
    cmd_add_req,
    cmd_add_source,
    cmd_add_task,
    cmd_add_worker,
    cmd_apply_plan,
    cmd_cancel_task,
    cmd_check_code,
    cmd_check_quota,
    cmd_check_schema,
    cmd_close_issue,
    cmd_close_milestone,
    cmd_close_wave,
    cmd_complete_task,
    cmd_confirm_intent,
    cmd_drop_milestone,
    cmd_env_probe,
    cmd_gc,
    cmd_handoff,
    cmd_init,
    cmd_kill_worker,
    cmd_lock_request,
    cmd_model_stats,
    cmd_prepare_isolated_review,
    cmd_record_review,
    cmd_render,
    cmd_resolve_challenge,
    cmd_run_verify,
    cmd_set_metric,
    cmd_set_task_status,
    cmd_switch_model,
    cmd_sync_models,
    cmd_update_req,
    cmd_update_task,
    cmd_validate,
    cmd_vendor_cooldown,
    cmd_verify_hooks,
    cmd_view,
    cmd_write_brief,
    compute_dag_ancestors,
    compute_dag_blocking,
    compute_file_sha256,
    compute_model_stats,
    compute_req_impact,
    compute_worker_reuse_facts,
    detect_cycles_kahn,
    detect_vacuous_probe_output,
    diff_task_snapshot,
    emit_jit_hints,
    empty_model_stat_entry,
    escape_md_cell,
    escape_mermaid_label,
    evaluate_metrics,
    extract_url_host,
    file_lock,
    find_frozen_violations,
    find_worker_reuse_warnings,
    format_md_code,
    get_anchor_mirror_path,
    get_guards_path,
    get_resource_lock_path,
    get_task_snapshot_path,
    host_matches_blocked,
    infer_model_vendor,
    is_cooldown_active,
    is_glob_pattern,
    is_milestone_closed,
    is_milestone_dropped,
    is_safe_repo_relpath,
    is_strictly_within,
    is_task_inactive,
    is_unsafe_root_dir,
    is_valid_resource_lock_name,
    is_valid_worker_name,
    list_linked_worktrees,
    load_local_catalog_models,
    load_schedule,
    mermaid_node_id,
    normalize_path,
    parse_cooldown_expiry,
    parse_csv_list,
    parse_metrics_input,
    path_matches_scope,
    probe_environment,
    record_seq_snapshot,
    render_brief_markdown,
    render_handoff_markdown,
    render_progress_markdown,
    resolve_model_dimensions,
    run_code_structure_check,
    run_git_cmd,
    sanitize_filename_part,
    save_schedule,
    save_task_pre_snapshot,
    scopes_overlap,
    sync_runtime_guards,
    utc_now,
    validate_schedule,
    write_anchor_mirror,
    write_task_or_worker_brief,
)


def _handle_close_milestone(args: argparse.Namespace, state_path: Path) -> int:
    if bool(getattr(args, "close_wave", False)):
        return cmd_close_wave(args, state_path)
    return cmd_close_milestone(args, state_path)


def build_parser() -> argparse.ArgumentParser:
    file_parent = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    file_parent.add_argument(
        "-f",
        "--file",
        dest="sub_file",
        default=argparse.SUPPRESS,
        help="Path to schedule JSON state file (default: schedule.json).",
    )

    parser = argparse.ArgumentParser(
        prog="pm_track.py",
        description="Manage project schedule, validation checks, verification logs, and PROGRESS.md.",
        allow_abbrev=False,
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
    p_init.add_argument("--depth", type=int, choices=(1, 2, 3), required=True, help="Hierarchy depth (1, 2, or 3).")
    p_init.add_argument("--wip-author", type=int, default=3, help="Max concurrent in_progress tasks (default: 3; 0 disables).")
    p_init.add_argument("--wip-review", type=int, default=2, help="Max concurrent in_review tasks (default: 2; 0 disables).")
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
    p_init.add_argument(
        "--layer-order",
        default=None,
        help="Optional comma-separated bottom-up module layer order for code checks.",
    )
    p_init.add_argument(
        "--blocked-domains",
        default=None,
        help="Optional comma-separated external source domains blocked for this project.",
    )
    p_init.add_argument(
        "--vcs",
        choices=VALID_VCS_MODES,
        default="git",
        help="Version control mode for file-scope checks (git, snapshot, or none; default: git).",
    )
    p_init.add_argument(
        "--frozen-paths",
        default="",
        help="Optional comma-separated repo-relative paths or globs frozen against modification.",
    )
    p_init.add_argument(
        "--denied-paths",
        default="",
        help="Optional comma-separated paths denied for worker access and snapshot walks.",
    )
    p_init.set_defaults(handler=cmd_init)

    p_lock = sub.add_parser(
        "lock-request",
        parents=[file_parent],
        help="Lock the write-once project core goal and optional REQUEST.md SHA-256 hash.",
    )
    p_lock.add_argument("--goal", required=True, help="One-sentence core goal (write-once once locked).")
    p_lock.add_argument("--request-file", default=None, help="Optional path to REQUEST.md to hash.")
    p_lock.add_argument(
        "--refresh-hash",
        action="store_true",
        help="Refresh REQUEST.md SHA-256 while keeping the exact locked core goal.",
    )
    p_lock.add_argument(
        "--amend-goal",
        action="store_true",
        help="Amend a locked core goal with an audited goal_history record and refreshed REQUEST.md hash.",
    )
    p_lock.add_argument(
        "--refresh-baseline",
        action="store_true",
        help="When used with --amend-goal, refresh baseline_must from current active must requirements.",
    )
    p_lock.add_argument("--reason", default=None, help="Reason for lock, amendment, or hash refresh.")
    p_lock.add_argument(
        "--user-seq",
        type=int,
        default=None,
        help="Optional user message sequence number authorizing an audited --amend-goal change.",
    )
    p_lock.set_defaults(handler=cmd_lock_request)

    p_areq = sub.add_parser("add-req", parents=[file_parent], help="Register a structured requirement.")
    p_areq.add_argument("--id", required=True, help="Requirement ID (for example REQ-01).")
    p_areq.add_argument("--kind", choices=VALID_REQ_KINDS, required=True, help="Requirement priority (must, optional, or wont).")
    p_areq.add_argument("--title", required=True, help="Requirement description.")
    p_areq.add_argument("--sources", default="", help="Optional comma-separated external source IDs.")
    p_areq.add_argument("--reason", default=None, help="Reason (required after request anchor is locked).")
    p_areq.add_argument("--request-file", default=None, help="Optional path to REQUEST.md to refresh hash.")
    p_areq.set_defaults(handler=cmd_add_req)

    p_ureq = sub.add_parser(
        "update-req",
        parents=[file_parent],
        help="Update a requirement with causal DAG impact checks and optional affected task reopen.",
    )
    p_ureq.add_argument("--id", required=True, help="Requirement ID.")
    p_ureq.add_argument("--title", default=None, help="Updated requirement title.")
    p_ureq.add_argument("--kind", choices=VALID_REQ_KINDS, default=None, help="Updated requirement priority (must, optional, or wont).")
    p_ureq.add_argument("--status", choices=VALID_REQ_STATUSES, default=None, help="Updated status (active or dropped).")
    p_ureq.add_argument("--sources", default=None, help="Comma-separated source IDs (replaces existing list).")
    p_ureq.add_argument("--reason", required=True, help="Non-empty reason for the requirement change.")
    p_ureq.add_argument("--confirm-rework", action="store_true", help="Confirm rework on impacted verified tasks.")
    p_ureq.add_argument("--reopen-affected", action="store_true", help="Reset affected done/in_review tasks and closed milestones.")
    p_ureq.add_argument("--keep-done", action="store_true", help="Keep done tasks when relaxing a requirement.")
    p_ureq.add_argument("--request-file", default=None, help="Optional path to REQUEST.md to refresh hash.")
    p_ureq.add_argument("--dry-run", action="store_true", help="Print JSON impact breakdown without modifying state.")
    p_ureq.set_defaults(handler=cmd_update_req)

    p_ci = sub.add_parser(
        "confirm-intent",
        parents=[file_parent],
        help="Confirm user intent on a --user-check sample milestone.",
    )
    p_ci.add_argument("--milestone", required=True, help="Sample milestone ID.")
    p_ci.add_argument("--note", required=True, help="Summary of user confirmation or adjustments.")
    p_ci.add_argument("--goal", default=None, help="Optional revised core goal while request anchor is provisional or unlocked.")
    p_ci.add_argument("--reason", default=None, help="Optional reason for revising the core goal.")
    p_ci.add_argument("--request-file", default=None, help="Optional path to REQUEST.md to refresh hash.")
    p_ci.set_defaults(handler=cmd_confirm_intent)

    p_src = sub.add_parser("add-source", parents=[file_parent], help="Register or update a tiered external source.")
    p_src.add_argument("--id", required=True, help="Source ID (for example SRC-01).")
    p_src.add_argument("--tier", type=int, choices=VALID_SOURCE_TIERS, required=True, help="Source reliability tier (1, 2, or 3).")
    p_src.add_argument("--locator", required=True, help="URL, DOI, or local path locator.")
    p_src.add_argument("--title", required=True, help="Short source title.")
    p_src.add_argument("--verified-by", default=None, help="Tier 1 source ID or non-empty probe log path verifying a Tier 3 source.")
    p_src.set_defaults(handler=cmd_add_source)

    p_sch = sub.add_parser(
        "check-schema",
        parents=[file_parent],
        help="Check schedule.json, model-catalog.json, and artifact files for schema_version 4 conflicts.",
    )
    p_sch.add_argument(
        "--no-schedule",
        action="store_true",
        help="Skip checking schedule.json and inspect only --catalog or --artifact-dir.",
    )
    p_sch.add_argument("--catalog", default=None, help="Optional path to model-catalog.json to inspect.")
    p_sch.add_argument("--artifact-dir", default=None, help="Optional artifact directory to inspect.")
    p_sch.set_defaults(handler=cmd_check_schema)

    p_vh = sub.add_parser(
        "verify-hooks",
        parents=[file_parent],
        help="Verify hooks.json matcher and PreToolUse command against isolated allow and deny probes.",
    )
    p_vh.add_argument("--plugin-dir", default=None, help="Optional plugin directory containing hooks.json.")
    p_vh.add_argument(
        "--use-cache",
        action="store_true",
        help="Reuse a valid environment-fingerprinted passing cache within 24 hours.",
    )
    p_vh.set_defaults(handler=cmd_verify_hooks)

    p_env = sub.add_parser(
        "env-probe",
        parents=[file_parent],
        help="Probe Python 3.10+, VCS mode, available build/test tools, and optional PyPI reachability.",
    )
    p_env.add_argument("--repo-dir", default=None, help="Optional repository directory to inspect.")
    p_env.add_argument("--ssh-host", default=None, help="Optional SSH host for remote git probe.")
    p_env.add_argument(
        "--write-python-path",
        action="store_true",
        help="Write the active Python executable path atomically to <guards_dir>/python-path.txt.",
    )
    p_env.add_argument(
        "--check-pypi",
        action="store_true",
        help="Probe https://pypi.org/simple/ reachability and latency.",
    )
    p_env.add_argument("--out", default=None, help="Optional output path (.md or .json) to write probe report.")
    p_env.set_defaults(handler=cmd_env_probe)

    p_wb = sub.add_parser(
        "write-brief",
        parents=[file_parent],
        help="Generate a deterministic Markdown brief file and compact board pointer for a task or worker.",
    )
    p_wb.add_argument("--task", default=None, help="Task ID (optional for non-task roles when --worker is set).")
    p_wb.add_argument("--worker", default=None, help="Worker name (defaults to task owner_worker for author roles).")
    p_wb.add_argument("--role", default=None, help="Explicit worker role override.")
    p_wb.add_argument("--base", default=None, help="Optional git base ref (auto-resolved from HEAD in git mode).")
    p_wb.add_argument("--notes", default=None, help="Optional task notes text or path to an existing UTF-8 notes file.")
    p_wb.add_argument(
        "--external-deliverable",
        action="store_true",
        help="Include technical-writing-guide.md for standalone external deliverables.",
    )
    p_wb.add_argument("--out", default=None, help="Optional output Markdown file path.")
    p_wb.set_defaults(handler=cmd_write_brief)

    p_ap = sub.add_parser(
        "apply-plan",
        parents=[file_parent],
        help="Validate and apply a multi-section JSON plan in one atomic transaction.",
    )
    p_ap.add_argument("--plan-json", required=True, help="JSON object string or path to a UTF-8 JSON plan file.")
    p_ap.add_argument("--render-out", default=None, help="Optional output path to render PROGRESS.md atomically.")
    p_ap.add_argument("--catalog", default=None, help="Optional path to model-catalog.json.")
    p_ap.add_argument(
        "--write-briefs",
        action="store_true",
        help="Generate deterministic Markdown briefs for newly added tasks after saving schedule.json.",
    )
    p_ap.set_defaults(handler=cmd_apply_plan)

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
    p_ms.add_argument(
        "--user-check",
        action="store_true",
        help="Require explicit confirm-intent before closing or starting later milestones.",
    )
    p_ms.add_argument(
        "--confirm-before-activate",
        action="store_true",
        help="Require explicit confirm-intent before activating this milestone.",
    )
    p_ms.set_defaults(handler=cmd_add_milestone)

    p_ams = sub.add_parser("activate-milestone", parents=[file_parent], help="Activate an open milestone or reopen an inactive one.")
    p_ams.add_argument("--id", required=True, help="Milestone ID to activate.")
    p_ams.add_argument(
        "--deactivate-others",
        action="store_true",
        help="Deactivate other open milestones without closing them.",
    )
    p_ams.add_argument(
        "--reopen",
        action="store_true",
        help="Reopen a closed or dropped milestone (requires explicit --reason).",
    )
    p_ams.add_argument("--reason", default=None, help="Reason for activation or reopen.")
    p_ams.set_defaults(handler=cmd_activate_milestone)

    p_cms = sub.add_parser("close-milestone", parents=[file_parent], help="Close a milestone (optionally running composite wave close).")
    p_cms.add_argument("--id", required=True, help="Milestone ID to close.")
    p_cms.add_argument("--force", action="store_true", help="Force close even with open blocking issues or active workers.")
    p_cms.add_argument("--seq", type=int, default=None, help="Optional board sequence number to update completion history.")
    p_cms.add_argument(
        "--close-wave",
        action="store_true",
        help="Atomically validate, close milestone, run archive GC, merge model-stats, write HANDOFF.md and PROGRESS.md, and re-validate.",
    )
    p_cms.add_argument("--artifact-dir", default=None, help="Artifact directory for --close-wave (default: schedule parent directory).")
    p_cms.add_argument("--catalog", default=None, help="Optional model-catalog.json path for --close-wave.")
    p_cms.add_argument(
        "--check-completion",
        action="store_true",
        help="Enforce completion validation checks during --close-wave.",
    )
    p_cms.add_argument("--repo-dir", default=None, help="Optional repository directory for --close-wave git checks.")
    p_cms.add_argument("--ssh-host", default=None, help="Optional SSH host for --close-wave git checks.")
    p_cms.set_defaults(handler=_handle_close_milestone)

    p_dms = sub.add_parser("drop-milestone", parents=[file_parent], help="Drop an open milestone and cancel its remaining tasks.")
    p_dms.add_argument("--id", required=True, help="Milestone ID to drop.")
    p_dms.add_argument("--reason", required=True, help="Reason for dropping the milestone.")
    p_dms.add_argument(
        "--detach-deps",
        action="store_true",
        help="Remove dependencies on cancelled milestone tasks from external active tasks.",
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
    p_task.add_argument(
        "--kind",
        choices=VALID_TASK_KINDS,
        default="feature",
        help="Task kind (feature, bugfix, refactor, spike, test, or benchmark; default: feature).",
    )
    p_task.add_argument(
        "--competitive-group",
        default=None,
        help="Optional competitive spike group ID allowing parallel overlap with a single winner.",
    )
    p_task.add_argument("--reqs", default="", help="Optional comma-separated requirement IDs linked to this task.")
    p_task.add_argument("--sources", default="", help="Optional comma-separated external source IDs linked to this task.")
    p_task.add_argument(
        "--require-adversarial",
        action="store_true",
        help="Require a fresh passing adversarial verification run before task completion.",
    )
    p_task.add_argument(
        "--require-cold-review",
        action="store_true",
        help="Require staged isolated-review deliverables and a fresh passing isolated-reviewer review before task completion.",
    )
    p_task.add_argument(
        "--review-lenses",
        default="",
        help="Optional comma-separated required independent review lenses for this task.",
    )
    p_task.add_argument(
        "--required-metrics",
        default="",
        help="Optional comma-separated metric names required on passing verification for this task.",
    )
    p_task.add_argument(
        "--resource-lock",
        default=None,
        help="Optional host compute resource lock name (1-32 chars, [A-Za-z0-9][A-Za-z0-9_-]{0,31}).",
    )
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
    p_utask.add_argument(
        "--kind",
        choices=VALID_TASK_KINDS,
        default=None,
        help="New task kind (feature, bugfix, refactor, spike, test, or benchmark).",
    )
    p_utask.add_argument(
        "--competitive-group",
        default=None,
        help="New competitive spike group ID (pass empty string to clear).",
    )
    p_utask.add_argument("--reqs", default=None, help="Comma-separated requirement IDs (replaces existing list).")
    p_utask.add_argument("--sources", default=None, help="Comma-separated external source IDs (replaces existing list).")
    p_utask.add_argument(
        "--require-adversarial",
        action="store_true",
        default=None,
        help="Require a fresh passing adversarial verification run before task completion.",
    )
    p_utask.add_argument(
        "--require-cold-review",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable cold isolated-review completion requirement.",
    )
    p_utask.add_argument(
        "--review-lenses",
        default=None,
        help="Comma-separated required independent review lenses (replaces existing list).",
    )
    p_utask.add_argument(
        "--required-metrics",
        default=None,
        help="Comma-separated required metric names (replaces existing list).",
    )
    p_utask.add_argument(
        "--resource-lock",
        default=None,
        help="New host compute resource lock name (pass empty string to clear).",
    )
    p_utask.add_argument(
        "--clear-user-decision",
        action="store_true",
        help="Coordinator-only: clear awaiting_user_decision after user decision (requires positive --user-seq and --reason).",
    )
    p_utask.add_argument(
        "--user-seq",
        type=int,
        default=None,
        help="Positive integer user message sequence number authorizing --clear-user-decision.",
    )
    p_utask.add_argument(
        "--reason",
        default=None,
        help="Reason for the update (default: plan update; required with --clear-user-decision).",
    )
    p_utask.set_defaults(handler=cmd_update_task)

    p_ctask = sub.add_parser("cancel-task", parents=[file_parent], help="Mark a task as cancelled or replaced.")
    p_ctask.add_argument("--id", required=True, help="Task ID to cancel or replace.")
    p_ctask.add_argument(
        "--status",
        choices=("cancelled", "replaced"),
        default="cancelled",
        help="Inactive status (default: cancelled).",
    )
    p_ctask.add_argument("--reason", required=True, help="Reason for cancelling or replacing the task.")
    p_ctask.add_argument("--replaced-by", default=None, help="Optional replacement task ID.")
    p_ctask.add_argument(
        "--rewire-deps",
        action="store_true",
        help="Replace this task with --replaced-by in downstream active tasks.",
    )
    p_ctask.add_argument(
        "--detach-deps",
        action="store_true",
        help="Remove this task from downstream active tasks.",
    )
    p_ctask.set_defaults(handler=cmd_cancel_task)

    p_status = sub.add_parser("set-task-status", parents=[file_parent], help="Update task status with schedule checks.")
    p_status.add_argument("--id", required=True, help="Task ID.")
    p_status.add_argument(
        "--status",
        choices=VALID_TASK_STATUSES,
        required=True,
        help="New task status (use cancel-task for cancelled or replaced).",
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
        help="Reason for reopening a done task or skipping bound repo_dir file-scope check.",
    )
    p_status.add_argument(
        "--skip-file-check",
        action="store_true",
        help="Skip bound repo_dir file-scope proof when marking done (requires --reason).",
    )
    p_status.add_argument(
        "--cascade",
        action="store_true",
        help="When reopening a done task, also reset transitive done downstream tasks to todo.",
    )
    p_status.add_argument(
        "--refresh-snapshot",
        action="store_true",
        help="Recapture pre-task snapshot manifest when transitioning to in_progress in snapshot mode.",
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
    p_verify.add_argument(
        "--check-code",
        action="store_true",
        help="Run static code checks (layer-order imports, stray temporary/cache files, and Git conflict markers).",
    )
    p_verify.add_argument(
        "--layer-order",
        default=None,
        help="Optional comma-separated bottom-up layer order override for --check-code.",
    )
    p_verify.add_argument(
        "--metrics",
        default=None,
        help="Optional measured metrics as JSON object or comma-separated key=value pairs.",
    )
    p_verify.add_argument(
        "--repro-fail",
        action="store_true",
        help="Mark this verification run as a failing bug reproduction check.",
    )
    p_verify.add_argument(
        "--adversarial",
        action="store_true",
        help="Mark this verification run as an independent adversarial or stress check.",
    )
    p_verify.add_argument(
        "--probe-kind",
        choices=VALID_PROBE_KINDS,
        default=None,
        help="Optional adversarial probe category (implies --adversarial).",
    )
    p_verify.add_argument(
        "--resource-lock",
        default=None,
        help="Optional host compute resource lock name (overrides task default).",
    )
    p_verify.add_argument(
        "--lock-timeout",
        type=float,
        default=1800.0,
        help="Timeout in seconds waiting for --resource-lock (default: 1800.0).",
    )
    p_verify.set_defaults(handler=cmd_run_verify)

    p_rev = sub.add_parser("record-review", parents=[file_parent], help="Record an independent review result.")
    p_rev.add_argument("--task", required=True, help="Task ID.")
    p_rev.add_argument("--reviewer", required=True, help="Reviewer worker name (must differ from owner_worker).")
    p_rev.add_argument("--result", choices=("pass", "fail"), required=True, help="Review result.")
    p_rev.add_argument("--review-file", default=None, help="Optional path to review report.")
    p_rev.add_argument("--round", type=int, default=None, help="Optional review round number.")
    p_rev.add_argument("--lens", default="general", help="Review lens label (default: general).")
    p_rev.set_defaults(handler=cmd_record_review)

    p_chal = sub.add_parser(
        "resolve-challenge",
        parents=[file_parent],
        help="Resolve an active architecture challenge block on a task with a registered challenger worker.",
    )
    p_chal.add_argument("--task", required=True, help="Task ID.")
    p_chal.add_argument("--challenger", required=True, help="Registered worker name with role 'challenger'.")
    p_chal.add_argument(
        "--decision",
        choices=("replan", "continue", "escalate-user"),
        required=True,
        help="Challenge decision (replan, continue, or escalate-user).",
    )
    p_chal.add_argument("--reason", required=True, help="Non-empty rationale for the challenge decision.")
    p_chal.add_argument(
        "--review-file",
        default=None,
        help="Path to challenger review report (required and non-empty for escalate-user).",
    )
    p_chal.set_defaults(handler=cmd_resolve_challenge)

    p_comp = sub.add_parser(
        "complete-task",
        parents=[file_parent],
        help="Atomically record passing review, mark task done, and optionally kill worker, set seq, and render.",
    )
    p_comp.add_argument("--id", required=True, help="Task ID.")
    p_comp.add_argument("--reviewer", required=True, help="Reviewer worker name (must differ from owner_worker).")
    p_comp.add_argument(
        "--result",
        choices=("pass", "fail"),
        default="pass",
        help="Review result (must be pass; default: pass).",
    )
    p_comp.add_argument("--review-file", default=None, help="Optional path to review report.")
    p_comp.add_argument("--round", type=int, default=None, help="Optional review round number.")
    p_comp.add_argument("--lens", default="general", help="Review lens label (default: general).")
    p_comp.add_argument("--commit", default=None, help="Optional git commit SHA.")
    p_comp.add_argument(
        "--kill-worker",
        action="store_true",
        help="Mark the owning worker killed if safe and no other active tasks remain.",
    )
    p_comp.add_argument("--seq", type=int, default=None, help="Optional board sequence number to update completion history.")
    p_comp.add_argument("--render-out", default=None, help="Optional output path to render PROGRESS.md atomically.")
    p_comp.add_argument("--verify-log", default=None, help="Optional path to an existing verification log file to record atomically.")
    p_comp.add_argument("--verify-cmd", default=None, help="Optional command label recorded with --verify-log.")
    p_comp.add_argument("--probe-log", default=None, help="Optional path to an existing adversarial or stress probe log file.")
    p_comp.add_argument(
        "--probe-kind",
        choices=VALID_PROBE_KINDS,
        default=None,
        help="Optional adversarial probe category recorded with --probe-log.",
    )
    p_comp.add_argument(
        "--check-files",
        action="store_true",
        help="Verify modified files stay within task file ownership via git before completing.",
    )
    p_comp.add_argument("--repo-dir", default=None, help="Optional git repository directory for --check-files.")
    p_comp.add_argument("--base", default=None, help="Optional git base ref for --check-files diff.")
    p_comp.add_argument("--patch", default=None, help="Optional patch file to inspect for --check-files.")
    p_comp.add_argument("--ssh-host", default=None, help="Optional SSH host for remote git --check-files.")
    p_comp.add_argument(
        "--check-code",
        action="store_true",
        help="Run static code structure checks before completing the task.",
    )
    p_comp.add_argument(
        "--metrics",
        default=None,
        help="Optional measured metrics as JSON object or comma-separated key=value pairs.",
    )
    p_comp.add_argument(
        "--repro-checked",
        action="store_true",
        help="Confirm bug reproduction was checked when no prior --repro-fail run exists.",
    )
    p_comp.add_argument(
        "--allow-stale-base",
        action="store_true",
        help="Override stale git base commit rejection (requires --reason).",
    )
    p_comp.add_argument(
        "--skip-file-check",
        action="store_true",
        help="Skip bound repo_dir file-scope proof (requires --reason).",
    )
    p_comp.add_argument(
        "--reason",
        default=None,
        help="Reason for overriding a stale git base commit or skipping file-scope check.",
    )
    p_comp.set_defaults(handler=cmd_complete_task)

    p_worker = sub.add_parser("add-worker", parents=[file_parent], help="Register a swarm worker.")
    p_worker.add_argument("--name", required=True, help="Worker name (<=24 chars, lowercase).")
    p_worker.add_argument("--parent", required=True, help="Parent name ('coordinator' for tier 1, or active parent at tier - 1).")
    p_worker.add_argument("--tier", type=int, choices=(1, 2, 3), required=True, help="Hierarchy tier (1, 2, or 3).")
    p_worker.add_argument("--role", required=True, help="Worker role description.")
    p_worker.add_argument("--model", required=True, help="Assigned model name.")
    p_worker.add_argument("--workspace", choices=VALID_WORKSPACES, required=True, help="Workspace mode.")
    p_worker.add_argument("--milestone", default=None, help="Optional milestone ID this worker is assigned to.")
    p_worker.add_argument("--task", default="", help="Optional task ID or comma-separated task IDs scoped to this worker.")
    p_worker.add_argument("--force", action="store_true", help="Override active vendor cooldown check.")
    p_worker.add_argument("--conversation-id", default=None, help="Optional worker conversation ID.")
    p_worker.add_argument("--isolated-review", action="store_true", help="Register worker as an isolated review session.")
    p_worker.add_argument("--allow-read", default="", help="Comma-separated paths readable by an isolated review worker.")
    p_worker.add_argument("--allow-write", default="", help="Comma-separated paths writable by an isolated review worker.")
    p_worker.add_argument("--deny-read", default="", help="Comma-separated paths denied for worker read access.")
    p_worker.add_argument(
        "--artifact-dir",
        default=None,
        help="Optional artifact directory for worker guard boundaries.",
    )
    p_worker.add_argument(
        "--catalog",
        default=None,
        help="Optional path to model-catalog.json for capability and vision checks.",
    )
    p_worker.set_defaults(handler=cmd_add_worker)

    p_switch = sub.add_parser("switch-model", parents=[file_parent], help="Record an active worker model switch.")
    p_switch.add_argument("--name", required=True, help="Worker name.")
    p_switch.add_argument("--model", required=True, help="New assigned model name.")
    p_switch.add_argument("--reason", required=True, help="Reason for switching model.")
    p_switch.add_argument("--force", action="store_true", help="Override active vendor cooldown check.")
    p_switch.add_argument("--catalog", default=None, help="Optional path to model-catalog.json.")
    p_switch.set_defaults(handler=cmd_switch_model)

    p_kill = sub.add_parser("kill-worker", parents=[file_parent], help="Mark a worker killed with orphan guard.")
    p_kill.add_argument("--name", required=True, help="Worker name.")
    p_kill.add_argument("--force", action="store_true", help="Force kill even if active child workers exist.")
    p_kill.set_defaults(handler=cmd_kill_worker)

    p_cd = sub.add_parser("vendor-cooldown", parents=[file_parent], help="Set or clear a vendor quota cooldown.")
    p_cd.add_argument("--vendor", required=True, help="Vendor identifier (normalized lowercase).")
    p_cd.add_argument("--until", default=None, help="ISO timestamp or duration string (required unless --clear).")
    p_cd.add_argument("--reason", default="quota cooldown", help="Reason for cooldown (default: quota cooldown).")
    p_cd.add_argument("--clear", action="store_true", help="Clear the cooldown entry for this vendor.")
    p_cd.set_defaults(handler=cmd_vendor_cooldown)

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

    p_issue = sub.add_parser("add-issue", parents=[file_parent], help="Add a risk, issue, assumption, dependency, or dead-end entry.")
    p_issue.add_argument("--id", required=True, help="Issue ID.")
    p_issue.add_argument("--kind", choices=VALID_ISSUE_KINDS, required=True, help="Issue category.")
    p_issue.add_argument("--blocking", action="store_true", default=False, help="Mark this issue as blocking milestone closure.")
    p_issue.add_argument("--title", required=True, help="Short description.")
    p_issue.add_argument("--owner", required=True, help="Responsible worker or coordinator.")
    p_issue.add_argument("--milestone", default=None, help="Optional milestone ID.")
    p_issue.add_argument("--scope", default=None, help="Optional module or file scope label.")
    p_issue.add_argument("--sources", default="", help="Optional comma-separated external source IDs.")
    p_issue.set_defaults(handler=cmd_add_issue)

    p_cissue = sub.add_parser("close-issue", parents=[file_parent], help="Close an issue entry.")
    p_cissue.add_argument("--id", required=True, help="Issue ID.")
    p_cissue.add_argument("--resolution", required=True, help="Resolution summary.")
    p_cissue.set_defaults(handler=cmd_close_issue)

    p_met = sub.add_parser(
        "set-metric",
        parents=[file_parent],
        help="Register or clear a canonical min/max metric baseline in schedule.json.",
    )
    p_met.add_argument("--name", required=True, help="Metric name.")
    p_met.add_argument("--min", type=float, default=None, help="Optional lower bound for the metric baseline.")
    p_met.add_argument("--max", type=float, default=None, help="Optional upper bound for the metric baseline.")
    p_met.add_argument("--unit", default="", help="Optional display unit label.")
    p_met.add_argument("--clear", action="store_true", help="Remove this metric baseline.")
    p_met.set_defaults(handler=cmd_set_metric)

    p_code = sub.add_parser(
        "check-code",
        parents=[file_parent],
        help="Check layer-order imports, stray temp/cache files, Git conflict markers, and whole-repo diagnostics.",
    )
    p_code.add_argument("--repo-dir", default=None, help="Target repository directory to inspect.")
    p_code.add_argument("--ssh-host", default=None, help="Optional SSH host for remote code structure checks.")
    p_code.add_argument(
        "--layer-order",
        default=None,
        help="Comma-separated bottom-up module layer order (lower layers cannot import upper layers).",
    )
    p_code.add_argument(
        "--save-baseline",
        action="store_true",
        help="Persist repository file-count and line-count baseline (and --layer-order if passed) into schedule.json.",
    )
    p_code.add_argument(
        "--diagnose",
        action="store_true",
        help="Include largest files, import coupling, recent Git churn, and untested source directories.",
    )
    p_code.add_argument(
        "--report-out",
        default=None,
        help="Optional path to write the full JSON check-code report to disk.",
    )
    p_code.set_defaults(handler=cmd_check_code)

    p_val = sub.add_parser("validate", parents=[file_parent], help="Validate all schedule invariants.")
    p_val.add_argument("--catalog", default=None, help="Optional path to model-catalog.json.")
    p_val.add_argument(
        "--check-completion",
        action="store_true",
        help="Verify request anchor lock, user-check confirmations, and done coverage for all active must requirements.",
    )
    p_val.set_defaults(handler=cmd_validate)

    p_ren = sub.add_parser("render", parents=[file_parent], help="Render PROGRESS.md from schedule.json.")
    p_ren.add_argument("--out", default="PROGRESS.md", help="Output Markdown path (default: PROGRESS.md).")
    p_ren.add_argument("--catalog", default=None, help="Optional path to model-catalog.json.")
    p_ren.set_defaults(handler=cmd_render)

    p_ho = sub.add_parser(
        "handoff",
        parents=[file_parent],
        help="Generate a concise Markdown session handoff snapshot.",
    )
    p_ho.add_argument("--out", default="HANDOFF.md", help="Output Markdown path (default: HANDOFF.md).")
    p_ho.add_argument("--repo-dir", default=None, help="Optional git repository path.")
    p_ho.add_argument("--ssh-host", default=None, help="Optional SSH host for remote git state.")
    p_ho.add_argument("--catalog", default=None, help="Optional path to model-catalog.json.")
    p_ho.add_argument(
        "--artifact-dir",
        default=None,
        help="Optional artifact directory for handoff cost summary.",
    )
    p_ho.set_defaults(handler=cmd_handoff)

    p_gc = sub.add_parser("gc", parents=[file_parent], help="Garbage-collect obsolete task and worker artifacts.")
    p_gc.add_argument("--artifact-dir", required=True, help="Artifact root directory containing patches/briefs/reviews/logs/tmp/snapshots/archive.")
    p_gc.add_argument("--dry-run", action="store_true", help="Report removable and archivable paths without modifying files or schedule.json.")
    p_gc.add_argument(
        "--archive-closed-milestones",
        action="store_true",
        help="Archive logs and log subdirectories, stage reports, snapshots, wave reviews and briefs, and tagged DECISIONS.md/CONTRACTS.md sections for closed or dropped milestones into archive/<milestone>/.",
    )
    p_gc.add_argument("--seq", type=int, default=None, help="Optional board sequence number to update completion history.")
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

    p_sm = sub.add_parser(
        "sync-models",
        parents=[file_parent],
        help="Sync model metadata from OpenRouter or LiteLLM into model-catalog.json.",
    )
    p_sm.add_argument("--models-json", required=True, help="JSON string or file path with available models.")
    p_sm.add_argument("--catalog", default=None, help="Optional path to model-catalog.json.")
    p_sm.add_argument("--timeout", type=float, default=5.0, help="HTTP request timeout in seconds (default: 5.0).")
    p_sm.add_argument("--offline", action="store_true", help="Skip network calls and record local defaults only.")
    p_sm.add_argument("--api-url", default=None, help="Optional OpenRouter models API URL override.")
    p_sm.add_argument("--litellm-url", default=None, help="Optional LiteLLM pricing JSON URL override.")
    p_sm.set_defaults(handler=cmd_sync_models)

    p_view = sub.add_parser(
        "view",
        parents=[file_parent],
        help="Show a compact read-only view of active milestones, one milestone, or one task.",
    )
    p_view.add_argument(
        "--active",
        action="store_true",
        help="Show all open (non-closed, non-dropped) milestones (default when no filter is passed).",
    )
    p_view.add_argument("--milestone", default=None, help="Inspect a single milestone by ID.")
    p_view.add_argument("--task", default=None, help="Inspect a single task by ID.")
    p_view.add_argument("--json", action="store_true", help="Print structured JSON output.")
    p_view.set_defaults(handler=cmd_view)

    for subparser in sub.choices.values():
        subparser.allow_abbrev = False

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
    except ValueError as exc:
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
