"""PROGRESS.md Markdown, plain Mermaid, and ASCII tree rendering."""

from __future__ import annotations

import math
import re
from typing import Any

from .storage import (
    is_milestone_closed,
    is_milestone_dropped,
    is_task_retired,
    utc_now,
)
from .validation import compute_cpm


def mermaid_node_id(task_id: str) -> str:
    """Create a safe Mermaid node identifier from a task ID."""
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", task_id)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"N_{cleaned}"
    return cleaned


def escape_mermaid_label(text: str) -> str:
    """Escape text for use inside double-quoted plain Mermaid node labels."""
    stripped = re.sub(r"<[^>]+>", "", text)
    return stripped.replace('"', "'").replace("\n", " ").replace("\r", " ").strip()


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
    vendor_cooldowns = data.get("vendor_cooldowns", {})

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
    cp_sigma = (
        math.sqrt(sum(cpm_metrics[tid]["sigma"] ** 2 for tid in critical_ids))
        if critical_ids
        else 0.0
    )

    lines: list[str] = []

    # 1. Project header and overview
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
    if isinstance(vendor_cooldowns, dict) and vendor_cooldowns:
        lines.append("")
        lines.append("### Active Vendor Cooldowns")
        lines.append("")
        lines.append("| Vendor | Until | Reason | Updated At |")
        lines.append("| :--- | :--- | :--- | :--- |")
        for vendor_name in sorted(vendor_cooldowns):
            cd = vendor_cooldowns[vendor_name]
            if not isinstance(cd, dict):
                continue
            lines.append(
                f"| `{escape_md_cell(str(vendor_name))}` "
                f"| `{escape_md_cell(str(cd.get('until', '-')))}` "
                f"| {escape_md_cell(str(cd.get('reason', '-')))} "
                f"| `{escape_md_cell(str(cd.get('updated_at', '-')))}` |"
            )
    lines.append("")

    # 2. Plain Mermaid flowchart LR task DAG (no HTML tags, no custom CSS or hex colors)
    lines.append("## 2. Task Dependency Graph (Active Milestone CPM)")
    lines.append("")
    lines.append("```mermaid")
    lines.append("flowchart LR")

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
            crit_tag = " [CRIT]" if m["critical"] else ""
            label = f"{tid}: {title_safe}{crit_tag} ({pct}, E={m['expected']:.1f})"
            lines.append(f'  {nid}["{label}"]')
        for tid in sorted(scope_ids):
            nid = mermaid_node_id(tid)
            for dep in tasks[tid].get("deps", []):
                if dep in scope_set:
                    lines.append(f"  {mermaid_node_id(dep)} --> {nid}")

    lines.append("```")
    lines.append("")
    if critical_ids:
        lines.append(f"Critical path tasks: `{' -> '.join(critical_ids)}`.")
    else:
        lines.append("Critical path tasks: none.")
    lines.append("")

    # 3. Active-wave Markdown schedule table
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

    # 4. Plain Mermaid xychart-beta burnup chart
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
    x_labels = [f'"seq-{p.get("seq", idx)}"' for idx, p in enumerate(points)]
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
