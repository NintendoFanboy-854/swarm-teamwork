"""Milestone, task, challenge, issue, metric, validate, and render command handlers."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .cost_telemetry import refresh_schedule_cost_snapshots
from .requirements import (
    _resolve_existing_file, default_request_anchor, find_req_and_source_warnings,
    find_unconfirmed_user_check_milestones, parse_blocked_domains, validate_req_and_source_links,
)
from .snapshot_vcs import get_task_snapshot_path, save_task_pre_snapshot
from .storage import (
    CLOSED_MILESTONE_STATUSES, DROPPED_MILESTONE_STATUSES, INACTIVE_TASK_STATUSES, SCHEMA_VERSION,
    VALID_TASK_KINDS, VALID_VCS_MODES, append_replan_log, atomic_write_text, emit_jit_hints,
    err_exit as _err, file_lock, get_progress_renderer, is_milestone_closed, is_milestone_dropped, is_safe_repo_relpath,
    is_task_inactive, is_valid_resource_lock_name, load_local_catalog_models, load_schedule, normalize_path, parse_csv_list,
    path_matches_scope, record_seq_snapshot, save_schedule, scopes_overlap, sync_runtime_guards,
    utc_now,
)
from .validation import (
    check_author_reuse_transition, check_task_done_requirements, compute_dag_ancestors,
    detect_cycles_kahn, find_competitive_inherit_warnings, find_low_quota_warnings,
    find_reviewer_other_tasks, find_worker_reuse_warnings, is_monitor_worker,
    same_competitive_group, validate_schedule,
)


def _find_unsafe_file_paths(raw_files: str | None) -> list[str]:
    if not raw_files:
        return []
    return [
        stripped
        for part in raw_files.split(",")
        if (stripped := part.strip()) and not is_safe_repo_relpath(stripped)
    ]


def _normalized_files(task: dict[str, Any]) -> list[str]:
    return [norm for raw in task.get("files", []) if (norm := normalize_path(str(raw)))]


def _find_milestone_active_workers(data: dict[str, Any], milestone_id: str) -> list[str]:
    """Return sorted names of active workers bound to milestone_id."""
    milestones, tasks = data.get("milestones", {}), data.get("tasks", {})
    inactive_or_target = {
        mid
        for mid, m in milestones.items()
        if mid == milestone_id or is_milestone_closed(m) or is_milestone_dropped(m)
    }
    ms_active = [
        t for t in tasks.values() if t.get("milestone") == milestone_id and not is_task_inactive(t)
    ]
    ms_owners = {t.get("owner_worker") for t in ms_active if t.get("owner_worker")}
    ms_in_flight = {
        t.get("owner_worker")
        for t in ms_active
        if t.get("status") in ("in_progress", "in_review") and t.get("owner_worker")
    }
    other_active_owners = {
        t.get("owner_worker")
        for t in tasks.values()
        if t.get("milestone") not in inactive_or_target
        and t.get("status") != "done"
        and not is_task_inactive(t)
        and t.get("owner_worker")
    }
    return sorted(
        wname
        for wname, w in data.get("workers", {}).items()
        if w.get("status") == "active"
        and (
            w.get("milestone") == milestone_id
            or wname in ms_in_flight
            or (w.get("milestone") is None and wname in ms_owners and wname not in other_active_owners)
        )
    )


def _downstream_task_ids(tasks: dict[str, Any], root_id: str) -> set[str]:
    """Return transitive active downstream dependent task IDs of root_id."""
    dependents_map: dict[str, list[str]] = {}
    for tid, t in tasks.items():
        if not is_task_inactive(t):
            for dep_id in t.get("deps", []):
                dependents_map.setdefault(dep_id, []).append(tid)
    downstream: set[str] = set()
    stack = list(dependents_map.get(root_id, []))
    while stack:
        curr = stack.pop()
        if curr != root_id and curr not in downstream:
            downstream.add(curr)
            stack.extend(dependents_map.get(curr, []))
    return downstream


def cmd_init(args: argparse.Namespace, state_path: Path) -> int:
    if args.wip_author < 0 or args.wip_review < 0:
        return _err("--wip-author and --wip-review must be non-negative (0 disables).")
    vcs = str(getattr(args, "vcs", "git") or "git").strip().lower()
    if vcs not in VALID_VCS_MODES:
        return _err(f"Invalid --vcs '{vcs}'. Expected one of: {', '.join(VALID_VCS_MODES)}.")
    raw_frozen = getattr(args, "frozen_paths", None)
    unsafe_frozen = _find_unsafe_file_paths(raw_frozen)
    if unsafe_frozen:
        return _err(
            f"Unsafe path(s) in --frozen-paths: {', '.join(unsafe_frozen)}. "
            "Paths must be relative inside the repository without '..' or drive prefixes."
        )
    frozen_paths = parse_csv_list(raw_frozen, normalize_paths=True)
    for fp in frozen_paths:
        if not is_safe_repo_relpath(fp):
            return _err(
                f"Unsafe path in --frozen-paths: '{fp}'. "
                "Paths must be relative inside the repository without '..' or drive prefixes."
            )
    denied_paths = parse_csv_list(getattr(args, "denied_paths", ""), normalize_paths=False)
    ssh_host = str(getattr(args, "ssh_host", None) or "").strip() or None
    repo_dir = str(getattr(args, "repo_dir", None) or "").strip() or None

    raw_layers = getattr(args, "layer_order", None)
    code_rules: dict[str, Any] | None = None
    if raw_layers is not None:
        layer_list = parse_csv_list(str(raw_layers), normalize_paths=False)
        code_rules = {"layer_order": layer_list}

    blocked_domains = parse_blocked_domains(getattr(args, "blocked_domains", None))
    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "project": args.project,
        "depth": args.depth, "wip_limits": {"author": args.wip_author, "review": args.wip_review},
        "integrity_mode": args.integrity_mode, "vcs": vcs,
        "frozen_paths": frozen_paths, "denied_paths": denied_paths,
        "last_milestone_seq": 0,
        "milestones": {}, "tasks": {}, "workers": {}, "issues": {}, "metrics": {},
        "archived_workers": [], "archived_reviewers": [],
        "completion_history": [], "replan_log": [], "vendor_cooldowns": {},
        "request_anchor": default_request_anchor(), "requirements": {},
        "sources": {}, "blocked_domains": blocked_domains,
    }
    if ssh_host is not None:
        data["ssh_host"] = ssh_host
    if repo_dir is not None:
        data["repo_dir"] = repo_dir
    if code_rules is not None:
        data["code_rules"] = code_rules
    with file_lock(state_path):
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    print(f"Initialized schedule at {state_path} for project '{args.project}'.")
    return 0


def cmd_add_milestone(args: argparse.Namespace, state_path: Path) -> int:
    confirm_before_activate = bool(getattr(args, "confirm_before_activate", False))
    if confirm_before_activate and (bool(getattr(args, "active", False)) or args.status == "active"):
        return _err(
            "Cannot pass both --active and --confirm-before-activate on add-milestone; "
            "confirm intent before activating."
        )
    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.setdefault("milestones", {})
        if args.id in milestones:
            return _err(f"Milestone '{args.id}' already exists.")
        status = args.status if args.status else ("active" if args.active else "planned")
        active_flag = (
            True if status == "active"
            else (bool(args.active) if status not in CLOSED_MILESTONE_STATUSES and status not in DROPPED_MILESTONE_STATUSES else False)
        )
        ms_entry: dict[str, Any] = {
            "id": args.id, "title": args.title, "active": active_flag, "status": status,
            "needs_user_check": bool(getattr(args, "user_check", False)), "intent_confirmed": False,
        }
        if confirm_before_activate:
            ms_entry["confirm_before_activate"] = True
            ms_entry["intent_confirmed"] = False
        milestones[args.id] = ms_entry
        save_schedule(state_path, data)
    print(f"Added milestone '{args.id}' ({status}).")
    return 0


def cmd_close_milestone(args: argparse.Namespace, state_path: Path) -> int:
    if args.seq is not None and args.seq < 0:
        return _err("--seq must be non-negative.")
    stale_seq_warning = False
    with file_lock(state_path):
        data = load_schedule(state_path)
        current_seq = int(data.get("last_milestone_seq", 0))
        if args.seq is not None and args.seq < current_seq:
            return _err(f"--seq {args.seq} cannot be less than current last_milestone_seq ({current_seq}).")
        milestones = data.get("milestones", {})
        if args.id not in milestones:
            return _err(f"Milestone '{args.id}' not found.")
        if is_milestone_dropped(milestones[args.id]):
            return _err(f"Cannot close milestone '{args.id}' because it is already dropped.")
        if milestones[args.id].get("needs_user_check") is True and not milestones[args.id].get("intent_confirmed"):
            return _err(
                f"Cannot close milestone '{args.id}' before user intent is confirmed. "
                f"Run 'confirm-intent --milestone {args.id} --note <text>' first."
            )
        awaiting_user_tasks = sorted(
            tid
            for tid, t in data.get("tasks", {}).items()
            if isinstance(t, dict)
            and t.get("milestone") == args.id
            and not is_task_inactive(t)
            and t.get("awaiting_user_decision") is True
        )
        if awaiting_user_tasks:
            return _err(
                f"Cannot close milestone '{args.id}' while task(s) have awaiting_user_decision is True: "
                f"{', '.join(awaiting_user_tasks)}. Resolve via coordinator update-task --clear-user-decision, "
                "update-req, lock-request --amend-goal, cancel-task, or drop-milestone first."
            )

        blockers = [
            f"open blocking issue '{iid}'"
            for iid, item in sorted(data.get("issues", {}).items())
            if item.get("milestone") == args.id and item.get("status") == "open" and bool(item.get("blocking"))
        ]
        blockers.extend(
            f"incomplete task '{tid}' ({t.get('status')})"
            for tid, t in sorted(data.get("tasks", {}).items())
            if t.get("milestone") == args.id and t.get("status") != "done" and not is_task_inactive(t)
        )
        blockers.extend(f"active worker '{wname}'" for wname in _find_milestone_active_workers(data, args.id))
        active_monitors = sorted(
            wname
            for wname, w in data.get("workers", {}).items()
            if isinstance(w, dict)
            and w.get("status") == "active"
            and is_monitor_worker(wname, w)
            and (w.get("milestone") is None or w.get("milestone") == args.id)
        )
        for mname in active_monitors:
            if f"active worker '{mname}'" not in blockers:
                blockers.append(f"active monitor worker '{mname}' (kill and re-spawn per wave)")

        if blockers and not args.force:
            return _err(f"Cannot close milestone '{args.id}': {', '.join(blockers)}. Resolve them first or pass --force.")
        milestones[args.id]["active"], milestones[args.id]["status"] = False, "closed"
        milestones[args.id]["closed_at"] = utc_now()
        if args.seq is not None:
            record_seq_snapshot(data, args.seq)
        elif int(data.get("last_milestone_seq", 0)) == 0:
            stale_seq_warning = True
        refresh_schedule_cost_snapshots(data, state_path=state_path)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    if stale_seq_warning:
        print(
            f"WARNING: last_milestone_seq is still 0 after closing milestone '{args.id}'. "
            "Pass --seq <N> on close-milestone, complete-task, or gc to keep completion history current.",
            file=sys.stderr,
        )
    print(f"Closed milestone '{args.id}'.")
    emit_jit_hints(data, context="close-milestone")
    return 0


def cmd_activate_milestone(args: argparse.Namespace, state_path: Path) -> int:
    reopen_flag = bool(getattr(args, "reopen", False))
    clean_reason = str(getattr(args, "reason", None) or "").strip()
    if reopen_flag and not clean_reason:
        return _err("--reopen requires an explicit non-empty --reason.")

    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        if args.id not in milestones:
            return _err(f"Milestone '{args.id}' not found.")
        ms = milestones[args.id]
        is_inactive = is_milestone_closed(ms) or is_milestone_dropped(ms)
        if reopen_flag:
            if not is_inactive:
                return _err(f"Milestone '{args.id}' is already open (status '{ms.get('status')}').")
        elif is_inactive:
            return _err(f"Cannot activate milestone '{args.id}' because its status is '{ms.get('status')}'.")
        if ms.get("confirm_before_activate") is True and not ms.get("intent_confirmed"):
            return _err(
                f"Cannot activate milestone '{args.id}' before user confirmation. "
                f"Run 'confirm-intent --milestone {args.id} --note <text>' first."
            )

        now = utc_now()
        old_status = str(ms.get("status") or "")
        ms["active"], ms["status"] = True, "active"
        if reopen_flag:
            ms.pop("dropped_reason", None)
            ms["reopened_at"] = now
            ms["reopened_reason"] = clean_reason

        deactivated: list[str] = []
        if args.deactivate_others:
            for other_id, other_ms in sorted(milestones.items()):
                if other_id == args.id or is_milestone_closed(other_ms) or is_milestone_dropped(other_ms):
                    continue
                if other_ms.get("active") or other_ms.get("status") == "active":
                    other_ms["active"] = False
                    if other_ms.get("status") == "active":
                        other_ms["status"] = "planned"
                    deactivated.append(other_id)

        if reopen_flag:
            detail = f"{old_status} -> active" + (f"; deactivated {', '.join(deactivated)}" if deactivated else "")
            append_replan_log(data, "reopen-milestone", args.id, detail, clean_reason)
        else:
            detail = "active=True, status=active" + (f"; deactivated {', '.join(deactivated)}" if deactivated else "")
            append_replan_log(data, "activate-milestone", args.id, detail, clean_reason or "milestone activation")
        save_schedule(state_path, data)
    print(f"{'Reopened and activated' if reopen_flag else 'Activated'} milestone '{args.id}'.")
    return 0


def cmd_drop_milestone(args: argparse.Namespace, state_path: Path) -> int:
    reason = args.reason.strip()
    if not reason:
        return _err("--reason must be non-empty.")
    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        if args.id not in milestones:
            return _err(f"Milestone '{args.id}' not found.")
        ms = milestones[args.id]
        if is_milestone_closed(ms):
            return _err(f"Cannot drop milestone '{args.id}' because it is already closed (status '{ms.get('status')}').")
        if is_milestone_dropped(ms):
            return _err(f"Milestone '{args.id}' is already dropped.")

        tasks = data.get("tasks", {})
        done_in_ms = sorted(tid for tid, t in tasks.items() if t.get("milestone") == args.id and t.get("status") == "done")
        if done_in_ms:
            return _err(f"Cannot drop milestone '{args.id}' because it contains done tasks: {', '.join(done_in_ms)}.")

        active_workers = _find_milestone_active_workers(data, args.id)
        if active_workers:
            return _err(f"Cannot drop milestone '{args.id}' while active workers are assigned: {', '.join(active_workers)}.")

        ms_active_ids = {tid for tid, t in tasks.items() if t.get("milestone") == args.id and not is_task_inactive(t)}
        external_dependents = {
            tid: hit for tid, t in sorted(tasks.items())
            if tid not in ms_active_ids and not is_task_inactive(t)
            and (hit := [d for d in t.get("deps", []) if d in ms_active_ids])
        }
        if external_dependents and not args.detach_deps:
            details = ", ".join(f"{tid} (depends on {', '.join(deps)})" for tid, deps in external_dependents.items())
            return _err(f"Cannot drop milestone '{args.id}' because external active tasks depend on its tasks: {details}. Pass --detach-deps to detach them.")

        now = utc_now()
        if external_dependents and args.detach_deps:
            for tid in external_dependents:
                tasks[tid]["deps"] = [d for d in tasks[tid].get("deps", []) if d not in ms_active_ids]
                tasks[tid]["updated_at"] = now

        cancelled_ids = sorted(ms_active_ids)
        for tid in cancelled_ids:
            tasks[tid]["status"] = "cancelled"
            tasks[tid]["awaiting_user_decision"] = False
            tasks[tid]["cancel_reason"] = f"Milestone '{args.id}' dropped: {reason}"
            tasks[tid].setdefault("replaced_by", None)
            tasks[tid]["updated_at"] = now

        ms["active"], ms["status"], ms["dropped_reason"] = False, "dropped", reason
        detail_parts = ["status -> dropped"]
        if cancelled_ids:
            detail_parts.append(f"cancelled tasks: {', '.join(cancelled_ids)}")
        if external_dependents:
            detail_parts.append(f"detached deps on: {', '.join(sorted(external_dependents))}")
        append_replan_log(data, "drop-milestone", args.id, "; ".join(detail_parts), reason)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    print(f"Dropped milestone '{args.id}' ({len(cancelled_ids)} task(s) cancelled).")
    return 0


def cmd_add_task(args: argparse.Namespace, state_path: Path) -> int:
    unsafe_files = _find_unsafe_file_paths(args.files)
    if unsafe_files:
        return _err(
            f"Unsafe file path(s) in --files: {', '.join(unsafe_files)}. "
            "Paths must be relative inside the repository without '..' or drive prefixes."
        )
    files = parse_csv_list(args.files, normalize_paths=True)
    deps = parse_csv_list(args.deps, normalize_paths=False)
    reqs = parse_csv_list(getattr(args, "reqs", ""), normalize_paths=False)
    sources = parse_csv_list(getattr(args, "sources", ""), normalize_paths=False)
    review_lenses = parse_csv_list(getattr(args, "review_lenses", ""), normalize_paths=False)
    required_metrics = parse_csv_list(getattr(args, "required_metrics", ""), normalize_paths=False)
    raw_rlock = getattr(args, "resource_lock", None)
    if raw_rlock is not None and str(raw_rlock) != "":
        resource_lock: str | None = str(raw_rlock)
        if not is_valid_resource_lock_name(resource_lock):
            return _err(
                f"Invalid --resource-lock '{resource_lock}': "
                "must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$."
            )
    else:
        resource_lock = None

    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones, tasks = data.get("milestones", {}), data.setdefault("tasks", {})
        if args.id in tasks:
            return _err(f"Task '{args.id}' already exists.")
        if args.milestone not in milestones:
            return _err(f"Milestone '{args.milestone}' does not exist.")
        target_ms = milestones[args.milestone]
        if is_milestone_closed(target_ms) or is_milestone_dropped(target_ms):
            return _err(
                f"Cannot add task '{args.id}' to milestone '{args.milestone}' "
                f"because its status is '{target_ms.get('status')}'."
            )
        link_err = validate_req_and_source_links(data, reqs, sources)
        if link_err is not None:
            return _err(link_err)

        kind = str(getattr(args, "kind", None) or "feature").strip().lower()
        raw_cg = getattr(args, "competitive_group", None)
        comp_group = str(raw_cg).strip() if raw_cg is not None and str(raw_cg).strip() else None
        if kind not in VALID_TASK_KINDS:
            return _err(f"Invalid --kind '{kind}'.")

        now = utc_now()
        tasks[args.id] = {
            "id": args.id, "milestone": args.milestone, "title": args.title,
            "owner_worker": args.owner_worker, "files": files, "deps": deps,
            "reqs": reqs, "sources": sources,
            "review_lenses": review_lenses, "required_metrics": required_metrics,
            "resource_lock": resource_lock,
            "kind": kind, "competitive_group": comp_group,
            "status": "todo",
            "needs_arch_challenge": False,
            "awaiting_user_decision": False,
            "challenge_reviews": [],
            "require_adversarial": bool(getattr(args, "require_adversarial", False)),
            "require_cold_review": bool(getattr(args, "require_cold_review", False)),
            "commit": None, "verifications": [], "reviews": [], "rejection_rounds": 0,
            "created_at": now, "updated_at": now,
        }
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    print(f"Added task '{args.id}' under milestone '{args.milestone}'.")
    return 0


def cmd_set_task_status(args: argparse.Namespace, state_path: Path) -> int:
    new_status = args.status
    if new_status in INACTIVE_TASK_STATUSES:
        return _err(
            f"Cannot set status '{new_status}' via set-task-status. "
            "Use 'cancel-task' so dependency checks and replan_log are enforced."
        )

    warnings_out: list[str] = []
    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones, tasks, workers = data.get("milestones", {}), data.get("tasks", {}), data.get("workers", {})
        if args.id not in tasks:
            return _err(f"Task '{args.id}' not found.")

        task = tasks[args.id]
        current_status = task.get("status", "todo")
        if is_task_inactive(task):
            return _err(f"Cannot change status of inactive task '{args.id}' (status '{current_status}').")

        if task.get("awaiting_user_decision") is True and new_status in (
            "in_progress",
            "in_review",
            "done",
            "todo",
        ):
            return _err(
                f"Task '{args.id}' has a challenger-verified requirement-vs-reality conflict "
                "(awaiting_user_decision is True) and cannot transition to "
                f"'{new_status}'. Present the evidence to the user; only coordinator may unlock it "
                "after user decision via 'update-req', 'lock-request --amend-goal', 'cancel-task', "
                f"or 'update-task --id {args.id} --clear-user-decision --user-seq <int> --reason <text>'."
            )

        reopened, reopen_reason, cascade_reset_ids = False, "", []
        if current_status == "done" and new_status != "done":
            reopen_reason = args.reason.strip() if args.reason else ""
            if not getattr(args, "reopen", False) or not reopen_reason:
                return _err(
                    f"Cannot move done task '{args.id}' back to '{new_status}' "
                    "without --reopen and a non-empty --reason."
                )
            downstream_ids = _downstream_task_ids(tasks, args.id)
            active_down = sorted(
                tid for tid in downstream_ids if tasks[tid].get("status") in ("in_progress", "in_review")
            )
            if active_down:
                return _err(
                    f"Cannot reopen task '{args.id}' because downstream dependent "
                    f"task(s) are currently in_progress or in_review: {', '.join(active_down)}."
                )
            done_down = sorted(tid for tid in downstream_ids if tasks[tid].get("status") == "done")
            if done_down and not getattr(args, "cascade", False):
                return _err(
                    f"Cannot reopen task '{args.id}' because downstream dependent "
                    f"task(s) are already done: {', '.join(done_down)}. "
                    "Pass --cascade to reset downstream done tasks to todo."
                )
            for aff_tid in [args.id, *done_down]:
                aff_mid = str(tasks[aff_tid].get("milestone") or "")
                aff_ms = milestones.get(aff_mid)
                if isinstance(aff_ms, dict) and is_milestone_dropped(aff_ms):
                    return _err(
                        f"Cannot reopen task '{aff_tid}' in dropped milestone '{aff_mid}'. "
                        f"Run 'activate-milestone --id {aff_mid} --reopen --reason <text>' first."
                    )
            cascade_reset_ids, reopened = done_down, True

        dropped_ms = {mid for mid, m in milestones.items() if is_milestone_dropped(m)}
        if new_status == "in_progress":
            if task.get("needs_arch_challenge") is True:
                return _err(
                    f"Task '{args.id}' requires an architecture challenge review before continuing. "
                    f"Spawn a fresh read-only challenger and run 'pm_track.py resolve-challenge --task {args.id} "
                    "--challenger <worker> --decision <replan|continue|escalate-user> --reason <text>'."
                )
            task_mid = str(task.get("milestone") or "")
            task_ms = milestones.get(task_mid)
            if (
                isinstance(task_ms, dict)
                and task_ms.get("confirm_before_activate") is True
                and not task_ms.get("intent_confirmed")
            ):
                return _err(
                    f"Cannot start task '{args.id}' because milestone '{task_mid}' requires user confirmation "
                    f"before activation. Run 'confirm-intent --milestone {task_mid} --note <text>' first."
                )
            unconfirmed = find_unconfirmed_user_check_milestones(data, exclude_mid=task_mid)
            if unconfirmed:
                return _err(
                    f"Cannot start task '{args.id}' while sample milestone(s) {', '.join(unconfirmed)} "
                    f"await user check. Finish the sample milestone and run 'confirm-intent --milestone {unconfirmed[0]} --note <text>' first."
                )

        if new_status in ("in_progress", "in_review", "done"):
            reuse_err = check_author_reuse_transition(data, task, target_status=new_status)
            if reuse_err is not None:
                return _err(reuse_err)

        if new_status in ("in_progress", "in_review"):
            for dep_id in task.get("deps", []):
                dep_task = tasks.get(dep_id)
                if dep_task is None:
                    return _err(f"Cannot move task '{args.id}' to '{new_status}': dependency '{dep_id}' does not exist.")
                if dep_task.get("status") != "done":
                    return _err(
                        f"Cannot move task '{args.id}' to '{new_status}': "
                        f"dependency '{dep_id}' is '{dep_task.get('status')}', not 'done'."
                    )
            my_files = _normalized_files(task)
            if my_files:
                active_overlaps: list[str] = []
                for other_id, other in sorted(tasks.items()):
                    if (
                        other_id == args.id
                        or is_task_inactive(other)
                        or other.get("milestone") in dropped_ms
                        or other.get("status") not in ("in_progress", "in_review")
                        or same_competitive_group(task, other)
                    ):
                        continue
                    shared = list(
                        dict.fromkeys(
                            (s1 if s1 == s2 else f"{s1} <-> {s2}")
                            for s1 in my_files
                            for s2 in _normalized_files(other)
                            if scopes_overlap(s1, s2)
                        )
                    )
                    if shared:
                        active_overlaps.append(f"{other_id} ({other.get('status')}): {', '.join(shared)}")
                if active_overlaps:
                    return _err(
                        f"Cannot move task '{args.id}' to '{new_status}' due to active "
                        f"file ownership overlap with {'; '.join(active_overlaps)}."
                    )

        wip_limits = data.get("wip_limits") if isinstance(data.get("wip_limits"), dict) else {}
        active_count = sum(1 for t in tasks.values() if t.get("status") == "in_progress")
        if new_status == "in_progress" and current_status != "in_progress":
            wip_author = int(wip_limits.get("author", 3))
            if wip_author > 0 and active_count + 1 > wip_author:
                return _err(f"Authoring WIP limit reached ({active_count}/{wip_author}). Cannot move task '{args.id}' to 'in_progress'.")

        if new_status == "in_review" and current_status != "in_review":
            wip_review = int(wip_limits.get("review", 2))
            review_count = sum(1 for t in tasks.values() if t.get("status") == "in_review")
            if wip_review > 0 and review_count + 1 > wip_review:
                return _err(f"Review WIP limit reached ({review_count}/{wip_review}). Cannot move task '{args.id}' to 'in_review'.")

        skip_file_check = bool(getattr(args, "skip_file_check", False))
        skip_reason = str(getattr(args, "reason", None) or "").strip()
        if skip_file_check:
            if new_status != "done":
                return _err("--skip-file-check can only be used with --status done.")
            if not skip_reason:
                return _err("--skip-file-check requires a non-empty --reason.")
            task["file_check_skipped_reason"] = skip_reason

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
            if task.get("files") and isinstance(owner_w, dict) and owner_w.get("status") == "active" and owner_w.get("workspace") == "inherit":
                other_inherit = [
                    f"{oid} ({str(o.get('owner_worker', '')).strip()})"
                    for oid, o in sorted(tasks.items())
                    if oid != args.id and o.get("status") == "in_progress"
                    and o.get("milestone") not in dropped_ms and o.get("files")
                    and isinstance(workers.get(str(o.get("owner_worker", "")).strip()), dict)
                    and workers[str(o.get("owner_worker", "")).strip()].get("status") == "active"
                    and workers[str(o.get("owner_worker", "")).strip()].get("workspace") == "inherit"
                ]
                if other_inherit:
                    concurrent = ", ".join([f"{args.id} ({owner_name})", *other_inherit])
                    warnings_out.append(
                        f"Multiple 'workspace: inherit' write tasks are concurrently 'in_progress' ({concurrent}). "
                        "Ensure each worker uses an isolated remote or linked git worktree."
                    )
            if active_count >= 1:
                warnings_out.extend(
                    find_low_quota_warnings(
                        data,
                        load_local_catalog_models(),
                        incoming_in_progress=active_count + 1,
                    )
                )

        if (
            new_status == "in_progress"
            and str(data.get("vcs") or "git").strip().lower() == "snapshot"
            and str(data.get("repo_dir") or "").strip()
        ):
            snap_path = get_task_snapshot_path(state_path, args.id)
            refresh_snap = bool(getattr(args, "refresh_snapshot", False))
            if not snap_path.is_file() or refresh_snap or current_status in ("todo", "done"):
                try:
                    save_task_pre_snapshot(state_path, data, args.id)
                except OSError as exc:
                    return _err(f"Failed to capture pre-task snapshot for '{args.id}': {exc}")

        now = utc_now()
        task["status"] = new_status
        if new_status in ("in_progress", "in_review") and task.get("competitive_group"):
            warnings_out.extend(find_competitive_inherit_warnings(data))
        if new_status == "done":
            owner_name = str(task.get("owner_worker", "")).strip()
            owner_w = workers.get(owner_name) if owner_name else None
            if isinstance(owner_w, dict) and owner_w.get("model") and str(owner_w["model"]).strip():
                task["completed_model"] = str(owner_w["model"]).strip()
        if reopened:
            reopened_ms: list[str] = []
            for tid_reset, st_val in [(args.id, new_status), *[(dtid, "todo") for dtid in cascade_reset_ids]]:
                t_obj = tasks[tid_reset]
                t_obj["status"] = st_val
                prev_model = t_obj.pop("completed_model", None)
                if prev_model:
                    t_obj["last_completed_model"] = prev_model
                t_obj["reopen_count"] = int(t_obj.get("reopen_count", 0)) + 1
                t_obj["reopened_at_verify_count"] = len(t_obj.get("verifications", []))
                t_obj["reopened_at_review_count"] = len(t_obj.get("reviews", []))
                t_obj["reopened_at"] = now
                t_obj["updated_at"] = now
                mid_reset = str(t_obj.get("milestone") or "")
                ms_obj = milestones.get(mid_reset)
                if isinstance(ms_obj, dict) and is_milestone_closed(ms_obj):
                    ms_obj["status"], ms_obj["active"] = "active", True
                    ms_obj["reopened_at"], ms_obj["reopened_reason"] = now, reopen_reason
                    if mid_reset not in reopened_ms:
                        reopened_ms.append(mid_reset)
            reopened_ms.sort()
            action_name = "reopen-cascade" if cascade_reset_ids else "reopen-task"
            detail_msg = (
                f"done -> {new_status}; cascade reset to todo: {', '.join(cascade_reset_ids)}"
                if cascade_reset_ids
                else f"done -> {new_status}"
            )
            if reopened_ms:
                detail_msg += f"; reopened milestone(s): {', '.join(reopened_ms)}"
            append_replan_log(data, action_name, args.id, detail_msg, reopen_reason)
        if args.commit is not None:
            task["commit"] = args.commit
        if skip_file_check:
            append_replan_log(data, "skip-file-check", args.id, "file-scope check skipped", skip_reason)
        task["updated_at"] = now
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    for warn_msg in dict.fromkeys(warnings_out):
        print(f"WARNING: {warn_msg}", file=sys.stderr)
    print(f"Task '{args.id}' status set to '{new_status}'.")
    emit_jit_hints(data, context="set-task-status")
    return 0


def cmd_update_task(args: argparse.Namespace, state_path: Path) -> int:
    clear_user_decision = bool(getattr(args, "clear_user_decision", False))
    raw_user_seq = getattr(args, "user_seq", None)
    user_seq: int | None = None
    if clear_user_decision:
        if raw_user_seq is None or isinstance(raw_user_seq, bool) or int(raw_user_seq) <= 0:
            return _err("--clear-user-decision requires a positive integer --user-seq (> 0).")
        user_seq = int(raw_user_seq)
        if not (args.reason and str(args.reason).strip()):
            return _err("--clear-user-decision requires a non-empty --reason.")
    elif raw_user_seq is not None:
        return _err("--user-seq on update-task can only be used with --clear-user-decision.")
    if args.title is not None and not args.title.strip():
        return _err("--title must be non-empty.")
    if args.owner_worker is not None and not args.owner_worker.strip():
        return _err("--owner-worker must be non-empty.")
    if args.files is not None:
        unsafe_files = _find_unsafe_file_paths(args.files)
        if unsafe_files:
            return _err(
                f"Unsafe file path(s) in --files: {', '.join(unsafe_files)}. "
                "Paths must be relative inside the repository without '..' or drive prefixes."
            )

    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones, tasks = data.get("milestones", {}), data.get("tasks", {})
        if args.id not in tasks:
            return _err(f"Task '{args.id}' not found.")

        task = tasks[args.id]
        current_status = task.get("status", "todo")
        if current_status == "done" or is_task_inactive(task):
            return _err(f"Cannot update task '{args.id}' because its status is '{current_status}'.")
        if task.get("awaiting_user_decision") is True and not clear_user_decision:
            return _err(
                f"Cannot modify or move task '{args.id}' while awaiting_user_decision is True. "
                "Resolve via coordinator update-task --clear-user-decision, update-req, "
                "lock-request --amend-goal, cancel-task, or drop-milestone."
            )

        new_milestone = args.milestone if args.milestone is not None else task.get("milestone")
        if args.milestone is not None:
            if new_milestone not in milestones:
                return _err(f"Milestone '{new_milestone}' does not exist.")
            target_ms = milestones[new_milestone]
            if is_milestone_closed(target_ms) or is_milestone_dropped(target_ms):
                return _err(
                    f"Cannot move task '{args.id}' to milestone '{new_milestone}' (status '{target_ms.get('status')}')."
                )

        raw_cg = getattr(args, "competitive_group", None)
        cand_cg = (
            (str(raw_cg).strip() or None) if raw_cg is not None else task.get("competitive_group")
        )
        raw_rlock = getattr(args, "resource_lock", None)
        if raw_rlock is not None:
            if str(raw_rlock) == "":
                cand_rlock: str | None = None
            else:
                cand_rlock = str(raw_rlock)
                if not is_valid_resource_lock_name(cand_rlock):
                    return _err(
                        f"Invalid --resource-lock '{cand_rlock}': "
                        "must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$."
                    )
        else:
            cand_rlock = task.get("resource_lock")
        new_kind = getattr(args, "kind", None)
        if new_kind is not None and new_kind not in VALID_TASK_KINDS:
            return _err(f"Invalid --kind '{new_kind}'.")

        new_deps = parse_csv_list(args.deps, normalize_paths=False) if args.deps is not None else list(task.get("deps", []))
        new_files = parse_csv_list(args.files, normalize_paths=True) if args.files is not None else list(task.get("files", []))
        raw_reqs, raw_srcs = getattr(args, "reqs", None), getattr(args, "sources", None)
        new_reqs = parse_csv_list(raw_reqs, normalize_paths=False) if raw_reqs is not None else list(task.get("reqs", []))
        new_srcs = parse_csv_list(raw_srcs, normalize_paths=False) if raw_srcs is not None else list(task.get("sources", []))
        raw_lenses = getattr(args, "review_lenses", None)
        raw_req_metrics = getattr(args, "required_metrics", None)
        new_lenses = parse_csv_list(raw_lenses, normalize_paths=False) if raw_lenses is not None else list(task.get("review_lenses", []))
        new_req_metrics = parse_csv_list(raw_req_metrics, normalize_paths=False) if raw_req_metrics is not None else list(task.get("required_metrics", []))
        if raw_reqs is not None or raw_srcs is not None:
            link_err = validate_req_and_source_links(data, new_reqs if raw_reqs is not None else [], new_srcs if raw_srcs is not None else [])
            if link_err is not None:
                return _err(link_err)

        if args.deps is not None or args.files is not None or raw_cg is not None:
            if args.deps is not None:
                if args.id in new_deps:
                    return _err(f"Task '{args.id}' cannot depend on itself.")
                for dep_id in new_deps:
                    if dep_id not in tasks:
                        return _err(f"Dependency task '{dep_id}' does not exist.")
                    if is_task_inactive(tasks[dep_id]):
                        return _err(
                            f"Cannot depend on inactive task '{dep_id}' (status '{tasks[dep_id].get('status')}')."
                        )

            active_ids = sorted(tid for tid, t in tasks.items() if not is_task_inactive(t))
            active_set = set(active_ids)
            candidate_deps_map = {
                tid: [d for d in (new_deps if tid == args.id else tasks[tid].get("deps", [])) if d in active_set]
                for tid in active_ids
            }
            if args.deps is not None:
                _, cycle_nodes, _ = detect_cycles_kahn(active_ids, candidate_deps_map)
                if cycle_nodes:
                    return _err(
                        f"Updating dependencies on '{args.id}' introduces a DAG cycle involving: {', '.join(cycle_nodes)}."
                    )

            dropped_ms = {mid for mid, m in milestones.items() if is_milestone_dropped(m)}
            anc = compute_dag_ancestors(active_ids, candidate_deps_map)
            my_anc = anc.get(args.id, set())
            cand_task = {"competitive_group": cand_cg}
            overlaps: list[str] = []
            for tid, other in sorted(tasks.items()):
                if (
                    tid == args.id
                    or other.get("status") == "done"
                    or is_task_inactive(other)
                    or other.get("milestone") in dropped_ms
                    or tid in my_anc
                    or args.id in anc.get(tid, set())
                    or same_competitive_group(cand_task, other)
                ):
                    continue
                for s1 in new_files:
                    for s2 in _normalized_files(other):
                        if scopes_overlap(s1, s2):
                            label = (
                                f"'{s1}' (owned by {tid})" if s1 == s2 else f"'{s1}' overlaps '{s2}' (owned by {tid})"
                            )
                            if label not in overlaps:
                                overlaps.append(label)
            if overlaps:
                return _err(f"File ownership overlap for task '{args.id}': {'; '.join(overlaps)}.")

        if (
            args.owner_worker is not None
            and args.owner_worker != task.get("owner_worker")
            and current_status in ("in_progress", "in_review")
        ):
            cand_for_reuse = dict(task)
            cand_for_reuse["owner_worker"] = args.owner_worker
            cand_for_reuse["milestone"] = new_milestone
            cand_for_reuse["deps"] = new_deps
            cand_for_reuse["files"] = new_files
            reuse_err = check_author_reuse_transition(
                data, cand_for_reuse, target_status=current_status
            )
            if reuse_err is not None:
                return _err(reuse_err)

        changes: list[str] = []
        for field, val in (
            ("title", args.title), ("milestone", new_milestone if args.milestone is not None else None),
            ("owner_worker", args.owner_worker), ("kind", new_kind),
        ):
            if val is not None and val != task.get(field):
                changes.append(f"{field}: {task.get(field)} -> {val}")
                task[field] = val
        req_adv = getattr(args, "require_adversarial", None)
        if req_adv is True and not bool(task.get("require_adversarial", False)):
            changes.append("require_adversarial: False -> True")
            task["require_adversarial"] = True
        req_cold = getattr(args, "require_cold_review", None)
        if req_cold is not None and bool(req_cold) != bool(task.get("require_cold_review", False)):
            changes.append(
                f"require_cold_review: {bool(task.get('require_cold_review', False))} -> {bool(req_cold)}"
            )
            task["require_cold_review"] = bool(req_cold)
        if raw_cg is not None and cand_cg != task.get("competitive_group"):
            changes.append(f"competitive_group: {task.get('competitive_group')} -> {cand_cg}")
            task["competitive_group"] = cand_cg
        if raw_rlock is not None and cand_rlock != task.get("resource_lock"):
            changes.append(f"resource_lock: {task.get('resource_lock')} -> {cand_rlock}")
            task["resource_lock"] = cand_rlock
        if args.files is not None and new_files != task.get("files", []):
            old_files = list(task.get("files", []))
            if len(old_files) + len(new_files) > 8:
                added = [p for p in new_files if p not in set(old_files)]
                removed = [p for p in old_files if p not in set(new_files)]
                sample = ", ".join((added + removed)[:5]) or "reordered"
                changes.append(f"files: +{len(added)} / -{len(removed)} path(s) (total {len(new_files)}; sample: {sample})")
            else:
                changes.append(f"files: {old_files} -> {new_files}")
            task["files"] = new_files
        if args.deps is not None and new_deps != task.get("deps", []):
            changes.append(f"deps: {task.get('deps', [])} -> {new_deps}")
            task["deps"] = new_deps
        if raw_reqs is not None and new_reqs != task.get("reqs", []):
            changes.append(f"reqs: {task.get('reqs', [])} -> {new_reqs}")
            task["reqs"] = new_reqs
        if raw_srcs is not None and new_srcs != task.get("sources", []):
            changes.append(f"sources: {task.get('sources', [])} -> {new_srcs}")
            task["sources"] = new_srcs
        if raw_lenses is not None:
            if new_lenses != task.get("review_lenses", []):
                changes.append(f"review_lenses: {task.get('review_lenses', [])} -> {new_lenses}")
            task["review_lenses"] = new_lenses
        if raw_req_metrics is not None:
            if new_req_metrics != task.get("required_metrics", []):
                changes.append(f"required_metrics: {task.get('required_metrics', [])} -> {new_req_metrics}")
            task["required_metrics"] = new_req_metrics

        task["updated_at"] = utc_now()
        reason = args.reason.strip() if args.reason and args.reason.strip() else "plan update"
        if clear_user_decision:
            was_awaiting = bool(task.get("awaiting_user_decision", False))
            task["awaiting_user_decision"] = False
            append_replan_log(
                data,
                "clear-user-decision",
                args.id,
                f"awaiting_user_decision: {was_awaiting} -> False; user_seq={user_seq}",
                reason,
            )
            if changes:
                append_replan_log(data, "update-task", args.id, "; ".join(changes), reason)
            detail = "; ".join([f"awaiting_user_decision -> False (user_seq={user_seq})", *changes])
        else:
            detail = "; ".join(changes) if changes else "no field changes"
            append_replan_log(data, "update-task", args.id, detail, reason)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    print(f"Updated task '{args.id}': {detail}.")
    return 0


def cmd_cancel_task(args: argparse.Namespace, state_path: Path) -> int:
    reason = args.reason.strip()
    if not reason:
        return _err("--reason must be non-empty.")
    if args.rewire_deps and args.detach_deps:
        return _err("--rewire-deps and --detach-deps cannot be used together.")
    if args.rewire_deps and not args.replaced_by:
        return _err("--rewire-deps requires --replaced-by.")

    with file_lock(state_path):
        data = load_schedule(state_path)
        tasks = data.get("tasks", {})
        if args.id not in tasks:
            return _err(f"Task '{args.id}' not found.")

        task = tasks[args.id]
        current_status = task.get("status", "todo")
        if current_status == "done":
            return _err(f"Cannot cancel or replace task '{args.id}' because it is already 'done'.")
        if is_task_inactive(task):
            return _err(f"Task '{args.id}' is already inactive (status '{current_status}').")

        if args.replaced_by is not None:
            if args.replaced_by == args.id:
                return _err(f"Task '{args.id}' cannot be replaced by itself.")
            if args.replaced_by not in tasks:
                return _err(f"Replacement task '{args.replaced_by}' does not exist.")
            if is_task_inactive(tasks[args.replaced_by]):
                return _err(
                    f"Replacement task '{args.replaced_by}' is inactive (status '{tasks[args.replaced_by].get('status')}')."
                )

        downstream = sorted(
            tid
            for tid, t in tasks.items()
            if tid != args.id and not is_task_inactive(t) and args.id in t.get("deps", [])
        )
        rewired_map: dict[str, list[str]] = {}
        if args.rewire_deps and args.replaced_by:
            for tid in downstream:
                rewired_map[tid] = list(
                    dict.fromkeys(args.replaced_by if d == args.id else d for d in tasks[tid].get("deps", []))
                )
            remaining_ids = sorted(tid for tid, t in tasks.items() if tid != args.id and not is_task_inactive(t))
            remaining_set = set(remaining_ids)
            cand_map = {
                tid: [d for d in (rewired_map.get(tid, tasks[tid].get("deps", []))) if d in remaining_set]
                for tid in remaining_ids
            }
            _, cycle_nodes, _ = detect_cycles_kahn(remaining_ids, cand_map)
            if cycle_nodes:
                return _err(
                    f"Rewiring dependencies from '{args.id}' to '{args.replaced_by}' "
                    f"introduces a DAG cycle involving: {', '.join(cycle_nodes)}."
                )
        elif args.detach_deps:
            for tid in downstream:
                rewired_map[tid] = [d for d in tasks[tid].get("deps", []) if d != args.id]
        elif downstream:
            return _err(
                f"Cannot mark task '{args.id}' as '{args.status}' because active downstream task(s) "
                f"depend on it: {', '.join(downstream)}. Pass --rewire-deps with --replaced-by, "
                "or pass --detach-deps."
            )

        now = utc_now()
        for tid, updated_deps in rewired_map.items():
            tasks[tid]["deps"], tasks[tid]["updated_at"] = updated_deps, now

        task["status"] = args.status
        task["awaiting_user_decision"] = False
        task["cancel_reason"] = reason
        task["replaced_by"] = args.replaced_by
        task["updated_at"] = now

        detail_parts = [f"status -> {args.status}"]
        if args.replaced_by:
            detail_parts.append(f"replaced_by={args.replaced_by}")
        if downstream and args.rewire_deps:
            detail_parts.append(f"rewired deps on {', '.join(downstream)}")
        elif downstream and args.detach_deps:
            detail_parts.append(f"detached deps on {', '.join(downstream)}")
        append_replan_log(data, "cancel-task", args.id, "; ".join(detail_parts), reason)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    print(f"Marked task '{args.id}' as '{args.status}'.")
    return 0


def _scope_matches_task_files(scope_str: str, task_files: list[str]) -> bool:
    """Return True if an issue scope string overlaps or matches any file scope in task_files."""
    norm_scope = normalize_path(scope_str)
    if not norm_scope or not task_files:
        return False
    for tf in task_files:
        if (
            scopes_overlap(norm_scope, tf)
            or path_matches_scope(tf, norm_scope)
            or path_matches_scope(norm_scope, tf)
            or tf.startswith(f"{norm_scope}/")
            or norm_scope.startswith(f"{tf}/")
        ):
            return True
    return False


def cmd_resolve_challenge(args: argparse.Namespace, state_path: Path) -> int:
    """Resolve an active architecture challenge block on a task with a registered challenger worker."""
    task_id = str(getattr(args, "task", None) or "").strip()
    challenger = str(getattr(args, "challenger", None) or "").strip()
    decision = str(getattr(args, "decision", None) or "").strip().lower()
    reason = str(getattr(args, "reason", None) or "").strip()
    review_file = getattr(args, "review_file", None)

    if not task_id:
        return _err("--task must be non-empty.")
    if not challenger:
        return _err("--challenger must be non-empty.")
    if decision not in ("replan", "continue", "escalate-user"):
        return _err("--decision must be 'replan', 'continue', or 'escalate-user'.")
    if not reason:
        return _err("--reason must be non-empty.")
    raw_review_file = str(review_file or "").strip()
    if decision == "escalate-user":
        if not raw_review_file:
            return _err("--decision escalate-user requires a non-empty --review-file <path>.")
        resolved_rf = _resolve_existing_file(raw_review_file, state_path.parent)
        if resolved_rf is None:
            return _err(f"Challenger review file not found: '{raw_review_file}'.")
        try:
            rf_size = resolved_rf.stat().st_size
        except OSError as exc:
            return _err(f"Could not inspect challenger review file '{raw_review_file}': {exc}")
        if rf_size <= 0:
            return _err(f"Challenger review file is empty: '{raw_review_file}'.")

    with file_lock(state_path):
        data = load_schedule(state_path)
        tasks = data.get("tasks", {})
        workers = data.get("workers", {})
        if task_id not in tasks:
            return _err(f"Task '{task_id}' not found.")
        task = tasks[task_id]
        if is_task_inactive(task):
            return _err(
                f"Cannot resolve challenge on inactive task '{task_id}' (status '{task.get('status')}')."
            )
        if task.get("awaiting_user_decision") is True:
            return _err(
                f"Task '{task_id}' already has an unresolved awaiting_user_decision escalation. "
                "Wait for coordinator resolution before recording another challenge review."
            )
        if task.get("needs_arch_challenge") is not True and task.get("status") != "blocked":
            return _err(
                f"Task '{task_id}' does not currently have needs_arch_challenge set and is not 'blocked'."
            )
        worker = workers.get(challenger)
        if not isinstance(worker, dict):
            return _err(f"Challenger worker '{challenger}' is not registered in workers.")
        if str(worker.get("role", "")).strip().lower() != "challenger":
            return _err(
                f"Worker '{challenger}' has role '{worker.get('role')}', expected 'challenger'."
            )
        owner_name = str(task.get("owner_worker", "")).strip()
        if challenger == owner_name:
            return _err(
                f"Challenger '{challenger}' cannot be the owner_worker of task '{task_id}'."
            )
        other_tids = find_reviewer_other_tasks(data, challenger, task_id)
        if other_tids:
            return _err(
                f"Challenger '{challenger}' was already used on other task(s) ({', '.join(other_tids)}). "
                "Spawn a fresh challenger."
            )

        now = utc_now()
        challenger_model = str(worker.get("model") or "").strip() or None
        record = {
            "challenger": challenger,
            "challenger_model": challenger_model,
            "challenged_owner": owner_name,
            "decision": decision,
            "reason": reason,
            "review_file": normalize_path(raw_review_file) if raw_review_file else None,
            "timestamp": now,
        }
        task.setdefault("challenge_reviews", []).append(record)
        task["needs_arch_challenge"] = False
        if decision == "escalate-user":
            task["status"] = "blocked"
            task["awaiting_user_decision"] = True
        task["updated_at"] = now
        append_replan_log(
            data,
            "resolve-challenge",
            task_id,
            f"challenger={challenger}; decision={decision}",
            reason,
        )
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)

    print(
        json.dumps(
            {
                "task": task_id,
                "challenger": challenger,
                "challenger_model": challenger_model,
                "decision": decision,
                "needs_arch_challenge": False,
                "awaiting_user_decision": bool(task.get("awaiting_user_decision", False)),
                "timestamp": now,
            },
            indent=2,
        )
    )
    emit_jit_hints(data, context="resolve-challenge", stream=sys.stderr)
    return 0


def cmd_add_issue(args: argparse.Namespace, state_path: Path) -> int:
    triggered_tasks: list[str] = []
    with file_lock(state_path):
        data = load_schedule(state_path)
        issues = data.setdefault("issues", {})
        if args.id in issues:
            return _err(f"Issue '{args.id}' already exists.")
        if args.milestone and args.milestone not in data.get("milestones", {}):
            return _err(f"Milestone '{args.milestone}' does not exist.")
        raw_scope = getattr(args, "scope", None)
        scope_val = str(raw_scope).strip() if raw_scope is not None and str(raw_scope).strip() else None
        issue_srcs = parse_csv_list(getattr(args, "sources", ""), normalize_paths=False)
        link_err = validate_req_and_source_links(data, [], issue_srcs)
        if link_err is not None:
            return _err(link_err)
        is_blocking = bool(getattr(args, "blocking", False))
        now = utc_now()
        issues[args.id] = {
            "id": args.id, "kind": args.kind, "blocking": is_blocking, "title": args.title,
            "owner": args.owner, "milestone": args.milestone, "scope": scope_val, "sources": issue_srcs,
            "status": "open", "resolution": None, "created_at": now, "closed_at": None,
        }

        if args.kind == "dead_end" and scope_val:
            milestones = data.get("milestones", {})
            dropped_ms = {
                mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)
            }
            open_dead_ends = [
                item
                for item in issues.values()
                if isinstance(item, dict)
                and item.get("kind") == "dead_end"
                and item.get("status") == "open"
                and str(item.get("scope") or "").strip()
            ]
            for tid, task in sorted(data.get("tasks", {}).items()):
                if (
                    not isinstance(task, dict)
                    or task.get("status") == "done"
                    or is_task_inactive(task)
                    or task.get("milestone") in dropped_ms
                ):
                    continue
                t_files = _normalized_files(task)
                if not _scope_matches_task_files(scope_val, t_files):
                    continue
                overlap_count = sum(
                    1
                    for item in open_dead_ends
                    if _scope_matches_task_files(str(item.get("scope") or ""), t_files)
                )
                if overlap_count >= 2:
                    task["needs_arch_challenge"] = True
                    task["updated_at"] = now
                    append_replan_log(
                        data,
                        "arch-challenge-triggered",
                        tid,
                        f"open_dead_ends={overlap_count}; scope={scope_val}",
                        "repeated dead_end issues on overlapping task scope",
                    )
                    triggered_tasks.append(tid)

        save_schedule(state_path, data)
    print(f"Added issue '{args.id}' ({args.kind}, {'blocking' if is_blocking else 'non-blocking'}).")
    if triggered_tasks:
        print(
            f"WARNING: Architecture challenge triggered for task(s): {', '.join(triggered_tasks)}.",
            file=sys.stderr,
        )
    emit_jit_hints(data, context="add-issue")
    return 0


def cmd_set_metric(args: argparse.Namespace, state_path: Path) -> int:
    name = str(args.name or "").strip()
    if not name:
        return _err("--name must be non-empty.")
    clear_flag = bool(getattr(args, "clear", False))
    min_raw = getattr(args, "min", None)
    max_raw = getattr(args, "max", None)
    if not clear_flag:
        if min_raw is None and max_raw is None:
            return _err("At least one of --min or --max is required unless --clear is specified.")
        if min_raw is not None and max_raw is not None and float(min_raw) > float(max_raw):
            return _err(f"--min ({float(min_raw):g}) cannot exceed --max ({float(max_raw):g}).")
    with file_lock(state_path):
        data = load_schedule(state_path)
        metrics = data.setdefault("metrics", {})
        if clear_flag:
            existed = name in metrics
            metrics.pop(name, None)
            append_replan_log(data, "set-metric", name, "cleared" if existed else "cleared (not set)", "metric baseline update")
            save_schedule(state_path, data)
            print(f"Cleared metric baseline '{name}'.")
            return 0
        unit = str(getattr(args, "unit", "") or "").strip()
        now = utc_now()
        suffix = f" {unit}" if unit else ""
        min_val = float(min_raw) if min_raw is not None else None
        max_val = float(max_raw) if max_raw is not None else None
        metrics[name] = {
            "name": name,
            "min": min_val,
            "max": max_val,
            "unit": unit,
            "updated_at": now,
        }
        if min_val is not None and max_val is not None:
            detail = f"[{min_val:g}, {max_val:g}]{suffix}"
        elif min_val is not None:
            detail = f">= {min_val:g}{suffix}"
        else:
            detail = f"<= {max_val:g}{suffix}"
        append_replan_log(data, "set-metric", name, detail, "metric baseline update")
        save_schedule(state_path, data)
    print(f"Set metric baseline '{name}': {detail}.")
    return 0


def cmd_close_issue(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
        issues = data.get("issues", {})
        if args.id not in issues:
            return _err(f"Issue '{args.id}' not found.")
        issues[args.id]["status"] = "closed"
        issues[args.id]["resolution"] = args.resolution
        issues[args.id]["closed_at"] = utc_now()
        save_schedule(state_path, data)
    print(f"Closed issue '{args.id}'.")
    return 0


def cmd_validate(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
    completion_warnings: list[str] = []
    errors = validate_schedule(
        data,
        check_completion=bool(getattr(args, "check_completion", False)),
        state_path=state_path,
        warnings=completion_warnings,
    )
    if errors:
        print(f"Validation failed with {len(errors)} error(s):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    cat_arg = getattr(args, "catalog", None)
    if cat_arg:
        load_local_catalog_models(Path(cat_arg), strict=True)
    for warn_msg in (
        *find_worker_reuse_warnings(data),
        *find_competitive_inherit_warnings(data),
        *find_req_and_source_warnings(data),
        *completion_warnings,
    ):
        print(f"WARNING: {warn_msg}", file=sys.stderr)
    print("OK: All validation checks passed.")
    emit_jit_hints(data, context="validate")
    return 0


def cmd_render(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
    cat_arg = getattr(args, "catalog", None)
    catalog_models = load_local_catalog_models(Path(cat_arg) if cat_arg else None, strict=bool(cat_arg))
    try:
        markdown = get_progress_renderer()(data, catalog_models)
    except ValueError as exc:
        return _err(str(exc))
    out_path = Path(args.out)
    atomic_write_text(out_path, markdown)
    print(f"Rendered progress report to {out_path}.")
    return 0
