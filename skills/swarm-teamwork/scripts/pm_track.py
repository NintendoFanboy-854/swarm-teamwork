#!/usr/bin/env python3
"""Project schedule, governance, verification ledger, and PROGRESS.md generator.

Uses Python 3.10+ standard library only with zero external dependencies.
Works on Windows PowerShell and POSIX shells.
"""

from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
from typing import Any


SCHEMA_VERSION = 1
WORKER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
RESERVED_WORKER_NAMES = {"all", "coordinator"}
VALID_TASK_STATUSES = (
    "todo",
    "in_progress",
    "in_review",
    "done",
    "blocked",
    "superseded",
    "cancelled",
)
RETIRED_TASK_STATUSES = {"superseded", "cancelled"}
VALID_WAVES = ("active", "future")
VALID_WORKSPACES = ("inherit", "share", "branch")
VALID_INTEGRITY_MODES = ("development", "demo", "benchmark")
VALID_RAID_KINDS = ("risk", "assumption", "issue", "dependency")
VALID_RAID_SEVERITIES = ("low", "medium", "high")
VALID_MILESTONE_STATUSES = ("planned", "active", "closed", "completed", "dropped")
CLOSED_MILESTONE_STATUSES = {"closed", "completed"}
DROPPED_MILESTONE_STATUSES = {"dropped"}
EPSILON = 1e-9


def utc_now() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_path(raw_path: str) -> str:
    """Normalize a file path to clean POSIX forward-slash relative form."""
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return ""
    normalized = posixpath.normpath(cleaned)
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized == ".":
        return ""
    return normalized


def parse_csv_list(raw: str | None, normalize_paths: bool = False) -> list[str]:
    """Parse a comma-separated string into a deduplicated ordered list."""
    if not raw:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        item = normalize_path(part) if normalize_paths else part.strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def is_valid_worker_name(name: str) -> bool:
    """Check swarm worker naming rules (lowercase, <=24 chars, not reserved)."""
    if not isinstance(name, str):
        return False
    if name in RESERVED_WORKER_NAMES or name.startswith("coordinator-"):
        return False
    return bool(WORKER_NAME_RE.match(name))


def sanitize_filename_part(value: str) -> str:
    """Sanitize a string for safe use as part of a log filename."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return cleaned or "item"


def load_schedule(path: Path) -> dict[str, Any]:
    """Load schedule.json from disk."""
    if not path.exists():
        raise FileNotFoundError(f"State file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"State file must contain a JSON object: {path}")
    data.setdefault("replan_log", [])
    return data


def save_schedule(path: Path, data: dict[str, Any]) -> None:
    """Write schedule.json atomically-ish with UTF-8 encoding."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, sort_keys=False) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def compute_pert(task: dict[str, Any]) -> tuple[float, float]:
    """Compute PERT expected duration E=(O+4M+P)/6 and std dev sigma=(P-O)/6."""
    opt = float(task.get("optimistic", 1.0))
    likely = float(task.get("likely", 2.0))
    pess = float(task.get("pessimistic", 3.0))
    expected = (opt + 4.0 * likely + pess) / 6.0
    sigma = (pess - opt) / 6.0
    return expected, sigma


def detect_cycles_kahn(
    task_ids: list[str], deps_map: dict[str, list[str]]
) -> tuple[list[str], list[str], list[str]]:
    """Run Kahn's topological sort and identify exact cycle nodes if cyclic.

    Returns (topo_order, cycle_nodes, blocked_downstream_nodes).
    """
    node_set = set(task_ids)
    in_degree: dict[str, int] = {tid: 0 for tid in task_ids}
    successors: dict[str, list[str]] = {tid: [] for tid in task_ids}

    for tid in task_ids:
        seen_deps: set[str] = set()
        for dep in deps_map.get(tid, []):
            if dep in node_set and dep not in seen_deps:
                seen_deps.add(dep)
                successors[dep].append(tid)
                in_degree[tid] += 1

    queue: deque[str] = deque(sorted(tid for tid, deg in in_degree.items() if deg == 0))
    topo_order: list[str] = []

    while queue:
        current = queue.popleft()
        topo_order.append(current)
        for nxt in sorted(successors[current]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(topo_order) == len(task_ids):
        return topo_order, [], []

    remaining = node_set - set(topo_order)
    # Prune nodes with out-degree 0 in the remaining subgraph to isolate exact cycle members.
    out_degree: dict[str, int] = {
        tid: sum(1 for s in successors[tid] if s in remaining) for tid in remaining
    }
    rev_edges: dict[str, list[str]] = {tid: [] for tid in remaining}
    for tid in remaining:
        for s in successors[tid]:
            if s in remaining:
                rev_edges[s].append(tid)

    prune_q: deque[str] = deque(sorted(tid for tid, deg in out_degree.items() if deg == 0))
    pruned: set[str] = set()
    while prune_q:
        node = prune_q.popleft()
        pruned.add(node)
        for prev in rev_edges[node]:
            if prev not in pruned:
                out_degree[prev] -= 1
                if out_degree[prev] == 0:
                    prune_q.append(prev)

    cycle_nodes = sorted(remaining - pruned)
    blocked_nodes = sorted(pruned)
    return topo_order, cycle_nodes, blocked_nodes


def check_task_done_requirements(data: dict[str, Any], task: dict[str, Any]) -> list[str]:
    """Verify binary 0/100 completion requirements for a task."""
    errors: list[str] = []
    tid = task.get("id", "<unknown>")
    owner = task.get("owner_worker", "")

    verifications = task.get("verifications", [])
    has_passing_verification = any(
        isinstance(v, dict)
        and v.get("exit_code") == 0
        and isinstance(v.get("log_sha256"), str)
        and len(v["log_sha256"].strip()) > 0
        for v in verifications
    )
    if not has_passing_verification:
        errors.append(
            f"Task '{tid}' lacks a passing verification run (exit_code == 0 with non-empty log_sha256)."
        )

    signoffs = task.get("signoffs", [])
    valid_pass_signoffs = [
        s
        for s in signoffs
        if isinstance(s, dict)
        and s.get("verdict") == "pass"
        and isinstance(s.get("verifier"), str)
        and s["verifier"].strip() != ""
        and s["verifier"] != owner
    ]
    latest_signoff = signoffs[-1] if signoffs else None
    latest_is_valid_pass = (
        isinstance(latest_signoff, dict)
        and latest_signoff.get("verdict") == "pass"
        and isinstance(latest_signoff.get("verifier"), str)
        and latest_signoff["verifier"].strip() != ""
        and latest_signoff["verifier"] != owner
    )
    if not valid_pass_signoffs:
        errors.append(
            f"Task '{tid}' lacks a passing independent verifier sign-off "
            f"(verifier must differ from owner_worker '{owner}')."
        )
    elif not latest_is_valid_pass:
        errors.append(
            f"Task '{tid}' latest sign-off is not a passing independent sign-off."
        )

    tasks = data.get("tasks", {})
    for dep_id in task.get("deps", []):
        dep_task = tasks.get(dep_id)
        if dep_task is None:
            errors.append(f"Task '{tid}' depends on missing task '{dep_id}'.")
        elif dep_task.get("status") != "done":
            errors.append(
                f"Task '{tid}' dependency '{dep_id}' is '{dep_task.get('status')}', not 'done'."
            )

    return errors


def is_milestone_closed(milestone: dict[str, Any]) -> bool:
    """Return True if a milestone is marked closed or completed."""
    status = str(milestone.get("status", "")).lower()
    return status in CLOSED_MILESTONE_STATUSES or bool(milestone.get("closed"))


def is_milestone_dropped(milestone: dict[str, Any]) -> bool:
    """Return True if a milestone is marked dropped."""
    status = str(milestone.get("status", "")).lower()
    return status in DROPPED_MILESTONE_STATUSES


def is_task_retired(task: dict[str, Any]) -> bool:
    """Return True if a task is superseded or cancelled."""
    return task.get("status") in RETIRED_TASK_STATUSES


def append_replan_log(
    data: dict[str, Any],
    action: str,
    target: str,
    detail: str,
    reason: str,
) -> dict[str, Any]:
    """Append a structured plan evolution entry to replan_log."""
    entry = {
        "timestamp": utc_now(),
        "action": action,
        "target": target,
        "detail": detail,
        "reason": reason,
    }
    data.setdefault("replan_log", []).append(entry)
    return entry


def validate_schedule(data: dict[str, Any]) -> list[str]:
    """Validate all schedule invariants and return a list of error strings."""
    errors: list[str] = []
    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})
    raid_items: dict[str, Any] = data.get("raid", {})

    dropped_milestones = {
        mid for mid, m in milestones.items() if is_milestone_dropped(m)
    }

    # (b) All task dependencies exist (and milestones exist); non-retired tasks cannot depend on retired tasks
    for tid in sorted(tasks):
        task = tasks[tid]
        ms_id = task.get("milestone")
        if ms_id not in milestones:
            errors.append(f"[deps] Task '{tid}' references unknown milestone '{ms_id}'.")
        task_retired = is_task_retired(task)
        for dep_id in task.get("deps", []):
            if dep_id not in tasks:
                errors.append(f"[deps] Task '{tid}' depends on missing task '{dep_id}'.")
            elif not task_retired and is_task_retired(tasks[dep_id]):
                errors.append(
                    f"[deps] Non-retired task '{tid}' depends on retired task '{dep_id}' "
                    f"(status '{tasks[dep_id].get('status')}')."
                )

    # (a) DAG acyclicity via Kahn's algorithm across non-retired tasks
    non_retired_ids = sorted(tid for tid, t in tasks.items() if not is_task_retired(t))
    non_retired_set = set(non_retired_ids)
    deps_map = {
        tid: [d for d in tasks[tid].get("deps", []) if d in non_retired_set]
        for tid in non_retired_ids
    }
    _, cycle_nodes, blocked_nodes = detect_cycles_kahn(non_retired_ids, deps_map)
    if cycle_nodes:
        msg = f"[dag] Cycle detected involving tasks: {', '.join(cycle_nodes)}."
        if blocked_nodes:
            msg += f" Downstream blocked tasks: {', '.join(blocked_nodes)}."
        errors.append(msg)

    # (c) Disjoint file ownership across all non-done, non-retired tasks
    file_owners: dict[str, list[str]] = {}
    for tid in sorted(tasks):
        task = tasks[tid]
        if task.get("status") == "done" or is_task_retired(task):
            continue
        for raw_file in task.get("files", []):
            norm = normalize_path(str(raw_file))
            if not norm:
                continue
            file_owners.setdefault(norm, []).append(tid)
    for norm_path in sorted(file_owners):
        owners = file_owners[norm_path]
        if len(owners) > 1:
            errors.append(
                f"[ownership] Overlapping non-done ownership for '{norm_path}': {', '.join(owners)}."
            )

    # (d) WIP counts (ignore retired tasks and dropped milestones)
    wip_author = int(data.get("wip_author", 3))
    wip_review = int(data.get("wip_review", 2))
    in_progress_tasks = sorted(
        tid
        for tid, t in tasks.items()
        if t.get("status") == "in_progress"
        and t.get("milestone") not in dropped_milestones
    )
    in_review_tasks = sorted(
        tid
        for tid, t in tasks.items()
        if t.get("status") == "in_review"
        and t.get("milestone") not in dropped_milestones
    )
    if len(in_progress_tasks) > wip_author:
        errors.append(
            f"[wip] Authoring WIP exceeded: {len(in_progress_tasks)}/{wip_author} "
            f"({', '.join(in_progress_tasks)})."
        )
    if len(in_review_tasks) > wip_review:
        errors.append(
            f"[wip] Review WIP exceeded: {len(in_review_tasks)}/{wip_review} "
            f"({', '.join(in_review_tasks)})."
        )

    # (e) Every done task satisfies binary 0/100 evidence, independent signoff, and done deps
    for tid in sorted(tasks):
        task = tasks[tid]
        if task.get("status") == "done":
            for done_err in check_task_done_requirements(data, task):
                errors.append(f"[binary-100] {done_err}")

    # (f) No closed/completed milestone has open high-severity RAID items, incomplete non-retired tasks, or active workers
    closed_milestones = {
        mid for mid, m in milestones.items() if is_milestone_closed(m)
    }
    inactive_milestones = closed_milestones | dropped_milestones
    for mid in sorted(closed_milestones):
        for rid in sorted(raid_items):
            item = raid_items[rid]
            if (
                item.get("milestone") == mid
                and item.get("status") == "open"
                and item.get("severity") == "high"
            ):
                errors.append(
                    f"[milestone] Closed milestone '{mid}' has open high-severity RAID item '{rid}': "
                    f"{item.get('title', '')}."
                )

        # Incomplete non-retired tasks inside closed milestone
        for tid in sorted(tasks):
            t = tasks[tid]
            if (
                t.get("milestone") == mid
                and t.get("status") != "done"
                and not is_task_retired(t)
            ):
                errors.append(
                    f"[milestone] Closed milestone '{mid}' has incomplete task '{tid}' "
                    f"(status '{t.get('status')}')."
                )

        # Active workers assigned to this closed milestone
        ms_task_owners = {
            t.get("owner_worker")
            for t in tasks.values()
            if t.get("milestone") == mid
            and not is_task_retired(t)
            and t.get("owner_worker")
        }
        other_active_task_owners = {
            t.get("owner_worker")
            for t in tasks.values()
            if t.get("milestone") not in inactive_milestones
            and t.get("status") != "done"
            and not is_task_retired(t)
            and t.get("owner_worker")
        }
        for wname in sorted(workers):
            worker = workers[wname]
            if worker.get("status") != "active":
                continue
            explicit_match = worker.get("milestone") == mid
            implicit_match = (
                worker.get("milestone") is None
                and wname in ms_task_owners
                and wname not in other_active_task_owners
            )
            if explicit_match or implicit_match:
                errors.append(
                    f"[milestone] Closed milestone '{mid}' still has active worker '{wname}' assigned."
                )

    # (g) Worker parent/tier tree validity and <=24 char names
    for wname in sorted(workers):
        worker = workers[wname]
        recorded_name = worker.get("name", wname)
        if recorded_name != wname:
            errors.append(
                f"[worker] Worker key '{wname}' does not match recorded name '{recorded_name}'."
            )
        if not is_valid_worker_name(recorded_name):
            errors.append(
                f"[worker] Invalid worker name '{recorded_name}': must match "
                "^[a-z0-9][a-z0-9_-]{0,23}$ (<=24 chars) and not be reserved."
            )
        tier = worker.get("tier")
        parent = worker.get("parent")
        if tier not in (1, 2, 3):
            errors.append(f"[worker] Worker '{wname}' has invalid tier '{tier}' (must be 1, 2, or 3).")
            continue
        if tier == 1:
            if parent != "coordinator":
                errors.append(
                    f"[worker] Tier 1 worker '{wname}' must have parent 'coordinator', got '{parent}'."
                )
        else:
            parent_worker = workers.get(parent)
            if parent_worker is None:
                errors.append(
                    f"[worker] Tier {tier} worker '{wname}' references missing parent '{parent}'."
                )
            else:
                if parent_worker.get("tier") != tier - 1:
                    errors.append(
                        f"[worker] Tier {tier} worker '{wname}' parent '{parent}' has tier "
                        f"{parent_worker.get('tier')}, expected {tier - 1}."
                    )
                if worker.get("status") == "active" and parent_worker.get("status") != "active":
                    errors.append(
                        f"[worker] Active worker '{wname}' has non-active parent '{parent}' "
                        f"(status '{parent_worker.get('status')}')."
                    )

    return errors


