"""PROGRESS.md Markdown, plain Mermaid, and ASCII tree rendering."""

from __future__ import annotations

import math
import re
from typing import Any

from .storage import (
    EPSILON,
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


def _truncate_md_cell(text: str, limit: int = 240) -> str:
    """Escape and cap Markdown table cell text to at most limit characters."""
    escaped = escape_md_cell(text)
    if len(escaped) <= limit:
        return escaped
    prefix = escaped[: max(0, limit - 3)].rstrip()
    if prefix.endswith("\\"):
        prefix = prefix[:-1].rstrip()
    return f"{prefix}..."


def format_md_code(text: str) -> str:
    """Format text as a Markdown inline code span safe inside table cells."""
    escaped = escape_md_cell(text)
    if "`" not in escaped:
        return f"`{escaped}`"
    max_run = max(len(m.group(0)) for m in re.finditer(r"`+", escaped))
    fence = "`" * (max_run + 1)
    pad = " " if (escaped.startswith("`") or escaped.endswith("`")) else ""
    return f"{fence}{pad}{escaped}{pad}{fence}"


def _compute_critical_path_stats(
    tasks: dict[str, Any],
    cpm_metrics: dict[str, dict[str, Any]],
    critical_ids: list[str],
    project_duration: float,
) -> tuple[float, list[list[str]], bool]:
    """Compute critical-path sigma along tight edges and enumerate critical chains."""
    if not critical_ids:
        return 0.0, [], False

    crit_set = set(critical_ids)
    crit_preds: dict[str, list[str]] = {}
    crit_succs: dict[str, list[str]] = {tid: [] for tid in critical_ids}

    for tid in critical_ids:
        es_tid = cpm_metrics[tid]["es"]
        preds = sorted(
            {
                d
                for d in tasks[tid].get("deps", [])
                if d in crit_set and abs(cpm_metrics[d]["ef"] - es_tid) <= EPSILON
            }
        )
        crit_preds[tid] = preds
        for pred in preds:
            crit_succs[pred].append(tid)

    for tid in critical_ids:
        crit_succs[tid].sort()

    max_var_to: dict[str, float] = {}
    for tid in critical_ids:
        prev_var = max((max_var_to[d] for d in crit_preds[tid]), default=0.0)
        max_var_to[tid] = prev_var + cpm_metrics[tid]["sigma"] ** 2

    terminal_crit = [
        tid
        for tid in critical_ids
        if abs(cpm_metrics[tid]["ef"] - project_duration) <= EPSILON
    ]
    cp_sigma = math.sqrt(max((max_var_to[tid] for tid in terminal_crit), default=0.0))

    start_nodes = [tid for tid in critical_ids if not crit_preds[tid]]
    paths: list[list[str]] = []
    max_paths = 32
    truncated = False

    def dfs(node: str, current: list[str]) -> None:
        nonlocal truncated
        if len(paths) >= max_paths:
            truncated = True
            return
        succs = crit_succs[node]
        if not succs:
            paths.append(list(current))
            return
        for nxt in succs:
            if len(paths) >= max_paths:
                truncated = True
                return
            current.append(nxt)
            dfs(nxt, current)
            current.pop()

    for start in start_nodes:
        dfs(start, [start])

    return cp_sigma, paths, truncated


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
    cp_sigma, critical_chains, chains_truncated = _compute_critical_path_stats(
        tasks, cpm_metrics, critical_ids, project_duration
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
                f"| {format_md_code(str(vendor_name))} "
                f"| {format_md_code(str(cd.get('until', '-')))} "
                f"| {escape_md_cell(str(cd.get('reason', '-')))} "
                f"| {format_md_code(str(cd.get('updated_at', '-')))} |"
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
        if len(critical_chains) == 1 and critical_chains[0] == critical_ids:
            cp_display = " -> ".join(critical_ids)
        else:
            cp_display = "; ".join(" -> ".join(chain) for chain in critical_chains)
            if chains_truncated:
                cp_display += "; ..."
        lines.append(f"Critical path tasks: {format_md_code(cp_display)}.")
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
                f"| {format_md_code(tid)} "
                f"| {format_md_code(str(t.get('milestone', '')))} "
                f"| {format_md_code(str(t.get('wave', 'active')))} "
                f"| {format_md_code(str(t.get('owner_worker', '')))} "
                f"| {format_md_code(str(t.get('status', 'todo')))} "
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
                f"| {format_md_code(mid)} "
                f"| {escape_md_cell(str(ms.get('title', '')))} "
                f"| {format_md_code(str(ms.get('status', 'closed')))} "
                f"| {ms_done} "
                f"| {ms_retired} |"
            )
    lines.append("")

    # 4. Plain Mermaid xychart-beta burnup chart
    lines.append("## 4. Scope vs Completion Burnup")
    lines.append("")
    raw_points = list(burnup_history)
    if not raw_points:
        raw_points = [
            {
                "seq": last_seq,
                "timestamp": utc_now(),
                "total_tasks": total_tasks,
                "done_tasks": done_tasks,
            }
        ]
    monotonic_points: list[dict[str, Any]] = []
    running_max_seq: int | None = None
    for idx, pt in enumerate(raw_points):
        if not isinstance(pt, dict):
            continue
        seq_val = int(pt.get("seq", idx))
        if running_max_seq is not None:
            if seq_val < running_max_seq:
                continue
            if seq_val == running_max_seq and monotonic_points:
                monotonic_points[-1] = pt
                continue
        running_max_seq = seq_val
        monotonic_points.append(pt)
    if not monotonic_points:
        monotonic_points = [
            {
                "seq": last_seq,
                "timestamp": utc_now(),
                "total_tasks": total_tasks,
                "done_tasks": done_tasks,
            }
        ]
    points: list[dict[str, Any]] = []
    for idx, pt in enumerate(monotonic_points):
        if 0 < idx < len(monotonic_points) - 1:
            prev_pair = (
                int(monotonic_points[idx - 1].get("total_tasks", 0)),
                int(monotonic_points[idx - 1].get("done_tasks", 0)),
            )
            curr_pair = (
                int(pt.get("total_tasks", 0)),
                int(pt.get("done_tasks", 0)),
            )
            next_pair = (
                int(monotonic_points[idx + 1].get("total_tasks", 0)),
                int(monotonic_points[idx + 1].get("done_tasks", 0)),
            )
            if prev_pair == curr_pair == next_pair:
                continue
        points.append(pt)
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
    visible_workers = dict(workers)
    omitted_workers_count = 0
    if inactive_milestones and workers:
        children_by_parent: dict[str, list[str]] = {}
        for wname, w in workers.items():
            parent_name = str(w.get("parent", ""))
            children_by_parent.setdefault(parent_name, []).append(wname)
        open_ms_task_owners = {
            str(t.get("owner_worker", "")).strip()
            for t in tasks.values()
            if not is_task_retired(t)
            and t.get("milestone") not in inactive_milestones
            and str(t.get("owner_worker", "")).strip()
        }
        visibility_cache: dict[str, bool] = {}

        def _is_worker_visible(wname: str, visiting: set[str]) -> bool:
            if wname in visibility_cache:
                return visibility_cache[wname]
            if wname in visiting:
                return True
            visiting.add(wname)
            w = workers[wname]
            if w.get("status") != "killed":
                visiting.remove(wname)
                visibility_cache[wname] = True
                return True
            has_visible_child = any(
                _is_worker_visible(child, visiting)
                for child in children_by_parent.get(wname, [])
                if child in workers
            )
            visiting.remove(wname)
            if has_visible_child:
                visibility_cache[wname] = True
                return True
            w_ms = w.get("milestone")
            if w_ms in inactive_milestones:
                visibility_cache[wname] = False
                return False
            if w_ms is None and wname not in open_ms_task_owners:
                visibility_cache[wname] = False
                return False
            visibility_cache[wname] = True
            return True

        visible_workers = {
            wname: w
            for wname, w in workers.items()
            if _is_worker_visible(wname, set())
        }
        omitted_workers_count = len(workers) - len(visible_workers)

    lines.append("```text")
    lines.extend(build_worker_tree_lines(visible_workers))
    lines.append("```")
    lines.append("")
    if not workers:
        lines.append("No workers registered.")
    elif not visible_workers:
        lines.append("No active or open-milestone workers registered.")
    else:
        lines.append("| Worker | Tier | Parent | Role | Model | Workspace | Status |")
        lines.append("| :--- | :---: | :--- | :--- | :--- | :--- | :--- |")
        for wname in sorted(
            visible_workers, key=lambda n: (int(visible_workers[n].get("tier", 9)), n)
        ):
            w = visible_workers[wname]
            lines.append(
                f"| {format_md_code(wname)} "
                f"| {w.get('tier')} "
                f"| {format_md_code(str(w.get('parent', '')))} "
                f"| {escape_md_cell(str(w.get('role', '')))} "
                f"| {format_md_code(str(w.get('model', '')))} "
                f"| {format_md_code(str(w.get('workspace', '')))} "
                f"| {format_md_code(str(w.get('status', 'active')))} |"
            )
    if omitted_workers_count > 0:
        lines.append("")
        lines.append(
            f"Historical killed workers from closed or dropped milestones omitted: {omitted_workers_count}."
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
                f"| {format_md_code(rid)} "
                f"| {format_md_code(str(r.get('kind', '')))} "
                f"| {format_md_code(str(r.get('severity', '')))} "
                f"| {format_md_code(str(ms_display))} "
                f"| {format_md_code(str(r.get('owner', '')))} "
                f"| {format_md_code(str(r.get('status', 'open')))} "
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
                f"| {format_md_code(tid)} | - | - | - | - | {escape_md_cell(signoff_text)} |"
            )
        else:
            for v in verifications:
                sha_full = str(v.get("log_sha256", ""))
                sha_prefix = sha_full[:12] if sha_full else "-"
                ledger_rows.append(
                    f"| {format_md_code(tid)} "
                    f"| {format_md_code(str(v.get('cmd', '')))} "
                    f"| `{v.get('exit_code')}` "
                    f"| {format_md_code(str(v.get('log_path', '-')))} "
                    f"| {format_md_code(sha_prefix)} "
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
        non_gc_entries = [
            entry
            for entry in replan_log
            if not (isinstance(entry, dict) and entry.get("action") == "gc")
        ]
        omitted_gc_count = len(replan_log) - len(non_gc_entries)
        omitted_older_count = 0
        if inactive_milestones and len(non_gc_entries) > 20:
            omitted_older_count = len(non_gc_entries) - 20
            displayed_entries = non_gc_entries[-20:]
        else:
            displayed_entries = non_gc_entries

        if displayed_entries:
            lines.append("| Timestamp | Action | Target | Change | Reason |")
            lines.append("| :--- | :--- | :--- | :--- | :--- |")
            for entry in displayed_entries:
                lines.append(
                    f"| {format_md_code(str(entry.get('timestamp', '-')))} "
                    f"| {format_md_code(str(entry.get('action', '-')))} "
                    f"| {format_md_code(str(entry.get('target', '-')))} "
                    f"| {_truncate_md_cell(str(entry.get('detail', '-')), 240)} "
                    f"| {_truncate_md_cell(str(entry.get('reason', '-')), 240)} |"
                )
        else:
            lines.append("No non-gc plan changes recorded.")
        if omitted_gc_count > 0:
            lines.append("")
            lines.append(f"Omitted {omitted_gc_count} routine gc log entries.")
        if omitted_older_count > 0:
            lines.append("")
            lines.append(
                f"Omitted {omitted_older_count} older evolution entries recorded in schedule.json."
            )
    lines.append("")

    return "\n".join(lines)
