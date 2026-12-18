"""DAG transcript cost telemetry, weighted critical path, per-model empirical stats, and catalog sync."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
from typing import Any
import urllib.error
import urllib.request

from .roles import AUTHOR_ROLES, REVIEWER_ROLES, canonicalize_role, is_monitor_worker
from .storage import (
    MODEL_STAT_KEYS,
    SCHEMA_VERSION,
    UPGRADEABLE_VARIANT_EVIDENCE,
    VALID_DIMENSION_TIERS,
    atomic_write_text,
    file_lock,
    get_guards_path,
    infer_model_vendor,
    is_exact_int,
    is_num,
    is_task_inactive,
    parse_iso_epoch,
    utc_now,
)
from .transcript_audit import (
    discover_swarm_members,
    iter_transcript_records,
    resolve_transcript_files,
)
from .validation import detect_cycles_kahn, load_archived_records

DEFAULT_OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
DEFAULT_LITELLM_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"

_BUCKET_INT_KEYS = ("input_tokens", "cache_read_tokens", "output_tokens", "turns", "tool_calls")
_EXTENDED_SCALAR_KEYS = (
    "escaped_regressions",
    "scope_violations",
    "first_task_runs",
    "first_task_rejections",
    "reused_task_runs",
    "reused_task_rejections",
    "author_cost_tasks",
    "pass0_input_tokens",
    "pass0_cache_read_tokens",
    "pass0_output_tokens",
    "rework_chain_input_tokens",
    "rework_chain_cache_read_tokens",
    "rework_chain_output_tokens",
    "review_input_tokens",
    "review_cache_read_tokens",
    "review_output_tokens",
    "reviewer_escaped_regressions",
)
_OWNER_UPDATE_RE = re.compile(r"owner_worker:\s*([^;\s]+)\s*->\s*([^;\s]+)")
_OWNER_ARROW_RE = re.compile(r"owner_worker\s*->\s*([^;\s]+)")
_EFFORT_SUFFIX_RE = re.compile(
    r"(?:[\s_-]+(?:low|medium|med|high|xhigh|minimal|thinking)|\s*\((?:low|medium|med|high|xhigh|minimal|thinking)\))+$",
    re.IGNORECASE,
)


def _empty_bucket() -> dict[str, int | float]:
    return {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "turns": 0, "tool_calls": 0, "verify_sec": 0.0}


def _normalize_bucket(raw: Any) -> dict[str, int | float]:
    b = _empty_bucket()
    if not isinstance(raw, dict):
        return b
    for k in _BUCKET_INT_KEYS:
        if is_exact_int(raw.get(k)) and raw[k] > 0:
            b[k] = int(raw[k])
    if is_num(raw.get("verify_sec")) and float(raw["verify_sec"]) > 0:
        b["verify_sec"] = round(float(raw["verify_sec"]), 3)
    return b


def _add_turn(b: dict[str, int | float], turn: dict[str, Any]) -> None:
    b["input_tokens"] = int(b["input_tokens"]) + int(turn.get("input_tokens", 0))
    b["cache_read_tokens"] = int(b["cache_read_tokens"]) + int(turn.get("cache_read_tokens", 0))
    b["output_tokens"] = int(b["output_tokens"]) + int(turn.get("output_tokens", 0))
    b["turns"] = int(b["turns"]) + 1
    b["tool_calls"] = int(b["tool_calls"]) + int(turn.get("tool_calls", 0))


def _merge_bucket(dst: dict[str, int | float], src: dict[str, Any]) -> None:
    for k in _BUCKET_INT_KEYS:
        dst[k] = int(dst[k]) + int(src.get(k, 0))
    dst["verify_sec"] = round(float(dst["verify_sec"]) + float(src.get("verify_sec", 0.0)), 3)


def _bucket_active(b: dict[str, int | float]) -> bool:
    return any(int(b[k]) > 0 for k in ("input_tokens", "cache_read_tokens", "output_tokens", "turns")) or float(b["verify_sec"]) > 0.0


def parse_transcript_turns(conv_id: str, transcript_dir: Path | str | None = None) -> list[dict[str, Any]]:
    files = resolve_transcript_files(conv_id, transcript_dir=transcript_dir, prefer_full=False)
    turns: list[dict[str, Any]] = []
    for rec in iter_transcript_records(files):
        if rec.get("source") != "MODEL":
            continue
        has_tok = any(is_exact_int(rec.get(k)) for k in ("input_tokens", "cache_read_tokens", "output_tokens"))
        if rec.get("type") != "PLANNER_RESPONSE" and not has_tok:
            continue
        ts = str(rec.get("created_at") or rec.get("timestamp") or "").strip()
        raw_tc = rec.get("tool_calls")
        tc_cnt = len(raw_tc) if isinstance(raw_tc, list) else (int(raw_tc) if is_exact_int(raw_tc) and raw_tc > 0 else 0)
        turns.append({
            "epoch": parse_iso_epoch(ts),
            "ts": ts,
            "model": str(rec.get("model") or "").strip(),
            "input_tokens": int(rec["input_tokens"]) if is_exact_int(rec.get("input_tokens")) and rec["input_tokens"] > 0 else 0,
            "cache_read_tokens": int(rec["cache_read_tokens"]) if is_exact_int(rec.get("cache_read_tokens")) and rec["cache_read_tokens"] > 0 else 0,
            "output_tokens": int(rec["output_tokens"]) if is_exact_int(rec.get("output_tokens")) and rec["output_tokens"] > 0 else 0,
            "tool_calls": tc_cnt,
        })
    return turns


def _select_lossless_bucket(live: dict[str, int | float], persisted_raw: Any) -> dict[str, int | float]:
    max_vs = round(max(float(live.get("verify_sec", 0.0)), float(persisted_raw.get("verify_sec", 0.0)) if isinstance(persisted_raw, dict) and is_num(persisted_raw.get("verify_sec")) else 0.0), 3)
    if isinstance(persisted_raw, dict):
        pers = _normalize_bucket(persisted_raw)
        l_score = (int(live["input_tokens"]) + int(live["output_tokens"]), int(live["turns"]), int(live["cache_read_tokens"]))
        p_score = (int(pers["input_tokens"]) + int(pers["output_tokens"]), int(pers["turns"]), int(pers["cache_read_tokens"]))
        if p_score > l_score:
            pers["verify_sec"] = max_vs
            return pers
    out = dict(live)
    out["verify_sec"] = max_vs
    return out


def _first_rework_epoch(tid: str, task: dict[str, Any], replan_log: list[dict[str, Any]]) -> float | None:
    cands: list[float] = []
    for r in task.get("reviews") or []:
        if isinstance(r, dict) and r.get("result") == "fail" and (ep := parse_iso_epoch(r.get("timestamp"))) is not None:
            cands.append(ep)
    for cr in task.get("challenge_reviews") or []:
        if isinstance(cr, dict) and (ep := parse_iso_epoch(cr.get("timestamp"))) is not None:
            cands.append(ep)
    for entry in replan_log:
        if isinstance(entry, dict) and str(entry.get("target") or "") == tid and str(entry.get("action") or "") in ("arch-challenge-triggered", "resolve-challenge"):
            if (ep := parse_iso_epoch(entry.get("timestamp"))) is not None:
                cands.append(ep)
    return min(cands) if cands else None


def compute_project_cost_telemetry(
    data: dict[str, Any],
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
    transcript_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Compute zero-double-counting per-task, milestone, and project cost telemetry."""
    raw_tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    raw_workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    raw_milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    live_replan = data.get("replan_log") if isinstance(data.get("replan_log"), list) else []

    arch_workers, arch_tasks, arch_replan = load_archived_records(state_path=state_path, artifact_dir=artifact_dir)
    replan_log = [e for e in (*arch_replan, *live_replan) if isinstance(e, dict)]
    discovered, inferred_brain = discover_swarm_members(
        data, arch_workers, arch_tasks, state_path=state_path, artifact_dir=artifact_dir, transcript_dir=transcript_dir
    )

    all_tasks: dict[str, dict[str, Any]] = {str(k): dict(v) for k, v in arch_tasks.items() if isinstance(v, dict)}
    for tid, trec in raw_tasks.items():
        if isinstance(trec, dict):
            all_tasks[str(tid)] = dict(trec)

    merged_workers: dict[str, dict[str, Any]] = {str(k): dict(v) for k, v in arch_workers.items() if isinstance(v, dict)}
    for wn, wr in raw_workers.items():
        if isinstance(wr, dict):
            merged = dict(merged_workers.get(str(wn), {}))
            merged.update({k: v for k, v in wr.items() if v is not None and v != "" or k not in merged})
            merged_workers[str(wn)] = merged

    worker_links: dict[str, set[str]] = {}
    rev_names_by_task: dict[str, set[str]] = {}
    for tid, task in all_tasks.items():
        owner = str(task.get("owner_worker") or "").strip()
        if owner:
            worker_links.setdefault(owner, set()).add(tid)
        revs = {str(r.get("reviewer") or "").strip() for r in (task.get("reviews") or []) if isinstance(r, dict)} | {
            str(cr.get("challenger") or "").strip() for cr in (task.get("challenge_reviews") or []) if isinstance(cr, dict)
        }
        revs.discard("")
        rev_names_by_task[tid] = revs
        for rv in revs:
            worker_links.setdefault(rv, set()).add(tid)
        for cr in task.get("challenge_reviews") or []:
            if isinstance(cr, dict) and (co := str(cr.get("challenged_owner") or "").strip()):
                worker_links.setdefault(co, set()).add(tid)

    for entry in replan_log:
        tgt = str(entry.get("target") or "").strip()
        if tgt not in all_tasks:
            continue
        det = str(entry.get("detail") or "")
        for m in _OWNER_UPDATE_RE.finditer(det):
            worker_links.setdefault(m.group(1).strip(), set()).add(tgt)
            worker_links.setdefault(m.group(2).strip(), set()).add(tgt)
        for m in _OWNER_ARROW_RE.finditer(det):
            worker_links.setdefault(m.group(1).strip(), set()).add(tgt)

    discovered_cids: dict[str, str] = {}
    for wn, wr in merged_workers.items():
        if (disc := discovered.get(wn)) is not None:
            if not str(wr.get("conversation_id") or "").strip():
                wr["conversation_id"] = disc["conversation_id"]
                if isinstance(raw_workers.get(wn), dict) and not str(raw_workers[wn].get("conversation_id") or "").strip():
                    discovered_cids[wn] = disc["conversation_id"]
            if not str(wr.get("model") or "").strip() and disc.get("model"):
                wr["model"] = disc["model"]
        for atid in wr.get("assigned_tasks") or []:
            if str(atid) in all_tasks:
                worker_links.setdefault(wn, set()).add(str(atid))

    task_turns: dict[str, list[tuple[str, str, str, dict[str, Any]]]] = {tid: [] for tid in all_tasks}
    ms_overhead_live: dict[str, dict[str, int | float]] = {}
    proj_overhead_live = _empty_bucket()
    seen_cids: set[str] = set()

    for wn in sorted(merged_workers):
        wr = merged_workers[wn]
        cid = str(wr.get("conversation_id") or "").strip()
        if not cid or cid in seen_cids:
            continue
        seen_cids.add(cid)
        eff_tdir = transcript_dir if (transcript_dir is not None and str(transcript_dir).strip()) else inferred_brain
        turns = parse_transcript_turns(cid, transcript_dir=eff_tdir) or (parse_transcript_turns(cid, transcript_dir=None) if eff_tdir is not None else [])
        if not turns:
            continue
        canon = canonicalize_role(str(wr.get("role") or ""), worker_name=wn) or str(wr.get("role") or "").strip().lower()
        if canon in ("lead", "monitor", "explorer", "critic", "final-auditor") or is_monitor_worker(wn, wr):
            mid = str(wr.get("milestone") or "").strip()
            bucket = ms_overhead_live.setdefault(mid, _empty_bucket()) if mid else proj_overhead_live
            for t in turns:
                _add_turn(bucket, t)
            continue
        linked = sorted(worker_links.get(wn, set()))
        if not linked:
            continue
        w_model = str(wr.get("model") or "").strip()
        if len(linked) == 1:
            for t in turns:
                task_turns[linked[0]].append((wn, canon, w_model, t))
        else:
            ordered = sorted(linked, key=lambda x: (str(all_tasks[x].get("created_at") or ""), x))
            starts = [parse_iso_epoch(all_tasks[x].get("created_at")) for x in ordered]
            for t in turns:
                ep = t.get("epoch")
                idx = 0
                if ep is not None:
                    for i in range(1, len(ordered)):
                        if starts[i] is not None and float(ep) >= float(starts[i]):
                            idx = i
                task_turns[ordered[idx]].append((wn, canon, w_model, t))

    task_costs: dict[str, dict[str, Any]] = {}
    tasks_total = _empty_bucket()
    for tid in sorted(all_tasks):
        task = all_tasks[tid]
        t_reopen = parse_iso_epoch(task.get("reopened_at"))
        t_rework = _first_rework_epoch(tid, task, replan_log)
        buckets = {"pass0": _empty_bucket(), "local_rework": _empty_bucket(), "escaped_rework": _empty_bucket()}
        pass0_models: list[tuple[float, int, str]] = []
        rev_by_model: dict[str, dict[str, int]] = {}
        epochs: list[float] = []
        rev_names = rev_names_by_task.get(tid, set())

        for seq_i, (wn, canon, w_model, turn) in enumerate(task_turns[tid]):
            ep = turn.get("epoch")
            if ep is not None:
                epochs.append(float(ep))
            if t_reopen is not None and ep is not None and float(ep) >= t_reopen:
                bk = "escaped_rework"
            elif canon == "challenger" or (t_rework is not None and ep is not None and float(ep) > t_rework):
                bk = "local_rework"
            else:
                bk = "pass0"
            _add_turn(buckets[bk], turn)
            tm = str(turn.get("model") or "").strip() or w_model
            if bk == "pass0" and canon in AUTHOR_ROLES and tm:
                pass0_models.append((float(ep) if ep is not None else float("inf"), seq_i, tm))
            if (canon in REVIEWER_ROLES or wn in rev_names) and tm:
                rb = rev_by_model.setdefault(tm, {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0})
                rb["input_tokens"] += int(turn.get("input_tokens", 0))
                rb["cache_read_tokens"] += int(turn.get("cache_read_tokens", 0))
                rb["output_tokens"] += int(turn.get("output_tokens", 0))

        for v in task.get("verifications") or []:
            if isinstance(v, dict) and is_num(v.get("duration_sec")) and float(v["duration_sec"]) > 0:
                vep = parse_iso_epoch(v.get("timestamp"))
                vbk = "escaped_rework" if (t_reopen is not None and vep is not None and vep >= t_reopen) else (
                    "local_rework" if (t_rework is not None and vep is not None and vep > t_rework) else "pass0"
                )
                buckets[vbk]["verify_sec"] = round(float(buckets[vbk]["verify_sec"]) + float(v["duration_sec"]), 3)

        pers = task.get("cost") if isinstance(task.get("cost"), dict) else None
        if pers is not None:
            for bk in ("pass0", "local_rework", "escaped_rework"):
                buckets[bk] = _select_lossless_bucket(buckets[bk], pers.get(bk))

        tot = _empty_bucket()
        for bk in ("pass0", "local_rework", "escaped_rework"):
            _merge_bucket(tot, buckets[bk])
        act_rw = int(buckets["local_rework"]["input_tokens"]) + int(buckets["local_rework"]["output_tokens"]) + int(buckets["escaped_rework"]["input_tokens"]) + int(buckets["escaped_rework"]["output_tokens"])
        act_tot = int(tot["input_tokens"]) + int(tot["output_tokens"])
        wall = round(max(epochs) - min(epochs), 3) if len(epochs) >= 2 else 0.0
        if pers is not None and is_num(pers.get("wall_span_sec")):
            wall = round(max(wall, float(pers["wall_span_sec"])), 3)
        pass0_models.sort()
        owner_m = str((merged_workers.get(str(task.get("owner_worker") or "")) or {}).get("model") or "").strip()
        init_model = pass0_models[0][2] if pass0_models else (
            str((pers or {}).get("initial_author_model") or "").strip() or str(task.get("completed_model") or "").strip() or owner_m
        )
        if pers is not None and isinstance(pers.get("review_by_model"), dict):
            for rm, rb in pers["review_by_model"].items():
                if isinstance(rb, dict) and rm not in rev_by_model:
                    rev_by_model[str(rm)] = {k: int(rb.get(k, 0)) for k in ("input_tokens", "cache_read_tokens", "output_tokens")}

        task_costs[tid] = {
            "pass0": buckets["pass0"],
            "local_rework": buckets["local_rework"],
            "escaped_rework": buckets["escaped_rework"],
            "total": tot,
            "rework_token_ratio": round(act_rw / act_tot, 4) if act_tot > 0 else 0.0,
            "wall_span_sec": wall,
            "initial_author_model": init_model,
            "review_by_model": {k: rev_by_model[k] for k in sorted(rev_by_model)},
        }
        _merge_bucket(tasks_total, tot)

    ms_overhead: dict[str, dict[str, int | float]] = {}
    orch_total = _empty_bucket()
    for mid in sorted(set(raw_milestones.keys()) | set(ms_overhead_live.keys())):
        pers_ms = raw_milestones[mid].get("orchestration_overhead") if isinstance(raw_milestones.get(mid), dict) else None
        sel = _select_lossless_bucket(ms_overhead_live.get(mid, _empty_bucket()), pers_ms)
        if _bucket_active(sel):
            ms_overhead[mid] = sel
            _merge_bucket(orch_total, sel)

    proj_overhead = _select_lossless_bucket(proj_overhead_live, data.get("project_overhead"))
    if _bucket_active(proj_overhead):
        _merge_bucket(orch_total, proj_overhead)

    grand = _empty_bucket()
    _merge_bucket(grand, tasks_total)
    _merge_bucket(grand, orch_total)
    c_den = int(grand["input_tokens"]) + int(grand["cache_read_tokens"])
    g_act = int(grand["input_tokens"]) + int(grand["output_tokens"])
    o_act = int(orch_total["input_tokens"]) + int(orch_total["output_tokens"])
    return {
        "tasks": task_costs,
        "milestones": ms_overhead,
        "project_overhead": proj_overhead,
        "orchestration_overhead": orch_total,
        "tasks_total": tasks_total,
        "total": grand,
        "cache_read_pct": round(100.0 * int(grand["cache_read_tokens"]) / c_den, 1) if c_den > 0 else 0.0,
        "overhead_token_share_pct": round(100.0 * o_act / g_act, 1) if g_act > 0 else 0.0,
        "has_cost_data": _bucket_active(grand),
        "discovered_worker_cids": discovered_cids,
    }


