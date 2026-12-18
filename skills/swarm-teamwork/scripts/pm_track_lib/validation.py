"""DAG cycle detection, role-reuse boundaries, metrics evaluation, task gates, and schedule validation."""

from __future__ import annotations

from collections import deque
import json
from pathlib import Path
from typing import Any

from .roles import ROLE_SPECS, canonicalize_role, is_monitor_worker
from .storage import (
    EPSILON,
    VALID_INTEGRITY_MODES,
    VALID_LOCALES,
    VALID_VCS_MODES,
    compute_file_sha256,
    extract_url_host,
    host_matches_blocked,
    infer_model_vendor,
    is_cooldown_active,
    is_exact_int,
    is_milestone_closed,
    is_milestone_dropped,
    is_num,
    is_safe_repo_relpath,
    is_task_inactive,
    is_valid_resource_lock_name,
    is_valid_worker_name,
    normalize_path,
    scopes_overlap,
)
from .transcript_audit import is_safe_path_under, resolve_transcript_files


def detect_cycles_kahn(
    task_ids: list[str], deps_map: dict[str, list[str]]
) -> tuple[list[str], list[str], list[str]]:
    """Run Kahn topological sort and return (topo_order, cycle_nodes, blocked_downstream_nodes)."""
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
        cur = queue.popleft()
        topo_order.append(cur)
        for nxt in sorted(successors[cur]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)

    if len(topo_order) == len(task_ids):
        return topo_order, [], []

    remaining = node_set - set(topo_order)
    out_degree = {tid: sum(1 for s in successors[tid] if s in remaining) for tid in remaining}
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
    return topo_order, sorted(remaining - pruned), sorted(pruned)


def compute_dag_ancestors(task_ids: list[str], deps_map: dict[str, list[str]]) -> dict[str, set[str]]:
    topo_order, _, _ = detect_cycles_kahn(task_ids, deps_map)
    anc: dict[str, set[str]] = {tid: set() for tid in task_ids}
    for tid in topo_order:
        parents = set(deps_map.get(tid, []))
        full = set(parents)
        for dep in parents:
            if dep in anc:
                full.update(anc[dep])
        anc[tid] = full
    return anc


def compute_dag_blocking(task_ids: list[str], deps_map: dict[str, list[str]]) -> dict[str, tuple[int, int]]:
    node_set = set(task_ids)
    successors: dict[str, list[str]] = {tid: [] for tid in task_ids}
    for tid in task_ids:
        seen: set[str] = set()
        for dep in deps_map.get(tid, []):
            if dep in node_set and dep not in seen:
                seen.add(dep)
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
            max_d = max(max_d, 1 + depth[succ])
        desc[tid], depth[tid] = d_set, max_d
    return {tid: (len(desc[tid]), depth[tid]) for tid in task_ids}


def compute_dag_layers(task_ids: list[str], deps_map: dict[str, list[str]]) -> list[list[str]]:
    """Group acyclic tasks into parallel topological layers (L0 has no active deps)."""
    topo, cycle_nodes, _ = detect_cycles_kahn(task_ids, deps_map)
    if cycle_nodes:
        return []
    node_set = set(task_ids)
    layer_of: dict[str, int] = {}
    for tid in topo:
        parent_layers = [layer_of[d] for d in deps_map.get(tid, []) if d in node_set and d in layer_of]
        layer_of[tid] = (max(parent_layers) + 1) if parent_layers else 0
    if not layer_of:
        return []
    max_layer = max(layer_of.values())
    return [sorted(tid for tid, lv in layer_of.items() if lv == idx) for idx in range(max_layer + 1)]


def compute_ready_tasks(data: dict[str, Any], target_mids: list[str] | None = None) -> list[dict[str, Any]]:
    """Return todo tasks in target/active milestones whose active dependencies are all done."""
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    dropped_ms = {mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)}
    if target_mids is None:
        mset = {
            mid for mid, m in milestones.items()
            if isinstance(m, dict) and not is_milestone_closed(m) and not is_milestone_dropped(m)
        }
    else:
        mset = set(target_mids) - dropped_ms

    active_tids = sorted(
        tid for tid, t in tasks.items()
        if isinstance(t, dict) and not is_task_inactive(t) and t.get("milestone") not in dropped_ms
    )
    active_set = set(active_tids)
    deps_map = {tid: [d for d in (tasks[tid].get("deps") or []) if d in active_set] for tid in active_tids}
    _, cycle_nodes, _ = detect_cycles_kahn(active_tids, deps_map)
    blocking = compute_dag_blocking(active_tids, deps_map) if not cycle_nodes else {}

    ready: list[dict[str, Any]] = []
    for tid in active_tids:
        t = tasks[tid]
        if t.get("milestone") not in mset or t.get("status") != "todo":
            continue
        if all(tasks[d].get("status") == "done" for d in deps_map[tid]):
            blk_cnt, _ = blocking.get(tid, (0, 0))
            ready.append({
                "id": tid,
                "milestone": t.get("milestone"),
                "title": t.get("title"),
                "files": list(t.get("files") or []),
                "blocks_count": blk_cnt,
                "resource_lock": t.get("resource_lock"),
            })
    ready.sort(key=lambda item: (-int(item["blocks_count"]), str(item["id"])))
    return ready


