"""Per-model empirical statistics computation and local catalog merges."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any
import urllib.error
import urllib.request

from .cost_telemetry import compute_project_cost_telemetry, refresh_schedule_cost_snapshots
from .schema_check import check_catalog_schema
from .storage import (
    MODEL_STAT_KEYS,
    SCHEMA_VERSION,
    UPGRADEABLE_VARIANT_EVIDENCE,
    VALID_DIMENSION_TIERS,
    _format_md_code,
    atomic_write_text,
    file_lock,
    get_guards_path,
    infer_model_vendor,
    is_task_inactive,
    load_schedule,
    save_schedule,
    utc_now,
)

DEFAULT_OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
DEFAULT_LITELLM_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)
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
_EFFORT_SUFFIX_RE = re.compile(
    r"(?:[\s_-]+(?:low|medium|med|high|xhigh|minimal|thinking)|"
    r"\s*\((?:low|medium|med|high|xhigh|minimal|thinking)\))+$",
    re.IGNORECASE,
)


def empty_model_stat_entry() -> dict[str, int]:
    """Return a zero-initialized per-model statistics dictionary."""
    return {key: 0 for key in MODEL_STAT_KEYS}


def _empty_extended_stat_entry() -> dict[str, Any]:
    """Return a zero-initialized extended per-model statistics dictionary."""
    entry: dict[str, Any] = {key: 0 for key in MODEL_STAT_KEYS}
    for key in _EXTENDED_SCALAR_KEYS:
        entry[key] = 0
    return entry


def _latest_task_author_snapshot(task: dict[str, Any]) -> str | None:
    """Return the latest non-empty author_model or owner_model snapshot on a task."""
    candidates: list[tuple[str, int, str]] = []
    order = 0
    for v in task.get("verifications", []):
        if isinstance(v, dict):
            raw = str(v.get("owner_model") or "").strip()
            if raw:
                candidates.append((str(v.get("timestamp") or "").strip(), order, raw))
                order += 1
    for r in task.get("reviews", []):
        if isinstance(r, dict):
            raw = str(r.get("author_model") or "").strip()
            if raw:
                candidates.append((str(r.get("timestamp") or "").strip(), order, raw))
                order += 1
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[-1][2]


def _parse_utc_dt(raw: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime, or None."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    cand = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
    try:
        dt = datetime.fromisoformat(cand)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _compute_effective_tokens(entry: dict[str, Any]) -> float | None:
    """Compute effective active tokens (pass0 + rework chain) per cost-tracked done task."""
    n_tasks = int(entry.get("author_cost_tasks", 0))
    if n_tasks <= 0:
        return None
    active_tokens = (
        int(entry.get("pass0_input_tokens", 0))
        + int(entry.get("pass0_output_tokens", 0))
        + int(entry.get("rework_chain_input_tokens", 0))
        + int(entry.get("rework_chain_output_tokens", 0))
    )
    return round(active_tokens / n_tasks, 1)


def _resolve_reviewer_model_id(review: dict[str, Any], workers: dict[str, Any]) -> str:
    """Resolve reviewer model ID from a review entry or worker registry."""
    r_model_id = str(review.get("reviewer_model") or "").strip()
    if r_model_id:
        return r_model_id
    reviewer_name = str(review.get("reviewer", "")).strip()
    reviewer_worker = workers.get(reviewer_name) if reviewer_name else None
    if isinstance(reviewer_worker, dict):
        return str(reviewer_worker.get("model") or "").strip()
    return ""


def compute_model_stats(
    data: dict[str, Any],
    transcript_dir: Path | str | None = None,
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
) -> tuple[dict[str, dict[str, Any]], int]:
    """Compute per-model empirical statistics from tasks, verifications, reviews, and transcripts.

    Returns (stats_by_model_id, unassigned_todo_tasks).
    """
    tasks: dict[str, Any] = data.get("tasks", {})
    workers: dict[str, Any] = data.get("workers", {})
    stats: dict[str, dict[str, Any]] = {}
    unassigned_todo_tasks = 0
    worker_task_counts: dict[str, int] = {}
    telemetry = compute_project_cost_telemetry(
        data,
        state_path=state_path,
        artifact_dir=artifact_dir,
        transcript_dir=transcript_dir,
    )
    task_costs: dict[str, Any] = telemetry.get("tasks", {})

    ordered_tids = sorted(
        tasks,
        key=lambda tid: (str(tasks[tid].get("created_at") or ""), tid),
    )
    for tid in ordered_tids:
        task = tasks[tid]
        verifications = task.get("verifications", [])
        reviews = task.get("reviews", [])
        recorded_rej = int(task.get("rejection_rounds", 0))
        arch_stats = (
            task.get("archived_stats")
            if isinstance(task.get("archived_stats"), dict)
            else None
        )
        t_cost = task_costs.get(tid) if isinstance(task_costs.get(tid), dict) else None

        if (
            is_task_inactive(task)
            and not verifications
            and not reviews
            and not arch_stats
            and recorded_rej == 0
        ):
            continue

        owner = str(task.get("owner_worker", "")).strip()
        worker = workers.get(owner) if owner else None
        worker_dict = worker if isinstance(worker, dict) else None
        status = task.get("status", "todo")

        if status == "todo" and (not owner or worker_dict is None):
            unassigned_todo_tasks += 1
            continue

        worker_model = (
            str(worker_dict.get("model") or "").strip()
            if isinstance(worker_dict, dict)
            else ""
        )
        t_cost_init = (
            str(t_cost.get("initial_author_model") or "").strip() if t_cost is not None else ""
        )
        model_id = (
            str(task.get("completed_model") or "").strip()
            or _latest_task_author_snapshot(task)
            or worker_model
            or t_cost_init
            or "unknown"
        )

        entry = stats.setdefault(model_id, _empty_extended_stat_entry())
        entry["tasks_total"] += 1

        fail_reviews = sum(
            1 for r in reviews if isinstance(r, dict) and r.get("result") == "fail"
        )
        task_rejections = max(fail_reviews, recorded_rej)
        entry["total_rejection_rounds"] += task_rejections

        if status == "done":
            entry["tasks_done"] += 1
            if task_rejections == 0:
                entry["first_pass_done"] += 1
            if t_cost is not None:
                c_tot = t_cost.get("total") if isinstance(t_cost.get("total"), dict) else {}
                c_turns = int(c_tot.get("turns", 0))
                c_active = int(c_tot.get("input_tokens", 0)) + int(c_tot.get("output_tokens", 0))
                if c_turns > 0 or c_active > 0:
                    init_model = str(t_cost.get("initial_author_model") or "").strip() or model_id
                    c_entry = stats.setdefault(init_model, _empty_extended_stat_entry())
                    p0 = t_cost.get("pass0") if isinstance(t_cost.get("pass0"), dict) else {}
                    lr = (
                        t_cost.get("local_rework")
                        if isinstance(t_cost.get("local_rework"), dict)
                        else {}
                    )
                    er = (
                        t_cost.get("escaped_rework")
                        if isinstance(t_cost.get("escaped_rework"), dict)
                        else {}
                    )
                    c_entry["author_cost_tasks"] += 1
                    c_entry["pass0_input_tokens"] += int(p0.get("input_tokens", 0))
                    c_entry["pass0_cache_read_tokens"] += int(p0.get("cache_read_tokens", 0))
                    c_entry["pass0_output_tokens"] += int(p0.get("output_tokens", 0))
                    c_entry["rework_chain_input_tokens"] += int(lr.get("input_tokens", 0)) + int(
                        er.get("input_tokens", 0)
                    )
                    c_entry["rework_chain_cache_read_tokens"] += int(
                        lr.get("cache_read_tokens", 0)
                    ) + int(er.get("cache_read_tokens", 0))
                    c_entry["rework_chain_output_tokens"] += int(lr.get("output_tokens", 0)) + int(
                        er.get("output_tokens", 0)
                    )

        if t_cost is not None and isinstance(t_cost.get("review_by_model"), dict):
            for r_mod, r_toks in t_cost["review_by_model"].items():
                rm_clean = str(r_mod or "").strip()
                if not rm_clean or not isinstance(r_toks, dict):
                    continue
                rm_entry = stats.setdefault(rm_clean, _empty_extended_stat_entry())
                rm_entry["review_input_tokens"] += int(r_toks.get("input_tokens", 0))
                rm_entry["review_cache_read_tokens"] += int(r_toks.get("cache_read_tokens", 0))
                rm_entry["review_output_tokens"] += int(r_toks.get("output_tokens", 0))

        if owner:
            seen_idx = worker_task_counts.get(owner, 0)
            worker_task_counts[owner] = seen_idx + 1
            if seen_idx == 0:
                entry["first_task_runs"] += 1
                entry["first_task_rejections"] += task_rejections
            else:
                entry["reused_task_runs"] += 1
                entry["reused_task_rejections"] += task_rejections

        reopen_cnt = int(task.get("reopen_count", 0))
        if reopen_cnt == 0 and task.get("reopened_at"):
            reopen_cnt = 1
        arch_escaped_raw = (
            arch_stats.get("escaped_reviewer_models")
            if isinstance(arch_stats, dict) and isinstance(arch_stats.get("escaped_reviewer_models"), list)
            else []
        )
        if reopen_cnt > 0:
            reg_model = str(task.get("last_completed_model") or "").strip() or model_id
            reg_entry = stats.setdefault(reg_model, _empty_extended_stat_entry())
            reg_entry["escaped_regressions"] += reopen_cnt
        if reopen_cnt > 0 or arch_escaped_raw:
            reopened_rev_cnt = task.get("reopened_at_review_count")
            reopened_dt = _parse_utc_dt(task.get("reopened_at"))
            escaped_rev_models: set[str] = {
                str(rm).strip() for rm in arch_escaped_raw if str(rm or "").strip()
            }
            if isinstance(reopened_rev_cnt, int) and not isinstance(reopened_rev_cnt, bool):
                for idx, rev in enumerate(reviews):
                    if idx < reopened_rev_cnt and isinstance(rev, dict) and rev.get("result") == "pass":
                        rm_id = _resolve_reviewer_model_id(rev, workers)
                        if rm_id:
                            escaped_rev_models.add(rm_id)
            elif reopened_dt is not None:
                for rev in reviews:
                    if not isinstance(rev, dict) or rev.get("result") != "pass":
                        continue
                    r_dt = _parse_utc_dt(rev.get("timestamp"))
                    if r_dt is not None and r_dt < reopened_dt:
                        rm_id = _resolve_reviewer_model_id(rev, workers)
                        if rm_id:
                            escaped_rev_models.add(rm_id)
            for rm_id in sorted(escaped_rev_models):
                rm_entry = stats.setdefault(rm_id, _empty_extended_stat_entry())
                rm_entry["reviewer_escaped_regressions"] += 1

        for v in verifications:
            if not isinstance(v, dict):
                continue
            v_owner_model = str(v.get("owner_model") or "").strip() or model_id
            v_owner_entry = stats.setdefault(v_owner_model, _empty_extended_stat_entry())
            v_owner_entry["verify_runs"] += 1
            if v.get("exit_code") != 0:
                v_owner_entry["verify_failures"] += 1
            if v.get("file_check_passed") is False:
                v_owner_entry["scope_violations"] += 1

        for r in reviews:
            if not isinstance(r, dict):
                continue
            r_model_id = _resolve_reviewer_model_id(r, workers)
            if not r_model_id:
                continue
            r_entry = stats.setdefault(r_model_id, _empty_extended_stat_entry())
            r_entry["reviews_total"] += 1
            if r.get("result") == "fail":
                r_entry["reviews_rejected"] += 1

        if arch_stats:
            by_owner = arch_stats.get("by_owner_model")
            if isinstance(by_owner, dict):
                for m_id, bucket in by_owner.items():
                    m_clean = str(m_id or "").strip()
                    if not m_clean or not isinstance(bucket, dict):
                        continue
                    m_entry = stats.setdefault(m_clean, _empty_extended_stat_entry())
                    m_entry["verify_runs"] += int(bucket.get("verify_runs", 0))
                    m_entry["verify_failures"] += int(bucket.get("verify_failures", 0))
                    m_entry["scope_violations"] += int(bucket.get("scope_violations", 0))
            by_reviewer = arch_stats.get("by_reviewer_model")
            if isinstance(by_reviewer, dict):
                for m_id, bucket in by_reviewer.items():
                    m_clean = str(m_id or "").strip()
                    if not m_clean or not isinstance(bucket, dict):
                        continue
                    r_entry = stats.setdefault(m_clean, _empty_extended_stat_entry())
                    r_entry["reviews_total"] += int(bucket.get("reviews_total", 0))
                    r_entry["reviews_rejected"] += int(bucket.get("reviews_rejected", 0))

    for m_entry in stats.values():
        m_entry["effective_tokens_per_done_task"] = _compute_effective_tokens(m_entry)

    return {k: stats[k] for k in sorted(stats)}, unassigned_todo_tasks


def _is_nonneg_finite(val: Any) -> bool:
    """Return True if val is a non-boolean finite int/float >= 0.0."""
    return (
        isinstance(val, (int, float))
        and not isinstance(val, bool)
        and math.isfinite(float(val))
        and float(val) >= 0.0
    )


def _merge_catalog_model_stats(
    model_entry: dict[str, Any],
    project_key: str,
    summary: dict[str, Any],
    now: str,
    schedule_path: str | None = None,
) -> None:
    """Merge project stats idempotently into catalog model_entry['local_stats']."""
    existing_local = model_entry.get("local_stats")
    by_project: dict[str, dict[str, Any]] = {}

    if isinstance(existing_local, dict):
        existing_by_project = existing_local.get("by_project")
        if isinstance(existing_by_project, dict):
            for proj, pstats in existing_by_project.items():
                if isinstance(pstats, dict):
                    by_project[str(proj)] = dict(pstats)

    target_key = project_key
    if schedule_path is not None and project_key in by_project:
        existing_path = by_project[project_key].get("schedule_path")
        if existing_path and str(existing_path) != schedule_path:
            digest = hashlib.sha256(schedule_path.encode("utf-8")).hexdigest()[:8]
            target_key = f"{project_key}#{digest}"

    project_record: dict[str, Any] = {
        **{k: int(summary.get(k, 0)) for k in MODEL_STAT_KEYS},
        **{k: int(summary.get(k, 0)) for k in _EXTENDED_SCALAR_KEYS},
        "updated_at": now,
    }
    if schedule_path is not None:
        project_record["schedule_path"] = schedule_path
    by_project[target_key] = project_record

    totals = _empty_extended_stat_entry()
    for pstats in by_project.values():
        for key in (*MODEL_STAT_KEYS, *_EXTENDED_SCALAR_KEYS):
            totals[key] += int(pstats.get(key, 0))

    eff_tokens = _compute_effective_tokens(totals)
    eff_usd: float | None = None
    prompt_per_m = model_entry.get("prompt_per_m")
    completion_per_m = model_entry.get("completion_per_m")
    if (
        totals["author_cost_tasks"] > 0
        and _is_nonneg_finite(prompt_per_m)
        and _is_nonneg_finite(completion_per_m)
    ):
        tot_in = totals["pass0_input_tokens"] + totals["rework_chain_input_tokens"]
        tot_out = totals["pass0_output_tokens"] + totals["rework_chain_output_tokens"]
        usd_total = (
            (tot_in / 1_000_000.0) * float(prompt_per_m)
            + (tot_out / 1_000_000.0) * float(completion_per_m)
        )
        cache_per_m = model_entry.get("cache_read_per_m")
        if _is_nonneg_finite(cache_per_m):
            tot_cache = totals["pass0_cache_read_tokens"] + totals["rework_chain_cache_read_tokens"]
            usd_total += (tot_cache / 1_000_000.0) * float(cache_per_m)
        eff_usd = round(usd_total / totals["author_cost_tasks"], 6)

    local_payload: dict[str, Any] = {
        **totals,
        "effective_tokens_per_done_task": eff_tokens,
        "by_project": by_project,
        "updated_at": now,
    }
    if eff_usd is not None:
        local_payload["effective_usd_per_done_task"] = eff_usd
    model_entry["local_stats"] = local_payload

    has_observed_activity = (
        totals["tasks_done"] > 0
        or totals["verify_runs"] > 0
        or totals["reviews_total"] > 0
    )
    raw_evidence = model_entry.get("variant_evidence")
    evidence_str = str(raw_evidence).strip() if raw_evidence is not None else ""
    if has_observed_activity and (
        not evidence_str or evidence_str in UPGRADEABLE_VARIANT_EVIDENCE
    ):
        model_entry["variant_evidence"] = "local_observed"


def cmd_model_stats(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
        if args.catalog:
            before_json = json.dumps(data, sort_keys=True, separators=(",", ":"))
            refresh_schedule_cost_snapshots(data, state_path=state_path)
            after_json = json.dumps(data, sort_keys=True, separators=(",", ":"))
            if after_json != before_json:
                save_schedule(state_path, data)
    stats, unassigned_todo_tasks = compute_model_stats(data, state_path=state_path)
    catalog_updated: list[str] = []
    unmatched_models: list[str] = []

    if args.catalog:
        catalog_path = Path(args.catalog)
        if catalog_path.exists():
            project_key = str(data.get("project") or state_path.stem).strip() or "default"
            schedule_path = state_path.resolve().as_posix()
            with file_lock(catalog_path):
                cat_conflicts = check_catalog_schema(catalog_path)
                if cat_conflicts:
                    print(
                        f"Error: Catalog '{catalog_path}' is not valid schema_version {SCHEMA_VERSION}: "
                        f"{cat_conflicts[0]} Run 'pm_track.py check-schema --catalog {catalog_path.as_posix()}' "
                        f"and rewrite it directly in schema_version {SCHEMA_VERSION} format.",
                        file=sys.stderr,
                    )
                    return 1
                with catalog_path.open("r", encoding="utf-8") as handle:
                    catalog = json.load(handle)

                now = utc_now()
                catalog["schema_version"] = SCHEMA_VERSION
                catalog_models = catalog["models"]
                for model_id, summary in stats.items():
                    if model_id in catalog_models and isinstance(catalog_models[model_id], dict):
                        _merge_catalog_model_stats(
                            catalog_models[model_id],
                            project_key,
                            summary,
                            now,
                            schedule_path=schedule_path,
                        )
                        catalog_updated.append(model_id)
                    else:
                        unmatched_models.append(model_id)

                text = json.dumps(catalog, indent=2, sort_keys=False) + "\n"
                atomic_write_text(catalog_path, text)

    if args.format == "markdown":
        lines: list[str] = ["## Model Empirical Statistics", ""]
        if not stats:
            lines.append("No model statistics recorded.")
        else:
            lines.append(
                "| Model | Tasks Total | Tasks Done | First-Pass Done | Rejection Rounds | Verify Runs | Verify Failures | Reviews Total | Reviews Rejected |"
            )
            lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |")
            for model_id, s in stats.items():
                lines.append(
                    f"| {_format_md_code(model_id)} "
                    f"| {s['tasks_total']} "
                    f"| {s['tasks_done']} "
                    f"| {s['first_pass_done']} "
                    f"| {s['total_rejection_rounds']} "
                    f"| {s['verify_runs']} "
                    f"| {s['verify_failures']} "
                    f"| {s['reviews_total']} "
                    f"| {s['reviews_rejected']} |"
                )
        if unassigned_todo_tasks:
            lines.append("")
            lines.append(f"Unassigned todo tasks (skipped): {unassigned_todo_tasks}.")
        if unmatched_models:
            lines.append("")
            joined = ", ".join(_format_md_code(m) for m in unmatched_models)
            lines.append(f"Unmatched catalog models (skipped): {joined}.")
        print("\n".join(lines))
    else:
        payload = {
            "models": stats,
            "unassigned_todo_tasks": unassigned_todo_tasks,
            "catalog_updated": catalog_updated,
            "unmatched_models": unmatched_models,
        }
        print(json.dumps(payload, indent=2))
    return 0


def _extract_model_ids_from_payload(raw_payload: Any) -> list[str]:
    """Extract ordered unique model IDs from swarm models JSON payload."""
    seen: set[str] = set()
    out: list[str] = []

    def _add(val: Any) -> None:
        s = str(val or "").strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)

    if isinstance(raw_payload, list):
        for item in raw_payload:
            if isinstance(item, str):
                _add(item)
            elif isinstance(item, dict):
                _add(item.get("model") or item.get("id") or item.get("name") or item.get("model_id"))
    elif isinstance(raw_payload, dict):
        models_obj = raw_payload.get("models")
        if isinstance(models_obj, list):
            for item in models_obj:
                if isinstance(item, str):
                    _add(item)
                elif isinstance(item, dict):
                    _add(item.get("model") or item.get("id") or item.get("name") or item.get("model_id"))
        elif isinstance(models_obj, dict):
            for mid in models_obj:
                _add(mid)
        else:
            for key in raw_payload:
                if key not in ("schema_version", "quotas", "updated_at"):
                    _add(key)
    return out


def _normalize_model_key(raw: str) -> str:
    """Strip reasoning effort suffixes and normalize separators for fuzzy matching."""
    cleaned = _EFFORT_SUFFIX_RE.sub("", str(raw or "").strip()).strip().lower()
    if "/" in cleaned:
        cleaned = cleaned.split("/", 1)[1]
    cleaned = re.sub(r"(\d)\.(\d)", r"\1-\2", cleaned)
    return re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")


def _fetch_json_url(url: str, timeout: float) -> Any | None:
    """Fetch JSON document over HTTP/HTTPS or file URL using stdlib urllib."""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "swarm-teamwork/1.1.0", "Accept": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)
    except (OSError, ValueError, urllib.error.URLError):
        return None


def _is_entry_fresh(entry: dict[str, Any], now_dt: datetime, max_days: int = 30) -> bool:
    """Return True if a catalog entry was synced within max_days."""
    for key in ("synced_at", "updated_at"):
        dt = _parse_utc_dt(entry.get(key))
        if dt is not None and now_dt - dt < timedelta(days=max_days):
            return True
    return False


def _preserve_dimensions(existing: dict[str, Any] | None) -> dict[str, str]:
    """Preserve verified dimensions from an existing entry while leaving unverified as unknown."""
    dims = {
        "planning_and_precision": "unknown",
        "agentic_coding": "unknown",
        "critique_discipline": "unknown",
    }
    if isinstance(existing, dict) and isinstance(existing.get("dimensions"), dict):
        src = existing["dimensions"]
        for key in ("planning_and_precision", "agentic_coding", "critique_discipline"):
            val = str(src.get(key) or "").strip().lower()
            if val in VALID_DIMENSION_TIERS:
                dims[key] = val
    return dims


def _build_openrouter_index(payload: Any) -> dict[str, dict[str, Any]]:
    """Index OpenRouter /api/v1/models items by normalized id and name."""
    items = payload.get("data", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    index: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("id") or "").strip()
        raw_name = str(item.get("name") or "").strip()
        for candidate in (raw_id, raw_name):
            norm = _normalize_model_key(candidate)
            if norm and norm not in index:
                index[norm] = item
    return index


def _parse_rate_per_m(raw: Any) -> float | None:
    """Convert a per-token price into a non-negative finite USD/1M rate, rejecting booleans."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw) * 1_000_000.0
    except (ValueError, TypeError):
        return None
    if not _is_nonneg_finite(val):
        return None
    return 0.0 if val == 0.0 else val