def refresh_schedule_cost_snapshots(
    data: dict[str, Any],
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
    transcript_dir: Path | str | None = None,
) -> dict[str, Any]:
    tel = compute_project_cost_telemetry(data, state_path=state_path, artifact_dir=artifact_dir, transcript_dir=transcript_dir)
    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    for wn, cid in (tel.get("discovered_worker_cids") or {}).items():
        if isinstance(workers.get(wn), dict) and not str(workers[wn].get("conversation_id") or "").strip():
            workers[wn]["conversation_id"] = cid
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    for tid, tc in tel["tasks"].items():
        if isinstance(tasks.get(tid), dict) and (_bucket_active(tc["total"]) or "cost" in tasks[tid]):
            tasks[tid]["cost"] = tc
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    for mid, ov in tel["milestones"].items():
        if isinstance(milestones.get(mid), dict) and _bucket_active(ov):
            milestones[mid]["orchestration_overhead"] = ov
    if _bucket_active(tel["project_overhead"]):
        data["project_overhead"] = tel["project_overhead"]
    return tel


def compute_sunk_cost_for_tasks(
    data: dict[str, Any],
    task_ids: list[str] | set[str],
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
    transcript_dir: Path | str | None = None,
) -> dict[str, int | float]:
    unique = sorted({str(t).strip() for t in task_ids if str(t).strip()})
    if not unique:
        return _empty_bucket()
    tel = compute_project_cost_telemetry(data, state_path=state_path, artifact_dir=artifact_dir, transcript_dir=transcript_dir)
    sunk = _empty_bucket()
    for tid in unique:
        tc = tel["tasks"].get(tid)
        if isinstance(tc, dict) and isinstance(tc.get("total"), dict):
            _merge_bucket(sunk, tc["total"])
    return sunk


