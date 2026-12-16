"""Artifact garbage collection, closed-wave archiving, and git worktree checks."""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import re
import shutil
import sys
from typing import Any

from .cost_telemetry import (
    _parse_epoch,
    compute_project_cost_telemetry,
    compute_weighted_critical_path,
    refresh_schedule_cost_snapshots,
)
from .storage import (
    GC_CORE_FILES, INACTIVE_TASK_STATUSES, _format_md_code, append_replan_log, atomic_write_text,
    file_lock, is_cooldown_active, is_milestone_closed, is_milestone_dropped, is_strictly_within,
    is_task_inactive, is_unsafe_root_dir, load_local_catalog_models, load_schedule, normalize_path,
    record_seq_snapshot, run_git_cmd, sanitize_filename_part, save_schedule, utc_now,
)
from .validation import (
    compute_dag_blocking,
    compute_worker_reuse_facts,
    evaluate_metrics,
    is_monitor_worker,
)

_WAVE_H2_RE = re.compile(
    r"^##\s+(?:\[([A-Za-z0-9_-]+)\]|Wave\s+([A-Za-z0-9_-]+)\b|([A-Za-z0-9_-]+)\s*:)",
    re.IGNORECASE,
)
_WAVE_HTML_OPEN_RE = re.compile(r"<!--\s*wave:\s*([A-Za-z0-9_-]+)\s*-->", re.IGNORECASE)
_WAVE_HTML_CLOSE_RE = re.compile(r"<!--\s*/wave:\s*([A-Za-z0-9_-]+)\s*-->", re.IGNORECASE)


def list_linked_worktrees(
    repo_dir: str | Path, ssh_host: str | None = None
) -> list[str]:
    """Return linked git worktrees beyond the primary checkout (read-only)."""
    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        if shutil.which("ssh") is None:
            return []
    else:
        repo_path = Path(str(repo_dir))
        if not repo_path.exists() or not repo_path.is_dir():
            return []
        if shutil.which("git") is None:
            return []
    proc = run_git_cmd(repo_dir, ["worktree", "list", "--porcelain"], ssh_host=host or None)
    if proc.returncode != 0:
        return []
    stdout_text = proc.stdout.decode("utf-8", errors="replace")
    worktrees = [
        line[len("worktree ") :].strip()
        for line in stdout_text.splitlines()
        if line.startswith("worktree ")
    ]
    return worktrees[1:]


def _extract_wave_sections_from_doc(
    doc_name: str,
    text: str,
    milestones: dict[str, Any],
    inactive_ms: set[str],
    open_ms: set[str],
    open_ms_patterns: list[re.Pattern[str]],
) -> tuple[str, list[tuple[str, str, str]]]:
    """Extract inactive-milestone tagged sections from DECISIONS.md or CONTRACTS.md.

    Returns (updated_text, extracted_chunks) where each chunk is (mid, safe_ms, chunk_text).
    """
    ms_by_lower = {mid.lower(): mid for mid in milestones}
    extracted: list[tuple[str, str, str]] = []

    lines = text.splitlines(keepends=True)
    out_lines: list[str] = []
    in_fence = False
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            out_lines.append(line)
            idx += 1
            continue
        if not in_fence:
            match = _WAVE_H2_RE.match(line)
            if match:
                raw_mid = match.group(1) or match.group(2) or match.group(3) or ""
                mid = ms_by_lower.get(raw_mid.lower())
                if (
                    mid is not None
                    and mid in inactive_ms
                    and mid not in open_ms
                    and not any(pat.search(line) for pat in open_ms_patterns)
                ):
                    sec_lines = [line]
                    sec_in_fence = False
                    idx += 1
                    while idx < total:
                        nxt = lines[idx]
                        nxt_stripped = nxt.lstrip()
                        if nxt_stripped.startswith("```") or nxt_stripped.startswith("~~~"):
                            sec_in_fence = not sec_in_fence
                            sec_lines.append(nxt)
                            idx += 1
                            continue
                        if not sec_in_fence and (nxt.startswith("## ") or nxt.startswith("# ")):
                            break
                        sec_lines.append(nxt)
                        idx += 1
                    safe_ms = sanitize_filename_part(mid)
                    extracted.append((mid, safe_ms, "".join(sec_lines).strip()))
                    placeholder = f"> Archived {mid} section to archive/{safe_ms}/{doc_name}.\n"
                    if idx < total:
                        placeholder += "\n"
                    out_lines.append(placeholder)
                    continue
        out_lines.append(line)
        idx += 1

    intermediate = "".join(out_lines)

    lines2 = intermediate.splitlines(keepends=True)
    out_lines2: list[str] = []
    in_fence = False
    idx = 0
    total2 = len(lines2)
    while idx < total2:
        line = lines2[idx]
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            out_lines2.append(line)
            idx += 1
            continue
        if not in_fence:
            open_match = _WAVE_HTML_OPEN_RE.search(line)
            if open_match:
                raw_mid = open_match.group(1)
                mid = ms_by_lower.get(raw_mid.lower())
                if mid is not None and mid in inactive_ms and mid not in open_ms:
                    block_lines = [line]
                    found_close = False
                    close_match = _WAVE_HTML_CLOSE_RE.search(line[open_match.end() :])
                    if close_match and close_match.group(1).lower() == raw_mid.lower():
                        found_close = True
                        end_idx = idx
                    else:
                        scan = idx + 1
                        while scan < total2:
                            block_lines.append(lines2[scan])
                            cm = _WAVE_HTML_CLOSE_RE.search(lines2[scan])
                            if cm and cm.group(1).lower() == raw_mid.lower():
                                found_close = True
                                end_idx = scan
                                break
                            scan += 1
                    if found_close:
                        safe_ms = sanitize_filename_part(mid)
                        extracted.append((mid, safe_ms, "".join(block_lines).strip()))
                        out_lines2.append(
                            f"> Archived {mid} section to archive/{safe_ms}/{doc_name}.\n"
                        )
                        idx = end_idx + 1
                        continue
        out_lines2.append(line)
        idx += 1

    return "".join(out_lines2), extracted


def _is_passing_verif(v: Any) -> bool:
    """Return True if a verification record passed with a non-empty SHA-256 digest."""
    return (
        isinstance(v, dict)
        and v.get("exit_code") == 0
        and isinstance(v.get("log_sha256"), str)
        and bool(v["log_sha256"].strip())
    )


def _is_valid_pass_review(r: Any, owner: str) -> bool:
    """Return True if a review record is an independent passing review."""
    return (
        isinstance(r, dict)
        and r.get("result") == "pass"
        and isinstance(r.get("reviewer"), str)
        and bool(r["reviewer"].strip())
        and r["reviewer"] != owner
    )


def _snapshot_task_author_model(task: dict[str, Any], workers: dict[str, Any]) -> str:
    """Resolve a task's author model before any history trimming or worker pruning."""
    existing = str(task.get("completed_model") or "").strip()
    if existing:
        return existing
    candidates: list[tuple[str, int, str]] = []
    seq_i = 0
    for v in task.get("verifications", []):
        if isinstance(v, dict):
            raw = str(v.get("owner_model") or "").strip()
            if raw:
                candidates.append((str(v.get("timestamp") or "").strip(), seq_i, raw))
                seq_i += 1
    for r in task.get("reviews", []):
        if isinstance(r, dict):
            raw = str(r.get("author_model") or "").strip()
            if raw:
                candidates.append((str(r.get("timestamp") or "").strip(), seq_i, raw))
                seq_i += 1
    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[-1][2]
    owner = str(task.get("owner_worker") or "").strip()
    w = workers.get(owner) if owner else None
    if isinstance(w, dict):
        return str(w.get("model") or "").strip()
    return ""


def _collect_project_latest_metric_locs(tasks: dict[str, Any]) -> dict[str, set[int]]:
    """Map task_id -> set of verification indices holding project-wide latest metrics."""
    latest_all: dict[str, tuple[str, str, int]] = {}
    latest_pass: dict[str, tuple[str, int, str, int]] = {}
    obs_seq = 0
    for tid in sorted(tasks):
        task = tasks[tid]
        if not isinstance(task, dict):
            continue
        verifs = task.get("verifications", [])
        min_v = task.get("reopened_at_verify_count")
        min_v_int = min_v if isinstance(min_v, int) and not isinstance(min_v, bool) else 0
        inactive = is_task_inactive(task)
        for idx, v in enumerate(verifs):
            if not isinstance(v, dict) or not isinstance(v.get("metrics"), dict):
                continue
            v_ts = str(v.get("timestamp") or "")
            is_pass = (not inactive) and idx >= min_v_int and _is_passing_verif(v)
            for raw_k, raw_val in v["metrics"].items():
                key = str(raw_k).strip()
                if not key or isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
                    continue
                prev_all = latest_all.get(key)
                if prev_all is None or v_ts >= prev_all[0]:
                    latest_all[key] = (v_ts, tid, idx)
                if is_pass:
                    obs_seq += 1
                    prev_pass = latest_pass.get(key)
                    if prev_pass is None or (v_ts, obs_seq) >= (prev_pass[0], prev_pass[1]):
                        latest_pass[key] = (v_ts, obs_seq, tid, idx)
    keep_by_tid: dict[str, set[int]] = {}
    for _, tid, idx in latest_all.values():
        keep_by_tid.setdefault(tid, set()).add(idx)
    for _, _, tid, idx in latest_pass.values():
        keep_by_tid.setdefault(tid, set()).add(idx)
    return keep_by_tid


