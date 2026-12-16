"""Compact read-only schedule view command (project, milestone, or single task)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .storage import (
    err_exit,
    file_lock,
    is_cooldown_active,
    is_milestone_closed,
    is_milestone_dropped,
    is_task_inactive,
    load_schedule,
    utc_now,
)
from .validation import evaluate_metrics


def _build_task_view(data: dict[str, Any], task_id: str) -> dict[str, Any]:
    """Build a compact structured view dictionary for a single task."""
    tasks: dict[str, Any] = data.get("tasks", {})
    reqs_map: dict[str, Any] = data.get("requirements", {})
    issues: dict[str, Any] = data.get("issues", {})
    task = tasks[task_id]

    downstream = sorted(
        oid
        for oid, other in tasks.items()
        if isinstance(other, dict)
        and not is_task_inactive(other)
        and task_id in (other.get("deps") or [])
    )
    linked_reqs = [
        {
            "id": rid,
            "title": str(reqs_map[rid].get("title") or "")
            if isinstance(reqs_map.get(rid), dict)
            else "",
        }
        for rid in (task.get("reqs") or [])
    ]

    verifs = task.get("verifications") or []
    latest_v: dict[str, Any] | None = None
    if verifs and isinstance(verifs[-1], dict):
        v = verifs[-1]
        latest_v = {
            "cmd": v.get("cmd"),
            "exit_code": v.get("exit_code"),
            "log_path": v.get("log_path"),
            "metrics": v.get("metrics"),
            "adversarial": bool(v.get("adversarial", False)),
            "file_check_passed": v.get("file_check_passed"),
        }

    compact_reviews = [
        {
            "round": r.get("round"),
            "reviewer": r.get("reviewer"),
            "lens": str(r.get("lens") or "general"),
            "result": r.get("result"),
            "review_file": r.get("review_file"),
        }
        for r in (task.get("reviews") or [])
        if isinstance(r, dict)
    ]

    task_ms = task.get("milestone")
    task_files = [str(f) for f in (task.get("files") or []) if str(f).strip()]
    open_issues: list[dict[str, Any]] = []
    for iid in sorted(issues):
        item = issues[iid]
        if not isinstance(item, dict) or item.get("status") != "open":
            continue
        scope_str = str(item.get("scope") or "").strip()
        scope_hit = bool(
            scope_str
            and (
                scope_str == task_id
                or any(scope_str in tf or tf in scope_str for tf in task_files)
            )
        )
        if item.get("milestone") == task_ms or scope_hit:
            open_issues.append(
                {
                    "id": iid,
                    "kind": item.get("kind"),
                    "blocking": bool(item.get("blocking", False)),
                    "owner": item.get("owner"),
                    "scope": item.get("scope"),
                    "title": item.get("title"),
                }
            )

    return {
        "id": task_id,
        "milestone": task_ms,
        "title": task.get("title"),
        "status": task.get("status"),
        "kind": task.get("kind", "feature"),
        "owner_worker": task.get("owner_worker"),
        "files": list(task.get("files") or []),
        "deps": list(task.get("deps") or []),
        "downstream_dependents": downstream,
        "reqs": linked_reqs,
        "sources": list(task.get("sources") or []),
        "review_lenses": list(task.get("review_lenses") or []),
        "required_metrics": list(task.get("required_metrics") or []),
        "require_adversarial": bool(task.get("require_adversarial", False)),
        "require_cold_review": bool(task.get("require_cold_review", False)),
        "needs_arch_challenge": bool(task.get("needs_arch_challenge", False)),
        "awaiting_user_decision": bool(task.get("awaiting_user_decision", False)),
        "rejection_rounds": int(task.get("rejection_rounds", 0)),
        "commit": task.get("commit"),
        "latest_verification": latest_v,
        "reviews": compact_reviews,
        "open_issues": open_issues,
    }


def _format_task_text(payload: dict[str, Any]) -> str:
    """Format a single-task view payload as concise plain text."""
    lines = [
        f"Task: {payload['id']} [{payload['status']}] ({payload['kind']})",
        f"Title: {payload['title']}",
        f"Milestone: {payload['milestone']} | Owner: {payload['owner_worker']}",
        f"Files: {', '.join(payload['files']) or 'none'}",
        f"Deps: {', '.join(payload['deps']) or 'none'}",
        f"Downstream: {', '.join(payload['downstream_dependents']) or 'none'}",
    ]
    if payload["reqs"]:
        req_desc = ", ".join(
            f"{r['id']} ({r['title']})" if r["title"] else r["id"] for r in payload["reqs"]
        )
        lines.append(f"Reqs: {req_desc}")
    if payload["sources"]:
        lines.append(f"Sources: {', '.join(payload['sources'])}")
    if payload["review_lenses"]:
        lines.append(f"Review lenses: {', '.join(payload['review_lenses'])}")
    if payload["required_metrics"]:
        lines.append(f"Required metrics: {', '.join(payload['required_metrics'])}")
    lines.append(
        f"Rejections: {payload['rejection_rounds']} | "
        f"Arch challenge: {'yes' if payload['needs_arch_challenge'] else 'no'}"
    )
    if payload.get("awaiting_user_decision"):
        lines.append(
            "Awaiting user decision: yes (challenger-verified conflict; locked until coordinator unlock)"
        )
    lv = payload["latest_verification"]
    if lv is None:
        lines.append("Latest verification: none")
    else:
        parts = [
            f"exit={lv['exit_code']}",
            f"adversarial={'yes' if lv['adversarial'] else 'no'}",
        ]
        if lv["file_check_passed"] is not None:
            parts.append(f"file_check={'pass' if lv['file_check_passed'] else 'fail'}")
        if lv["log_path"]:
            parts.append(f"log={lv['log_path']}")
        lines.append(f"Latest verification: {', '.join(parts)}")
        if lv["cmd"]:
            lines.append(f"  cmd: {lv['cmd']}")
        if lv["metrics"]:
            lines.append(f"  metrics: {json.dumps(lv['metrics'], sort_keys=True)}")
    if payload["reviews"]:
        lines.append("Reviews:")
        for r in payload["reviews"]:
            rf = f" ({r['review_file']})" if r["review_file"] else ""
            lines.append(
                f"  - round {r['round']}: {r['result']} by {r['reviewer']} [lens={r['lens']}]{rf}"
            )
    else:
        lines.append("Reviews: none")
    if payload["open_issues"]:
        lines.append("Linked open issues:")
        for iss in payload["open_issues"]:
            blk = "blocking" if iss["blocking"] else "non-blocking"
            lines.append(f"  - {iss['id']} ({iss['kind']}, {blk}): {iss['title']}")
    return "\n".join(lines)


def _collect_metrics_summary(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Build baseline + latest measured summary entries for all registered metrics."""
    baselines = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
    if not baselines:
        return []
    tasks = data.get("tasks", {})
    latest_vals: dict[str, tuple[str, float]] = {}
    for tid in sorted(tasks):
        t = tasks[tid]
        if not isinstance(t, dict):
            continue
        for v in t.get("verifications", []):
            if not isinstance(v, dict) or not isinstance(v.get("metrics"), dict):
                continue
            v_ts = str(v.get("timestamp") or "")
            for m_key, m_val in v["metrics"].items():
                if isinstance(m_val, (int, float)) and not isinstance(m_val, bool):
                    prev = latest_vals.get(m_key)
                    if prev is None or v_ts >= prev[0]:
                        latest_vals[m_key] = (v_ts, float(m_val))

    out: list[dict[str, Any]] = []
    for m_name in sorted(baselines):
        base = baselines[m_name]
        if not isinstance(base, dict):
            continue
        meas = latest_vals.get(m_name)
        latest_val: float | None = meas[1] if meas is not None else None
        if latest_val is None:
            status = "unmeasured"
        else:
            ok, _, _ = evaluate_metrics({m_name: latest_val}, baselines)
            status = "PASS" if ok else "FAIL"
        out.append(
            {
                "name": m_name,
                "min": base.get("min"),
                "max": base.get("max"),
                "unit": str(base.get("unit") or ""),
                "latest_value": latest_val,
                "status": status,
            }
        )
    return out