def compute_weighted_critical_path(data: dict[str, Any]) -> tuple[float, list[str]]:
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    active = sorted(tid for tid, t in tasks.items() if isinstance(t, dict) and not is_task_inactive(t))
    if not active:
        return 0.0, []
    active_set = set(active)
    deps_map = {tid: [d for d in (tasks[tid].get("deps") or []) if d in active_set] for tid in active}
    topo, _, _ = detect_cycles_kahn(active, deps_map)
    if not topo:
        return 0.0, []
    weights: dict[str, float] = {}
    for tid in topo:
        t = tasks[tid]
        cost = t.get("cost") if isinstance(t.get("cost"), dict) else {}
        ws = float(cost["wall_span_sec"]) if is_num(cost.get("wall_span_sec")) else 0.0
        cv = float((cost.get("total") or {}).get("verify_sec", 0.0)) if isinstance(cost.get("total"), dict) and is_num((cost.get("total") or {}).get("verify_sec")) else 0.0
        vs = sum(float(v["duration_sec"]) for v in (t.get("verifications") or []) if isinstance(v, dict) and is_num(v.get("duration_sec")) and float(v["duration_sec"]) > 0)
        weights[tid] = max(ws, cv, vs, 0.0)
    dp: dict[str, float] = {}
    pred: dict[str, str | None] = {}
    for tid in topo:
        best_v, best_d = 0.0, None
        for d in deps_map[tid]:
            if d in dp and (best_d is None or dp[d] > best_v or (dp[d] == best_v and d < best_d)):
                best_v, best_d = dp[d], d
        dp[tid], pred[tid] = best_v + weights[tid], best_d
    end = max(topo, key=lambda x: (dp[x], x))
    if dp[end] <= 0.0:
        return 0.0, []
    path: list[str] = []
    cur: str | None = end
    while cur is not None:
        path.append(cur)
        cur = pred.get(cur)
    path.reverse()
    return round(dp[end], 3), path


