"""PROGRESS.md Markdown, plain Mermaid, and ASCII tree rendering."""

from __future__ import annotations

import re
from typing import Any

from .storage import (
    EPSILON,
    is_milestone_closed,
    is_milestone_dropped,
    is_task_inactive,
    utc_now,
)
from .validation import compute_dag_blocking, compute_worker_reuse_facts, detect_cycles_kahn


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


def render_progress_markdown(
    data: dict[str, Any], catalog_models: dict[str, Any] | None = None
) -> str:
    """Generate the full PROGRESS.md document from schedule data."""
    _ = catalog_models
    project = data.get("project", "Unnamed Project")
    depth = data.get("depth", 1)
    integrity_mode = data.get("integrity_mode", "development")
    last_seq = data.get("last_milestone_seq", 0)
    wip_limits = data.get("wip_limits") if isinstance(data.get("wip_limits"), dict) else {}
    wip_author = int(wip_limits.get("author", 3))
    wip_review = int(wip_limits.get("review", 2))

    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})
    issues: dict[str, Any] = data.get("issues", {})
    completion_history: list[dict[str, Any]] = data.get("completion_history", [])
    replan_log: list[dict[str, Any]] = data.get("replan_log", [])
    vendor_cooldowns = data.get("vendor_cooldowns", {})
    metrics_baselines = data.get("metrics", {})
    request_anchor = data.get("request_anchor") if isinstance(data.get("request_anchor"), dict) else {}
    requirements = data.get("requirements") if isinstance(data.get("requirements"), dict) else {}
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}

    closed_milestones = {
        mid for mid, m in milestones.items() if is_milestone_closed(m)
    }
    dropped_milestones = {
        mid for mid, m in milestones.items() if is_milestone_dropped(m)
    }
    inactive_milestones = closed_milestones | dropped_milestones
    active_tasks = {
        tid: t for tid, t in tasks.items() if not is_task_inactive(t)
    }
    inactive_tasks_count = len(tasks) - len(active_tasks)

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

    scope_set = set(scope_ids)
    scope_deps = {
        tid: [d for d in tasks[tid].get("deps", []) if d in scope_set]
        for tid in scope_ids
    }
    topo_order, cycle_nodes, _ = detect_cycles_kahn(scope_ids, scope_deps)
    if cycle_nodes:
        raise ValueError(
            f"Cannot render progress graph because task graph contains a cycle: {', '.join(cycle_nodes)}."
        )
    blocking = compute_dag_blocking(scope_ids, scope_deps)
    bottleneck_ids = sorted(
        (tid for tid in scope_ids if blocking.get(tid, (0, 0))[0] > 0),
        key=lambda x: (-blocking[x][0], -blocking[x][1], x),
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
    locked_goal = str(request_anchor.get("core_goal") or "").strip() if request_anchor.get("locked") else ""
    if locked_goal and request_anchor.get("provisional"):
        locked_goal += " (provisional pending user-check)"
    lines.append(
        f"| Locked Core Goal | {escape_md_cell(locked_goal) if locked_goal else 'unlocked'} |"
    )
    lines.append(f"| Hierarchy Depth | {depth} tier(s) |")
    lines.append(f"| Integrity Mode | `{integrity_mode}` |")
    lines.append(f"| Last Milestone Seq | `{last_seq}` |")
    author_wip_cap = "unlimited" if wip_author == 0 else str(wip_author)
    review_wip_cap = "unlimited" if wip_review == 0 else str(wip_review)
    lines.append(
        f"| WIP Status | Authoring `{in_progress_count}/{author_wip_cap}` \\| Review `{in_review_count}/{review_wip_cap}` |"
    )
    lines.append(f"| Overall Completion | `{done_tasks}/{total_tasks}` tasks at 100% |")
    if requirements:
        must_reqs = [
            rid
            for rid, rec in requirements.items()
            if isinstance(rec, dict) and rec.get("status") == "active" and rec.get("kind") == "must"
        ]
        must_done = 0
        for rid in must_reqs:
            linked_must = [
                tid
                for tid, t in active_tasks.items()
                if isinstance(t.get("reqs"), list) and rid in t["reqs"]
            ]
            if linked_must and all(
                active_tasks[tid].get("status") == "done" for tid in linked_must
            ):
                must_done += 1
        lines.append(f"| MUST Requirements Verified | `{must_done}/{len(must_reqs)}` |")
    lines.append(f"| Replaced or Cancelled Tasks | `{inactive_tasks_count}` |")
    lines.append(f"| Active Milestone Scope | {escape_md_cell(scope_label)} |")
    if bottleneck_ids:
        top_bn = ", ".join(
            f"{tid} (blocks {blocking[tid][0]}, depth {blocking[tid][1]})"
            for tid in bottleneck_ids[:3]
        )
        lines.append(f"| Highest-Blocking Bottleneck | {escape_md_cell(top_bn)} |")
    else:
        lines.append("| Highest-Blocking Bottleneck | none |")
    code_rules = data.get("code_rules") if isinstance(data.get("code_rules"), dict) else {}
    last_mass = (
        code_rules.get("last_repo_mass")
        if isinstance(code_rules.get("last_repo_mass"), dict)
        else None
    )
    if last_mass:
        mass_str = (
            f"src {last_mass.get('source_files', 0)} files / {last_mass.get('source_lines', 0)} lines, "
            f"tests {last_mass.get('test_files', 0)} files / {last_mass.get('test_lines', 0)} lines, "
            f"est. {last_mass.get('estimated_tokens', 0)} tokens"
        )
        net_delta = last_mass.get("net_delta")
        if isinstance(net_delta, dict):
            mass_str += (
                f" (delta: src {int(net_delta.get('source_lines', 0)):+d} lines, "
                f"tests {int(net_delta.get('test_lines', 0)):+d} lines, "
                f"tokens {int(net_delta.get('estimated_tokens', 0)):+d})"
            )
        lines.append(f"| Repository Files and Lines | {escape_md_cell(mass_str)} |")
    if requirements:
        lines.append("")
        lines.append("### Requirements Summary")
        lines.append("")
        lines.append("| ID | Kind | Status | Linked Tasks | Verified | Title |")
        lines.append("| :--- | :--- | :--- | :--- | :---: | :--- |")
        for rid in sorted(requirements):
            rec = requirements[rid]
            if not isinstance(rec, dict):
                continue
            linked = sorted(
                tid
                for tid, t in active_tasks.items()
                if isinstance(t.get("reqs"), list) and rid in t["reqs"]
            )
            linked_str = ", ".join(linked) or "-"
            if rec.get("kind") == "wont" or rec.get("status") == "dropped":
                ver_str = "n/a"
            elif linked and all(active_tasks[tid].get("status") == "done" for tid in linked):
                ver_str = "yes"
            else:
                ver_str = "no"
            lines.append(
                f"| {format_md_code(rid)} "
                f"| {format_md_code(str(rec.get('kind', '')))} "
                f"| {format_md_code(str(rec.get('status', 'active')))} "
                f"| {format_md_code(linked_str)} "
                f"| {ver_str} "
                f"| {escape_md_cell(str(rec.get('title', '')))} |"
            )
    if sources:
        lines.append("")
        lines.append("### External Sources")
        lines.append("")
        lines.append("| ID | Tier | Verified | Title | Locator |")
        lines.append("| :--- | :---: | :---: | :--- | :--- |")
        for sid in sorted(sources):
            src = sources[sid]
            if not isinstance(src, dict):
                continue
            ver_label = "yes" if src.get("verified") else "no"
            lines.append(
                f"| {format_md_code(sid)} "
                f"| {src.get('tier', '-')} "
                f"| {ver_label} "
                f"| {escape_md_cell(str(src.get('title', '')))} "
                f"| {format_md_code(str(src.get('locator', '')))} |"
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
    lines.append("## 2. Task Dependency Graph")
    lines.append("")
    lines.append("```mermaid")
    lines.append("flowchart LR")

    if not scope_ids:
        lines.append('  EMPTY["No tasks in active milestone scope"]')
    else:
        for tid in topo_order:
            t = tasks[tid]
            b_cnt, _ = blocking.get(tid, (0, 0))
            nid = mermaid_node_id(tid)
            pct = "100%" if t.get("status") == "done" else "0%"
            title_safe = escape_mermaid_label(str(t.get("title", "")))
            label = f"{tid}: {title_safe} ({pct}, blocks {b_cnt})"
            lines.append(f'  {nid}["{label}"]')
        for tid in sorted(scope_ids):
            nid = mermaid_node_id(tid)
            for dep in tasks[tid].get("deps", []):
                if dep in scope_set:
                    lines.append(f"  {mermaid_node_id(dep)} --> {nid}")

    lines.append("```")
    lines.append("")
    if bottleneck_ids:
        bn_display = "; ".join(
            f"{tid} (blocks {blocking[tid][0]}, depth {blocking[tid][1]})"
            for tid in bottleneck_ids[:5]
        )
        lines.append(f"Highest-blocking bottleneck tasks: {format_md_code(bn_display)}.")
    else:
        lines.append("Highest-blocking bottleneck tasks: none.")
    lines.append("")

    # 3. Active wave task table
    lines.append("## 3. Active Wave Tasks")
    lines.append("")
    if not scope_ids:
        lines.append("No tasks in active milestone scope.")
    else:
        lines.append(
            "| Task | Milestone | Kind | Status | Owner | Blocks | Depth | Last Verify (s) | Rejections | Dependencies |"
        )
        lines.append(
            "| :--- | :--- | :--- | :--- | :--- | :---: | :---: | :---: | :---: | :--- |"
        )
        ordered_scope = sorted(
            scope_ids,
            key=lambda x: (
                0
                if milestones.get(tasks[x].get("milestone", ""), {}).get("active")
                or milestones.get(tasks[x].get("milestone", ""), {}).get("status") == "active"
                else 1,
                -blocking.get(x, (0, 0))[0],
                -blocking.get(x, (0, 0))[1],
                x,
            ),
        )
        for tid in ordered_scope:
            t = tasks[tid]
            b_cnt, c_dep = blocking.get(tid, (0, 0))
            verifs = t.get("verifications", [])
            last_dur = "-"
            if verifs and isinstance(verifs[-1], dict):
                raw_dur = verifs[-1].get("duration_sec")
                if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool):
                    last_dur = f"{float(raw_dur):.2f}"
            fail_cnt = sum(
                1 for r in t.get("reviews", []) if isinstance(r, dict) and r.get("result") == "fail"
            )
            rej_cnt = max(int(t.get("rejection_rounds", 0)), fail_cnt)
            deps_str = ", ".join(t.get("deps", [])) or "-"
            lines.append(
                f"| {format_md_code(tid)} "
                f"| {format_md_code(str(t.get('milestone', '')))} "
                f"| {format_md_code(str(t.get('kind', 'feature')))} "
                f"| {format_md_code(str(t.get('status', 'todo')))} "
                f"| {format_md_code(str(t.get('owner_worker', '')))} "
                f"| {b_cnt} "
                f"| {c_dep} "
                f"| {last_dur} "
                f"| {rej_cnt} "
                f"| {format_md_code(deps_str)} |"
            )
    if inactive_milestones:
        lines.append("")
        lines.append("### Closed / Dropped Milestones Summary")
        lines.append("")
        lines.append("| Milestone ID | Title | Status | Done Tasks | Replaced or Cancelled Tasks |")
        lines.append("| :--- | :--- | :--- | :---: | :---: |")
        for mid in sorted(inactive_milestones):
            ms = milestones[mid]
            ms_done = sum(
                1
                for t in tasks.values()
                if t.get("milestone") == mid and t.get("status") == "done"
            )
            ms_inactive = sum(
                1
                for t in tasks.values()
                if t.get("milestone") == mid and is_task_inactive(t)
            )
            lines.append(
                f"| {format_md_code(mid)} "
                f"| {escape_md_cell(str(ms.get('title', '')))} "
                f"| {format_md_code(str(ms.get('status', 'closed')))} "
                f"| {ms_done} "
                f"| {ms_inactive} |"
            )
    lines.append("")

    # 4. Plain Mermaid xychart-beta task completion chart
    lines.append("## 4. Task Completion Over Time")
    lines.append("")
    raw_points = list(completion_history)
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
    lines.append('  title "Total vs Completed Tasks"')
    lines.append(f"  x-axis [{', '.join(x_labels)}]")
    lines.append(f'  y-axis "Tasks" 0 --> {y_max}')
    lines.append(f"  line [{', '.join(str(v) for v in scope_series)}]")
    lines.append(f"  line [{', '.join(str(v) for v in done_series)}]")
    lines.append("```")
    lines.append("")
    lines.append("Series 1: Total active tasks. Series 2: Completed (100%) tasks.")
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
            if not is_task_inactive(t)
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
        reuse_facts = compute_worker_reuse_facts(data)
        lines.append(
            "| Worker | Tier | Parent | Role | Model | Workspace | Status | Tasks Handled | Reused After Rejection | Transcript (KB) |"
        )
        lines.append("| :--- | :---: | :--- | :--- | :--- | :--- | :--- | :---: | :---: | :---: |")
        for wname in sorted(
            visible_workers, key=lambda n: (int(visible_workers[n].get("tier", 9)), n)
        ):
            w = visible_workers[wname]
            fact = reuse_facts.get(wname)
            if fact is not None:
                handled_str = str(fact["tasks_handled"])
                reused_str = "yes" if fact["reused_after_rejection"] else "no"
                kb_str = f"{fact['transcript_kb']:g}" if fact["transcript_kb"] is not None else "-"
            else:
                handled_str, reused_str, kb_str = "-", "-", "-"
            lines.append(
                f"| {format_md_code(wname)} "
                f"| {w.get('tier')} "
                f"| {format_md_code(str(w.get('parent', '')))} "
                f"| {escape_md_cell(str(w.get('role', '')))} "
                f"| {format_md_code(str(w.get('model', '')))} "
                f"| {format_md_code(str(w.get('workspace', '')))} "
                f"| {format_md_code(str(w.get('status', 'active')))} "
                f"| {handled_str} "
                f"| {reused_str} "
                f"| {kb_str} |"
            )
    if omitted_workers_count > 0:
        lines.append("")
        lines.append(
            f"Historical killed workers from closed or dropped milestones omitted: {omitted_workers_count}."
        )
    lines.append("")

    # 6. Risks, issues, and dead ends
    lines.append("## 6. Risks, Issues, and Dead Ends")
    lines.append("")
    if not issues:
        lines.append("No issues recorded.")
    else:
        lines.append("| ID | Kind | Blocking | Milestone | Scope | Owner | Status | Title | Resolution |")
        lines.append("| :--- | :--- | :---: | :--- | :--- | :--- | :--- | :--- | :--- |")
        dead_ends: list[tuple[str, dict[str, Any]]] = []
        for iid in sorted(issues):
            item = issues[iid]
            if item.get("kind") == "dead_end":
                dead_ends.append((iid, item))
            ms_display = item.get("milestone") or "-"
            scope_display = item.get("scope") or "-"
            res_display = item.get("resolution") or "-"
            blocking_display = "yes" if bool(item.get("blocking")) else "no"
            lines.append(
                f"| {format_md_code(iid)} "
                f"| {format_md_code(str(item.get('kind', '')))} "
                f"| {blocking_display} "
                f"| {format_md_code(str(ms_display))} "
                f"| {format_md_code(str(scope_display))} "
                f"| {format_md_code(str(item.get('owner', '')))} "
                f"| {format_md_code(str(item.get('status', 'open')))} "
                f"| {escape_md_cell(str(item.get('title', '')))} "
                f"| {escape_md_cell(str(res_display))} |"
            )
        if dead_ends:
            lines.append("")
            lines.append("### Disproved Dead Ends")
            lines.append("")
            lines.append("| ID | Scope | Owner | Title |")
            lines.append("| :--- | :--- | :--- | :--- |")
            for iid, item in dead_ends:
                lines.append(
                    f"| {format_md_code(iid)} "
                    f"| {format_md_code(str(item.get('scope') or 'general'))} "
                    f"| {format_md_code(str(item.get('owner', '')))} "
                    f"| {escape_md_cell(str(item.get('title', '')))} |"
                )
    lines.append("")

    # 7. Verification and review log
    lines.append("## 7. Verification and Review Log")
    lines.append("")
    log_task_ids = (
        sorted(
            tid
            for tid, t in tasks.items()
            if t.get("milestone") not in inactive_milestones
        )
        if inactive_milestones
        else sorted(tasks)
    )
    log_rows: list[str] = []
    for tid in log_task_ids:
        t = tasks[tid]
        verifications = t.get("verifications", [])
        reviews = t.get("reviews", [])
        rej_rounds = int(t.get("rejection_rounds", 0))

        if reviews:
            last_r = reviews[-1]
            review_text = (
                f"{last_r.get('result')} by {last_r.get('reviewer')} "
                f"(round {last_r.get('round', len(reviews))})"
            )
            if rej_rounds >= 3:
                review_text += f" [loop limit: {rej_rounds} rejections]"
        else:
            review_text = "none"

        if not verifications:
            log_rows.append(
                f"| {format_md_code(tid)} | - | - | - | - | {escape_md_cell(review_text)} |"
            )
        else:
            for v in verifications:
                sha_full = str(v.get("log_sha256", ""))
                sha_prefix = sha_full[:12] if sha_full else "-"
                log_rows.append(
                    f"| {format_md_code(tid)} "
                    f"| {format_md_code(str(v.get('cmd', '')))} "
                    f"| `{v.get('exit_code')}` "
                    f"| {format_md_code(str(v.get('log_path', '-')))} "
                    f"| {format_md_code(sha_prefix)} "
                    f"| {escape_md_cell(review_text)} |"
                )

    if not log_rows:
        if inactive_milestones:
            lines.append(
                "No open milestone tasks recorded. Closed or dropped milestones are summarized in Section 3."
            )
        else:
            lines.append("No tasks recorded.")
    else:
        lines.append("| Task | Command | Exit Code | Log Path | Log SHA-256 Prefix | Review Result |")
        lines.append("| :--- | :--- | :---: | :--- | :--- | :--- |")
        lines.extend(log_rows)
        if inactive_milestones:
            lines.append("")
            lines.append(
                "Historical tasks from closed or dropped milestones are omitted; see Closed / Dropped Milestones Summary in Section 3."
            )
    if isinstance(metrics_baselines, dict) and metrics_baselines:
        latest_measured: dict[str, tuple[str, float]] = {}
        for tid in sorted(tasks):
            for v in tasks[tid].get("verifications", []):
                if not isinstance(v, dict) or not isinstance(v.get("metrics"), dict):
                    continue
                v_ts = str(v.get("timestamp") or "")
                for m_name, m_val in v["metrics"].items():
                    if isinstance(m_val, (int, float)) and not isinstance(m_val, bool):
                        prev = latest_measured.get(m_name)
                        if prev is None or v_ts >= prev[0]:
                            latest_measured[m_name] = (v_ts, float(m_val))
        lines.append("")
        lines.append("### Metric Baselines")
        lines.append("")
        lines.append("| Metric | Rule | Target | Unit | Latest Measured | Status |")
        lines.append("| :--- | :---: | :---: | :--- | :---: | :---: |")
        for m_name in sorted(metrics_baselines):
            base = metrics_baselines[m_name]
            if not isinstance(base, dict):
                continue
            unit = str(base.get("unit") or "-")
            meas = latest_measured.get(m_name)
            if base.get("min_target") is not None and base.get("max_target") is not None:
                min_t = float(base["min_target"])
                max_t = float(base["max_target"])
                rule_str = "range"
                target_str = f"[{min_t:g}, {max_t:g}]"
                if meas is None:
                    meas_str, st_str = "-", "unmeasured"
                else:
                    val = meas[1]
                    passed = (val >= min_t - EPSILON) and (val <= max_t + EPSILON)
                    meas_str = f"{val:g}"
                    st_str = "`PASS`" if passed else "`FAIL`"
            else:
                op = str(base.get("op") or "min")
                target = float(base.get("target", 0.0))
                rule_str = ">=" if op == "min" else "<="
                target_str = f"{target:g}"
                if meas is None:
                    meas_str, st_str = "-", "unmeasured"
                else:
                    val = meas[1]
                    passed = (val >= target - EPSILON) if op == "min" else (val <= target + EPSILON)
                    meas_str = f"{val:g}"
                    st_str = "`PASS`" if passed else "`FAIL`"
            lines.append(
                f"| {format_md_code(m_name)} | `{rule_str}` | `{target_str}` | {escape_md_cell(unit)} | {meas_str} | {st_str} |"
            )
    lines.append("")

    # 8. Plan change log
    lines.append("## 8. Plan Change Log")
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
                f"Omitted {omitted_older_count} older change entries recorded in schedule.json."
            )
    lines.append("")

    return "\n".join(lines)
