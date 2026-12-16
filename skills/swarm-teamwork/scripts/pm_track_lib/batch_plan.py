"""Single-transaction batch plan application (apply-plan) and composite wave close."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import shutil
import sys
from typing import Any

from .briefs import write_task_or_worker_brief
from .cost_telemetry import refresh_schedule_cost_snapshots
from .gc_archive import _plan_and_apply_gc, list_linked_worktrees, render_handoff_markdown
from .model_stats import _merge_catalog_model_stats, compute_model_stats
from .requirements import (
    _resolve_existing_file,
    clear_awaiting_user_decision_tasks,
    default_request_anchor,
    has_unconfirmed_user_check,
    parse_blocked_domains,
    snapshot_active_must_baseline,
    validate_req_and_source_links,
    write_anchor_mirror,
)
from .schema_check import check_catalog_schema
from .storage import (
    CLOSED_MILESTONE_STATUSES,
    DROPPED_MILESTONE_STATUSES,
    SCHEMA_VERSION,
    VALID_INTEGRITY_MODES,
    VALID_ISSUE_KINDS,
    VALID_MILESTONE_STATUSES,
    VALID_REQ_KINDS,
    VALID_SOURCE_TIERS,
    VALID_TASK_KINDS,
    VALID_VCS_MODES,
    VALID_WORKSPACES,
    append_replan_log,
    atomic_write_text,
    compute_file_sha256,
    emit_jit_hints,
    err_exit as _err,
    extract_url_host,
    file_lock,
    get_guards_path,
    get_progress_renderer,
    host_matches_blocked,
    is_milestone_closed,
    is_milestone_dropped,
    is_safe_repo_relpath,
    is_task_inactive,
    is_unsafe_root_dir,
    is_valid_resource_lock_name,
    is_valid_worker_name,
    load_local_catalog_models,
    load_schedule,
    normalize_path,
    parse_csv_list,
    record_seq_snapshot,
    run_git_cmd,
    sanitize_filename_part,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)
from .task_commands import _find_milestone_active_workers
from .validation import is_monitor_worker, validate_schedule
from .worker_commands import (
    _bundled_isolated_review_guides,
    _check_active_vendor_cooldown,
    _merge_unique_paths,
)


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _str(val: Any) -> str:
    return str(val or "").strip()


def _parse_str_list(
    raw: Any, field: str, errors: list[str], normalize_paths: bool = False
) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return parse_csv_list(raw, normalize_paths=normalize_paths)
    if not isinstance(raw, list):
        errors.append(f"{field} must be a list of strings or a comma-separated string.")
        return []
    out: list[str] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, str):
            errors.append(f"{field}[{idx}] must be a string.")
            continue
        cleaned = normalize_path(item) if normalize_paths else item.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _iter_section(
    plan: dict[str, Any], key: str, errors: list[str]
) -> list[tuple[int, dict[str, Any]]]:
    items = plan.get(key)
    if items is None:
        return []
    if not isinstance(items, list):
        errors.append(f"'{key}' must be a list.")
        return []
    rows: list[tuple[int, dict[str, Any]]] = []
    for idx, item in enumerate(items):
        if isinstance(item, dict):
            rows.append((idx, item))
        else:
            errors.append(f"{key}[{idx}] must be an object.")
    return rows


def _build_init_schedule(
    init_cfg: Any,
    state_path: Path,
    plan_allow_overwrite: bool,
    errors: list[str],
) -> dict[str, Any] | None:
    if not isinstance(init_cfg, dict):
        errors.append("'init' must be a JSON object.")
        return None
    allow_overwrite = bool(init_cfg.get("allow_overwrite", False)) or plan_allow_overwrite
    if state_path.exists() and not allow_overwrite:
        errors.append(
            f"State file '{state_path.as_posix()}' already exists. "
            "Set init.allow_overwrite=true to replace it or omit 'init' to extend it."
        )
        return None

    project = _str(init_cfg.get("project"))
    depth = init_cfg.get("depth")
    if not project:
        errors.append("init.project must be a non-empty string.")
    if not _is_int(depth) or depth not in (1, 2, 3):
        errors.append("init.depth must be 1, 2, or 3.")

    wip_author = init_cfg.get("wip_author", 3)
    wip_review = init_cfg.get("wip_review", 2)
    if not _is_int(wip_author) or wip_author < 0 or not _is_int(wip_review) or wip_review < 0:
        errors.append("init.wip_author and init.wip_review must be integers >= 0.")

    mode = _str(init_cfg.get("integrity_mode") or "development")
    if mode not in VALID_INTEGRITY_MODES:
        errors.append(f"init.integrity_mode '{mode}' is invalid.")

    vcs = _str(init_cfg.get("vcs") or "git").lower()
    if vcs not in VALID_VCS_MODES:
        errors.append(
            f"init.vcs '{vcs}' is invalid (expected one of: {', '.join(VALID_VCS_MODES)})."
        )

    raw_frozen_items = _parse_str_list(
        init_cfg.get("frozen_paths"), "init.frozen_paths", errors, normalize_paths=False
    )
    unsafe_frozen = [fp for fp in raw_frozen_items if not is_safe_repo_relpath(fp)]
    if unsafe_frozen:
        errors.append(f"init.frozen_paths has unsafe path(s): {', '.join(unsafe_frozen)}.")
    frozen_paths = _parse_str_list(
        raw_frozen_items, "init.frozen_paths", errors, normalize_paths=True
    )
    denied_paths = _parse_str_list(
        init_cfg.get("denied_paths"), "init.denied_paths", errors, normalize_paths=False
    )

    raw_domains = _parse_str_list(init_cfg.get("blocked_domains"), "init.blocked_domains", errors)
    blocked = parse_blocked_domains(",".join(raw_domains))

    for old_key in ("max_source_lines", "max_test_lines"):
        if old_key in init_cfg:
            errors.append(
                f"init.{old_key} is obsolete (per-file line-limit rules were removed; use check-code --diagnose)."
            )
    raw_layers = init_cfg.get("layer_order")
    code_rules: dict[str, Any] | None = None
    if raw_layers is not None:
        code_rules = {
            "layer_order": _parse_str_list(raw_layers, "init.layer_order", errors),
        }

    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "project": project,
        "depth": depth if _is_int(depth) else 1,
        "wip_limits": {
            "author": wip_author if _is_int(wip_author) else 3,
            "review": wip_review if _is_int(wip_review) else 2,
        },
        "integrity_mode": mode,
        "vcs": vcs if vcs in VALID_VCS_MODES else "git",
        "frozen_paths": frozen_paths,
        "denied_paths": denied_paths,
        "last_milestone_seq": 0,
        "milestones": {},
        "tasks": {},
        "workers": {},
        "issues": {},
        "metrics": {},
        "archived_workers": [],
        "archived_reviewers": [],
        "completion_history": [],
        "replan_log": [],
        "vendor_cooldowns": {},
        "request_anchor": default_request_anchor(),
        "requirements": {},
        "sources": {},
        "blocked_domains": blocked,
    }
    for opt_key in ("ssh_host", "repo_dir"):
        val = _str(init_cfg.get(opt_key))
        if val:
            data[opt_key] = val
    if code_rules is not None:
        data["code_rules"] = code_rules
    return data


def _apply_sources(
    data: dict[str, Any],
    plan: dict[str, Any],
    state_path: Path,
    now: str,
    errors: list[str],
) -> int:
    sources = data.setdefault("sources", {})
    blocked_domains = data.get("blocked_domains", [])
    added = 0
    for idx, item in _iter_section(plan, "sources", errors):
        sid = _str(item.get("id"))
        locator = _str(item.get("locator"))
        title = _str(item.get("title"))
        tier = item.get("tier")
        if not sid or not locator or not title or not _is_int(tier) or tier not in VALID_SOURCE_TIERS:
            errors.append(f"sources[{idx}] requires non-empty id, locator, title, and tier (1-3).")
            continue
        if sid in sources:
            errors.append(f"Source '{sid}' already exists.")
            continue
        host = extract_url_host(locator)
        blocked = host_matches_blocked(host, blocked_domains)
        if blocked is not None:
            errors.append(
                f"Source '{sid}' locator host '{host}' matches blocked domain '{blocked}'."
            )
            continue
        verified_by = _str(item.get("verified_by")) or None
        if verified_by is not None:
            ref = sources.get(verified_by)
            log_file = _resolve_existing_file(verified_by, state_path.parent)
            is_tier1_ref = isinstance(ref, dict) and ref.get("tier") == 1 and verified_by != sid
            is_nonempty_log = log_file is not None and log_file.stat().st_size > 0
            if not is_tier1_ref and not is_nonempty_log:
                errors.append(f"Source '{sid}' has invalid verified_by '{verified_by}'.")
                continue
        sources[sid] = {
            "id": sid,
            "tier": int(tier),
            "locator": locator,
            "title": title,
            "verified": bool(verified_by) if int(tier) == 3 else True,
            "verified_by": verified_by,
            "updated_at": now,
        }
        added += 1
    return added


def _apply_milestones_and_reqs(
    data: dict[str, Any],
    plan: dict[str, Any],
    now: str,
    errors: list[str],
) -> tuple[int, int]:
    milestones = data.setdefault("milestones", {})
    milestones_added = 0
    for idx, item in _iter_section(plan, "milestones", errors):
        mid = _str(item.get("id"))
        title = _str(item.get("title"))
        if not mid or not title or mid in milestones:
            errors.append(f"milestones[{idx}] ('{mid}') requires unique non-empty id and title.")
            continue
        raw_status = item.get("status")
        if raw_status is not None and _str(raw_status) not in VALID_MILESTONE_STATUSES:
            errors.append(f"Milestone '{mid}' has invalid status '{raw_status}'.")
            continue
        active_in = bool(item.get("active", False))
        confirm_before_activate = bool(item.get("confirm_before_activate", False))
        status = _str(raw_status) if raw_status is not None else ("active" if active_in else "planned")
        if confirm_before_activate and (active_in or status == "active"):
            errors.append(
                f"Milestone '{mid}' cannot combine active status with confirm_before_activate."
            )
            continue
        if status == "active":
            active_flag = True
        elif status in CLOSED_MILESTONE_STATUSES or status in DROPPED_MILESTONE_STATUSES:
            active_flag = False
        else:
            active_flag = active_in
        ms_entry: dict[str, Any] = {
            "id": mid,
            "title": title,
            "active": active_flag,
            "status": status,
            "needs_user_check": bool(item.get("user_check", item.get("needs_user_check", False))),
            "intent_confirmed": False,
        }
        if confirm_before_activate:
            ms_entry["confirm_before_activate"] = True
            ms_entry["intent_confirmed"] = False
        milestones[mid] = ms_entry
        milestones_added += 1

    reqs = data.setdefault("requirements", {})
    sources = data.get("sources", {})
    reqs_added = 0
    locked = bool(data.get("request_anchor", {}).get("locked", False))
    for idx, item in _iter_section(plan, "requirements", errors):
        rid = _str(item.get("id"))
        title = _str(item.get("title"))
        kind = _str(item.get("kind")).lower()
        reason = _str(item.get("reason"))
        if not rid or not title or kind not in VALID_REQ_KINDS or rid in reqs:
            errors.append(f"requirements[{idx}] ('{rid}') requires unique id, title, and valid kind.")
            continue
        if locked and not reason:
            errors.append(
                f"Requirement '{rid}' requires non-empty reason because request anchor is locked."
            )
            continue
        source_ids = _parse_str_list(item.get("sources"), f"requirements[{idx}].sources", errors)
        missing_sources = [s for s in source_ids if s not in sources]
        if missing_sources:
            errors.append(
                f"Requirement '{rid}' references unknown source(s): {', '.join(missing_sources)}."
            )
            continue
        reqs[rid] = {
            "id": rid,
            "kind": kind,
            "title": title,
            "status": "active",
            "sources": source_ids,
            "created_at": now,
            "updated_at": now,
        }
        reqs_added += 1
    return milestones_added, reqs_added


def _apply_workers(
    data: dict[str, Any],
    plan: dict[str, Any],
    catalog: dict[str, Any],
    now: str,
    errors: list[str],
) -> int:
    workers = data.setdefault("workers", {})
    archived_workers = set(data.get("archived_workers") or [])
    seen_names: set[str] = set()
    milestones = data.get("milestones", {})
    added = 0
    for idx, item in _iter_section(plan, "workers", errors):
        name = _str(item.get("name"))
        parent = _str(item.get("parent"))
        tier = item.get("tier")
        role = _str(item.get("role"))
        model = _str(item.get("model"))
        workspace = _str(item.get("workspace"))

        if not is_valid_worker_name(name) or name in workers or name in seen_names:
            errors.append(f"workers[{idx}] ('{name}') is invalid or already exists.")
            continue
        if name in archived_workers:
            errors.append(
                f"Worker '{name}' was already used and archived in an earlier milestone. "
                "Choose a fresh worker name."
            )
            continue
        seen_names.add(name)
        if (
            not _is_int(tier)
            or tier not in (1, 2, 3)
            or not role
            or not model
            or workspace not in VALID_WORKSPACES
        ):
            errors.append(
                f"Worker '{name}' requires valid tier (1-3), role, model, and workspace."
            )
            continue
        if tier == 1 and parent != "coordinator":
            errors.append(f"Tier 1 worker '{name}' must have parent 'coordinator'.")
            continue
        if tier != 1:
            parent_worker = workers.get(parent)
            if (
                parent_worker is None
                or parent_worker.get("status") != "active"
                or parent_worker.get("tier") != tier - 1
            ):
                errors.append(
                    f"Tier {tier} worker '{name}' requires active parent '{parent}' at tier {tier - 1}."
                )
                continue
        ms_id = _str(item.get("milestone")) or None
        if ms_id is not None and ms_id not in milestones:
            errors.append(f"Worker '{name}' references unknown milestone '{ms_id}'.")
            continue
        if not bool(item.get("force", False)):
            cd_hit = _check_active_vendor_cooldown(data, model, catalog)
            if cd_hit is not None:
                errors.append(
                    f"Cannot add worker '{name}' with model '{model}': "
                    f"vendor '{cd_hit[0]}' is in active cooldown until {cd_hit[1]}."
                )
                continue

        entry: dict[str, Any] = {
            "name": name,
            "parent": parent,
            "tier": int(tier),
            "role": role,
            "model": model,
            "workspace": workspace,
            "milestone": ms_id,
            "status": "active",
            "spawn_seq": int(data.get("last_milestone_seq", 0)),
            "model_history": [],
            "added_at": now,
            "killed_at": None,
        }
        assigned_tasks: list[str] = []
        seen_assigned: set[str] = set()
        for t_field in ("task", "tasks", "assigned_tasks"):
            if item.get(t_field) is not None:
                for tid_val in _parse_str_list(item.get(t_field), f"workers[{idx}].{t_field}", errors):
                    if tid_val not in seen_assigned:
                        seen_assigned.add(tid_val)
                        assigned_tasks.append(tid_val)
        if assigned_tasks:
            entry["assigned_tasks"] = assigned_tasks

        raw_art = _str(item.get("artifact_dir"))
        art_resolved_str = ""
        if raw_art:
            try:
                art_resolved_str = Path(raw_art).resolve().as_posix()
            except OSError:
                art_resolved_str = raw_art.replace("\\", "/")
            entry["artifact_dir"] = art_resolved_str
        conv_id = _str(item.get("conversation_id"))
        if conv_id:
            entry["conversation_id"] = conv_id

        raw_deny_in = (
            item.get("deny_read")
            if item.get("deny_read") is not None
            else item.get("denied_read_paths")
        )
        raw_deny = _parse_str_list(raw_deny_in, f"workers[{idx}].deny_read", errors)
        if raw_deny:
            repo_dir_str = _str(data.get("repo_dir"))
            resolved_denied: list[str] = []
            for dp in raw_deny:
                try:
                    dp_p = Path(dp)
                    if dp_p.is_absolute():
                        cand_dp = dp_p.resolve().as_posix()
                    elif repo_dir_str:
                        cand_dp = (Path(repo_dir_str) / dp_p).resolve().as_posix()
                    else:
                        cand_dp = dp.replace("\\", "/")
                except OSError:
                    cand_dp = dp.replace("\\", "/")
                if cand_dp not in resolved_denied:
                    resolved_denied.append(cand_dp)
            if resolved_denied:
                entry["denied_read_paths"] = resolved_denied

        is_iso = bool(item.get("isolated_review", False)) or role.lower() == "isolated-reviewer"
        if is_iso:
            allow_read_in = (
                item.get("allow_read")
                if item.get("allow_read") is not None
                else item.get("allowed_read_paths")
            )
            allow_write_in = (
                item.get("allow_write")
                if item.get("allow_write") is not None
                else item.get("allowed_write_paths")
            )
            allow_reads = _parse_str_list(allow_read_in, f"workers[{idx}].allow_read", errors)
            allow_writes = _parse_str_list(allow_write_in, f"workers[{idx}].allow_write", errors)
            extra_reads: list[str] = []
            if art_resolved_str:
                extra_reads.append(
                    (Path(art_resolved_str) / "briefs" / f"{sanitize_filename_part(name)}.md")
                    .resolve()
                    .as_posix()
                )
            resolved_reads = _merge_unique_paths(
                allow_reads, extra_reads, _bundled_isolated_review_guides()
            )
            resolved_writes = _merge_unique_paths(allow_writes)
            entry["isolated_review"] = True
            entry["allowed_read_paths"] = resolved_reads
            entry["allowed_write_paths"] = resolved_writes
            if conv_id:
                data.setdefault("isolated_sessions", {})[conv_id] = {
                    "worker": name,
                    "allowed_read_paths": resolved_reads,
                    "allowed_write_paths": resolved_writes,
                    "updated_at": now,
                }
        workers[name] = entry
        added += 1
    return added


def _apply_tasks(
    data: dict[str, Any],
    plan: dict[str, Any],
    now: str,
    errors: list[str],
) -> tuple[int, list[tuple[str, str | None, bool]]]:
    tasks = data.setdefault("tasks", {})
    milestones = data.get("milestones", {})
    added = 0
    brief_specs: list[tuple[str, str | None, bool]] = []
    for idx, item in _iter_section(plan, "tasks", errors):
        tid = _str(item.get("id"))
        mid = _str(item.get("milestone"))
        title = _str(item.get("title"))
        owner = _str(item.get("owner_worker"))
        if not tid or not mid or not title or not owner or tid in tasks:
            errors.append(
                f"tasks[{idx}] ('{tid}') requires unique id, milestone, title, and owner_worker."
            )
            continue
        ms = milestones.get(mid)
        if ms is None or is_milestone_closed(ms) or is_milestone_dropped(ms):
            errors.append(
                f"Task '{tid}' references missing, closed, or dropped milestone '{mid}'."
            )
            continue

        raw_files = item.get("files")
        if isinstance(raw_files, str):
            raw_list: list[Any] | None = [p.strip() for p in raw_files.split(",") if p.strip()]
        elif isinstance(raw_files, list):
            raw_list = raw_files
        elif raw_files is None:
            raw_list = []
        else:
            raw_list = None
        if raw_list is None:
            errors.append(
                f"Task '{tid}' files must be a list of strings or a comma-separated string."
            )
            continue

        unsafe = [str(f) for f in raw_list if not isinstance(f, str) or not is_safe_repo_relpath(f)]
        if unsafe:
            errors.append(f"Task '{tid}' has unsafe file path(s): {', '.join(unsafe)}.")
            continue

        files = _parse_str_list(raw_list, f"tasks[{idx}].files", errors, normalize_paths=True)
        deps = _parse_str_list(item.get("deps"), f"tasks[{idx}].deps", errors)
        reqs = _parse_str_list(item.get("reqs"), f"tasks[{idx}].reqs", errors)
        srcs = _parse_str_list(item.get("sources"), f"tasks[{idx}].sources", errors)
        review_lenses = _parse_str_list(
            item.get("review_lenses"), f"tasks[{idx}].review_lenses", errors
        )
        required_metrics = _parse_str_list(
            item.get("required_metrics"), f"tasks[{idx}].required_metrics", errors
        )
        link_err = validate_req_and_source_links(data, reqs, srcs)
        if link_err is not None:
            errors.append(f"Task '{tid}': {link_err}")
            continue

        if "wave" in item:
            errors.append(
                f"Task '{tid}': obsolete key 'wave' (use milestone status 'planned' or 'active')."
            )
            continue
        kind = _str(item.get("kind") or "feature").lower()
        if kind not in VALID_TASK_KINDS:
            errors.append(f"Task '{tid}' has invalid kind '{kind}'.")
            continue

        raw_rlock = item.get("resource_lock")
        if raw_rlock is None or raw_rlock == "":
            resource_lock: str | None = None
        elif not isinstance(raw_rlock, str) or not is_valid_resource_lock_name(raw_rlock):
            errors.append(
                f"Task '{tid}' has invalid resource_lock '{raw_rlock}': "
                "must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$."
            )
            continue
        else:
            resource_lock = raw_rlock

        tasks[tid] = {
            "id": tid,
            "milestone": mid,
            "title": title,
            "owner_worker": owner,
            "files": files,
            "deps": deps,
            "reqs": reqs,
            "sources": srcs,
            "review_lenses": review_lenses,
            "required_metrics": required_metrics,
            "resource_lock": resource_lock,
            "kind": kind,
            "competitive_group": _str(item.get("competitive_group")) or None,
            "status": "todo",
            "needs_arch_challenge": False,
            "awaiting_user_decision": False,
            "challenge_reviews": [],
            "require_adversarial": bool(item.get("require_adversarial", False)),
            "require_cold_review": bool(item.get("require_cold_review", False)),
            "commit": None,
            "verifications": [],
            "reviews": [],
            "rejection_rounds": 0,
            "created_at": now,
            "updated_at": now,
        }
        brief_notes = _str(item.get("brief_notes")) or None
        ext_deliv = bool(item.get("external_deliverable", False))
        brief_specs.append((tid, brief_notes, ext_deliv))
        added += 1
    return added, brief_specs


def _apply_metrics_and_issues(
    data: dict[str, Any],
    plan: dict[str, Any],
    now: str,
    errors: list[str],
) -> tuple[int, int]:
    metrics = data.setdefault("metrics", {})
    seen_metrics: set[str] = set()
    metrics_added = 0
    for idx, item in _iter_section(plan, "metrics", errors):
        name = _str(item.get("name"))
        if not name or name in seen_metrics:
            errors.append(f"metrics[{idx}] requires a unique non-empty name.")
            continue
        obsolete_hits = [k for k in ("op", "target", "min_target", "max_target") if k in item]
        if obsolete_hits:
            errors.append(
                f"metrics[{idx}] ('{name}') contains obsolete key(s): {', '.join(obsolete_hits)} "
                "(use canonical 'min' and/or 'max')."
            )
            continue
        min_v = item.get("min")
        max_v = item.get("max")
        unit = _str(item.get("unit"))
        if min_v is None and max_v is None:
            errors.append(f"metrics[{idx}] ('{name}') requires at least one of 'min' or 'max'.")
            continue
        bad_min = min_v is not None and (isinstance(min_v, bool) or not isinstance(min_v, (int, float)))
        bad_max = max_v is not None and (isinstance(max_v, bool) or not isinstance(max_v, (int, float)))
        if bad_min or bad_max:
            errors.append(f"metrics[{idx}] ('{name}') 'min' and 'max' must be numeric.")
            continue
        if min_v is not None and max_v is not None and float(min_v) > float(max_v):
            errors.append(f"metrics[{idx}] ('{name}') 'min' cannot exceed 'max'.")
            continue
        seen_metrics.add(name)
        metrics[name] = {
            "name": name,
            "min": float(min_v) if min_v is not None else None,
            "max": float(max_v) if max_v is not None else None,
            "unit": unit,
            "updated_at": now,
        }
        metrics_added += 1

    issues = data.setdefault("issues", {})
    milestones = data.get("milestones", {})
    issues_added = 0
    for idx, item in _iter_section(plan, "issues", errors):
        iid = _str(item.get("id"))
        title = _str(item.get("title"))
        owner = _str(item.get("owner"))
        kind = _str(item.get("kind")).lower()
        if "severity" in item:
            errors.append(
                f"issues[{idx}] ('{iid}'): use boolean 'blocking' instead of 'severity'."
            )
            continue
        blocking = item.get("blocking", False)
        if not isinstance(blocking, bool):
            errors.append(f"issues[{idx}] ('{iid}'): 'blocking' must be a boolean.")
            continue
        if (
            not iid
            or not title
            or not owner
            or iid in issues
            or kind not in VALID_ISSUE_KINDS
        ):
            errors.append(f"issues[{idx}] ('{iid}') has missing, duplicate, or invalid fields.")
            continue
        ms_id = _str(item.get("milestone")) or None
        if ms_id is not None and ms_id not in milestones:
            errors.append(f"Issue '{iid}' references unknown milestone '{ms_id}'.")
            continue
        srcs = _parse_str_list(item.get("sources"), f"issues[{idx}].sources", errors)
        link_err = validate_req_and_source_links(data, [], srcs)
        if link_err is not None:
            errors.append(f"Issue '{iid}': {link_err}")
            continue
        issues[iid] = {
            "id": iid,
            "kind": kind,
            "blocking": bool(blocking),
            "title": title,
            "owner": owner,
            "milestone": ms_id,
            "scope": _str(item.get("scope")) or None,
            "sources": srcs,
            "status": "open",
            "resolution": None,
            "created_at": now,
            "closed_at": None,
        }
        issues_added += 1
    return metrics_added, issues_added


def _apply_lock_request(
    data: dict[str, Any], cfg: Any, now: str, errors: list[str]
) -> bool:
    if not isinstance(cfg, dict):
        errors.append("'lock_request' must be an object.")
        return False
    goal = _str(cfg.get("goal"))
    reason = _str(cfg.get("reason"))
    raw_req_file = cfg.get("request_file")
    if not goal:
        errors.append("lock_request.goal must be non-empty.")
        return False

    anchor = data.setdefault("request_anchor", default_request_anchor())
    req_file_posix = anchor.get("request_file")
    req_sha = anchor.get("request_sha256")
    if raw_req_file is not None and _str(raw_req_file):
        req_path = Path(_str(raw_req_file))
        if not req_path.is_file():
            errors.append(f"lock_request.request_file not found: {raw_req_file}")
            return False
        req_file_posix = req_path.resolve().as_posix()
        req_sha = compute_file_sha256(req_path)

    if not bool(anchor.get("locked", False)):
        active_must = snapshot_active_must_baseline(data)
        if not active_must:
            errors.append(
                "lock_request requires at least one active 'must' requirement "
                "(register via add-req or the plan 'requirements' section first)."
            )
            return False
        provisional = has_unconfirmed_user_check(data)
        baseline_must = [] if provisional else active_must
        data["request_anchor"] = {
            "locked": True,
            "provisional": provisional,
            "core_goal": goal,
            "request_file": req_file_posix,
            "request_sha256": req_sha,
            "baseline_must": baseline_must,
            "goal_history": [],
            "locked_at": now,
            "updated_at": now,
        }
        append_replan_log(
            data,
            "lock-request",
            "request_anchor",
            f"locked core goal: {goal}",
            reason or "apply-plan lock",
        )
        return True

    existing_goal = _str(anchor.get("core_goal"))
    if bool(anchor.get("provisional", False)):
        if not reason:
            errors.append(
                "lock_request.reason is required when revising a provisional request anchor."
            )
            return False
        if bool(cfg.get("amend_goal", False)) and goal == existing_goal:
            errors.append(
                "lock_request.amend_goal requires a new goal that differs from the current core goal."
            )
            return False
        finalized = not has_unconfirmed_user_check(data)
        active_must = snapshot_active_must_baseline(data) if finalized else []
        if finalized and not active_must:
            errors.append(
                "Cannot finalize request anchor without at least one active 'must' requirement."
            )
            return False
        anchor["core_goal"] = goal
        anchor["request_file"] = req_file_posix
        anchor["request_sha256"] = req_sha
        anchor["updated_at"] = now
        if finalized:
            anchor["provisional"] = False
            anchor["baseline_must"] = active_must
        detail = f"provisional core goal -> {goal}"
        if finalized:
            detail += "; finalized"
        append_replan_log(data, "revise-provisional-goal", "request_anchor", detail, reason)
        if bool(cfg.get("amend_goal", False)):
            clear_awaiting_user_decision_tasks(
                data, "unlocked by lock-request --amend-goal", reason, now
            )
        return True

    if bool(cfg.get("amend_goal", False)):
        if not reason:
            errors.append("lock_request.amend_goal requires a non-empty reason.")
            return False
        if goal == existing_goal:
            errors.append(
                "lock_request.amend_goal requires a new goal that differs from the current core goal."
            )
            return False
        target_raw = _str(raw_req_file) or _str(anchor.get("request_file"))
        if not target_raw:
            errors.append(
                "lock_request.amend_goal requires request_file (either in lock_request or already configured)."
            )
            return False
        req_path = Path(target_raw)
        if not req_path.is_file():
            errors.append(f"lock_request.request_file not found: {target_raw}")
            return False
        req_file_posix = req_path.resolve().as_posix()
        req_sha = compute_file_sha256(req_path)
        hist = anchor.get("goal_history")
        if not isinstance(hist, list):
            hist = []
            anchor["goal_history"] = hist
        hist_entry: dict[str, Any] = {
            "previous_goal": existing_goal,
            "new_goal": goal,
            "reason": reason,
            "timestamp": now,
        }
        raw_useq = cfg.get("user_seq")
        if raw_useq is not None:
            if not _is_int(raw_useq) or int(raw_useq) < 0:
                errors.append("lock_request.user_seq must be a non-negative integer.")
                return False
            hist_entry["user_seq"] = int(raw_useq)
        hist.append(hist_entry)
        anchor["core_goal"] = goal
        anchor["request_file"] = req_file_posix
        anchor["request_sha256"] = req_sha
        anchor["updated_at"] = now
        if bool(cfg.get("refresh_baseline", False)):
            anchor["baseline_must"] = snapshot_active_must_baseline(data)
        append_replan_log(
            data,
            "amend-core-goal",
            "request_anchor",
            f"{existing_goal} -> {goal}",
            reason,
        )
        clear_awaiting_user_decision_tasks(
            data, "unlocked by lock-request --amend-goal", reason, now
        )
        return True

    if goal != existing_goal:
        errors.append(
            "Core one-sentence goal is locked and cannot be changed without amend_goal=true."
        )
        return False
    if not reason or not (raw_req_file is not None and _str(raw_req_file)):
        errors.append(
            "Request anchor is already permanently locked. "
            "Pass request_file and reason to refresh its hash."
        )
        return False
    anchor["request_file"] = req_file_posix
    anchor["request_sha256"] = req_sha
    anchor["updated_at"] = now
    append_replan_log(
        data,
        "refresh-request-hash",
        "request_anchor",
        f"request_sha256 -> {str(req_sha)[:12]}",
        reason,
    )
    return True


def cmd_apply_plan(args: argparse.Namespace, state_path: Path) -> int:
    """Validate and apply a multi-section JSON plan in one atomic transaction."""
    raw_plan = _str(getattr(args, "plan_json", ""))
    if not raw_plan:
        return _err("--plan-json must be non-empty.")
    try:
        if raw_plan.startswith("{"):
            plan = json.loads(raw_plan)
        else:
            plan_path = Path(raw_plan)
            if not plan_path.is_file():
                return _err(f"Plan file not found: {raw_plan}")
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _err(f"Failed to read --plan-json: {exc}")
    if not isinstance(plan, dict):
        return _err("--plan-json must decode to a JSON object.")

    cat_arg = getattr(args, "catalog", None)
    catalog = load_local_catalog_models(Path(cat_arg) if cat_arg else None, strict=bool(cat_arg))

    with file_lock(state_path):
        errors: list[str] = []
        now = utc_now()
        if plan.get("init") is not None:
            data = _build_init_schedule(
                plan["init"],
                state_path,
                bool(plan.get("allow_overwrite", False)),
                errors,
            )
            if data is None:
                return _err("; ".join(errors))
        else:
            data = copy.deepcopy(load_schedule(state_path))

        counts: dict[str, int] = {}
        counts["sources"] = _apply_sources(data, plan, state_path, now, errors)
        ms_cnt, req_cnt = _apply_milestones_and_reqs(data, plan, now, errors)
        counts["milestones"] = ms_cnt
        counts["requirements"] = req_cnt
        counts["workers"] = _apply_workers(data, plan, catalog, now, errors)
        task_cnt, task_brief_specs = _apply_tasks(data, plan, now, errors)
        counts["tasks"] = task_cnt
        all_task_ids = set(data.get("tasks", {}).keys())
        for wname, w_rec in sorted(data.get("workers", {}).items()):
            if not isinstance(w_rec, dict):
                continue
            for atid in w_rec.get("assigned_tasks") or []:
                if atid not in all_task_ids:
                    errors.append(f"Worker '{wname}' references unknown assigned task '{atid}'.")
        met_cnt, iss_cnt = _apply_metrics_and_issues(data, plan, now, errors)
        counts["metrics"] = met_cnt
        counts["issues"] = iss_cnt

        seq_val = plan.get("seq")
        if seq_val is not None:
            current_seq = int(data.get("last_milestone_seq", 0))
            if not _is_int(seq_val) or seq_val < 0 or seq_val < current_seq:
                errors.append(
                    f"seq must be an integer >= current last_milestone_seq ({current_seq})."
                )
            else:
                record_seq_snapshot(data, seq_val)

        if plan.get("lock_request") is not None:
            lock_applied = _apply_lock_request(data, plan["lock_request"], now, errors)
        else:
            lock_applied = False

        val_state_path = None if lock_applied else state_path
        errors.extend(validate_schedule(data, state_path=val_state_path))

        render_out_raw = getattr(args, "render_out", None) or plan.get("render_out")
        rendered_md: str | None = None
        if not errors and render_out_raw and _str(render_out_raw):
            try:
                rendered_md = get_progress_renderer()(data, catalog)
            except ValueError as exc:
                errors.append(str(exc))

        if errors:
            print(
                f"Error: apply-plan aborted with {len(errors)} error(s); no files were modified:",
                file=sys.stderr,
            )
            for err in errors:
                print(f"  - {err}", file=sys.stderr)
            return 1

        summary_parts = [f"{k}={v}" for k, v in counts.items() if v > 0]
        if summary_parts:
            append_replan_log(
                data,
                "apply-plan",
                "schedule",
                "; ".join(summary_parts),
                "batch plan apply",
            )
        if rendered_md is not None and render_out_raw:
            try:
                atomic_write_text(Path(_str(render_out_raw)), rendered_md)
            except OSError as exc:
                print(
                    f"Error: failed to write --render-out '{_str(render_out_raw)}': {exc}",
                    file=sys.stderr,
                )
                return 1
        save_schedule(state_path, data)
        if lock_applied:
            write_anchor_mirror(state_path, data["request_anchor"])
        sync_runtime_guards(state_path, data)

    written_briefs: list[dict[str, Any]] = []
    write_briefs_flag = bool(getattr(args, "write_briefs", False)) or bool(
        plan.get("write_briefs", False)
    )
    if write_briefs_flag and task_brief_specs:
        for tid, brief_notes, ext_deliv in task_brief_specs:
            written_briefs.append(
                write_task_or_worker_brief(
                    data,
                    state_path,
                    task_id=tid,
                    notes=brief_notes,
                    external_deliverable=ext_deliv,
                )
            )

    anchor = data.get("request_anchor", {})
    payload: dict[str, Any] = {
        "applied": True,
        "counts": counts,
        "locked": bool(anchor.get("locked", False)),
        "provisional": bool(anchor.get("provisional", False)),
    }
    if write_briefs_flag:
        payload["written_briefs"] = written_briefs
    print(json.dumps(payload, indent=2))
    return 0


def cmd_close_wave(args: argparse.Namespace, state_path: Path) -> int:
    """Atomically close a milestone and execute GC, model-stats merge, handoff, render, and validate."""
    if args.seq is not None and args.seq < 0:
        return _err("--seq must be non-negative.")

    raw_art = _str(getattr(args, "artifact_dir", None))
    artifact_dir = Path(raw_art) if raw_art else state_path.resolve().parent
    if not artifact_dir.exists() or not artifact_dir.is_dir():
        return _err(f"Artifact directory does not exist or is not a directory: {artifact_dir}")
    if is_unsafe_root_dir(artifact_dir):
        return _err(
            f"Refusing to run close-wave on filesystem or drive root: {artifact_dir.resolve()}"
        )

    cat_arg = _str(getattr(args, "catalog", None))
    catalog_path = Path(cat_arg) if cat_arg else (get_guards_path().parent / "model-catalog.json")
    check_completion = bool(getattr(args, "check_completion", False))
    catalog_models: dict[str, Any] = {}
    if catalog_path.exists() and catalog_path.is_file():
        cat_conflicts = check_catalog_schema(catalog_path)
        if cat_conflicts:
            return _err(
                f"Catalog '{catalog_path}' is not valid schema_version {SCHEMA_VERSION}: "
                f"{cat_conflicts[0]}"
            )
        catalog_models = load_local_catalog_models(catalog_path, strict=True)

    warnings: list[str] = []
    failures: list[str] = []
    stale_seq_warning = False

    with file_lock(state_path):
        data = load_schedule(state_path)
        current_seq = int(data.get("last_milestone_seq", 0))
        if args.seq is not None and args.seq < current_seq:
            return _err(
                f"--seq {args.seq} cannot be less than current last_milestone_seq ({current_seq})."
            )
        milestones = data.get("milestones", {})
        if args.id not in milestones:
            return _err(f"Milestone '{args.id}' not found.")
        if is_milestone_dropped(milestones[args.id]):
            return _err(f"Cannot close milestone '{args.id}' because it is already dropped.")
        if (
            milestones[args.id].get("needs_user_check") is True
            and not milestones[args.id].get("intent_confirmed")
        ):
            return _err(
                f"Cannot close milestone '{args.id}' before user intent is confirmed. "
                f"Run 'confirm-intent --milestone {args.id} --note <text>' first."
            )
        esc_tids = sorted(
            tid for tid, t in data.get("tasks", {}).items()
            if isinstance(t, dict) and t.get("milestone") == args.id
            and not is_task_inactive(t) and t.get("awaiting_user_decision") is True
        )
        if esc_tids:
            return _err(
                f"Cannot close milestone '{args.id}' while task(s) have awaiting_user_decision is True: "
                f"{', '.join(esc_tids)}."
            )

        blockers = [
            f"open blocking issue '{iid}'"
            for iid, item in sorted(data.get("issues", {}).items())
            if item.get("milestone") == args.id
            and item.get("status") == "open"
            and bool(item.get("blocking"))
        ]
        blockers.extend(
            f"incomplete task '{tid}' ({t.get('status')})"
            for tid, t in sorted(data.get("tasks", {}).items())
            if t.get("milestone") == args.id
            and t.get("status") != "done"
            and not is_task_inactive(t)
        )
        blockers.extend(
            f"active worker '{wname}'" for wname in _find_milestone_active_workers(data, args.id)
        )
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
            return _err(
                f"Cannot close milestone '{args.id}': {', '.join(blockers)}. "
                "Resolve them first or pass --force."
            )

        candidate = copy.deepcopy(data)
        candidate["milestones"][args.id]["active"] = False
        candidate["milestones"][args.id]["status"] = "closed"
        candidate["milestones"][args.id]["closed_at"] = utc_now()
        if args.seq is not None:
            record_seq_snapshot(candidate, args.seq)
        elif int(candidate.get("last_milestone_seq", 0)) == 0:
            stale_seq_warning = True

        pre_errors = validate_schedule(
            candidate, check_completion=check_completion, state_path=state_path
        )
        if pre_errors:
            print(
                f"Error: close-wave aborted before mutating disk ({len(pre_errors)} validation error(s)):",
                file=sys.stderr,
            )
            for err in pre_errors:
                print(f"  - {err}", file=sys.stderr)
            return 1

        try:
            get_progress_renderer()(candidate, catalog_models)
        except ValueError as exc:
            return _err(f"close-wave aborted before mutating disk: {exc}")

        data = candidate
        refresh_schedule_cost_snapshots(data, state_path=state_path, artifact_dir=artifact_dir)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)

        gc_ns = argparse.Namespace(
            dry_run=False,
            archive_closed_milestones=True,
            seq=None,
        )
        (
            removed_out,
            archived_out,
            docs_compacted,
            state_compacted_out,
            gc_warnings,
            gc_failures,
        ) = _plan_and_apply_gc(data, artifact_dir, state_path, gc_ns)
        warnings.extend(gc_warnings)
        failures.extend(gc_failures)
        sync_runtime_guards(state_path, data)

        default_ssh = _str(data.get("ssh_host")) or None
        default_repo = _str(data.get("repo_dir")) or None
        vcs_mode = _str(data.get("vcs") or "git").lower()

    if stale_seq_warning:
        warnings.append(
            f"last_milestone_seq is still 0 after closing milestone '{args.id}'; "
            "pass --seq <N> to keep completion history current."
        )

    eff_ssh = _str(getattr(args, "ssh_host", None)) or default_ssh
    eff_repo = _str(getattr(args, "repo_dir", None)) or default_repo
    linked_worktrees: list[str] = []
    if eff_repo and vcs_mode == "git":
        if eff_ssh:
            if shutil.which("ssh") is not None:
                run_git_cmd(eff_repo, ["worktree", "prune"], ssh_host=eff_ssh)
        else:
            repo_path = Path(eff_repo)
            if repo_path.exists() and repo_path.is_dir() and shutil.which("git") is not None:
                run_git_cmd(repo_path, ["worktree", "prune"])
        linked_worktrees = list_linked_worktrees(eff_repo, ssh_host=eff_ssh)
        if linked_worktrees:
            repo_display = (
                eff_repo.replace("\\", "/") if eff_ssh else Path(eff_repo).as_posix()
            )
            warnings.append(
                f"Found {len(linked_worktrees)} leftover linked git worktree(s) in "
                f"{repo_display}: {', '.join(linked_worktrees)}."
            )

    catalog_updated: list[str] = []
    if catalog_path.exists() and catalog_path.is_file():
        stats, _ = compute_model_stats(data, state_path=state_path, artifact_dir=artifact_dir)
        project_key = str(data.get("project") or state_path.stem).strip() or "default"
        schedule_posix = state_path.resolve().as_posix()
        with file_lock(catalog_path):
            cat_conflicts = check_catalog_schema(catalog_path)
            if cat_conflicts:
                failures.append(
                    f"Catalog '{catalog_path}' schema check failed: {cat_conflicts[0]}"
                )
            else:
                catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
                catalog["schema_version"] = SCHEMA_VERSION
                now = utc_now()
                cat_models = catalog["models"]
                for model_id, summary in stats.items():
                    if model_id in cat_models and isinstance(cat_models[model_id], dict):
                        _merge_catalog_model_stats(
                            cat_models[model_id],
                            project_key,
                            summary,
                            now,
                            schedule_path=schedule_posix,
                        )
                        catalog_updated.append(model_id)
                atomic_write_text(
                    catalog_path, json.dumps(catalog, indent=2, sort_keys=False) + "\n"
                )
                catalog_models = cat_models

    handoff_path = artifact_dir / "HANDOFF.md"
    progress_path = artifact_dir / "PROGRESS.md"
    handoff_md = render_handoff_markdown(
        data, state_path, repo_dir=eff_repo, ssh_host=eff_ssh, artifact_dir=artifact_dir
    )
    atomic_write_text(handoff_path, handoff_md)

    progress_md = get_progress_renderer()(data, catalog_models)
    atomic_write_text(progress_path, progress_md)

    post_warnings: list[str] = []
    post_errors = validate_schedule(
        data,
        check_completion=check_completion,
        state_path=state_path,
        warnings=post_warnings,
    )
    warnings.extend(post_warnings)
    failures.extend(post_errors)

    for warn_msg in dict.fromkeys(warnings):
        print(f"WARNING: {warn_msg}", file=sys.stderr)
    for err_msg in failures:
        print(f"Error: {err_msg}", file=sys.stderr)

    summary_payload = {
        "closed": args.id,
        "seq": args.seq,
        "removed": removed_out,
        "archived": archived_out,
        "archived_count": len(archived_out),
        "docs_compacted": docs_compacted,
        "state_compacted": state_compacted_out,
        "linked_worktrees": linked_worktrees,
        "catalog_updated": catalog_updated,
        "handoff_out": handoff_path.resolve().as_posix(),
        "progress_out": progress_path.resolve().as_posix(),
        "warnings": list(dict.fromkeys(warnings)),
        "errors": failures,
    }
    print(json.dumps(summary_payload, indent=2))
    emit_jit_hints(data, context="close-wave", stream=sys.stderr)
    return 1 if failures else 0