def _empty_stat_entry() -> dict[str, Any]:
    e: dict[str, Any] = {k: 0 for k in MODEL_STAT_KEYS}
    for k in _EXTENDED_SCALAR_KEYS:
        e[k] = 0
    return e


def _effective_tokens(entry: dict[str, Any]) -> float | None:
    n = int(entry.get("author_cost_tasks", 0))
    if n <= 0:
        return None
    active = (
        int(entry.get("pass0_input_tokens", 0))
        + int(entry.get("pass0_output_tokens", 0))
        + int(entry.get("rework_chain_input_tokens", 0))
        + int(entry.get("rework_chain_output_tokens", 0))
    )
    return round(active / n, 1)


def compute_model_stats(
    data: dict[str, Any],
    transcript_dir: Path | str | None = None,
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
) -> tuple[dict[str, dict[str, Any]], int]:
    """Compute per-model empirical statistics including effective cost and reviewer escape rate."""
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    stats: dict[str, dict[str, Any]] = {}
    unassigned_todo = 0
    worker_task_counts: dict[str, int] = {}
    tel = compute_project_cost_telemetry(data, state_path=state_path, artifact_dir=artifact_dir, transcript_dir=transcript_dir)
    task_costs = tel.get("tasks") or {}

    for tid in sorted(tasks, key=lambda x: (str(tasks[x].get("created_at") or ""), x)):
        task = tasks[tid]
        if not isinstance(task, dict):
            continue
        verifs = task.get("verifications") or []
        revs = task.get("reviews") or []
        rec_rej = int(task.get("rejection_rounds", 0))
        arch_s = task.get("archived_stats") if isinstance(task.get("archived_stats"), dict) else None
        t_cost = task_costs.get(tid) if isinstance(task_costs.get(tid), dict) else None
        if is_task_inactive(task) and not verifs and not revs and not arch_s and rec_rej == 0:
            continue
        owner = str(task.get("owner_worker") or "").strip()
        wrec = workers.get(owner) if owner and isinstance(workers.get(owner), dict) else None
        if task.get("status", "todo") == "todo" and (not owner or wrec is None):
            unassigned_todo += 1
            continue
        model_id = (
            str(task.get("completed_model") or "").strip()
            or str((wrec or {}).get("model") or "").strip()
            or str((t_cost or {}).get("initial_author_model") or "").strip()
            or "unknown"
        )
        entry = stats.setdefault(model_id, _empty_stat_entry())
        entry["tasks_total"] += 1
        fail_revs = sum(1 for r in revs if isinstance(r, dict) and r.get("result") == "fail")
        task_rej = max(fail_revs, rec_rej)
        entry["total_rejection_rounds"] += task_rej

        if task.get("status") == "done":
            entry["tasks_done"] += 1
            if task_rej == 0:
                entry["first_pass_done"] += 1
            if t_cost is not None and _bucket_active(t_cost["total"]):
                im = str(t_cost.get("initial_author_model") or "").strip() or model_id
                ce = stats.setdefault(im, _empty_stat_entry())
                p0, lr, er = t_cost["pass0"], t_cost["local_rework"], t_cost["escaped_rework"]
                ce["author_cost_tasks"] += 1
                ce["pass0_input_tokens"] += int(p0["input_tokens"])
                ce["pass0_cache_read_tokens"] += int(p0["cache_read_tokens"])
                ce["pass0_output_tokens"] += int(p0["output_tokens"])
                ce["rework_chain_input_tokens"] += int(lr["input_tokens"]) + int(er["input_tokens"])
                ce["rework_chain_cache_read_tokens"] += int(lr["cache_read_tokens"]) + int(er["cache_read_tokens"])
                ce["rework_chain_output_tokens"] += int(lr["output_tokens"]) + int(er["output_tokens"])

        if t_cost is not None and isinstance(t_cost.get("review_by_model"), dict):
            for rm, rt in t_cost["review_by_model"].items():
                if isinstance(rt, dict) and rm:
                    re_ent = stats.setdefault(str(rm), _empty_stat_entry())
                    re_ent["review_input_tokens"] += int(rt.get("input_tokens", 0))
                    re_ent["review_cache_read_tokens"] += int(rt.get("cache_read_tokens", 0))
                    re_ent["review_output_tokens"] += int(rt.get("output_tokens", 0))

        if owner:
            idx = worker_task_counts.get(owner, 0)
            worker_task_counts[owner] = idx + 1
            if idx == 0:
                entry["first_task_runs"] += 1
                entry["first_task_rejections"] += task_rej
            else:
                entry["reused_task_runs"] += 1
                entry["reused_task_rejections"] += task_rej

        reopen_cnt = int(task.get("reopen_count", 0)) or (1 if task.get("reopened_at") else 0)
        if reopen_cnt > 0:
            rmod = str(task.get("last_completed_model") or "").strip() or model_id
            stats.setdefault(rmod, _empty_stat_entry())["escaped_regressions"] += reopen_cnt
            reopen_rc = task.get("reopened_at_review_count")
            esc_revs: set[str] = set()
            if is_exact_int(reopen_rc):
                for r in revs[:reopen_rc]:
                    if isinstance(r, dict) and r.get("result") == "pass":
                        rm_id = str(r.get("reviewer_model") or "").strip() or str((workers.get(str(r.get("reviewer") or "")) or {}).get("model") or "").strip()
                        if rm_id:
                            esc_revs.add(rm_id)
            for rm_id in sorted(esc_revs):
                stats.setdefault(rm_id, _empty_stat_entry())["reviewer_escaped_regressions"] += 1

        for v in verifs:
            if not isinstance(v, dict):
                continue
            vm = str(v.get("owner_model") or "").strip() or model_id
            ve = stats.setdefault(vm, _empty_stat_entry())
            ve["verify_runs"] += 1
            if v.get("exit_code") != 0:
                ve["verify_failures"] += 1
            if v.get("file_check_passed") is False:
                ve["scope_violations"] += 1

        for r in revs:
            if not isinstance(r, dict):
                continue
            rm_id = str(r.get("reviewer_model") or "").strip() or str((workers.get(str(r.get("reviewer") or "")) or {}).get("model") or "").strip()
            if not rm_id:
                continue
            re_ent = stats.setdefault(rm_id, _empty_stat_entry())
            re_ent["reviews_total"] += 1
            if r.get("result") == "fail":
                re_ent["reviews_rejected"] += 1

        if arch_s:
            for m_id, bkt in (arch_s.get("by_owner_model") or {}).items():
                if isinstance(bkt, dict) and m_id:
                    me = stats.setdefault(str(m_id), _empty_stat_entry())
                    me["verify_runs"] += int(bkt.get("verify_runs", 0))
                    me["verify_failures"] += int(bkt.get("verify_failures", 0))
                    me["scope_violations"] += int(bkt.get("scope_violations", 0))
            for m_id, bkt in (arch_s.get("by_reviewer_model") or {}).items():
                if isinstance(bkt, dict) and m_id:
                    me = stats.setdefault(str(m_id), _empty_stat_entry())
                    me["reviews_total"] += int(bkt.get("reviews_total", 0))
                    me["reviews_rejected"] += int(bkt.get("reviews_rejected", 0))

    for entry in stats.values():
        entry["effective_tokens_per_done_task"] = _effective_tokens(entry)
    return stats, unassigned_todo


