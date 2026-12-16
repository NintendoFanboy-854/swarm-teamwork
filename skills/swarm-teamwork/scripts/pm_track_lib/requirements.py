"""Request anchor, causal requirement impact analysis, intent checks, and external sources."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .cost_telemetry import _load_archived_records, compute_sunk_cost_for_tasks
from .storage import (
    SCHEMA_VERSION,
    VALID_REQ_KINDS,
    VALID_REQ_STATUSES,
    VALID_SOURCE_TIERS,
    append_replan_log,
    atomic_write_text,
    compute_file_sha256,
    err_exit as _err,
    extract_url_host,
    file_lock,
    get_anchor_mirror_path,
    host_matches_blocked,
    is_milestone_closed,
    is_milestone_dropped,
    is_task_inactive,
    load_schedule,
    parse_csv_list,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)

def parse_blocked_domains(raw: str | None) -> list[str]:
    """Parse a comma-separated domain list into deduplicated lowercase domain names."""
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in str(raw).split(","):
        dom = part.strip().lower().lstrip(".").rstrip(".")
        if dom and dom not in seen:
            seen.add(dom)
            out.append(dom)
    return out


def find_unconfirmed_user_check_milestones(
    data: dict[str, Any], exclude_mid: str | None = None
) -> list[str]:
    """Return sorted open milestone IDs with needs_user_check=True and intent_confirmed=False."""
    milestones = data.get("milestones", {})
    if not isinstance(milestones, dict):
        return []
    return sorted(
        mid
        for mid, ms in milestones.items()
        if mid != exclude_mid
        and isinstance(ms, dict)
        and not is_milestone_closed(ms)
        and not is_milestone_dropped(ms)
        and ms.get("needs_user_check") is True
        and not ms.get("intent_confirmed")
    )


def has_unconfirmed_user_check(data: dict[str, Any]) -> bool:
    """Return True if any non-dropped milestone has needs_user_check=True and intent_confirmed=False."""
    milestones = data.get("milestones", {})
    if not isinstance(milestones, dict):
        return False
    return any(
        isinstance(ms, dict)
        and not is_milestone_dropped(ms)
        and ms.get("needs_user_check") is True
        and not ms.get("intent_confirmed")
        for ms in milestones.values()
    )


def snapshot_active_must_baseline(data: dict[str, Any]) -> list[str]:
    """Return sorted list of active 'must' requirement IDs."""
    reqs = data.get("requirements", {})
    if not isinstance(reqs, dict):
        return []
    return sorted(
        rid
        for rid, r in reqs.items()
        if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "must"
    )


def default_request_anchor() -> dict[str, Any]:
    """Return a default unlocked request_anchor dictionary."""
    return {
        "locked": False,
        "provisional": False,
        "core_goal": "",
        "request_file": None,
        "request_sha256": None,
        "baseline_must": [],
        "goal_history": [],
        "locked_at": None,
        "updated_at": None,
    }


def write_anchor_mirror(state_path: Path, anchor: dict[str, Any]) -> Path:
    """Atomically write the locked request anchor mirror under <guards_dir>/anchors/."""
    mirror_path = get_anchor_mirror_path(state_path)
    raw_bm = anchor.get("baseline_must")
    baseline_must = (
        sorted(str(x).strip() for x in raw_bm if isinstance(x, str) and str(x).strip())
        if isinstance(raw_bm, list)
        else []
    )
    raw_gh = anchor.get("goal_history")
    goal_history = list(raw_gh) if isinstance(raw_gh, list) else []
    payload = {
        "schema_version": SCHEMA_VERSION,
        "schedule_path": state_path.resolve().as_posix(),
        "provisional": bool(anchor.get("provisional", False)),
        "core_goal": str(anchor.get("core_goal") or "").strip(),
        "request_file": anchor.get("request_file"),
        "request_sha256": anchor.get("request_sha256"),
        "baseline_must": baseline_must,
        "goal_history": goal_history,
        "updated_at": anchor.get("updated_at") or utc_now(),
    }
    atomic_write_text(mirror_path, json.dumps(payload, indent=2) + "\n")
    return mirror_path


def _resolve_existing_file(raw_path: str, base_dir: Path | None = None) -> Path | None:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return None
    cand = Path(cleaned)
    if cand.is_file():
        return cand
    if base_dir is not None and not cand.is_absolute():
        rel_cand = base_dir / cand
        if rel_cand.is_file():
            return rel_cand
    return None


def clear_awaiting_user_decision_tasks(
    data: dict[str, Any], detail: str, reason: str, now: str, *, req_id: str | None = None
) -> list[str]:
    """Clear awaiting_user_decision on matching tasks and log clear-user-decision entries."""
    tasks = data.get("tasks", {})
    if not isinstance(tasks, dict):
        return []
    unlocked: list[str] = []
    for tid in sorted(tasks):
        t_obj = tasks[tid]
        if not isinstance(t_obj, dict) or t_obj.get("awaiting_user_decision") is not True:
            continue
        if req_id is not None:
            t_reqs = t_obj.get("reqs")
            if not (isinstance(t_reqs, list) and req_id in t_reqs):
                continue
        t_obj["awaiting_user_decision"] = False
        t_obj["updated_at"] = now
        append_replan_log(data, "clear-user-decision", tid, detail, reason)
        unlocked.append(tid)
    return unlocked


def _refresh_request_anchor_file(
    data: dict[str, Any], raw_req_file: str | None, now: str
) -> str | None:
    """If raw_req_file is provided, verify it exists and refresh anchor file and SHA-256."""
    if not raw_req_file or not str(raw_req_file).strip():
        return None
    req_path = Path(str(raw_req_file).strip())
    if not req_path.is_file():
        return f"Request file not found: {raw_req_file}"
    anchor = data.setdefault("request_anchor", default_request_anchor())
    anchor["request_file"] = req_path.resolve().as_posix()
    anchor["request_sha256"] = compute_file_sha256(req_path)
    anchor["updated_at"] = now
    return None


def validate_req_and_source_links(
    data: dict[str, Any], req_ids: list[str], source_ids: list[str]
) -> str | None:
    """Validate requirement and source IDs for task or issue registration."""
    reqs = data.get("requirements", {})
    sources = data.get("sources", {})
    for rid in req_ids:
        if rid not in reqs:
            return f"Requirement '{rid}' does not exist."
        rec = reqs[rid]
        if rec.get("kind") == "wont":
            return f"Cannot link task to excluded 'wont' requirement '{rid}'."
        if rec.get("status") == "dropped":
            return f"Cannot link task to dropped requirement '{rid}'."
    for sid in source_ids:
        if sid not in sources:
            return f"Source '{sid}' does not exist."
    return None


def find_req_and_source_warnings(data: dict[str, Any]) -> list[str]:
    """Return non-blocking validation warnings for unlinked tasks and benchmark sources."""
    warnings: list[str] = []
    reqs = data.get("requirements", {})
    sources = data.get("sources", {})
    tasks = data.get("tasks", {})
    has_reqs = isinstance(reqs, dict) and bool(reqs)
    is_benchmark = str(data.get("integrity_mode") or "").strip().lower() == "benchmark"

    for tid in sorted(tasks):
        task = tasks[tid]
        if not isinstance(task, dict) or is_task_inactive(task):
            continue
        t_reqs = task.get("reqs")
        if has_reqs and (not isinstance(t_reqs, list) or not t_reqs):
            warnings.append(
                f"[requirements] Task '{tid}' is not linked to any requirement ID (--reqs)."
            )
        if is_benchmark and task.get("status") == "done":
            raw_srcs = task.get("sources")
            t_srcs = (
                [s for s in raw_srcs if isinstance(s, str) and s in sources]
                if isinstance(raw_srcs, list)
                else []
            )
            if t_srcs and not any(sources[s].get("tier") == 1 for s in t_srcs):
                warnings.append(
                    f"[sources] Done task '{tid}' in benchmark mode has no Tier 1 primary source."
                )
    return warnings


def cmd_lock_request(args: argparse.Namespace, state_path: Path) -> int:
    """Lock the write-once project core goal and optionally hash REQUEST.md."""
    goal = str(args.goal or "").strip()
    if not goal:
        return _err("--goal must be non-empty.")
    refresh_hash = bool(getattr(args, "refresh_hash", False))
    amend_goal = bool(getattr(args, "amend_goal", False))
    refresh_baseline = bool(getattr(args, "refresh_baseline", False))
    reason = str(getattr(args, "reason", None) or "").strip()
    raw_req_file = getattr(args, "request_file", None)
    raw_user_seq = getattr(args, "user_seq", None)
    user_seq: int | None = None
    if raw_user_seq is not None:
        if isinstance(raw_user_seq, bool) or int(raw_user_seq) < 0:
            return _err("--user-seq must be a non-negative integer.")
        user_seq = int(raw_user_seq)

    with file_lock(state_path):
        data = load_schedule(state_path)
        anchor = data.setdefault("request_anchor", default_request_anchor())
        now = utc_now()

        if not bool(anchor.get("locked", False)):
            active_must = snapshot_active_must_baseline(data)
            if not active_must:
                return _err(
                    "Cannot lock request anchor without at least one active 'must' requirement. "
                    "Register core requirements via 'pm_track.py add-req --id <REQ-ID> --kind must --title <text>' first."
                )
            req_file_posix = anchor.get("request_file")
            req_sha = anchor.get("request_sha256")
            if raw_req_file and str(raw_req_file).strip():
                req_path = Path(str(raw_req_file).strip())
                if not req_path.is_file():
                    return _err(f"Request file not found: {raw_req_file}")
                req_file_posix = req_path.resolve().as_posix()
                req_sha = compute_file_sha256(req_path)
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
                reason or "initial request anchor lock",
            )
            save_schedule(state_path, data)
            write_anchor_mirror(state_path, data["request_anchor"])
            sync_runtime_guards(state_path, data)
            suffix = " (provisional pending user-check)" if provisional else ""
            print(f"Locked request anchor{suffix}: '{goal}'.")
            return 0

        if bool(anchor.get("provisional", False)):
            if not reason:
                return _err(
                    "Provisional request anchor is locked. Pass a non-empty --reason to revise "
                    "the core goal or refresh the request hash."
                )
            if amend_goal and goal == str(anchor.get("core_goal") or "").strip():
                return _err(
                    "--amend-goal requires a new --goal that differs from the current core goal."
                )
            finalized = not has_unconfirmed_user_check(data)
            active_must = snapshot_active_must_baseline(data) if finalized else []
            if finalized and not active_must:
                return _err(
                    "Cannot finalize request anchor without at least one active 'must' requirement."
                )
            if raw_req_file and str(raw_req_file).strip():
                req_path = Path(str(raw_req_file).strip())
                if not req_path.is_file():
                    return _err(f"Request file not found: {raw_req_file}")
                anchor["request_file"] = req_path.resolve().as_posix()
                anchor["request_sha256"] = compute_file_sha256(req_path)
            elif refresh_hash:
                target_raw = str(anchor.get("request_file") or "").strip()
                if not target_raw:
                    return _err("No request file path configured. Pass --request-file <path>.")
                req_path = Path(target_raw)
                if not req_path.is_file():
                    return _err(f"Request file not found: {target_raw}")
                anchor["request_file"] = req_path.resolve().as_posix()
                anchor["request_sha256"] = compute_file_sha256(req_path)
            anchor["core_goal"] = goal
            anchor["updated_at"] = now
            if finalized:
                anchor["provisional"] = False
                anchor["baseline_must"] = active_must
            detail = f"provisional core goal -> {goal}"
            if finalized:
                detail += "; finalized"
            append_replan_log(data, "revise-provisional-goal", "request_anchor", detail, reason)
            if amend_goal:
                clear_awaiting_user_decision_tasks(
                    data, "unlocked by lock-request --amend-goal", reason, now
                )
            save_schedule(state_path, data)
            write_anchor_mirror(state_path, anchor)
            sync_runtime_guards(state_path, data)
            state_label = "finalized" if finalized else "updated provisional"
            print(f"Request anchor {state_label}: '{goal}'.")
            return 0

        existing_goal = str(anchor.get("core_goal") or "").strip()
        if amend_goal:
            if not reason:
                return _err("--amend-goal requires a non-empty --reason.")
            if goal == existing_goal:
                return _err(
                    "--amend-goal requires a new --goal that differs from the current core goal."
                )
            if raw_req_file and str(raw_req_file).strip():
                target_raw = str(raw_req_file).strip()
            else:
                target_raw = str(anchor.get("request_file") or "").strip()
            if not target_raw:
                return _err(
                    "No request file path configured. Pass --request-file <path>."
                )
            req_path = Path(target_raw)
            if not req_path.is_file():
                return _err(f"Request file not found: {target_raw}")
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
            if user_seq is not None:
                hist_entry["user_seq"] = user_seq
            hist.append(hist_entry)
            anchor["core_goal"] = goal
            anchor["request_file"] = req_path.resolve().as_posix()
            anchor["request_sha256"] = req_sha
            anchor["updated_at"] = now
            if refresh_baseline:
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
            save_schedule(state_path, data)
            write_anchor_mirror(state_path, anchor)
            sync_runtime_guards(state_path, data)
            print(f"Amended locked core goal: '{goal}'.")
            return 0

        if goal != existing_goal:
            return _err(
                "Core one-sentence goal is locked and cannot be changed directly. "
                "Re-run with --amend-goal --reason <text> --user-seq <int> "
                "(and updated --request-file <path>) to record an audited goal amendment."
            )
        if not refresh_hash or not reason:
            return _err(
                "Request anchor is already locked. To refresh the REQUEST.md SHA-256 hash "
                "without changing the core goal, pass both --refresh-hash and a non-empty --reason."
            )

        if raw_req_file and str(raw_req_file).strip():
            target_raw = str(raw_req_file).strip()
        else:
            target_raw = str(anchor.get("request_file") or "").strip()
        if not target_raw:
            return _err("No request file path configured. Pass --request-file <path>.")
        req_path = Path(target_raw)
        if not req_path.is_file():
            return _err(f"Request file not found: {target_raw}")

        req_sha = compute_file_sha256(req_path)
        anchor["request_file"] = req_path.resolve().as_posix()
        anchor["request_sha256"] = req_sha
        anchor["updated_at"] = now
        append_replan_log(
            data,
            "refresh-request-hash",
            "request_anchor",
            f"request_sha256 -> {req_sha[:12]}",
            reason,
        )
        save_schedule(state_path, data)
        write_anchor_mirror(state_path, anchor)
        sync_runtime_guards(state_path, data)

    print(f"Refreshed request file SHA-256 ({req_sha[:12]}).")
    return 0


def cmd_add_req(args: argparse.Namespace, state_path: Path) -> int:
    """Register a structured requirement under data['requirements']."""
    req_id = str(args.id or "").strip()
    title = str(args.title or "").strip()
    kind = str(args.kind or "").strip().lower()
    if not req_id:
        return _err("--id must be non-empty.")
    if not title:
        return _err("--title must be non-empty.")
    if kind not in VALID_REQ_KINDS:
        return _err(f"Invalid --kind '{kind}'.")
    src_ids = parse_csv_list(getattr(args, "sources", ""), normalize_paths=False)
    reason = str(getattr(args, "reason", None) or "").strip()
    raw_req_file = getattr(args, "request_file", None)

    with file_lock(state_path):
        data = load_schedule(state_path)
        reqs = data.setdefault("requirements", {})
        if req_id in reqs:
            return _err(f"Requirement '{req_id}' already exists.")
        anchor = data.setdefault("request_anchor", default_request_anchor())
        if bool(anchor.get("locked", False)) and not reason:
            return _err(
                "--reason is required when adding a requirement after request anchor lock."
            )
        sources = data.get("sources", {})
        for sid in src_ids:
            if sid not in sources:
                return _err(f"Source '{sid}' does not exist.")
        now = utc_now()
        file_err = _refresh_request_anchor_file(data, raw_req_file, now)
        if file_err is not None:
            return _err(file_err)
        reqs[req_id] = {
            "id": req_id,
            "kind": kind,
            "title": title,
            "status": "active",
            "sources": src_ids,
            "created_at": now,
            "updated_at": now,
        }
        append_replan_log(
            data,
            "add-req",
            req_id,
            f"kind={kind}; title={title}",
            reason or "initial requirement registration",
        )
        save_schedule(state_path, data)
        if raw_req_file and str(raw_req_file).strip() and bool(anchor.get("locked", False)):
            write_anchor_mirror(state_path, anchor)

    print(f"Added requirement '{req_id}' ({kind}).")
    return 0


def _format_sunk_cost_summary(sunk_cost: dict[str, Any] | None) -> str:
    """Format non-zero sunk token and verification duration totals for rework notices."""
    if not isinstance(sunk_cost, dict):
        return ""
    in_tok = int(sunk_cost.get("input_tokens", 0))
    out_tok = int(sunk_cost.get("output_tokens", 0))
    v_sec = float(sunk_cost.get("verify_sec", 0.0))
    if in_tok <= 0 and out_tok <= 0 and v_sec <= 0.0:
        return ""
    parts: list[str] = []
    if in_tok > 0 or out_tok > 0:
        parts.append(f"{in_tok} input / {out_tok} output tokens")
    if v_sec > 0.0:
        parts.append(f"{v_sec:g}s verify")
    return ", ".join(parts)


def compute_req_impact(
    data: dict[str, Any],
    req_id: str,
    new_status: str | None = None,
    new_kind: str | None = None,
    title_changed: bool = False,
    *,
    state_path: Path | None = None,
    transcript_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Compute exact 0/1 DAG reachability impact for a requirement change."""
    tasks: dict[str, Any] = data.get("tasks", {})
    milestones: dict[str, Any] = data.get("milestones", {})
    reqs: dict[str, Any] = (
        data.get("requirements", {}) if isinstance(data.get("requirements"), dict) else {}
    )
    anchor: dict[str, Any] = (
        data.get("request_anchor", {}) if isinstance(data.get("request_anchor"), dict) else {}
    )

    arch_tasks: dict[str, dict[str, Any]] | None = None
    direct_set: set[str] = set()
    dependents: dict[str, list[str]] = {}
    for tid, task in tasks.items():
        if not isinstance(task, dict) or is_task_inactive(task):
            continue
        t_reqs = task.get("reqs")
        if t_reqs is None and state_path is not None:
            if arch_tasks is None:
                _, arch_tasks, _ = _load_archived_records(state_path=state_path)
            arch_rec = arch_tasks.get(tid)
            if isinstance(arch_rec, dict):
                t_reqs = arch_rec.get("reqs")
        if isinstance(t_reqs, list) and req_id in t_reqs:
            direct_set.add(tid)
        for dep_id in task.get("deps", []):
            dependents.setdefault(dep_id, []).append(tid)

    impacted_set: set[str] = set(direct_set)
    stack = list(direct_set)
    while stack:
        curr = stack.pop()
        for nxt in dependents.get(curr, []):
            if nxt not in impacted_set:
                impacted_set.add(nxt)
                stack.append(nxt)

    impacted_tasks = sorted(impacted_set)
    verified_tasks = sorted(
        tid for tid in impacted_set if tasks[tid].get("status") in ("done", "in_review")
    )
    unverified_tasks = sorted(
        tid
        for tid in impacted_set
        if tasks[tid].get("status") in ("todo", "in_progress", "blocked")
    )
    closed_milestones = sorted(
        {
            str(tasks[tid].get("milestone"))
            for tid in verified_tasks
            if str(tasks[tid].get("milestone") or "") in milestones
            and is_milestone_closed(milestones[str(tasks[tid].get("milestone"))])
        }
    )

    req_rec = reqs.get(req_id) if isinstance(reqs.get(req_id), dict) else {}
    old_kind = str(req_rec.get("kind") or "must")
    old_status = str(req_rec.get("status") or "active")
    eff_kind = str(new_kind) if new_kind is not None else old_kind
    eff_status = str(new_status) if new_status is not None else old_status

    is_relaxing = (
        (not title_changed)
        and (eff_kind != "wont")
        and (
            (eff_status == "dropped")
            or (
                eff_kind == "optional"
                and old_kind in ("must", "optional")
                and eff_status == old_status
            )
        )
    )

    baseline_must_total = 0
    baseline_must_remaining = 0
    if bool(anchor.get("locked", False)) and not bool(anchor.get("provisional", False)):
        raw_bm = anchor.get("baseline_must")
        baseline_must = (
            [str(x) for x in raw_bm if isinstance(x, str)] if isinstance(raw_bm, list) else []
        )
        baseline_must_total = len(baseline_must)
        for bid in baseline_must:
            if bid == req_id:
                b_status = eff_status
                b_kind = eff_kind
            else:
                brec = reqs.get(bid)
                b_status = str(brec.get("status") or "") if isinstance(brec, dict) else ""
                b_kind = str(brec.get("kind") or "") if isinstance(brec, dict) else ""
            if b_status == "active" and b_kind == "must":
                baseline_must_remaining += 1

    sunk_cost = compute_sunk_cost_for_tasks(
        data,
        verified_tasks,
        state_path=state_path,
        transcript_dir=transcript_dir,
    )

    return {
        "req_id": req_id,
        "direct_tasks": sorted(direct_set),
        "impacted_tasks": impacted_tasks,
        "verified_tasks": verified_tasks,
        "unverified_tasks": unverified_tasks,
        "closed_milestones": closed_milestones,
        "requires_confirm_rework": len(verified_tasks) > 0,
        "is_relaxing": is_relaxing,
        "baseline_must_total": baseline_must_total,
        "baseline_must_remaining": baseline_must_remaining,
        "sunk_cost": sunk_cost,
    }


