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
    _resolve_existing_file, compute_file_sha256, default_request_anchor, extract_url_host,
    has_unconfirmed_user_check, host_matches_blocked, parse_blocked_domains,
    snapshot_active_must_baseline, validate_req_and_source_links, write_anchor_mirror,
)
from .storage import (
    CLOSED_MILESTONE_STATUSES, DROPPED_MILESTONE_STATUSES, SCHEMA_VERSION, VALID_COMPLEXITIES,
    VALID_INTEGRITY_MODES, VALID_ISSUE_KINDS, VALID_ISSUE_SEVERITIES, VALID_METRIC_OPS,
    VALID_MILESTONE_STATUSES, VALID_REQ_KINDS, VALID_SOURCE_TIERS, VALID_TASK_KINDS,
    VALID_WAVES, VALID_WORKSPACES, append_replan_log, atomic_write_text, file_lock,
    get_progress_renderer, is_milestone_closed, is_milestone_dropped, is_safe_repo_relpath,
    is_valid_worker_name, load_local_catalog_models, load_schedule, normalize_path,
    parse_csv_list, record_seq_snapshot, resolve_model_dimensions, save_schedule,
    sync_runtime_guards, utc_now,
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


def _parse_str_list(raw: Any, field: str, errors: list[str], normalize_paths: bool = False) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return parse_csv_list(raw, normalize_paths=normalize_paths)
    if not isinstance(raw, list):
        errors.append(f"{field} must be a list of strings or a comma-separated string.")
        return []
    out, seen = [], set()
    for idx, item in enumerate(raw):
        if not isinstance(item, str):
            errors.append(f"{field}[{idx}] must be a string.")
        elif (cleaned := normalize_path(item) if normalize_paths else item.strip()) and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def _iter_section(plan: dict[str, Any], key: str, errors: list[str]) -> list[tuple[int, dict[str, Any]]]:
    items = plan.get(key)
    if items is None:
        return []
    if not isinstance(items, list):
        errors.append(f"'{key}' must be a list.")
        return []
    rows = [(i, x) for i, x in enumerate(items) if isinstance(x, dict)]
    errors.extend(f"{key}[{i}] must be an object." for i, x in enumerate(items) if not isinstance(x, dict))
    return rows


def _build_init_schedule(init_cfg: Any, state_path: Path, plan_allow_overwrite: bool, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(init_cfg, dict):
        errors.append("'init' must be a JSON object.")
        return None
    if state_path.exists() and not (bool(init_cfg.get("allow_overwrite", False)) or plan_allow_overwrite):
        errors.append(f"State file '{state_path.as_posix()}' already exists. Set init.allow_overwrite=true to replace it or omit 'init' to extend it.")
        return None
    project, depth = _str(init_cfg.get("project")), init_cfg.get("depth")
    if not project:
        errors.append("init.project must be a non-empty string.")
    if not _is_int(depth) or depth not in (1, 2, 3):
        errors.append("init.depth must be 1, 2, or 3.")
    wip_a, wip_r = init_cfg.get("wip_author", 3), init_cfg.get("wip_review", 2)
    if not _is_int(wip_a) or wip_a < 1 or not _is_int(wip_r) or wip_r < 1:
        errors.append("init.wip_author and init.wip_review must be integers >= 1.")
    mode = _str(init_cfg.get("integrity_mode") or "development")
    if mode not in VALID_INTEGRITY_MODES:
        errors.append(f"init.integrity_mode '{mode}' is invalid.")
    blocked = parse_blocked_domains(",".join(_parse_str_list(init_cfg.get("blocked_domains"), "init.blocked_domains", errors)))
    raw_s, raw_t, raw_l = init_cfg.get("max_source_lines"), init_cfg.get("max_test_lines"), init_cfg.get("layer_order")
    code_rules: dict[str, Any] | None = None
    if raw_s is not None or raw_t is not None or raw_l is not None:
        ms = DEFAULT_MAX_SOURCE_LINES if raw_s is None else raw_s
        mt = DEFAULT_MAX_TEST_LINES if raw_t is None else raw_t
        if not _is_int(ms) or ms < 0 or not _is_int(mt) or mt < 0:
            errors.append("init.max_source_lines and init.max_test_lines must be non-negative integers.")
            ms, mt = DEFAULT_MAX_SOURCE_LINES, DEFAULT_MAX_TEST_LINES
        code_rules = {"max_source_lines": ms, "max_test_lines": mt, "layer_order": _parse_str_list(raw_l, "init.layer_order", errors)}

    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION, "project": project, "profile": _str(init_cfg.get("profile")) or "adaptive",
        "depth": depth if _is_int(depth) else 1,
        "wip_limits": {"author": wip_a if _is_int(wip_a) else 3, "review": wip_r if _is_int(wip_r) else 2},
        "integrity_mode": mode, "last_milestone_seq": 0, "milestones": {}, "tasks": {}, "workers": {}, "issues": {},
        "metrics": {}, "completion_history": [], "replan_log": [], "vendor_cooldowns": {},
        "request_anchor": default_request_anchor(), "requirements": {}, "sources": {}, "blocked_domains": blocked,
    }
    for opt in ("ssh_host", "repo_dir"):
        if val := _str(init_cfg.get(opt)):
            data[opt] = val
    if code_rules is not None:
        data["code_rules"] = code_rules
    return data


def _apply_sources(data: dict[str, Any], plan: dict[str, Any], state_path: Path, now: str, errors: list[str]) -> int:
    sources, blocked_domains, added = data.setdefault("sources", {}), data.get("blocked_domains", []), 0
    for idx, item in _iter_section(plan, "sources", errors):
        sid, loc, title, tier = _str(item.get("id")), _str(item.get("locator")), _str(item.get("title")), item.get("tier")
        if not sid or not loc or not title or not _is_int(tier) or tier not in VALID_SOURCE_TIERS:
            errors.append(f"sources[{idx}] requires non-empty id, locator, title, and tier (1-3).")
            continue
        if sid in sources:
            errors.append(f"Source '{sid}' already exists.")
            continue
        host = extract_url_host(loc)
        if (blocked := host_matches_blocked(host, blocked_domains)) is not None:
            errors.append(f"Source '{sid}' locator host '{host}' matches blocked domain '{blocked}'.")
            continue
        vb = _str(item.get("verified_by")) or None
        if vb is not None:
            ref = sources.get(vb)
            log_f = _resolve_existing_file(vb, state_path.parent)
            if not (isinstance(ref, dict) and ref.get("tier") == 1 and vb != sid) and not (log_f is not None and log_f.stat().st_size > 0):
                errors.append(f"Source '{sid}' has invalid verified_by '{vb}'.")
                continue
        sources[sid] = {
            "id": sid, "tier": int(tier), "locator": loc, "title": title,
            "verified": bool(vb) if int(tier) == 3 else True, "verified_by": vb, "updated_at": now,
        }
        added += 1
    return added


def _apply_milestones_and_reqs(data: dict[str, Any], plan: dict[str, Any], now: str, errors: list[str]) -> tuple[int, int]:
    milestones, m_added = data.setdefault("milestones", {}), 0
    for idx, item in _iter_section(plan, "milestones", errors):
        mid, title = _str(item.get("id")), _str(item.get("title"))
        if not mid or not title or mid in milestones:
            errors.append(f"milestones[{idx}] ('{mid}') requires unique non-empty id and title.")
            continue
        raw_st = item.get("status")
        if raw_st is not None and _str(raw_st) not in VALID_MILESTONE_STATUSES:
            errors.append(f"Milestone '{mid}' has invalid status '{raw_st}'.")
            continue
        active_in = bool(item.get("active", False))
        st = _str(raw_st) if raw_st is not None else ("active" if active_in else "planned")
        active_flag = True if st == "active" else (active_in if st not in CLOSED_MILESTONE_STATUSES and st not in DROPPED_MILESTONE_STATUSES else False)
        milestones[mid] = {
            "id": mid, "title": title, "active": active_flag, "status": st,
            "needs_user_check": bool(item.get("user_check", item.get("needs_user_check", False))), "intent_confirmed": False,
        }
        m_added += 1

    reqs, sources, r_added = data.setdefault("requirements", {}), data.get("sources", {}), 0
    locked = bool(data.get("request_anchor", {}).get("locked", False))
    for idx, item in _iter_section(plan, "requirements", errors):
        rid, title, kind, reason = _str(item.get("id")), _str(item.get("title")), _str(item.get("kind")).lower(), _str(item.get("reason"))
        if not rid or not title or kind not in VALID_REQ_KINDS or rid in reqs:
            errors.append(f"requirements[{idx}] ('{rid}') requires unique id, title, and valid kind.")
            continue
        if locked and not reason:
            errors.append(f"Requirement '{rid}' requires non-empty reason because request anchor is locked.")
            continue
        sids = _parse_str_list(item.get("sources"), f"requirements[{idx}].sources", errors)
        if bad := [s for s in sids if s not in sources]:
            errors.append(f"Requirement '{rid}' references unknown source(s): {', '.join(bad)}.")
            continue
        reqs[rid] = {"id": rid, "kind": kind, "title": title, "status": "active", "sources": sids, "created_at": now, "updated_at": now}
        r_added += 1
    return m_added, r_added


def _apply_workers(data: dict[str, Any], plan: dict[str, Any], catalog: dict[str, Any], now: str, errors: list[str]) -> int:
    workers, milestones, added = data.setdefault("workers", {}), data.get("milestones", {}), 0
    for idx, item in _iter_section(plan, "workers", errors):
        name, parent, tier = _str(item.get("name")), _str(item.get("parent")), item.get("tier")
        role, model, ws = _str(item.get("role")), _str(item.get("model")), _str(item.get("workspace"))
        if not is_valid_worker_name(name) or name in workers:
            errors.append(f"workers[{idx}] ('{name}') is invalid or already exists.")
            continue
        if not _is_int(tier) or tier not in (1, 2, 3) or not role or not model or ws not in VALID_WORKSPACES:
            errors.append(f"Worker '{name}' requires valid tier (1-3), role, model, and workspace.")
            continue
        if tier == 1 and parent != "coordinator":
            errors.append(f"Tier 1 worker '{name}' must have parent 'coordinator'.")
            continue
        if tier != 1:
            p = workers.get(parent)
            if p is None or p.get("status") != "active" or p.get("tier") != tier - 1:
                errors.append(f"Tier {tier} worker '{name}' requires active parent '{parent}' at tier {tier - 1}.")
                continue
        ms_id = _str(item.get("milestone")) or None
        if ms_id is not None and ms_id not in milestones:
            errors.append(f"Worker '{name}' references unknown milestone '{ms_id}'.")
            continue
        if not bool(item.get("force", False)) and (cd := _check_active_vendor_cooldown(data, model, catalog)):
            errors.append(f"Cannot add worker '{name}' with model '{model}': vendor '{cd[0]}' is in active cooldown until {cd[1]}.")
            continue
        raw_rt = _str(item.get("recall_tier")).lower()
        if raw_rt and raw_rt not in ("deep", "standard", "shallow"):
            errors.append(f"Worker '{name}' has invalid recall_tier '{raw_rt}'.")
            continue
        entry: dict[str, Any] = {
            "name": name, "parent": parent, "tier": int(tier), "role": role, "model": model,
            "workspace": ws, "milestone": ms_id, "status": "active",
            "spawn_seq": int(data.get("last_milestone_seq", 0)),
            "recall_tier": raw_rt or resolve_model_dimensions(model, catalog)["long_context_recall"],
            "model_history": [], "added_at": now, "killed_at": None,
        }
        if raw_art := _str(item.get("artifact_dir")):
            try:
                entry["artifact_dir"] = Path(raw_art).resolve().as_posix()
            except OSError:
                entry["artifact_dir"] = raw_art.replace("\\", "/")
        if cid := _str(item.get("conversation_id")):
            entry["conversation_id"] = cid
        workers[name] = entry
        added += 1
    return added


def _apply_tasks(data: dict[str, Any], plan: dict[str, Any], now: str, errors: list[str]) -> int:
    tasks, milestones, added = data.setdefault("tasks", {}), data.get("milestones", {}), 0
    for idx, item in _iter_section(plan, "tasks", errors):
        tid, mid, title, owner = _str(item.get("id")), _str(item.get("milestone")), _str(item.get("title")), _str(item.get("owner_worker"))
        if not tid or not mid or not title or not owner or tid in tasks:
            errors.append(f"tasks[{idx}] ('{tid}') requires unique id, milestone, title, and owner_worker.")
            continue
        ms = milestones.get(mid)
        if ms is None or is_milestone_closed(ms) or is_milestone_dropped(ms):
            errors.append(f"Task '{tid}' references missing, closed, or dropped milestone '{mid}'.")
            continue
        rf = item.get("files")
        rlist = [p.strip() for p in rf.split(",") if p.strip()] if isinstance(rf, str) else (rf if isinstance(rf, list) else ([] if rf is None else None))
        if rlist is None:
            errors.append(f"Task '{tid}' files must be a list of strings or a comma-separated string.")
            continue
        if unsafe := [str(f) for f in rlist if not isinstance(f, str) or not is_safe_repo_relpath(f)]:
            errors.append(f"Task '{tid}' has unsafe file path(s): {', '.join(unsafe)}.")
            continue
        files = _parse_str_list(rlist, f"tasks[{idx}].files", errors, normalize_paths=True)
        deps = _parse_str_list(item.get("deps"), f"tasks[{idx}].deps", errors)
        reqs = _parse_str_list(item.get("reqs"), f"tasks[{idx}].reqs", errors)
        srcs = _parse_str_list(item.get("sources"), f"tasks[{idx}].sources", errors)
        if (link_err := validate_req_and_source_links(data, reqs, srcs)) is not None:
            errors.append(f"Task '{tid}': {link_err}")
            continue
        comp, kind, wave = _str(item.get("complexity") or "coupled").lower(), _str(item.get("kind") or "feature").lower(), _str(item.get("wave") or "active").lower()
        if comp not in VALID_COMPLEXITIES or kind not in VALID_TASK_KINDS or wave not in VALID_WAVES:
            errors.append(f"Task '{tid}' has invalid complexity, kind, or wave.")
            continue
        tasks[tid] = {
            "id": tid, "milestone": mid, "title": title, "owner_worker": owner, "files": files,
            "deps": deps, "reqs": reqs, "sources": srcs, "complexity": comp, "kind": kind,
            "competitive_group": _str(item.get("competitive_group")) or None, "wave": wave,
            "status": "todo", "commit": None, "verifications": [], "reviews": [],
            "rejection_rounds": 0, "created_at": now, "updated_at": now,
        }
        added += 1
    return added


def _apply_metrics_and_issues(data: dict[str, Any], plan: dict[str, Any], now: str, errors: list[str]) -> tuple[int, int]:
    metrics, seen_m, m_added = data.setdefault("metrics", {}), set(), 0
    for idx, item in _iter_section(plan, "metrics", errors):
        name, op, target = _str(item.get("name")), _str(item.get("op")).lower(), item.get("target")
        if not name or op not in VALID_METRIC_OPS or isinstance(target, bool) or not isinstance(target, (int, float)) or name in seen_m:
            errors.append(f"metrics[{idx}] requires unique name, valid op, and numeric target.")
            continue
        seen_m.add(name)
        metrics[name] = {"name": name, "op": op, "target": float(target), "unit": _str(item.get("unit")), "updated_at": now}
        m_added += 1

    issues, milestones, i_added = data.setdefault("issues", {}), data.get("milestones", {}), 0
    for idx, item in _iter_section(plan, "issues", errors):
        iid, title, owner = _str(item.get("id")), _str(item.get("title")), _str(item.get("owner"))
        kind, sev = _str(item.get("kind")).lower(), _str(item.get("severity")).lower()
        if not iid or not title or not owner or iid in issues or kind not in VALID_ISSUE_KINDS or sev not in VALID_ISSUE_SEVERITIES:
            errors.append(f"issues[{idx}] ('{iid}') has missing, duplicate, or invalid fields.")
            continue
        ms_id = _str(item.get("milestone")) or None
        if ms_id is not None and ms_id not in milestones:
            errors.append(f"Issue '{iid}' references unknown milestone '{ms_id}'.")
            continue
        srcs = _parse_str_list(item.get("sources"), f"issues[{idx}].sources", errors)
        if (link_err := validate_req_and_source_links(data, [], srcs)) is not None:
            errors.append(f"Issue '{iid}': {link_err}")
            continue
        issues[iid] = {
            "id": iid, "kind": kind, "severity": sev, "title": title, "owner": owner,
            "milestone": ms_id, "scope": _str(item.get("scope")) or None, "sources": srcs,
            "status": "open", "resolution": None, "created_at": now, "closed_at": None,
        }
        i_added += 1
    return m_added, i_added


def _apply_lock_request(data: dict[str, Any], cfg: Any, now: str, errors: list[str]) -> bool:
    if not isinstance(cfg, dict):
        errors.append("'lock_request' must be an object.")
        return False
    goal, reason, raw_rf = _str(cfg.get("goal")), _str(cfg.get("reason")), cfg.get("request_file")
    if not goal:
        errors.append("lock_request.goal must be non-empty.")
        return False
    anchor = data.setdefault("request_anchor", default_request_anchor())
    rf_posix, req_sha = anchor.get("request_file"), anchor.get("request_sha256")
    if raw_rf is not None and _str(raw_rf):
        rp = Path(_str(raw_rf))
        if not rp.is_file():
            errors.append(f"lock_request.request_file not found: {raw_rf}")
            return False
        rf_posix, req_sha = rp.resolve().as_posix(), compute_file_sha256(rp)

    if not bool(anchor.get("locked", False)):
        prov = has_unconfirmed_user_check(data)
        data["request_anchor"] = {
            "locked": True, "provisional": prov, "core_goal": goal,
            "request_file": rf_posix, "request_sha256": req_sha,
            "baseline_must": {} if prov else snapshot_active_must_baseline(data),
            "cumulative_rework_load": 0, "peak_done_load": 0, "locked_at": now, "updated_at": now,
        }
        append_replan_log(data, "lock-request", "request_anchor", f"locked core goal: {goal}", reason or "apply-plan lock")
        return True

    if bool(anchor.get("provisional", False)):
        if not reason:
            errors.append("lock_request.reason is required when revising a provisional request anchor.")
            return False
        anchor["core_goal"], anchor["request_file"], anchor["request_sha256"], anchor["updated_at"] = goal, rf_posix, req_sha, now
        fin = not has_unconfirmed_user_check(data)
        if fin:
            anchor["provisional"], anchor["baseline_must"] = False, snapshot_active_must_baseline(data)
        append_replan_log(data, "revise-provisional-goal", "request_anchor", f"provisional core goal -> {goal}" + ("; finalized" if fin else ""), reason)
        return True

    if goal != _str(anchor.get("core_goal")):
        errors.append(
            "Core one-sentence goal is locked and cannot be changed in this project. "
            "Close this project and start a new project directory if the core goal itself changed."
        )
        return False
    if not reason or not (raw_rf is not None and _str(raw_rf)):
        errors.append("Request anchor is already permanently locked. Pass request_file and reason to refresh its hash.")
        return False
    anchor["request_file"], anchor["request_sha256"], anchor["updated_at"] = rf_posix, req_sha, now
    append_replan_log(data, "refresh-request-hash", "request_anchor", f"request_sha256 -> {str(req_sha)[:12]}", reason)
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
            p_path = Path(raw_plan)
            if not p_path.is_file():
                return _err(f"Plan file not found: {raw_plan}")
            plan = json.loads(p_path.read_text(encoding="utf-8"))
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
            data = _build_init_schedule(plan["init"], state_path, bool(plan.get("allow_overwrite", False)), errors)
            if data is None:
                return _err("; ".join(errors))
        else:
            data = copy.deepcopy(load_schedule(state_path))

        counts: dict[str, int] = {"sources": _apply_sources(data, plan, state_path, now, errors)}
        counts["milestones"], counts["requirements"] = _apply_milestones_and_reqs(data, plan, now, errors)
        counts["workers"] = _apply_workers(data, plan, catalog, now, errors)
        counts["tasks"] = _apply_tasks(data, plan, now, errors)
        counts["metrics"], counts["issues"] = _apply_metrics_and_issues(data, plan, now, errors)

        if (sv := plan.get("seq")) is not None:
            cs = int(data.get("last_milestone_seq", 0))
            if not _is_int(sv) or sv < 0 or sv < cs:
                errors.append(f"seq must be an integer >= current last_milestone_seq ({cs}).")
            else:
                record_seq_snapshot(data, sv)

        lock_applied = _apply_lock_request(data, plan["lock_request"], now, errors) if plan.get("lock_request") is not None else False
        errors.extend(validate_schedule(data, state_path=None if lock_applied else state_path))

        render_out_raw = getattr(args, "render_out", None) or plan.get("render_out")
        rendered_md: str | None = None
        if not errors and render_out_raw and _str(render_out_raw):
            try:
                rendered_md = get_progress_renderer()(data, catalog)
            except ValueError as exc:
                errors.append(str(exc))

        if errors:
            print(f"Error: apply-plan aborted with {len(errors)} error(s); no files were modified:", file=sys.stderr)
            for err in errors:
                print(f"  - {err}", file=sys.stderr)
            return 1

        if summary := [f"{k}={v}" for k, v in counts.items() if v > 0]:
            append_replan_log(data, "apply-plan", "schedule", "; ".join(summary), "batch plan apply")
        save_schedule(state_path, data)
        if lock_applied:
            write_anchor_mirror(state_path, data["request_anchor"])
        sync_runtime_guards(state_path, data)
        if rendered_md is not None and render_out_raw:
            atomic_write_text(Path(_str(render_out_raw)), rendered_md)

    anchor = data.get("request_anchor", {})
    print(json.dumps({"applied": True, "counts": counts, "locked": bool(anchor.get("locked", False)), "provisional": bool(anchor.get("provisional", False))}, indent=2))
    return 0
