"""Wave closure, monitor rotation enforcement, lossless archiving, cost backfill, and HANDOFF.md rendering."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any

from .roles import ROLE_SPECS, canonicalize_role, is_monitor_worker
from .storage import (
    atomic_write_text,
    emit_jit_hints,
    err_exit,
    file_lock,
    format_md_code,
    get_guards_path,
    get_progress_renderer,
    is_cooldown_active,
    is_milestone_closed,
    is_milestone_dropped,
    is_protected_output_path,
    is_strictly_within,
    is_task_inactive,
    load_schedule,
    record_seq_snapshot,
    run_git_cmd,
    sanitize_filename_part,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)
from .telemetry import (
    compute_model_stats,
    compute_project_cost_telemetry,
    compute_weighted_critical_path,
    merge_catalog_model_stats,
    refresh_schedule_cost_snapshots,
)
from .transcript_audit import audit_worker_transcript, discover_swarm_members
from .validation import (
    find_worker_task_contributions,
    is_passing_verification,
    load_archived_records,
    validate_schedule,
)
from .verify_cmd import run_code_check
from .workspace_fs import verify_frozen_baseline

_OVERHEAD_WARN_THRESHOLD_PCT = 25.0

_WAVE_H2_RE = re.compile(
    r"^##\s+(?:\[([A-Za-z0-9_-]+)\]|Wave\s+([A-Za-z0-9_-]+)\b|([A-Za-z0-9_-]+)\s*:)",
    re.IGNORECASE,
)


def _check_discarded_worker_exemption(
    data: dict[str, Any], worker_name: str, worker_rec: dict[str, Any], mid: str
) -> str | None:
    """Verify fail-closed preconditions before exempting a discarded worker from wave-close audit blocking."""
    if worker_rec.get("status") != "killed":
        return "discarded worker must have status 'killed'"
    if not str(worker_rec.get("discard_reason") or "").strip():
        return "discarded worker is missing non-empty discard_reason"
    contribs = find_worker_task_contributions(data, worker_name)
    if contribs:
        return f"discarded worker still referenced in active/done task(s): {', '.join(contribs)}"

    canon_role = canonicalize_role(str(worker_rec.get("role") or ""), worker_name=worker_name)
    spec = ROLE_SPECS.get(canon_role or "")
    if spec is None:
        return f"unknown worker role '{worker_rec.get('role')}'"

    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}

    def _is_clean_worker(name: str) -> bool:
        clean = str(name or "").strip()
        if not clean or clean == worker_name:
            return False
        rec = workers.get(clean)
        return not (isinstance(rec, dict) and rec.get("discarded") is True)

    if spec.requires_task:
        for tid in worker_rec.get("assigned_tasks") or []:
            t = tasks.get(str(tid))
            if not isinstance(t, dict) or is_task_inactive(t):
                continue
            if spec.is_author:
                if not _is_clean_worker(str(t.get("owner_worker") or "")):
                    return f"task '{tid}' lacks a clean replacement owner_worker"
            elif canon_role == "isolated-reviewer":
                revs = t.get("reviews") or []
                if not any(
                    isinstance(r, dict)
                    and r.get("result") == "pass"
                    and r.get("reviewer_isolated") is True
                    and _is_clean_worker(str(r.get("reviewer") or ""))
                    for r in revs
                ):
                    return f"task '{tid}' lacks a clean passing isolated-reviewer replacement"
            elif canon_role == "challenger":
                if t.get("needs_arch_challenge") is True:
                    return f"task '{tid}' still has unresolved architecture challenge"
            elif spec.is_reviewer:
                revs = t.get("reviews") or []
                if not any(
                    isinstance(r, dict)
                    and r.get("result") == "pass"
                    and _is_clean_worker(str(r.get("reviewer") or ""))
                    for r in revs
                ):
                    return f"task '{tid}' lacks a clean passing reviewer replacement"
        return None

    has_replacement = False
    for own, ow in workers.items():
        if own == worker_name or not isinstance(ow, dict) or ow.get("discarded") is True:
            continue
        ow_role = canonicalize_role(str(ow.get("role") or ""), worker_name=own)
        if ow_role != canon_role:
            continue
        ow_ms = str(ow.get("milestone") or "").strip()
        if ow_ms == mid or (canon_role == "monitor" and is_monitor_worker(own, ow) and ow_ms in ("", mid)):
            has_replacement = True
            break
    if not has_replacement:
        return f"wave '{mid}' lacks a clean non-discarded '{canon_role}' replacement"
    return None


def _evaluate_wave_entropy(data: dict[str, Any], art_dir: Path) -> tuple[dict[str, Any] | None, list[str]]:
    """Compare current repo_mass and structural checks against saved repo_baseline without blocking wave close."""
    repo_dir = str(data.get("repo_dir") or "").strip()
    rules = data.get("code_rules") if isinstance(data.get("code_rules"), dict) else None
    base = rules.get("repo_baseline") if isinstance(rules, dict) and isinstance(rules.get("repo_baseline"), dict) else None
    if not repo_dir or base is None:
        return None, []
    layers = [str(x).strip() for x in (rules.get("layer_order") or []) if str(x).strip()] if isinstance(rules, dict) else []
    res = run_code_check(
        repo_dir,
        layer_order=layers,
        ssh_host=data.get("ssh_host"),
        ignore_paths=[art_dir, *(data.get("denied_paths") or [])],
        skip_git=(str(data.get("vcs") or "git").strip().lower() != "git"),
    )
    mass = res.get("repo_mass") if isinstance(res.get("repo_mass"), dict) else {}
    base_lines = int(base.get("source_lines") or 0)
    cur_lines = int(mass.get("source_lines") or 0)
    delta_lines = cur_lines - base_lines
    delta_pct = round(100.0 * delta_lines / base_lines, 1) if base_lines > 0 else 0.0
    dup_cnt = len(res.get("duplicate_blocks") or [])
    unref_cnt = len(res.get("unreferenced_symbols") or [])
    viol_cnt = len(res.get("violations") or [])
    report: dict[str, Any] = {
        "baseline_source_lines": base_lines,
        "current_source_lines": cur_lines,
        "delta_source_lines": delta_lines,
        "delta_source_pct": delta_pct,
        "duplicate_blocks_count": dup_cnt,
        "unreferenced_symbols_count": unref_cnt,
        "violations_count": viol_cnt,
        "passed": bool(res.get("passed")),
    }
    warns: list[str] = []
    if base_lines > 0 and delta_lines >= 100 and delta_pct > 20.0:
        warns.append(
            f"[entropy] Source lines grew by +{delta_lines} ({delta_pct}% over saved baseline {base_lines}); "
            "review for dead code or structural consolidation."
        )
    if dup_cnt > 0:
        warns.append(f"[entropy] AST scan detected {dup_cnt} duplicate code block(s); run 'pm_track.py verify --check-code --diagnose'.")
    if unref_cnt > 0:
        warns.append(f"[entropy] AST scan detected {unref_cnt} unreferenced symbol(s); run 'pm_track.py verify --check-code --diagnose'.")
    if viol_cnt > 0:
        warns.append(f"[entropy] AST scan reported {viol_cnt} structural/layer violation(s); run 'pm_track.py verify --check-code --diagnose'.")
    if isinstance(rules, dict):
        rules["last_wave_entropy"] = report
    return report, warns


def _list_linked_worktrees(repo_dir: str | Path, ssh_host: str | None = None) -> list[str]:
    host = str(ssh_host or "").strip() or None
    if (host and shutil.which("ssh") is None) or (not host and (not Path(str(repo_dir)).is_dir() or shutil.which("git") is None)):
        return []
    proc = run_git_cmd(repo_dir, ["worktree", "list", "--porcelain"], ssh_host=host)
    if proc.returncode != 0:
        return []
    wts = [ln[len("worktree ") :].strip() for ln in proc.stdout.decode("utf-8", errors="replace").splitlines() if ln.startswith("worktree ")]
    return wts[1:]


def _archive_doc_wave_sections(art_dir: Path, mid: str, archive_dir: Path) -> list[str]:
    archived: list[str] = []
    safe_ms = sanitize_filename_part(mid)
    for doc_name in ("DECISIONS.md", "CONTRACTS.md"):
        doc_path = art_dir / doc_name
        if not doc_path.is_file():
            continue
        lines = doc_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        out_lines: list[str] = []
        extracted: list[str] = []
        in_fence = False
        idx = 0
        while idx < len(lines):
            ln = lines[idx]
            if ln.lstrip().startswith(("```", "~~~")):
                in_fence = not in_fence
                out_lines.append(ln)
                idx += 1
                continue
            if not in_fence and (m := _WAVE_H2_RE.match(ln)):
                raw_m = (m.group(1) or m.group(2) or m.group(3) or "").lower()
                if raw_m == mid.lower():
                    sec = [ln]
                    sec_fence = False
                    idx += 1
                    while idx < len(lines):
                        nxt = lines[idx]
                        if nxt.lstrip().startswith(("```", "~~~")):
                            sec_fence = not sec_fence
                        elif not sec_fence and (nxt.startswith("## ") or nxt.startswith("# ")):
                            break
                        sec.append(nxt)
                        idx += 1
                    extracted.append("".join(sec).strip())
                    out_lines.append(f"> Archived {mid} section to archive/{safe_ms}/{doc_name}.\n\n")
                    continue
            out_lines.append(ln)
            idx += 1
        if extracted:
            dest = archive_dir / safe_ms / doc_name
            prev = dest.read_text(encoding="utf-8") if dest.is_file() else ""
            chunk = "\n\n".join(extracted) + "\n"
            atomic_write_text(dest, (prev.rstrip() + "\n\n" + chunk) if prev.strip() else chunk)
            atomic_write_text(doc_path, "".join(out_lines))
            archived.append(dest.as_posix())
    return archived


def _compact_wave_slice(data: dict[str, Any], mid: str, archive_dir: Path) -> Path:
    """Write lossless archive/<M>/schedule_slice.json and trim closed wave bloat from main schedule.json."""
    safe_ms = sanitize_filename_part(mid)
    tasks = data.get("tasks") or {}
    workers = data.get("workers") or {}
    ms_tasks = {tid: copy.deepcopy(t) for tid, t in tasks.items() if isinstance(t, dict) and t.get("milestone") == mid}

    # Collect workers belonging exclusively to this closed wave (and already killed)
    wave_workers: dict[str, Any] = {}
    archived_w_set = set(data.get("archived_workers") or [])
    archived_rev_list = list(data.get("archived_reviewers") or [])
    seen_rev_pairs = {(str(x.get("reviewer")), str(x.get("task"))) for x in archived_rev_list if isinstance(x, dict)}

    for tid, t in ms_tasks.items():
        for r in t.get("reviews") or []:
            if isinstance(r, dict) and (rn := str(r.get("reviewer") or "").strip()):
                if (rn, tid) not in seen_rev_pairs:
                    seen_rev_pairs.add((rn, tid))
                    archived_rev_list.append({"reviewer": rn, "task": tid})
        for cr in t.get("challenge_reviews") or []:
            if isinstance(cr, dict) and (cn := str(cr.get("challenger") or "").strip()):
                if (cn, tid) not in seen_rev_pairs:
                    seen_rev_pairs.add((cn, tid))
                    archived_rev_list.append({"reviewer": cn, "task": tid})

    for wn in list(workers.keys()):
        w = workers[wn]
        if not isinstance(w, dict) or w.get("status") != "killed":
            continue
        w_ms = str(w.get("milestone") or "").strip()
        if w_ms == mid or is_monitor_worker(wn, w):
            wave_workers[wn] = copy.deepcopy(w)
            archived_w_set.add(wn)
            workers.pop(wn, None)

    replan = data.get("replan_log") or []
    rlog_path = archive_dir / "replan_log.jsonl"
    if len(replan) > 20:
        old_entries = replan[:-20]
        prev_txt = rlog_path.read_text(encoding="utf-8") if rlog_path.is_file() else ""
        new_lines = "".join(json.dumps(e) + "\n" for e in old_entries)
        atomic_write_text(rlog_path, prev_txt + new_lines)
        data["replan_log"] = replan[-20:]

    slice_payload = {
        "milestone": mid,
        "archived_at": utc_now(),
        "milestone_record": copy.deepcopy((data.get("milestones") or {}).get(mid)),
        "tasks": ms_tasks,
        "workers": wave_workers,
    }
    slice_path = archive_dir / safe_ms / "schedule_slice.json"
    atomic_write_text(slice_path, json.dumps(slice_payload, indent=2) + "\n")

    # Compact task arrays in main schedule.json while keeping proof records & archived_stats
    for tid, t in tasks.items():
        if not isinstance(t, dict) or t.get("milestone") != mid or t.get("status") != "done":
            continue
        verifs = t.get("verifications") or []
        revs = t.get("reviews") or []
        by_owner: dict[str, dict[str, int]] = {}
        by_rev: dict[str, dict[str, int]] = {}
        keep_v: set[int] = set()
        if verifs:
            keep_v.add(len(verifs) - 1)
            for idx, v in enumerate(verifs):
                if is_passing_verification(v) and (v.get("adversarial") or v.get("file_check_passed") or v.get("metrics")):
                    keep_v.add(idx)
            for idx, v in enumerate(verifs):
                if idx not in keep_v and isinstance(v, dict):
                    om = str(v.get("owner_model") or t.get("completed_model") or "unknown")
                    b = by_owner.setdefault(om, {"verify_runs": 0, "verify_failures": 0, "scope_violations": 0})
                    b["verify_runs"] += 1
                    if v.get("exit_code") != 0:
                        b["verify_failures"] += 1
                    if v.get("file_check_passed") is False:
                        b["scope_violations"] += 1
            t["verifications"] = [verifs[i] for i in sorted(keep_v)]

        keep_r: set[int] = set()
        if revs:
            keep_r.add(len(revs) - 1)
            req_l = set(t.get("review_lenses") or [])
            for idx, r in enumerate(revs):
                if isinstance(r, dict) and r.get("result") == "pass" and (r.get("reviewer_isolated") or str(r.get("lens") or "general") in req_l):
                    keep_r.add(idx)
            for idx, r in enumerate(revs):
                if idx not in keep_r and isinstance(r, dict):
                    rm = str(r.get("reviewer_model") or "unknown")
                    b = by_rev.setdefault(rm, {"reviews_total": 0, "reviews_rejected": 0})
                    b["reviews_total"] += 1
                    if r.get("result") == "fail":
                        b["reviews_rejected"] += 1
            t["reviews"] = [revs[i] for i in sorted(keep_r)]
        if by_owner or by_rev:
            t["archived_stats"] = {"by_owner_model": by_owner, "by_reviewer_model": by_rev}

    data["archived_workers"] = sorted(archived_w_set)
    data["archived_reviewers"] = archived_rev_list
    return slice_path


def render_handoff_markdown(
    data: dict[str, Any],
    *,
    state_path: Path | None = None,
    transcript_dir: Path | str | None = None,
) -> str:
    """Render high-signal human-review HANDOFF.md with DAG cost telemetry and critical path."""
    project = str(data.get("project") or "Unnamed Project")
    milestones = data.get("milestones") or {}
    tasks = data.get("tasks") or {}
    issues = data.get("issues") or {}
    anchor = data.get("request_anchor") if isinstance(data.get("request_anchor"), dict) else {}
    tel = compute_project_cost_telemetry(data, state_path=state_path, transcript_dir=transcript_dir)
    cp_sec, cp_nodes = compute_weighted_critical_path(data)
    stats, _ = compute_model_stats(data, transcript_dir=transcript_dir, state_path=state_path)

    active_tasks = [t for t in tasks.values() if isinstance(t, dict) and not is_task_inactive(t)]
    done_cnt = sum(1 for t in active_tasks if t.get("status") == "done")
    lines = [
        f"# Wave Handoff: {project}",
        "",
        f"- Generated: `{utc_now()}`",
        f"- Completion: `{done_cnt}/{len(active_tasks)}` tasks done | Schema: `v{data.get('schema_version', 5)}` | VCS: `{data.get('vcs', 'git')}`",
    ]
    if anchor.get("locked"):
        lines.append(f"- Locked Core Goal: {anchor.get('core_goal', '')}")
    if cp_nodes:
        lines.append(f"- Weighted Critical Path: `{cp_sec:g}s` ({' -> '.join(cp_nodes)})")

    lines.extend(["", "## Milestones", "", "| ID | Title | Status | Closed At |", "| --- | --- | --- | --- |"])
    for mid in sorted(milestones):
        ms = milestones[mid]
        if isinstance(ms, dict):
            lines.append(f"| {format_md_code(mid)} | {ms.get('title', '')} | {format_md_code(ms.get('status', 'planned'))} | {ms.get('closed_at') or '-'} |")

    if tel.get("has_cost_data"):
        tot = tel["total"]
        lines.extend([
            "",
            "## Cost and Rework Telemetry",
            "",
            f"- Total tokens: input=`{tot['input_tokens']}`, cache_read=`{tot['cache_read_tokens']}` ({tel['cache_read_pct']}%), output=`{tot['output_tokens']}`, turns=`{tot['turns']}`, verify_sec=`{tot['verify_sec']}`",
            f"- Orchestration overhead share: `{tel['overhead_token_share_pct']}%`",
        ])
        if float(tel.get("overhead_token_share_pct") or 0.0) > _OVERHEAD_WARN_THRESHOLD_PCT:
            lines.append(
                f"- Overhead advisory: orchestration share `{tel['overhead_token_share_pct']}%` exceeds "
                f"`{_OVERHEAD_WARN_THRESHOLD_PCT:g}%`; consider flatter tier depth (`depth=1`) or fewer concurrent workers on small/serial waves."
            )
        lines.extend([
            "",
            "| Task | Pass0 Active Tok | Local Rework Tok | Escaped Rework Tok | Rework Ratio | Verify Sec |",
            "| --- | --- | --- | --- | --- | --- |",
        ])
        for tid, tc in sorted((tel.get("tasks") or {}).items()):
            p0 = int(tc["pass0"]["input_tokens"]) + int(tc["pass0"]["output_tokens"])
            lr = int(tc["local_rework"]["input_tokens"]) + int(tc["local_rework"]["output_tokens"])
            er = int(tc["escaped_rework"]["input_tokens"]) + int(tc["escaped_rework"]["output_tokens"])
            lines.append(f"| {format_md_code(tid)} | {p0} | {lr} | {er} | {tc['rework_token_ratio']:.2%} | {tc['total']['verify_sec']} |")

    if stats:
        lines.extend(["", "## Model Empirical Stats", "", "| Model | Done/Total | First Pass | Rejections | Escaped Regr. | Reviewer Escapes | Eff. Tok/Done |", "| --- | --- | --- | --- | --- | --- | --- |"])
        for m, s in sorted(stats.items()):
            eff = f"{s['effective_tokens_per_done_task']:g}" if s.get("effective_tokens_per_done_task") is not None else "-"
            lines.append(f"| {format_md_code(m)} | {s['tasks_done']}/{s['tasks_total']} | {s['first_pass_done']} | {s['total_rejection_rounds']} | {s['escaped_regressions']} | {s['reviewer_escaped_regressions']} | {eff} |")

    open_issues = [it for it in issues.values() if isinstance(it, dict) and it.get("status") == "open"]
    if open_issues:
        lines.extend(["", "## Open Risks and Issues", ""])
        for it in sorted(open_issues, key=lambda x: str(x.get("id") or "")):
            lines.append(f"- `{it.get('id')}` [{it.get('kind')}, blocking={bool(it.get('blocking'))}]: {it.get('title')}")

    active_cds = {v: cd for v, cd in (data.get("vendor_cooldowns") or {}).items() if isinstance(cd, dict) and is_cooldown_active(cd)}
    if active_cds:
        lines.extend(["", "## Active Vendor Cooldowns", ""])
        for v, cd in sorted(active_cds.items()):
            lines.append(f"- `{v}`: until `{cd.get('expires_at') or cd.get('until')}` ({cd.get('reason', '')})")

    arch_workers, _, _ = load_archived_records(state_path=state_path)
    discarded_rows: dict[str, dict[str, Any]] = {}
    for src_w in (arch_workers, data.get("workers") or {}):
        if isinstance(src_w, dict):
            for wn, wr in src_w.items():
                if isinstance(wr, dict) and wr.get("discarded") is True:
                    discarded_rows[str(wn)] = wr
    if discarded_rows:
        lines.extend(["", "## Discarded Workers", ""])
        for wn, wr in sorted(discarded_rows.items()):
            viols = wr.get("discard_audit_violations") or []
            lines.append(
                f"- `{wn}` (`{wr.get('role', 'unknown')}`, milestone `{wr.get('milestone') or '-'}`): "
                f"{wr.get('discard_reason', '')} (audit_violations={len(viols)})"
            )

    last_entropy = ((data.get("code_rules") or {}).get("last_wave_entropy")) if isinstance(data.get("code_rules"), dict) else None
    if isinstance(last_entropy, dict):
        sign = "+" if int(last_entropy.get("delta_source_lines", 0)) >= 0 else ""
        lines.extend([
            "",
            "## Structural Entropy Summary",
            "",
            f"- Source lines: `{last_entropy.get('current_source_lines', 0)}` "
            f"({sign}{last_entropy.get('delta_source_lines', 0)} / {sign}{last_entropy.get('delta_source_pct', 0)}% vs baseline `{last_entropy.get('baseline_source_lines', 0)}`)",
            f"- Duplicates: `{last_entropy.get('duplicate_blocks_count', 0)}` | "
            f"Unreferenced symbols: `{last_entropy.get('unreferenced_symbols_count', 0)}` | "
            f"Violations: `{last_entropy.get('violations_count', 0)}`",
        ])

    lines.append("")
    return "\n".join(lines)


def cmd_close_wave(args: argparse.Namespace, state_path: Path) -> int:
    """Close milestone wave: enforce monitor rotation, audit transcripts/frozen paths, archive slice, backfill stats, render HANDOFF."""
    mid = str(args.milestone or "").strip()
    seq = int(args.seq)
    if not mid or seq < 0:
        return err_exit("--milestone and non-negative --seq are required.")
    tr_dir = getattr(args, "transcript_dir", None)
    req_tr = bool(getattr(args, "require_transcript", False))
    art_dir = state_path.resolve().parent
    handoff_out = Path(str(getattr(args, "handoff_out", None) or (art_dir / "HANDOFF.md")))
    render_out = Path(str(getattr(args, "render_out", None) or (art_dir / "PROGRESS.md")))
    if is_protected_output_path(handoff_out) and handoff_out.name.lower() != "handoff.md":
        return err_exit(f"Refusing to write --handoff-out to protected file '{handoff_out.name}'.")
    if is_protected_output_path(render_out) and render_out.name.lower() != "progress.md":
        return err_exit(f"Refusing to write --out to protected file '{render_out.name}'.")

    with file_lock(state_path):
        data = load_schedule(state_path)
        milestones = data.get("milestones") or {}
        if mid not in milestones:
            return err_exit(f"Milestone '{mid}' not found.")
        ms = milestones[mid]
        if is_milestone_dropped(ms):
            return err_exit(f"Cannot close dropped milestone '{mid}'.")
        cur_seq = int(data.get("last_milestone_seq", 0))
        if seq < cur_seq:
            return err_exit(f"--seq {seq} cannot be less than current last_milestone_seq ({cur_seq}).")

        tasks = data.get("tasks") or {}
        ms_active = [tid for tid, t in sorted(tasks.items()) if isinstance(t, dict) and t.get("milestone") == mid and not is_task_inactive(t)]
        unfinished = [tid for tid in ms_active if tasks[tid].get("status") != "done"]
        if unfinished:
            return err_exit(f"Cannot close milestone '{mid}': unfinished task(s): {', '.join(unfinished)}.")

        open_blk = sorted(
            iid for iid, it in (data.get("issues") or {}).items()
            if isinstance(it, dict) and it.get("status") == "open" and it.get("blocking") and (it.get("milestone") == mid or it.get("milestone") is None)
        )
        if open_blk:
            return err_exit(f"Cannot close milestone '{mid}': open blocking issue(s): {', '.join(open_blk)}.")

        workers = data.get("workers") or {}
        active_monitors = sorted(wn for wn, w in workers.items() if isinstance(w, dict) and w.get("status") == "active" and is_monitor_worker(wn, w))
        if active_monitors:
            return err_exit(
                f"Cannot close milestone '{mid}': active monitor(s) must be destroyed and rotated per wave ({', '.join(active_monitors)}). "
                "Kill them via swarm{action:'kill'} and 'pm_track.py spawn --worker ... --kill' first."
            )
        active_wave_w = sorted(
            wn for wn, w in workers.items()
            if isinstance(w, dict) and w.get("status") == "active" and str(w.get("milestone") or "") == mid
        )
        if active_wave_w:
            return err_exit(f"Cannot close milestone '{mid}': active wave worker(s) still running: {', '.join(active_wave_w)}.")

        # Ground Truth A: audit wave workers (task and non-task) with explicit fail-closed discard handling
        disc, broot = discover_swarm_members(data, state_path=state_path, transcript_dir=tr_dir)
        transcript_audits: list[dict[str, Any]] = []
        discarded_audits: list[dict[str, Any]] = []
        discard_warnings: list[str] = []
        audit_failures: list[str] = []
        for wn, w in sorted(workers.items()):
            if not isinstance(w, dict):
                continue
            if str(w.get("milestone") or "") == mid or is_monitor_worker(wn, w):
                ares = audit_worker_transcript(
                    wn, w, data, state_path=state_path, transcript_dir=tr_dir,
                    discovered_members=disc, brain_root=broot, require_transcript=req_tr,
                )
                transcript_audits.append(ares)
                if w.get("discarded") is True:
                    w["discard_audit_violations"] = list(ares["violations"])
                    if ares["status"] == "failed":
                        exempt_err = _check_discarded_worker_exemption(data, wn, w, mid)
                        if exempt_err is None:
                            ares["status"] = "discarded_exempted"
                            ares["discard_reason"] = str(w.get("discard_reason") or "")
                            discard_warnings.append(
                                f"[discarded-worker] '{wn}' ({ares['role']}) exempted with {len(ares['violations'])} "
                                f"transcript violation(s); reason: {ares['discard_reason']}"
                            )
                        else:
                            audit_failures.append(
                                f"{wn}: discarded exemption rejected ({exempt_err}); "
                                f"violations: {'; '.join(ares['violations'])}"
                            )
                    discarded_audits.append(ares)
                elif ares["status"] == "failed":
                    audit_failures.extend(f"{wn}: {v}" for v in ares["violations"])
                    if not find_worker_task_contributions(data, wn):
                        audit_failures.append(
                            f"{wn}: if aborted and cleanly replaced before contributing, retire via "
                            f"'pm_track.py spawn --worker {wn} --kill --discard --reason <text>'."
                        )
        if audit_failures:
            return err_exit("Wave close blocked by host transcript violations:\n" + "\n".join(f"  - {v}" for v in audit_failures))

        # Ground Truth B: always-on frozen_paths SHA-256 baseline check across git/fs/none
        frozen_viols = verify_frozen_baseline(data, artifact_dir=art_dir)
        if frozen_viols:
            return err_exit("Wave close blocked by frozen_paths baseline violations:\n" + "\n".join(f"  - {v}" for v in frozen_viols))

        # Check stray linked worktrees only in git mode
        stray_wts: list[str] = []
        if str(data.get("vcs") or "git").lower() == "git" and data.get("repo_dir"):
            stray_wts = _list_linked_worktrees(data["repo_dir"], ssh_host=data.get("ssh_host"))
            if stray_wts:
                return err_exit(f"Cannot close wave while linked git worktree(s) remain: {', '.join(stray_wts)}.")

        now = utc_now()
        ms["status"] = "closed"
        ms["active"] = False
        ms["closed_at"] = now
        record_seq_snapshot(data, seq)
        tel = refresh_schedule_cost_snapshots(data, state_path=state_path, transcript_dir=tr_dir)
        overhead_warnings: list[str] = []
        if tel.get("has_cost_data") and float(tel.get("overhead_token_share_pct") or 0.0) > _OVERHEAD_WARN_THRESHOLD_PCT:
            overhead_warnings.append(
                f"[overhead] Orchestration overhead share is {tel['overhead_token_share_pct']}% "
                f"(> {_OVERHEAD_WARN_THRESHOLD_PCT:g}% threshold); consider flatter tier depth (depth=1) or reduced parallelism for small/serial waves."
            )
        entropy_report, entropy_warnings = _evaluate_wave_entropy(data, art_dir)

        stats, _ = compute_model_stats(data, transcript_dir=tr_dir, state_path=state_path)
        cat_arg = getattr(args, "catalog", None)
        cat_path = Path(str(cat_arg)) if cat_arg else (get_guards_path().parent / "model-catalog.json")
        merge_catalog_model_stats(cat_path, str(data.get("project") or state_path.as_posix()), stats)

        archive_dir = art_dir / "archive"
        if not is_strictly_within(archive_dir, art_dir):
            return err_exit("Invalid archive directory path.")
        slice_path = _compact_wave_slice(data, mid, archive_dir)
        archived_docs = _archive_doc_wave_sections(art_dir, mid, archive_dir)

        val_errs, val_warns = validate_schedule(
            data,
            check_completion=bool(getattr(args, "check_completion", False)),
            state_path=state_path,
            transcript_dir=tr_dir,
        )
        val_warns = [*discard_warnings, *overhead_warnings, *entropy_warnings, *val_warns]
        if val_errs:
            for e in val_errs:
                print(f"Error: {e}", file=sys.stderr)
            return 1

        handoff_md = render_handoff_markdown(data, state_path=state_path, transcript_dir=tr_dir)
        progress_md = get_progress_renderer()(data)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
        atomic_write_text(handoff_out, handoff_md)
        atomic_write_text(render_out, progress_md)

    out_payload: dict[str, Any] = {
        "milestone": mid,
        "status": "closed",
        "seq": seq,
        "slice_path": slice_path.as_posix(),
        "archived_docs": archived_docs,
        "handoff_path": handoff_out.resolve().as_posix(),
        "progress_path": render_out.resolve().as_posix(),
        "catalog_updated": cat_path.as_posix(),
        "transcript_audits_count": len(transcript_audits),
        "discarded_workers_audited": discarded_audits,
        "warnings": val_warns,
    }
    if entropy_report is not None:
        out_payload["entropy_report"] = entropy_report
    print(json.dumps(out_payload, indent=2))
    emit_jit_hints(data, context="close-wave", stream=sys.stderr)
    return 0