def cmd_update_req(args: argparse.Namespace, state_path: Path) -> int:
    """Update a requirement using exact causal DAG impact and optional task reopen."""
    req_id = str(args.id or "").strip()
    reason = str(args.reason or "").strip()
    if not req_id:
        return _err("--id must be non-empty.")
    if not reason:
        return _err("--reason must be non-empty.")
    if args.title is None and args.kind is None and args.status is None and args.sources is None:
        return _err("Specify at least one of --title, --kind, --status, or --sources.")
    if args.title is not None and not str(args.title).strip():
        return _err("--title must be non-empty.")
    if args.kind is not None and args.kind not in VALID_REQ_KINDS:
        return _err(f"Invalid --kind '{args.kind}'.")
    if args.status is not None and args.status not in VALID_REQ_STATUSES:
        return _err(f"Invalid --status '{args.status}'.")

    confirm_rework = bool(getattr(args, "confirm_rework", False))
    reopen_affected = bool(getattr(args, "reopen_affected", False))
    keep_done = bool(getattr(args, "keep_done", False))
    dry_run = bool(getattr(args, "dry_run", False))
    raw_req_file = getattr(args, "request_file", None)
    if reopen_affected and keep_done:
        return _err("--reopen-affected and --keep-done cannot be used together.")

    with file_lock(state_path):
        data = load_schedule(state_path)
        reqs = data.get("requirements", {})
        if req_id not in reqs:
            return _err(f"Requirement '{req_id}' not found.")
        req = reqs[req_id]

        if args.sources is not None:
            new_sources = parse_csv_list(args.sources, normalize_paths=False)
        else:
            new_sources = list(req.get("sources", []))
        sources = data.get("sources", {})
        for sid in new_sources:
            if sid not in sources:
                return _err(f"Source '{sid}' does not exist.")

        new_title = (
            str(args.title).strip() if args.title is not None else str(req.get("title", ""))
        )
        title_changed = args.title is not None and new_title != str(req.get("title", ""))
        new_kind = str(args.kind) if args.kind is not None else str(req.get("kind", "must"))
        new_status = (
            str(args.status) if args.status is not None else str(req.get("status", "active"))
        )

        impact = compute_req_impact(
            data,
            req_id,
            new_status=new_status,
            new_kind=new_kind,
            title_changed=title_changed,
            state_path=state_path,
        )
        if dry_run:
            print(json.dumps(impact, indent=2))
            return 0

        anchor = data.setdefault("request_anchor", default_request_anchor())
        if (
            bool(anchor.get("locked", False))
            and not bool(anchor.get("provisional", False))
            and impact["baseline_must_total"] > 0
            and impact["baseline_must_remaining"] == 0
        ):
            return _err(
                "Cannot drop or demote all baseline 'must' requirements locked with the project anchor. "
                "Open a new project artifact directory if the project direction changed."
            )

        verified_tasks: list[str] = impact["verified_tasks"]
        closed_milestones: list[str] = impact["closed_milestones"]
        sunk_summary = _format_sunk_cost_summary(impact.get("sunk_cost"))
        sunk_clause = f"; sunk cost: {sunk_summary}" if sunk_summary else ""
        if verified_tasks:
            verified_str = ", ".join(verified_tasks)
            closed_str = ", ".join(closed_milestones) if closed_milestones else "none"
            if not confirm_rework:
                print(json.dumps(impact, indent=2))
                return _err(
                    f"Requirement change on '{req_id}' impacts verified task(s) [{verified_str}] "
                    f"and closed milestone(s) [{closed_str}]{sunk_clause}. "
                    "Re-run with --confirm-rework and either --reopen-affected or --keep-done."
                )
            if not reopen_affected and not keep_done:
                print(json.dumps(impact, indent=2))
                return _err(
                    f"Requirement change on '{req_id}' impacts verified task(s) [{verified_str}] "
                    f"and closed milestone(s) [{closed_str}]{sunk_clause}. "
                    "Pass --reopen-affected or --keep-done together with --confirm-rework."
                )
            if keep_done and not impact["is_relaxing"]:
                return _err(
                    "--keep-done is allowed only when relaxing a requirement "
                    "(lowering must to optional or setting --status dropped without changing --title or moving to wont). "
                    "Pass --reopen-affected instead."
                )

        now = utc_now()
        file_err = _refresh_request_anchor_file(data, raw_req_file, now)
        if file_err is not None:
            return _err(file_err)

        tasks = data.get("tasks", {})
        milestones = data.get("milestones", {})
        reopened_tasks: list[str] = []
        reopened_milestones: list[str] = []

        if reopen_affected and verified_tasks:
            for tid_reset in verified_tasks:
                t_obj = tasks[tid_reset]
                t_obj["status"] = "todo"
                prev_model = t_obj.pop("completed_model", None)
                if prev_model:
                    t_obj["last_completed_model"] = prev_model
                t_obj["reopen_count"] = int(t_obj.get("reopen_count", 0)) + 1
                t_obj["reopened_at_verify_count"] = len(t_obj.get("verifications", []))
                t_obj["reopened_at_review_count"] = len(t_obj.get("reviews", []))
                t_obj["reopened_at"] = now
                t_obj["reopened_reason"] = reason
                t_obj["updated_at"] = now
                reopened_tasks.append(tid_reset)
            for mid_reset in closed_milestones:
                ms_obj = milestones[mid_reset]
                ms_obj["status"] = "active"
                ms_obj["active"] = True
                ms_obj["reopened_at"] = now
                ms_obj["reopened_reason"] = reason
                reopened_milestones.append(mid_reset)

        clear_awaiting_user_decision_tasks(
            data, f"unlocked by update-req {req_id}", reason, now, req_id=req_id
        )

        if (new_kind == "wont" or new_status == "dropped") and (
            reopen_affected or keep_done or not verified_tasks
        ):
            for task_obj in tasks.values():
                if not isinstance(task_obj, dict) or is_task_inactive(task_obj):
                    continue
                t_reqs = task_obj.get("reqs")
                if isinstance(t_reqs, list) and req_id in t_reqs:
                    task_obj["reqs"] = [r for r in t_reqs if r != req_id]
                    task_obj["updated_at"] = now

        changes: list[str] = [f"verified_impact={len(verified_tasks)}"]
        if new_title != req.get("title"):
            changes.append(f"title -> {new_title}")
            req["title"] = new_title
        if new_kind != req.get("kind"):
            changes.append(f"kind: {req.get('kind')} -> {new_kind}")
            req["kind"] = new_kind
        if new_status != req.get("status"):
            changes.append(f"status: {req.get('status')} -> {new_status}")
            req["status"] = new_status
        if args.sources is not None and new_sources != req.get("sources", []):
            changes.append(f"sources -> {new_sources}")
            req["sources"] = new_sources
        req["updated_at"] = now
        if reopened_tasks:
            changes.append(f"reopened tasks: {', '.join(reopened_tasks)}")
        if reopened_milestones:
            changes.append(f"reopened milestones: {', '.join(reopened_milestones)}")
        if verified_tasks and sunk_summary:
            changes.append(f"sunk cost: {sunk_summary}")

        detail = "; ".join(changes)
        append_replan_log(data, "update-req", req_id, detail, reason)
        save_schedule(state_path, data)
        if bool(anchor.get("locked", False)):
            write_anchor_mirror(state_path, anchor)
        sync_runtime_guards(state_path, data)

    print(f"Updated requirement '{req_id}' ({detail}).")
    return 0


