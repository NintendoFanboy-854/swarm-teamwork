"""DAG cycle detection, PERT/CPM scheduling math, and schedule invariant validation."""

from __future__ import annotations

from collections import deque
from typing import Any

from .storage import (
    EPSILON,
    is_milestone_closed,
    is_milestone_dropped,
    is_safe_repo_relpath,
    is_task_retired,
    is_valid_worker_name,
    normalize_path,
    scopes_overlap,
)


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


def compute_dag_ancestors(
    task_ids: list[str], deps_map: dict[str, list[str]]
) -> dict[str, set[str]]:
    """Compute transitive ancestor task IDs for every acyclic node in task_ids."""
    topo_order, _, _ = detect_cycles_kahn(task_ids, deps_map)
    anc: dict[str, set[str]] = {tid: set() for tid in task_ids}
    for tid in topo_order:
        parents = set(deps_map.get(tid, []))
        full_anc = set(parents)
        for dep in parents:
            if dep in anc:
                full_anc.update(anc[dep])
        anc[tid] = full_anc
    return anc


def _is_passing_verification(v: Any) -> bool:
    """Return True if a verification record passed with a non-empty SHA-256 digest."""
    return (
        isinstance(v, dict)
        and v.get("exit_code") == 0
        and isinstance(v.get("log_sha256"), str)
        and len(v["log_sha256"].strip()) > 0
    )


def check_task_done_requirements(data: dict[str, Any], task: dict[str, Any]) -> list[str]:
    """Verify binary 0/100 completion requirements for a task."""
    errors: list[str] = []
    tid = task.get("id", "<unknown>")
    owner = task.get("owner_worker", "")

    verifications = task.get("verifications", [])
    if not any(_is_passing_verification(v) for v in verifications):
        errors.append(
            f"Task '{tid}' lacks a passing verification run (exit_code == 0 with non-empty log_sha256)."
        )
    elif not _is_passing_verification(verifications[-1]):
        errors.append(
            f"Task '{tid}' latest verification run did not pass "
            "(exit_code == 0 with non-empty log_sha256 required on latest verification)."
        )

    signoffs = task.get("signoffs", [])
    last_fail_idx: int | None = None
    for idx, s in enumerate(signoffs):
        if isinstance(s, dict) and s.get("verdict") == "fail":
            last_fail_idx = idx
    if last_fail_idx is not None:
        last_fail = signoffs[last_fail_idx]
        required_count = last_fail_idx + 1
        last_fail_ts = str(last_fail.get("timestamp", ""))
        has_post_fail_pass = False
        for v in verifications:
            if not _is_passing_verification(v):
                continue
            after_cnt = v.get("after_signoff_count")
            if isinstance(after_cnt, int) and not isinstance(after_cnt, bool):
                if after_cnt >= required_count:
                    has_post_fail_pass = True
                    break
            else:
                if str(v.get("timestamp", "")) >= last_fail_ts:
                    has_post_fail_pass = True
                    break
        if not has_post_fail_pass:
            fail_round = last_fail.get("round", required_count)
            errors.append(
                f"Task '{tid}' lacks a passing verification run recorded after failed sign-off round {fail_round}."
            )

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

    min_v = task.get("reopened_at_verify_count")
    if isinstance(min_v, int) and not isinstance(min_v, bool):
        if not any(_is_passing_verification(v) for v in verifications[min_v:]):
            errors.append(
                f"Task '{tid}' was reopened and lacks a fresh passing verification run after reopen."
            )

    min_s = task.get("reopened_at_signoff_count")
    if isinstance(min_s, int) and not isinstance(min_s, bool):
        has_fresh_signoff = any(
            isinstance(s, dict)
            and s.get("verdict") == "pass"
            and isinstance(s.get("verifier"), str)
            and s["verifier"].strip() != ""
            and s["verifier"] != owner
            for s in signoffs[min_s:]
        )
        if not has_fresh_signoff:
            errors.append(
                f"Task '{tid}' was reopened and lacks a fresh passing independent sign-off after reopen."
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

    for tid in sorted(tasks):
        task = tasks[tid]
        if is_task_retired(task):
            continue
        for raw_file in task.get("files", []):
            if not is_safe_repo_relpath(str(raw_file)):
                errors.append(
                    f"[ownership] Task '{tid}' has unsafe file path '{raw_file}': "
                    "must be a relative path inside the repository without '..' or drive prefixes."
                )

    anc = compute_dag_ancestors(non_retired_ids, deps_map)
    active_ownership_ids = sorted(
        tid
        for tid, t in tasks.items()
        if t.get("status") != "done"
        and not is_task_retired(t)
        and t.get("milestone") not in dropped_milestones
    )
    task_scopes: dict[str, list[str]] = {
        tid: [
            norm
            for raw in tasks[tid].get("files", [])
            if (norm := normalize_path(str(raw)))
        ]
        for tid in active_ownership_ids
    }
    for i in range(len(active_ownership_ids)):
        t1 = active_ownership_ids[i]
        scopes1 = task_scopes[t1]
        if not scopes1:
            continue
        anc1 = anc.get(t1, set())
        for j in range(i + 1, len(active_ownership_ids)):
            t2 = active_ownership_ids[j]
            scopes2 = task_scopes[t2]
            if not scopes2:
                continue
            if t1 in anc.get(t2, set()) or t2 in anc1:
                continue
            seen_pair_reports: set[tuple[str, str]] = set()
            for s1 in scopes1:
                for s2 in scopes2:
                    if scopes_overlap(s1, s2):
                        key = (s1, s2)
                        if key in seen_pair_reports:
                            continue
                        seen_pair_reports.add(key)
                        if s1 == s2:
                            errors.append(
                                f"[ownership] Overlapping non-done ownership for '{s1}': {t1}, {t2}."
                            )
                        else:
                            errors.append(
                                f"[ownership] Overlapping non-done ownership between '{s1}' and '{s2}': {t1}, {t2}."
                            )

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

    for tid in sorted(tasks):
        task = tasks[tid]
        if task.get("status") == "done":
            for done_err in check_task_done_requirements(data, task):
                errors.append(f"[binary-100] {done_err}")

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
            errors.append(
                f"[worker] Worker '{wname}' has invalid tier '{tier}' (must be 1, 2, or 3)."
            )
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