def _select_kept_indices(
    task: dict[str, Any],
    protected_metric_indices: set[int],
) -> tuple[set[int], set[int]]:
    """Compute (keep_v_indices, keep_r_indices) preserving all completion proofs."""
    verifs = task.get("verifications", [])
    revs = task.get("reviews", [])
    is_done = task.get("status") == "done"
    owner = str(task.get("owner_worker") or "").strip()

    keep_v: set[int] = set(idx for idx in protected_metric_indices if 0 <= idx < len(verifs))
    if verifs:
        keep_v.add(len(verifs) - 1)
        latest_pass_idx: int | None = None
        latest_adv_idx: int | None = None
        latest_fc_idx: int | None = None
        req_metrics = [
            str(m).strip() for m in (task.get("required_metrics") or []) if str(m).strip()
        ]
        latest_req_metric_idx: dict[str, int] = {}
        for idx, v in enumerate(verifs):
            if _is_passing_verif(v):
                latest_pass_idx = idx
                if v.get("adversarial") is True:
                    latest_adv_idx = idx
                if v.get("file_check_passed") is True:
                    latest_fc_idx = idx
                m_dict = v.get("metrics")
                if req_metrics and isinstance(m_dict, dict):
                    for m_key in req_metrics:
                        raw_val = m_dict.get(m_key)
                        if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                            latest_req_metric_idx[m_key] = idx
        if latest_adv_idx is not None:
            keep_v.add(latest_adv_idx)
        if latest_fc_idx is not None:
            keep_v.add(latest_fc_idx)
        keep_v.update(latest_req_metric_idx.values())
        if (
            str(task.get("kind") or "feature").strip().lower() == "bugfix"
            and not bool(task.get("repro_checked", False))
            and latest_pass_idx is not None
        ):
            latest_repro_idx: int | None = None
            for idx in range(latest_pass_idx):
                v = verifs[idx]
                if isinstance(v, dict) and v.get("repro_fail") is True and v.get("exit_code") != 0:
                    latest_repro_idx = idx
            if latest_repro_idx is not None:
                keep_v.add(latest_repro_idx)

    keep_r: set[int] = set()
    if is_done and revs:
        keep_r.add(len(revs) - 1)
        req_lenses = [str(x).strip() for x in (task.get("review_lenses") or []) if str(x).strip()]
        latest_by_lens: dict[str, int] = {}
        latest_isolated_idx: int | None = None
        for idx, r in enumerate(revs):
            if _is_valid_pass_review(r, owner):
                if req_lenses:
                    lens_val = str(r.get("lens") or "general").strip() or "general"
                    if lens_val in req_lenses:
                        latest_by_lens[lens_val] = idx
                if r.get("reviewer_isolated") is True:
                    latest_isolated_idx = idx
        keep_r.update(latest_by_lens.values())
        if latest_isolated_idx is not None:
            keep_r.add(latest_isolated_idx)

    return keep_v, keep_r


