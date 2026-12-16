"""Deterministic schema_version 4 conflict detector for schedules, catalogs, and artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

from .storage import (
    SCHEMA_VERSION,
    VALID_DIMENSION_TIERS,
    VALID_SOURCE_TIERS,
    atomic_write_text,
    compute_file_sha256,
    get_guards_path,
    utc_now,
)

REQUIRED_SCHEDULE_V4_KEYS = (
    "schema_version",
    "project",
    "depth",
    "wip_limits",
    "integrity_mode",
    "vcs",
    "frozen_paths",
    "denied_paths",
    "last_milestone_seq",
    "milestones",
    "tasks",
    "workers",
    "issues",
    "metrics",
    "completion_history",
    "replan_log",
    "vendor_cooldowns",
    "request_anchor",
    "requirements",
    "sources",
    "blocked_domains",
    "archived_workers",
    "archived_reviewers",
)

_OBSOLETE_METRIC_KEYS: dict[str, str] = {
    "op": "use 'min' and 'max'",
    "target": "use 'min' and 'max'",
    "min_target": "use 'min'",
    "max_target": "use 'max'",
}

_OBSOLETE_SCHEDULE_TOP_KEYS: dict[str, str] = {
    "profile": "remove obsolete process profile field",
    "raid": "use 'issues'",
    "burnup_history": "use 'completion_history'",
    "hygiene_rules": "use 'code_rules'",
    "hygiene_baseline": "remove obsolete per-file line-limit baseline",
    "code_baseline": "remove obsolete per-file line-limit baseline",
    "wip_author": "use 'wip_limits.author'",
    "wip_review": "use 'wip_limits.review'",
}

_OBSOLETE_CODE_RULES_KEYS: dict[str, str] = {
    "max_source_lines": "remove obsolete per-file line-limit rule",
    "max_test_lines": "remove obsolete per-file line-limit rule",
}

_OBSOLETE_ANCHOR_KEYS: dict[str, str] = {
    "cumulative_rework_load": "remove obsolete rework load field",
    "peak_done_load": "remove obsolete peak done load field",
}

_OBSOLETE_TASK_KEYS: dict[str, str] = {
    "complexity": "remove obsolete task complexity field",
    "estimate_hours": "remove unused duration estimate",
    "optimistic": "remove unused duration estimate",
    "likely": "remove unused duration estimate",
    "pessimistic": "remove unused duration estimate",
    "signoffs": "use 'reviews'",
    "retired_reason": "use 'cancel_reason'",
    "reopened_at_signoff_count": "use 'reopened_at_review_count'",
    "wave": "use milestone status ('planned' or 'active')",
}

_OBSOLETE_VERIFY_KEYS: dict[str, str] = {
    "after_signoff_count": "use 'after_review_count'",
    "hygiene_check_passed": "use 'code_check_passed'",
}

_OBSOLETE_REVIEW_KEYS: dict[str, str] = {
    "verifier": "use 'reviewer'",
    "verdict": "use 'result'",
    "verifier_model": "use 'reviewer_model'",
}

_OBSOLETE_WORKER_KEYS: dict[str, str] = {
    "recall_tier": "remove obsolete recall tier field",
    "context_tier": "remove obsolete context tier field",
    "context_durability": "remove obsolete context field",
}

_OBSOLETE_CATALOG_KEYS: dict[str, str] = {
    "capability_tier": "use 'dimensions'",
    "best_roles": "use 'dimensions'",
    "avoid_roles": "use 'dimensions'",
    "context_durability": "remove obsolete context field",
    "recall_tier": "remove obsolete recall tier field",
    "cost_tier": "use numeric 'prompt_per_m' and 'completion_per_m'",
}

_OLD_PLAYBOOK_REF_RE = re.compile(r"\b([A-Za-z0-9_-]+-playbook\.md)\b", re.IGNORECASE)
_RESOURCE_LOCK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")

_OLD_PROGRESS_MARKERS: tuple[tuple[str, str], ...] = (
    ("## 3. Active-Wave Schedule", "use '## 3. Active Wave Tasks'"),
    ("## 4. Scope vs Completion Burnup", "use '## 4. Task Completion Over Time'"),
    ("## 6. RAID Register", "use '## 6. Risks, Issues, and Dead Ends'"),
    ("## 7. Verification Evidence Ledger", "use '## 7. Verification and Review Log'"),
    ("## 8. Plan Evolution Log", "use '## 8. Plan Change Log'"),
    ('title "Scope vs Done Tasks Burnup"', 'use \'title "Total vs Completed Tasks"\''),
    ("| Retired Tasks |", "use '| Replaced or Cancelled Tasks |'"),
    ("| Verifier Sign-Off |", "use '| Review Result |'"),
)


def _is_exact_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def check_schedule_schema(path: Path) -> list[str]:
    """Inspect a schedule JSON file on disk and return schema_version 4 conflicts."""
    label = path.as_posix()
    if not path.exists() or not path.is_file():
        return [f"{label}: schedule file not found."]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return [f"{label}: could not read file: {exc}"]
    except json.JSONDecodeError as exc:
        return [f"{label}: invalid JSON: {exc}"]
    if not isinstance(data, dict):
        return [f"{label}: top-level JSON value must be an object."]

    conflicts: list[str] = []
    ver = data.get("schema_version")
    if not _is_exact_int(ver) or ver != SCHEMA_VERSION:
        conflicts.append(
            f"{label}: schema_version is {ver!r}, expected {SCHEMA_VERSION}."
        )

    for req_key in REQUIRED_SCHEDULE_V4_KEYS:
        if req_key not in data:
            conflicts.append(f"{label}: missing required top-level key '{req_key}'.")

    wip = data.get("wip_limits")
    if "wip_limits" in data:
        if not isinstance(wip, dict):
            conflicts.append(f"{label}: 'wip_limits' must be an object with 'author' and 'review'.")
        else:
            for wk in ("author", "review"):
                wv = wip.get(wk)
                if not _is_exact_int(wv) or wv < 0:
                    conflicts.append(
                        f"{label}: 'wip_limits.{wk}' must be a non-negative integer."
                    )

    for old_key, hint in _OBSOLETE_SCHEDULE_TOP_KEYS.items():
        if old_key in data:
            conflicts.append(
                f"{label}: obsolete top-level key '{old_key}' ({hint})."
            )

    code_rules = data.get("code_rules")
    if isinstance(code_rules, dict):
        for old_key, hint in _OBSOLETE_CODE_RULES_KEYS.items():
            if old_key in code_rules:
                conflicts.append(
                    f"{label}: code_rules.{old_key}: obsolete key ({hint})."
                )

    if "project_overhead" in data and not isinstance(data.get("project_overhead"), dict):
        conflicts.append(f"{label}: 'project_overhead' must be an object.")

    if "request_anchor" in data:
        anchor = data.get("request_anchor")
        if not isinstance(anchor, dict):
            conflicts.append(f"{label}: 'request_anchor' must be an object.")
        else:
            for old_key, hint in _OBSOLETE_ANCHOR_KEYS.items():
                if old_key in anchor:
                    conflicts.append(
                        f"{label}: request_anchor.{old_key}: obsolete key ({hint})."
                    )
            for bkey in ("locked", "provisional"):
                if bkey not in anchor or not isinstance(anchor.get(bkey), bool):
                    conflicts.append(
                        f"{label}: request_anchor.{bkey} must be a boolean."
                    )
            if "core_goal" not in anchor or not isinstance(anchor.get("core_goal"), str):
                conflicts.append(f"{label}: request_anchor.core_goal must be a string.")
            bm = anchor.get("baseline_must")
            if (
                "baseline_must" not in anchor
                or not isinstance(bm, list)
                or any(not isinstance(item, str) for item in bm)
            ):
                conflicts.append(
                    f"{label}: request_anchor.baseline_must must be a list of strings (dicts are rejected in schema_version {SCHEMA_VERSION})."
                )
            gh = anchor.get("goal_history")
            if (
                "goal_history" not in anchor
                or not isinstance(gh, list)
                or any(not isinstance(item, dict) for item in gh)
            ):
                conflicts.append(
                    f"{label}: request_anchor.goal_history must be a list of objects."
                )

    if "metrics" in data:
        metrics = data.get("metrics")
        if not isinstance(metrics, dict):
            conflicts.append(f"{label}: 'metrics' must be an object.")
        else:
            for mkey in sorted(metrics):
                mentry = metrics[mkey]
                if not isinstance(mentry, dict):
                    conflicts.append(f"{label}: metrics.{mkey} must be an object.")
                    continue
                for old_key, hint in _OBSOLETE_METRIC_KEYS.items():
                    if old_key in mentry:
                        conflicts.append(
                            f"{label}: metrics.{mkey}.{old_key}: obsolete key ({hint})."
                        )
                for skey in ("name", "unit", "updated_at"):
                    if skey not in mentry or not isinstance(mentry.get(skey), str):
                        conflicts.append(
                            f"{label}: metrics.{mkey}.{skey} must be a string."
                        )
                has_min = "min" in mentry
                has_max = "max" in mentry
                min_v = mentry.get("min")
                max_v = mentry.get("max")
                min_ok = has_min and (min_v is None or _is_number(min_v))
                max_ok = has_max and (max_v is None or _is_number(max_v))
                if not min_ok:
                    conflicts.append(
                        f"{label}: metrics.{mkey}.min must be a number or null."
                    )
                if not max_ok:
                    conflicts.append(
                        f"{label}: metrics.{mkey}.max must be a number or null."
                    )
                if min_ok and max_ok:
                    if min_v is None and max_v is None:
                        conflicts.append(
                            f"{label}: metrics.{mkey} must specify at least one non-null 'min' or 'max' bound."
                        )
                    elif min_v is not None and max_v is not None and float(min_v) > float(max_v):
                        conflicts.append(
                            f"{label}: metrics.{mkey}.min ({min_v}) must be <= max ({max_v})."
                        )

    tasks = data.get("tasks")
    if isinstance(tasks, dict):
        for tid in sorted(tasks):
            task = tasks[tid]
            if not isinstance(task, dict):
                conflicts.append(f"{label}: tasks.{tid} must be an object.")
                continue
            if task.get("status") == "superseded":
                conflicts.append(
                    f"{label}: tasks.{tid}.status is 'superseded' (use 'replaced' or 'cancelled')."
                )
            if "awaiting_user_decision" in task and not isinstance(
                task.get("awaiting_user_decision"), bool
            ):
                conflicts.append(
                    f"{label}: tasks.{tid}.awaiting_user_decision must be a boolean."
                )
            if "resource_lock" in task:
                rl = task.get("resource_lock")
                if rl is not None and (not isinstance(rl, str) or not _RESOURCE_LOCK_RE.match(rl)):
                    conflicts.append(
                        f"{label}: tasks.{tid}.resource_lock must be null or match ^[A-Za-z0-9][A-Za-z0-9_-]{{0,31}}$."
                    )
            if "cost" in task and not isinstance(task.get("cost"), dict):
                conflicts.append(
                    f"{label}: tasks.{tid}.cost must be an object."
                )
            for old_key, hint in _OBSOLETE_TASK_KEYS.items():
                if old_key in task:
                    conflicts.append(
                        f"{label}: tasks.{tid}.{old_key}: obsolete key ({hint})."
                    )
            verifs = task.get("verifications")
            if isinstance(verifs, list):
                for idx, v in enumerate(verifs):
                    if not isinstance(v, dict):
                        continue
                    for old_key, hint in _OBSOLETE_VERIFY_KEYS.items():
                        if old_key in v:
                            conflicts.append(
                                f"{label}: tasks.{tid}.verifications[{idx}].{old_key}: obsolete key ({hint})."
                            )
            for list_key in ("reviews", "signoffs"):
                revs = task.get(list_key)
                if isinstance(revs, list):
                    for idx, rev in enumerate(revs):
                        if not isinstance(rev, dict):
                            continue
                        for old_key, hint in _OBSOLETE_REVIEW_KEYS.items():
                            if old_key in rev:
                                conflicts.append(
                                    f"{label}: tasks.{tid}.{list_key}[{idx}].{old_key}: obsolete key ({hint})."
                                )

    workers = data.get("workers")
    if isinstance(workers, dict):
        for wname in sorted(workers):
            worker = workers[wname]
            if not isinstance(worker, dict):
                conflicts.append(f"{label}: workers.{wname} must be an object.")
                continue
            for old_key, hint in _OBSOLETE_WORKER_KEYS.items():
                if old_key in worker:
                    conflicts.append(
                        f"{label}: workers.{wname}.{old_key}: obsolete key ({hint})."
                    )

    milestones = data.get("milestones")
    if isinstance(milestones, dict):
        for mid in sorted(milestones):
            ms = milestones[mid]
            if not isinstance(ms, dict):
                conflicts.append(f"{label}: milestones.{mid} must be an object.")
                continue
            if str(ms.get("status") or "").strip().lower() == "completed":
                conflicts.append(
                    f"{label}: milestones.{mid}.status is 'completed' (use 'closed')."
                )
            if "orchestration_overhead" in ms and not isinstance(
                ms.get("orchestration_overhead"), dict
            ):
                conflicts.append(
                    f"{label}: milestones.{mid}.orchestration_overhead must be an object."
                )

    requirements = data.get("requirements")
    if isinstance(requirements, dict):
        for rid in sorted(requirements):
            req = requirements[rid]
            if not isinstance(req, dict):
                conflicts.append(f"{label}: requirements.{rid} must be an object.")
                continue
            rkind = str(req.get("kind") or "").strip().lower()
            if rkind in ("should", "could"):
                conflicts.append(
                    f"{label}: requirements.{rid}.kind is {req.get('kind')!r} (use 'optional')."
                )

    issues = data.get("issues")
    if isinstance(issues, dict):
        for iid in sorted(issues):
            issue = issues[iid]
            if not isinstance(issue, dict):
                conflicts.append(f"{label}: issues.{iid} must be an object.")
                continue
            if "severity" in issue:
                conflicts.append(
                    f"{label}: issues.{iid}.severity: obsolete key (use boolean 'blocking')."
                )
            if "blocking" in issue and not isinstance(issue.get("blocking"), bool):
                conflicts.append(
                    f"{label}: issues.{iid}.blocking must be a boolean."
                )

    return conflicts


def check_catalog_schema(path: Path) -> list[str]:
    """Inspect a model-catalog.json file on disk and return schema_version 4 conflicts."""
    label = path.as_posix()
    if not path.exists() or not path.is_file():
        return [f"{label}: catalog file not found."]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return [f"{label}: could not read file: {exc}"]
    except json.JSONDecodeError as exc:
        return [f"{label}: invalid JSON: {exc}"]
    if not isinstance(data, dict):
        return [f"{label}: top-level JSON value must be an object."]

    conflicts: list[str] = []
    ver = data.get("schema_version")
    if not _is_exact_int(ver) or ver != SCHEMA_VERSION:
        conflicts.append(
            f"{label}: schema_version is {ver!r}, expected {SCHEMA_VERSION}."
        )

    models = data.get("models")
    if not isinstance(models, dict):
        conflicts.append(f"{label}: missing or non-object 'models' field.")
        return conflicts

    for mid in sorted(models):
        entry = models[mid]
        if not isinstance(entry, dict):
            conflicts.append(f"{label}: models.{mid} must be an object.")
            continue
        for old_key, hint in _OBSOLETE_CATALOG_KEYS.items():
            if old_key in entry:
                conflicts.append(
                    f"{label}: models.{mid}.{old_key}: obsolete key ({hint})."
                )

        if "supports_vision" not in entry:
            conflicts.append(
                f"{label}: models.{mid}: missing required key 'supports_vision' (bool or null)."
            )
        else:
            vis = entry.get("supports_vision")
            if vis is not None and not isinstance(vis, bool):
                conflicts.append(
                    f"{label}: models.{mid}.supports_vision must be a boolean or null."
                )

        dims = entry.get("dimensions")
        if not isinstance(dims, dict):
            conflicts.append(
                f"{label}: models.{mid}: missing required 'dimensions' object."
            )
        else:
            if "context_durability" in dims:
                conflicts.append(
                    f"{label}: models.{mid}.dimensions.context_durability: obsolete key (remove obsolete field)."
                )
            for dk in ("planning_and_precision", "agentic_coding", "critique_discipline"):
                if dk not in dims:
                    conflicts.append(
                        f"{label}: models.{mid}.dimensions: missing required key '{dk}'."
                    )
                else:
                    dv = str(dims.get(dk) or "").strip().lower()
                    if dv not in VALID_DIMENSION_TIERS:
                        conflicts.append(
                            f"{label}: models.{mid}.dimensions.{dk} has invalid value {dims.get(dk)!r}."
                        )

        if "source_tier" in entry:
            st = entry.get("source_tier")
            if not _is_exact_int(st) or st not in VALID_SOURCE_TIERS:
                conflicts.append(
                    f"{label}: models.{mid}.source_tier has invalid value {st!r} (expected 1, 2, or 3)."
                )

        for rate_key in ("prompt_per_m", "completion_per_m", "cache_read_per_m"):
            if rate_key in entry and entry.get(rate_key) is not None:
                rv = entry.get(rate_key)
                if (
                    isinstance(rv, bool)
                    or not isinstance(rv, (int, float))
                    or not math.isfinite(float(rv))
                    or float(rv) < 0.0
                ):
                    conflicts.append(
                        f"{label}: models.{mid}.{rate_key} must be a non-negative finite number or null."
                    )

        local_stats = entry.get("local_stats")
        if isinstance(local_stats, dict):
            if "by_complexity" in local_stats:
                conflicts.append(
                    f"{label}: models.{mid}.local_stats.by_complexity: obsolete key (remove obsolete complexity breakdown)."
                )
            by_proj = local_stats.get("by_project")
            if isinstance(by_proj, dict):
                if "_legacy" in by_proj:
                    conflicts.append(
                        f"{label}: models.{mid}.local_stats.by_project._legacy: obsolete legacy stats bucket."
                    )
                for pkey, pval in sorted(by_proj.items()):
                    if isinstance(pval, dict) and "by_complexity" in pval:
                        conflicts.append(
                            f"{label}: models.{mid}.local_stats.by_project.{pkey}.by_complexity: obsolete key."
                        )

    return conflicts


def check_artifact_dir_schema(artifact_dir: Path) -> list[str]:
    """Inspect an artifact directory for stale guide references and old PROGRESS.md headings."""
    label = artifact_dir.as_posix()
    if not artifact_dir.exists() or not artifact_dir.is_dir():
        return [f"{label}: artifact directory not found."]

    conflicts: list[str] = []
    briefs_dir = artifact_dir / "briefs"
    if briefs_dir.is_dir():
        for md_file in sorted(briefs_dir.glob("*.md"), key=lambda p: p.name):
            if not md_file.is_file():
                continue
            try:
                text = md_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            seen_refs: set[str] = set()
            for match in _OLD_PLAYBOOK_REF_RE.finditer(text):
                ref = match.group(1)
                if ref not in seen_refs:
                    seen_refs.add(ref)
                    conflicts.append(
                        f"{md_file.as_posix()}: stale reference '{ref}' (update to '*-guide.md')."
                    )

    progress_path = artifact_dir / "PROGRESS.md"
    if progress_path.is_file():
        try:
            progress_text = progress_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            progress_text = ""
        for marker, hint in _OLD_PROGRESS_MARKERS:
            if marker in progress_text:
                conflicts.append(
                    f"{progress_path.as_posix()}: obsolete legacy heading or label {marker!r} ({hint})."
                )

    return conflicts


def _target_schema_summary() -> str:
    return (
        "Target schema_version 4 structure:\n"
        "  - schedule.json: schema_version=4, project, depth, wip_limits={author, review}, "
        "integrity_mode, vcs, frozen_paths, denied_paths, last_milestone_seq, milestones, tasks, "
        "workers, issues, metrics, completion_history, replan_log, vendor_cooldowns, request_anchor, "
        "requirements, sources, blocked_domains, archived_workers, archived_reviewers "
        "(optional: ssh_host, repo_dir, code_rules, vendor_quotas, isolated_sessions).\n"
        "  - request_anchor: locked (bool), provisional (bool), core_goal (str), "
        "baseline_must (list[str]), goal_history (list[dict]).\n"
        "  - metric entries: name (str), min (float|int|null), max (float|int|null), "
        "unit (str), updated_at (str); at least one of min or max non-null with min <= max.\n"
        "  - task entries: id, milestone, title, owner_worker, files, deps, kind "
        "(feature|bugfix|refactor|spike|test|benchmark), competitive_group, "
        "status (todo|in_progress|in_review|done|blocked|replaced|cancelled), "
        "needs_arch_challenge, awaiting_user_decision (optional bool), challenge_reviews, "
        "require_adversarial, require_cold_review, "
        "commit, verifications (with after_review_count, owner_model, code_check_passed, adversarial, probe_kind), "
        "reviews (with reviewer, result, review_file, round, timestamp, reviewer_model, author_model), "
        "rejection_rounds, created_at, updated_at.\n"
        "  - issue entries: id, kind (risk|assumption|issue|dependency|dead_end), blocking (bool), "
        "title, owner, milestone, scope, sources, status, resolution, created_at, closed_at.\n"
        "  - requirement entries: id, kind (must|optional|wont), title, status (active|dropped), sources.\n"
        "  - milestone entries: id, title, active, status (planned|active|closed|dropped).\n"
        "  - model-catalog.json: schema_version=4, models.<id>.supports_vision (bool|null), "
        "models.<id>.dimensions={planning_and_precision, agentic_coding, critique_discipline}.\n"
        "Rewrite any conflicting file cleanly in schema_version 4 format, then re-run 'pm_track.py check-schema'."
    )


def cmd_check_schema(args: argparse.Namespace, state_path: Path) -> int:
    """Inspect schedule.json, model-catalog.json, and artifact files for schema_version 4 conflicts."""
    conflicts: list[str] = []
    no_schedule = bool(getattr(args, "no_schedule", False))
    cat_arg = getattr(args, "catalog", None)
    art_arg = getattr(args, "artifact_dir", None)
    explicit_file = hasattr(args, "sub_file") or (getattr(args, "file", "schedule.json") != "schedule.json")

    if not no_schedule:
        if not explicit_file and not state_path.exists() and (cat_arg or art_arg):
            pass
        else:
            conflicts.extend(check_schedule_schema(state_path))

    if cat_arg:
        cat_path = Path(str(cat_arg))
        if cat_path.exists():
            conflicts.extend(check_catalog_schema(cat_path))

    if art_arg:
        art_path = Path(str(art_arg))
        if art_path.exists():
            conflicts.extend(check_artifact_dir_schema(art_path))

    if not conflicts:
        print(f"OK: schema_version {SCHEMA_VERSION} check passed.")
        return 0

    print(
        f"Schema check failed with {len(conflicts)} conflict(s):",
        file=sys.stderr,
    )
    for item in conflicts:
        print(f"  - {item}", file=sys.stderr)
    print("", file=sys.stderr)
    print(_target_schema_summary(), file=sys.stderr)
    return 1


_VERIFY_HOOKS_REQUIRED_TOOLS = (
    "invoke_subagent",
    "call_mcp_tool",
    "swarm",
    "write_file",
    "run_command",
)


def _run_hook_probe(
    name: str,
    shell_cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    event: dict[str, Any],
    expected: str,
    required_reason_substr: str | None = None,
) -> dict[str, Any]:
    """Execute one isolated hooks.json subprocess probe and return a structured result."""
    try:
        proc = subprocess.run(
            shell_cmd,
            cwd=str(cwd),
            input=json.dumps(event),
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "name": name,
            "expected": expected,
            "actual": None,
            "exit_code": 1,
            "passed": False,
            "reason": None,
            "error": str(exc),
        }
    actual: str | None = None
    reason: str | None = None
    parse_err = ""
    try:
        parsed = json.loads(proc.stdout)
        if isinstance(parsed, dict):
            actual = parsed.get("decision")
            reason = parsed.get("reason")
    except json.JSONDecodeError as exc:
        parse_err = f"invalid stdout JSON: {exc}"
    reason_ok = True
    if required_reason_substr is not None:
        reason_ok = (
            isinstance(reason, str)
            and bool(reason.strip())
            and (required_reason_substr in reason)
        )
    ok = proc.returncode == 0 and actual == expected and not parse_err and reason_ok
    result: dict[str, Any] = {
        "name": name,
        "expected": expected,
        "actual": actual,
        "exit_code": int(proc.returncode),
        "passed": ok,
        "reason": reason,
    }
    if parse_err:
        result["error"] = parse_err
    elif not reason_ok:
        result["error"] = f"reason missing expected substring {required_reason_substr!r}"
    if proc.stderr.strip():
        result["stderr"] = proc.stderr.strip()
    return result


_VERIFY_HOOKS_CACHE_TTL_SEC = 86400.0


def _pop_env_ci(env: dict[str, str], key: str) -> None:
    if sys.platform == "win32":
        target = key.lower()
        for k in [k for k in env if k.lower() == target]:
            env.pop(k, None)
    else:
        env.pop(key, None)


def _set_env_ci(env: dict[str, str], key: str, value: str) -> None:
    _pop_env_ci(env, key)
    env[key] = value


def _inspect_python_path_cache(guards_dir: Path) -> dict[str, Any] | None:
    """Return resolved target and mtime metadata for python-path.txt if present."""
    py_path_file = guards_dir / "python-path.txt"
    if not py_path_file.is_file():
        return None
    try:
        pf_stat = py_path_file.stat()
        first_line = ""
        for line in py_path_file.read_text(encoding="utf-8", errors="replace").splitlines():
            cleaned = line.strip()
            if cleaned:
                first_line = cleaned
                break
    except OSError:
        return {"file": py_path_file.as_posix(), "readable": False}
    target_info: dict[str, Any] = {"raw": first_line}
    if first_line:
        try:
            resolved_target = Path(first_line).resolve()
            t_stat = resolved_target.stat()
            target_info["resolved"] = resolved_target.as_posix()
            target_info["mtime_ns"] = t_stat.st_mtime_ns
            target_info["size"] = t_stat.st_size
        except OSError:
            target_info["exists"] = False
    return {
        "file": py_path_file.as_posix(),
        "mtime_ns": pf_stat.st_mtime_ns,
        "target": target_info,
    }


def _compute_verify_hooks_fingerprint(hooks_file: Path) -> str:
    """Compute a SHA-256 environment and file fingerprint for verify-hooks caching."""
    root = hooks_file.parent
    py_bins: dict[str, Any] = {}
    for cand in ("python", "python3", "py"):
        located = shutil.which(cand)
        if not located:
            py_bins[cand] = None
            continue
        try:
            resolved = Path(located).resolve()
            st = resolved.stat()
            py_bins[cand] = {
                "resolved": resolved.as_posix(),
                "mtime_ns": st.st_mtime_ns,
                "size": st.st_size,
            }
        except OSError:
            py_bins[cand] = {"resolved": located}
    scripts_dir = root / "skills" / "swarm-teamwork" / "scripts"
    guard_file = scripts_dir / "swarm_guard.py"
    guard_policy_file = scripts_dir / "pm_track_lib" / "guard_policy.py"
    run_cmd_file = scripts_dir / "run_guard.cmd"
    run_sh_file = scripts_dir / "run_guard.sh"
    storage_file = scripts_dir / "pm_track_lib" / "storage.py"
    payload = {
        "hooks_sha256": compute_file_sha256(hooks_file) if hooks_file.is_file() else None,
        "swarm_guard_sha256": compute_file_sha256(guard_file) if guard_file.is_file() else None,
        "guard_policy_sha256": compute_file_sha256(guard_policy_file) if guard_policy_file.is_file() else None,
        "run_guard_cmd_sha256": compute_file_sha256(run_cmd_file) if run_cmd_file.is_file() else None,
        "run_guard_sh_sha256": compute_file_sha256(run_sh_file) if run_sh_file.is_file() else None,
        "storage_sha256": compute_file_sha256(storage_file) if storage_file.is_file() else None,
        "python_path_cache": _inspect_python_path_cache(get_guards_path().parent),
        "platform": sys.platform,
        "conda_prefix": os.environ.get("CONDA_PREFIX", ""),
        "python_bins": py_bins,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def cmd_verify_hooks(args: argparse.Namespace, state_path: Path) -> int:
    """Verify hooks.json matcher and PreToolUse command against five isolated probe payloads."""
    del state_path
    use_cache = bool(getattr(args, "use_cache", False))
    raw_plugin_dir = getattr(args, "plugin_dir", None)
    if raw_plugin_dir and str(raw_plugin_dir).strip():
        hooks_file = (Path(str(raw_plugin_dir).strip()) / "hooks.json").resolve()
    else:
        hooks_file = (Path(__file__).resolve().parents[4] / "hooks.json").resolve()

    if not hooks_file.is_file():
        print(
            json.dumps(
                {
                    "passed": False,
                    "hooks_file": hooks_file.as_posix(),
                    "error": "hooks.json not found.",
                    "probes": [],
                },
                indent=2,
            )
        )
        return 1

    guards_dir = get_guards_path().parent
    cache_path = guards_dir / "verify-hooks-cache.json"
    fp = _compute_verify_hooks_fingerprint(hooks_file)
    if use_cache and cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cached = None
        if isinstance(cached, dict) and cached.get("fingerprint") == fp and cached.get("passed") is True:
            checked_epoch = cached.get("checked_epoch")
            err_log_live = guards_dir / "hook-errors.log"
            live_errors_empty = (not err_log_live.exists()) or (err_log_live.stat().st_size == 0)
            if (
                live_errors_empty
                and isinstance(checked_epoch, (int, float))
                and not isinstance(checked_epoch, bool)
                and 0.0 <= (time.time() - float(checked_epoch)) < _VERIFY_HOOKS_CACHE_TTL_SEC
            ):
                print(
                    json.dumps(
                        {
                            "passed": True,
                            "cached": True,
                            "hooks_file": hooks_file.as_posix(),
                            "fingerprint": fp[:16],
                        },
                        indent=2,
                    )
                )
                return 0

    try:
        raw_hooks = json.loads(hooks_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(
            json.dumps(
                {
                    "passed": False,
                    "hooks_file": hooks_file.as_posix(),
                    "error": f"Failed to parse hooks.json: {exc}",
                    "probes": [],
                },
                indent=2,
            )
        )
        return 1

    entry: dict[str, Any] | None = None
    if isinstance(raw_hooks, dict):
        for val in raw_hooks.values():
            if isinstance(val, dict) and isinstance(val.get("PreToolUse"), list) and val["PreToolUse"]:
                cand = val["PreToolUse"][0]
                if isinstance(cand, dict):
                    entry = cand
                    break

    matcher = str(entry.get("matcher") or "").strip() if isinstance(entry, dict) else ""
    hooks_list = entry.get("hooks") if isinstance(entry, dict) and isinstance(entry.get("hooks"), list) else []
    command = (
        str(hooks_list[0].get("command") or "").strip()
        if hooks_list and isinstance(hooks_list[0], dict)
        else ""
    )
    if not matcher or not command:
        print(
            json.dumps(
                {
                    "passed": False,
                    "hooks_file": hooks_file.as_posix(),
                    "error": "hooks.json is missing a PreToolUse matcher or command.",
                    "probes": [],
                },
                indent=2,
            )
        )
        return 1

    missing_tools: list[str] = []
    try:
        matcher_re = re.compile(f"^(?:{matcher})$")
        for tool in _VERIFY_HOOKS_REQUIRED_TOOLS:
            if matcher_re.match(tool) is None:
                missing_tools.append(tool)
    except re.error:
        missing_tools = list(_VERIFY_HOOKS_REQUIRED_TOOLS)
    matcher_ok = len(missing_tools) == 0

    shell_cmd = ["cmd", "/c", command] if sys.platform == "win32" else ["sh", "-c", command]
    probes: list[dict[str, Any]] = []
    errors_empty = True

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir).resolve()
        guards_path = tmp / "runtime-guards.json"
        env = dict(os.environ)
        _set_env_ci(env, "SWARM_TEAMWORK_GUARDS_PATH", str(guards_path))
        _set_env_ci(env, "PYTHONDONTWRITEBYTECODE", "1")

        idle_dir = tmp / "idle"
        idle_dir.mkdir(parents=True, exist_ok=True)
        probes.append(
            _run_hook_probe(
                "idle_allow",
                shell_cmd,
                hooks_file.parent,
                env,
                {
                    "toolCall": {"name": "write_file", "args": {"Path": str(idle_dir / "note.txt")}},
                    "conversationId": "conv-idle",
                    "cwd": str(idle_dir),
                    "artifactDirectoryPath": str(idle_dir),
                },
                "allow",
            )
        )

        sched_path = tmp / "schedule.json"
        sched_path.write_text(json.dumps({"schema_version": SCHEMA_VERSION}), encoding="utf-8")
        repo_dir = tmp / "repo"
        (repo_dir / "src").mkdir(parents=True, exist_ok=True)
        guards_payload = {
            "schema_version": SCHEMA_VERSION,
            "schedules": {
                sched_path.as_posix(): {
                    "initialized": True,
                    "request_locked": True,
                    "updated_at": "2099-01-01T00:00:00Z",
                    "repo_dir": repo_dir.as_posix(),
                    "vcs": "git",
                    "frozen_paths": [],
                    "denied_paths": [],
                    "task_owners": {"T1": "impl-probe"},
                    "in_progress_owners": ["impl-probe"],
                    "vendor_cooldowns": {},
                    "paused_until": None,
                    "paused_reason": None,
                    "isolated_sessions": {},
                    "worker_guards": {
                        "impl-probe": {
                            "worker_name": "impl-probe",
                            "conversation_id": "conv-impl-probe",
                            "role": "implementer",
                            "tier": 2,
                            "parent": "coordinator",
                            "model": "",
                            "workspace": "share",
                            "repo_dir": repo_dir.as_posix(),
                            "artifact_dir": tmp.as_posix(),
                            "assigned_tasks": ["T1"],
                            "allowed_write_scopes": ["src/a.py"],
                            "allowed_read_paths": [],
                            "allowed_write_paths": [],
                            "denied_read_paths": [],
                            "isolated_review": False,
                        },
                        "orch-m1": {
                            "worker_name": "orch-m1",
                            "conversation_id": "conv-orch-m1",
                            "role": "orch-m1",
                            "tier": 1,
                            "parent": "coordinator",
                            "model": "",
                            "workspace": "inherit",
                            "repo_dir": repo_dir.as_posix(),
                            "artifact_dir": tmp.as_posix(),
                            "assigned_tasks": [],
                            "allowed_write_scopes": [],
                            "allowed_read_paths": [],
                            "allowed_write_paths": [],
                            "denied_read_paths": [],
                            "isolated_review": False,
                        },
                    },
                }
            },
        }
        guards_path.write_text(json.dumps(guards_payload, indent=2), encoding="utf-8")

        probes.append(
            _run_hook_probe(
                "leaf_out_of_scope_deny",
                shell_cmd,
                hooks_file.parent,
                env,
                {
                    "toolCall": {"name": "write_file", "args": {"Path": str(repo_dir / "src" / "b.py")}},
                    "conversationId": "conv-impl-probe",
                    "cwd": str(repo_dir),
                    "artifactDirectoryPath": str(tmp),
                },
                "deny",
            )
        )

        probes.append(
            _run_hook_probe(
                "wave_lead_request_md_deny",
                shell_cmd,
                hooks_file.parent,
                env,
                {
                    "toolCall": {"name": "write_file", "args": {"Path": str(tmp / "REQUEST.md")}},
                    "conversationId": "conv-orch-m1",
                    "cwd": str(repo_dir),
                    "artifactDirectoryPath": str(tmp),
                },
                "deny",
            )
        )

        unreg_tr = tmp / "unreg.jsonl"
        unreg_tr.write_text(
            json.dumps(
                {
                    "role": "user",
                    "content": "You have just started. Your assignment (recorded on the board as #99 for @unreg-worker):\nWork.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        probes.append(
            _run_hook_probe(
                "unregistered_worker_deny",
                shell_cmd,
                hooks_file.parent,
                env,
                {
                    "toolCall": {"name": "write_file", "args": {"Path": str(repo_dir / "src" / "a.py")}},
                    "conversationId": "conv-unreg",
                    "transcriptPath": str(unreg_tr),
                    "cwd": str(repo_dir),
                    "artifactDirectoryPath": str(tmp),
                },
                "deny",
            )
        )

        missing_dir = tmp / "missing_python"
        missing_dir.mkdir(parents=True, exist_ok=True)
        env_miss = dict(os.environ)
        _pop_env_ci(env_miss, "SWARM_TEAMWORK_PYTHON")
        for env_key in (
            "PATH",
            "HOME",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "ProgramFiles",
            "ProgramData",
            "SWARM_TEAMWORK_SYSROOT",
        ):
            _set_env_ci(env_miss, env_key, str(missing_dir))
        _set_env_ci(env_miss, "SWARM_TEAMWORK_GUARDS_PATH", str(missing_dir / "runtime-guards.json"))
        _set_env_ci(env_miss, "PYTHONDONTWRITEBYTECODE", "1")
        if sys.platform == "win32":
            cmd_exe = os.environ.get("COMSPEC") or shutil.which("cmd") or "cmd"
            missing_cmd = [
                cmd_exe,
                "/c",
                str(hooks_file.parent / "skills" / "swarm-teamwork" / "scripts" / "run_guard.cmd"),
            ]
        else:
            sh_exe = shutil.which("sh") or "/bin/sh"
            missing_cmd = [sh_exe, "skills/swarm-teamwork/scripts/run_guard.sh"]
        probes.append(
            _run_hook_probe(
                "missing_python_fail_closed",
                missing_cmd,
                hooks_file.parent,
                env_miss,
                {
                    "toolCall": {
                        "name": "swarm",
                        "args": {"action": "add", "name": "probe-w1", "brief": "Probe."},
                    },
                    "conversationId": "conv-missing-py",
                    "cwd": str(missing_dir),
                    "artifactDirectoryPath": str(missing_dir),
                },
                "deny",
                required_reason_substr="Python 3.10+",
            )
        )

        err_log = tmp / "hook-errors.log"
        missing_err_log = missing_dir / "hook-errors.log"
        errors_empty = (
            ((not err_log.exists()) or (err_log.stat().st_size == 0))
            and ((not missing_err_log.exists()) or (missing_err_log.stat().st_size == 0))
        )

    all_passed = matcher_ok and errors_empty and all(p["passed"] for p in probes)
    if all_passed and errors_empty:
        cache_payload = {
            "schema_version": SCHEMA_VERSION,
            "fingerprint": fp,
            "passed": True,
            "checked_at": utc_now(),
            "checked_epoch": time.time(),
        }
        try:
            atomic_write_text(cache_path, json.dumps(cache_payload, indent=2) + "\n")
        except OSError:
            pass
    report: dict[str, Any] = {
        "passed": all_passed,
        "cached": False,
        "hooks_file": hooks_file.as_posix(),
        "fingerprint": fp[:16],
        "matcher_ok": matcher_ok,
        "hook_errors_empty": errors_empty,
        "probes": probes,
    }
    if missing_tools:
        report["missing_matcher_tools"] = missing_tools
    print(json.dumps(report, indent=2))
    return 0 if all_passed else 1