def _build_scope_view(data: dict[str, Any], target_mids: list[str]) -> dict[str, Any]:
    """Build compact project or milestone-scoped view dictionary."""
    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})
    issues: dict[str, Any] = data.get("issues", {})
    anchor = data.get("request_anchor") if isinstance(data.get("request_anchor"), dict) else {}
    wip_limits = data.get("wip_limits") if isinstance(data.get("wip_limits"), dict) else {}
    now = utc_now()

    target_set = set(target_mids)
    dropped_mids = {
        mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)
    }

    in_progress = sum(
        1
        for t in tasks.values()
        if isinstance(t, dict)
        and not is_task_inactive(t)
        and t.get("milestone") not in dropped_mids
        and t.get("status") == "in_progress"
    )
    in_review = sum(
        1
        for t in tasks.values()
        if isinstance(t, dict)
        and not is_task_inactive(t)
        and t.get("milestone") not in dropped_mids
        and t.get("status") == "in_review"
    )

    selected_ms = [
        {
            "id": mid,
            "title": milestones[mid].get("title"),
            "status": milestones[mid].get("status"),
            "active": bool(milestones[mid].get("active", False)),
            "needs_user_check": bool(milestones[mid].get("needs_user_check", False)),
            "confirm_before_activate": bool(
                milestones[mid].get("confirm_before_activate", False)
            ),
            "intent_confirmed": bool(milestones[mid].get("intent_confirmed", False)),
        }
        for mid in target_mids
        if isinstance(milestones.get(mid), dict)
    ]

    selected_tasks = [
        {
            "id": tid,
            "milestone": t.get("milestone"),
            "title": t.get("title"),
            "status": t.get("status"),
            "kind": t.get("kind", "feature"),
            "owner_worker": t.get("owner_worker"),
            "deps": list(t.get("deps") or []),
            "review_lenses": list(t.get("review_lenses") or []),
            "required_metrics": list(t.get("required_metrics") or []),
            "rejection_rounds": int(t.get("rejection_rounds", 0)),
            "needs_arch_challenge": bool(t.get("needs_arch_challenge", False)),
            "awaiting_user_decision": bool(t.get("awaiting_user_decision", False)),
        }
        for tid in sorted(tasks)
        if isinstance(tasks[tid], dict)
        and (t := tasks[tid]).get("milestone") in target_set
        and not is_task_inactive(t)
    ]

    active_workers = [
        {
            "name": wname,
            "tier": w.get("tier"),
            "parent": w.get("parent"),
            "role": w.get("role"),
            "model": w.get("model"),
            "workspace": w.get("workspace"),
            "milestone": w.get("milestone"),
        }
        for wname in sorted(workers)
        if isinstance(workers[wname], dict) and (w := workers[wname]).get("status") == "active"
    ]

    open_issues = [
        {
            "id": iid,
            "kind": item.get("kind"),
            "blocking": bool(item.get("blocking", False)),
            "milestone": item.get("milestone"),
            "scope": item.get("scope"),
            "owner": item.get("owner"),
            "title": item.get("title"),
        }
        for iid in sorted(issues)
        if isinstance(issues[iid], dict) and (item := issues[iid]).get("status") == "open"
    ]

    raw_cooldowns = data.get("vendor_cooldowns")
    active_cooldowns = (
        {
            vendor: {
                "until": cd.get("expires_at") or cd.get("until"),
                "reason": cd.get("reason"),
            }
            for vendor, cd in sorted(raw_cooldowns.items())
            if isinstance(cd, dict) and is_cooldown_active(cd, now)
        }
        if isinstance(raw_cooldowns, dict)
        else {}
    )

    core_goal = str(anchor.get("core_goal") or "").strip() if anchor.get("locked") else ""
    return {
        "project": str(data.get("project") or ""),
        "vcs": str(data.get("vcs") or "git"),
        "repo_dir": data.get("repo_dir"),
        "integrity_mode": str(data.get("integrity_mode") or "development"),
        "core_goal": core_goal,
        "milestones": selected_ms,
        "wip": {
            "in_progress": in_progress,
            "in_review": in_review,
            "limits": {
                "author": int(wip_limits.get("author", 3)),
                "review": int(wip_limits.get("review", 2)),
            },
        },
        "vendor_cooldowns": active_cooldowns,
        "tasks": selected_tasks,
        "active_workers": active_workers,
        "open_issues": open_issues,
        "metrics": _collect_metrics_summary(data),
    }