def _compact_closed_state(
    data: dict[str, Any],
    archive_dir: Path,
    inactive_ms: set[str],
    failures: list[str],
) -> list[str]:
    """Losslessly compact closed-milestone task history, killed workers, and replan_log."""
    compacted_paths: list[str] = []
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})

    if inactive_ms:
        metric_locs = _collect_project_latest_metric_locs(tasks)

        prunable_workers = {
            wname
            for wname, w in workers.items()
            if isinstance(w, dict)
            and w.get("status") == "killed"
            and (
                w.get("milestone") in inactive_ms
                or (is_monitor_worker(wname, w) and w.get("milestone") is None)
            )
        }
        changed_prune = True
        while changed_prune:
            changed_prune = False
            remaining_parents = {
                str(w.get("parent") or "")
                for wname, w in workers.items()
                if wname not in prunable_workers and isinstance(w, dict)
            }
            keep_parents = prunable_workers & remaining_parents
            if keep_parents:
                prunable_workers -= keep_parents
                changed_prune = True

        task_resolved_models: dict[str, str] = {}
        for tid, task in tasks.items():
            if not isinstance(task, dict):
                continue
            resolved_model = _snapshot_task_author_model(task, workers)
            task_resolved_models[tid] = resolved_model
            owner = str(task.get("owner_worker") or "").strip()
            status = str(task.get("status") or "todo")
            if (
                resolved_model
                and not str(task.get("completed_model") or "").strip()
                and (status == "done" or (status != "todo" and owner in prunable_workers))
            ):
                task["completed_model"] = resolved_model
            for v in task.get("verifications", []):
                if isinstance(v, dict) and not str(v.get("owner_model") or "").strip() and resolved_model:
                    v["owner_model"] = resolved_model
            for r in task.get("reviews", []):
                if isinstance(r, dict):
                    rev_name = str(r.get("reviewer") or "").strip()
                    rev_w = workers.get(rev_name) if rev_name else None
                    if isinstance(rev_w, dict):
                        if not str(r.get("reviewer_model") or "").strip():
                            rev_model = str(rev_w.get("model") or "").strip()
                            if rev_model:
                                r["reviewer_model"] = rev_model
                        if r.get("reviewer_isolated") is None and (
                            rev_w.get("isolated_review") is True
                            or str(rev_w.get("role") or "").strip().lower() == "isolated-reviewer"
                        ):
                            r["reviewer_isolated"] = True

        sorted_inactive = sorted(inactive_ms)
        fallback_mid = sorted_inactive[-1]
        pruned_names: set[str] = set()
        for mid in sorted_inactive:
            safe_ms = sanitize_filename_part(mid)
            mid_tids = sorted(
                tid
                for tid, t in tasks.items()
                if isinstance(t, dict)
                and t.get("milestone") == mid
                and (t.get("status") == "done" or is_task_inactive(t))
            )
            mid_prunable = sorted(
                wname
                for wname in prunable_workers
                if wname in workers
                and (
                    workers[wname].get("milestone") == mid
                    or (mid == fallback_mid and workers[wname].get("milestone") is None)
                )
            )

            trim_plan: dict[str, tuple[set[int], set[int]]] = {}
            for tid in mid_tids:
                t = tasks[tid]
                keep_v, keep_r = _select_kept_indices(t, metric_locs.get(tid, set()))
                verifs = t.get("verifications", [])
                revs = t.get("reviews", [])
                if len(keep_v) < len(verifs) or len(keep_r) < len(revs):
                    trim_plan[tid] = (keep_v, keep_r)

            if not trim_plan and not mid_prunable:
                continue

            archive_path = archive_dir / safe_ms / "state-archive.json"
            if not is_strictly_within(archive_path, archive_dir):
                continue

            existing_archive: dict[str, Any] = {
                "milestone": mid,
                "archived_at": utc_now(),
                "tasks": {},
                "workers": {},
            }
            if archive_path.exists() and archive_path.is_file():
                try:
                    loaded = json.loads(archive_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        existing_archive = loaded
                        existing_archive.setdefault("tasks", {})
                        existing_archive.setdefault("workers", {})
                except (OSError, json.JSONDecodeError):
                    pass

            existing_archive["archived_at"] = utc_now()
            arch_tasks: dict[str, Any] = existing_archive["tasks"]
            arch_workers: dict[str, Any] = existing_archive["workers"]
            for tid in mid_tids:
                if tid not in arch_tasks:
                    arch_tasks[tid] = copy.deepcopy(tasks[tid])
                elif tid in trim_plan:
                    prev_rec = arch_tasks[tid]
                    if isinstance(prev_rec, dict):
                        prev_v = list(prev_rec.get("verifications", []))
                        seen_v = {json.dumps(x, sort_keys=True) for x in prev_v if isinstance(x, dict)}
                        for v in tasks[tid].get("verifications", []):
                            if isinstance(v, dict) and json.dumps(v, sort_keys=True) not in seen_v:
                                prev_v.append(copy.deepcopy(v))
                        prev_r = list(prev_rec.get("reviews", []))
                        seen_r = {json.dumps(x, sort_keys=True) for x in prev_r if isinstance(x, dict)}
                        for r in tasks[tid].get("reviews", []):
                            if isinstance(r, dict) and json.dumps(r, sort_keys=True) not in seen_r:
                                prev_r.append(copy.deepcopy(r))
                        prev_rec["verifications"] = prev_v
                        prev_rec["reviews"] = prev_r
                        if isinstance(tasks[tid].get("cost"), dict):
                            prev_rec["cost"] = copy.deepcopy(tasks[tid]["cost"])
            for wname in mid_prunable:
                arch_workers[wname] = copy.deepcopy(workers[wname])

            try:
                atomic_write_text(
                    archive_path,
                    json.dumps(existing_archive, indent=2, sort_keys=False) + "\n",
                )
            except OSError as exc:
                failures.append(f"Failed to write state archive '{archive_path.as_posix()}': {exc}")
                continue
            compacted_paths.append(archive_path.as_posix())

            for tid, (keep_v, keep_r) in trim_plan.items():
                t = tasks[tid]
                verifs = t.get("verifications", [])
                revs = t.get("reviews", [])
                resolved_model = task_resolved_models.get(tid) or "unknown"

                total_fail_reviews = sum(
                    1 for r in revs if isinstance(r, dict) and r.get("result") == "fail"
                )
                t["rejection_rounds"] = max(int(t.get("rejection_rounds", 0)), total_fail_reviews)

                arch_stats = t.get("archived_stats")
                if not isinstance(arch_stats, dict):
                    arch_stats = {"by_owner_model": {}, "by_reviewer_model": {}}
                by_owner: dict[str, Any] = arch_stats.setdefault("by_owner_model", {})
                by_reviewer: dict[str, Any] = arch_stats.setdefault("by_reviewer_model", {})

                for idx, v in enumerate(verifs):
                    if idx in keep_v or not isinstance(v, dict):
                        continue
                    v_model = str(v.get("owner_model") or "").strip() or resolved_model
                    bucket = by_owner.setdefault(
                        v_model,
                        {"verify_runs": 0, "verify_failures": 0, "scope_violations": 0},
                    )
                    bucket["verify_runs"] = int(bucket.get("verify_runs", 0)) + 1
                    if v.get("exit_code") != 0:
                        bucket["verify_failures"] = int(bucket.get("verify_failures", 0)) + 1
                    if v.get("file_check_passed") is False:
                        bucket["scope_violations"] = int(bucket.get("scope_violations", 0)) + 1

                for idx, r in enumerate(revs):
                    if idx in keep_r or not isinstance(r, dict):
                        continue
                    r_model = str(r.get("reviewer_model") or "").strip()
                    if not r_model:
                        rev_name = str(r.get("reviewer") or "").strip()
                        rev_w = workers.get(rev_name) if rev_name else None
                        if isinstance(rev_w, dict):
                            r_model = str(rev_w.get("model") or "").strip()
                    if not r_model:
                        continue
                    r_bucket = by_reviewer.setdefault(
                        r_model,
                        {"reviews_total": 0, "reviews_rejected": 0},
                    )
                    r_bucket["reviews_total"] = int(r_bucket.get("reviews_total", 0)) + 1
                    if r.get("result") == "fail":
                        r_bucket["reviews_rejected"] = int(r_bucket.get("reviews_rejected", 0)) + 1

                reopen_cnt = int(t.get("reopen_count", 0))
                if reopen_cnt > 0 or t.get("reopened_at"):
                    escaped_models: set[str] = {
                        str(m).strip()
                        for m in (arch_stats.get("escaped_reviewer_models") or [])
                        if str(m).strip()
                    }
                    reopened_rev_cnt = t.get("reopened_at_review_count")
                    reopened_ep = _parse_epoch(t.get("reopened_at"))
                    if isinstance(reopened_rev_cnt, int) and not isinstance(reopened_rev_cnt, bool):
                        for idx, r in enumerate(revs):
                            if idx < reopened_rev_cnt and isinstance(r, dict) and r.get("result") == "pass":
                                r_mod = str(r.get("reviewer_model") or "").strip()
                                if not r_mod:
                                    rev_name = str(r.get("reviewer") or "").strip()
                                    rev_w = workers.get(rev_name) if rev_name else None
                                    if isinstance(rev_w, dict):
                                        r_mod = str(rev_w.get("model") or "").strip()
                                if r_mod:
                                    escaped_models.add(r_mod)
                    elif reopened_ep is not None:
                        for r in revs:
                            if not isinstance(r, dict) or r.get("result") != "pass":
                                continue
                            r_ep = _parse_epoch(r.get("timestamp"))
                            if r_ep is not None and r_ep < reopened_ep:
                                r_mod = str(r.get("reviewer_model") or "").strip()
                                if not r_mod:
                                    rev_name = str(r.get("reviewer") or "").strip()
                                    rev_w = workers.get(rev_name) if rev_name else None
                                    if isinstance(rev_w, dict):
                                        r_mod = str(rev_w.get("model") or "").strip()
                                if r_mod:
                                    escaped_models.add(r_mod)
                    if escaped_models:
                        arch_stats["escaped_reviewer_models"] = sorted(escaped_models)

                all_reviewers = {
                    str(x).strip()
                    for x in (t.get("archived_reviewers") or [])
                    if str(x).strip()
                }
                for r in revs:
                    if isinstance(r, dict):
                        rev_name = str(r.get("reviewer") or "").strip()
                        if rev_name:
                            all_reviewers.add(rev_name)
                if all_reviewers:
                    t["archived_reviewers"] = sorted(all_reviewers)

                t["archived_stats"] = arch_stats
                t["verifications"] = [v for idx, v in enumerate(verifs) if idx in keep_v]
                t["reviews"] = [r for idx, r in enumerate(revs) if idx in keep_r]
                if t.get("status") == "done":
                    t.pop("reopened_at_verify_count", None)
                    t.pop("reopened_at_review_count", None)
                    kept_rev_len = len(t["reviews"])
                    for v in t["verifications"]:
                        if isinstance(v, dict) and isinstance(v.get("after_review_count"), int):
                            if v["after_review_count"] > kept_rev_len:
                                v["after_review_count"] = kept_rev_len

            for wname in mid_prunable:
                workers.pop(wname, None)
                pruned_names.add(wname)

        if pruned_names:
            data["archived_workers"] = sorted(set(data.get("archived_workers") or []) | pruned_names)

    replan_log = data.get("replan_log")
    if isinstance(replan_log, list) and len(replan_log) > 20:
        replan_archive = archive_dir / "replan_log.jsonl"
        if is_strictly_within(replan_archive, archive_dir):
            older = replan_log[:-20]
            new_lines = "\n".join(json.dumps(entry, separators=(",", ":")) for entry in older) + "\n"
            try:
                existing_text = (
                    replan_archive.read_text(encoding="utf-8")
                    if replan_archive.exists() and replan_archive.is_file()
                    else ""
                )
                if existing_text and not existing_text.endswith("\n"):
                    existing_text += "\n"
                atomic_write_text(replan_archive, existing_text + new_lines)
                data["replan_log"] = replan_log[-20:]
                compacted_paths.append(replan_archive.as_posix())
            except OSError as exc:
                failures.append(
                    f"Failed to flush replan_log to '{replan_archive.as_posix()}': {exc}"
                )

    return compacted_paths


def _plan_and_apply_gc(
    data: dict[str, Any],
    artifact_dir: Path,
    state_path: Path,
    args: argparse.Namespace,
) -> tuple[list[str], list[str], list[str], list[str], list[str], list[str]]:
    """Collect removable/archivable paths and optionally apply changes."""
    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})

    patches_dir = artifact_dir / "patches"
    briefs_dir = artifact_dir / "briefs"
    reviews_dir = artifact_dir / "reviews"
    logs_dir = artifact_dir / "logs"
    tmp_dir = artifact_dir / "tmp"
    snapshots_dir = artifact_dir / "snapshots"
    archive_dir = artifact_dir / "archive"

    inactive_ms = {
        mid for mid, m in milestones.items() if is_milestone_closed(m) or is_milestone_dropped(m)
    }
    open_ms = {
        mid
        for mid, m in milestones.items()
        if not is_milestone_closed(m) and not is_milestone_dropped(m)
    }

    protected_abs: set[str] = set()
    protected_rel: set[str] = set()
    closed_recorded_reviews: dict[str, str] = {}

    def _register_protected(raw_ref: Any) -> None:
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            return
        ref_str = raw_ref.strip()
        norm_ref = normalize_path(ref_str)
        if norm_ref:
            protected_rel.add(norm_ref)
        for cand in (Path(ref_str), artifact_dir / ref_str):
            try:
                protected_abs.add(cand.resolve().as_posix())
            except OSError:
                pass

    def _register_closed_review(raw_ref: Any, safe_ms: str) -> None:
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            return
        ref_str = raw_ref.strip()
        norm_ref = normalize_path(ref_str)
        if norm_ref:
            closed_recorded_reviews[norm_ref] = safe_ms
        for cand in (Path(ref_str), artifact_dir / ref_str):
            try:
                resolved = cand.resolve().as_posix()
                closed_recorded_reviews[resolved] = safe_ms
                try:
                    rel = normalize_path(
                        cand.resolve().relative_to(artifact_dir.resolve()).as_posix()
                    )
                    if rel:
                        closed_recorded_reviews[rel] = safe_ms
                except (ValueError, OSError):
                    pass
            except OSError:
                pass

    for task in tasks.values():
        if not isinstance(task, dict):
            continue
        ms_id = str(task.get("milestone") or "")
        if ms_id in inactive_ms:
            safe_ms = sanitize_filename_part(ms_id)
            for rev in task.get("reviews", []):
                if isinstance(rev, dict):
                    _register_closed_review(rev.get("review_file"), safe_ms)
            for ch_key in ("challenge_reviews", "arch_challenges"):
                for ch in task.get(ch_key, []):
                    if isinstance(ch, dict):
                        _register_closed_review(ch.get("review_file"), safe_ms)
        elif not is_task_inactive(task):
            for rev in task.get("reviews", []):
                if isinstance(rev, dict):
                    _register_protected(rev.get("review_file"))
            for ch_key in ("challenge_reviews", "arch_challenges"):
                for ch in task.get(ch_key, []):
                    if isinstance(ch, dict):
                        _register_protected(ch.get("review_file"))
            if task.get("status") != "done":
                for v in task.get("verifications", []):
                    if isinstance(v, dict):
                        _register_protected(v.get("log_path"))

    def match_closed_recorded_review(path: Path) -> str | None:
        try:
            resolved = path.resolve().as_posix()
        except OSError:
            resolved = ""
        if resolved and resolved in closed_recorded_reviews:
            return closed_recorded_reviews[resolved]
        try:
            rel = normalize_path(path.resolve().relative_to(artifact_dir.resolve()).as_posix())
            if rel and rel in closed_recorded_reviews:
                return closed_recorded_reviews[rel]
        except (ValueError, OSError):
            pass
        return None

    def is_actively_referenced(path: Path) -> bool:
        try:
            resolved = path.resolve().as_posix()
        except OSError:
            resolved = ""
        if resolved and resolved in protected_abs:
            return True
        try:
            rel = normalize_path(path.resolve().relative_to(artifact_dir.resolve()).as_posix())
            if rel and rel in protected_rel:
                return True
        except (ValueError, OSError):
            pass
        return False

    def is_tree_actively_referenced(path: Path) -> bool:
        if is_actively_referenced(path):
            return True
        if path.is_dir() and not path.is_symlink():
            for sub in path.rglob("*"):
                if sub.is_file() and is_actively_referenced(sub):
                    return True
        return False

    all_safe_tids = sorted(
        ((sanitize_filename_part(tid), tid) for tid in tasks),
        key=lambda p: (-len(p[0]), p[0], p[1]),
    )
    all_safe_workers = {sanitize_filename_part(wname) for wname in workers}
    all_safe_milestones = sorted(
        ((sanitize_filename_part(mid), mid) for mid in milestones),
        key=lambda p: (-len(p[0]), p[0], p[1]),
    )

    def match_owner_tid(fname: str) -> str | None:
        for safe_tid, tid in all_safe_tids:
            if fname.startswith(f"{safe_tid}-"):
                return tid
        return None

    def match_log_owner_tid(name: str) -> str | None:
        for safe_tid, tid in all_safe_tids:
            if (
                name == safe_tid
                or name.startswith(f"{safe_tid}-")
                or name.startswith(f"{safe_tid}_")
                or name.startswith(f"{safe_tid}.")
            ):
                return tid
        return None

    def match_milestone_prefix(name: str) -> tuple[str, str] | None:
        lower = name.lower()
        for safe_ms, mid in all_safe_milestones:
            s_low = safe_ms.lower()
            if (
                lower == s_low
                or lower.startswith(f"{s_low}-")
                or lower.startswith(f"{s_low}_")
                or lower.startswith(f"{s_low}.")
            ):
                return safe_ms, mid
        return None

    gc_task_statuses = {"done"} | INACTIVE_TASK_STATUSES
    removed_files: list[Path] = []
    removed_dirs: list[Path] = []
    seen_removed: set[str] = set()
    archive_moves: list[tuple[Path, Path, str]] = []
    seen_archived_src: set[str] = set()
    doc_updates: list[tuple[Path, str, list[tuple[str, str, str]]]] = []

    def queue_file(path: Path, expected_parent: Path) -> None:
        if path.exists() and (path.is_file() or path.is_symlink()):
            if not is_strictly_within(path, expected_parent):
                return
            key = path.resolve().as_posix()
            if key not in seen_removed:
                seen_removed.add(key)
                removed_files.append(path)

    for tid in sorted(tasks):
        if tasks[tid].get("status") not in gc_task_statuses:
            continue
        safe_tid = sanitize_filename_part(tid)
        if patches_dir.is_dir():
            queue_file(patches_dir / f"{safe_tid}.patch", patches_dir)
        if briefs_dir.is_dir():
            queue_file(briefs_dir / f"{safe_tid}.md", briefs_dir)

    if reviews_dir.is_dir():
        for rev_file in sorted(reviews_dir.glob("*.md"), key=lambda p: p.name):
            if not (rev_file.is_file() or rev_file.is_symlink()):
                continue
            if not is_strictly_within(rev_file, reviews_dir):
                continue
            if is_actively_referenced(rev_file):
                continue
            closed_ms_safe = match_closed_recorded_review(rev_file)
            if closed_ms_safe is not None:
                if args.archive_closed_milestones and not rev_file.is_symlink():
                    dest_rev = archive_dir / closed_ms_safe / "reviews" / rev_file.name
                    if is_strictly_within(dest_rev, archive_dir):
                        src_key = rev_file.resolve().as_posix()
                        if src_key not in seen_archived_src:
                            seen_archived_src.add(src_key)
                            archive_moves.append((rev_file, dest_rev, "review"))
                continue
            owner_tid = match_owner_tid(rev_file.name)
            if owner_tid is None or tasks[owner_tid].get("status") not in gc_task_statuses:
                continue
            queue_file(rev_file, reviews_dir)

    for wname in sorted(workers):
        if workers[wname].get("status") != "killed":
            continue
        safe_worker = sanitize_filename_part(wname)
        if briefs_dir.is_dir():
            queue_file(briefs_dir / f"{safe_worker}.md", briefs_dir)
        if tmp_dir.is_dir():
            worker_tmp = tmp_dir / safe_worker
            if (
                worker_tmp.exists()
                and worker_tmp.is_dir()
                and not worker_tmp.is_symlink()
                and is_strictly_within(worker_tmp, tmp_dir)
            ):
                key = worker_tmp.resolve().as_posix()
                if key not in seen_removed:
                    seen_removed.add(key)
                    removed_dirs.append(worker_tmp)

    if args.archive_closed_milestones:
        ordered_ms = sorted(inactive_ms, key=lambda m: (-len(m), m))
        ms_patterns = [
            (
                mid,
                sanitize_filename_part(mid),
                re.compile(
                    rf"(?:^|[^A-Za-z0-9]){re.escape(mid)}(?:[^A-Za-z0-9]|$)",
                    re.IGNORECASE,
                ),
            )
            for mid in ordered_ms
        ]
        open_ms_patterns = [
            re.compile(
                rf"(?:^|[^A-Za-z0-9]){re.escape(mid)}(?:[^A-Za-z0-9]|$)",
                re.IGNORECASE,
            )
            for mid in sorted(open_ms, key=lambda m: (-len(m), m))
        ]

        if inactive_ms:
            all_safe_tid_set = {s for s, _ in all_safe_tids}
            for sub_dir, sub_name in ((reviews_dir, "reviews"), (briefs_dir, "briefs")):
                if not sub_dir.is_dir():
                    continue
                for md_file in sorted(sub_dir.glob("*.md"), key=lambda p: p.name):
                    if not (md_file.is_file() and not md_file.is_symlink()):
                        continue
                    if not is_strictly_within(md_file, sub_dir):
                        continue
                    src_key = md_file.resolve().as_posix()
                    if src_key in seen_removed or src_key in seen_archived_src:
                        continue
                    if is_actively_referenced(md_file) or match_owner_tid(md_file.name) is not None:
                        continue
                    if md_file.stem in all_safe_tid_set or md_file.stem in all_safe_workers:
                        continue
                    if any(open_pat.search(md_file.name) for open_pat in open_ms_patterns):
                        continue
                    matched_ms = match_milestone_prefix(md_file.name)
                    if matched_ms is None:
                        continue
                    safe_ms, mid = matched_ms
                    if mid not in inactive_ms:
                        continue
                    dest_file = archive_dir / safe_ms / sub_name / md_file.name
                    if not is_strictly_within(dest_file, archive_dir):
                        continue
                    seen_archived_src.add(src_key)
                    archive_moves.append((md_file, dest_file, sub_name[:-1]))

        if logs_dir.is_dir():
            for log_entry in sorted(logs_dir.iterdir(), key=lambda p: p.name):
                if log_entry.is_symlink() or not (log_entry.is_file() or log_entry.is_dir()):
                    continue
                if not is_strictly_within(log_entry, logs_dir) or is_tree_actively_referenced(log_entry):
                    continue
                target_safe_ms: str | None = None
                owner_tid = match_log_owner_tid(log_entry.name)
                if owner_tid is not None:
                    ms_id = str(tasks[owner_tid].get("milestone", ""))
                    if ms_id in inactive_ms:
                        target_safe_ms = sanitize_filename_part(ms_id)
                elif inactive_ms:
                    pref_match = match_milestone_prefix(log_entry.name)
                    if pref_match is not None:
                        pref_safe_ms, pref_mid = pref_match
                        if pref_mid in inactive_ms and not any(
                            open_pat.search(log_entry.name) for open_pat in open_ms_patterns
                        ):
                            target_safe_ms = pref_safe_ms
                    elif not any(open_pat.search(log_entry.name) for open_pat in open_ms_patterns):
                        for _, safe_ms, pattern in ms_patterns:
                            if pattern.search(log_entry.name):
                                target_safe_ms = safe_ms
                                break
                if target_safe_ms is None:
                    continue
                dest_entry = archive_dir / target_safe_ms / "logs" / log_entry.name
                if not is_strictly_within(dest_entry, archive_dir):
                    continue
                src_key = log_entry.resolve().as_posix()
                if src_key not in seen_archived_src:
                    seen_archived_src.add(src_key)
                    archive_moves.append((log_entry, dest_entry, "log"))

        if inactive_ms:
            resolved_state = state_path.resolve() if state_path.exists() else None
            for entry in sorted(artifact_dir.iterdir(), key=lambda p: p.name):
                if not (entry.is_file() and not entry.is_symlink()):
                    continue
                lower_name = entry.name.lower()
                if lower_name in GC_CORE_FILES or lower_name.endswith(".lock"):
                    continue
                if resolved_state is not None and entry.resolve() == resolved_state:
                    continue
                if not is_strictly_within(entry, artifact_dir):
                    continue
                if any(open_pat.search(entry.name) for open_pat in open_ms_patterns):
                    continue
                for _, safe_ms, pattern in ms_patterns:
                    if pattern.search(entry.name):
                        dest_file = archive_dir / safe_ms / entry.name
                        if not is_strictly_within(dest_file, archive_dir):
                            break
                        src_key = entry.resolve().as_posix()
                        if src_key not in seen_archived_src:
                            seen_archived_src.add(src_key)
                            archive_moves.append((entry, dest_file, "report"))
                        break

        if snapshots_dir.is_dir() and inactive_ms:
            inactive_pre_snap_map = {
                f"{sanitize_filename_part(tid)}-pre.json": sanitize_filename_part(
                    str(t.get("milestone") or "")
                )
                for tid, t in tasks.items()
                if isinstance(t, dict) and t.get("milestone") in inactive_ms
            }
            for child in sorted(snapshots_dir.iterdir(), key=lambda p: p.name):
                if child.is_symlink() or not is_strictly_within(child, snapshots_dir):
                    continue
                target_safe_ms: str | None = None
                if child.is_dir():
                    for safe_ms, mid in all_safe_milestones:
                        if child.name == safe_ms or child.name.startswith(f"{safe_ms}-"):
                            if mid in inactive_ms:
                                target_safe_ms = safe_ms
                            break
                elif child.is_file() and child.name in inactive_pre_snap_map:
                    target_safe_ms = inactive_pre_snap_map[child.name]
                if target_safe_ms is None:
                    continue
                dest_snap = archive_dir / target_safe_ms / "snapshots" / child.name
                if not is_strictly_within(dest_snap, archive_dir):
                    continue
                src_key = child.resolve().as_posix()
                if src_key not in seen_archived_src:
                    seen_archived_src.add(src_key)
                    archive_moves.append((child, dest_snap, "snapshot"))

        if inactive_ms:
            for doc_name in ("DECISIONS.md", "CONTRACTS.md"):
                doc_path = artifact_dir / doc_name
                if not (doc_path.exists() and doc_path.is_file() and not doc_path.is_symlink()):
                    continue
                if not is_strictly_within(doc_path, artifact_dir):
                    continue
                try:
                    original_text = doc_path.read_text(encoding="utf-8")
                except OSError:
                    continue
                updated_text, chunks = _extract_wave_sections_from_doc(
                    doc_name, original_text, milestones, inactive_ms, open_ms, open_ms_patterns
                )
                if chunks and updated_text != original_text:
                    doc_updates.append((doc_path, updated_text, chunks))

    warnings: list[str] = []
    failures: list[str] = []

    if args.seq is None:
        has_progress = any(
            is_milestone_closed(m)
            or bool(m.get("active"))
            or str(m.get("status", "")).lower() == "active"
            for m in milestones.values()
        ) or any(t.get("status") == "done" for t in tasks.values())
        if int(data.get("last_milestone_seq", 0)) == 0 and has_progress:
            warnings.append(
                "last_milestone_seq is still 0 while milestones or done tasks exist; "
                "pass --seq <N> on close-milestone, complete-task, or gc to keep completion history current."
            )

    docs_compacted: list[str] = []
    state_compacted_out: list[str] = []
    if args.dry_run:
        removed_out = [p.as_posix() for p in removed_files] + [p.as_posix() for p in removed_dirs]
        archived_out = [dst.as_posix() for _, dst, _ in archive_moves]
        for doc_path, _, chunks in doc_updates:
            docs_compacted.append(doc_path.as_posix())
            seen_doc_dests: set[str] = set()
            for _, safe_ms, _ in chunks:
                dest_posix = (archive_dir / safe_ms / doc_path.name).as_posix()
                if dest_posix not in seen_doc_dests:
                    seen_doc_dests.add(dest_posix)
                    archived_out.append(dest_posix)
    else:
        removed_out = []
        archived_out = []
        archived_log_count = 0
        archived_report_count = 0
        archived_snapshot_count = 0
        archived_extra_count = 0
        moved_reviews: dict[str, tuple[str, str]] = {}
        art_resolved = artifact_dir.resolve()
        for fpath in removed_files:
            try:
                fpath.unlink()
                removed_out.append(fpath.as_posix())
            except OSError as exc:
                failures.append(f"Failed to remove file '{fpath.as_posix()}': {exc}")
        for dpath in removed_dirs:
            try:
                shutil.rmtree(dpath)
                removed_out.append(dpath.as_posix())
            except OSError as exc:
                failures.append(f"Failed to remove directory '{dpath.as_posix()}': {exc}")
        for src, dst, kind in archive_moves:
            try:
                src_abs = src.resolve().as_posix()
                try:
                    src_rel = normalize_path(src.resolve().relative_to(art_resolved).as_posix())
                except (ValueError, OSError):
                    src_rel = ""
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists() and dst.is_dir():
                    shutil.rmtree(dst)
                shutil.move(str(src), str(dst))
                archived_out.append(dst.as_posix())
                if kind == "review":
                    dst_abs = dst.resolve().as_posix()
                    try:
                        dst_rel = normalize_path(dst.resolve().relative_to(art_resolved).as_posix())
                    except (ValueError, OSError):
                        dst_rel = dst_abs
                    moved_reviews[src_abs] = (dst_abs, dst_rel)
                    if src_rel:
                        moved_reviews[src_rel] = (dst_abs, dst_rel)
                if kind == "log":
                    archived_log_count += 1
                elif kind == "report":
                    archived_report_count += 1
                elif kind == "snapshot":
                    archived_snapshot_count += 1
                else:
                    archived_extra_count += 1
            except OSError as exc:
                failures.append(
                    f"Failed to archive '{src.as_posix()}' to '{dst.as_posix()}': {exc}"
                )
        for doc_path, updated_text, chunks in doc_updates:
            try:
                chunks_by_dest: dict[Path, list[str]] = {}
                for _, safe_ms, chunk_text in chunks:
                    dest_doc = archive_dir / safe_ms / doc_path.name
                    if is_strictly_within(dest_doc, archive_dir):
                        chunks_by_dest.setdefault(dest_doc, []).append(chunk_text)
                for dest_doc, dest_chunks in chunks_by_dest.items():
                    dest_doc.parent.mkdir(parents=True, exist_ok=True)
                    existing = (
                        dest_doc.read_text(encoding="utf-8").rstrip()
                        if dest_doc.exists() and dest_doc.is_file()
                        else ""
                    )
                    appended_body = "\n\n".join(c.strip() for c in dest_chunks if c.strip())
                    combined = (
                        f"{existing}\n\n{appended_body}\n" if existing else f"{appended_body}\n"
                    )
                    atomic_write_text(dest_doc, combined)
                    archived_out.append(dest_doc.as_posix())
                atomic_write_text(doc_path, updated_text)
                docs_compacted.append(doc_path.as_posix())
            except OSError as exc:
                failures.append(f"Failed to compact '{doc_path.as_posix()}': {exc}")

        state_changed = False
        if moved_reviews:
            for task in tasks.values():
                if not isinstance(task, dict) or task.get("milestone") not in inactive_ms:
                    continue
                for rec_list_key in ("reviews", "challenge_reviews", "arch_challenges"):
                    for rec in task.get(rec_list_key, []):
                        if not isinstance(rec, dict):
                            continue
                        raw_ref = rec.get("review_file")
                        if not isinstance(raw_ref, str) or not raw_ref.strip():
                            continue
                        ref_str = raw_ref.strip()
                        hit = moved_reviews.get(normalize_path(ref_str))
                        if hit is None:
                            for cand in (Path(ref_str), artifact_dir / ref_str):
                                try:
                                    hit = moved_reviews.get(cand.resolve().as_posix())
                                except OSError:
                                    hit = None
                                if hit is not None:
                                    break
                        if hit is not None:
                            dst_abs, dst_rel = hit
                            rec["review_file"] = dst_abs if Path(ref_str).is_absolute() else dst_rel
                            state_changed = True

        if args.archive_closed_milestones:
            def _cost_fp() -> str:
                return json.dumps(
                    {
                        "tasks": {
                            tid: t.get("cost")
                            for tid, t in tasks.items()
                            if isinstance(t, dict) and "cost" in t
                        },
                        "milestones": {
                            mid: m.get("orchestration_overhead")
                            for mid, m in milestones.items()
                            if isinstance(m, dict) and "orchestration_overhead" in m
                        },
                        "project_overhead": data.get("project_overhead"),
                        "worker_cids": {
                            w: rec.get("conversation_id")
                            for w, rec in data.get("workers", {}).items()
                            if isinstance(rec, dict)
                        },
                    },
                    sort_keys=True,
                )

            before_cost_json = _cost_fp()
            refresh_schedule_cost_snapshots(
                data,
                state_path=state_path,
                artifact_dir=artifact_dir,
            )
            if _cost_fp() != before_cost_json:
                state_changed = True
            state_compacted_out = _compact_closed_state(data, archive_dir, inactive_ms, failures)
            if state_compacted_out:
                state_changed = True

        if args.seq is not None:
            record_seq_snapshot(data, args.seq)
            state_changed = True
        if removed_out or archived_out or docs_compacted or state_compacted_out:
            arch_parts = [f"{archived_log_count} log(s)"]
            if archived_report_count:
                arch_parts.append(f"{archived_report_count} report(s)")
            if archived_snapshot_count:
                arch_parts.append(f"{archived_snapshot_count} snapshot(s)")
            if archived_extra_count:
                arch_parts.append(f"{archived_extra_count} artifact(s)")
            if docs_compacted:
                arch_parts.append(f"{len(docs_compacted)} doc(s) compacted")
            if state_compacted_out:
                arch_parts.append(f"{len(state_compacted_out)} state archive(s)")
            append_replan_log(
                data,
                action="gc",
                target=artifact_dir.as_posix(),
                detail=f"removed {len(removed_out)} item(s), archived {', '.join(arch_parts)}",
                reason="artifact garbage collection",
            )
            state_changed = True
        if state_changed:
            save_schedule(state_path, data)

    return removed_out, archived_out, docs_compacted, state_compacted_out, warnings, failures