def compute_cpm(
    tasks: dict[str, Any], scope_ids: list[str]
) -> tuple[dict[str, dict[str, Any]], float, list[str]]:
    """Compute PERT and CPM metrics for scope_ids.

    Returns (metrics_by_task_id, project_duration, critical_path_ids).
    Raises ValueError if the scoped task graph contains a cycle.
    """
    scope_set = set(scope_ids)
    deps_map = {
        tid: [d for d in tasks[tid].get("deps", []) if d in scope_set]
        for tid in scope_ids
    }
    topo_order, cycle_nodes, _ = detect_cycles_kahn(sorted(scope_ids), deps_map)
    if cycle_nodes:
        raise ValueError(
            f"Cannot compute CPM because task graph contains a cycle: {', '.join(cycle_nodes)}."
        )

    pert_map: dict[str, tuple[float, float]] = {
        tid: compute_pert(tasks[tid]) for tid in scope_ids
    }
    successors: dict[str, list[str]] = {tid: [] for tid in scope_ids}
    for tid in scope_ids:
        for dep in deps_map[tid]:
            successors[dep].append(tid)

    es: dict[str, float] = {}
    ef: dict[str, float] = {}
    for tid in topo_order:
        es[tid] = max((ef[d] for d in deps_map[tid]), default=0.0)
        ef[tid] = es[tid] + pert_map[tid][0]

    project_duration = max((ef[tid] for tid in scope_ids), default=0.0)

    ls: dict[str, float] = {}
    lf: dict[str, float] = {}
    for tid in reversed(topo_order):
        lf[tid] = min((ls[s] for s in successors[tid]), default=project_duration)
        ls[tid] = lf[tid] - pert_map[tid][0]

    metrics: dict[str, dict[str, Any]] = {}
    critical_ids: list[str] = []
    for tid in topo_order:
        slack = ls[tid] - es[tid]
        if abs(slack) < EPSILON:
            slack = 0.0
        is_critical = slack <= EPSILON
        if is_critical:
            critical_ids.append(tid)
        metrics[tid] = {
            "expected": pert_map[tid][0],
            "sigma": pert_map[tid][1],
            "es": es[tid],
            "ef": ef[tid],
            "ls": ls[tid],
            "lf": lf[tid],
            "slack": slack,
            "critical": is_critical,
        }

    return metrics, project_duration, critical_ids


def mermaid_node_id(task_id: str) -> str:
    """Create a safe Mermaid node identifier from a task ID."""
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", task_id)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"N_{cleaned}"
    return cleaned


def escape_mermaid_label(text: str) -> str:
    """Escape text for use inside double-quoted Mermaid node labels."""
    return text.replace('"', "'").replace("\n", " ").replace("\r", " ").strip()


def escape_md_cell(text: str) -> str:
    """Escape pipes and newlines inside a Markdown table cell."""
    return text.replace("|", "\\|").replace("\n", " ").replace("\r", " ").strip()


def build_worker_tree_lines(workers: dict[str, Any]) -> list[str]:
    """Render an ASCII hierarchy tree rooted at coordinator."""
    children_map: dict[str, list[str]] = {}
    known_names = set(workers.keys()) | {"coordinator"}
    orphans: list[str] = []

    for wname in sorted(workers):
        parent = workers[wname].get("parent", "")
        if parent in known_names:
            children_map.setdefault(parent, []).append(wname)
        else:
            orphans.append(wname)

    lines: list[str] = ["coordinator (tier 0)"]

    def walk(parent_name: str, prefix: str) -> None:
        kids = sorted(children_map.get(parent_name, []))
        for idx, child_name in enumerate(kids):
            is_last = idx == len(kids) - 1
            branch = "`-- " if is_last else "|-- "
            w = workers[child_name]
            label = (
                f"{child_name} "
                f"[tier {w.get('tier')}, {w.get('role')}, {w.get('model')}, "
                f"{w.get('workspace')}, {w.get('status')}]"
            )
            lines.append(f"{prefix}{branch}{label}")
            next_prefix = prefix + ("    " if is_last else "|   ")
            walk(child_name, next_prefix)

    walk("coordinator", "")
    for orphan in sorted(orphans):
        w = workers[orphan]
        lines.append(
            f"(detached parent '{w.get('parent')}') -> {orphan} "
            f"[tier {w.get('tier')}, {w.get('role')}, {w.get('status')}]"
        )
    return lines