def find_wide_scope_warnings(data: dict[str, Any]) -> list[str]:
    """Warn when an active task claims an entire code_root directory, structurally blocking parallel edits."""
    raw_roots = [normalize_path(str(cr)) for cr in (data.get("code_roots") or []) if normalize_path(str(cr))]
    if not raw_roots:
        return []
    root_set = {r.rstrip("/") for r in raw_roots}
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    dropped_ms = {mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)}
    warnings: list[str] = []
    for tid, t in sorted((data.get("tasks") or {}).items()):
        if not isinstance(t, dict) or is_task_inactive(t) or t.get("milestone") in dropped_ms:
            continue
        if t.get("status") not in ("todo", "in_progress"):
            continue
        for raw_f in t.get("files") or []:
            norm = normalize_path(str(raw_f))
            if not norm:
                continue
            stripped = norm.rstrip("/")
            if stripped.endswith("/**"):
                stripped = stripped[:-3].rstrip("/")
            elif stripped.endswith("/*"):
                stripped = stripped[:-2].rstrip("/")
            if stripped in root_set:
                warnings.append(
                    f"[scope] Task '{tid}' claims entire code_root '{norm}', which blocks concurrent tasks under '{stripped}'; "
                    "narrow files to disjoint module paths when sub-units can run in parallel."
                )
    return warnings


def same_competitive_group(task_a: dict[str, Any], task_b: dict[str, Any]) -> bool:
    ga = str(task_a.get("competitive_group") or "").strip()
    gb = str(task_b.get("competitive_group") or "").strip()
    return bool(ga) and ga == gb