def _extract_openrouter_fields(model_id: str, item: dict[str, Any]) -> dict[str, Any]:
    raw_id = str(item.get("id") or "").strip()
    vendor = raw_id.split("/", 1)[0].strip().lower() if "/" in raw_id else ""
    vendor = {"x-ai": "xai", "meta-llama": "meta"}.get(vendor, vendor) or infer_model_vendor(model_id) or "unknown"
    ctx = item.get("context_length")
    context_window = int(ctx) if isinstance(ctx, (int, float)) and not isinstance(ctx, bool) and ctx > 0 else None

    pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
    prompt_m = _parse_rate_per_m(pricing.get("prompt"))
    comp_m = _parse_rate_per_m(pricing.get("completion"))
    if prompt_m is None or comp_m is None:
        prompt_m = comp_m = None
    pricing_note = (
        f"${prompt_m:.2f}/${comp_m:.2f} per 1M tokens"
        if prompt_m is not None and comp_m is not None
        else "unverified"
    )

    supports_vision: bool | None = None
    arch = item.get("architecture") if isinstance(item.get("architecture"), dict) else {}
    modalities = arch.get("input_modalities")
    if isinstance(modalities, list):
        supports_vision = any(str(m).strip().lower() == "image" for m in modalities)
    elif isinstance(arch.get("modality"), str):
        input_side = arch["modality"].split("->", 1)[0].lower()
        supports_vision = "image" in input_side

    out: dict[str, Any] = {
        "vendor": vendor,
        "pricing_note": pricing_note,
        "context_window": context_window,
        "supports_vision": supports_vision,
        "sync_source": "openrouter",
    }
    if prompt_m is not None and comp_m is not None:
        out["prompt_per_m"] = round(prompt_m, 4)
        out["completion_per_m"] = round(comp_m, 4)
    return out


