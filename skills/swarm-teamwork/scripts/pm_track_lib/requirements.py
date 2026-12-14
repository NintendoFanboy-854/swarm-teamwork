"""Requirement anchor, cost-tiered requirement changes, intent checks, and tiered external sources."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any
from urllib.parse import urlparse

from .storage import (
    COMPLEXITY_LOAD_WEIGHTS, SCHEMA_VERSION, VALID_COST_TIERS, VALID_REQ_KINDS,
    VALID_REQ_STATUSES, VALID_SOURCE_TIERS, append_replan_log, atomic_write_text,
    file_lock, get_anchor_mirror_path, is_milestone_closed, is_milestone_dropped,
    is_task_inactive, load_schedule, parse_csv_list, save_schedule,
    sync_runtime_guards, utc_now,
)


def _err(msg: str) -> int:
    print(f"Error: {msg}", file=sys.stderr)
    return 1


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of file bytes."""
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            h.update(chunk)
    return h.hexdigest()


def extract_url_host(locator: str) -> str:
    """Extract lowercase hostname from an http:// or https:// URL, else empty string."""
    cleaned = str(locator or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    return (parsed.hostname or "").strip().lower().rstrip(".")


def host_matches_blocked(host: str, blocked_domains: list[str]) -> str | None:
    """Return matching blocked domain if host equals it or is a subdomain, else None."""
    clean_host = str(host or "").strip().lower().rstrip(".")
    if not clean_host or not isinstance(blocked_domains, list):
        return None
    for raw_dom in blocked_domains:
        dom = str(raw_dom or "").strip().lower().lstrip(".").rstrip(".")
        if dom and (clean_host == dom or clean_host.endswith("." + dom)):
            return dom
    return None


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


def snapshot_active_must_baseline(data: dict[str, Any]) -> dict[str, str]:
    """Return sorted mapping of active 'must' requirement IDs to their titles."""
    reqs = data.get("requirements", {})
    if not isinstance(reqs, dict):
        return {}
    return {
        rid: str(r.get("title", ""))
        for rid, r in sorted(reqs.items())
        if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "must"
    }


def default_request_anchor() -> dict[str, Any]:
    return {
        "locked": False, "provisional": False, "core_goal": "",
        "request_file": None, "request_sha256": None,
        "baseline_must": {}, "cumulative_rework_load": 0, "peak_done_load": 0,
        "locked_at": None, "updated_at": None,
    }


def write_anchor_mirror(state_path: Path, anchor: dict[str, Any]) -> Path:
    """Atomically write the locked request anchor mirror under <guards_dir>/anchors/."""
    mirror_path = get_anchor_mirror_path(state_path)
    raw_bm = anchor.get("baseline_must")
    baseline_must = dict(raw_bm) if isinstance(raw_bm, dict) else {}
    payload = {
        "schema_version": SCHEMA_VERSION,
        "schedule_path": state_path.resolve().as_posix(),
        "provisional": bool(anchor.get("provisional", False)),
        "core_goal": str(anchor.get("core_goal") or "").strip(),
        "request_file": anchor.get("request_file"),
        "request_sha256": anchor.get("request_sha256"),
        "baseline_must": baseline_must,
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
    reqs, sources = data.get("requirements", {}), data.get("sources", {})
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
            warnings.append(f"[requirements] Task '{tid}' is not linked to any requirement ID (--reqs).")
        if is_benchmark and task.get("status") == "done":
            raw_srcs = task.get("sources")
            t_srcs = [s for s in raw_srcs if isinstance(s, str) and s in sources] if isinstance(raw_srcs, list) else []
            if t_srcs and not any(sources[s].get("tier") == 1 for s in t_srcs):
                warnings.append(f"[sources] Done task '{tid}' in benchmark mode has no Tier 1 primary source.")
    return warnings


def cmd_lock_request(args: argparse.Namespace, state_path: Path) -> int:
    """Lock the write-once project core goal and optionally hash REQUEST.md."""
    goal = str(args.goal or "").strip()
    if not goal:
        return _err("--goal must be non-empty.")
    refresh_hash = bool(getattr(args, "refresh_hash", False))
    reason = str(getattr(args, "reason", None) or "").strip()
    raw_req_file = getattr(args, "request_file", None)

    with file_lock(state_path):
        data = load_schedule(state_path)
        anchor = data.setdefault("request_anchor", default_request_anchor())
        now = utc_now()

        if not bool(anchor.get("locked", False)):
            req_file_posix, req_sha = anchor.get("request_file"), anchor.get("request_sha256")
            if raw_req_file and str(raw_req_file).strip():
                req_path = Path(str(raw_req_file).strip())
                if not req_path.is_file():
                    return _err(f"Request file not found: {raw_req_file}")
                req_file_posix, req_sha = req_path.resolve().as_posix(), compute_file_sha256(req_path)
            provisional = has_unconfirmed_user_check(data)
            baseline_must = {} if provisional else snapshot_active_must_baseline(data)
            data["request_anchor"] = {
                "locked": True, "provisional": provisional, "core_goal": goal,
                "request_file": req_file_posix, "request_sha256": req_sha,
                "baseline_must": baseline_must, "cumulative_rework_load": 0,
                "peak_done_load": 0, "locked_at": now, "updated_at": now,
            }
            append_replan_log(
                data, "lock-request", "request_anchor", f"locked core goal: {goal}",
                reason or "initial request anchor lock",
            )
            save_schedule(state_path, data)
            write_anchor_mirror(state_path, data["request_anchor"])
            suffix = " (provisional pending user-check)" if provisional else ""
            print(f"Locked request anchor{suffix}: '{goal}'.")
            return 0

        if bool(anchor.get("provisional", False)):
            if not reason:
                return _err(
                    "Provisional request anchor is locked. Pass a non-empty --reason to revise "
                    "the core goal or refresh the request hash."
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
            finalized = not has_unconfirmed_user_check(data)
            if finalized:
                anchor["provisional"] = False
                anchor["baseline_must"] = snapshot_active_must_baseline(data)
            detail = f"provisional core goal -> {goal}" + ("; finalized" if finalized else "")
            append_replan_log(data, "revise-provisional-goal", "request_anchor", detail, reason)
            save_schedule(state_path, data)
            write_anchor_mirror(state_path, anchor)
            state_label = "finalized" if finalized else "updated provisional"
            print(f"Request anchor {state_label}: '{goal}'.")
            return 0

        existing_goal = str(anchor.get("core_goal") or "").strip()
        if goal != existing_goal:
            return _err(
                "Core one-sentence goal is locked and cannot be changed in this project. "
                "Close this project and start a new project directory if the core goal itself changed."
            )
        if not refresh_hash or not reason:
            return _err(
                "Request anchor is already locked. To refresh the REQUEST.md SHA-256 hash "
                "without changing the core goal, pass both --refresh-hash and a non-empty --reason."
            )

        target_raw = (
            str(raw_req_file).strip()
            if raw_req_file and str(raw_req_file).strip()
            else str(anchor.get("request_file") or "").strip()
        )
        if not target_raw:
            return _err("No request file path configured. Pass --request-file <path>.")
        req_path = Path(target_raw)
        if not req_path.is_file():
            return _err(f"Request file not found: {target_raw}")

        req_sha = compute_file_sha256(req_path)
        anchor["request_file"] = req_path.resolve().as_posix()
        anchor["request_sha256"] = req_sha
        anchor["updated_at"] = now
        append_replan_log(data, "refresh-request-hash", "request_anchor", f"request_sha256 -> {req_sha[:12]}", reason)
        save_schedule(state_path, data)
        write_anchor_mirror(state_path, anchor)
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
            return _err("--reason is required when adding a requirement after request anchor lock.")
        sources = data.get("sources", {})
        for sid in src_ids:
            if sid not in sources:
                return _err(f"Source '{sid}' does not exist.")
        now = utc_now()
        file_err = _refresh_request_anchor_file(data, raw_req_file, now)
        if file_err is not None:
            return _err(file_err)
        reqs[req_id] = {
            "id": req_id, "kind": kind, "title": title, "status": "active",
            "sources": src_ids, "created_at": now, "updated_at": now,
        }
        append_replan_log(data, "add-req", req_id, f"kind={kind}; title={title}", reason or "initial requirement registration")
        save_schedule(state_path, data)
        if raw_req_file and str(raw_req_file).strip() and bool(anchor.get("locked", False)):
            write_anchor_mirror(state_path, anchor)
    print(f"Added requirement '{req_id}' ({kind}).")
    return 0


def compute_req_change_cost(
    data: dict[str, Any],
    req_id: str,
    new_kind: str | None = None,
    new_status: str | None = None,
    title_changed: bool = False,
) -> dict[str, Any]:
    """Compute affected tasks, closed milestones, rework load, and cost tier for a requirement."""
    tasks: dict[str, Any] = data.get("tasks", {})
    milestones: dict[str, Any] = data.get("milestones", {})
    reqs: dict[str, Any] = data.get("requirements", {}) if isinstance(data.get("requirements"), dict) else {}
    anchor: dict[str, Any] = data.get("request_anchor", {}) if isinstance(data.get("request_anchor"), dict) else {}

    direct_set: set[str] = set()
    dependents: dict[str, list[str]] = {}
    for tid, task in tasks.items():
        if not isinstance(task, dict) or is_task_inactive(task):
            continue
        t_reqs = task.get("reqs")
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

    affected_done_or_review = sorted(tid for tid in impacted_set if tasks[tid].get("status") in ("done", "in_review"))
    affected_in_progress = sorted(tid for tid in impacted_set if tasks[tid].get("status") == "in_progress")
    affected_closed_milestones = sorted(
        {
            str(tasks[tid].get("milestone"))
            for tid in affected_done_or_review
            if str(tasks[tid].get("milestone") or "") in milestones
            and is_milestone_closed(milestones[str(tasks[tid].get("milestone"))])
        }
    )

    def _weight(task_obj: dict[str, Any]) -> int:
        return COMPLEXITY_LOAD_WEIGHTS.get(str(task_obj.get("complexity") or "coupled").strip().lower(), 2)

    rework_load = sum(_weight(tasks[tid]) for tid in affected_done_or_review)
    total_done_load = sum(_weight(t) for t in tasks.values() if isinstance(t, dict) and t.get("status") == "done")
    peak_done_load = max(int(anchor.get("peak_done_load", 0)), total_done_load)
    cumulative_rework_load = int(anchor.get("cumulative_rework_load", 0))

    if len(affected_done_or_review) == 0 and len(affected_closed_milestones) == 0:
        cost_tier = "low"
    elif len(affected_closed_milestones) >= 2 or (total_done_load >= 4 and rework_load > 0.5 * total_done_load):
        cost_tier = "high"
    else:
        cost_tier = "medium"

    baseline_must_total = 0
    baseline_must_remaining = 0
    if bool(anchor.get("locked", False)) and not bool(anchor.get("provisional", False)):
        req_rec = reqs.get(req_id) if isinstance(reqs.get(req_id), dict) else {}
        old_kind = str(req_rec.get("kind") or "must")
        old_status = str(req_rec.get("status") or "active")
        eff_kind = str(new_kind) if new_kind is not None else old_kind
        eff_status = str(new_status) if new_status is not None else old_status

        baseline_must = anchor.get("baseline_must") if isinstance(anchor.get("baseline_must"), dict) else {}
        baseline_must_total = len(baseline_must)
        for bid in baseline_must:
            if bid == req_id:
                b_status, b_kind = eff_status, eff_kind
            else:
                brec = reqs.get(bid)
                b_status = str(brec.get("status") or "") if isinstance(brec, dict) else ""
                b_kind = str(brec.get("kind") or "") if isinstance(brec, dict) else ""
            if b_status == "active" and b_kind == "must":
                baseline_must_remaining += 1
        baseline_eroded_ratio = (
            (baseline_must_total - baseline_must_remaining) / baseline_must_total
            if baseline_must_total > 0
            else 0.0
        )
        if (
            baseline_must_total > 0
            and baseline_eroded_ratio >= 0.5
            and req_id in baseline_must
            and (eff_kind != old_kind or eff_status != old_status or title_changed)
        ) or (
            peak_done_load >= 4
            and (cumulative_rework_load + rework_load) > 0.5 * peak_done_load
            and rework_load > 0
        ):
            cost_tier = "high"

    return {
        "req_id": req_id, "cost_tier": cost_tier, "direct_tasks": sorted(direct_set),
        "impacted_tasks": sorted(impacted_set), "affected_done_or_review": affected_done_or_review,
        "affected_in_progress": affected_in_progress, "affected_closed_milestones": affected_closed_milestones,
        "rework_load": rework_load, "total_done_load": total_done_load,
        "baseline_must_total": baseline_must_total, "baseline_must_remaining": baseline_must_remaining,
        "cumulative_rework_load": cumulative_rework_load, "peak_done_load": peak_done_load,
    }


def cmd_update_req(args: argparse.Namespace, state_path: Path) -> int:
    """Update a requirement with deterministic cost-tier gating and atomic task/milestone reopen."""
    req_id, reason = str(args.id or "").strip(), str(args.reason or "").strip()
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

    confirm_cost = getattr(args, "confirm_cost", None)
    if confirm_cost is not None and confirm_cost not in VALID_COST_TIERS:
        return _err(f"Invalid --confirm-cost '{confirm_cost}'.")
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

        new_sources = (
            parse_csv_list(args.sources, normalize_paths=False)
            if args.sources is not None
            else list(req.get("sources", []))
        )
        sources = data.get("sources", {})
        for sid in new_sources:
            if sid not in sources:
                return _err(f"Source '{sid}' does not exist.")

        new_title = str(args.title).strip() if args.title is not None else str(req.get("title", ""))
        title_changed = args.title is not None and new_title != str(req.get("title", ""))
        new_kind = str(args.kind) if args.kind is not None else str(req.get("kind", "must"))
        new_status = str(args.status) if args.status is not None else str(req.get("status", "active"))

        cost = compute_req_change_cost(
            data, req_id, new_kind=new_kind, new_status=new_status, title_changed=title_changed
        )
        if dry_run:
            print(json.dumps(cost, indent=2))
            return 0

        anchor = data.setdefault("request_anchor", default_request_anchor())
        if (
            bool(anchor.get("locked", False))
            and not bool(anchor.get("provisional", False))
            and cost["baseline_must_total"] > 0
            and cost["baseline_must_remaining"] == 0
        ):
            return _err(
                "Cannot drop or demote all baseline 'must' requirements locked with the project anchor. "
                "Open a new project artifact directory if the project direction changed."
            )

        cost_tier = cost["cost_tier"]
        if cost_tier == "medium" and confirm_cost not in ("medium", "high"):
            print(json.dumps(cost, indent=2))
            return _err(
                f"Requirement change on '{req_id}' has medium rework cost "
                f"(affected tasks: {', '.join(cost['affected_done_or_review']) or 'none'}). "
                "Confirm the rework cost with the user first, then re-run with --confirm-cost medium."
            )
        if cost_tier == "high" and confirm_cost != "high":
            print(json.dumps(cost, indent=2))
            return _err(
                f"Requirement change on '{req_id}' has high rework cost "
                f"(rework_load={cost['rework_load']}/{cost['total_done_load']}, "
                f"closed_milestones={len(cost['affected_closed_milestones'])}). "
                "Recommend finishing current scope or opening a new project directory instead, "
                "or re-run with --confirm-cost high after explicit user approval."
            )

        affected_done_or_review: list[str] = cost["affected_done_or_review"]
        if cost_tier in ("medium", "high") and affected_done_or_review:
            if not reopen_affected and not keep_done:
                return _err(
                    f"Requirement change on '{req_id}' affects done or in_review task(s): "
                    f"{', '.join(affected_done_or_review)}. Pass --reopen-affected or --keep-done."
                )
            if keep_done:
                is_relaxing = (
                    (not title_changed)
                    and (new_kind != "wont")
                    and (new_status == "dropped" or new_kind in ("should", "could"))
                )
                if not is_relaxing:
                    return _err(
                        "--keep-done is allowed only when relaxing a requirement "
                        "(setting --status dropped or --kind should/could without changing --title or moving to wont). "
                        "Pass --reopen-affected instead."
                    )

        now = utc_now()
        file_err = _refresh_request_anchor_file(data, raw_req_file, now)
        if file_err is not None:
            return _err(file_err)

        tasks, milestones = data.get("tasks", {}), data.get("milestones", {})
        reopened_tasks: list[str] = []
        reopened_milestones: list[str] = []

        if reopen_affected:
            for tid_reset in affected_done_or_review:
                t_obj = tasks[tid_reset]
                t_obj["status"] = "todo"
                prev_model = t_obj.pop("completed_model", None)
                if prev_model:
                    t_obj["last_completed_model"] = prev_model
                t_obj["reopen_count"] = int(t_obj.get("reopen_count", 0)) + 1
                t_obj["reopened_at_verify_count"] = len(t_obj.get("verifications", []))
                t_obj["reopened_at_review_count"] = len(t_obj.get("reviews", []))
                t_obj["reopened_at"], t_obj["reopened_reason"], t_obj["updated_at"] = now, reason, now
                reopened_tasks.append(tid_reset)
            for mid_reset in cost["affected_closed_milestones"]:
                ms_obj = milestones[mid_reset]
                ms_obj["status"], ms_obj["active"] = "active", True
                ms_obj["reopened_at"], ms_obj["reopened_reason"] = now, reason
                reopened_milestones.append(mid_reset)

        if (new_kind == "wont" or new_status == "dropped") and (reopen_affected or keep_done or not affected_done_or_review):
            for task_obj in tasks.values():
                if not isinstance(task_obj, dict) or is_task_inactive(task_obj):
                    continue
                t_reqs = task_obj.get("reqs")
                if isinstance(t_reqs, list) and req_id in t_reqs:
                    task_obj["reqs"] = [r for r in t_reqs if r != req_id]
                    task_obj["updated_at"] = now

        changes: list[str] = [f"cost_tier={cost_tier}"]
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

        anchor["peak_done_load"] = max(int(anchor.get("peak_done_load", 0)), int(cost["total_done_load"]))
        if reopen_affected and int(cost["rework_load"]) > 0:
            anchor["cumulative_rework_load"] = int(anchor.get("cumulative_rework_load", 0)) + int(cost["rework_load"])

        detail = "; ".join(changes)
        append_replan_log(data, "update-req", req_id, detail, reason)
        save_schedule(state_path, data)
        if bool(anchor.get("locked", False)):
            write_anchor_mirror(state_path, anchor)
        sync_runtime_guards(state_path, data)
    print(f"Updated requirement '{req_id}' ({detail}).")
    return 0


def cmd_confirm_intent(args: argparse.Namespace, state_path: Path) -> int:
    """Record user confirmation on a --user-check sample milestone."""
    mid, note = str(args.milestone or "").strip(), str(args.note or "").strip()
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
        if ms.get("needs_user_check") is not True:
            return _err(f"Milestone '{mid}' is not marked with --user-check and does not require intent confirmation.")
        now = utc_now()
        anchor = data.setdefault("request_anchor", default_request_anchor())
        is_locked = bool(anchor.get("locked", False))
        is_prov = bool(anchor.get("provisional", False))
        if new_goal:
            existing_goal = str(anchor.get("core_goal") or "").strip()
            if is_locked and not is_prov and new_goal != existing_goal:
                return _err(
                    "Core one-sentence goal is already permanently locked and cannot be changed in this project. "
                    "Close this project and start a new project directory if the core goal itself changed."
                )
            if not is_locked or is_prov:
                anchor["core_goal"] = new_goal
                anchor["updated_at"] = now
        file_err = _refresh_request_anchor_file(data, raw_req_file, now)
        if file_err is not None:
            return _err(file_err)
        ms["intent_confirmed"], ms["intent_confirmed_at"], ms["intent_note"] = True, now, note
        detail = "intent_confirmed=True" + (f"; core_goal -> {new_goal}" if new_goal else "")
        append_replan_log(data, "confirm-intent", mid, detail, reason or note)

        promoted = False
        if is_locked and is_prov and not has_unconfirmed_user_check(data):
            anchor["provisional"] = False
            anchor["baseline_must"] = snapshot_active_must_baseline(data)
            anchor["updated_at"] = now
            promoted = True
            append_replan_log(
                data, "finalize-request-anchor", "request_anchor",
                f"provisional -> False; baseline_must={len(anchor['baseline_must'])}",
                reason or note,
            )
        save_schedule(state_path, data)
        if is_locked and (promoted or bool(new_goal) or (raw_req_file and str(raw_req_file).strip())):
            write_anchor_mirror(state_path, anchor)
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
            return _err(f"Source '{src_id}' locator host '{host}' matches blocked domain '{blocked}'.")

        sources = data.setdefault("sources", {})
        if verified_by is not None:
            ref_src = sources.get(verified_by)
            is_tier1_ref = isinstance(ref_src, dict) and ref_src.get("tier") == 1 and verified_by != src_id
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
            "id": src_id, "tier": int(tier), "locator": locator, "title": title,
            "verified": verified, "verified_by": verified_by, "updated_at": now,
        }
        append_replan_log(data, "add-source", src_id, f"tier={int(tier)}; verified={verified}; locator={locator}", "source registration")
        save_schedule(state_path, data)
    print(f"Registered source '{src_id}' (tier {int(tier)}, verified={verified}).")
    return 0
