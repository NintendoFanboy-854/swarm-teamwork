"""Dual ground-truth commit gate ('gate'): transcript audit, frozen/code_roots check, review, challenge, and completion."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .roles import ROLE_SPECS, canonicalize_role
from .storage import (
    VALID_PROBE_KINDS,
    append_replan_log,
    atomic_write_text,
    emit_jit_hints,
    err_exit,
    file_lock,
    get_progress_renderer,
    is_exact_int,
    is_milestone_dropped,
    is_protected_output_path,
    is_task_inactive,
    load_schedule,
    normalize_path,
    record_seq_snapshot,
    run_git_cmd,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)
from .telemetry import refresh_schedule_cost_snapshots
from .transcript_audit import audit_worker_transcript, discover_swarm_members
from .validation import (
    check_author_reuse_transition,
    check_reviewer_reuse,
    check_task_done_requirements,
    compute_consecutive_rejection_rounds,
    evaluate_metrics,
    find_reviewer_other_tasks,
    infer_next_review_round,
    is_passing_verification,
    parse_metrics_input,
)
from .verify_cmd import build_verify_log_record, run_code_check
from .workspace_fs import check_task_file_scope, resolve_git_commit

_COMPLETE_ONLY_ATTRS = (
    ("commit", "--commit"),
    ("verify_log", "--verify-log"),
    ("probe_log", "--probe-log"),
    ("probe_kind", "--probe-kind"),
    ("metrics", "--metrics"),
    ("check_files", "--check-files"),
    ("check_code", "--check-code"),
    ("patch_file", "--patch-file"),
    ("base", "--base"),
    ("skip_file_check", "--skip-file-check"),
    ("allow_stale_base", "--allow-stale-base"),
    ("repro_checked", "--repro-checked"),
)


def _reject_complete_only_flags(args: argparse.Namespace, mode_label: str) -> str | None:
    bad = [flag for attr, flag in _COMPLETE_ONLY_ATTRS if bool(getattr(args, attr, None))]
    if bad:
        return f"Flag(s) {', '.join(bad)} are only valid with --complete (not in {mode_label} mode)."
    return None


def _collect_task_workers_to_kill(data: dict[str, Any], tid: str, owner: str, reviewer: str) -> list[str]:
    targets: list[str] = []
    for cand in (owner, reviewer):
        if cand and cand not in targets:
            targets.append(cand)
    tasks_map = data.get("tasks") or {}
    dropped = {m for m, r in (data.get("milestones") or {}).items() if isinstance(r, dict) and is_milestone_dropped(r)}
    for wn, w in sorted((data.get("workers") or {}).items()):
        if wn in targets or not isinstance(w, dict) or w.get("status") != "active":
            continue
        w_canon = canonicalize_role(str(w.get("role") or ""), worker_name=wn)
        spec = ROLE_SPECS.get(w_canon or "")
        if spec is None or not spec.requires_task:
            continue
        assigned = [str(x) for x in (w.get("assigned_tasks") or []) if str(x).strip()]
        if tid not in assigned:
            continue
        other_active = [
            otid for otid in assigned
            if otid != tid
            and isinstance(tasks_map.get(otid), dict)
            and not is_task_inactive(tasks_map[otid])
            and tasks_map[otid].get("status") != "done"
            and tasks_map[otid].get("milestone") not in dropped
        ]
        if not other_active:
            targets.append(wn)
    return targets


def _check_stale_base(args: argparse.Namespace, data: dict[str, Any], task: dict[str, Any]) -> tuple[str | None, tuple[str, str, str] | None]:
    if str(data.get("vcs") or "git").strip().lower() != "git":
        return None, None
    eff_repo = str(getattr(args, "repo_dir", None) or "").strip() or str(data.get("repo_dir") or "").strip()
    if not eff_repo:
        return None, None
    latest_pass = next((v for v in reversed(task.get("verifications") or []) if is_passing_verification(v)), None)
    tested_base = str((latest_pass or {}).get("tested_base_commit") or "").strip()
    if not tested_base:
        return None, None
    eff_ssh = (str(getattr(args, "ssh_host", None) or "").strip() or str(data.get("ssh_host") or "").strip()) or None
    head_sha = resolve_git_commit(eff_repo, "HEAD", eff_ssh)
    if not head_sha or head_sha == tested_base:
        return None, None
    commit_arg = str(getattr(args, "commit", None) or "").strip()
    if commit_arg:
        rc = resolve_git_commit(eff_repo, commit_arg, eff_ssh)
        if (rc == head_sha or head_sha.startswith(commit_arg)) and resolve_git_commit(eff_repo, "HEAD^", eff_ssh) == tested_base:
            return None, None
    if bool(getattr(args, "allow_stale_base", False)):
        reason = str(getattr(args, "reason", None) or "").strip()
        return (None, (tested_base, head_sha, reason)) if reason else ("--allow-stale-base requires non-empty --reason.", None)
    return f"Repository HEAD ({head_sha[:12]}) advanced past tested_base_commit ({tested_base[:12]}). Re-verify or pass --allow-stale-base --reason <text>.", None


def _try_kill_worker(data: dict[str, Any], task_id: str, wname: str, now: str) -> tuple[bool, str | None, str | None]:
    workers = data.get("workers") or {}
    w = workers.get(wname) if wname else None
    if not isinstance(w, dict) or w.get("status") != "active":
        return False, None, None
    kids = sorted(k for k, v in workers.items() if isinstance(v, dict) and v.get("status") == "active" and v.get("parent") == wname)
    if kids:
        return False, None, f"Cannot kill '{wname}' while active children exist: {', '.join(kids)}."
    dropped = {m for m, r in (data.get("milestones") or {}).items() if isinstance(r, dict) and is_milestone_dropped(r)}
    other_owned = sorted(
        tid for tid, t in (data.get("tasks") or {}).items()
        if tid != task_id and isinstance(t, dict) and t.get("owner_worker") == wname and t.get("status") != "done" and not is_task_inactive(t) and t.get("milestone") not in dropped
    )
    if other_owned:
        return False, f"Worker '{wname}' still owns active task(s): {', '.join(other_owned)}.", None
    w["status"], w["killed_at"] = "killed", now
    return True, None, None


def _handle_challenge(args: argparse.Namespace, state_path: Path) -> int:
    if bool(getattr(args, "complete", False)):
        return err_exit("--complete cannot be combined with --challenger / --decision.")
    if (bad_msg := _reject_complete_only_flags(args, "challenge")) is not None:
        return err_exit(bad_msg)
    tid = str(args.task or "").strip()
    challenger = str(args.challenger or "").strip()
    decision = str(args.decision or "").strip().lower()
    reason = str(getattr(args, "reason", None) or "").strip()
    if decision not in ("continue", "replan", "escalate-user") or not challenger or not reason:
        return err_exit("Challenge resolution requires --challenger, --decision (continue|replan|escalate-user), and non-empty --reason.")
    review_file = str(getattr(args, "review_file", None) or "").strip() or None
    if decision == "escalate-user" and not review_file:
        return err_exit("--decision escalate-user requires --review-file <path> pointing to the challenger evidence.")
    seq_arg = getattr(args, "seq", None)
    if seq_arg is not None and seq_arg < 0:
        return err_exit("--seq must be non-negative.")
    render_out = str(getattr(args, "render_out", None) or "").strip() or None
    if render_out and is_protected_output_path(Path(render_out)) and Path(render_out).name.lower() != "progress.md":
        return err_exit(f"Refusing to write --out to protected file '{Path(render_out).name}'.")
    tr_dir = getattr(args, "transcript_dir", None)
    req_tr = bool(getattr(args, "require_transcript", False))

    with file_lock(state_path):
        data = load_schedule(state_path)
        if tid not in (data.get("tasks") or {}):
            return err_exit(f"Task '{tid}' not found.")
        cur_seq = int(data.get("last_milestone_seq", 0))
        if seq_arg is not None and seq_arg < cur_seq:
            return err_exit(f"--seq {seq_arg} cannot be less than current last_milestone_seq ({cur_seq}).")
        task = data["tasks"][tid]
        owner = str(task.get("owner_worker") or "").strip()
        if challenger == owner:
            return err_exit(f"Challenger '{challenger}' cannot match owner_worker '{owner}'.")
        if (other := find_reviewer_other_tasks(data, challenger, tid, state_path=state_path)):
            return err_exit(f"Challenger '{challenger}' already participated on other task(s): {', '.join(other)}.")

        workers = data.get("workers") or {}
        c_rec = workers.get(challenger) if isinstance(workers.get(challenger), dict) else {"role": "challenger", "assigned_tasks": [tid]}
        if c_rec.get("discarded") is True:
            return err_exit(f"Challenger '{challenger}' was marked discarded and cannot resolve task '{tid}'.")
        disc, broot = discover_swarm_members(data, state_path=state_path, transcript_dir=tr_dir)
        audit_res = audit_worker_transcript(
            challenger, c_rec, data, state_path=state_path, transcript_dir=tr_dir,
            discovered_members=disc, brain_root=broot, require_transcript=req_tr,
        )
        if audit_res["status"] == "failed":
            return err_exit("Transcript audit failed for challenger:\n" + "\n".join(f"  - {v}" for v in audit_res["violations"]))

        now = utc_now()
        task.setdefault("challenge_reviews", []).append({
            "challenger": challenger,
            "challenger_model": str(c_rec.get("model") or "").strip(),
            "challenged_owner": owner,
            "decision": decision,
            "reason": reason,
            "review_file": review_file,
            "after_review_count": len(task.get("reviews") or []),
            "timestamp": now,
        })
        task["needs_arch_challenge"] = False
        if decision == "continue":
            task["rejection_rounds"] = 0
        elif decision == "escalate-user":
            task["awaiting_user_decision"] = True
            task["status"] = "blocked"
        elif decision == "replan":
            task["status"] = "todo"
        task["updated_at"] = now
        append_replan_log(data, "resolve-challenge", tid, f"decision={decision}; challenger={challenger}", reason)

        killed_workers: list[str] = []
        if bool(getattr(args, "kill_worker", False)):
            k_ok, _, k_err = _try_kill_worker(data, tid, challenger, now)
            if k_err:
                return err_exit(k_err)
            if k_ok:
                killed_workers.append(challenger)

        if seq_arg is not None:
            record_seq_snapshot(data, seq_arg)
        refresh_schedule_cost_snapshots(data, state_path=state_path, transcript_dir=tr_dir)
        md = get_progress_renderer()(data) if render_out else None
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
        if render_out and md is not None:
            atomic_write_text(Path(render_out), md)

    print(json.dumps({
        "task": tid,
        "challenger": challenger,
        "decision": decision,
        "status": task.get("status"),
        "awaiting_user_decision": bool(task.get("awaiting_user_decision", False)),
        "killed_workers": killed_workers,
        "transcript_audit": audit_res,
        "rendered_to": Path(render_out).as_posix() if render_out else None,
    }, indent=2))
    emit_jit_hints(data, context="gate", stream=sys.stderr)
    return 0


def cmd_gate(args: argparse.Namespace, state_path: Path) -> int:
    """Commit gate: dual ground-truth transcript & disk/frozen audit, reviews, challenges, and completion."""
    if getattr(args, "decision", None) or getattr(args, "challenger", None):
        return _handle_challenge(args, state_path)

    tid = str(args.task or "").strip()
    reviewer = str(getattr(args, "reviewer", None) or "").strip()
    result = str(getattr(args, "result", None) or "").strip().lower()
    if not tid or not reviewer or result not in ("pass", "fail"):
        return err_exit("gate requires --task, --reviewer, and --result (pass|fail), or --challenger with --decision.")

    complete = bool(getattr(args, "complete", False))
    if complete and result != "pass":
        return err_exit("--complete requires --result pass.")
    if not complete and (bad_msg := _reject_complete_only_flags(args, "non-complete review")) is not None:
        return err_exit(bad_msg)
    seq_arg = getattr(args, "seq", None)
    if seq_arg is not None and seq_arg < 0:
        return err_exit("--seq must be non-negative.")
    skip_fc = bool(getattr(args, "skip_file_check", False))
    skip_reason = str(getattr(args, "reason", None) or "").strip()
    if skip_fc and not skip_reason:
        return err_exit("--skip-file-check requires non-empty --reason.")
    render_out = str(getattr(args, "render_out", None) or "").strip() or None
    if render_out and is_protected_output_path(Path(render_out)) and Path(render_out).name.lower() != "progress.md":
        return err_exit(f"Refusing to write --out to protected file '{Path(render_out).name}'.")

    probe_log = getattr(args, "probe_log", None)
    probe_kind = str(getattr(args, "probe_kind", None) or "").strip().lower() or None
    if probe_kind and not probe_log:
        return err_exit("--probe-kind requires --probe-log.")
    if probe_kind and probe_kind not in VALID_PROBE_KINDS:
        return err_exit(f"Invalid --probe-kind '{probe_kind}'.")

    lens = str(getattr(args, "lens", None) or "general").strip() or "general"
    tr_dir = getattr(args, "transcript_dir", None)
    req_tr = bool(getattr(args, "require_transcript", False))

    with file_lock(state_path):
        data = load_schedule(state_path)
        tasks = data.get("tasks") or {}
        workers = data.get("workers") or {}
        if tid not in tasks:
            return err_exit(f"Task '{tid}' not found.")
        task = tasks[tid]
        if is_task_inactive(task):
            return err_exit(f"Cannot gate inactive task '{tid}' (status '{task.get('status')}').")

        owner = str(task.get("owner_worker") or "").strip()
        if reviewer == owner:
            return err_exit(f"Self-review rejected for task '{tid}': reviewer '{reviewer}' matches owner_worker.")
        if (rev_err := check_reviewer_reuse(data, task, tid, reviewer, lens, state_path=state_path)) is not None:
            return err_exit(rev_err)

        # Ground Truth A: Host transcript tool_calls audit for reviewer (and author on pass/complete)
        disc, broot = discover_swarm_members(data, state_path=state_path, transcript_dir=tr_dir)
        rev_rec = workers.get(reviewer) if isinstance(workers.get(reviewer), dict) else {"role": "verifier", "assigned_tasks": [tid]}
        if rev_rec.get("discarded") is True:
            return err_exit(f"Reviewer '{reviewer}' was marked discarded and cannot gate task '{tid}'.")
        audits: list[dict[str, Any]] = []
        rev_audit = audit_worker_transcript(
            reviewer, rev_rec, data, state_path=state_path, transcript_dir=tr_dir,
            discovered_members=disc, brain_root=broot, require_transcript=req_tr,
        )
        audits.append(rev_audit)
        if rev_audit["status"] == "failed":
            return err_exit(f"Transcript audit failed for reviewer '{reviewer}':\n" + "\n".join(f"  - {v}" for v in rev_audit["violations"]))

        if result == "pass" and owner:
            own_rec = workers.get(owner) if isinstance(workers.get(owner), dict) else {"role": "implementer", "assigned_tasks": [tid]}
            if own_rec.get("discarded") is True:
                return err_exit(f"Author '{owner}' was marked discarded and cannot pass gate for task '{tid}'.")
            own_audit = audit_worker_transcript(
                owner, own_rec, data, state_path=state_path, transcript_dir=tr_dir,
                discovered_members=disc, brain_root=broot, require_transcript=req_tr,
            )
            audits.append(own_audit)
            if own_audit["status"] == "failed":
                return err_exit(f"Transcript audit failed for author '{owner}':\n" + "\n".join(f"  - {v}" for v in own_audit["violations"]))

        now = utc_now()
        reviews = task.setdefault("reviews", [])
        round_num = int(args.round) if getattr(args, "round", None) is not None else infer_next_review_round(task, lens)
        rev_canon = canonicalize_role(str(rev_rec.get("role") or ""), worker_name=reviewer)
        is_isolated = bool(rev_rec.get("isolated_review")) or rev_canon == "isolated-reviewer"
        rev_entry: dict[str, Any] = {
            "round": int(round_num),
            "reviewer": reviewer,
            "result": result,
            "lens": lens,
            "timestamp": now,
        }
        if getattr(args, "review_file", None):
            rev_entry["review_file"] = str(args.review_file)
        if (rm := str(rev_rec.get("model") or "").strip()):
            rev_entry["reviewer_model"] = rm
        if owner and (am := str((workers.get(owner) or {}).get("model") or "").strip()):
            rev_entry["author_model"] = am
        if is_isolated:
            rev_entry["reviewer_isolated"] = True

        if not complete:
            cur_seq = int(data.get("last_milestone_seq", 0))
            if seq_arg is not None and seq_arg < cur_seq:
                return err_exit(f"--seq {seq_arg} cannot be less than current last_milestone_seq ({cur_seq}).")
            reviews.append(rev_entry)
            rej = compute_consecutive_rejection_rounds(task)
            task["rejection_rounds"] = rej
            reset_idx = int(task.get("reopened_at_review_count", 0))
            for cr in task.get("challenge_reviews") or []:
                if isinstance(cr, dict) and isinstance(cr.get("after_review_count"), int):
                    reset_idx = max(reset_idx, int(cr["after_review_count"]))
            round_has_fail = any(
                isinstance(r, dict) and int(r.get("round", 0)) == int(round_num) and r.get("result") == "fail"
                for r in reviews[reset_idx:]
            )
            if result == "fail" or round_has_fail:
                if task.get("status") in ("todo", "in_review"):
                    task["status"] = "in_progress"
            elif task.get("status") in ("todo", "in_progress"):
                task["status"] = "in_review"
            task["updated_at"] = now
            if result == "fail" and not task.get("needs_arch_challenge"):
                if rej >= 2:
                    task["needs_arch_challenge"] = True
                    append_replan_log(data, "arch-challenge-triggered", tid, f"rejection_rounds={rej}", "consecutive review rejections reached 2")
                elif int(task.get("reopen_count", 0)) >= 1:
                    task["needs_arch_challenge"] = True
                    append_replan_log(data, "arch-challenge-triggered", tid, f"reopen_count={task.get('reopen_count')}", "reopened task failed review")

            killed_workers: list[str] = []
            if bool(getattr(args, "kill_worker", False)):
                k_ok, _, k_err = _try_kill_worker(data, tid, reviewer, now)
                if k_err:
                    return err_exit(k_err)
                if k_ok:
                    killed_workers.append(reviewer)

            if seq_arg is not None:
                record_seq_snapshot(data, seq_arg)
            refresh_schedule_cost_snapshots(data, state_path=state_path, transcript_dir=tr_dir)
            md = get_progress_renderer()(data) if render_out else None
            save_schedule(state_path, data)
            sync_runtime_guards(state_path, data)
            if render_out and md is not None:
                atomic_write_text(Path(render_out), md)

            print(json.dumps({
                "task": tid, "status": task.get("status"), "reviewer": reviewer, "result": result,
                "lens": lens, "round": int(round_num), "completed": False,
                "consecutive_rejection_rounds": rej,
                "needs_arch_challenge": bool(task.get("needs_arch_challenge", False)),
                "killed_workers": killed_workers,
                "transcript_audits": audits,
                "rendered_to": Path(render_out).as_posix() if render_out else None,
            }, indent=2))
            emit_jit_hints(data, context="gate", stream=sys.stderr)
            return 0

        # Completion path (--complete)
        cur_seq = int(data.get("last_milestone_seq", 0))
        if seq_arg is not None and seq_arg < cur_seq:
            return err_exit(f"--seq {seq_arg} cannot be less than current last_milestone_seq ({cur_seq}).")
        if (reuse_err := check_author_reuse_transition(data, task, target_status="done")) is not None:
            return err_exit(reuse_err)
        if skip_fc:
            task["file_check_skipped_reason"] = skip_reason

        if probe_log:
            prec, prep, perr = build_verify_log_record(
                verify_log_raw=str(probe_log), task=task, data=data, state_path=state_path, label="adversarial-probe",
                cmd_override=f"[probe-log] {Path(str(probe_log)).name}", check_files=False, check_code=False,
                metrics_raw=None, base_ref=None, patch_file=None, commit_sha=None,
                repo_dir_arg=getattr(args, "repo_dir", None), ssh_host_arg=getattr(args, "ssh_host", None),
                adversarial=True, probe_kind=probe_kind,
            )
            if perr or prec is None or prec.get("exit_code") != 0:
                return err_exit(perr or prep or "Adversarial probe log check failed.")
            task.setdefault("verifications", []).append(prec)

        # Ground Truth B: Always-on frozen_paths + code_roots / git file scope check
        eff_repo = str(getattr(args, "repo_dir", None) or "").strip() or str(data.get("repo_dir") or "").strip()
        eff_ssh = (str(getattr(args, "ssh_host", None) or "").strip() or str(data.get("ssh_host") or "").strip()) or None
        check_files = bool(getattr(args, "check_files", False))
        check_code = bool(getattr(args, "check_code", False))
        need_disk_check = check_files or (bool(eff_repo) and not skip_fc and not str(task.get("file_check_skipped_reason") or "").strip())

        if getattr(args, "verify_log", None):
            vrec, vrep, verr = build_verify_log_record(
                verify_log_raw=str(args.verify_log), task=task, data=data, state_path=state_path, label="complete",
                cmd_override=None, check_files=need_disk_check, check_code=check_code, metrics_raw=getattr(args, "metrics", None),
                base_ref=getattr(args, "base", None), patch_file=getattr(args, "patch_file", None),
                commit_sha=getattr(args, "commit", None), repo_dir_arg=eff_repo, ssh_host_arg=eff_ssh,
                adversarial=False, probe_kind=None,
            )
            if verr or vrec is None or vrec.get("exit_code") != 0:
                return err_exit(verr or vrep or "Verification failed during gate --complete.")
            task.setdefault("verifications", []).append(vrec)
        else:
            if need_disk_check and eff_repo:
                allowed = [norm for f in (task.get("files") or []) if (norm := normalize_path(str(f)))]
                f_ok, f_rep = check_task_file_scope(
                    data, task_id=tid, allowed_scopes=allowed, repo_dir=eff_repo, state_path=state_path,
                    base_ref=getattr(args, "base", None), patch_file=getattr(args, "patch_file", None),
                    commit_sha=getattr(args, "commit", None), ssh_host=eff_ssh,
                )
                if not f_ok:
                    return err_exit(f_rep)
                latest_p = next((v for v in reversed(task.get("verifications") or []) if is_passing_verification(v)), None)
                if isinstance(latest_p, dict):
                    latest_p["file_check_passed"] = True
            if check_code and eff_repo:
                layers = list(((data.get("code_rules") or {}).get("layer_order")) or [])
                cres = run_code_check(
                    eff_repo, layer_order=layers, ssh_host=eff_ssh,
                    ignore_paths=[state_path.resolve().parent, *(data.get("denied_paths") or [])],
                    skip_git=(str(data.get("vcs") or "git").lower() != "git"),
                )
                if not cres["passed"]:
                    return err_exit(str(cres["report"]))
            if getattr(args, "metrics", None):
                try:
                    pm = parse_metrics_input(str(args.metrics))
                except ValueError as exc:
                    return err_exit(str(exc))
                mok, _, mrep = evaluate_metrics(pm, data.get("metrics") or {})
                if not mok:
                    return err_exit(mrep)
                latest_v = (task.get("verifications") or [])[-1] if task.get("verifications") else None
                if isinstance(latest_v, dict):
                    latest_v["metrics"] = pm
                    latest_v["metric_check_passed"] = True

        if bool(getattr(args, "repro_checked", False)):
            task["repro_checked"] = True

        stale_err, stale_ov = _check_stale_base(args, data, task)
        if stale_err:
            return err_exit(stale_err)

        reviews.append(rev_entry)
        task["rejection_rounds"] = 0
        done_errs = check_task_done_requirements(data, task, state_path=state_path)
        if done_errs:
            for e in done_errs:
                print(f"Error: {e}", file=sys.stderr)
            return 1

        if stale_ov:
            append_replan_log(data, "stale-base-override", tid, f"{stale_ov[0][:12]} -> {stale_ov[1][:12]}", stale_ov[2])
        if skip_fc:
            append_replan_log(data, "skip-file-check", tid, "skipped", skip_reason)

        task["status"] = "done"
        task["updated_at"] = now
        if getattr(args, "commit", None):
            task["commit"] = str(args.commit)
        if owner and (om := str((workers.get(owner) or {}).get("model") or "").strip()):
            task["completed_model"] = om

        killed_workers: list[str] = []
        if bool(getattr(args, "kill_worker", False)):
            for target_w in _collect_task_workers_to_kill(data, tid, owner, reviewer):
                k_ok, _, k_err = _try_kill_worker(data, tid, target_w, now)
                if k_err:
                    return err_exit(k_err)
                if k_ok:
                    killed_workers.append(target_w)

        if seq_arg is not None:
            record_seq_snapshot(data, seq_arg)
        refresh_schedule_cost_snapshots(data, state_path=state_path, transcript_dir=tr_dir)
        md = get_progress_renderer()(data) if render_out else None
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
        if render_out and md is not None:
            atomic_write_text(Path(render_out), md)

    print(json.dumps({
        "task": tid,
        "status": "done",
        "completed": True,
        "reviewer": reviewer,
        "lens": lens,
        "round": int(round_num),
        "commit": task.get("commit"),
        "killed_workers": killed_workers,
        "transcript_audits": audits,
        "rendered_to": Path(render_out).as_posix() if render_out else None,
    }, indent=2))
    emit_jit_hints(data, context="gate", stream=sys.stderr)
    return 0