def _build_litellm_index(payload: Any) -> dict[str, tuple[str, dict[str, Any]]]:
    """Index LiteLLM model_prices_and_context_window.json entries by normalized key."""
    if not isinstance(payload, dict):
        return {}
    index: dict[str, tuple[str, dict[str, Any]]] = {}
    for key, val in payload.items():
        if not isinstance(val, dict) or key == "sample_spec":
            continue
        norm = _normalize_model_key(str(key))
        if norm and norm not in index:
            index[norm] = (str(key), val)
    return index


def _extract_litellm_fields(model_id: str, key: str, item: dict[str, Any]) -> dict[str, Any]:
    prov = str(item.get("litellm_provider") or "").strip().lower()
    vendor_map = {
        "vertex_ai": "google", "vertex_ai-language-models": "google", "gemini": "google",
        "anthropic": "anthropic", "openai": "openai", "deepseek": "deepseek", "dashscope": "qwen",
    }
    vendor = vendor_map.get(prov) or infer_model_vendor(model_id) or infer_model_vendor(key) or (prov or "unknown")
    raw_ctx = item.get("max_input_tokens") or item.get("max_tokens")
    context_window = (
        int(raw_ctx) if isinstance(raw_ctx, (int, float)) and not isinstance(raw_ctx, bool) and raw_ctx > 0 else None
    )
    prompt_m = _parse_rate_per_m(item.get("input_cost_per_token"))
    comp_m = _parse_rate_per_m(item.get("output_cost_per_token"))
    if prompt_m is None or comp_m is None:
        prompt_m = comp_m = None
    pricing_note = (
        f"${prompt_m:.2f}/${comp_m:.2f} per 1M tokens"
        if prompt_m is not None and comp_m is not None
        else "unverified"
    )
    raw_vis = item.get("supports_vision")
    supports_vision = raw_vis if isinstance(raw_vis, bool) else None
    out: dict[str, Any] = {
        "vendor": vendor,
        "pricing_note": pricing_note,
        "context_window": context_window,
        "supports_vision": supports_vision,
        "sync_source": "litellm",
    }
    if prompt_m is not None and comp_m is not None:
        out["prompt_per_m"] = round(prompt_m, 4)
        out["completion_per_m"] = round(comp_m, 4)
    return out