def cmd_confirm_intent(args: argparse.Namespace, state_path: Path) -> int:
    """Record user confirmation on a --user-check or --confirm-before-activate milestone."""
    mid = str(args.milestone or "").strip()
    note = str(args.note or "").strip()
    if not mid:
        return _err("--milestone must be non-empty.")
    if not note:
        return _err("--note must be non-empty.")
    raw_req_file = getattr(args, "request_file", None)
    raw_goal = getattr(args, "goal", None)
    new_goal = ""
    if raw_goal is not None:
        new_goal = str(raw_goal).strip()
        if not new_goal:
            return _err("--goal must be non-empty when provided.")
    reason = str(getattr(args, "reason", None) or "").strip()

    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones", {})
        if mid not in milestones:
            return _err(f"Milestone '{mid}' not found.")
        ms = milestones[mid]
        if ms.get("needs_user_check") is not True and ms.get("confirm_before_activate") is not True:
            return _err(
                f"Milestone '{mid}' is not marked with --user-check or --confirm-before-activate "
                "and does not require intent confirmation."
            )
        now = utc_now()
        anchor = data.setdefault("request_anchor", default_request_anchor())
        is_locked = bool(anchor.get("locked", False))
        is_prov = bool(anchor.get("provisional", False))
        if new_goal:
            existing_goal = str(anchor.get("core_goal") or "").strip()
            if is_locked and not is_prov and new_goal != existing_goal:
                return _err(
                    "Core one-sentence goal is permanently locked and cannot be changed via confirm-intent. "
                    "Use 'lock-request --goal <new-goal> --amend-goal --reason <text> --user-seq <int>' "
                    "to record an audited goal amendment."
                )
            if not is_locked or is_prov:
                anchor["core_goal"] = new_goal
                anchor["updated_at"] = now
        file_err = _refresh_request_anchor_file(data, raw_req_file, now)
        if file_err is not None:
            return _err(file_err)
        ms["intent_confirmed"] = True
        ms["intent_confirmed_at"] = now
        ms["intent_note"] = note
        detail = "intent_confirmed=True"
        if new_goal:
            detail += f"; core_goal -> {new_goal}"
        append_replan_log(data, "confirm-intent", mid, detail, reason or note)

        promoted = False
        if is_locked and is_prov and not has_unconfirmed_user_check(data):
            active_must = snapshot_active_must_baseline(data)
            if not active_must:
                return _err(
                    "Cannot finalize request anchor without at least one active 'must' requirement."
                )
            anchor["provisional"] = False
            anchor["baseline_must"] = active_must
            anchor["updated_at"] = now
            promoted = True
            append_replan_log(
                data,
                "finalize-request-anchor",
                "request_anchor",
                f"provisional -> False; baseline_must={len(anchor['baseline_must'])}",
                reason or note,
            )
        save_schedule(state_path, data)
        if is_locked and (promoted or bool(new_goal) or (raw_req_file and str(raw_req_file).strip())):
            write_anchor_mirror(state_path, anchor)
        sync_runtime_guards(state_path, data)

    suffix = " (request anchor finalized)" if promoted else ""
    print(f"Confirmed user intent for milestone '{mid}'{suffix}.")
    return 0


