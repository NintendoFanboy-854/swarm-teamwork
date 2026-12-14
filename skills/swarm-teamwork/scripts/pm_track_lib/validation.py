"""Task graph cycle detection, worker load checks, metrics evaluation, and schedule validation."""

from __future__ import annotations

from collections import deque
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .storage import (
    COMPLEXITY_LOAD_WEIGHTS,
    EPSILON,
    RECALL_ROTATION_BUDGETS,
    VALID_RECALL_TIERS,
    get_anchor_mirror_path,
    infer_model_vendor,
    is_cooldown_active,
    is_milestone_closed,
    is_milestone_dropped,
    is_safe_repo_relpath,
    is_task_inactive,
    is_valid_worker_name,
    normalize_path,
    resolve_model_dimensions,
    scopes_overlap,
)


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


def same_competitive_group(task_a: dict[str, Any], task_b: dict[str, Any]) -> bool:
    """Return True if both tasks belong to the same non-empty competitive group."""
    ga = str(task_a.get("competitive_group") or "").strip()
    gb = str(task_b.get("competitive_group") or "").strip()
    return bool(ga) and ga == gb


def compute_dag_blocking(
    task_ids: list[str], deps_map: dict[str, list[str]]
) -> dict[str, tuple[int, int]]:
    """Compute (blocks_count, chain_depth) for every task in task_ids."""
    node_set = set(task_ids)
    successors: dict[str, list[str]] = {tid: [] for tid in task_ids}
    for tid in task_ids:
        seen_deps: set[str] = set()
        for dep in deps_map.get(tid, []):
            if dep in node_set and dep not in seen_deps:
                seen_deps.add(dep)
                successors[dep].append(tid)
    topo_order, _, _ = detect_cycles_kahn(task_ids, deps_map)
    desc: dict[str, set[str]] = {tid: set() for tid in task_ids}
    depth: dict[str, int] = {tid: 0 for tid in task_ids}
    for tid in reversed(topo_order):
        d_set: set[str] = set()
        max_d = 0
        for succ in successors[tid]:
            d_set.add(succ)
            d_set.update(desc[succ])
            cand = 1 + depth[succ]
            if cand > max_d:
                max_d = cand
        desc[tid] = d_set
        depth[tid] = max_d
    return {tid: (len(desc[tid]), depth[tid]) for tid in task_ids}