def cmd_gc(args: argparse.Namespace, state_path: Path) -> int:
    raw_dir = str(args.artifact_dir).strip()
    if not raw_dir:
        print("Error: --artifact-dir must be non-empty.", file=sys.stderr)
        return 1
    if args.seq is not None and args.seq < 0:
        print("Error: --seq must be non-negative.", file=sys.stderr)
        return 1

    artifact_dir = Path(raw_dir)
    if not artifact_dir.exists() or not artifact_dir.is_dir():
        print(
            f"Error: Artifact directory does not exist or is not a directory: {artifact_dir}",
            file=sys.stderr,
        )
        return 1
    if is_unsafe_root_dir(artifact_dir):
        print(
            f"Error: Refusing to run gc on filesystem or drive root: {artifact_dir.resolve()}",
            file=sys.stderr,
        )
        return 1

    with file_lock(state_path):
        data = load_schedule(state_path)
        current_seq = int(data.get("last_milestone_seq", 0))
        if not args.dry_run and args.seq is not None and args.seq < current_seq:
            print(
                f"Error: --seq {args.seq} cannot be less than current last_milestone_seq ({current_seq}).",
                file=sys.stderr,
            )
            return 1
        default_ssh_host = str(data.get("ssh_host") or "").strip() or None
        default_repo_dir = str(data.get("repo_dir") or "").strip() or None
        vcs_mode = str(data.get("vcs") or "git").strip().lower()
        (
            removed_out,
            archived_out,
            docs_compacted,
            state_compacted_out,
            warnings,
            failures,
        ) = _plan_and_apply_gc(data, artifact_dir, state_path, args)

    raw_ssh_arg = getattr(args, "ssh_host", None)
    eff_ssh_host = (
        str(raw_ssh_arg).strip()
        if raw_ssh_arg and str(raw_ssh_arg).strip()
        else default_ssh_host
    )
    eff_repo_dir = (
        str(args.repo_dir).strip()
        if args.repo_dir and str(args.repo_dir).strip()
        else default_repo_dir
    )

    linked_worktrees: list[str] = []
    if eff_repo_dir and vcs_mode == "git":
        if not args.dry_run:
            if eff_ssh_host:
                if shutil.which("ssh") is not None:
                    run_git_cmd(eff_repo_dir, ["worktree", "prune"], ssh_host=eff_ssh_host)
            else:
                repo_path = Path(eff_repo_dir)
                if repo_path.exists() and repo_path.is_dir() and shutil.which("git") is not None:
                    run_git_cmd(repo_path, ["worktree", "prune"])
        linked_worktrees = list_linked_worktrees(eff_repo_dir, ssh_host=eff_ssh_host)
        if linked_worktrees:
            repo_display = (
                eff_repo_dir.replace("\\", "/")
                if eff_ssh_host
                else Path(eff_repo_dir).as_posix()
            )
            warnings.append(
                f"Found {len(linked_worktrees)} leftover linked git worktree(s) in "
                f"{repo_display}: {', '.join(linked_worktrees)}."
            )

    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    for failure in failures:
        print(f"Error: {failure}", file=sys.stderr)

    payload = {
        "dry_run": bool(args.dry_run),
        "removed": removed_out,
        "archived": archived_out,
        "docs_compacted": docs_compacted,
        "state_compacted": state_compacted_out,
        "warnings": warnings,
        "linked_worktrees": linked_worktrees,
        "errors": failures,
    }
    print(json.dumps(payload, indent=2))
    return 1 if failures else 0


