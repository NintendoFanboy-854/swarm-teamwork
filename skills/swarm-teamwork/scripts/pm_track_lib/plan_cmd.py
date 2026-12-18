"""Single atomic declarative JSON transaction 'plan' command."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys
from typing import Any

from .roles import normalize_locale
from .storage import (
    CLOSED_MILESTONE_STATUSES,
    DROPPED_MILESTONE_STATUSES,
    SCHEMA_VERSION,
    VALID_INTEGRITY_MODES,
    VALID_ISSUE_KINDS,
    VALID_MILESTONE_STATUSES,
    VALID_REQ_KINDS,
    VALID_REQ_STATUSES,
    VALID_SOURCE_TIERS,
    VALID_TASK_KINDS,
    VALID_TASK_STATUSES,
    VALID_VCS_MODES,
    append_replan_log,
    atomic_write_text,
    compute_file_sha256,
    default_request_anchor,
    emit_jit_hints,
    err_exit,
    extract_url_host,
    file_lock,
    get_progress_renderer,
    host_matches_blocked,
    is_exact_int,
    is_milestone_closed,
    is_milestone_dropped,
    is_num,
    is_protected_output_path,
    is_safe_repo_relpath,
    is_task_inactive,
    is_valid_resource_lock_name,
    load_schedule,
    parse_blocked_domains,
    parse_cooldown_expiry,
    parse_csv_list,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)
from .telemetry import compute_sunk_cost_for_tasks
from .validation import (
    check_author_reuse_transition,
    compute_dag_ancestors,
    validate_schedule,
)
from .workspace_fs import capture_frozen_baseline, get_task_snapshot_path, save_task_pre_snapshot

_ALLOWED_PLAN_KEYS = frozenset({
    "init",
    "baseline_cmd",
    "wip_limits",
    "sources",
    "metrics",
    "milestones",
    "requirements",
    "lock_request",
    "tasks",
    "issues",
    "vendor_cooldowns",
})
_ALLOWED_INIT_KEYS = frozenset({
    "allow_overwrite",
    "project",
    "depth",
    "wip_author",
    "wip_review",
    "integrity_mode",
    "vcs",
    "locale",
    "frozen_paths",
    "code_roots",
    "denied_paths",
    "blocked_domains",
    "layer_order",
    "repo_dir",
    "ssh_host",
    "baseline_cmd",
})
_ALLOWED_TASK_KEYS = frozenset({
    "op",
    "id",
    "milestone",
    "title",
    "kind",
    "reqs",
    "sources",
    "resource_lock",
    "files",
    "owner",
    "owner_worker",
    "status",
    "deps",
    "competitive_group",
    "review_lenses",
    "required_metrics",
    "require_adversarial",
    "require_cold_review",
    "reason",
    "replaced_by",
    "clear_user_decision",
    "user_seq",
})


def _s(val: Any) -> str:
    return str(val or "").strip()


def _str_list(raw: Any, field: str, errors: list[str], normalize_paths: bool = False) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return parse_csv_list(raw, normalize_paths=normalize_paths)
    if not isinstance(raw, list):
        errors.append(f"{field} must be a list of strings or a comma-separated string.")
        return []
    return parse_csv_list([str(x) for x in raw if isinstance(x, str)], normalize_paths=normalize_paths)


def _has_unconfirmed_user_check(data: dict[str, Any]) -> bool:
    return any(
        isinstance(ms, dict)
        and not is_milestone_dropped(ms)
        and ms.get("needs_user_check") is True
        and not ms.get("intent_confirmed")
        for ms in (data.get("milestones") or {}).values()
    )


def _snapshot_active_must(data: dict[str, Any]) -> list[str]:
    return sorted(
        rid for rid, r in (data.get("requirements") or {}).items()
        if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "must"
    )


def _clear_awaiting_tasks(
    data: dict[str, Any], detail: str, reason: str, now: str, *, req_id: str | None = None
) -> list[str]:
    unlocked: list[str] = []
    for tid, t in sorted((data.get("tasks") or {}).items()):
        if not isinstance(t, dict) or t.get("awaiting_user_decision") is not True:
            continue
        if req_id is not None and req_id not in (t.get("reqs") or []):
            continue
        t["awaiting_user_decision"] = False
        t["updated_at"] = now
        append_replan_log(data, "clear-user-decision", tid, detail, reason)
        unlocked.append(tid)
    return unlocked


def _compute_req_impact(data: dict[str, Any], req_id: str) -> dict[str, list[str]]:
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    active_ids = sorted(tid for tid, t in tasks.items() if isinstance(t, dict) and not is_task_inactive(t))
    deps_map = {tid: [d for d in (tasks[tid].get("deps") or []) if d in tasks] for tid in active_ids}
    ancestors = compute_dag_ancestors(active_ids, deps_map)
    direct = sorted(tid for tid in active_ids if req_id in (tasks[tid].get("reqs") or []))
    direct_set = set(direct)
    downstream = sorted(tid for tid in active_ids if tid not in direct_set and bool(ancestors.get(tid, set()) & direct_set))
    impacted = sorted(direct_set | set(downstream))
    return {
        "direct_tasks": direct,
        "downstream_tasks": downstream,
        "impacted_done_tasks": [t for t in impacted if tasks[t].get("status") == "done"],
        "impacted_in_review_tasks": [t for t in impacted if tasks[t].get("status") == "in_review"],
        "impacted_in_progress_tasks": [t for t in impacted if tasks[t].get("status") == "in_progress"],
    }


def _apply_init(init_cfg: Any, state_path: Path, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(init_cfg, dict):
        errors.append("'init' must be a JSON object.")
        return None
    if (unknown_init := sorted(k for k in init_cfg if k not in _ALLOWED_INIT_KEYS)):
        errors.append(
            f"Unknown key(s) in 'init': {', '.join(unknown_init)}. "
            f"Allowed keys: {', '.join(sorted(_ALLOWED_INIT_KEYS))}."
        )
        return None
    if state_path.exists() and not bool(init_cfg.get("allow_overwrite", False)):
        errors.append(f"State file '{state_path.as_posix()}' already exists; set init.allow_overwrite=true to replace it.")
        return None
    project = _s(init_cfg.get("project"))
    depth = init_cfg.get("depth")
    if not project:
        errors.append("init.project must be non-empty.")
    if not is_exact_int(depth) or depth not in (1, 2, 3):
        errors.append("init.depth must be 1, 2, or 3.")
    wip_a, wip_r = init_cfg.get("wip_author", 3), init_cfg.get("wip_review", 2)
    if not is_exact_int(wip_a) or wip_a < 0 or not is_exact_int(wip_r) or wip_r < 0:
        errors.append("init.wip_author and init.wip_review must be integers >= 0.")
    mode = _s(init_cfg.get("integrity_mode") or "development")
    if mode not in VALID_INTEGRITY_MODES:
        errors.append(f"Invalid init.integrity_mode '{mode}'.")
    vcs = _s(init_cfg.get("vcs") or "git").lower()
    if vcs not in VALID_VCS_MODES:
        errors.append(f"Invalid init.vcs '{vcs}' (expected git, fs, or none).")
    loc = normalize_locale(_s(init_cfg.get("locale") or "en"))

    frozen_raw = _str_list(init_cfg.get("frozen_paths"), "init.frozen_paths", errors)
    for fp in frozen_raw:
        if not is_safe_repo_relpath(fp):
            errors.append(f"Unsafe init.frozen_paths entry '{fp}'.")
    frozen = _str_list(frozen_raw, "init.frozen_paths", errors, normalize_paths=True)

    roots_raw = _str_list(init_cfg.get("code_roots"), "init.code_roots", errors)
    for cr in roots_raw:
        if not is_safe_repo_relpath(cr):
            errors.append(f"Unsafe init.code_roots entry '{cr}'.")
    code_roots = _str_list(roots_raw, "init.code_roots", errors, normalize_paths=True)

    denied = _str_list(init_cfg.get("denied_paths"), "init.denied_paths", errors)
    blocked = parse_blocked_domains(_str_list(init_cfg.get("blocked_domains"), "init.blocked_domains", errors))
    layers = _str_list(init_cfg.get("layer_order"), "init.layer_order", errors)

    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "project": project,
        "depth": depth if is_exact_int(depth) else 1,
        "locale": loc,
        "wip_limits": {"author": wip_a if is_exact_int(wip_a) else 3, "review": wip_r if is_exact_int(wip_r) else 2},
        "integrity_mode": mode,
        "vcs": vcs if vcs in VALID_VCS_MODES else "git",
        "code_roots": code_roots,
        "frozen_paths": frozen,
        "frozen_baseline": {},
        "denied_paths": denied,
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
    if (rd := _s(init_cfg.get("repo_dir"))):
        data["repo_dir"] = rd
    if (sh := _s(init_cfg.get("ssh_host"))):
        data["ssh_host"] = sh
    if (bc := _s(init_cfg.get("baseline_cmd"))):
        data["baseline_cmd"] = bc
    if layers:
        data["code_rules"] = {"layer_order": layers}
    if frozen and data.get("repo_dir"):
        data["frozen_baseline"] = capture_frozen_baseline(
            data["repo_dir"], frozen, artifact_dir=state_path.resolve().parent, denied_paths=denied, ssh_host=data.get("ssh_host")
        )
    return data


def _apply_sources(data: dict[str, Any], items: list[dict[str, Any]], state_path: Path, now: str, errors: list[str]) -> int:
    sources = data.setdefault("sources", {})
    blocked = data.get("blocked_domains") or []
    cnt = 0
    for idx, it in enumerate(items):
        sid, loc, title, tier = _s(it.get("id")), _s(it.get("locator")), _s(it.get("title")), it.get("tier")
        if not sid or not loc or not title or not is_exact_int(tier) or tier not in VALID_SOURCE_TIERS:
            errors.append(f"sources[{idx}] requires id, locator, title, and tier (1-3).")
            continue
        host = extract_url_host(loc)
        if (hit := host_matches_blocked(host, blocked)) is not None:
            errors.append(f"Source '{sid}' host '{host}' matches blocked domain '{hit}'.")
            continue
        vby = _s(it.get("verified_by")) or None
        if vby is not None:
            ref = sources.get(vby)
            cand = Path(vby) if Path(vby).is_absolute() else (state_path.parent / vby)
            if not (isinstance(ref, dict) and ref.get("tier") == 1 and vby != sid) and not (cand.is_file() and cand.stat().st_size > 0):
                errors.append(f"Source '{sid}' has invalid verified_by '{vby}'.")
                continue
        sources[sid] = {"id": sid, "tier": int(tier), "locator": loc, "title": title, "verified": bool(vby) if int(tier) == 3 else True, "verified_by": vby, "updated_at": now}
        cnt += 1
    return cnt


def _apply_metrics(data: dict[str, Any], items: list[dict[str, Any]], now: str, errors: list[str]) -> int:
    metrics = data.setdefault("metrics", {})
    cnt = 0
    for idx, it in enumerate(items):
        name = _s(it.get("name"))
        min_v, max_v = it.get("min"), it.get("max")
        if not name or (min_v is None and max_v is None):
            errors.append(f"metrics[{idx}] requires non-empty name and at least one of min or max.")
            continue
        if (min_v is not None and not is_num(min_v)) or (max_v is not None and not is_num(max_v)):
            errors.append(f"Metric '{name}' min/max must be numeric.")
            continue
        if min_v is not None and max_v is not None and float(min_v) > float(max_v):
            errors.append(f"Metric '{name}' min ({min_v}) cannot exceed max ({max_v}).")
            continue
        metrics[name] = {
            "min": float(min_v) if min_v is not None else None,
            "max": float(max_v) if max_v is not None else None,
            "unit": _s(it.get("unit")),
            "updated_at": now,
        }
        cnt += 1
    return cnt


def _apply_requirements(
    data: dict[str, Any],
    items: list[dict[str, Any]],
    state_path: Path,
    now: str,
    errors: list[str],
    impact_reports: list[dict[str, Any]],
    reopened_snap_tids: list[str],
) -> int:
    reqs = data.setdefault("requirements", {})
    sources = data.get("sources") or {}
    locked = bool((data.get("request_anchor") or {}).get("locked", False))
    cnt = 0
    for idx, it in enumerate(items):
        op = _s(it.get("op") or ("update" if _s(it.get("id")) in reqs else "add")).lower()
        rid = _s(it.get("id"))
        reason = _s(it.get("reason"))
        if not rid:
            errors.append(f"requirements[{idx}] requires non-empty id.")
            continue
        if op == "add":
            title, kind = _s(it.get("title")), _s(it.get("kind")).lower()
            if rid in reqs or not title or kind not in VALID_REQ_KINDS:
                errors.append(f"requirements[{idx}] ('{rid}') requires unique id, title, and valid kind.")
                continue
            if locked and not reason:
                errors.append(f"Requirement '{rid}' requires non-empty reason because request_anchor is locked.")
                continue
            sids = _str_list(it.get("sources"), f"requirements[{idx}].sources", errors)
            if (miss := [s for s in sids if s not in sources]):
                errors.append(f"Requirement '{rid}' references unknown source(s): {', '.join(miss)}.")
                continue
            reqs[rid] = {"id": rid, "kind": kind, "title": title, "status": "active", "sources": sids, "created_at": now, "updated_at": now}
            append_replan_log(data, "add-req", rid, f"kind={kind}; title={title}", reason or "requirement registered")
            cnt += 1
        elif op in ("update", "drop"):
            if rid not in reqs:
                errors.append(f"Requirement '{rid}' not found.")
                continue
            if not reason:
                errors.append(f"Requirement '{rid}' {op} requires non-empty reason.")
                continue
            rec = reqs[rid]
            new_status = "dropped" if op == "drop" else _s(it.get("status") or rec.get("status")).lower()
            new_kind = _s(it.get("kind") or rec.get("kind")).lower()
            if new_status not in VALID_REQ_STATUSES or new_kind not in VALID_REQ_KINDS:
                errors.append(f"Requirement '{rid}' has invalid kind or status.")
                continue
            impact = _compute_req_impact(data, rid)
            impacted_verified = sorted(set(impact["impacted_done_tasks"]) | set(impact["impacted_in_review_tasks"]))
            sunk = compute_sunk_cost_for_tasks(data, impacted_verified, state_path=state_path) if impacted_verified else None
            impact_reports.append({"req_id": rid, **impact, "sunk_cost": sunk})
            if impacted_verified and not bool(it.get("confirm_rework")) and not bool(it.get("keep_done")):
                errors.append(
                    f"Requirement '{rid}' change impacts verified task(s) ({', '.join(impacted_verified)}). "
                    "Pass confirm_rework=true (with reopen_affected=true) or keep_done=true."
                )
                continue
            if it.get("title") is not None:
                rec["title"] = _s(it["title"])
            rec["kind"] = new_kind
            rec["status"] = new_status
            if it.get("sources") is not None:
                sids = _str_list(it.get("sources"), f"requirements[{idx}].sources", errors)
                if (miss := [s for s in sids if s not in sources]):
                    errors.append(f"Requirement '{rid}' references unknown source(s): {', '.join(miss)}.")
                    continue
                rec["sources"] = sids
            rec["updated_at"] = now
            if bool(it.get("reopen_affected")):
                for tid in impacted_verified:
                    t = data["tasks"][tid]
                    t["status"] = "todo"
                    t["reopened_at"] = now
                    t["reopen_count"] = int(t.get("reopen_count", 0)) + 1
                    t["reopened_at_verify_count"] = len(t.get("verifications") or [])
                    t["reopened_at_review_count"] = len(t.get("reviews") or [])
                    if t.get("completed_model"):
                        t["last_completed_model"] = t["completed_model"]
                    t["updated_at"] = now
                    reopened_snap_tids.append(tid)
                    ms = (data.get("milestones") or {}).get(str(t.get("milestone") or ""))
                    if isinstance(ms, dict) and is_milestone_closed(ms):
                        ms["status"] = "active"
                        ms["active"] = True
            _clear_awaiting_tasks(data, f"unlocked by requirement {rid} {op}", reason, now, req_id=rid)
            append_replan_log(data, f"{op}-req", rid, f"kind={new_kind}; status={new_status}", reason)
            cnt += 1
        else:
            errors.append(f"requirements[{idx}] has invalid op '{op}'.")
    return cnt


def _apply_milestones(data: dict[str, Any], items: list[dict[str, Any]], now: str, errors: list[str]) -> int:
    milestones = data.setdefault("milestones", {})
    cnt = 0
    for idx, it in enumerate(items):
        mid = _s(it.get("id"))
        op = _s(it.get("op") or ("update" if mid in milestones else "add")).lower()
        if not mid:
            errors.append(f"milestones[{idx}] requires non-empty id.")
            continue
        if op == "add":
            title = _s(it.get("title"))
            if mid in milestones or not title:
                errors.append(f"milestones[{idx}] ('{mid}') requires unique id and non-empty title.")
                continue
            active_in = bool(it.get("active", False))
            cba = bool(it.get("confirm_before_activate", False))
            status = _s(it.get("status") or ("active" if active_in else "planned")).lower()
            if status not in VALID_MILESTONE_STATUSES:
                errors.append(f"Milestone '{mid}' has invalid status '{status}'.")
                continue
            if cba and (active_in or status == "active"):
                errors.append(f"Milestone '{mid}' cannot be active when confirm_before_activate is true.")
                continue
            ms_rec: dict[str, Any] = {
                "id": mid,
                "title": title,
                "active": status == "active",
                "status": status,
                "needs_user_check": bool(it.get("user_check", it.get("needs_user_check", False))),
                "intent_confirmed": False,
            }
            if cba:
                ms_rec["confirm_before_activate"] = True
            milestones[mid] = ms_rec
            cnt += 1
        elif op in ("update", "activate", "reopen", "drop", "confirm_intent"):
            if mid not in milestones:
                errors.append(f"Milestone '{mid}' not found.")
                continue
            ms = milestones[mid]
            reason = _s(it.get("reason"))
            if op == "update":
                if it.get("title"):
                    ms["title"] = _s(it["title"])
                if "user_check" in it:
                    ms["needs_user_check"] = bool(it["user_check"])
                if "confirm_before_activate" in it:
                    ms["confirm_before_activate"] = bool(it["confirm_before_activate"])
            elif op in ("activate", "reopen"):
                if ms.get("confirm_before_activate") and not ms.get("intent_confirmed") and not bool(it.get("confirmed")):
                    errors.append(f"Milestone '{mid}' requires user confirmation (confirm_intent or confirmed=true) before activation.")
                    continue
                if op == "reopen" and not reason:
                    errors.append(f"Reopening milestone '{mid}' requires non-empty reason.")
                    continue
                if bool(it.get("confirmed")):
                    ms["intent_confirmed"] = True
                ms["status"] = "active"
                ms["active"] = True
                if reason:
                    append_replan_log(data, f"{op}-milestone", mid, "status -> active", reason)
            elif op == "drop":
                if not reason:
                    errors.append(f"Dropping milestone '{mid}' requires non-empty reason.")
                    continue
                ms["status"] = "dropped"
                ms["active"] = False
                append_replan_log(data, "drop-milestone", mid, "status -> dropped", reason)
            elif op == "confirm_intent":
                note = _s(it.get("note") or reason)
                if not note:
                    errors.append(f"confirm_intent on milestone '{mid}' requires non-empty note or reason.")
                    continue
                ms["intent_confirmed"] = True
                ms["intent_confirmed_at"] = now
                ms["intent_note"] = note
                anchor = data.setdefault("request_anchor", default_request_anchor())
                if it.get("goal") and (anchor.get("provisional") or not anchor.get("locked")):
                    anchor["core_goal"] = _s(it["goal"])
                    anchor["updated_at"] = now
                if anchor.get("locked") and anchor.get("provisional") and not _has_unconfirmed_user_check(data):
                    anchor["provisional"] = False
                    anchor["baseline_must"] = _snapshot_active_must(data)
                    anchor["updated_at"] = now
                append_replan_log(data, "confirm-intent", mid, note, reason or note)
            cnt += 1
        else:
            errors.append(f"milestones[{idx}] has invalid op '{op}'.")
    return cnt


def _apply_lock_request(data: dict[str, Any], cfg: Any, now: str, errors: list[str]) -> bool:
    if not isinstance(cfg, dict):
        errors.append("'lock_request' must be a JSON object.")
        return False
    goal = _s(cfg.get("goal"))
    if not goal:
        errors.append("lock_request.goal must be non-empty.")
        return False
    anchor = data.setdefault("request_anchor", default_request_anchor())
    reason = _s(cfg.get("reason"))
    req_file_raw = _s(cfg.get("request_file")) or None
    amend = bool(cfg.get("amend_goal", False))
    refresh_hash = bool(cfg.get("refresh_hash", False))
    refresh_base = bool(cfg.get("refresh_baseline", False))
    user_seq = cfg.get("user_seq")
    if user_seq is not None and (not is_exact_int(user_seq) or user_seq < 0):
        errors.append("lock_request.user_seq must be a non-negative integer.")
        return False

    def _hash_req_file(raw_p: str | None) -> tuple[str | None, str | None]:
        if not raw_p:
            return anchor.get("request_file"), anchor.get("request_sha256")
        p = Path(raw_p)
        if not p.is_file():
            errors.append(f"Request file not found: {raw_p}")
            return None, None
        return p.resolve().as_posix(), compute_file_sha256(p)

    if not anchor.get("locked"):
        active_must = _snapshot_active_must(data)
        if not active_must:
            errors.append("Cannot lock request_anchor without at least one active 'must' requirement.")
            return False
        rf, rsha = _hash_req_file(req_file_raw)
        if errors:
            return False
        prov = _has_unconfirmed_user_check(data)
        data["request_anchor"] = {
            "locked": True,
            "provisional": prov,
            "core_goal": goal,
            "request_file": rf,
            "request_sha256": rsha,
            "baseline_must": [] if prov else active_must,
            "goal_history": [],
            "locked_at": now,
            "updated_at": now,
        }
        append_replan_log(data, "lock-request", "request_anchor", f"locked core goal: {goal}", reason or "initial lock")
        return True

    existing_goal = _s(anchor.get("core_goal"))
    if amend:
        if not reason or goal == existing_goal:
            errors.append("lock_request amend_goal requires a non-empty reason and a new goal differing from current core_goal.")
            return False
        target_rf = req_file_raw or _s(anchor.get("request_file"))
        if target_rf:
            rf, rsha = _hash_req_file(target_rf)
            if errors:
                return False
            anchor["request_file"], anchor["request_sha256"] = rf, rsha
        hist_entry: dict[str, Any] = {"previous_goal": existing_goal, "new_goal": goal, "reason": reason, "timestamp": now}
        if user_seq is not None:
            hist_entry["user_seq"] = int(user_seq)
        anchor.setdefault("goal_history", []).append(hist_entry)
        anchor["core_goal"] = goal
        anchor["updated_at"] = now
        if refresh_base:
            anchor["baseline_must"] = _snapshot_active_must(data)
        _clear_awaiting_tasks(data, "unlocked by lock_request amend_goal", reason, now)
        append_replan_log(data, "amend-core-goal", "request_anchor", f"{existing_goal} -> {goal}", reason)
        return True

    if goal == existing_goal and refresh_hash and reason:
        target_rf = req_file_raw or _s(anchor.get("request_file"))
        if not target_rf:
            errors.append("refresh_hash requires request_file.")
            return False
        rf, rsha = _hash_req_file(target_rf)
        if errors:
            return False
        anchor["request_file"], anchor["request_sha256"], anchor["updated_at"] = rf, rsha, now
        append_replan_log(data, "refresh-request-hash", "request_anchor", f"request_sha256 -> {str(rsha)[:12]}", reason)
        return True

    errors.append("Core goal is already locked. Pass amend_goal=true with reason and user_seq, or refresh_hash=true with reason.")
    return False


def _apply_tasks(
    data: dict[str, Any],
    items: list[dict[str, Any]],
    now: str,
    errors: list[str],
    pre_snap_tids: list[str],
    reopened_snap_tids: list[str],
) -> int:
    tasks = data.setdefault("tasks", {})
    milestones = data.get("milestones") or {}
    reqs = data.get("requirements") or {}
    sources = data.get("sources") or {}
    cnt = 0
    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            errors.append(f"tasks[{idx}] must be a JSON object.")
            continue
        if (unknown_t := sorted(k for k in it if k not in _ALLOWED_TASK_KEYS)):
            errors.append(
                f"tasks[{idx}] has unknown key(s): {', '.join(unknown_t)}. "
                f"Allowed keys: {', '.join(sorted(_ALLOWED_TASK_KEYS))}."
            )
            continue
        tid = _s(it.get("id"))
        op = _s(it.get("op") or ("update" if tid in tasks else "add")).lower()
        if not tid:
            errors.append(f"tasks[{idx}] requires non-empty id.")
            continue
        if op == "add":
            ms, title = _s(it.get("milestone")), _s(it.get("title"))
            kind = _s(it.get("kind") or "feature").lower()
            if tid in tasks or not ms or not title or ms not in milestones or kind not in VALID_TASK_KINDS:
                errors.append(f"tasks[{idx}] ('{tid}') requires unique id, valid milestone, title, and kind.")
                continue
            rids = _str_list(it.get("reqs"), f"tasks[{idx}].reqs", errors)
            for r in rids:
                if r not in reqs or reqs[r].get("kind") == "wont" or reqs[r].get("status") == "dropped":
                    errors.append(f"Task '{tid}' references missing, dropped, or wont requirement '{r}'.")
            sids = _str_list(it.get("sources"), f"tasks[{idx}].sources", errors)
            for s in sids:
                if s not in sources:
                    errors.append(f"Task '{tid}' references unknown source '{s}'.")
            rlock = _s(it.get("resource_lock")) or None
            if rlock is not None and not is_valid_resource_lock_name(rlock):
                errors.append(f"Task '{tid}' has invalid resource_lock '{rlock}'.")
                continue
            files = _str_list(it.get("files"), f"tasks[{idx}].files", errors, normalize_paths=True)
            for f in files:
                if not is_safe_repo_relpath(f):
                    errors.append(f"Task '{tid}' has unsafe file scope '{f}'.")
            owner = _s(it.get("owner") or it.get("owner_worker")) or None
            status = _s(it.get("status") or "todo").lower()
            if status not in VALID_TASK_STATUSES:
                errors.append(f"Task '{tid}' has invalid status '{status}'.")
                continue
            t_rec: dict[str, Any] = {
                "id": tid,
                "milestone": ms,
                "title": title,
                "kind": kind,
                "status": status,
                "owner_worker": owner,
                "files": files,
                "deps": _str_list(it.get("deps"), f"tasks[{idx}].deps", errors),
                "reqs": rids,
                "sources": sids,
                "competitive_group": _s(it.get("competitive_group")) or None,
                "review_lenses": _str_list(it.get("review_lenses"), f"tasks[{idx}].review_lenses", errors),
                "required_metrics": _str_list(it.get("required_metrics"), f"tasks[{idx}].required_metrics", errors),
                "resource_lock": rlock,
                "require_adversarial": bool(it.get("require_adversarial", False)),
                "require_cold_review": bool(it.get("require_cold_review", False)),
                "rejection_rounds": 0,
                "needs_arch_challenge": False,
                "awaiting_user_decision": False,
                "verifications": [],
                "reviews": [],
                "challenge_reviews": [],
                "created_at": now,
                "updated_at": now,
            }
            tasks[tid] = t_rec
            if status == "in_progress":
                if (reuse_err := check_author_reuse_transition(data, t_rec, target_status="in_progress")) is not None:
                    errors.append(reuse_err)
                pre_snap_tids.append(tid)
            cnt += 1
        elif op in ("update", "status", "reopen", "cancel"):
            if tid not in tasks:
                errors.append(f"Task '{tid}' not found.")
                continue
            t = tasks[tid]
            reason = _s(it.get("reason"))
            if op == "cancel":
                if not reason:
                    errors.append(f"Cancelling task '{tid}' requires non-empty reason.")
                    continue
                t["status"] = "replaced" if it.get("replaced_by") else "cancelled"
                if it.get("replaced_by"):
                    t["replaced_by"] = _s(it["replaced_by"])
                t["awaiting_user_decision"] = False
                t["updated_at"] = now
                append_replan_log(data, "cancel-task", tid, f"status -> {t['status']}", reason)
            elif op == "reopen":
                if not reason:
                    errors.append(f"Reopening task '{tid}' requires non-empty reason.")
                    continue
                t["status"] = "todo"
                t["reopened_at"] = now
                t["reopen_count"] = int(t.get("reopen_count", 0)) + 1
                t["reopened_at_verify_count"] = len(t.get("verifications") or [])
                t["reopened_at_review_count"] = len(t.get("reviews") or [])
                if t.get("completed_model"):
                    t["last_completed_model"] = t["completed_model"]
                t["updated_at"] = now
                reopened_snap_tids.append(tid)
                append_replan_log(data, "reopen-task", tid, f"reopen_count={t['reopen_count']}", reason)
            else:
                if it.get("title"):
                    t["title"] = _s(it["title"])
                if "owner" in it or "owner_worker" in it:
                    old_o = _s(t.get("owner_worker"))
                    new_o = _s(it.get("owner") if "owner" in it else it.get("owner_worker")) or None
                    t["owner_worker"] = new_o
                    if old_o != (new_o or ""):
                        append_replan_log(data, "update-task", tid, f"owner_worker: {old_o or 'none'} -> {new_o or 'none'}", reason or "owner updated")
                for lfield, norm_p in (("files", True), ("deps", False), ("reqs", False), ("sources", False), ("review_lenses", False), ("required_metrics", False)):
                    if lfield in it:
                        t[lfield] = _str_list(it[lfield], f"tasks[{idx}].{lfield}", errors, normalize_paths=norm_p)
                for bfield in ("require_adversarial", "require_cold_review"):
                    if bfield in it:
                        t[bfield] = bool(it[bfield])
                if "competitive_group" in it:
                    t["competitive_group"] = _s(it["competitive_group"]) or None
                if "resource_lock" in it:
                    rl = _s(it["resource_lock"]) or None
                    if rl is not None and not is_valid_resource_lock_name(rl):
                        errors.append(f"Task '{tid}' has invalid resource_lock '{rl}'.")
                        continue
                    t["resource_lock"] = rl
                if bool(it.get("clear_user_decision")):
                    u_seq = it.get("user_seq")
                    if not reason or not is_exact_int(u_seq) or u_seq < 0:
                        errors.append(f"Task '{tid}' clear_user_decision requires non-empty reason and non-negative integer user_seq.")
                        continue
                    t["awaiting_user_decision"] = False
                    append_replan_log(data, "clear-user-decision", tid, f"user_seq={u_seq}", reason)
                if it.get("status"):
                    new_st = _s(it["status"]).lower()
                    if new_st not in VALID_TASK_STATUSES or new_st == "done":
                        errors.append(f"Task '{tid}' cannot transition directly to '{new_st}' via plan (use 'pm_track.py gate --complete' for done).")
                        continue
                    if new_st in ("in_progress", "in_review"):
                        if (reuse_err := check_author_reuse_transition(data, t, target_status=new_st)) is not None:
                            errors.append(reuse_err)
                    if new_st == "in_progress" and t.get("status") != "in_progress":
                        pre_snap_tids.append(tid)
                    t["status"] = new_st
                t["updated_at"] = now
            cnt += 1
        else:
            errors.append(f"tasks[{idx}] has invalid op '{op}'.")
    return cnt


def _apply_issues(data: dict[str, Any], items: list[dict[str, Any]], now: str, errors: list[str]) -> int:
    issues = data.setdefault("issues", {})
    cnt = 0
    for idx, it in enumerate(items):
        iid = _s(it.get("id"))
        op = _s(it.get("op") or ("close" if it.get("resolution") else "add")).lower()
        if not iid:
            errors.append(f"issues[{idx}] requires non-empty id.")
            continue
        if op == "add":
            kind, title = _s(it.get("kind") or "issue").lower(), _s(it.get("title"))
            if kind not in VALID_ISSUE_KINDS or not title:
                errors.append(f"issues[{idx}] ('{iid}') requires valid kind and non-empty title.")
                continue
            issues[iid] = {
                "id": iid,
                "kind": kind,
                "title": title,
                "status": "open",
                "blocking": bool(it.get("blocking", False)),
                "milestone": _s(it.get("milestone")) or None,
                "scope": _s(it.get("scope")) or None,
                "owner": _s(it.get("owner")) or None,
                "created_at": now,
                "updated_at": now,
            }
            cnt += 1
        elif op == "close":
            if iid not in issues:
                errors.append(f"Issue '{iid}' not found.")
                continue
            issues[iid]["status"] = "closed"
            issues[iid]["resolution"] = _s(it.get("resolution") or it.get("reason") or "resolved")
            issues[iid]["closed_at"] = now
            issues[iid]["updated_at"] = now
            cnt += 1
        else:
            errors.append(f"issues[{idx}] has invalid op '{op}'.")
    return cnt


def _apply_cooldowns(data: dict[str, Any], items: list[dict[str, Any]], now: str, errors: list[str]) -> int:
    cds = data.setdefault("vendor_cooldowns", {})
    cnt = 0
    for idx, it in enumerate(items):
        vendor = _s(it.get("vendor")).lower()
        if not vendor:
            errors.append(f"vendor_cooldowns[{idx}] requires non-empty vendor.")
            continue
        reason = _s(it.get("reason") or "quota cooldown")
        if bool(it.get("clear", False)):
            cds.pop(vendor, None)
            data.pop("paused_until", None)
            append_replan_log(data, "vendor-cooldown", vendor, "cleared", reason)
        else:
            until_val = _s(it.get("until"))
            if not until_val:
                errors.append(f"vendor_cooldowns[{idx}] ('{vendor}') requires until unless clear=true.")
                continue
            entry: dict[str, Any] = {"until": until_val, "reason": reason, "updated_at": now}
            if (exp := parse_cooldown_expiry(until_val)) is not None:
                entry["expires_at"] = exp
            cds[vendor] = entry
            append_replan_log(data, "vendor-cooldown", vendor, f"cooldown until {until_val}", reason)
        cnt += 1
    return cnt


def cmd_plan(args: argparse.Namespace, state_path: Path) -> int:
    """Apply a declarative JSON transaction to initialize or update schedule.json."""
    raw_arg = _s(getattr(args, "plan_json", None))
    if not raw_arg:
        return err_exit("--json must be non-empty.")
    raw_text = raw_arg
    if "\n" not in raw_arg and len(raw_arg) < 1024 and Path(raw_arg).is_file():
        raw_text = Path(raw_arg).read_text(encoding="utf-8")
    try:
        plan = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return err_exit(f"Invalid JSON in --json: {exc}")
    if not isinstance(plan, dict):
        return err_exit("--json payload must be a JSON object.")
    if (unknown_top := sorted(k for k in plan if k not in _ALLOWED_PLAN_KEYS)):
        return err_exit(
            f"Unknown top-level key(s) in plan JSON: {', '.join(unknown_top)}. "
            f"Allowed keys: {', '.join(sorted(_ALLOWED_PLAN_KEYS))}."
        )

    render_out = _s(getattr(args, "render_out", None)) or None
    if render_out and is_protected_output_path(Path(render_out)) and Path(render_out).name.lower() != "progress.md":
        return err_exit(f"Refusing to write --out to protected file '{Path(render_out).name}'.")
    dry_run = bool(getattr(args, "dry_run", False))

    now = utc_now()
    errors: list[str] = []
    impact_reports: list[dict[str, Any]] = []
    pre_snap_tids: list[str] = []
    reopened_snap_tids: list[str] = []

    with file_lock(state_path):
        if "init" in plan:
            candidate = _apply_init(plan["init"], state_path, errors)
            if candidate is None:
                return err_exit("\n".join(errors))
        else:
            if not state_path.is_file():
                return err_exit(f"State file not found: {state_path}. Include an 'init' section to initialize it.")
            candidate = copy.deepcopy(load_schedule(state_path))

        if "baseline_cmd" in plan:
            raw_bc = plan.get("baseline_cmd")
            if raw_bc is None or _s(raw_bc) == "":
                candidate.pop("baseline_cmd", None)
                append_replan_log(candidate, "update-baseline-cmd", "project", "cleared", "baseline_cmd cleared")
            elif isinstance(raw_bc, str):
                candidate["baseline_cmd"] = _s(raw_bc)
                append_replan_log(candidate, "update-baseline-cmd", "project", candidate["baseline_cmd"], "baseline_cmd updated")
            else:
                errors.append("baseline_cmd must be a string or null.")

        if "wip_limits" in plan:
            raw_wip = plan.get("wip_limits")
            if not isinstance(raw_wip, dict):
                errors.append("wip_limits must be a JSON object with optional integer author and review fields.")
            else:
                cur_wip = candidate.setdefault("wip_limits", {"author": 3, "review": 2})
                new_a = raw_wip.get("author", cur_wip.get("author", 3))
                new_r = raw_wip.get("review", cur_wip.get("review", 2))
                if not is_exact_int(new_a) or new_a < 0 or not is_exact_int(new_r) or new_r < 0:
                    errors.append("wip_limits.author and wip_limits.review must be integers >= 0.")
                else:
                    old_str = f"author={cur_wip.get('author', 3)}, review={cur_wip.get('review', 2)}"
                    cur_wip["author"] = int(new_a)
                    cur_wip["review"] = int(new_r)
                    append_replan_log(
                        candidate,
                        "update-wip-limits",
                        "project",
                        f"{old_str} -> author={new_a}, review={new_r}",
                        _s(raw_wip.get("reason")) or "wip_limits updated",
                    )

        summary = {
            "initialized": "init" in plan,
            "baseline_cmd": candidate.get("baseline_cmd"),
            "wip_limits": candidate.get("wip_limits"),
            "sources": _apply_sources(candidate, plan.get("sources") or [], state_path, now, errors),
            "metrics": _apply_metrics(candidate, plan.get("metrics") or [], now, errors),
            "milestones": _apply_milestones(candidate, plan.get("milestones") or [], now, errors),
            "requirements": _apply_requirements(
                candidate, plan.get("requirements") or [], state_path, now, errors, impact_reports, reopened_snap_tids
            ),
            "lock_request": _apply_lock_request(candidate, plan["lock_request"], now, errors) if "lock_request" in plan else False,
            "tasks": _apply_tasks(candidate, plan.get("tasks") or [], now, errors, pre_snap_tids, reopened_snap_tids),
            "issues": _apply_issues(candidate, plan.get("issues") or [], now, errors),
            "vendor_cooldowns": _apply_cooldowns(candidate, plan.get("vendor_cooldowns") or [], now, errors),
            "requirement_impacts": impact_reports,
            "dry_run": dry_run,
        }

        if not errors:
            val_errs, val_warns = validate_schedule(candidate, state_path=state_path)
            errors.extend(val_errs)
            summary["warnings"] = val_warns

        if errors:
            for e in errors:
                print(f"Error: {e}", file=sys.stderr)
            return 1

        if not dry_run:
            markdown: str | None = None
            if render_out:
                markdown = get_progress_renderer()(candidate)
            save_schedule(state_path, candidate)
            sync_runtime_guards(state_path, candidate)
            for rtid in reopened_snap_tids:
                snap_p = get_task_snapshot_path(state_path, rtid)
                if snap_p.is_file():
                    snap_p.unlink()
            for tid in pre_snap_tids:
                save_task_pre_snapshot(state_path, candidate, tid)
            if render_out and markdown is not None:
                atomic_write_text(Path(render_out), markdown)
                summary["rendered_to"] = Path(render_out).as_posix()

    print(json.dumps(summary, indent=2))
    if not dry_run:
        emit_jit_hints(candidate, context="plan", stream=sys.stderr)
    return 0
