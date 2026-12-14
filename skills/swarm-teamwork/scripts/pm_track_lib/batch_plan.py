"""Single-transaction batch plan application (apply-plan) for pm_track."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys
from typing import Any

from .code_checks import DEFAULT_MAX_SOURCE_LINES, DEFAULT_MAX_TEST_LINES
from .requirements import (
    _resolve_existing_file,
    default_request_anchor,
    has_unconfirmed_user_check,
    parse_blocked_domains,
    snapshot_active_must_baseline,
    validate_req_and_source_links,
    write_anchor_mirror,
)
from .storage import (
    CLOSED_MILESTONE_STATUSES,
    DROPPED_MILESTONE_STATUSES,
    SCHEMA_VERSION,
    VALID_INTEGRITY_MODES,
    VALID_ISSUE_KINDS,
    VALID_METRIC_OPS,
    VALID_MILESTONE_STATUSES,
    VALID_REQ_KINDS,
    VALID_SOURCE_TIERS,
    VALID_TASK_KINDS,
    VALID_WORKSPACES,
    append_replan_log,
    atomic_write_text,
    compute_file_sha256,
    extract_url_host,
    file_lock,
    get_progress_renderer,
    host_matches_blocked,
    is_milestone_closed,
    is_milestone_dropped,
    is_safe_repo_relpath,
    is_valid_worker_name,
    load_local_catalog_models,
    load_schedule,
    normalize_path,
    parse_csv_list,
    record_seq_snapshot,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)
from .validation import validate_schedule
from .worker_commands import _check_active_vendor_cooldown


def _err(msg: str) -> int:
    print(f"Error: {msg}", file=sys.stderr)
    return 1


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

    raw_domains = _parse_str_list(init_cfg.get("blocked_domains"), "init.blocked_domains", errors)
    blocked = parse_blocked_domains(",".join(raw_domains))

    raw_src_limit = init_cfg.get("max_source_lines")
    raw_tst_limit = init_cfg.get("max_test_lines")
    raw_layers = init_cfg.get("layer_order")
    code_rules: dict[str, Any] | None = None
    if raw_src_limit is not None or raw_tst_limit is not None or raw_layers is not None:
        max_src = DEFAULT_MAX_SOURCE_LINES if raw_src_limit is None else raw_src_limit
        max_tst = DEFAULT_MAX_TEST_LINES if raw_tst_limit is None else raw_tst_limit
        if not _is_int(max_src) or max_src < 0 or not _is_int(max_tst) or max_tst < 0:
            errors.append(
                "init.max_source_lines and init.max_test_lines must be non-negative integers."
            )
            max_src = DEFAULT_MAX_SOURCE_LINES
            max_tst = DEFAULT_MAX_TEST_LINES
        code_rules = {
            "max_source_lines": max_src,
            "max_test_lines": max_tst,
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
        "last_milestone_seq": 0,
        "milestones": {},
        "tasks": {},
        "workers": {},
        "issues": {},
        "metrics": {},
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
        status = _str(raw_status) if raw_status is not None else ("active" if active_in else "planned")
        if status == "active":
            active_flag = True
        elif status in CLOSED_MILESTONE_STATUSES or status in DROPPED_MILESTONE_STATUSES:
            active_flag = False
        else:
            active_flag = active_in
        milestones[mid] = {
            "id": mid,
            "title": title,
            "active": active_flag,
            "status": status,
            "needs_user_check": bool(item.get("user_check", item.get("needs_user_check", False))),
            "intent_confirmed": False,
        }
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
    milestones = data.get("milestones", {})
    added = 0
    for idx, item in _iter_section(plan, "workers", errors):
        name = _str(item.get("name"))
        parent = _str(item.get("parent"))
        tier = item.get("tier")
        role = _str(item.get("role"))
        model = _str(item.get("model"))
        workspace = _str(item.get("workspace"))

        if not is_valid_worker_name(name) or name in workers:
            errors.append(f"workers[{idx}] ('{name}') is invalid or already exists.")
            continue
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
        raw_art = _str(item.get("artifact_dir"))
        if raw_art:
            try:
                entry["artifact_dir"] = Path(raw_art).resolve().as_posix()
            except OSError:
                entry["artifact_dir"] = raw_art.replace("\\", "/")
        conv_id = _str(item.get("conversation_id"))
        if conv_id:
            entry["conversation_id"] = conv_id
        workers[name] = entry
        added += 1
    return added


def _apply_tasks(
    data: dict[str, Any],
    plan: dict[str, Any],
    now: str,
    errors: list[str],
) -> int:
    tasks = data.setdefault("tasks", {})
    milestones = data.get("milestones", {})
    added = 0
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

        tasks[tid] = {
            "id": tid,
            "milestone": mid,
            "title": title,
            "owner_worker": owner,
            "files": files,
            "deps": deps,
            "reqs": reqs,
            "sources": srcs,
            "kind": kind,
            "competitive_group": _str(item.get("competitive_group")) or None,
            "status": "todo",
            "needs_arch_challenge": False,
            "challenge_reviews": [],
            "require_adversarial": bool(item.get("require_adversarial", False)),
            "commit": None,
            "verifications": [],
            "reviews": [],
            "rejection_rounds": 0,
            "created_at": now,
            "updated_at": now,
        }
        added += 1
    return added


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
        op = _str(item.get("op")).lower()
        target = item.get("target")
        invalid_target = isinstance(target, bool) or not isinstance(target, (int, float))
        if not name or op not in VALID_METRIC_OPS or invalid_target or name in seen_metrics:
            errors.append(f"metrics[{idx}] requires unique name, valid op, and numeric target.")
            continue
        seen_metrics.add(name)
        metrics[name] = {
            "name": name,
            "op": op,
            "target": float(target),
            "unit": _str(item.get("unit")),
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
        provisional = has_unconfirmed_user_check(data)
        data["request_anchor"] = {
            "locked": True,
            "provisional": provisional,
            "core_goal": goal,
            "request_file": req_file_posix,
            "request_sha256": req_sha,
            "baseline_must": {} if provisional else snapshot_active_must_baseline(data),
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

    if bool(anchor.get("provisional", False)):
        if not reason:
            errors.append(
                "lock_request.reason is required when revising a provisional request anchor."
            )
            return False
        anchor["core_goal"] = goal
        anchor["request_file"] = req_file_posix
        anchor["request_sha256"] = req_sha
        anchor["updated_at"] = now
        finalized = not has_unconfirmed_user_check(data)
        if finalized:
            anchor["provisional"] = False
            anchor["baseline_must"] = snapshot_active_must_baseline(data)
        detail = f"provisional core goal -> {goal}"
        if finalized:
            detail += "; finalized"
        append_replan_log(data, "revise-provisional-goal", "request_anchor", detail, reason)
        return True

    if goal != _str(anchor.get("core_goal")):
        errors.append(
            "Core one-sentence goal is locked and cannot be changed in this project. "
            "Close this project and start a new project directory if the core goal itself changed."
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
        counts["tasks"] = _apply_tasks(data, plan, now, errors)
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
        save_schedule(state_path, data)
        if lock_applied:
            write_anchor_mirror(state_path, data["request_anchor"])
        sync_runtime_guards(state_path, data)
        if rendered_md is not None and render_out_raw:
            atomic_write_text(Path(_str(render_out_raw)), rendered_md)

    anchor = data.get("request_anchor", {})
    print(
        json.dumps(
            {
                "applied": True,
                "counts": counts,
                "locked": bool(anchor.get("locked", False)),
                "provisional": bool(anchor.get("provisional", False)),
            },
            indent=2,
        )
    )
    return 0