def compute_worker_staleness(
    data: dict[str, Any],
    worker_name: str,
    catalog_models: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute task load, sequence span, and rotation recommendation for a worker."""
    workers = data.get("workers", {})
    worker = workers.get(worker_name) if isinstance(workers, dict) else None
    if not isinstance(worker, dict):
        budget = RECALL_ROTATION_BUDGETS["unknown"]
        return {
            "worker": worker_name,
            "model": "",
            "recall_tier": "unknown",
            "tasks_handled": 0,
            "load": 0,
            "load_limit": budget["load"],
            "seq_span": 0,
            "seq_limit": budget["seq"],
            "should_rotate": False,
            "reason": "",
        }
    model_id = str(worker.get("model") or "").strip()
    dims = resolve_model_dimensions(model_id, catalog_models)
    raw_tier = str(worker.get("recall_tier") or "").strip().lower()
    if raw_tier in VALID_RECALL_TIERS and raw_tier != "unknown":
        tier = raw_tier
    else:
        tier = dims["long_context_recall"]
    budget = RECALL_ROTATION_BUDGETS.get(tier, RECALL_ROTATION_BUDGETS["unknown"])
    load_limit = int(dims["context_load_capacity"] or budget["load"])
    seq_limit = int(dims["context_seq_capacity"] or budget["seq"])

    tasks_handled = 0
    load = 0
    for task in data.get("tasks", {}).values():
        if not isinstance(task, dict) or is_task_inactive(task):
            continue
        comp = str(task.get("complexity") or "coupled").strip().lower()
        weight = COMPLEXITY_LOAD_WEIGHTS.get(comp, 2)
        if str(task.get("owner_worker") or "").strip() == worker_name and task.get("status") in (
            "in_progress",
            "in_review",
            "done",
            "blocked",
        ):
            tasks_handled += 1
            load += weight
        for review in task.get("reviews", []):
            if isinstance(review, dict) and str(review.get("reviewer") or "").strip() == worker_name:
                tasks_handled += 1
                load += weight

    last_seq = int(data.get("last_milestone_seq", 0))
    spawn_seq = int(worker.get("spawn_seq", 0))
    seq_span = max(0, last_seq - spawn_seq)
    role_low = str(worker.get("role") or "").strip().lower()
    is_monitor = worker_name == "monitor" or "monitor" in role_low

    reasons: list[str] = []
    if load >= load_limit:
        reasons.append(f"load {load}/{load_limit}")
    if seq_span >= seq_limit:
        reasons.append(f"seq span {seq_span}/{seq_limit}")
    should_rotate = (
        worker.get("status") == "active" and not is_monitor and bool(reasons)
    )
    return {
        "worker": worker_name,
        "model": model_id,
        "recall_tier": tier,
        "tasks_handled": tasks_handled,
        "load": load,
        "load_limit": load_limit,
        "seq_span": seq_span,
        "seq_limit": seq_limit,
        "should_rotate": should_rotate,
        "reason": "; ".join(reasons),
    }


def parse_metrics_input(raw: str) -> dict[str, float]:
    """Parse --metrics JSON object or comma-separated key=value pairs into floats."""
    cleaned = str(raw or "").strip()
    if not cleaned:
        raise ValueError("--metrics must be non-empty.")
    parsed: dict[str, float] = {}
    if cleaned.startswith("{"):
        try:
            obj = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON in --metrics: {exc}") from exc
        if not isinstance(obj, dict) or not obj:
            raise ValueError("--metrics JSON must be a non-empty object.")
        for key, val in obj.items():
            k = str(key).strip()
            if not k:
                raise ValueError("Metric name in --metrics must be non-empty.")
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(f"Metric '{k}' value must be numeric.")
            parsed[k] = float(val)
        return parsed
    for part in cleaned.split(","):
        piece = part.strip()
        if not piece:
            continue
        if "=" not in piece:
            raise ValueError(f"Invalid metric pair '{piece}'. Expected key=value or JSON object.")
        k, v = piece.split("=", 1)
        k = k.strip()
        if not k:
            raise ValueError(f"Empty metric name in '{piece}'.")
        try:
            parsed[k] = float(v.strip())
        except ValueError as exc:
            raise ValueError(f"Metric '{k}' value '{v.strip()}' is not numeric.") from exc
    if not parsed:
        raise ValueError("--metrics did not contain any key=value pairs.")
    return parsed


def evaluate_metrics(
    provided: dict[str, float], baselines: dict[str, Any]
) -> tuple[bool, list[dict[str, Any]], str]:
    """Evaluate provided metric values against registered baselines."""
    results: list[dict[str, Any]] = []
    details: list[str] = []
    all_passed = True
    for name in sorted(provided):
        val = float(provided[name])
        base = baselines.get(name) if isinstance(baselines, dict) else None
        if (
            isinstance(base, dict)
            and base.get("op") in ("min", "max")
            and base.get("target") is not None
        ):
            op = str(base["op"])
            target = float(base["target"])
            unit = str(base.get("unit") or "").strip()
            passed = (val >= target - EPSILON) if op == "min" else (val <= target + EPSILON)
            if not passed:
                all_passed = False
            sym = ">=" if op == "min" else "<="
            suffix = f" {unit}" if unit else ""
            status = "PASS" if passed else "FAIL"
            details.append(f"{name}={val:g}{suffix} ({sym} {target:g}{suffix}: {status})")
            results.append(
                {
                    "name": name,
                    "value": val,
                    "op": op,
                    "target": target,
                    "unit": unit,
                    "passed": passed,
                }
            )
        else:
            details.append(f"{name}={val:g} (no baseline)")
            results.append(
                {
                    "name": name,
                    "value": val,
                    "op": None,
                    "target": None,
                    "unit": "",
                    "passed": True,
                }
            )
    header = "[pm_track --metrics] PASSED: " if all_passed else "[pm_track --metrics] FAILED: "
    return all_passed, results, header + "; ".join(details)


def find_competitive_inherit_warnings(data: dict[str, Any]) -> list[str]:
    """Return warnings when two active tasks in one competitive group share workspace inherit."""
    tasks = data.get("tasks", {})
    workers = data.get("workers", {})
    milestones = data.get("milestones", {})
    dropped_ms = {mid for mid, m in milestones.items() if is_milestone_dropped(m)}
    groups: dict[str, list[str]] = {}
    for tid in sorted(tasks):
        task = tasks[tid]
        gid = str(task.get("competitive_group") or "").strip()
        if (
            not gid
            or is_task_inactive(task)
            or task.get("milestone") in dropped_ms
            or task.get("status") not in ("in_progress", "in_review")
        ):
            continue
        owner = str(task.get("owner_worker") or "").strip()
        w = workers.get(owner) if owner else None
        if isinstance(w, dict) and w.get("status") == "active" and w.get("workspace") == "inherit":
            groups.setdefault(gid, []).append(f"{tid} ({owner})")
    return [
        f"Competitive group '{gid}' has multiple active tasks on 'workspace: inherit': "
        f"{', '.join(entries)}. Use workspace 'share' or 'branch' to avoid file conflicts."
        for gid, entries in sorted(groups.items())
        if len(entries) >= 2
    ]


def find_low_quota_warnings(
    data: dict[str, Any], catalog_models: dict[str, Any] | None = None
) -> list[str]:
    """Return low-quota (<20%) warnings for active vendors during parallel work."""
    quotas = data.get("vendor_quotas", {})
    if not isinstance(quotas, dict) or not quotas:
        return []
    cooldowns = data.get("vendor_cooldowns", {})
    active_vendors: set[str] = set()
    for w in data.get("workers", {}).values():
        if isinstance(w, dict) and w.get("status") == "active":
            vendor = infer_model_vendor(str(w.get("model") or ""), catalog_models)
            if vendor:
                active_vendors.add(vendor)
    candidate_vendors = [v for v in sorted(quotas) if v in active_vendors] if active_vendors else []
    if not candidate_vendors:
        candidate_vendors = [
            v
            for v in sorted(quotas)
            if not (isinstance(cooldowns, dict) and v in cooldowns and is_cooldown_active(cooldowns[v]))
        ]
    low: list[str] = []
    for vendor in candidate_vendors:
        info = quotas.get(vendor)
        if not isinstance(info, dict):
            continue
        pct = info.get("max_remaining_pct")
        if isinstance(pct, (int, float)) and not isinstance(pct, bool) and float(pct) < 20.0:
            low.append(f"{vendor} ({float(pct):g}%)")
    if not low:
        return []
    return [
        f"Active vendor quota is below 20% while starting concurrent in_progress work: "
        f"{', '.join(low)}. Consider limiting parallel tasks or switching vendors."
    ]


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

    reviews = task.get("reviews", [])
    last_fail_idx: int | None = None
    for idx, rev in enumerate(reviews):
        if isinstance(rev, dict) and rev.get("result") == "fail":
            last_fail_idx = idx
    if last_fail_idx is not None:
        last_fail = reviews[last_fail_idx]
        required_count = last_fail_idx + 1
        has_post_fail_pass = any(
            _is_passing_verification(v)
            and isinstance(v.get("after_review_count"), int)
            and not isinstance(v.get("after_review_count"), bool)
            and v["after_review_count"] >= required_count
            for v in verifications
        )
        if not has_post_fail_pass:
            fail_round = last_fail.get("round", required_count)
            errors.append(
                f"Task '{tid}' lacks a passing verification run recorded after failed review round {fail_round}."
            )

    valid_pass_reviews = [
        r
        for r in reviews
        if isinstance(r, dict)
        and r.get("result") == "pass"
        and isinstance(r.get("reviewer"), str)
        and r["reviewer"].strip() != ""
        and r["reviewer"] != owner
    ]
    latest_review = reviews[-1] if reviews else None
    latest_is_valid_pass = (
        isinstance(latest_review, dict)
        and latest_review.get("result") == "pass"
        and isinstance(latest_review.get("reviewer"), str)
        and latest_review["reviewer"].strip() != ""
        and latest_review["reviewer"] != owner
    )
    if not valid_pass_reviews:
        errors.append(
            f"Task '{tid}' lacks a passing independent review "
            f"(reviewer must differ from owner_worker '{owner}')."
        )
    elif not latest_is_valid_pass:
        errors.append(
            f"Task '{tid}' latest review is not a passing independent review."
        )

    min_v = task.get("reopened_at_verify_count")
    if isinstance(min_v, int) and not isinstance(min_v, bool):
        if not any(_is_passing_verification(v) for v in verifications[min_v:]):
            errors.append(
                f"Task '{tid}' was reopened and lacks a fresh passing verification run after reopen."
            )

    min_r = task.get("reopened_at_review_count")
    if isinstance(min_r, int) and not isinstance(min_r, bool):
        has_fresh_review = any(
            isinstance(r, dict)
            and r.get("result") == "pass"
            and isinstance(r.get("reviewer"), str)
            and r["reviewer"].strip() != ""
            and r["reviewer"] != owner
            for r in reviews[min_r:]
        )
        if not has_fresh_review:
            errors.append(
                f"Task '{tid}' was reopened and lacks a fresh passing independent review after reopen."
            )

    tasks = data.get("tasks", {})
    gid = str(task.get("competitive_group") or "").strip()
    if gid:
        other_done = sorted(
            oid
            for oid, other in tasks.items()
            if oid != tid
            and str(other.get("competitive_group") or "").strip() == gid
            and other.get("status") == "done"
        )
        if other_done:
            errors.append(
                f"Task '{tid}' cannot be marked done because competitive group '{gid}' "
                f"already has a done winner: {', '.join(other_done)}."
            )

    if str(task.get("kind") or "feature").strip().lower() == "bugfix" and not bool(
        task.get("repro_checked", False)
    ):
        latest_pass_idx: int | None = None
        for idx in range(len(verifications) - 1, -1, -1):
            if _is_passing_verification(verifications[idx]):
                latest_pass_idx = idx
                break
        has_prior_repro = False
        if latest_pass_idx is not None:
            for v in verifications[:latest_pass_idx]:
                if isinstance(v, dict) and v.get("repro_fail") is True and v.get("exit_code") != 0:
                    has_prior_repro = True
                    break
        if not has_prior_repro:
            errors.append(
                f"Bugfix task '{tid}' requires a prior failing reproduction run (--repro-fail "
                "with non-zero exit) before the latest passing verification, or --repro-checked."
            )

    for dep_id in task.get("deps", []):
        dep_task = tasks.get(dep_id)
        if dep_task is None:
            errors.append(f"Task '{tid}' depends on missing task '{dep_id}'.")
        elif dep_task.get("status") != "done":
            errors.append(
                f"Task '{tid}' dependency '{dep_id}' is '{dep_task.get('status')}', not 'done'."
            )

    bound_repo = str(data.get("repo_dir") or "").strip()
    has_files = any(str(f).strip() for f in task.get("files", []))
    if bound_repo and has_files and not str(task.get("file_check_skipped_reason") or "").strip():
        base_v = verifications[min_v:] if isinstance(min_v, int) and not isinstance(min_v, bool) else verifications
        req_cnt = (last_fail_idx + 1) if last_fail_idx is not None else 0
        rel_v = [
            v for v in base_v
            if req_cnt == 0
            or (isinstance(v, dict) and isinstance(v.get("after_review_count"), int)
                and not isinstance(v.get("after_review_count"), bool) and v["after_review_count"] >= req_cnt)
        ]
        if not any(_is_passing_verification(v) and v.get("file_check_passed") is True for v in rel_v):
            errors.append(
                f"Task '{tid}' requires passing git file-scope proof (file_check_passed) for bound repo_dir. "
                "Run 'run-verify --check-files', 'complete-task --check-files', or pass '--skip-file-check --reason <text>'."
            )

    return errors


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _url_host(locator: str) -> str:
    parsed = urlparse(str(locator or "").strip())
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    return (parsed.hostname or "").strip().lower().rstrip(".")


def _blocked_domain_match(host: str, blocked_domains: list[str]) -> str | None:
    if not host or not isinstance(blocked_domains, list):
        return None
    for raw_d in blocked_domains:
        dom = str(raw_d or "").strip().lower().lstrip(".").rstrip(".")
        if dom and (host == dom or host.endswith("." + dom)):
            return dom
    return None


def check_anchor_mirror(data: dict[str, Any], state_path: Path | None) -> list[str]:
    """Verify schedule.json request_anchor matches the external anchor mirror when present."""
    if state_path is None:
        return []
    mirror_path = get_anchor_mirror_path(state_path)
    if not mirror_path.is_file():
        return []
    prefix = "[request] schedule.json request_anchor does not match external anchor record"
    try:
        mirror = json.loads(mirror_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [f"{prefix} (corrupt anchor record at '{mirror_path.as_posix()}')."]
    if not isinstance(mirror, dict):
        return [f"{prefix} (invalid anchor record at '{mirror_path.as_posix()}')."]
    anchor = data.get("request_anchor")
    if not isinstance(anchor, dict) or anchor.get("locked") is not True:
        return [f"{prefix} (anchor is not locked)."]
    if str(anchor.get("core_goal") or "").strip() != str(mirror.get("core_goal") or "").strip():
        return [f"{prefix} (core_goal mismatch)."]
    if bool(anchor.get("provisional", False)) != bool(mirror.get("provisional", False)):
        return [f"{prefix} (provisional flag mismatch)."]
    exp_sha = str(mirror.get("request_sha256") or "").strip()
    if exp_sha and str(anchor.get("request_sha256") or "").strip() != exp_sha:
        return [f"{prefix} (request_sha256 mismatch)."]
    if "baseline_must" in mirror:
        a_bm = anchor.get("baseline_must") if isinstance(anchor.get("baseline_must"), dict) else {}
        m_bm = mirror.get("baseline_must") if isinstance(mirror.get("baseline_must"), dict) else {}
        if a_bm != m_bm:
            return [f"{prefix} (baseline_must mismatch)."]
    return []


def validate_schedule(
    data: dict[str, Any], check_completion: bool = False, state_path: Path | None = None
) -> list[str]:
    """Validate all schedule invariants and return a list of error strings."""
    errors: list[str] = []
    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})
    issues: dict[str, Any] = data.get("issues", {})

    dropped_milestones = {
        mid for mid, m in milestones.items() if is_milestone_dropped(m)
    }

    for tid in sorted(tasks):
        task = tasks[tid]
        ms_id = task.get("milestone")
        if ms_id not in milestones:
            errors.append(f"[deps] Task '{tid}' references unknown milestone '{ms_id}'.")
        task_inactive = is_task_inactive(task)
        for dep_id in task.get("deps", []):
            if dep_id not in tasks:
                errors.append(f"[deps] Task '{tid}' depends on missing task '{dep_id}'.")
            elif not task_inactive and is_task_inactive(tasks[dep_id]):
                errors.append(
                    f"[deps] Active task '{tid}' depends on inactive task '{dep_id}' "
                    f"(status '{tasks[dep_id].get('status')}')."
                )

    active_ids = sorted(tid for tid, t in tasks.items() if not is_task_inactive(t))
    active_set = set(active_ids)
    deps_map = {
        tid: [d for d in tasks[tid].get("deps", []) if d in active_set]
        for tid in active_ids
    }
    _, cycle_nodes, blocked_nodes = detect_cycles_kahn(active_ids, deps_map)
    if cycle_nodes:
        msg = f"[dag] Cycle detected involving tasks: {', '.join(cycle_nodes)}."
        if blocked_nodes:
            msg += f" Downstream blocked tasks: {', '.join(blocked_nodes)}."
        errors.append(msg)

    for tid in sorted(tasks):
        task = tasks[tid]
        if is_task_inactive(task):
            continue
        for raw_file in task.get("files", []):
            if not is_safe_repo_relpath(str(raw_file)):
                errors.append(
                    f"[ownership] Task '{tid}' has unsafe file path '{raw_file}': "
                    "must be a relative path inside the repository without '..' or drive prefixes."
                )

    anc = compute_dag_ancestors(active_ids, deps_map)
    active_ownership_ids = sorted(
        tid
        for tid, t in tasks.items()
        if t.get("status") != "done"
        and not is_task_inactive(t)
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
            if same_competitive_group(tasks[t1], tasks[t2]):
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

    wip_limits = data.get("wip_limits") if isinstance(data.get("wip_limits"), dict) else {}
    wip_author = int(wip_limits.get("author", 3))
    wip_review = int(wip_limits.get("review", 2))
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

    comp_done: dict[str, list[str]] = {}
    for tid in sorted(tasks):
        task = tasks[tid]
        gid = str(task.get("competitive_group") or "").strip()
        if gid and task.get("status") == "done":
            comp_done.setdefault(gid, []).append(tid)
    for gid, done_ids in sorted(comp_done.items()):
        if len(done_ids) > 1:
            errors.append(
                f"[competitive] Competitive group '{gid}' has multiple done tasks: "
                f"{', '.join(done_ids)} (at most one winner allowed)."
            )

    closed_milestones = {
        mid for mid, m in milestones.items() if is_milestone_closed(m)
    }
    inactive_milestones = closed_milestones | dropped_milestones
    for mid in sorted(closed_milestones):
        for iid in sorted(issues):
            item = issues[iid]
            if (
                item.get("milestone") == mid
                and item.get("status") == "open"
                and item.get("severity") == "high"
            ):
                errors.append(
                    f"[milestone] Closed milestone '{mid}' has open high-severity issue '{iid}': "
                    f"{item.get('title', '')}."
                )

        for tid in sorted(tasks):
            t = tasks[tid]
            if (
                t.get("milestone") == mid
                and t.get("status") != "done"
                and not is_task_inactive(t)
            ):
                errors.append(
                    f"[milestone] Closed milestone '{mid}' has incomplete task '{tid}' "
                    f"(status '{t.get('status')}')."
                )

        ms_task_owners = {
            t.get("owner_worker")
            for t in tasks.values()
            if t.get("milestone") == mid
            and not is_task_inactive(t)
            and t.get("owner_worker")
        }
        other_active_task_owners = {
            t.get("owner_worker")
            for t in tasks.values()
            if t.get("milestone") not in inactive_milestones
            and t.get("status") != "done"
            and not is_task_inactive(t)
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

    anchor = data.get("request_anchor")
    if isinstance(anchor, dict) and anchor.get("locked") is True:
        req_file = str(anchor.get("request_file") or "").strip()
        expected_sha = str(anchor.get("request_sha256") or "").strip()
        if req_file:
            req_path = Path(req_file)
            if not req_path.is_file():
                errors.append(f"[request] Locked request file '{req_file}' not found.")
            elif expected_sha:
                actual_sha = _file_sha256(req_path)
                if actual_sha != expected_sha:
                    errors.append(
                        f"[request] Locked request file '{req_file}' SHA-256 mismatch "
                        f"(expected {expected_sha[:12]}, got {actual_sha[:12]})."
                    )
    errors.extend(check_anchor_mirror(data, state_path))

    requirements = data.get("requirements") if isinstance(data.get("requirements"), dict) else {}
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    blocked_domains = data.get("blocked_domains") if isinstance(data.get("blocked_domains"), list) else []

    for sid in sorted(sources):
        src = sources[sid]
        if not isinstance(src, dict):
            continue
        host = _url_host(str(src.get("locator") or ""))
        matched_dom = _blocked_domain_match(host, blocked_domains)
        if matched_dom is not None:
            errors.append(
                f"[sources] Source '{sid}' locator host '{host}' matches blocked domain '{matched_dom}'."
            )

    req_active_links: dict[str, list[str]] = {rid: [] for rid in requirements}
    req_done_links: dict[str, list[str]] = {rid: [] for rid in requirements}
    for tid in sorted(tasks):
        task = tasks[tid]
        if is_task_inactive(task):
            continue
        raw_reqs = task.get("reqs")
        if isinstance(raw_reqs, list):
            for rid in raw_reqs:
                if rid not in requirements:
                    errors.append(
                        f"[requirements] Task '{tid}' references unknown requirement '{rid}'."
                    )
                else:
                    rec = requirements[rid]
                    if rec.get("kind") == "wont" or rec.get("status") == "dropped":
                        errors.append(
                            f"[requirements] Task '{tid}' links to excluded or dropped requirement '{rid}'."
                        )
                    else:
                        req_active_links[rid].append(tid)
                        if task.get("status") == "done":
                            req_done_links[rid].append(tid)
        raw_srcs = task.get("sources")
        if isinstance(raw_srcs, list):
            valid_task_srcs: list[str] = []
            for sid in raw_srcs:
                if sid not in sources:
                    errors.append(f"[sources] Task '{tid}' references unknown source '{sid}'.")
                else:
                    valid_task_srcs.append(sid)
            if task.get("status") == "done" and valid_task_srcs:
                if all(
                    sources[sid].get("tier") == 3 and not sources[sid].get("verified")
                    for sid in valid_task_srcs
                ):
                    errors.append(
                        f"[sources] Done task '{tid}' relies only on unverified Tier 3 source(s): "
                        f"{', '.join(valid_task_srcs)}."
                    )

    for rid in sorted(requirements):
        rec = requirements[rid]
        if not isinstance(rec, dict):
            continue
        raw_rsrcs = rec.get("sources")
        valid_req_srcs: list[str] = []
        if isinstance(raw_rsrcs, list):
            for sid in raw_rsrcs:
                if sid not in sources:
                    errors.append(
                        f"[sources] Requirement '{rid}' references unknown source '{sid}'."
                    )
                else:
                    valid_req_srcs.append(sid)
        if rec.get("status") == "active" and rec.get("kind") == "must":
            if not req_active_links.get(rid):
                errors.append(
                    f"[requirements] Active 'must' requirement '{rid}' has no active linked task."
                )
            if valid_req_srcs and all(
                sources[sid].get("tier") == 3 and not sources[sid].get("verified")
                for sid in valid_req_srcs
            ):
                errors.append(
                    f"[sources] Active 'must' requirement '{rid}' relies only on unverified Tier 3 source(s): "
                    f"{', '.join(valid_req_srcs)}."
                )

    if check_completion:
        if not (isinstance(anchor, dict) and anchor.get("locked") is True):
            errors.append("[completion] Request anchor is not locked. Run 'lock-request --goal <text>' first.")
        elif anchor.get("provisional") is True:
            errors.append("[completion] Request anchor is still provisional. Confirm all --user-check milestones first.")
        for mid in sorted(milestones):
            ms = milestones[mid]
            if isinstance(ms, dict) and not is_milestone_dropped(ms) and ms.get("needs_user_check") is True and not ms.get("intent_confirmed"):
                errors.append(
                    f"[completion] Milestone '{mid}' has unconfirmed --user-check intent. "
                    f"Run 'confirm-intent --milestone {mid} --note <text>' first."
                )
        active_must_ids = [
            rid for rid in sorted(requirements)
            if isinstance(requirements[rid], dict) and requirements[rid].get("status") == "active" and requirements[rid].get("kind") == "must"
        ]
        if not active_must_ids:
            errors.append("[completion] At least one active 'must' requirement must be registered and completed.")
        for rid in active_must_ids:
            if not req_done_links.get(rid):
                errors.append(f"[completion] Active 'must' requirement '{rid}' has no done task.")

    return errors