def _read_git_head(repo_dir: str | Path, ssh_host: str | None = None) -> str | None:
    """Read current Git HEAD commit SHA locally or over SSH, or return None."""
    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        if shutil.which("ssh") is None:
            return None
    else:
        repo_path = Path(str(repo_dir))
        if not repo_path.exists() or not repo_path.is_dir() or shutil.which("git") is None:
            return None
    proc = run_git_cmd(repo_dir, ["rev-parse", "HEAD"], ssh_host=host or None)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").strip() or None


def _collect_handoff_latest_metrics(
    data: dict[str, Any],
    state_path: Path,
    artifact_dir: str | Path | None = None,
) -> dict[str, float]:
    """Collect latest numeric metric values across archived and active task verifications."""
    latest: dict[str, tuple[str, float]] = {}

    def _scan_tasks(tasks_obj: Any) -> None:
        if not isinstance(tasks_obj, dict):
            return
        for tid in sorted(tasks_obj):
            task = tasks_obj[tid]
            if not isinstance(task, dict):
                continue
            verifs = task.get("verifications")
            if not isinstance(verifs, list):
                continue
            for v in verifs:
                if not isinstance(v, dict) or not isinstance(v.get("metrics"), dict):
                    continue
                v_ts = str(v.get("timestamp") or "")
                for raw_k, raw_val in v["metrics"].items():
                    key = str(raw_k).strip()
                    if key and isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                        prev = latest.get(key)
                        if prev is None or v_ts >= prev[0]:
                            latest[key] = (v_ts, float(raw_val))

    raw_roots: list[Path] = []
    if artifact_dir is not None and str(artifact_dir).strip():
        raw_roots.append(Path(str(artifact_dir).strip()) / "archive")
    raw_roots.append(state_path.parent / "archive")
    seen_roots: set[str] = set()
    for archive_root in raw_roots:
        try:
            rkey = archive_root.resolve().as_posix()
        except OSError:
            rkey = archive_root.as_posix()
        if rkey in seen_roots:
            continue
        seen_roots.add(rkey)
        if not archive_root.is_dir() or archive_root.is_symlink():
            continue
        try:
            subdirs = sorted(archive_root.iterdir(), key=lambda p: p.name)
        except OSError:
            subdirs = []
        for sub in subdirs:
            if not sub.is_dir() or sub.is_symlink():
                continue
            for fname in ("state-archive.json", "schedule_slice.json"):
                arch_file = sub / fname
                if not arch_file.is_file() or arch_file.is_symlink():
                    continue
                try:
                    arch_payload = json.loads(arch_file.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(arch_payload, dict):
                    _scan_tasks(arch_payload.get("tasks"))

    _scan_tasks(data.get("tasks"))
    return {k: v[1] for k, v in latest.items()}


def render_handoff_markdown(
    data: dict[str, Any],
    state_path: Path,
    *,
    repo_dir: str | None = None,
    ssh_host: str | None = None,
    artifact_dir: str | Path | None = None,
) -> str:
    """Render a plain Markdown handoff snapshot from schedule data."""
    eff_ssh = (
        str(ssh_host or "").strip() or str(data.get("ssh_host") or "").strip()
    ) or None
    eff_repo = (
        str(repo_dir or "").strip() or str(data.get("repo_dir") or "").strip()
    ) or None

    vcs_mode = str(data.get("vcs") or "git").strip().lower()
    head_sha = _read_git_head(eff_repo, ssh_host=eff_ssh) if (eff_repo and vcs_mode == "git") else None
    worktrees = list_linked_worktrees(eff_repo, ssh_host=eff_ssh) if (eff_repo and vcs_mode == "git") else []

    milestones: dict[str, Any] = data.get("milestones", {})
    tasks: dict[str, Any] = data.get("tasks", {})
    issues: dict[str, Any] = data.get("issues", {})
    cooldowns: dict[str, Any] = data.get("vendor_cooldowns", {})
    quotas: dict[str, Any] = data.get("vendor_quotas", {})
    inactive_ms = {
        mid for mid, m in milestones.items() if is_milestone_closed(m) or is_milestone_dropped(m)
    }

    open_task_ids = sorted(
        tid
        for tid, t in tasks.items()
        if not is_task_inactive(t) and t.get("milestone") not in inactive_ms
    )
    open_set = set(open_task_ids)
    deps_map = {
        tid: [d for d in tasks[tid].get("deps", []) if d in open_set] for tid in open_task_ids
    }
    blocking = compute_dag_blocking(open_task_ids, deps_map)

    pending_ids = [
        tid
        for tid in open_task_ids
        if tasks[tid].get("status") in ("in_progress", "in_review", "blocked", "todo")
    ]
    pending_ids.sort(
        key=lambda tid: (
            -blocking.get(tid, (0, 0))[0],
            -blocking.get(tid, (0, 0))[1],
            0 if tasks[tid].get("status") in ("in_progress", "in_review", "blocked") else 1,
            tid,
        )
    )

    dead_ends_by_scope: dict[str, list[dict[str, Any]]] = {}
    for iid in sorted(issues):
        item = issues[iid]
        if isinstance(item, dict) and item.get("kind") == "dead_end":
            scope_key = str(item.get("scope") or "general").strip() or "general"
            dead_ends_by_scope.setdefault(scope_key, []).append(item)

    worker_facts = compute_worker_reuse_facts(data)

    project = str(data.get("project") or "Unnamed Project")
    now = utc_now()
    lines: list[str] = [
        f"# Session Handoff: {project}",
        "",
        f"Generated at `{now}` from {_format_md_code(state_path.as_posix())}.",
        "",
        "## Repository State",
        "",
        f"- Git HEAD: {_format_md_code(head_sha) if head_sha else 'none (not a git repository)'}",
        f"- Repository directory: {_format_md_code(eff_repo) if eff_repo else 'none'}",
    ]
    if worktrees:
        lines.append("- Linked worktrees: " + ", ".join(_format_md_code(wt) for wt in worktrees))
    else:
        lines.append("- Linked worktrees: none")

    code_rules = data.get("code_rules") if isinstance(data.get("code_rules"), dict) else {}
    last_mass = code_rules.get("last_repo_mass") if isinstance(code_rules.get("last_repo_mass"), dict) else None
    if last_mass:
        mass_desc = (
            f"source files {last_mass.get('source_files', 0)}, "
            f"source lines {last_mass.get('source_lines', 0)}, "
            f"test files {last_mass.get('test_files', 0)}, "
            f"test lines {last_mass.get('test_lines', 0)}, "
            f"estimated tokens {last_mass.get('estimated_tokens', 0)}"
        )
        net_delta = last_mass.get("net_delta")
        if isinstance(net_delta, dict):
            mass_desc += (
                f" (delta: source files {int(net_delta.get('source_files', 0)):+d}, "
                f"source lines {int(net_delta.get('source_lines', 0)):+d}, "
                f"test lines {int(net_delta.get('test_lines', 0)):+d}, "
                f"estimated tokens {int(net_delta.get('estimated_tokens', 0)):+d})"
            )
        lines.append(f"- Repository files and lines: {mass_desc}")

    anchor = data.get("request_anchor") if isinstance(data.get("request_anchor"), dict) else {}
    reqs = data.get("requirements") if isinstance(data.get("requirements"), dict) else {}
    sources = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    locked_goal = str(anchor.get("core_goal") or "").strip() if anchor.get("locked") else ""
    if locked_goal and anchor.get("provisional"):
        locked_goal += " (provisional pending user-check)"
    unconfirmed_ms = sorted(
        mid for mid, ms in milestones.items()
        if isinstance(ms, dict) and not is_milestone_dropped(ms)
        and ms.get("needs_user_check") is True and not ms.get("intent_confirmed")
    )
    lines.extend(["", "## Request Anchor and Requirements", ""])
    lines.append(f"- Locked Core Goal: {locked_goal if locked_goal else 'unlocked'}")
    if unconfirmed_ms:
        lines.append(
            "- Unconfirmed user-check milestones: " + ", ".join(_format_md_code(m) for m in unconfirmed_ms)
        )
    if reqs:
        active_must = [
            (rid, r) for rid, r in sorted(reqs.items())
            if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "must"
        ]
        active_wont = [
            (rid, r) for rid, r in sorted(reqs.items())
            if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "wont"
        ]
        if active_must:
            lines.append("- Active MUST requirements:")
            for rid, r in active_must:
                lines.append(f"  - {_format_md_code(rid)}: {str(r.get('title', '')).strip()}")
        if active_wont:
            lines.append("- Active WONT exclusions:")
            for rid, r in active_wont:
                lines.append(f"  - {_format_md_code(rid)}: {str(r.get('title', '')).strip()}")

    metrics_map = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
    if metrics_map:
        latest_metrics = _collect_handoff_latest_metrics(
            data, state_path, artifact_dir=artifact_dir
        )
        lines.extend(["", "## Metrics Snapshot", ""])
        lines.append("| Metric | Bounds | Latest Value | Unit | Status |")
        lines.append("| :--- | :--- | :---: | :--- | :---: |")
        for m_name in sorted(metrics_map):
            base = metrics_map[m_name]
            if not isinstance(base, dict):
                continue
            min_v = float(base["min"]) if base.get("min") is not None else None
            max_v = float(base["max"]) if base.get("max") is not None else None
            if min_v is not None and max_v is not None:
                bounds_str = _format_md_code(f"[{min_v:g}, {max_v:g}]")
            elif min_v is not None:
                bounds_str = _format_md_code(f">= {min_v:g}")
            elif max_v is not None:
                bounds_str = _format_md_code(f"<= {max_v:g}")
            else:
                bounds_str = "-"
            unit_s = (
                str(base.get("unit") or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()
                or "-"
            )
            latest_val = latest_metrics.get(m_name)
            if latest_val is None:
                val_s = "-"
                status_s = "unrecorded"
            else:
                val_s = f"{latest_val:g}"
                m_ok, _, _ = evaluate_metrics({m_name: latest_val}, metrics_map)
                status_s = "pass" if m_ok else "fail"
            lines.append(
                f"| {_format_md_code(m_name)} | {bounds_str} | {val_s} | {unit_s} | {_format_md_code(status_s)} |"
            )

    if sources:
        lines.extend(["", "## External Sources", ""])
        lines.append("| ID | Tier | Verified | Title | Locator |")
        lines.append("| :--- | :---: | :---: | :--- | :--- |")
        for sid in sorted(sources):
            src = sources[sid]
            if not isinstance(src, dict):
                continue
            ver_s = "yes" if src.get("verified") else "no"
            t_s = str(src.get("title", "")).replace("|", "\\|").replace("\n", " ").strip()
            lines.append(
                f"| {_format_md_code(sid)} | {src.get('tier', '-')} | {ver_s} | {t_s} | {_format_md_code(str(src.get('locator', '')))} |"
            )

    lines.extend(["", "## Active, Blocked, and Pending Tasks", ""])
    if not pending_ids:
        lines.append("No active, blocked, in-review, or pending tasks.")
    else:
        lines.append("| Task | Status | Milestone | Owner | Kind | Blocks | Depth | Dependencies |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :---: | :---: | :--- |")
        for tid in pending_ids:
            t = tasks[tid]
            b_cnt, c_dep = blocking.get(tid, (0, 0))
            deps_str = ", ".join(t.get("deps", [])) or "-"
            lines.append(
                f"| {_format_md_code(tid)} "
                f"| {_format_md_code(str(t.get('status', 'todo')))} "
                f"| {_format_md_code(str(t.get('milestone', '')))} "
                f"| {_format_md_code(str(t.get('owner_worker', '')))} "
                f"| {_format_md_code(str(t.get('kind', 'feature')))} "
                f"| {b_cnt} | {c_dep} | {_format_md_code(deps_str)} |"
            )

    open_issues = sorted(
        (
            (iid, item)
            for iid, item in issues.items()
            if isinstance(item, dict)
            and item.get("status") == "open"
            and item.get("kind") != "dead_end"
        ),
        key=lambda pair: (0 if pair[1].get("blocking") else 1, pair[0]),
    )
    lines.extend(["", "## Open Issues, Assumptions, and Risks", ""])
    if not open_issues:
        lines.append("No open issues, assumptions, or risks recorded.")
    else:
        lines.append("| ID | Kind | Blocking | Scope | Title |")
        lines.append("| :--- | :--- | :---: | :--- | :--- |")
        for iid, item in open_issues:
            kind_s = str(item.get("kind") or "issue").strip() or "issue"
            blk_s = "yes" if item.get("blocking") else "no"
            scope_s = str(item.get("scope") or "-").strip() or "-"
            title_s = (
                str(item.get("title") or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()
            )
            lines.append(
                f"| {_format_md_code(iid)} "
                f"| {_format_md_code(kind_s)} "
                f"| {blk_s} "
                f"| {_format_md_code(scope_s)} "
                f"| {title_s} |"
            )

    lines.extend(["", "## Disproved Dead Ends", ""])
    if not dead_ends_by_scope:
        lines.append("No disproved dead ends recorded.")
    else:
        for scope_key in sorted(dead_ends_by_scope):
            lines.append(f"### Scope: {scope_key}")
            lines.append("")
            for item in dead_ends_by_scope[scope_key]:
                title = str(item.get("title") or "").replace("\n", " ").strip()
                owner = str(item.get("owner") or "-")
                lines.append(f"- {_format_md_code(str(item.get('id', '')))} ({owner}): {title}")
            lines.append("")

    lines.extend(["## Vendor Cooldowns and Quotas", ""])
    paused_until = str(data.get("paused_until") or "").strip()
    if paused_until:
        lines.append(f"- Global pause window until: {_format_md_code(paused_until)}")
    all_vendors = sorted(set(cooldowns.keys()) | set(quotas.keys()))
    if not all_vendors:
        lines.append("No vendor cooldowns or quota snapshots recorded.")
    else:
        lines.append("| Vendor | Quota Remaining | Cooldown Active | Cooldown Until | Reason |")
        lines.append("| :--- | :---: | :---: | :--- | :--- |")
        for vendor in all_vendors:
            q = quotas.get(vendor) if isinstance(quotas.get(vendor), dict) else {}
            cd = cooldowns.get(vendor) if isinstance(cooldowns.get(vendor), dict) else {}
            pct = q.get("max_remaining_pct")
            pct_str = f"{float(pct):g}%" if isinstance(pct, (int, float)) else "-"
            cd_act = "yes" if cd and is_cooldown_active(cd, now) else "no"
            cd_until = str(cd.get("expires_at") or cd.get("until") or "-") if cd else "-"
            cd_reason = str(cd.get("reason") or "-").replace("|", "\\|").replace("\n", " ") if cd else "-"
            lines.append(
                f"| {_format_md_code(vendor)} | {pct_str} | {cd_act} | {_format_md_code(cd_until)} | {cd_reason} |"
            )

    lines.extend(["", "## Active Worker Reuse Facts", ""])
    if not worker_facts:
        lines.append("No active workers currently registered.")
    else:
        lines.append("| Worker | Role | Model | Tasks Handled | Reused After Rejection | Transcript (KB) |")
        lines.append("| :--- | :--- | :--- | :---: | :---: | :---: |")
        for wname, st in sorted(worker_facts.items()):
            reused_str = "yes" if st["reused_after_rejection"] else "no"
            kb_str = f"{st['transcript_kb']:g}" if st["transcript_kb"] is not None else "-"
            lines.append(
                f"| {_format_md_code(wname)} "
                f"| {_format_md_code(st['role'])} "
                f"| {_format_md_code(st['model'])} "
                f"| {st['tasks_handled']} "
                f"| {reused_str} "
                f"| {kb_str} |"
            )

    cost_summary = compute_project_cost_telemetry(
        data,
        state_path=state_path,
        artifact_dir=artifact_dir,
    )
    tot_cost = cost_summary["total"]
    orch_cost = cost_summary["orchestration_overhead"]
    tot_tokens = (
        int(tot_cost["input_tokens"])
        + int(tot_cost["cache_read_tokens"])
        + int(tot_cost["output_tokens"])
    )
    if (
        tot_tokens > 0
        or float(tot_cost["verify_sec"]) > 0.0
        or int(orch_cost["turns"]) > 0
    ):
        cp_tasks: dict[str, Any] = {}
        cost_by_tid = cost_summary.get("tasks", {})
        for tid, t_rec in tasks.items():
            if not isinstance(t_rec, dict):
                continue
            if tid in cost_by_tid:
                cp_tasks[tid] = {**t_rec, "cost": cost_by_tid[tid]}
            else:
                cp_tasks[tid] = t_rec
        cp_sec, cp_path = compute_weighted_critical_path({"tasks": cp_tasks})

        rework_candidates: list[tuple[int, int, str, float]] = []
        for tid in sorted(set(tasks.keys()) | set(cost_by_tid.keys())):
            t_rec = tasks.get(tid) if isinstance(tasks.get(tid), dict) else {}
            t_c = cost_by_tid.get(tid) if isinstance(cost_by_tid.get(tid), dict) else {}
            lr = t_c.get("local_rework") if isinstance(t_c.get("local_rework"), dict) else {}
            er = t_c.get("escaped_rework") if isinstance(t_c.get("escaped_rework"), dict) else {}
            rw_tokens = (
                int(lr.get("input_tokens", 0))
                + int(lr.get("output_tokens", 0))
                + int(er.get("input_tokens", 0))
                + int(er.get("output_tokens", 0))
            )
            fail_revs = sum(
                1 for r in (t_rec.get("reviews") or []) if isinstance(r, dict) and r.get("result") == "fail"
            )
            rej_rounds = max(int(t_rec.get("rejection_rounds", 0)), fail_revs)
            if rw_tokens > 0 or rej_rounds > 0:
                ratio_pct = round(100.0 * float(t_c.get("rework_token_ratio", 0.0)), 1)
                rework_candidates.append((rw_tokens, rej_rounds, tid, ratio_pct))
        rework_candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))
        top_rework = rework_candidates[:3]

        lines.extend(["", "## Cost, Rework, and Critical Path", ""])
        lines.append(
            f"- Total tokens: `{int(tot_cost['input_tokens'])}` input, "
            f"`{int(tot_cost['cache_read_tokens'])}` cache-read "
            f"(`{cost_summary['cache_read_pct']:.1f}%`), "
            f"`{int(tot_cost['output_tokens'])}` output"
        )
        lines.append(f"- Total verification time: `{float(tot_cost['verify_sec']):.1f}s`")
        lines.append(
            f"- Orchestration overhead token share: "
            f"`{cost_summary['overhead_token_share_pct']:.1f}%` "
            f"(`{int(orch_cost['input_tokens'])}` input, "
            f"`{int(orch_cost['output_tokens'])}` output, "
            f"`{int(orch_cost['turns'])}` turns)"
        )
        if top_rework:
            rw_parts = [
                f"{_format_md_code(tid)} ({rw_tok} rework tokens, {ratio_pct:.1f}%, {rej_r} rejection(s))"
                for rw_tok, rej_r, tid, ratio_pct in top_rework
            ]
            lines.append("- Top rework tasks: " + ", ".join(rw_parts))
        else:
            lines.append("- Top rework tasks: none")
        if cp_sec > 0.0 and cp_path:
            lines.append(
                f"- Weighted critical path: {_format_md_code(' -> '.join(cp_path) + f' ({cp_sec:.1f}s)')}"
            )

    lines.extend(["", "## First Recovery Command", ""])
    state_ref = state_path.as_posix()
    first_cmd = f"python -B scripts/pm_track.py --file {state_ref} validate"
    lines.append("```text")
    lines.append(first_cmd)
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def cmd_handoff(args: argparse.Namespace, state_path: Path) -> int:
    """Generate a plain Markdown handoff snapshot for session recovery."""
    art_arg = getattr(args, "artifact_dir", None)
    with file_lock(state_path):
        data = load_schedule(state_path)
        before_json = json.dumps(data, sort_keys=True, separators=(",", ":"))
        refresh_schedule_cost_snapshots(data, state_path=state_path, artifact_dir=art_arg)
        after_json = json.dumps(data, sort_keys=True, separators=(",", ":"))
        if after_json != before_json:
            save_schedule(state_path, data)

    cat_arg = getattr(args, "catalog", None)
    if cat_arg:
        load_local_catalog_models(Path(cat_arg), strict=True)

    markdown = render_handoff_markdown(
        data,
        state_path,
        repo_dir=getattr(args, "repo_dir", None),
        ssh_host=getattr(args, "ssh_host", None),
        artifact_dir=art_arg,
    )
    out_path = Path(getattr(args, "out", "HANDOFF.md") or "HANDOFF.md")
    atomic_write_text(out_path, markdown)
    print(f"Wrote handoff snapshot to {out_path}.")
    return 0
