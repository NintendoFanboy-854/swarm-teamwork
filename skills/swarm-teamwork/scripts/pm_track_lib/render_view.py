"""PROGRESS.md renderer and progressive read-only 'view' command (with --stats and --validate)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any

from .storage import (
    err_exit,
    file_lock,
    format_md_code,
    is_cooldown_active,
    is_milestone_active,
    is_milestone_closed,
    is_milestone_dropped,
    is_task_inactive,
    load_schedule,
    utc_now,
)
from .telemetry import compute_model_stats
from .validation import (
    compute_dag_blocking,
    compute_dag_layers,
    compute_ready_tasks,
    detect_cycles_kahn,
    evaluate_metrics,
    validate_schedule,
)


def _escape_md_cell(text: str) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ").replace("\r", " ").strip()


def _escape_mermaid_label(text: str) -> str:
    return str(text or "").replace('"', "'").replace("\n", " ").replace("\r", " ").strip()


def _mermaid_node_id(task_id: str) -> str:
    return "T_" + re.sub(r"[^A-Za-z0-9_]", "_", str(task_id))


def _build_worker_tree_lines(workers: dict[str, Any]) -> list[str]:
    children: dict[str, list[str]] = {}
    for wname, w in sorted(workers.items()):
        if isinstance(w, dict):
            children.setdefault(str(w.get("parent") or "coordinator"), []).append(wname)
    lines = ["coordinator"]

    def _walk(parent: str, prefix: str) -> None:
        kids = children.get(parent, [])
        for idx, wn in enumerate(kids):
            w = workers[wn]
            last = idx == len(kids) - 1
            branch = "`-- " if last else "|-- "
            lines.append(
                f"{prefix}{branch}{wn} [role={w.get('role')}, tier={w.get('tier')}, "
                f"model={w.get('model')}, status={w.get('status')}]"
            )
            _walk(wn, prefix + ("    " if last else "|   "))

    _walk("coordinator", "")
    return lines


def _collect_metrics_summary(data: dict[str, Any]) -> list[dict[str, Any]]:
    baselines = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
    if not baselines:
        return []
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    latest_vals: dict[str, tuple[str, float]] = {}
    for tid in sorted(tasks):
        t = tasks[tid]
        if not isinstance(t, dict):
            continue
        for v in t.get("verifications") or []:
            if not isinstance(v, dict) or not isinstance(v.get("metrics"), dict):
                continue
            v_ts = str(v.get("timestamp") or "")
            for mk, mv in v["metrics"].items():
                if isinstance(mv, (int, float)) and not isinstance(mv, bool):
                    prev = latest_vals.get(mk)
                    if prev is None or v_ts >= prev[0]:
                        latest_vals[mk] = (v_ts, float(mv))
    out: list[dict[str, Any]] = []
    for name in sorted(baselines):
        base = baselines[name]
        if not isinstance(base, dict):
            continue
        meas = latest_vals.get(name)
        lv = meas[1] if meas is not None else None
        status = "unmeasured" if lv is None else ("PASS" if evaluate_metrics({name: lv}, baselines)[0] else "FAIL")
        out.append({"name": name, "min": base.get("min"), "max": base.get("max"), "unit": str(base.get("unit") or ""), "latest_value": lv, "status": status})
    return out


def render_progress_markdown(data: dict[str, Any]) -> str:
    """Render deterministic PROGRESS.md with Mermaid DAG, active tasks, metrics, workers, and issues."""
    project = str(data.get("project") or "Unnamed Project")
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    issues = data.get("issues") if isinstance(data.get("issues"), dict) else {}
    anchor = data.get("request_anchor") if isinstance(data.get("request_anchor"), dict) else {}
    dropped_ms = {mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)}
    active_tids = sorted(tid for tid, t in tasks.items() if isinstance(t, dict) and not is_task_inactive(t) and t.get("milestone") not in dropped_ms)
    active_set = set(active_tids)
    deps_map = {tid: [d for d in (tasks[tid].get("deps") or []) if d in active_set] for tid in active_tids}
    topo, cycle_nodes, _ = detect_cycles_kahn(active_tids, deps_map)
    if cycle_nodes:
        raise ValueError(f"Cannot render PROGRESS.md: cycle in task DAG ({', '.join(cycle_nodes)}).")
    blocking = compute_dag_blocking(active_tids, deps_map)
    done_cnt = sum(1 for tid in active_tids if tasks[tid].get("status") == "done")

    lines: list[str] = [
        f"# Progress: {project}",
        "",
        f"- Updated: `{utc_now()}`",
        f"- Schema: `v{data.get('schema_version', 5)}` | Locale: `{data.get('locale', 'en')}` | VCS: `{data.get('vcs', 'git')}` | Integrity: `{data.get('integrity_mode', 'development')}`",
        f"- Completion: `{done_cnt}/{len(active_tids)}` active tasks done",
    ]
    if anchor.get("locked"):
        tag = "provisional" if anchor.get("provisional") else "locked"
        lines.append(f"- Core Goal ({tag}): {anchor.get('core_goal', '')}")

    lines.extend(["", "## Milestones", "", "| ID | Title | Status | User Check | Confirm Before Activate |", "| --- | --- | --- | --- | --- |"])
    for mid in sorted(milestones):
        ms = milestones[mid]
        if isinstance(ms, dict):
            uc = "confirmed" if ms.get("intent_confirmed") else ("pending" if ms.get("needs_user_check") else "no")
            cba = "yes" if ms.get("confirm_before_activate") else "no"
            lines.append(f"| {format_md_code(mid)} | {_escape_md_cell(ms.get('title', ''))} | {format_md_code(ms.get('status', 'planned'))} | {uc} | {cba} |")

    lines.extend(["", "## Active Task DAG", "", "```mermaid", "flowchart LR"])
    for tid in topo:
        t = tasks[tid]
        lbl = _escape_mermaid_label(f"{tid}: {t.get('title', '')} [{t.get('status', 'todo')}]")
        lines.append(f'  {_mermaid_node_id(tid)}["{lbl}"]')
    for tid in topo:
        for dep in deps_map[tid]:
            lines.append(f"  {_mermaid_node_id(dep)} --> {_mermaid_node_id(tid)}")
    ready_now = compute_ready_tasks(data)
    layers_now = compute_dag_layers(active_tids, deps_map)
    lines.extend(["```", "", "## Tasks", ""])
    if ready_now:
        lines.append("- Ready to swarm now: " + ", ".join(format_md_code(r["id"]) for r in ready_now))
    if layers_now:
        lines.append("- Parallel DAG layers: " + " -> ".join(f"L{idx}[{', '.join(layer)}]" for idx, layer in enumerate(layers_now)))
    if ready_now or layers_now:
        lines.append("")
    lines.extend(["| ID | Milestone | Status | Owner | Blocks | Lenses | Title |", "| --- | --- | --- | --- | --- | --- | --- |"])
    for tid in topo:
        t = tasks[tid]
        blk_cnt, _ = blocking.get(tid, (0, 0))
        lenses = ", ".join(t.get("review_lenses") or []) or "general"
        lines.append(
            f"| {format_md_code(tid)} | {format_md_code(t.get('milestone', ''))} | {format_md_code(t.get('status', 'todo'))} | "
            f"{_escape_md_cell(t.get('owner_worker') or '-')} | {blk_cnt} | {_escape_md_cell(lenses)} | {_escape_md_cell(t.get('title', ''))} |"
        )

    msum = _collect_metrics_summary(data)
    if msum:
        lines.extend(["", "## Metrics", "", "| Metric | Bounds | Latest | Status |", "| --- | --- | --- | --- |"])
        for m in msum:
            b_str = f"[{m['min']}, {m['max']}] {m['unit']}".strip()
            lv = f"{m['latest_value']:g}" if m["latest_value"] is not None else "-"
            lines.append(f"| {format_md_code(m['name'])} | {_escape_md_cell(b_str)} | {lv} | {m['status']} |")

    lines.extend(["", "## Worker Tree", "", "```text", *_build_worker_tree_lines(workers), "```"])

    open_issues = [(iid, item) for iid, item in sorted(issues.items()) if isinstance(item, dict) and item.get("status") == "open"]
    if open_issues:
        lines.extend(["", "## Open Issues", "", "| ID | Kind | Blocking | Scope | Title |", "| --- | --- | --- | --- | --- |"])
        for iid, item in open_issues:
            lines.append(
                f"| {format_md_code(iid)} | {format_md_code(item.get('kind', 'issue'))} | "
                f"{'yes' if item.get('blocking') else 'no'} | {_escape_md_cell(item.get('scope') or '-')} | {_escape_md_cell(item.get('title', ''))} |"
            )

    lines.append("")
    return "\n".join(lines)


def _build_task_view(data: dict[str, Any], task_id: str) -> dict[str, Any]:
    tasks = data.get("tasks") or {}
    reqs_map = data.get("requirements") or {}
    issues = data.get("issues") or {}
    task = tasks[task_id]
    downstream = sorted(oid for oid, o in tasks.items() if isinstance(o, dict) and not is_task_inactive(o) and task_id in (o.get("deps") or []))
    verifs = task.get("verifications") or []
    latest_v = None
    if verifs and isinstance(verifs[-1], dict):
        v = verifs[-1]
        latest_v = {"cmd": v.get("cmd"), "exit_code": v.get("exit_code"), "log_path": v.get("log_path"), "metrics": v.get("metrics"), "adversarial": bool(v.get("adversarial", False)), "file_check_passed": v.get("file_check_passed")}
    return {
        "id": task_id,
        "milestone": task.get("milestone"),
        "title": task.get("title"),
        "status": task.get("status"),
        "kind": task.get("kind", "feature"),
        "owner_worker": task.get("owner_worker"),
        "files": list(task.get("files") or []),
        "deps": list(task.get("deps") or []),
        "downstream_dependents": downstream,
        "reqs": [{"id": rid, "title": str((reqs_map.get(rid) or {}).get("title") or "")} for rid in (task.get("reqs") or [])],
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
        "reviews": [{"round": r.get("round"), "reviewer": r.get("reviewer"), "lens": str(r.get("lens") or "general"), "result": r.get("result"), "review_file": r.get("review_file")} for r in (task.get("reviews") or []) if isinstance(r, dict)],
        "open_issues": [
            {"id": iid, "kind": it.get("kind"), "blocking": bool(it.get("blocking", False)), "title": it.get("title")}
            for iid, it in sorted(issues.items())
            if isinstance(it, dict) and it.get("status") == "open" and (it.get("milestone") == task.get("milestone") or it.get("scope") == task_id)
        ],
    }


def _build_scope_view(data: dict[str, Any], target_mids: list[str]) -> dict[str, Any]:
    milestones = data.get("milestones") or {}
    tasks = data.get("tasks") or {}
    workers = data.get("workers") or {}
    issues = data.get("issues") or {}
    anchor = data.get("request_anchor") if isinstance(data.get("request_anchor"), dict) else {}
    now = utc_now()
    tset = set(target_mids)
    scoped_tids = sorted(
        tid for tid, t in tasks.items()
        if isinstance(t, dict) and t.get("milestone") in tset and not is_task_inactive(t)
    )
    active_mids = {m for m in tset if isinstance(milestones.get(m), dict) and is_milestone_active(milestones[m])}
    exec_tids = [tid for tid in scoped_tids if tasks[tid].get("milestone") in active_mids]
    exec_set = set(exec_tids)
    exec_deps = {tid: [d for d in (tasks[tid].get("deps") or []) if d in exec_set] for tid in exec_tids}
    layers_raw = compute_dag_layers(exec_tids, exec_deps)
    parallel_layers = [{"layer": idx, "tasks": layer} for idx, layer in enumerate(layers_raw)]
    ready_tasks = compute_ready_tasks(data, target_mids=target_mids)
    wip = data.get("wip_limits") if isinstance(data.get("wip_limits"), dict) else {"author": 3, "review": 2}
    cooldowns = {
        v: {"until": cd.get("expires_at") or cd.get("until"), "reason": cd.get("reason")}
        for v, cd in sorted((data.get("vendor_cooldowns") or {}).items())
        if isinstance(cd, dict) and is_cooldown_active(cd, now)
    }
    quotas_checked_at = max(
        (
            str(v.get("updated_at") or "").strip()
            for v in (data.get("vendor_quotas") or {}).values()
            if isinstance(v, dict) and str(v.get("updated_at") or "").strip()
        ),
        default=None,
    )
    return {
        "project": str(data.get("project") or ""),
        "locale": str(data.get("locale") or "en"),
        "vcs": str(data.get("vcs") or "git"),
        "repo_dir": data.get("repo_dir"),
        "code_roots": list(data.get("code_roots") or []),
        "frozen_paths": list(data.get("frozen_paths") or []),
        "wip_limits": {"author": int(wip.get("author", 3)), "review": int(wip.get("review", 2))},
        "integrity_mode": str(data.get("integrity_mode") or "development"),
        "request_locked": bool(anchor.get("locked", False)),
        "core_goal": str(anchor.get("core_goal") or "").strip() if anchor.get("locked") else "",
        "milestones": [{"id": mid, "title": milestones[mid].get("title"), "status": milestones[mid].get("status"), "active": bool(milestones[mid].get("active", False))} for mid in target_mids if isinstance(milestones.get(mid), dict)],
        "ready_tasks": ready_tasks,
        "parallel_layers": parallel_layers,
        "max_parallel_width": max((len(layer) for layer in layers_raw), default=0),
        "tasks": [
            {
                "id": tid,
                "milestone": t.get("milestone"),
                "title": t.get("title"),
                "status": t.get("status"),
                "owner_worker": t.get("owner_worker"),
                "files": list(t.get("files") or []),
                "deps": list(t.get("deps") or []),
                "blocked_by": sorted(
                    d for d in (t.get("deps") or [])
                    if isinstance(tasks.get(d), dict) and not is_task_inactive(tasks[d]) and tasks[d].get("status") != "done"
                ),
                "resource_lock": t.get("resource_lock"),
                "review_lenses": list(t.get("review_lenses") or []),
                "rejection_rounds": int(t.get("rejection_rounds", 0)),
                "needs_arch_challenge": bool(t.get("needs_arch_challenge", False)),
                "awaiting_user_decision": bool(t.get("awaiting_user_decision", False)),
            }
            for tid in scoped_tids
            for t in (tasks[tid],)
        ],
        "active_workers": [
            {"name": wn, "tier": w.get("tier"), "parent": w.get("parent"), "role": w.get("role"), "model": w.get("model"), "workspace": w.get("workspace"), "milestone": w.get("milestone")}
            for wn, w in sorted(workers.items())
            if isinstance(w, dict) and w.get("status") == "active"
        ],
        "open_issues": [
            {"id": iid, "kind": it.get("kind"), "blocking": bool(it.get("blocking", False)), "milestone": it.get("milestone"), "title": it.get("title")}
            for iid, it in sorted(issues.items())
            if isinstance(it, dict) and it.get("status") == "open"
        ],
        "metrics": _collect_metrics_summary(data),
        "active_cooldowns": cooldowns,
        "quotas_checked_at": quotas_checked_at,
    }


def _format_scope_text(payload: dict[str, Any]) -> str:
    wip = payload.get("wip_limits") or {}
    lines = [
        f"Project: {payload['project']} | locale={payload['locale']} | vcs={payload['vcs']} | integrity={payload['integrity_mode']} | wip={wip.get('author', 3)}/{wip.get('review', 2)}",
        f"Request locked: {'yes' if payload['request_locked'] else 'no'}" + (f" | Goal: {payload['core_goal']}" if payload["core_goal"] else ""),
        f"Milestones ({len(payload['milestones'])}): " + (", ".join(f"{m['id']}[{m['status']}]" for m in payload["milestones"]) or "none"),
    ]
    if payload.get("ready_tasks"):
        lines.append(
            "Ready to swarm (" + str(len(payload["ready_tasks"])) + "): "
            + ", ".join(
                f"{r['id']}(blocks={r['blocks_count']}" + (f",lock={r['resource_lock']}" if r.get("resource_lock") else "") + ")"
                for r in payload["ready_tasks"]
            )
        )
    if payload.get("parallel_layers"):
        lines.append(
            "Parallel layers (max_width=" + str(payload.get("max_parallel_width", 0)) + "): "
            + " -> ".join(f"L{item['layer']}[{', '.join(item['tasks'])}]" for item in payload["parallel_layers"])
        )
    lines.append(f"Tasks ({len(payload['tasks'])}):")
    for t in payload["tasks"]:
        flags = []
        if t.get("blocked_by"):
            flags.append("waiting:" + ",".join(t["blocked_by"]))
        if t.get("resource_lock"):
            flags.append("lock:" + str(t["resource_lock"]))
        if t["needs_arch_challenge"]:
            flags.append("arch-challenge")
        if t["awaiting_user_decision"]:
            flags.append("awaiting-user")
        fstr = f" ({', '.join(flags)})" if flags else ""
        lines.append(f"  - {t['id']} [{t['status']}] ({t['milestone']}, owner={t['owner_worker'] or '-'}){fstr}: {t['title']}")
    lines.append(f"Active workers ({len(payload['active_workers'])}): " + (", ".join(f"{w['name']}({w['role']},{w['model']})" for w in payload["active_workers"]) or "none"))
    if payload["active_cooldowns"]:
        lines.append("Active cooldowns: " + ", ".join(f"{v} until {c['until']}" for v, c in payload["active_cooldowns"].items()))
    if payload.get("quotas_checked_at"):
        lines.append(f"Quota snapshot (static, last probe): {payload['quotas_checked_at']}")
    if payload["open_issues"]:
        lines.append(f"Open issues ({len(payload['open_issues'])}): " + ", ".join(f"{i['id']}({i['kind']})" for i in payload["open_issues"]))
    return "\n".join(lines)


def cmd_view(args: argparse.Namespace, state_path: Path) -> int:
    """Progressive read-only inspection, empirical model stats, and schedule validation."""
    with file_lock(state_path):
        data = load_schedule(state_path)

    as_json = bool(getattr(args, "json", False))
    tr_dir = getattr(args, "transcript_dir", None)
    want_validate = bool(getattr(args, "validate", False)) or bool(getattr(args, "check_completion", False))
    want_stats = bool(getattr(args, "stats", False))
    tid = str(getattr(args, "task", None) or "").strip()
    mid = str(getattr(args, "milestone", None) or "").strip()
    want_all = bool(getattr(args, "all", False))

    if want_validate:
        errors, warnings = validate_schedule(
            data,
            check_completion=bool(getattr(args, "check_completion", False)),
            state_path=state_path,
            transcript_dir=tr_dir,
        )
        res = {"valid": len(errors) == 0, "errors": errors, "warnings": warnings}
        if as_json:
            print(json.dumps(res, indent=2))
        else:
            print("VALID" if res["valid"] else "INVALID")
            for e in errors:
                print(f"ERROR: {e}")
            for w in warnings:
                print(f"WARNING: {w}")
        return 0 if res["valid"] else 1

    if want_stats:
        stats, unassigned = compute_model_stats(data, transcript_dir=tr_dir, state_path=state_path)
        payload = {"models": stats, "unassigned_todo_tasks": unassigned}
        if as_json:
            print(json.dumps(payload, indent=2))
        else:
            for m, s in sorted(stats.items()):
                eff = s.get("effective_tokens_per_done_task")
                eff_s = f"{eff:g}" if eff is not None else "-"
                print(
                    f"{m}: done={s['tasks_done']}/{s['tasks_total']} first_pass={s['first_pass_done']} "
                    f"rej={s['total_rejection_rounds']} rev_escapes={s['reviewer_escaped_regressions']} "
                    f"eff_tok_per_done={eff_s}"
                )
        return 0

    if tid:
        if tid not in (data.get("tasks") or {}):
            return err_exit(f"Task '{tid}' not found.")
        payload = _build_task_view(data, tid)
        print(json.dumps(payload, indent=2) if as_json else "\n".join([
            f"Task: {payload['id']} [{payload['status']}] ({payload['kind']})",
            f"Title: {payload['title']}",
            f"Milestone: {payload['milestone']} | Owner: {payload['owner_worker'] or '-'}",
            f"Files: {', '.join(payload['files']) or 'none'}",
            f"Deps: {', '.join(payload['deps']) or 'none'} | Downstream: {', '.join(payload['downstream_dependents']) or 'none'}",
            f"Review lenses: {', '.join(payload['review_lenses']) or 'general'} | Rejections: {payload['rejection_rounds']}",
        ]))
        return 0

    milestones = data.get("milestones") or {}
    if mid:
        if mid not in milestones:
            return err_exit(f"Milestone '{mid}' not found.")
        target_mids = [mid]
    elif want_all:
        target_mids = sorted(milestones.keys())
    else:
        target_mids = sorted(m for m, r in milestones.items() if isinstance(r, dict) and not is_milestone_closed(r) and not is_milestone_dropped(r))
        if not target_mids:
            target_mids = sorted(milestones.keys())

    payload = _build_scope_view(data, target_mids)
    print(json.dumps(payload, indent=2) if as_json else _format_scope_text(payload))
    return 0