def merge_catalog_model_stats(
    catalog_path: Path, project_key: str, stats: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Idempotently merge project-level model stats into v5 model-catalog.json."""
    with file_lock(catalog_path):
        if catalog_path.is_file():
            try:
                cat = json.loads(catalog_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                cat = {}
        else:
            cat = {}
        if not isinstance(cat, dict) or cat.get("schema_version") != SCHEMA_VERSION:
            cat = {"schema_version": SCHEMA_VERSION, "updated_at": utc_now(), "models": {}, "projects": {}}
        models = cat.setdefault("models", {})
        projects = cat.setdefault("projects", {})
        projects[project_key] = {"updated_at": utc_now(), "models": stats}

        totals: dict[str, dict[str, Any]] = {}
        for prec in projects.values():
            if not isinstance(prec, dict) or not isinstance(prec.get("models"), dict):
                continue
            for mid, mstat in prec["models"].items():
                if not isinstance(mstat, dict):
                    continue
                acc = totals.setdefault(str(mid), _empty_stat_entry())
                for k in (*MODEL_STAT_KEYS, *_EXTENDED_SCALAR_KEYS):
                    acc[k] += int(mstat.get(k, 0))
        for mid, acc in totals.items():
            acc["effective_tokens_per_done_task"] = _effective_tokens(acc)
            ent = models.setdefault(mid, {"id": mid, "vendor": infer_model_vendor(mid) or "unknown"})
            if isinstance(ent, dict):
                ent["empirical_stats"] = acc
        cat["updated_at"] = utc_now()
        atomic_write_text(catalog_path, json.dumps(cat, indent=2) + "\n")
    return cat


def _fetch_json_url(url: str, timeout: float = 10.0) -> Any | None:
    req = urllib.request.Request(url, headers={"User-Agent": "swarm-teamwork/2.1.3"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError, ValueError):
        return None


def sync_models_catalog(
    models_payload: Any,
    *,
    catalog_path: Path | None = None,
    fetch_openrouter: bool = False,
    fetch_litellm: bool = False,
) -> dict[str, Any]:
    """Sync live Antigravity model IDs into schema_version 5 model-catalog.json with optional Tier-2 pricing."""
    target = catalog_path if catalog_path is not None else (get_guards_path().parent / "model-catalog.json")
    raw_items: list[dict[str, Any]] = []
    if isinstance(models_payload, list):
        for it in models_payload:
            raw_items.append({"id": it} if isinstance(it, str) else (it if isinstance(it, dict) else {}))
    elif isinstance(models_payload, dict):
        ms = models_payload.get("models", models_payload)
        if isinstance(ms, list):
            for it in ms:
                raw_items.append({"id": it} if isinstance(it, str) else (it if isinstance(it, dict) else {}))
        elif isinstance(ms, dict):
            for k, v in ms.items():
                d = dict(v) if isinstance(v, dict) else {}
                d.setdefault("id", str(k))
                raw_items.append(d)

    or_map: dict[str, dict[str, Any]] = {}
    if fetch_openrouter:
        or_raw = _fetch_json_url(DEFAULT_OPENROUTER_URL)
        if isinstance(or_raw, dict) and isinstance(or_raw.get("data"), list):
            for item in or_raw["data"]:
                if isinstance(item, dict) and item.get("id"):
                    or_map[str(item["id"]).lower()] = item
    ll_map: dict[str, dict[str, Any]] = {}
    if fetch_litellm:
        ll_raw = _fetch_json_url(DEFAULT_LITELLM_URL)
        if isinstance(ll_raw, dict):
            ll_map = {str(k).lower(): v for k, v in ll_raw.items() if isinstance(v, dict)}

    now = utc_now()
    synced: list[str] = []
    with file_lock(target):
        if target.is_file():
            try:
                cat = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                cat = {}
        else:
            cat = {}
        if not isinstance(cat, dict) or cat.get("schema_version") != SCHEMA_VERSION:
            cat = {"schema_version": SCHEMA_VERSION, "updated_at": now, "models": {}, "projects": {}}
        models = cat.setdefault("models", {})

        for item in raw_items:
            mid = str(item.get("id") or item.get("model") or item.get("name") or "").strip()
            if not mid:
                continue
            synced.append(mid)
            prev = models.get(mid) if isinstance(models.get(mid), dict) else {}
            vendor = str(item.get("vendor") or prev.get("vendor") or infer_model_vendor(mid) or "unknown").strip().lower()
            entry: dict[str, Any] = dict(prev)
            entry.update({"id": mid, "vendor": vendor, "last_seen_at": now})
            if isinstance(item.get("supports_vision"), bool):
                entry["supports_vision"] = item["supports_vision"]
            dims = dict(prev.get("dimensions") or {}) if isinstance(prev.get("dimensions"), dict) else {}
            if isinstance(item.get("dimensions"), dict):
                for dk in ("planning_and_precision", "agentic_coding", "critique_discipline"):
                    dv = str(item["dimensions"].get(dk) or "").strip().lower()
                    if dv in VALID_DIMENSION_TIERS:
                        dims[dk] = dv
            if dims:
                entry["dimensions"] = dims
            if isinstance(item.get("source_tier"), int):
                entry["source_tier"] = item["source_tier"]
            base_low = _EFFORT_SUFFIX_RE.sub("", mid).strip().lower()
            or_hit = or_map.get(base_low) or next((v for k, v in or_map.items() if k.endswith("/" + base_low)), None)
            if isinstance(or_hit, dict):
                if is_num(or_hit.get("context_length")):
                    entry["context_length"] = int(or_hit["context_length"])
                entry["source_tier"] = 2
                entry["source_locator"] = DEFAULT_OPENROUTER_URL
            ll_hit = ll_map.get(base_low)
            if isinstance(ll_hit, dict):
                if is_num(ll_hit.get("max_input_tokens")):
                    entry.setdefault("context_length", int(ll_hit["max_input_tokens"]))
                if isinstance(ll_hit.get("supports_vision"), bool) and "supports_vision" not in entry:
                    entry["supports_vision"] = ll_hit["supports_vision"]
                entry.setdefault("source_tier", 2)
            if entry.get("variant_evidence") in UPGRADEABLE_VARIANT_EVIDENCE and item.get("variant_evidence"):
                entry["variant_evidence"] = item["variant_evidence"]
            models[mid] = entry

        cat["updated_at"] = now
        atomic_write_text(target, json.dumps(cat, indent=2) + "\n")

    return {"catalog": target.as_posix(), "synced_count": len(synced), "synced_models": sorted(set(synced)), "total_models": len(models)}