def _match_in_index(norm_key: str, index: dict[str, Any]) -> Any | None:
    """Match a normalized model key against an index by exact or token-subset match."""
    if not norm_key or not index:
        return None
    if norm_key in index:
        return index[norm_key]
    tokens = set(norm_key.split("-"))
    best_match: tuple[int, Any] | None = None
    for cand_key, val in index.items():
        cand_tokens = set(cand_key.split("-"))
        if tokens and tokens.issubset(cand_tokens):
            extra = len(cand_tokens) - len(tokens)
            if best_match is None or extra < best_match[0]:
                best_match = (extra, val)
    return best_match[1] if best_match is not None else None


def cmd_sync_models(args: argparse.Namespace, state_path: Path) -> int:
    """Sync available models into model-catalog.json via OpenRouter with LiteLLM fallback."""
    _ = state_path
    raw_input = str(args.models_json or "").strip()
    if not raw_input:
        print("Error: --models-json must be non-empty.", file=sys.stderr)
        return 1
    timeout = float(getattr(args, "timeout", 5.0))
    if timeout <= 0:
        print("Error: --timeout must be positive.", file=sys.stderr)
        return 1

    raw_text = raw_input
    try:
        candidate_file = Path(raw_input)
        if candidate_file.exists() and candidate_file.is_file():
            raw_text = candidate_file.read_text(encoding="utf-8")
    except OSError:
        pass
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        print(f"Error: Invalid JSON in --models-json: {exc}", file=sys.stderr)
        return 1

    model_ids = _extract_model_ids_from_payload(payload)
    cat_arg = getattr(args, "catalog", None)
    catalog_path = Path(cat_arg) if cat_arg else (get_guards_path().parent / "model-catalog.json")
    offline = bool(getattr(args, "offline", False))
    api_url = str(getattr(args, "api_url", None) or "").strip() or DEFAULT_OPENROUTER_URL
    litellm_url = str(getattr(args, "litellm_url", None) or "").strip() or DEFAULT_LITELLM_URL

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    openrouter_index: dict[str, dict[str, Any]] | None = None
    litellm_index: dict[str, tuple[str, dict[str, Any]]] | None = None
    sources_used: list[str] = []

    updated: list[str] = []
    composite: list[str] = []
    skipped_user_confirmed: list[str] = []
    skipped_fresh: list[str] = []
    unmatched: list[str] = []

    with file_lock(catalog_path):
        catalog: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "models": {}}
        if catalog_path.exists() and catalog_path.is_file():
            cat_conflicts = check_catalog_schema(catalog_path)
            if cat_conflicts:
                print(
                    f"Error: Catalog '{catalog_path}' is not valid schema_version {SCHEMA_VERSION}: "
                    f"{cat_conflicts[0]} Run 'pm_track.py check-schema --catalog {catalog_path.as_posix()}' "
                    f"and rewrite it directly in schema_version {SCHEMA_VERSION} format.",
                    file=sys.stderr,
                )
                return 1
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        catalog["schema_version"] = SCHEMA_VERSION
        models_map: dict[str, Any] = catalog.setdefault("models", {})

        for mid in model_ids:
            existing = models_map.get(mid) if isinstance(models_map.get(mid), dict) else None
            if existing is not None:
                if existing.get("user_confirmed") is True:
                    skipped_user_confirmed.append(mid)
                    continue
                if _is_entry_fresh(existing, now_dt, max_days=30):
                    skipped_fresh.append(mid)
                    continue

            dims = _preserve_dimensions(existing)
            if mid.lower().startswith("orchestrator"):
                entry = dict(existing) if existing is not None else {}
                entry.pop("cost_tier", None)
                entry.update(
                    {
                        "vendor": "composite",
                        "pricing_note": "composite host orchestrator mode",
                        "context_window": None,
                        "supports_vision": None,
                        "dimensions": dims,
                        "sync_source": "composite_mode",
                        "synced_at": now_iso,
                    }
                )
                models_map[mid] = entry
                composite.append(mid)
                updated.append(mid)
                continue

            matched_fields: dict[str, Any] | None = None
            if not offline:
                norm_key = _normalize_model_key(mid)
                if openrouter_index is None:
                    or_data = _fetch_json_url(api_url, timeout)
                    openrouter_index = _build_openrouter_index(or_data) if or_data is not None else {}
                    if openrouter_index:
                        sources_used.append("openrouter")
                or_hit = _match_in_index(norm_key, openrouter_index)
                if isinstance(or_hit, dict):
                    matched_fields = _extract_openrouter_fields(mid, or_hit)
                else:
                    if litellm_index is None:
                        ll_data = _fetch_json_url(litellm_url, timeout)
                        litellm_index = _build_litellm_index(ll_data) if ll_data is not None else {}
                        if litellm_index:
                            sources_used.append("litellm")
                    ll_hit = _match_in_index(norm_key, litellm_index)
                    if isinstance(ll_hit, tuple):
                        matched_fields = _extract_litellm_fields(mid, ll_hit[0], ll_hit[1])

            if matched_fields is None:
                unmatched.append(mid)
                matched_fields = {
                    "vendor": infer_model_vendor(mid) or "unknown",
                    "pricing_note": "unverified",
                    "context_window": None,
                    "supports_vision": None,
                    "sync_source": "offline" if offline else "unmatched",
                }

            entry = dict(existing) if existing is not None else {}
            entry.pop("cost_tier", None)
            entry.pop("prompt_per_m", None)
            entry.pop("completion_per_m", None)
            entry.update(matched_fields)
            entry["dimensions"] = dims
            entry["synced_at"] = now_iso
            models_map[mid] = entry
            updated.append(mid)

        catalog["updated_at"] = now_iso
        atomic_write_text(catalog_path, json.dumps(catalog, indent=2, sort_keys=False) + "\n")

    print(
        json.dumps(
            {
                "catalog_path": catalog_path.as_posix(),
                "updated": updated,
                "composite": composite,
                "skipped_user_confirmed": skipped_user_confirmed,
                "skipped_fresh": skipped_fresh,
                "unmatched": unmatched,
                "sources_used": sources_used,
            },
            indent=2,
        )
    )
    return 0