def _format_scope_text(payload: dict[str, Any]) -> str:
    """Format a project or milestone view payload as concise plain text."""
    wip = payload["wip"]
    lim = wip["limits"]
    lines = [
        f"Project: {payload['project']} (vcs={payload['vcs']}, mode={payload['integrity_mode']})",
        f"Repo: {payload['repo_dir'] or 'none'}",
        f"Core goal: {payload['core_goal'] or 'unlocked'}",
        f"WIP: in_progress {wip['in_progress']}/{lim['author']} | in_review {wip['in_review']}/{lim['review']}",
    ]
    if payload["vendor_cooldowns"]:
        cd_str = ", ".join(
            f"{v} until {info['until']}" for v, info in payload["vendor_cooldowns"].items()
        )
        lines.append(f"Cooldowns: {cd_str}")

    lines.append("")
    lines.append("Milestones:")
    if not payload["milestones"]:
        lines.append("  none")
    else:
        for ms in payload["milestones"]:
            lines.append(f"  - {ms['id']} [{ms['status']}]: {ms['title']}")

    lines.append("")
    lines.append("Tasks:")
    if not payload["tasks"]:
        lines.append("  none")
    else:
        for t in payload["tasks"]:
            deps = f" deps=[{', '.join(t['deps'])}]" if t["deps"] else ""
            lenses = f" lenses=[{', '.join(t['review_lenses'])}]" if t["review_lenses"] else ""
            lines.append(
                f"  - {t['id']} ({t['milestone']}) [{t['status']}] "
                f"{t['owner_worker']}: {t['title']}{deps}{lenses}"
            )
            if t.get("awaiting_user_decision"):
                lines.append(
                    f"    Awaiting user decision: yes ({t['id']} locked until coordinator unlock)"
                )

    lines.append("")
    lines.append("Active Workers:")
    if not payload["active_workers"]:
        lines.append("  none")
    else:
        for w in payload["active_workers"]:
            ms_part = f" ms={w['milestone']}" if w["milestone"] else ""
            lines.append(
                f"  - {w['name']} (t{w['tier']}, {w['role']}, {w['model']}, {w['workspace']}{ms_part})"
            )

    if payload["open_issues"]:
        lines.append("")
        lines.append("Open Issues:")
        for iss in payload["open_issues"]:
            blk = "blocking" if iss["blocking"] else "non-blocking"
            lines.append(f"  - {iss['id']} ({iss['kind']}, {blk}): {iss['title']}")

    if payload["metrics"]:
        lines.append("")
        lines.append("Metrics:")
        for m in payload["metrics"]:
            min_v, max_v = m.get("min"), m.get("max")
            if min_v is not None and max_v is not None:
                tgt = f"[{float(min_v):g}, {float(max_v):g}]"
            elif min_v is not None:
                tgt = f">= {float(min_v):g}"
            elif max_v is not None:
                tgt = f"<= {float(max_v):g}"
            else:
                tgt = "-"
            val_str = f"{m['latest_value']:g}" if m["latest_value"] is not None else "-"
            unit_part = f" {m['unit']}" if m["unit"] else ""
            lines.append(f"  - {m['name']}: {val_str}{unit_part} (bounds {tgt}{unit_part}) [{m['status']}]")

    return "\n".join(lines)


def cmd_view(args: argparse.Namespace, state_path: Path) -> int:
    """Display a compact read-only view of active milestones, one milestone, or one task."""
    task_id = str(getattr(args, "task", None) or "").strip() or None
    milestone_id = str(getattr(args, "milestone", None) or "").strip() or None
    as_json = bool(getattr(args, "json", False))

    if task_id and milestone_id:
        return err_exit("--task and --milestone cannot be used together.")

    with file_lock(state_path):
        data = load_schedule(state_path)

    if task_id:
        tasks = data.get("tasks", {})
        if task_id not in tasks:
            return err_exit(f"Task '{task_id}' not found.")
        payload = _build_task_view(data, task_id)
        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(_format_task_text(payload))
        return 0

    milestones = data.get("milestones", {})
    if milestone_id:
        if milestone_id not in milestones:
            return err_exit(f"Milestone '{milestone_id}' not found.")
        target_mids = [milestone_id]
    else:
        target_mids = sorted(
            mid
            for mid, m in milestones.items()
            if isinstance(m, dict) and not is_milestone_closed(m) and not is_milestone_dropped(m)
        )

    payload = _build_scope_view(data, target_mids)
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(_format_scope_text(payload))
    return 0