def load_archived_records(
    state_path: Path | None = None, artifact_dir: Path | str | None = None
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Load archived workers, tasks, and replan_log from archive/<M>/schedule_slice.json."""
    arch_workers: dict[str, dict[str, Any]] = {}
    arch_tasks: dict[str, dict[str, Any]] = {}
    arch_replan: list[dict[str, Any]] = []
    roots: list[Path] = []
    seen_roots: set[str] = set()
    for cand in (
        (Path(str(artifact_dir).strip()) / "archive") if artifact_dir and str(artifact_dir).strip() else None,
        (state_path.parent / "archive") if state_path is not None else None,
    ):
        if cand is None:
            continue
        try:
            key = cand.resolve().as_posix()
        except OSError:
            key = cand.as_posix()
        if key not in seen_roots:
            seen_roots.add(key)
            roots.append(cand)

    for root in roots:
        if root.is_symlink() or not root.is_dir():
            continue
        rlog = root / "replan_log.jsonl"
        if is_safe_path_under(root, rlog) and rlog.is_file():
            try:
                for line in rlog.read_text(encoding="utf-8", errors="replace").splitlines():
                    s = line.strip()
                    if not s:
                        continue
                    try:
                        rec = json.loads(s)
                        if isinstance(rec, dict):
                            arch_replan.append(rec)
                    except json.JSONDecodeError:
                        continue
            except OSError:
                pass
        try:
            subdirs = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for sub in subdirs:
            if sub.is_symlink() or not sub.is_dir():
                continue
            sfile = sub / "schedule_slice.json"
            if not is_safe_path_under(root, sfile) or not sfile.is_file():
                continue
            try:
                payload = json.loads(sfile.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(payload, dict):
                continue
            for wn, wr in (payload.get("workers") or {}).items():
                if isinstance(wr, dict) and str(wn) not in arch_workers:
                    arch_workers[str(wn)] = wr
            for tid, tr in (payload.get("tasks") or {}).items():
                if not isinstance(tr, dict):
                    continue
                tkey = str(tid)
                if tkey not in arch_tasks:
                    arch_tasks[tkey] = tr
                else:
                    prev = arch_tasks[tkey]
                    if (isinstance(tr.get("cost"), dict) and not isinstance(prev.get("cost"), dict)) or len(tr.get("verifications") or []) > len(prev.get("verifications") or []):
                        arch_tasks[tkey] = tr
    return arch_workers, arch_tasks, arch_replan


def _collect_task_reviewers(task: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for r in task.get("reviews") or []:
        if isinstance(r, dict) and (v := str(r.get("reviewer") or "").strip()):
            names.add(v)
    for raw in task.get("archived_reviewers") or []:
        if (v := str(raw).strip()):
            names.add(v)
    for cr in task.get("challenge_reviews") or []:
        if isinstance(cr, dict) and (v := str(cr.get("challenger") or "").strip()):
            names.add(v)
    return names


def find_reviewer_other_tasks(
    data: dict[str, Any], reviewer: str, current_tid: str, *, state_path: Path | None = None
) -> list[str]:
    clean_rev = str(reviewer or "").strip()
    if not clean_rev:
        return []
    matched: set[str] = set()
    for tid, t in (data.get("tasks") or {}).items():
        if tid != current_tid and isinstance(t, dict) and clean_rev in _collect_task_reviewers(t):
            matched.add(str(tid))
    for item in data.get("archived_reviewers") or []:
        if isinstance(item, dict):
            if str(item.get("reviewer") or "").strip() == clean_rev:
                ot = str(item.get("task") or "").strip()
                if ot and ot != current_tid:
                    matched.add(ot)
        elif isinstance(item, str) and item.strip() == clean_rev:
            cur_task = (data.get("tasks") or {}).get(current_tid)
            if not (isinstance(cur_task, dict) and clean_rev in _collect_task_reviewers(cur_task)):
                matched.add("archived")
    if state_path is not None:
        _, arch_tasks, _ = load_archived_records(state_path=state_path)
        for tid, t in arch_tasks.items():
            if tid != current_tid and isinstance(t, dict) and clean_rev in _collect_task_reviewers(t):
                matched.add(str(tid))
    return sorted(matched)


def find_reviewer_other_lenses_on_task(task: dict[str, Any], reviewer: str, lens: str) -> list[str]:
    clean_rev = str(reviewer or "").strip()
    clean_lens = str(lens or "general").strip() or "general"
    if not clean_rev:
        return []
    other: set[str] = set()
    for r in task.get("reviews") or []:
        if isinstance(r, dict) and str(r.get("reviewer") or "").strip() == clean_rev:
            r_lens = str(r.get("lens") or "general").strip() or "general"
            if r_lens != clean_lens:
                other.add(r_lens)
    return sorted(other)


def check_reviewer_reuse(
    data: dict[str, Any], task: dict[str, Any], task_id: str, reviewer: str, lens: str, *, state_path: Path | None = None
) -> str | None:
    other_tids = find_reviewer_other_tasks(data, reviewer, task_id, state_path=state_path)
    if other_tids:
        return (
            f"Reviewer '{reviewer}' already participated on other task(s) ({', '.join(other_tids)}). "
            "Spawn a fresh reviewer per task."
        )
    other_lenses = find_reviewer_other_lenses_on_task(task, reviewer, lens)
    if other_lenses:
        return (
            f"Reviewer '{reviewer}' already reviewed lens(es) {', '.join(other_lenses)} on task '{task_id}'. "
            "Assign a distinct reviewer per lens."
        )
    return None


def find_worker_task_contributions(data: dict[str, Any], worker_name: str) -> list[str]:
    """Return active/done task references where worker_name acted as owner, reviewer, or challenger."""
    clean_w = str(worker_name or "").strip()
    if not clean_w:
        return []
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    dropped_ms = {mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)}
    hits: list[str] = []
    for tid, t in sorted((data.get("tasks") or {}).items()):
        if not isinstance(t, dict) or is_task_inactive(t) or t.get("milestone") in dropped_ms:
            continue
        if str(t.get("owner_worker") or "").strip() == clean_w:
            hits.append(f"{tid} (owner_worker)")
        if any(isinstance(r, dict) and str(r.get("reviewer") or "").strip() == clean_w for r in (t.get("reviews") or [])):
            hits.append(f"{tid} (review)")
        if any(isinstance(cr, dict) and str(cr.get("challenger") or "").strip() == clean_w for cr in (t.get("challenge_reviews") or [])):
            hits.append(f"{tid} (challenge)")
    return hits


def find_challenged_owners(task: dict[str, Any]) -> set[str]:
    return {
        str(cr.get("challenged_owner") or "").strip()
        for cr in (task.get("challenge_reviews") or [])
        if isinstance(cr, dict) and str(cr.get("decision") or "").strip().lower() == "replan"
    } - {""}


def infer_next_review_round(task: dict[str, Any], lens: str) -> int:
    """Infer 1-based review round for a specific lens so parallel lenses in one round share a round number."""
    clean_lens = str(lens or "general").strip() or "general"
    prior_same_lens = sum(
        1
        for r in (task.get("reviews") or [])
        if isinstance(r, dict) and (str(r.get("lens") or "general").strip() or "general") == clean_lens
    )
    return prior_same_lens + 1


def compute_consecutive_rejection_rounds(task: dict[str, Any]) -> int:
    """Count consecutive failed review rounds grouped by round number, independent of within-round recording order."""
    reviews = task.get("reviews") or []
    start_idx = int(task["reopened_at_review_count"]) if is_exact_int(task.get("reopened_at_review_count")) else 0
    for cr in task.get("challenge_reviews") or []:
        if isinstance(cr, dict) and is_exact_int(cr.get("after_review_count")):
            start_idx = max(start_idx, int(cr["after_review_count"]))
    recent = [r for r in reviews[start_idx:] if isinstance(r, dict)]
    if not recent:
        return 0
    req_lenses = {str(x).strip() for x in (task.get("review_lenses") or []) if str(x).strip()}
    by_round: dict[int, list[dict[str, Any]]] = {}
    for idx, r in enumerate(recent, start=1):
        rn = int(r["round"]) if is_exact_int(r.get("round")) and int(r["round"]) > 0 else idx
        by_round.setdefault(rn, []).append(r)
    consec = 0
    for rn in sorted(by_round):
        rlist = by_round[rn]
        if any(str(r.get("result") or "").strip().lower() == "fail" for r in rlist):
            consec += 1
        else:
            passed = {
                (str(r.get("lens") or "general").strip() or "general")
                for r in rlist
                if str(r.get("result") or "").strip().lower() == "pass"
            }
            if not req_lenses or req_lenses.issubset(passed):
                consec = 0
    return consec


def _tasks_share_file_scope(task_a: dict[str, Any], task_b: dict[str, Any]) -> bool:
    fa = [n for f in (task_a.get("files") or []) if (n := normalize_path(str(f)))]
    fb = [n for f in (task_b.get("files") or []) if (n := normalize_path(str(f)))]
    return any(scopes_overlap(a, b) for a in fa for b in fb)


def check_author_reuse_transition(
    data: dict[str, Any], task: dict[str, Any], *, target_status: str
) -> str | None:
    tid = str(task.get("id") or "")
    owner = str(task.get("owner_worker") or "").strip()
    ms_id = str(task.get("milestone") or "").strip()
    if not owner:
        return None
    owner_rec = (data.get("workers") or {}).get(owner)
    if isinstance(owner_rec, dict) and owner_rec.get("discarded") is True:
        return f"Worker '{owner}' was marked discarded and cannot own or complete task '{tid}'."
    if owner in find_challenged_owners(task):
        return (
            f"Task '{tid}' resolved an architecture challenge while owned by '{owner}'. "
            f"Assign a fresh fixer via 'pm_track.py plan' before resuming or completing."
        )
    milestones = data.get("milestones") or {}
    dropped_ms = {mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)}
    my_deps = {str(d).strip() for d in (task.get("deps") or []) if str(d).strip()}
    prior_done_same_ms: list[tuple[str, dict[str, Any]]] = []
    for other_id, other in sorted((data.get("tasks") or {}).items()):
        if other_id == tid or not isinstance(other, dict) or is_task_inactive(other) or other.get("milestone") in dropped_ms:
            continue
        if str(other.get("owner_worker") or "").strip() != owner:
            continue
        if target_status in ("in_progress", "in_review") and other.get("status") in ("in_progress", "in_review"):
            return f"Worker '{owner}' already owns active in-flight task '{other_id}' ({other.get('status')}). Finish it first or spawn a fresh implementer."
        other_ms = str(other.get("milestone") or "").strip()
        other_worked = other.get("status") == "done" or bool(other.get("verifications")) or bool(other.get("reviews"))
        if other_worked and other_ms != ms_id:
            return (
                f"Cross-milestone author reuse is blocked for '{owner}' on task '{tid}' (milestone '{ms_id}'): "
                f"'{owner}' already worked on task '{other_id}' in milestone '{other_ms}'. Spawn a fresh implementer."
            )
        if other_ms == ms_id and other.get("status") == "done":
            prior_done_same_ms.append((other_id, other))
    if prior_done_same_ms and task.get("status") != "done":
        if not any(pid in my_deps or _tasks_share_file_scope(task, ptask) for pid, ptask in prior_done_same_ms):
            prior_list = ", ".join(pid for pid, _ in prior_done_same_ms)
            return (
                f"Unrelated same-milestone author reuse is blocked for '{owner}' on task '{tid}': "
                f"'{tid}' has no direct deps or files overlap with completed task(s) ({prior_list}). Spawn a fresh implementer."
            )
    return None


def compute_worker_reuse_facts(
    data: dict[str, Any], transcript_dir: Path | str | None = None
) -> dict[str, dict[str, Any]]:
    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    active_tasks = [t for t in tasks.values() if isinstance(t, dict) and not is_task_inactive(t)]
    facts: dict[str, dict[str, Any]] = {}
    for wname in sorted(workers):
        worker = workers[wname]
        if not isinstance(worker, dict) or worker.get("status") != "active":
            continue
        owned = [t for t in active_tasks if str(t.get("owner_worker") or "").strip() == wname]
        reviewed = [
            t for t in active_tasks
            if any(isinstance(r, dict) and str(r.get("reviewer") or "").strip() == wname for r in (t.get("reviews") or []))
        ]
        active_rej = any(t.get("status") != "done" and int(t.get("rejection_rounds", 0)) > 0 for t in owned)
        any_rej = any(
            int(t.get("rejection_rounds", 0)) > 0
            or any(isinstance(r, dict) and r.get("result") == "fail" for r in (t.get("reviews") or []))
            for t in owned
        )
        conv_id = str(worker.get("conversation_id") or "").strip()
        files = resolve_transcript_files(conv_id, transcript_dir=transcript_dir) if conv_id else []
        tkb = round(sum(p.stat().st_size for p in files) / 1024.0, 2) if files else None
        facts[wname] = {
            "worker": wname,
            "role": str(worker.get("role") or "").strip(),
            "model": str(worker.get("model") or "").strip(),
            "tasks_handled": len(owned) + len(reviewed),
            "reused_after_rejection": active_rej or (any_rej and len(owned) >= 2),
            "transcript_kb": tkb,
        }
    return facts


def find_worker_reuse_warnings(
    data: dict[str, Any], transcript_dir: Path | str | None = None
) -> list[str]:
    facts = compute_worker_reuse_facts(data, transcript_dir=transcript_dir)
    milestones = data.get("milestones") or {}
    closed_ms = sorted(mid for mid, ms in milestones.items() if isinstance(ms, dict) and is_milestone_closed(ms))
    max_closed = max((str(milestones[mid].get("closed_at") or "") for mid in closed_ms), default="")
    workers = data.get("workers") or {}
    warnings: list[str] = []
    for wname, info in sorted(facts.items()):
        wrec = workers.get(wname) if isinstance(workers, dict) else None
        if is_monitor_worker(wname, wrec if isinstance(wrec, dict) else None):
            if closed_ms:
                added_at = str(wrec.get("added_at") or "") if isinstance(wrec, dict) else ""
                if not max_closed or not added_at or added_at <= max_closed:
                    kb = f", transcript_kb={info['transcript_kb']}" if info["transcript_kb"] is not None else ""
                    warnings.append(f"[worker-reuse] Active monitor '{wname}' spans closed milestone(s) ({', '.join(closed_ms)}{kb}); destroy and rotate at wave close.")
            continue
        if info["reused_after_rejection"] or info["tasks_handled"] >= 2:
            parts = [f"tasks_handled={info['tasks_handled']}", f"reused_after_rejection={info['reused_after_rejection']}"]
            if info["transcript_kb"] is not None:
                parts.append(f"transcript_kb={info['transcript_kb']}")
            warnings.append(f"[worker-reuse] Active worker '{wname}' ({', '.join(parts)}).")
    return warnings


def parse_metrics_input(raw: str) -> dict[str, float]:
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
        for k, v in obj.items():
            key = str(k).strip()
            if not key or not is_num(v):
                raise ValueError(f"Metric '{key}' must have a non-empty name and numeric value.")
            parsed[key] = float(v)
        return parsed
    for part in cleaned.split(","):
        piece = part.strip()
        if not piece:
            continue
        if "=" not in piece:
            raise ValueError(f"Invalid metric pair '{piece}'. Expected key=value or JSON object.")
        k, v = piece.split("=", 1)
        key = k.strip()
        if not key:
            raise ValueError(f"Empty metric name in '{piece}'.")
        try:
            parsed[key] = float(v.strip())
        except ValueError as exc:
            raise ValueError(f"Metric '{key}' value '{v.strip()}' is not numeric.") from exc
    if not parsed:
        raise ValueError("--metrics did not contain any key=value pairs.")
    return parsed


def evaluate_metrics(
    provided: dict[str, float], baselines: dict[str, Any]
) -> tuple[bool, list[dict[str, Any]], str]:
    results: list[dict[str, Any]] = []
    details: list[str] = []
    all_passed = True
    for name in sorted(provided):
        val = float(provided[name])
        base = baselines.get(name) if isinstance(baselines, dict) else None
        if isinstance(base, dict) and (base.get("min") is not None or base.get("max") is not None):
            min_v = float(base["min"]) if base.get("min") is not None else None
            max_v = float(base["max"]) if base.get("max") is not None else None
            unit = str(base.get("unit") or "").strip()
            passed = (min_v is None or val >= min_v - EPSILON) and (max_v is None or val <= max_v + EPSILON)
            if not passed:
                all_passed = False
            suf = f" {unit}" if unit else ""
            bound = (
                f"[{min_v:g}, {max_v:g}]{suf}"
                if min_v is not None and max_v is not None
                else (f">= {min_v:g}{suf}" if min_v is not None else f"<= {max_v:g}{suf}")
            )
            details.append(f"{name}={val:g}{suf} ({bound}: {'PASS' if passed else 'FAIL'})")
            results.append({"name": name, "value": val, "min": min_v, "max": max_v, "unit": unit, "passed": passed})
        else:
            details.append(f"{name}={val:g} (no baseline)")
            results.append({"name": name, "value": val, "min": None, "max": None, "unit": "", "passed": True})
    hdr = "[pm_track --metrics] PASSED: " if all_passed else "[pm_track --metrics] FAILED: "
    return all_passed, results, hdr + "; ".join(details)


def is_passing_verification(v: Any) -> bool:
    return (
        isinstance(v, dict)
        and v.get("exit_code") == 0
        and isinstance(v.get("log_sha256"), str)
        and bool(v["log_sha256"].strip())
    )


def check_task_done_requirements(
    data: dict[str, Any], task: dict[str, Any], *, state_path: Path | None = None
) -> list[str]:
    """Verify binary completion gates for a task."""
    errors: list[str] = []
    tid = str(task.get("id") or "<unknown>")
    owner = str(task.get("owner_worker") or "").strip()

    if owner and owner in find_challenged_owners(task):
        errors.append(f"Task '{tid}' resolved an architecture challenge while owned by '{owner}'. Assign a fresh fixer before completing.")
    if task.get("needs_arch_challenge") is True:
        errors.append(f"Task '{tid}' requires an architecture challenge resolution before completion.")
    if task.get("awaiting_user_decision") is True:
        errors.append(f"Task '{tid}' is locked awaiting_user_decision after a challenger-verified reality conflict.")

    verifications = task.get("verifications") or []
    if not any(is_passing_verification(v) for v in verifications):
        errors.append(f"Task '{tid}' lacks a passing verification run (exit_code == 0 with non-empty log_sha256).")
    elif not is_passing_verification(verifications[-1]):
        errors.append(f"Task '{tid}' latest verification run did not pass.")

    reviews = task.get("reviews") or []
    last_fail_idx = max((i for i, r in enumerate(reviews) if isinstance(r, dict) and r.get("result") == "fail"), default=None)
    post_fail_r_start = 0
    if last_fail_idx is not None:
        req_cnt = last_fail_idx + 1
        passing_post_fail = [
            int(v["after_review_count"])
            for v in verifications
            if is_passing_verification(v) and is_exact_int(v.get("after_review_count")) and int(v["after_review_count"]) >= req_cnt
        ]
        if not passing_post_fail:
            fail_round = reviews[last_fail_idx].get("round", req_cnt)
            errors.append(f"Task '{tid}' lacks a passing verification run recorded after failed review round {fail_round}.")
            post_fail_r_start = req_cnt
        else:
            post_fail_r_start = min(passing_post_fail)

    workers_map = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    if owner and isinstance(workers_map.get(owner), dict) and workers_map[owner].get("discarded") is True:
        errors.append(f"Task '{tid}' owner_worker '{owner}' was marked discarded.")

    def _valid_pass(r: Any) -> bool:
        if not (isinstance(r, dict) and r.get("result") == "pass" and isinstance(r.get("reviewer"), str) and bool(r["reviewer"].strip()) and r["reviewer"] != owner):
            return False
        rev_rec = workers_map.get(r["reviewer"].strip())
        return not (isinstance(rev_rec, dict) and rev_rec.get("discarded") is True)

    valid_pass_reviews = [r for r in reviews if _valid_pass(r)]
    if not valid_pass_reviews:
        errors.append(f"Task '{tid}' lacks a passing independent review (reviewer must differ from owner_worker '{owner}').")
    elif not _valid_pass(reviews[-1]):
        errors.append(f"Task '{tid}' latest review is not a passing independent review.")

    min_v = task.get("reopened_at_verify_count")
    if is_exact_int(min_v) and not any(is_passing_verification(v) for v in verifications[min_v:]):
        errors.append(f"Task '{tid}' was reopened and lacks a fresh passing verification run after reopen.")
    min_r = task.get("reopened_at_review_count")
    if is_exact_int(min_r) and not any(_valid_pass(r) for r in reviews[min_r:]):
        errors.append(f"Task '{tid}' was reopened and lacks a fresh passing independent review after reopen.")

    fresh_start = max(min_r if is_exact_int(min_r) else 0, post_fail_r_start)
    fresh_reviews = [r for r in reviews[fresh_start:] if _valid_pass(r)]

    req_lenses = [str(x).strip() for x in (task.get("review_lenses") or []) if str(x).strip()]
    if req_lenses:
        passed_lenses: set[str] = set()
        req_set = set(req_lenses)
        rev_to_lenses: dict[str, set[str]] = {}
        for r in fresh_reviews:
            lv = str(r.get("lens") or "general").strip() or "general"
            passed_lenses.add(lv)
            if lv in req_set:
                rev_to_lenses.setdefault(r["reviewer"].strip(), set()).add(lv)
        missing = [ln for ln in req_lenses if ln not in passed_lenses]
        if missing:
            errors.append(f"Task '{tid}' is missing fresh passing independent review(s) for required lens(es): {', '.join(missing)}.")
        if len(req_set) >= 2:
            multi = sorted(rev for rev, lset in rev_to_lenses.items() if len(lset) >= 2)
            if multi:
                errors.append(f"Task '{tid}' reviewer(s) {', '.join(multi)} covered multiple required lenses; assign a distinct reviewer per lens.")

    seen_rev: set[str] = set()
    for r in fresh_reviews:
        rn = r["reviewer"].strip()
        if rn in seen_rev:
            continue
        seen_rev.add(rn)
        other_tids = find_reviewer_other_tasks(data, rn, tid, state_path=state_path)
        if other_tids:
            errors.append(f"Task '{tid}' reviewer '{rn}' was reused across other task(s): {', '.join(other_tids)}.")

    if task.get("require_cold_review") is True:
        iso_reviews = data.get("isolated_reviews")
        if not isinstance(iso_reviews, dict) or tid not in iso_reviews:
            errors.append(f"Task '{tid}' requires cold review (require_cold_review), but no isolated review was staged via 'pm_track.py spawn --role isolated-reviewer --sources ...'.")
        if not any(r.get("reviewer_isolated") is True for r in fresh_reviews):
            errors.append(f"Task '{tid}' requires a fresh passing isolated-reviewer review.")

    gid = str(task.get("competitive_group") or "").strip()
    if gid:
        other_done = sorted(
            oid for oid, other in (data.get("tasks") or {}).items()
            if oid != tid and isinstance(other, dict) and str(other.get("competitive_group") or "").strip() == gid and other.get("status") == "done"
        )
        if other_done:
            errors.append(f"Task '{tid}' cannot be marked done because competitive group '{gid}' already has a done winner: {', '.join(other_done)}.")

    if str(task.get("kind") or "feature").strip().lower() == "bugfix" and not bool(task.get("repro_checked", False)):
        latest_pass_idx = max((i for i, v in enumerate(verifications) if is_passing_verification(v)), default=None)
        has_repro = latest_pass_idx is not None and any(
            isinstance(v, dict) and v.get("repro_fail") is True and v.get("exit_code") != 0 for v in verifications[:latest_pass_idx]
        )
        if not has_repro:
            errors.append(f"Bugfix task '{tid}' requires a prior failing reproduction run (--repro-fail) before the latest passing verification, or --repro-checked.")

    fresh_v_start = min_v if is_exact_int(min_v) else 0
    fresh_verifs = verifications[fresh_v_start:]
    if task.get("require_adversarial") is True:
        if not any(is_passing_verification(v) and v.get("adversarial") is True for v in fresh_verifs):
            errors.append(f"Task '{tid}' requires a fresh passing adversarial verification run (--adversarial or --probe-kind).")

    req_metrics = [str(m).strip() for m in (task.get("required_metrics") or []) if str(m).strip()]
    if req_metrics:
        baselines = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
        unbounded = [m for m in req_metrics if not (isinstance(baselines.get(m), dict) and (baselines[m].get("min") is not None or baselines[m].get("max") is not None))]
        if unbounded:
            errors.append(f"Task '{tid}' required metric(s) lack registered bounds in metrics: {', '.join(unbounded)}.")
        latest_m: dict[str, float] = {}
        for v in fresh_verifs:
            if is_passing_verification(v) and isinstance(v.get("metrics"), dict):
                for mk, mv in v["metrics"].items():
                    if is_num(mv):
                        latest_m[str(mk).strip()] = float(mv)
        missing_m = [m for m in req_metrics if m not in latest_m]
        if missing_m:
            errors.append(f"Task '{tid}' is missing required metric measurements in passing verifications: {', '.join(missing_m)}.")
        else:
            ok_m, _, m_rep = evaluate_metrics({m: latest_m[m] for m in req_metrics}, baselines)
            if not ok_m:
                errors.append(f"Task '{tid}' failed required metric bounds: {m_rep}")

    return errors


def validate_schedule(
    data: dict[str, Any],
    *,
    check_completion: bool = False,
    state_path: Path | None = None,
    transcript_dir: Path | str | None = None,
) -> tuple[list[str], list[str]]:
    """Validate schedule invariants and return (errors, warnings)."""
    errors: list[str] = []
    warnings: list[str] = []

    depth = data.get("depth")
    if not is_exact_int(depth) or depth not in (1, 2, 3):
        errors.append(f"Invalid depth '{depth}' (expected 1, 2, or 3).")
    vcs = str(data.get("vcs") or "git").strip().lower()
    if vcs not in VALID_VCS_MODES:
        errors.append(f"Invalid vcs mode '{vcs}' (expected one of {', '.join(VALID_VCS_MODES)}).")
    if str(data.get("locale") or "en") not in VALID_LOCALES:
        errors.append(f"Invalid locale '{data.get('locale')}' (expected one of {', '.join(VALID_LOCALES)}).")
    if str(data.get("integrity_mode") or "development") not in VALID_INTEGRITY_MODES:
        errors.append(f"Invalid integrity_mode '{data.get('integrity_mode')}'.")

    for fp in data.get("frozen_paths") or []:
        if not is_safe_repo_relpath(str(fp)):
            errors.append(f"Unsafe frozen_paths entry '{fp}'.")
    for cr in data.get("code_roots") or []:
        if not is_safe_repo_relpath(str(cr)):
            errors.append(f"Unsafe code_roots entry '{cr}'.")

    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    reqs = data.get("requirements") if isinstance(data.get("requirements"), dict) else {}
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    issues = data.get("issues") if isinstance(data.get("issues"), dict) else {}
    blocked_domains = data.get("blocked_domains") if isinstance(data.get("blocked_domains"), list) else []

    for sid, srec in sorted(sources.items()):
        if not isinstance(srec, dict):
            continue
        host = extract_url_host(str(srec.get("locator") or ""))
        if (hit := host_matches_blocked(host, blocked_domains)) is not None:
            errors.append(f"Source '{sid}' locator host '{host}' matches blocked domain '{hit}'.")

    anchor = data.get("request_anchor") if isinstance(data.get("request_anchor"), dict) else {}
    if anchor.get("locked") and anchor.get("request_file") and anchor.get("request_sha256"):
        rpath = Path(str(anchor["request_file"]))
        if rpath.is_file():
            cur_sha = compute_file_sha256(rpath)
            if cur_sha != str(anchor["request_sha256"]):
                errors.append(f"REQUEST.md SHA-256 mismatch ({cur_sha[:12]} != locked {str(anchor['request_sha256'])[:12]}). Refresh hash via 'pm_track.py plan' (lock_request).")

    dropped_ms = {mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)}
    active_task_ids = sorted(tid for tid, t in tasks.items() if isinstance(t, dict) and not is_task_inactive(t) and t.get("milestone") not in dropped_ms)
    active_set = set(active_task_ids)
    deps_map = {tid: [d for d in (tasks[tid].get("deps") or []) if d in active_set] for tid in active_task_ids}
    _, cycle_nodes, _ = detect_cycles_kahn(active_task_ids, deps_map)
    if cycle_nodes:
        errors.append(f"Cycle detected in task DAG involving: {', '.join(cycle_nodes)}.")

    for wname, w in sorted(workers.items()):
        if not isinstance(w, dict):
            continue
        if not is_valid_worker_name(wname):
            errors.append(f"Invalid worker name '{wname}'.")
        if canonicalize_role(str(w.get("role") or ""), worker_name=wname) is None:
            errors.append(f"Worker '{wname}' has unknown role '{w.get('role')}'.")
        tier = w.get("tier")
        parent = str(w.get("parent") or "")
        if not is_exact_int(tier) or tier < 1 or (is_exact_int(depth) and tier > depth):
            errors.append(f"Worker '{wname}' tier '{tier}' out of range 1..{depth}.")
        elif tier == 1 and parent != "coordinator":
            errors.append(f"Tier 1 worker '{wname}' must have parent 'coordinator'.")
        elif tier > 1 and parent not in workers and parent not in (data.get("archived_workers") or []):
            errors.append(f"Worker '{wname}' references unknown parent '{parent}'.")

    ancestors = compute_dag_ancestors(active_task_ids, deps_map) if not cycle_nodes else {}
    for i, tid_a in enumerate(active_task_ids):
        ta = tasks[tid_a]
        if ta.get("milestone") not in milestones:
            errors.append(f"Task '{tid_a}' references unknown milestone '{ta.get('milestone')}'.")
        rlock = ta.get("resource_lock")
        if rlock is not None and str(rlock) != "" and not is_valid_resource_lock_name(str(rlock)):
            errors.append(f"Task '{tid_a}' has invalid resource_lock '{rlock}'.")
        for dep in ta.get("deps") or []:
            if dep not in tasks:
                errors.append(f"Task '{tid_a}' depends on unknown task '{dep}'.")
            elif is_task_inactive(tasks[dep]):
                errors.append(f"Task '{tid_a}' depends on inactive task '{dep}'.")
        if ta.get("status") == "done":
            errors.extend(check_task_done_requirements(data, ta, state_path=state_path))
        fa = [n for f in (ta.get("files") or []) if (n := normalize_path(str(f)))]
        if ta.get("status") in ("todo", "in_progress", "in_review") and fa:
            for tid_b in active_task_ids[i + 1 :]:
                tb = tasks[tid_b]
                if tb.get("status") not in ("todo", "in_progress", "in_review"):
                    continue
                if same_competitive_group(ta, tb):
                    continue
                if tid_b in ancestors.get(tid_a, set()) or tid_a in ancestors.get(tid_b, set()):
                    continue
                fb = [n for f in (tb.get("files") or []) if (n := normalize_path(str(f)))]
                if any(scopes_overlap(x, y) for x in fa for y in fb):
                    errors.append(f"Concurrent tasks '{tid_a}' and '{tid_b}' have overlapping files without a dependency edge or shared competitive_group.")

    wip = data.get("wip_limits") if isinstance(data.get("wip_limits"), dict) else {}
    wip_a, wip_r = int(wip.get("author", 3)), int(wip.get("review", 2))
    cnt_a = sum(1 for tid in active_task_ids if tasks[tid].get("status") == "in_progress")
    cnt_r = sum(1 for tid in active_task_ids if tasks[tid].get("status") == "in_review")
    if wip_a > 0 and cnt_a > wip_a:
        errors.append(f"WIP author limit exceeded: {cnt_a} in_progress tasks > limit {wip_a}.")
    if wip_r > 0 and cnt_r > wip_r:
        errors.append(f"WIP review limit exceeded: {cnt_r} in_review tasks > limit {wip_r}.")

    warnings.extend(find_wide_scope_warnings(data))
    warnings.extend(find_worker_reuse_warnings(data, transcript_dir=transcript_dir))

    if check_completion:
        if not anchor.get("locked"):
            errors.append("Completion check failed: request_anchor is not locked.")
        if anchor.get("provisional"):
            errors.append("Completion check failed: request_anchor is still provisional pending user_check confirmation.")
        for mid, ms in sorted(milestones.items()):
            if isinstance(ms, dict) and not is_milestone_dropped(ms) and ms.get("needs_user_check") and not ms.get("intent_confirmed"):
                errors.append(f"Completion check failed: user-check milestone '{mid}' is not confirmed.")
        not_done = [tid for tid in active_task_ids if tasks[tid].get("status") != "done"]
        if not_done:
            errors.append(f"Completion check failed: unfinished task(s): {', '.join(not_done)}.")
        open_blk = sorted(iid for iid, item in issues.items() if isinstance(item, dict) and item.get("status") == "open" and item.get("blocking"))
        if open_blk:
            errors.append(f"Completion check failed: open blocking issue(s): {', '.join(open_blk)}.")
        active_w = sorted(w for w, rec in workers.items() if isinstance(rec, dict) and rec.get("status") == "active")
        if active_w:
            errors.append(f"Completion check failed: active worker(s) still running: {', '.join(active_w)}.")
        if len(active_task_ids) >= 2:
            has_adv = any(
                any(is_passing_verification(v) and v.get("adversarial") is True for v in (tasks[tid].get("verifications") or []))
                for tid in active_task_ids
            )
            if not has_adv:
                errors.append("Completion check failed: multi-task project (>= 2 tasks) requires at least one passing adversarial verification.")
        active_must = sorted(rid for rid, r in reqs.items() if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "must")
        covered_reqs = {str(rid) for tid in active_task_ids if tasks[tid].get("status") == "done" for rid in (tasks[tid].get("reqs") or [])}
        uncovered = [rid for rid in active_must if rid not in covered_reqs]
        if uncovered:
            errors.append(f"Completion check failed: active must requirement(s) not covered by any done task: {', '.join(uncovered)}.")
        for iid, item in sorted(issues.items()):
            if isinstance(item, dict) and item.get("kind") == "assumption" and item.get("status") == "open":
                warnings.append(f"[assumptions] Open unverified assumption '{iid}' remains: {item.get('title')}")

    return errors, warnings