def render_progress_markdown(data: dict[str, Any]) -> str:
    """Generate the full PROGRESS.md document from schedule data."""
    project = data.get("project", "Unnamed Project")
    profile = data.get("profile", "unspecified")
    depth = data.get("depth", 1)
    integrity_mode = data.get("integrity_mode", "development")
    last_seq = data.get("last_milestone_seq", 0)
    wip_author = int(data.get("wip_author", 3))
    wip_review = int(data.get("wip_review", 2))

    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})
    raid_items: dict[str, Any] = data.get("raid", {})
    burnup_history: list[dict[str, Any]] = data.get("burnup_history", [])
    replan_log: list[dict[str, Any]] = data.get("replan_log", [])

    closed_milestones = {
        mid for mid, m in milestones.items() if is_milestone_closed(m)
    }
    dropped_milestones = {
        mid for mid, m in milestones.items() if is_milestone_dropped(m)
    }
    inactive_milestones = closed_milestones | dropped_milestones
    active_tasks = {
        tid: t for tid, t in tasks.items() if not is_task_retired(t)
    }
    retired_tasks_count = len(tasks) - len(active_tasks)

    in_progress_count = sum(
        1
        for t in active_tasks.values()
        if t.get("status") == "in_progress"
        and t.get("milestone") not in dropped_milestones
    )
    in_review_count = sum(
        1
        for t in active_tasks.values()
        if t.get("status") == "in_review"
        and t.get("milestone") not in dropped_milestones
    )
    total_tasks = len(active_tasks)
    done_tasks = sum(1 for t in active_tasks.values() if t.get("status") == "done")

    active_milestone_ids = [
        mid
        for mid in sorted(milestones)
        if milestones[mid].get("active")
        and not is_milestone_closed(milestones[mid])
        and not is_milestone_dropped(milestones[mid])
    ]
    if active_milestone_ids:
        scope_ids = sorted(
            tid for tid, t in active_tasks.items() if t.get("milestone") in active_milestone_ids
        )
        scope_label = ", ".join(
            f"{mid} ({milestones[mid].get('title', '')})" for mid in active_milestone_ids
        )
    else:
        scope_ids = sorted(
            tid
            for tid, t in active_tasks.items()
            if t.get("milestone") not in inactive_milestones
        )
        scope_label = (
            "Open milestones (none marked active)"
            if inactive_milestones
            else "All milestones (none marked active)"
        )

    cpm_metrics, project_duration, critical_ids = compute_cpm(tasks, scope_ids)
    cp_sigma = math.sqrt(
        sum(cpm_metrics[tid]["sigma"] ** 2 for tid in critical_ids)
    ) if critical_ids else 0.0

    lines: list[str] = []

    # 1. Project header
    lines.append(f"# Progress Report: {project}")
    lines.append("")
    lines.append("Auto-generated by `scripts/pm_track.py render`. Do not hand-edit this file.")
    lines.append("")
    lines.append("## 1. Project Overview")
    lines.append("")
    lines.append("| Field | Value |")
    lines.append("| :--- | :--- |")
    lines.append(f"| Project | {escape_md_cell(str(project))} |")
    lines.append(f"| Process Profile | {escape_md_cell(str(profile))} |")
    lines.append(f"| Hierarchy Depth | {depth} tier(s) |")
    lines.append(f"| Integrity Mode | `{integrity_mode}` |")
    lines.append(f"| Last Milestone Seq | `{last_seq}` |")
    lines.append(
        f"| WIP Status | Authoring `{in_progress_count}/{wip_author}` \\| Review `{in_review_count}/{wip_review}` |"
    )
    lines.append(f"| Overall Completion | `{done_tasks}/{total_tasks}` tasks at 100% |")
    lines.append(f"| Retired Tasks | `{retired_tasks_count}` (superseded or cancelled) |")
    lines.append(f"| Active Milestone Scope | {escape_md_cell(scope_label)} |")
    lines.append(
        f"| Critical Path Duration (PERT) | `{project_duration:.2f} +/- {cp_sigma:.2f}` |"
    )
    lines.append("")

    # 2. Mermaid flowchart LR task DAG with critical path styled
    lines.append("## 2. Task Dependency Graph (Active Milestone CPM)")
    lines.append("")
    lines.append("```mermaid")
    lines.append("flowchart LR")
    lines.append("  classDef critical fill:#fee2e2,stroke:#b91c1c,stroke-width:3px,color:#7f1d1d")
    lines.append("  classDef done fill:#dcfce7,stroke:#15803d,stroke-width:2px,color:#14532d")
    lines.append("  classDef normal fill:#f3f4f6,stroke:#4b5563,stroke-width:1px,color:#111827")

    if not scope_ids:
        lines.append('  EMPTY["No tasks in active milestone scope"]')
    else:
        scope_set = set(scope_ids)
        for tid in sorted(scope_ids, key=lambda x: (cpm_metrics[x]["es"], x)):
            t = tasks[tid]
            m = cpm_metrics[tid]
            nid = mermaid_node_id(tid)
            pct = "100%" if t.get("status") == "done" else "0%"
            title_safe = escape_mermaid_label(str(t.get("title", "")))
            label = f"{tid}: {title_safe} ({pct}, E={m['expected']:.1f})"
            lines.append(f'  {nid}["{label}"]')
        for tid in sorted(scope_ids):
            nid = mermaid_node_id(tid)
            for dep in tasks[tid].get("deps", []):
                if dep in scope_set:
                    lines.append(f"  {mermaid_node_id(dep)} --> {nid}")
        for tid in sorted(scope_ids):
            nid = mermaid_node_id(tid)
            if cpm_metrics[tid]["critical"]:
                lines.append(f"  class {nid} critical")
            elif tasks[tid].get("status") == "done":
                lines.append(f"  class {nid} done")
            else:
                lines.append(f"  class {nid} normal")

    lines.append("```")
    lines.append("")
    if critical_ids:
        lines.append(f"Critical path tasks: `{' -> '.join(critical_ids)}`.")
    else:
        lines.append("Critical path tasks: none.")
    lines.append("")

    # 3. Active-wave Markdown/ASCII schedule table
    lines.append("## 3. Active-Wave Schedule (PERT and CPM)")
    lines.append("")
    if not scope_ids:
        lines.append("No tasks in active milestone scope.")
    else:
        lines.append(
            "| Task | Milestone | Wave | Owner | Status | 0/100 | PERT (E +/- sigma) | ES | EF | LS | LF | Slack | Critical |"
        )
        lines.append(
            "| :--- | :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |"
        )
        ordered_scope = sorted(
            scope_ids,
            key=lambda x: (0 if tasks[x].get("wave") == "active" else 1, cpm_metrics[x]["es"], x),
        )
        for tid in ordered_scope:
            t = tasks[tid]
            m = cpm_metrics[tid]
            pct = "100%" if t.get("status") == "done" else "0%"
            crit_flag = "YES" if m["critical"] else "no"
            lines.append(
                f"| `{escape_md_cell(tid)}` "
                f"| `{escape_md_cell(str(t.get('milestone', '')))}` "
                f"| `{escape_md_cell(str(t.get('wave', 'active')))}` "
                f"| `{escape_md_cell(str(t.get('owner_worker', '')))}` "
                f"| `{escape_md_cell(str(t.get('status', 'todo')))}` "
                f"| {pct} "
                f"| {m['expected']:.2f} +/- {m['sigma']:.2f} "
                f"| {m['es']:.2f} "
                f"| {m['ef']:.2f} "
                f"| {m['ls']:.2f} "
                f"| {m['lf']:.2f} "
                f"| {m['slack']:.2f} "
                f"| {crit_flag} |"
            )
    if inactive_milestones:
        lines.append("")
        lines.append("### Closed / Dropped Milestones Summary")
        lines.append("")
        lines.append("| Milestone ID | Title | Status | Done Tasks | Retired Tasks |")
        lines.append("| :--- | :--- | :--- | :---: | :---: |")
        for mid in sorted(inactive_milestones):
            ms = milestones[mid]
            ms_done = sum(
                1
                for t in tasks.values()
                if t.get("milestone") == mid and t.get("status") == "done"
            )
            ms_retired = sum(
                1
                for t in tasks.values()
                if t.get("milestone") == mid and is_task_retired(t)
            )
            lines.append(
                f"| `{escape_md_cell(mid)}` "
                f"| {escape_md_cell(str(ms.get('title', '')))} "
                f"| `{escape_md_cell(str(ms.get('status', 'closed')))}` "
                f"| {ms_done} "
                f"| {ms_retired} |"
            )
    lines.append("")

    # 4. Mermaid xychart-beta burnup chart
    lines.append("## 4. Scope vs Completion Burnup")
    lines.append("")
    points = list(burnup_history)
    if not points:
        points = [
            {
                "seq": last_seq,
                "timestamp": utc_now(),
                "total_tasks": total_tasks,
                "done_tasks": done_tasks,
            }
        ]
    x_labels = [
        f'"seq-{p.get("seq", idx)}"' for idx, p in enumerate(points)
    ]
    scope_series = [int(p.get("total_tasks", 0)) for p in points]
    done_series = [int(p.get("done_tasks", 0)) for p in points]
    y_max = max(1, max(scope_series + done_series))

    lines.append("```mermaid")
    lines.append("xychart-beta")
    lines.append('  title "Scope vs Done Tasks Burnup"')
    lines.append(f"  x-axis [{', '.join(x_labels)}]")
    lines.append(f'  y-axis "Tasks" 0 --> {y_max}')
    lines.append(f"  line [{', '.join(str(v) for v in scope_series)}]")
    lines.append(f"  line [{', '.join(str(v) for v in done_series)}]")
    lines.append("```")
    lines.append("")
    lines.append("Series 1: Total scope tasks. Series 2: Completed (100%) tasks.")
    lines.append("")

    # 5. Worker hierarchy tree
    lines.append("## 5. Worker Hierarchy")
    lines.append("")
    lines.append("```text")
    lines.extend(build_worker_tree_lines(workers))
    lines.append("```")
    lines.append("")
    if not workers:
        lines.append("No workers registered.")
    else:
        lines.append("| Worker | Tier | Parent | Role | Model | Workspace | Status |")
        lines.append("| :--- | :---: | :--- | :--- | :--- | :--- | :--- |")
        for wname in sorted(workers, key=lambda n: (int(workers[n].get("tier", 9)), n)):
            w = workers[wname]
            lines.append(
                f"| `{escape_md_cell(wname)}` "
                f"| {w.get('tier')} "
                f"| `{escape_md_cell(str(w.get('parent', '')))}` "
                f"| {escape_md_cell(str(w.get('role', '')))} "
                f"| `{escape_md_cell(str(w.get('model', '')))}` "
                f"| `{escape_md_cell(str(w.get('workspace', '')))}` "
                f"| `{escape_md_cell(str(w.get('status', 'active')))}` |"
            )
    lines.append("")

    # 6. RAID register table
    lines.append("## 6. RAID Register")
    lines.append("")
    if not raid_items:
        lines.append("No RAID items recorded.")
    else:
        lines.append("| ID | Kind | Severity | Milestone | Owner | Status | Title | Resolution |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
        for rid in sorted(raid_items):
            r = raid_items[rid]
            ms_display = r.get("milestone") or "-"
            res_display = r.get("resolution") or "-"
            lines.append(
                f"| `{escape_md_cell(rid)}` "
                f"| `{escape_md_cell(str(r.get('kind', '')))}` "
                f"| `{escape_md_cell(str(r.get('severity', '')))}` "
                f"| `{escape_md_cell(str(ms_display))}` "
                f"| `{escape_md_cell(str(r.get('owner', '')))}` "
                f"| `{escape_md_cell(str(r.get('status', 'open')))}` "
                f"| {escape_md_cell(str(r.get('title', '')))} "
                f"| {escape_md_cell(str(res_display))} |"
            )
    lines.append("")

    # 7. Verification evidence ledger
    lines.append("## 7. Verification Evidence Ledger")
    lines.append("")
    ledger_task_ids = (
        sorted(
            tid
            for tid, t in tasks.items()
            if t.get("milestone") not in inactive_milestones
        )
        if inactive_milestones
        else sorted(tasks)
    )
    ledger_rows: list[str] = []
    for tid in ledger_task_ids:
        t = tasks[tid]
        verifications = t.get("verifications", [])
        signoffs = t.get("signoffs", [])
        rej_rounds = int(t.get("rejection_rounds", 0))

        if signoffs:
            last_s = signoffs[-1]
            signoff_text = (
                f"{last_s.get('verdict')} by {last_s.get('verifier')} "
                f"(round {last_s.get('round', len(signoffs))})"
            )
            if rej_rounds >= 3:
                signoff_text += f" [loop limit: {rej_rounds} rejections]"
        else:
            signoff_text = "none"

        if not verifications:
            ledger_rows.append(
                f"| `{escape_md_cell(tid)}` | - | - | - | - | {escape_md_cell(signoff_text)} |"
            )
        else:
            for v in verifications:
                sha_full = str(v.get("log_sha256", ""))
                sha_prefix = sha_full[:12] if sha_full else "-"
                ledger_rows.append(
                    f"| `{escape_md_cell(tid)}` "
                    f"| `{escape_md_cell(str(v.get('cmd', '')))}` "
                    f"| `{v.get('exit_code')}` "
                    f"| `{escape_md_cell(str(v.get('log_path', '-')))}` "
                    f"| `{escape_md_cell(sha_prefix)}` "
                    f"| {escape_md_cell(signoff_text)} |"
                )

    if not ledger_rows:
        if inactive_milestones:
            lines.append(
                "No open milestone tasks recorded. Closed or dropped milestones are summarized in Section 3."
            )
        else:
            lines.append("No tasks recorded.")
    else:
        lines.append("| Task | Command | Exit Code | Log Path | Log SHA-256 Prefix | Verifier Sign-Off |")
        lines.append("| :--- | :--- | :---: | :--- | :--- | :--- |")
        lines.extend(ledger_rows)
        if inactive_milestones:
            lines.append("")
            lines.append(
                "Historical tasks from closed or dropped milestones are omitted; see Closed / Dropped Milestones Summary in Section 3."
            )
    lines.append("")

    # 8. Plan evolution log
    lines.append("## 8. Plan Evolution Log")
    lines.append("")
    if not replan_log:
        lines.append("No plan changes recorded.")
    else:
        lines.append("| Timestamp | Action | Target | Change | Reason |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for entry in replan_log:
            lines.append(
                f"| `{escape_md_cell(str(entry.get('timestamp', '-')))}` "
                f"| `{escape_md_cell(str(entry.get('action', '-')))}` "
                f"| `{escape_md_cell(str(entry.get('target', '-')))}` "
                f"| {escape_md_cell(str(entry.get('detail', '-')))} "
                f"| {escape_md_cell(str(entry.get('reason', '-')))} |"
            )
    lines.append("")

    return "\n".join(lines)


# --- Subcommand handlers ---


def cmd_init(args: argparse.Namespace, state_path: Path) -> int:
    if args.wip_author < 1 or args.wip_review < 1:
        print("Error: --wip-author and --wip-review must be at least 1.", file=sys.stderr)
        return 1
    data: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "project": args.project,
        "profile": args.profile,
        "depth": args.depth,
        "wip_author": args.wip_author,
        "wip_review": args.wip_review,
        "integrity_mode": args.integrity_mode,
        "last_milestone_seq": 0,
        "milestones": {},
        "tasks": {},
        "workers": {},
        "raid": {},
        "burnup_history": [],
        "replan_log": [],
    }
    save_schedule(state_path, data)
    print(f"Initialized schedule at {state_path} for project '{args.project}'.")
    return 0


def cmd_add_milestone(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    milestones = data.setdefault("milestones", {})
    if args.id in milestones:
        print(f"Error: Milestone '{args.id}' already exists.", file=sys.stderr)
        return 1
    status = args.status if args.status else ("active" if args.active else "planned")
    active_flag = (
        bool(args.active)
        if status not in CLOSED_MILESTONE_STATUSES and status not in DROPPED_MILESTONE_STATUSES
        else False
    )
    if status == "active":
        active_flag = True
    milestones[args.id] = {
        "id": args.id,
        "title": args.title,
        "active": active_flag,
        "status": status,
    }
    save_schedule(state_path, data)
    print(f"Added milestone '{args.id}' ({status}).")
    return 0


def cmd_close_milestone(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    milestones = data.get("milestones", {})
    if args.id not in milestones:
        print(f"Error: Milestone '{args.id}' not found.", file=sys.stderr)
        return 1
    if is_milestone_dropped(milestones[args.id]):
        print(
            f"Error: Cannot close milestone '{args.id}' because it is already dropped.",
            file=sys.stderr,
        )
        return 1

    blockers: list[str] = []
    for rid, item in sorted(data.get("raid", {}).items()):
        if (
            item.get("milestone") == args.id
            and item.get("status") == "open"
            and item.get("severity") == "high"
        ):
            blockers.append(f"open high-severity RAID '{rid}'")

    tasks = data.get("tasks", {})
    for tid, t in sorted(tasks.items()):
        if (
            t.get("milestone") == args.id
            and t.get("status") != "done"
            and not is_task_retired(t)
        ):
            blockers.append(f"incomplete task '{tid}' ({t.get('status')})")

    ms_owners = {
        t.get("owner_worker")
        for t in tasks.values()
        if t.get("milestone") == args.id
        and not is_task_retired(t)
        and t.get("owner_worker")
    }
    for wname, worker in sorted(data.get("workers", {}).items()):
        if worker.get("status") == "active" and (
            worker.get("milestone") == args.id
            or (worker.get("milestone") is None and wname in ms_owners)
        ):
            blockers.append(f"active worker '{wname}'")

    if blockers and not args.force:
        print(
            f"Error: Cannot close milestone '{args.id}': {', '.join(blockers)}. "
            "Resolve them first or pass --force.",
            file=sys.stderr,
        )
        return 1

    milestones[args.id]["active"] = False
    milestones[args.id]["status"] = "closed"
    save_schedule(state_path, data)
    print(f"Closed milestone '{args.id}'.")
    return 0


def cmd_activate_milestone(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    milestones = data.get("milestones", {})
    if args.id not in milestones:
        print(f"Error: Milestone '{args.id}' not found.", file=sys.stderr)
        return 1

    ms = milestones[args.id]
    if is_milestone_closed(ms) or is_milestone_dropped(ms):
        print(
            f"Error: Cannot activate milestone '{args.id}' because its status is '{ms.get('status')}'.",
            file=sys.stderr,
        )
        return 1

    ms["active"] = True
    ms["status"] = "active"

    deactivated: list[str] = []
    if args.deactivate_others:
        for other_id, other_ms in sorted(milestones.items()):
            if other_id == args.id:
                continue
            if is_milestone_closed(other_ms) or is_milestone_dropped(other_ms):
                continue
            if other_ms.get("active") or other_ms.get("status") == "active":
                other_ms["active"] = False
                if other_ms.get("status") == "active":
                    other_ms["status"] = "planned"
                deactivated.append(other_id)

    detail = "active=True, status=active"
    if deactivated:
        detail += f"; deactivated {', '.join(deactivated)}"
    reason = args.reason.strip() if args.reason and args.reason.strip() else "milestone activation"
    append_replan_log(data, "activate-milestone", args.id, detail, reason)
    save_schedule(state_path, data)
    print(f"Activated milestone '{args.id}'.")
    return 0


def cmd_drop_milestone(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    milestones = data.get("milestones", {})
    if args.id not in milestones:
        print(f"Error: Milestone '{args.id}' not found.", file=sys.stderr)
        return 1

    reason = args.reason.strip()
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1

    ms = milestones[args.id]
    if is_milestone_closed(ms):
        print(
            f"Error: Cannot drop milestone '{args.id}' because it is already closed/completed "
            f"(status '{ms.get('status')}').",
            file=sys.stderr,
        )
        return 1
    if is_milestone_dropped(ms):
        print(f"Error: Milestone '{args.id}' is already dropped.", file=sys.stderr)
        return 1

    tasks = data.get("tasks", {})
    done_in_ms = sorted(
        tid
        for tid, t in tasks.items()
        if t.get("milestone") == args.id and t.get("status") == "done"
    )
    if done_in_ms:
        print(
            f"Error: Cannot drop milestone '{args.id}' because it contains done tasks: "
            f"{', '.join(done_in_ms)}.",
            file=sys.stderr,
        )
        return 1

    ms_non_retired_tasks = {
        tid: t
        for tid, t in tasks.items()
        if t.get("milestone") == args.id and not is_task_retired(t)
    }
    ms_non_retired_ids = set(ms_non_retired_tasks.keys())

    inactive_other_milestones = {
        mid
        for mid, m in milestones.items()
        if mid == args.id or is_milestone_closed(m) or is_milestone_dropped(m)
    }
    ms_owners = {
        t.get("owner_worker")
        for t in ms_non_retired_tasks.values()
        if t.get("owner_worker")
    }
    ms_in_flight_owners = {
        t.get("owner_worker")
        for t in ms_non_retired_tasks.values()
        if t.get("status") in ("in_progress", "in_review") and t.get("owner_worker")
    }
    other_active_task_owners = {
        t.get("owner_worker")
        for t in tasks.values()
        if t.get("milestone") not in inactive_other_milestones
        and t.get("status") != "done"
        and not is_task_retired(t)
        and t.get("owner_worker")
    }

    active_workers = sorted(
        wname
        for wname, w in data.get("workers", {}).items()
        if w.get("status") == "active"
        and (
            w.get("milestone") == args.id
            or wname in ms_in_flight_owners
            or (
                w.get("milestone") is None
                and wname in ms_owners
                and wname not in other_active_task_owners
            )
        )
    )
    if active_workers:
        print(
            f"Error: Cannot drop milestone '{args.id}' while active workers are assigned: "
            f"{', '.join(active_workers)}.",
            file=sys.stderr,
        )
        return 1

    external_dependents: dict[str, list[str]] = {}
    for tid, t in sorted(tasks.items()):
        if tid in ms_non_retired_ids or is_task_retired(t):
            continue
        hit_deps = [d for d in t.get("deps", []) if d in ms_non_retired_ids]
        if hit_deps:
            external_dependents[tid] = hit_deps

    if external_dependents and not args.detach_deps:
        details = ", ".join(
            f"{tid} (depends on {', '.join(deps)})"
            for tid, deps in external_dependents.items()
        )
        print(
            f"Error: Cannot drop milestone '{args.id}' because external non-retired tasks "
            f"depend on its tasks: {details}. Pass --detach-deps to detach them.",
            file=sys.stderr,
        )
        return 1

    now = utc_now()
    if external_dependents and args.detach_deps:
        for tid in external_dependents:
            tasks[tid]["deps"] = [
                d for d in tasks[tid].get("deps", []) if d not in ms_non_retired_ids
            ]
            tasks[tid]["updated_at"] = now

    cancelled_ids = sorted(ms_non_retired_ids)
    for tid in cancelled_ids:
        tasks[tid]["status"] = "cancelled"
        tasks[tid]["retired_reason"] = f"Milestone '{args.id}' dropped: {reason}"
        tasks[tid].setdefault("replaced_by", None)
        tasks[tid]["updated_at"] = now

    ms["active"] = False
    ms["status"] = "dropped"
    ms["dropped_reason"] = reason

    detail_parts = ["status -> dropped"]
    if cancelled_ids:
        detail_parts.append(f"cancelled tasks: {', '.join(cancelled_ids)}")
    if external_dependents:
        detail_parts.append(f"detached deps on: {', '.join(sorted(external_dependents))}")
    append_replan_log(data, "drop-milestone", args.id, "; ".join(detail_parts), reason)
    save_schedule(state_path, data)
    print(f"Dropped milestone '{args.id}' ({len(cancelled_ids)} task(s) cancelled).")
    return 0


def cmd_add_task(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    milestones = data.get("milestones", {})
    tasks = data.setdefault("tasks", {})
    if args.id in tasks:
        print(f"Error: Task '{args.id}' already exists.", file=sys.stderr)
        return 1
    if args.milestone not in milestones:
        print(f"Error: Milestone '{args.milestone}' does not exist.", file=sys.stderr)
        return 1
    target_ms = milestones[args.milestone]
    if is_milestone_closed(target_ms) or is_milestone_dropped(target_ms):
        print(
            f"Error: Cannot add task '{args.id}' to milestone '{args.milestone}' "
            f"because its status is '{target_ms.get('status')}'.",
            file=sys.stderr,
        )
        return 1
    if args.optimistic < 0 or args.likely < 0 or args.pessimistic < 0:
        print("Error: PERT estimates must be non-negative.", file=sys.stderr)
        return 1
    if not (args.optimistic <= args.likely <= args.pessimistic):
        print(
            "Error: PERT estimates must satisfy optimistic <= likely <= pessimistic.",
            file=sys.stderr,
        )
        return 1

    files = parse_csv_list(args.files, normalize_paths=True)
    deps = parse_csv_list(args.deps, normalize_paths=False)

    tasks[args.id] = {
        "id": args.id,
        "milestone": args.milestone,
        "title": args.title,
        "owner_worker": args.owner_worker,
        "files": files,
        "deps": deps,
        "optimistic": float(args.optimistic),
        "likely": float(args.likely),
        "pessimistic": float(args.pessimistic),
        "wave": args.wave,
        "status": "todo",
        "commit": None,
        "verifications": [],
        "signoffs": [],
        "rejection_rounds": 0,
        "created_at": utc_now(),
        "updated_at": utc_now(),
    }
    save_schedule(state_path, data)
    print(f"Added task '{args.id}' under milestone '{args.milestone}'.")
    return 0


def cmd_set_task_status(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    tasks = data.get("tasks", {})
    if args.id not in tasks:
        print(f"Error: Task '{args.id}' not found.", file=sys.stderr)
        return 1

    task = tasks[args.id]
    current_status = task.get("status", "todo")
    new_status = args.status

    if new_status in RETIRED_TASK_STATUSES:
        print(
            f"Error: Cannot set status '{new_status}' via set-task-status. "
            "Use 'supersede-task' so dependency checks and replan_log are enforced.",
            file=sys.stderr,
        )
        return 1

    if is_task_retired(task):
        print(
            f"Error: Cannot change status of retired task '{args.id}' "
            f"(status '{current_status}').",
            file=sys.stderr,
        )
        return 1

    if new_status == "in_progress" and current_status != "in_progress":
        wip_author = int(data.get("wip_author", 3))
        active_count = sum(1 for t in tasks.values() if t.get("status") == "in_progress")
        if active_count + 1 > wip_author:
            print(
                f"Error: Authoring WIP limit reached ({active_count}/{wip_author}). "
                f"Cannot move task '{args.id}' to 'in_progress'.",
                file=sys.stderr,
            )
            return 1

    if new_status == "in_review" and current_status != "in_review":
        wip_review = int(data.get("wip_review", 2))
        review_count = sum(1 for t in tasks.values() if t.get("status") == "in_review")
        if review_count + 1 > wip_review:
            print(
                f"Error: Review WIP limit reached ({review_count}/{wip_review}). "
                f"Cannot move task '{args.id}' to 'in_review'.",
                file=sys.stderr,
            )
            return 1

    if new_status == "done":
        done_errors = check_task_done_requirements(data, task)
        if done_errors:
            print(f"Error: Cannot transition task '{args.id}' to 'done':", file=sys.stderr)
            for err in done_errors:
                print(f"  - {err}", file=sys.stderr)
            return 1

    task["status"] = new_status
    if args.commit is not None:
        task["commit"] = args.commit
    task["updated_at"] = utc_now()
    save_schedule(state_path, data)
    print(f"Task '{args.id}' status set to '{new_status}'.")
    return 0


def cmd_update_task(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    milestones = data.get("milestones", {})
    tasks = data.get("tasks", {})
    if args.id not in tasks:
        print(f"Error: Task '{args.id}' not found.", file=sys.stderr)
        return 1

    task = tasks[args.id]
    current_status = task.get("status", "todo")
    if current_status == "done" or is_task_retired(task):
        print(
            f"Error: Cannot update task '{args.id}' because its status is '{current_status}'.",
            file=sys.stderr,
        )
        return 1

    if args.title is not None and not args.title.strip():
        print("Error: --title must be non-empty.", file=sys.stderr)
        return 1
    if args.owner_worker is not None and not args.owner_worker.strip():
        print("Error: --owner-worker must be non-empty.", file=sys.stderr)
        return 1

    new_milestone = args.milestone if args.milestone is not None else task.get("milestone")
    if args.milestone is not None:
        if new_milestone not in milestones:
            print(f"Error: Milestone '{new_milestone}' does not exist.", file=sys.stderr)
            return 1
        target_ms = milestones[new_milestone]
        if is_milestone_closed(target_ms) or is_milestone_dropped(target_ms):
            print(
                f"Error: Cannot move task '{args.id}' to milestone '{new_milestone}' "
                f"(status '{target_ms.get('status')}').",
                file=sys.stderr,
            )
            return 1

    new_opt = float(args.optimistic) if args.optimistic is not None else float(task.get("optimistic", 1.0))
    new_likely = float(args.likely) if args.likely is not None else float(task.get("likely", 2.0))
    new_pess = float(args.pessimistic) if args.pessimistic is not None else float(task.get("pessimistic", 3.0))
    if any(v is not None for v in (args.optimistic, args.likely, args.pessimistic)):
        if new_opt < 0 or new_likely < 0 or new_pess < 0:
            print("Error: PERT estimates must be non-negative.", file=sys.stderr)
            return 1
        if not (new_opt <= new_likely <= new_pess):
            print(
                "Error: PERT estimates must satisfy optimistic <= likely <= pessimistic.",
                file=sys.stderr,
            )
            return 1

    new_deps = (
        parse_csv_list(args.deps, normalize_paths=False)
        if args.deps is not None
        else list(task.get("deps", []))
    )
    if args.deps is not None:
        if args.id in new_deps:
            print(f"Error: Task '{args.id}' cannot depend on itself.", file=sys.stderr)
            return 1
        for dep_id in new_deps:
            if dep_id not in tasks:
                print(
                    f"Error: Dependency task '{dep_id}' does not exist.",
                    file=sys.stderr,
                )
                return 1
            if is_task_retired(tasks[dep_id]):
                print(
                    f"Error: Cannot depend on retired task '{dep_id}' "
                    f"(status '{tasks[dep_id].get('status')}').",
                    file=sys.stderr,
                )
                return 1

        non_retired_ids = sorted(tid for tid, t in tasks.items() if not is_task_retired(t))
        non_retired_set = set(non_retired_ids)
        candidate_deps_map = {
            tid: (
                [d for d in new_deps if d in non_retired_set]
                if tid == args.id
                else [d for d in tasks[tid].get("deps", []) if d in non_retired_set]
            )
            for tid in non_retired_ids
        }
        _, cycle_nodes, _ = detect_cycles_kahn(non_retired_ids, candidate_deps_map)
        if cycle_nodes:
            print(
                f"Error: Updating dependencies on '{args.id}' introduces a DAG cycle "
                f"involving: {', '.join(cycle_nodes)}.",
                file=sys.stderr,
            )
            return 1

    new_files = (
        parse_csv_list(args.files, normalize_paths=True)
        if args.files is not None
        else list(task.get("files", []))
    )
    if args.files is not None:
        other_file_owners: dict[str, list[str]] = {}
        for tid, other in sorted(tasks.items()):
            if tid == args.id:
                continue
            if other.get("status") == "done" or is_task_retired(other):
                continue
            for raw_file in other.get("files", []):
                norm = normalize_path(str(raw_file))
                if norm:
                    other_file_owners.setdefault(norm, []).append(tid)
        overlaps = [
            f"'{path_str}' (owned by {', '.join(other_file_owners[path_str])})"
            for path_str in new_files
            if path_str in other_file_owners
        ]
        if overlaps:
            print(
                f"Error: File ownership overlap for task '{args.id}': {'; '.join(overlaps)}.",
                file=sys.stderr,
            )
            return 1

    changes: list[str] = []
    if args.title is not None and args.title != task.get("title"):
        changes.append(f"title: {task.get('title')} -> {args.title}")
        task["title"] = args.title
    if args.milestone is not None and new_milestone != task.get("milestone"):
        changes.append(f"milestone: {task.get('milestone')} -> {new_milestone}")
        task["milestone"] = new_milestone
    if args.owner_worker is not None and args.owner_worker != task.get("owner_worker"):
        changes.append(f"owner_worker: {task.get('owner_worker')} -> {args.owner_worker}")
        task["owner_worker"] = args.owner_worker
    if args.files is not None and new_files != task.get("files", []):
        changes.append(f"files: {task.get('files', [])} -> {new_files}")
        task["files"] = new_files
    if args.deps is not None and new_deps != task.get("deps", []):
        changes.append(f"deps: {task.get('deps', [])} -> {new_deps}")
        task["deps"] = new_deps
    if args.optimistic is not None and new_opt != float(task.get("optimistic", 1.0)):
        changes.append(f"optimistic: {task.get('optimistic')} -> {new_opt}")
        task["optimistic"] = new_opt
    if args.likely is not None and new_likely != float(task.get("likely", 2.0)):
        changes.append(f"likely: {task.get('likely')} -> {new_likely}")
        task["likely"] = new_likely
    if args.pessimistic is not None and new_pess != float(task.get("pessimistic", 3.0)):
        changes.append(f"pessimistic: {task.get('pessimistic')} -> {new_pess}")
        task["pessimistic"] = new_pess
    if args.wave is not None and args.wave != task.get("wave"):
        changes.append(f"wave: {task.get('wave')} -> {args.wave}")
        task["wave"] = args.wave

    task["updated_at"] = utc_now()
    detail = "; ".join(changes) if changes else "no field changes"
    reason = args.reason.strip() if args.reason and args.reason.strip() else "plan update"
    append_replan_log(data, "update-task", args.id, detail, reason)
    save_schedule(state_path, data)
    print(f"Updated task '{args.id}': {detail}.")
    return 0


def cmd_supersede_task(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    tasks = data.get("tasks", {})
    if args.id not in tasks:
        print(f"Error: Task '{args.id}' not found.", file=sys.stderr)
        return 1

    reason = args.reason.strip()
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1

    task = tasks[args.id]
    current_status = task.get("status", "todo")
    if current_status == "done":
        print(
            f"Error: Cannot retire task '{args.id}' because it is already 'done'.",
            file=sys.stderr,
        )
        return 1
    if is_task_retired(task):
        print(
            f"Error: Task '{args.id}' is already retired (status '{current_status}').",
            file=sys.stderr,
        )
        return 1

    if args.rewire_deps and args.detach_deps:
        print(
            "Error: --rewire-deps and --detach-deps cannot be used together.",
            file=sys.stderr,
        )
        return 1
    if args.rewire_deps and not args.replaced_by:
        print(
            "Error: --rewire-deps requires --replaced-by.",
            file=sys.stderr,
        )
        return 1

    if args.replaced_by is not None:
        if args.replaced_by == args.id:
            print(
                f"Error: Task '{args.id}' cannot be replaced by itself.",
                file=sys.stderr,
            )
            return 1
        if args.replaced_by not in tasks:
            print(
                f"Error: Replacement task '{args.replaced_by}' does not exist.",
                file=sys.stderr,
            )
            return 1
        if is_task_retired(tasks[args.replaced_by]):
            print(
                f"Error: Replacement task '{args.replaced_by}' is retired "
                f"(status '{tasks[args.replaced_by].get('status')}').",
                file=sys.stderr,
            )
            return 1

    downstream = sorted(
        tid
        for tid, t in tasks.items()
        if tid != args.id
        and not is_task_retired(t)
        and args.id in t.get("deps", [])
    )

    rewired_map: dict[str, list[str]] = {}
    if args.rewire_deps and args.replaced_by:
        for tid in downstream:
            new_dep_list: list[str] = []
            seen: set[str] = set()
            for d in tasks[tid].get("deps", []):
                mapped = args.replaced_by if d == args.id else d
                if mapped not in seen:
                    seen.add(mapped)
                    new_dep_list.append(mapped)
            rewired_map[tid] = new_dep_list

        remaining_ids = sorted(
            tid for tid, t in tasks.items() if tid != args.id and not is_task_retired(t)
        )
        remaining_set = set(remaining_ids)
        candidate_deps_map = {
            tid: [
                d
                for d in (rewired_map[tid] if tid in rewired_map else tasks[tid].get("deps", []))
                if d in remaining_set
            ]
            for tid in remaining_ids
        }
        _, cycle_nodes, _ = detect_cycles_kahn(remaining_ids, candidate_deps_map)
        if cycle_nodes:
            print(
                f"Error: Rewiring dependencies from '{args.id}' to '{args.replaced_by}' "
                f"introduces a DAG cycle involving: {', '.join(cycle_nodes)}.",
                file=sys.stderr,
            )
            return 1
    elif args.detach_deps:
        for tid in downstream:
            rewired_map[tid] = [d for d in tasks[tid].get("deps", []) if d != args.id]
    elif downstream:
        print(
            f"Error: Cannot retire task '{args.id}' because non-retired downstream task(s) "
            f"depend on it: {', '.join(downstream)}. Pass --rewire-deps with --replaced-by, "
            "or pass --detach-deps.",
            file=sys.stderr,
        )
        return 1

    now = utc_now()
    for tid, updated_deps in rewired_map.items():
        tasks[tid]["deps"] = updated_deps
        tasks[tid]["updated_at"] = now

    task["status"] = args.status
    task["retired_reason"] = reason
    task["replaced_by"] = args.replaced_by
    task["updated_at"] = now

    detail_parts = [f"status -> {args.status}"]
    if args.replaced_by:
        detail_parts.append(f"replaced_by={args.replaced_by}")
    if downstream and args.rewire_deps:
        detail_parts.append(f"rewired deps on {', '.join(downstream)}")
    elif downstream and args.detach_deps:
        detail_parts.append(f"detached deps on {', '.join(downstream)}")
    append_replan_log(data, "supersede-task", args.id, "; ".join(detail_parts), reason)
    save_schedule(state_path, data)
    print(f"Marked task '{args.id}' as '{args.status}'.")
    return 0


def cmd_set_profile(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    new_profile = args.profile.strip()
    reason = args.reason.strip()
    if not new_profile:
        print("Error: --profile must be non-empty.", file=sys.stderr)
        return 1
    if not reason:
        print("Error: --reason must be non-empty.", file=sys.stderr)
        return 1

    old_profile = str(data.get("profile", ""))
    data["profile"] = new_profile
    append_replan_log(
        data,
        "set-profile",
        "project",
        f"{old_profile} -> {new_profile}",
        reason,
    )
    save_schedule(state_path, data)
    print(f"Updated project profile: '{old_profile}' -> '{new_profile}'.")
    return 0


def cmd_run_verify(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    tasks = data.get("tasks", {})
    if args.task not in tasks:
        print(f"Error: Task '{args.task}' not found.", file=sys.stderr)
        return 1

    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_filename = f"{sanitize_filename_part(args.task)}-{sanitize_filename_part(args.label)}.log"
    log_file = log_dir / log_filename

    cwd = args.cwd if args.cwd else None
    proc = subprocess.run(
        args.cmd,
        shell=True,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    raw_output = proc.stdout or b""
    with log_file.open("wb") as handle:
        handle.write(raw_output)

    log_sha256 = hashlib.sha256(raw_output).hexdigest()
    record = {
        "label": args.label,
        "cmd": args.cmd,
        "exit_code": int(proc.returncode),
        "log_path": log_file.as_posix(),
        "log_sha256": log_sha256,
        "timestamp": utc_now(),
    }
    tasks[args.task].setdefault("verifications", []).append(record)
    tasks[args.task]["updated_at"] = utc_now()
    save_schedule(state_path, data)

    summary = {"task": args.task, **record}
    print(json.dumps(summary, indent=2))
    return int(proc.returncode)


def cmd_record_signoff(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    tasks = data.get("tasks", {})
    if args.task not in tasks:
        print(f"Error: Task '{args.task}' not found.", file=sys.stderr)
        return 1

    task = tasks[args.task]
    verifier = args.verifier.strip()
    if not verifier:
        print("Error: --verifier must be non-empty.", file=sys.stderr)
        return 1
    if verifier == task.get("owner_worker"):
        print(
            f"Error: Self-signoff rejected for task '{args.task}'. "
            f"Verifier '{verifier}' matches owner_worker.",
            file=sys.stderr,
        )
        return 1

    signoffs = task.setdefault("signoffs", [])
    round_num = args.round if args.round is not None else len(signoffs) + 1
    review_path = normalize_path(args.review_file) if args.review_file else None

    entry = {
        "verifier": verifier,
        "verdict": args.verdict,
        "review_file": review_path,
        "round": int(round_num),
        "timestamp": utc_now(),
    }
    signoffs.append(entry)

    if args.verdict == "fail":
        task["rejection_rounds"] = int(task.get("rejection_rounds", 0)) + 1
    else:
        task["rejection_rounds"] = 0

    task["updated_at"] = utc_now()
    save_schedule(state_path, data)

    rej = int(task["rejection_rounds"])
    loop_breaker = rej >= 3
    result = {
        "task": args.task,
        "verifier": verifier,
        "verdict": args.verdict,
        "round": int(round_num),
        "consecutive_rejection_rounds": rej,
        "loop_breaker_triggered": loop_breaker,
    }
    print(json.dumps(result, indent=2))
    if loop_breaker:
        print(
            f"WARNING: Task '{args.task}' reached {rej} consecutive rejection rounds. "
            "Stop the author-verifier loop and diagnose root cause before retrying.",
            file=sys.stderr,
        )
    return 0


def cmd_add_worker(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    workers = data.setdefault("workers", {})

    if not is_valid_worker_name(args.name):
        print(
            f"Error: Invalid worker name '{args.name}'. "
            "Must match ^[a-z0-9][a-z0-9_-]{0,23}$ (<=24 chars) and not be reserved.",
            file=sys.stderr,
        )
        return 1

    if args.name in workers:
        print(f"Error: Worker '{args.name}' already exists.", file=sys.stderr)
        return 1

    if args.tier not in (1, 2, 3):
        print("Error: --tier must be 1, 2, or 3.", file=sys.stderr)
        return 1

    if args.tier == 1:
        if args.parent != "coordinator":
            print(
                f"Error: Tier 1 worker '{args.name}' must have --parent coordinator.",
                file=sys.stderr,
            )
            return 1
    else:
        parent_worker = workers.get(args.parent)
        if parent_worker is None or parent_worker.get("status") != "active":
            print(
                f"Error: Tier {args.tier} worker '{args.name}' requires an existing active parent "
                f"worker at tier {args.tier - 1}; '{args.parent}' is missing or inactive.",
                file=sys.stderr,
            )
            return 1
        if parent_worker.get("tier") != args.tier - 1:
            print(
                f"Error: Parent '{args.parent}' is tier {parent_worker.get('tier')}, "
                f"expected tier {args.tier - 1} for tier {args.tier} worker '{args.name}'.",
                file=sys.stderr,
            )
            return 1

    if args.milestone and args.milestone not in data.get("milestones", {}):
        print(f"Error: Milestone '{args.milestone}' does not exist.", file=sys.stderr)
        return 1

    workers[args.name] = {
        "name": args.name,
        "parent": args.parent,
        "tier": int(args.tier),
        "role": args.role,
        "model": args.model,
        "workspace": args.workspace,
        "milestone": args.milestone,
        "status": "active",
        "added_at": utc_now(),
        "killed_at": None,
    }
    save_schedule(state_path, data)
    print(f"Added worker '{args.name}' (tier {args.tier}, parent '{args.parent}').")
    return 0


def cmd_kill_worker(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    workers = data.get("workers", {})
    if args.name not in workers:
        print(f"Error: Worker '{args.name}' not found.", file=sys.stderr)
        return 1

    worker = workers[args.name]
    if worker.get("status") == "killed":
        print(f"Worker '{args.name}' is already killed.")
        return 0

    active_children = sorted(
        wname
        for wname, w in workers.items()
        if w.get("status") == "active" and w.get("parent") == args.name
    )
    if active_children and not args.force:
        print(
            f"Error: Cannot kill worker '{args.name}' while active child workers exist: "
            f"{', '.join(active_children)}. Kill child workers first or pass --force.",
            file=sys.stderr,
        )
        return 1

    worker["status"] = "killed"
    worker["killed_at"] = utc_now()
    save_schedule(state_path, data)
    if active_children:
        print(
            f"Force-killed worker '{args.name}'. Remaining active child workers requiring "
            f"coordinator cleanup: {', '.join(active_children)}."
        )
    else:
        print(f"Killed worker '{args.name}'.")
    return 0


def cmd_add_raid(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    raid = data.setdefault("raid", {})
    if args.id in raid:
        print(f"Error: RAID item '{args.id}' already exists.", file=sys.stderr)
        return 1
    if args.milestone and args.milestone not in data.get("milestones", {}):
        print(f"Error: Milestone '{args.milestone}' does not exist.", file=sys.stderr)
        return 1

    raid[args.id] = {
        "id": args.id,
        "kind": args.kind,
        "severity": args.severity,
        "title": args.title,
        "owner": args.owner,
        "milestone": args.milestone,
        "status": "open",
        "resolution": None,
        "created_at": utc_now(),
        "closed_at": None,
    }
    save_schedule(state_path, data)
    print(f"Added RAID item '{args.id}' ({args.kind}/{args.severity}).")
    return 0


def cmd_close_raid(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    raid = data.get("raid", {})
    if args.id not in raid:
        print(f"Error: RAID item '{args.id}' not found.", file=sys.stderr)
        return 1
    raid[args.id]["status"] = "closed"
    raid[args.id]["resolution"] = args.resolution
    raid[args.id]["closed_at"] = utc_now()
    save_schedule(state_path, data)
    print(f"Closed RAID item '{args.id}'.")
    return 0


def cmd_set_seq(args: argparse.Namespace, state_path: Path) -> int:
    if args.seq < 0:
        print("Error: --seq must be non-negative.", file=sys.stderr)
        return 1
    data = load_schedule(state_path)
    data["last_milestone_seq"] = int(args.seq)
    tasks = data.get("tasks", {})
    active_tasks = [t for t in tasks.values() if not is_task_retired(t)]
    snapshot = {
        "seq": int(args.seq),
        "timestamp": utc_now(),
        "total_tasks": len(active_tasks),
        "done_tasks": sum(1 for t in active_tasks if t.get("status") == "done"),
    }
    data.setdefault("burnup_history", []).append(snapshot)
    save_schedule(state_path, data)
    print(json.dumps(snapshot, indent=2))
    return 0


def cmd_validate(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    errors = validate_schedule(data)
    if errors:
        print(f"Validation failed with {len(errors)} error(s):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print("OK: All validation checks passed.")
    return 0


def cmd_render(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    try:
        markdown = render_progress_markdown(data)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(markdown)
    print(f"Rendered progress report to {out_path}.")
    return 0


def is_unsafe_root_dir(path: Path) -> bool:
    """Return True if path resolves to filesystem root or a drive root."""
    resolved = path.resolve()
    return resolved == resolved.parent or len(resolved.parts) <= 1


def is_strictly_within(candidate: Path, parent_dir: Path) -> bool:
    """Return True if candidate resolves strictly inside parent_dir."""
    try:
        resolved_parent = parent_dir.resolve()
        resolved_candidate = candidate.resolve()
    except OSError:
        return False
    return (
        resolved_candidate != resolved_parent
        and resolved_candidate.is_relative_to(resolved_parent)
    )


def cmd_gc(args: argparse.Namespace, state_path: Path) -> int:
    raw_dir = str(args.artifact_dir).strip()
    if not raw_dir:
        print("Error: --artifact-dir must be non-empty.", file=sys.stderr)
        return 1

    artifact_dir = Path(raw_dir)
    if not artifact_dir.exists() or not artifact_dir.is_dir():
        print(
            f"Error: Artifact directory does not exist or is not a directory: {artifact_dir}",
            file=sys.stderr,
        )
        return 1
    if is_unsafe_root_dir(artifact_dir):
        print(
            f"Error: Refusing to run gc on filesystem or drive root: {artifact_dir.resolve()}",
            file=sys.stderr,
        )
        return 1

    data = load_schedule(state_path)
    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})

    patches_dir = artifact_dir / "patches"
    briefs_dir = artifact_dir / "briefs"
    reviews_dir = artifact_dir / "reviews"
    logs_dir = artifact_dir / "logs"
    tmp_dir = artifact_dir / "tmp"
    archive_dir = artifact_dir / "archive"

    gc_task_statuses = {"done"} | RETIRED_TASK_STATUSES
    removed_files: list[Path] = []
    removed_dirs: list[Path] = []
    seen_removed: set[str] = set()

    def queue_file(path: Path, expected_parent: Path) -> None:
        if path.exists() and (path.is_file() or path.is_symlink()):
            if not is_strictly_within(path, expected_parent):
                return
            key = path.resolve().as_posix()
            if key not in seen_removed:
                seen_removed.add(key)
                removed_files.append(path)

    for tid in sorted(tasks):
        task = tasks[tid]
        if task.get("status") not in gc_task_statuses:
            continue
        safe_tid = sanitize_filename_part(tid)
        if patches_dir.is_dir():
            queue_file(patches_dir / f"{safe_tid}.patch", patches_dir)
        if briefs_dir.is_dir():
            queue_file(briefs_dir / f"{safe_tid}.md", briefs_dir)
        if reviews_dir.is_dir():
            for rev_file in sorted(reviews_dir.glob(f"{safe_tid}-r*.md")):
                queue_file(rev_file, reviews_dir)

    for wname in sorted(workers):
        worker = workers[wname]
        if worker.get("status") != "killed":
            continue
        safe_worker = sanitize_filename_part(wname)
        if tmp_dir.is_dir():
            worker_tmp = tmp_dir / safe_worker
            if (
                worker_tmp.exists()
                and worker_tmp.is_dir()
                and not worker_tmp.is_symlink()
                and is_strictly_within(worker_tmp, tmp_dir)
            ):
                key = worker_tmp.resolve().as_posix()
                if key not in seen_removed:
                    seen_removed.add(key)
                    removed_dirs.append(worker_tmp)

    archive_moves: list[tuple[Path, Path]] = []
    seen_archived_src: set[str] = set()
    if args.archive_closed_milestones and logs_dir.is_dir():
        inactive_ms = {
            mid
            for mid, m in milestones.items()
            if is_milestone_closed(m) or is_milestone_dropped(m)
        }
        for tid in sorted(tasks):
            task = tasks[tid]
            ms_id = str(task.get("milestone", ""))
            if ms_id not in inactive_ms:
                continue
            safe_tid = sanitize_filename_part(tid)
            safe_ms = sanitize_filename_part(ms_id)
            dest_dir = archive_dir / safe_ms / "logs"
            for log_file in sorted(logs_dir.glob(f"{safe_tid}-*.log")):
                if not (log_file.is_file() and not log_file.is_symlink()):
                    continue
                if not is_strictly_within(log_file, logs_dir):
                    continue
                dest_file = dest_dir / log_file.name
                if not is_strictly_within(dest_file, archive_dir):
                    continue
                src_key = log_file.resolve().as_posix()
                if src_key not in seen_archived_src:
                    seen_archived_src.add(src_key)
                    archive_moves.append((log_file, dest_file))

    removed_out = [p.as_posix() for p in removed_files] + [p.as_posix() for p in removed_dirs]
    archived_out = [dst.as_posix() for _, dst in archive_moves]

    if not args.dry_run:
        for fpath in removed_files:
            fpath.unlink()
        for dpath in removed_dirs:
            shutil.rmtree(dpath)
        for src, dst in archive_moves:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        append_replan_log(
            data,
            action="gc",
            target=artifact_dir.as_posix(),
            detail=f"removed {len(removed_out)} item(s), archived {len(archived_out)} log(s)",
            reason="artifact garbage collection",
        )
        save_schedule(state_path, data)

    payload = {
        "dry_run": bool(args.dry_run),
        "removed": removed_out,
        "archived": archived_out,
    }
    print(json.dumps(payload, indent=2))
    return 0


def compute_model_stats(data: dict[str, Any]) -> dict[str, dict[str, int]]:
    """Join tasks with workers to compute per-model empirical statistics."""
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})
    stats: dict[str, dict[str, int]] = {}

    for tid in sorted(tasks):
        task = tasks[tid]
        owner = str(task.get("owner_worker", "")).strip()
        worker = workers.get(owner) if owner else None
        raw_model = worker.get("model") if isinstance(worker, dict) else None
        model_id = str(raw_model).strip() if raw_model else "unknown"

        entry = stats.setdefault(
            model_id,
            {
                "tasks_total": 0,
                "tasks_done": 0,
                "first_pass_done": 0,
                "total_rejection_rounds": 0,
                "verify_runs": 0,
                "verify_failures": 0,
            },
        )
        entry["tasks_total"] += 1

        fail_signoffs = sum(
            1
            for s in task.get("signoffs", [])
            if isinstance(s, dict) and s.get("verdict") == "fail"
        )
        recorded_rej = int(task.get("rejection_rounds", 0))
        task_rejections = max(fail_signoffs, recorded_rej)
        entry["total_rejection_rounds"] += task_rejections

        if task.get("status") == "done":
            entry["tasks_done"] += 1
            if task_rejections == 0:
                entry["first_pass_done"] += 1

        for v in task.get("verifications", []):
            if not isinstance(v, dict):
                continue
            entry["verify_runs"] += 1
            if v.get("exit_code") != 0:
                entry["verify_failures"] += 1

    return {k: stats[k] for k in sorted(stats)}


def cmd_model_stats(args: argparse.Namespace, state_path: Path) -> int:
    data = load_schedule(state_path)
    stats = compute_model_stats(data)
    catalog_updated: list[str] = []
    unmatched_models: list[str] = []

    if args.catalog:
        catalog_path = Path(args.catalog)
        if catalog_path.exists():
            try:
                with catalog_path.open("r", encoding="utf-8") as handle:
                    catalog = json.load(handle)
            except json.JSONDecodeError as exc:
                print(f"Error: Invalid JSON in catalog {catalog_path}: {exc}", file=sys.stderr)
                return 1
            if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), dict):
                print(
                    f"Error: Catalog {catalog_path} must be a JSON object with a 'models' object.",
                    file=sys.stderr,
                )
                return 1

            now = utc_now()
            catalog_models = catalog["models"]
            for model_id, summary in stats.items():
                if model_id in catalog_models and isinstance(catalog_models[model_id], dict):
                    catalog_models[model_id]["local_stats"] = {
                        **summary,
                        "updated_at": now,
                    }
                    catalog_updated.append(model_id)
                else:
                    unmatched_models.append(model_id)

            text = json.dumps(catalog, indent=2, sort_keys=False) + "\n"
            with catalog_path.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)

    if args.format == "markdown":
        lines: list[str] = ["## Model Empirical Statistics", ""]
        if not stats:
            lines.append("No model statistics recorded.")
        else:
            lines.append(
                "| Model | Tasks Total | Tasks Done | First-Pass Done | Rejection Rounds | Verify Runs | Verify Failures |"
            )
            lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: |")
            for model_id, s in stats.items():
                lines.append(
                    f"| `{escape_md_cell(model_id)}` "
                    f"| {s['tasks_total']} "
                    f"| {s['tasks_done']} "
                    f"| {s['first_pass_done']} "
                    f"| {s['total_rejection_rounds']} "
                    f"| {s['verify_runs']} "
                    f"| {s['verify_failures']} |"
                )
        if unmatched_models:
            lines.append("")
            joined = ", ".join(f"`{escape_md_cell(m)}`" for m in unmatched_models)
            lines.append(f"Unmatched catalog models (skipped): {joined}.")
        print("\n".join(lines))
    else:
        payload = {
            "models": stats,
            "catalog_updated": catalog_updated,
            "unmatched_models": unmatched_models,
        }
        print(json.dumps(payload, indent=2))
    return 0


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
    p_task.add_argument("--files", default="", help="Comma-separated relative file paths.")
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
    p_utask.add_argument("--files", default=None, help="Comma-separated relative file paths (replaces existing list).")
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
    p_status.set_defaults(handler=cmd_set_task_status)

    p_verify = sub.add_parser("run-verify", parents=[file_parent], help="Run a verification command and capture SHA-256 log.")
    p_verify.add_argument("--task", required=True, help="Task ID.")
    p_verify.add_argument("--cmd", required=True, help="Shell command to execute.")
    p_verify.add_argument("--log-dir", default="logs", help="Directory to store verification logs (default: logs).")
    p_verify.add_argument("--cwd", default=None, help="Optional working directory for command execution.")
    p_verify.add_argument("--label", default="check", help="Check label used in log filename (default: check).")
    p_verify.set_defaults(handler=cmd_run_verify)

    p_sign = sub.add_parser("record-signoff", parents=[file_parent], help="Record independent verifier sign-off.")
    p_sign.add_argument("--task", required=True, help="Task ID.")
    p_sign.add_argument("--verifier", required=True, help="Verifier worker name (must differ from owner_worker).")
    p_sign.add_argument("--verdict", choices=("pass", "fail"), required=True, help="Review verdict.")
    p_sign.add_argument("--review-file", default=None, help="Optional path to review report.")
    p_sign.add_argument("--round", type=int, default=None, help="Optional review round number.")
    p_sign.set_defaults(handler=cmd_record_signoff)

    p_worker = sub.add_parser("add-worker", parents=[file_parent], help="Register a swarm worker.")
    p_worker.add_argument("--name", required=True, help="Worker name (<=24 chars, lowercase).")
    p_worker.add_argument("--parent", required=True, help="Parent name ('coordinator' for tier 1, or active tier-1 parent).")
    p_worker.add_argument("--tier", type=int, choices=(1, 2, 3), required=True, help="Hierarchy tier (1, 2, or 3).")
    p_worker.add_argument("--role", required=True, help="Worker role description.")
    p_worker.add_argument("--model", required=True, help="Assigned model name.")
    p_worker.add_argument("--workspace", choices=VALID_WORKSPACES, required=True, help="Workspace mode.")
    p_worker.add_argument("--milestone", default=None, help="Optional milestone ID this worker is assigned to.")
    p_worker.set_defaults(handler=cmd_add_worker)

    p_kill = sub.add_parser("kill-worker", parents=[file_parent], help="Mark a worker killed with orphan guard.")
    p_kill.add_argument("--name", required=True, help="Worker name.")
    p_kill.add_argument("--force", action="store_true", help="Force kill even if active child workers exist.")
    p_kill.set_defaults(handler=cmd_kill_worker)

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
    p_gc.add_argument("--artifact-dir", required=True, help="Artifact root directory containing patches/briefs/reviews/logs/tmp/archive.")
    p_gc.add_argument("--dry-run", action="store_true", help="Report removable and archivable paths without modifying files or schedule.json.")
    p_gc.add_argument(
        "--archive-closed-milestones",
        action="store_true",
        help="Move logs for tasks in closed, completed, or dropped milestones into archive/<milestone>/logs/.",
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


if __name__ == "__main__":
    sys.exit(main())