def cmd_add_source(args: argparse.Namespace, state_path: Path) -> int:
    """Register or update a tiered external source with blocked-domain and verification checks."""
    src_id = str(args.id or "").strip()
    locator = str(args.locator or "").strip()
    title = str(args.title or "").strip()
    tier = args.tier
    if not src_id:
        return _err("--id must be non-empty.")
    if not locator:
        return _err("--locator must be non-empty.")
    if not title:
        return _err("--title must be non-empty.")
    if isinstance(tier, bool) or tier not in VALID_SOURCE_TIERS:
        return _err("--tier must be 1, 2, or 3.")

    raw_ver = getattr(args, "verified_by", None)
    verified_by = str(raw_ver).strip() if raw_ver is not None and str(raw_ver).strip() else None

    with file_lock(state_path):
        data = load_schedule(state_path)
        host = extract_url_host(locator)
        blocked = host_matches_blocked(host, data.get("blocked_domains", []))
        if blocked is not None:
            return _err(
                f"Source '{src_id}' locator host '{host}' matches blocked domain '{blocked}'."
            )

        sources = data.setdefault("sources", {})
        if verified_by is not None:
            ref_src = sources.get(verified_by)
            is_tier1_ref = (
                isinstance(ref_src, dict) and ref_src.get("tier") == 1 and verified_by != src_id
            )
            log_file = _resolve_existing_file(verified_by, state_path.parent)
            is_nonempty_log = log_file is not None and log_file.stat().st_size > 0
            if not is_tier1_ref and not is_nonempty_log:
                return _err(
                    f"Invalid --verified-by '{verified_by}': must match an existing Tier 1 source ID "
                    "or an existing non-empty verification log file."
                )

        verified = bool(verified_by) if int(tier) == 3 else True
        now = utc_now()
        sources[src_id] = {
            "id": src_id,
            "tier": int(tier),
            "locator": locator,
            "title": title,
            "verified": verified,
            "verified_by": verified_by,
            "updated_at": now,
        }
        append_replan_log(
            data,
            "add-source",
            src_id,
            f"tier={int(tier)}; verified={verified}; locator={locator}",
            "source registration",
        )
        save_schedule(state_path, data)

    print(f"Registered source '{src_id}' (tier {int(tier)}, verified={verified}).")
    return 0
