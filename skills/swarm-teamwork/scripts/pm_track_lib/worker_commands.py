"""Worker lifecycle, model switching, vendor cooldowns, quota checks, and isolated review staging."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys
from typing import Any

from .cost_telemetry import refresh_schedule_cost_snapshots
from .storage import (
    _remove_worker_isolated_sessions, append_replan_log, atomic_write_text, err_exit as _err,
    file_lock, infer_model_vendor, is_cooldown_active, is_strictly_within, is_task_inactive,
    is_unsafe_root_dir, is_valid_worker_name, load_local_catalog_models, load_schedule,
    parse_cooldown_expiry, parse_csv_list, resolve_model_dimensions, sanitize_filename_part,
    save_schedule, sync_runtime_guards, utc_now,
)

ISOLATED_DISALLOWED_EXTS = {
    ".py", ".pyc", ".cpp", ".cc", ".c", ".h", ".hpp", ".rs", ".go", ".ts", ".tsx",
    ".js", ".jsx", ".java", ".cs", ".glsl", ".vert", ".frag", ".comp", ".hlsl",
    ".sh", ".ps1", ".bat", ".cmake", ".patch", ".diff", ".log", ".jsonl",
}

ISOLATED_DISALLOWED_FILENAMES = {
    "cmakelists.txt", "makefile", "schedule.json", "progress.md",
    "contracts.md", "decisions.md", "plan.md", "request.md",
}

_VISUAL_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg",
    ".mp4", ".webm", ".mov", ".mkv", ".avi",
}
_KNOWN_VENDORS = {"anthropic", "google", "openai", "qwen", "deepseek"}


def _has_visual_artifacts(paths: list[str]) -> bool:
    """Return True if any path or directory under paths contains a visual image or video file."""
    for raw in paths:
        p = Path(raw)
        if p.suffix.lower() in _VISUAL_EXTS:
            return True
        try:
            if p.exists() and p.is_dir():
                for child in p.rglob("*"):
                    if child.is_file() and child.suffix.lower() in _VISUAL_EXTS:
                        return True
        except OSError:
            continue
    return False


def _bundled_verifier_guide_path() -> str | None:
    """Return resolved POSIX path to bundled verifier-guide.md if present."""
    candidate = Path(__file__).resolve().parents[2] / "references" / "verifier-guide.md"
    if candidate.exists() and candidate.is_file():
        return candidate.resolve().as_posix()
    return None


def _bundled_technical_writing_guide_path() -> str | None:
    """Return resolved POSIX path to bundled technical-writing-guide.md if present."""
    candidate = Path(__file__).resolve().parents[2] / "references" / "technical-writing-guide.md"
    if candidate.exists() and candidate.is_file():
        return candidate.resolve().as_posix()
    return None


def _bundled_isolated_review_guides() -> list[str]:
    """Return resolved POSIX paths to bundled guides allowed in isolated reviews."""
    guides: list[str] = []
    for path_str in (_bundled_verifier_guide_path(), _bundled_technical_writing_guide_path()):
        if path_str and path_str not in guides:
            guides.append(path_str)
    locales_dir = Path(__file__).resolve().parents[2] / "locales"
    if locales_dir.is_dir():
        for guide_name in ("verifier-guide.md", "technical-writing-guide.md"):
            for cand in sorted(locales_dir.glob(f"*/references/{guide_name}")):
                if cand.is_file():
                    resolved = cand.resolve().as_posix()
                    if resolved not in guides:
                        guides.append(resolved)
    return guides


def _merge_unique_paths(*groups: list[str]) -> list[str]:
    """Resolve and deduplicate path lists while preserving order."""
    merged: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for raw in group:
            cleaned = str(raw or "").strip()
            if not cleaned:
                continue
            try:
                resolved = Path(cleaned).resolve().as_posix()
            except OSError:
                resolved = cleaned
            if resolved not in seen:
                seen.add(resolved)
                merged.append(resolved)
    return merged


def _check_active_vendor_cooldown(
    data: dict[str, Any], model_id: str, catalog_models: dict[str, Any] | None = None
) -> tuple[str, str] | None:
    """Return (vendor, until_desc) if model_id's vendor is currently in cooldown."""
    cat = catalog_models if catalog_models is not None else load_local_catalog_models()
    vendor = infer_model_vendor(model_id, cat)
    cooldowns = data.get("vendor_cooldowns", {})
    if vendor and isinstance(cooldowns, dict) and vendor in cooldowns:
        cd_entry = cooldowns[vendor]
        if is_cooldown_active(cd_entry):
            until_desc = str(cd_entry.get("expires_at") or cd_entry.get("until") or "unknown")
            return vendor, until_desc
    return None


def cmd_add_worker(args: argparse.Namespace, state_path: Path) -> int:
    if not is_valid_worker_name(args.name):
        return _err(
            f"Invalid worker name '{args.name}'. "
            "Must match ^[a-z0-9][a-z0-9_-]{0,23}$ (<=24 chars) and not be reserved."
        )
    if args.tier not in (1, 2, 3):
        return _err("--tier must be 1, 2, or 3.")
    if args.tier == 1 and args.parent != "coordinator":
        return _err(f"Tier 1 worker '{args.name}' must have --parent coordinator.")

    isolated_review = bool(getattr(args, "isolated_review", False))
    role_low = str(args.role or "").strip().lower()
    is_iso = isolated_review or role_low == "isolated-reviewer"
    raw_conv_id = getattr(args, "conversation_id", None)
    conv_id = str(raw_conv_id).strip() if raw_conv_id and str(raw_conv_id).strip() else None
    allow_read = parse_csv_list(getattr(args, "allow_read", ""), normalize_paths=False)
    allow_write = parse_csv_list(getattr(args, "allow_write", ""), normalize_paths=False)
    raw_deny_read = parse_csv_list(getattr(args, "deny_read", ""), normalize_paths=False)
    assigned_tasks = parse_csv_list(getattr(args, "task", ""), normalize_paths=False)
    raw_art_dir = getattr(args, "artifact_dir", None)
    artifact_dir_str: str | None = None
    if raw_art_dir and str(raw_art_dir).strip():
        try:
            artifact_dir_str = Path(str(raw_art_dir).strip()).resolve().as_posix()
        except OSError:
            artifact_dir_str = str(raw_art_dir).strip().replace("\\", "/")

    cat_arg = getattr(args, "catalog", None)
    catalog_models = load_local_catalog_models(Path(cat_arg) if cat_arg else None, strict=bool(cat_arg))
    dims = resolve_model_dimensions(args.model, catalog_models)
    role_warnings: list[str] = []

    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.setdefault("workers", {})
        if args.name in workers:
            return _err(f"Worker '{args.name}' already exists.")
        archived_workers = set(data.get("archived_workers") or [])
        if args.name in archived_workers:
            return _err(
                f"Worker '{args.name}' was already used and archived in an earlier milestone. "
                "Choose a fresh worker name."
            )

        if args.tier != 1:
            parent_worker = workers.get(args.parent)
            if parent_worker is None or parent_worker.get("status") != "active":
                return _err(
                    f"Tier {args.tier} worker '{args.name}' requires an existing active parent "
                    f"worker at tier {args.tier - 1}; '{args.parent}' is missing or inactive."
                )
            if parent_worker.get("tier") != args.tier - 1:
                return _err(
                    f"Parent '{args.parent}' is tier {parent_worker.get('tier')}, "
                    f"expected tier {args.tier - 1} for tier {args.tier} worker '{args.name}'."
                )

        if args.milestone and args.milestone not in data.get("milestones", {}):
            return _err(f"Milestone '{args.milestone}' does not exist.")

        if assigned_tasks:
            tasks_map = data.get("tasks", {})
            missing_tasks = [
                tid
                for tid in assigned_tasks
                if not isinstance(tasks_map, dict) or tid not in tasks_map
            ]
            if missing_tasks:
                return _err(
                    f"Assigned task(s) not found in schedule: {', '.join(missing_tasks)}."
                )

        if not getattr(args, "force", False):
            cd_hit = _check_active_vendor_cooldown(data, args.model, catalog_models=catalog_models)
            if cd_hit is not None:
                vendor, until_desc = cd_hit
                return _err(
                    f"Cannot add worker '{args.name}' with model '{args.model}': "
                    f"vendor '{vendor}' is in active cooldown until {until_desc}. "
                    "Select another vendor model or pass --force."
                )

        repo_dir_str = str(data.get("repo_dir") or "").strip()
        denied_read_paths: list[str] = []
        seen_denied: set[str] = set()
        for raw_dp in raw_deny_read:
            cleaned_dp = str(raw_dp or "").strip()
            if not cleaned_dp:
                continue
            try:
                dp_path = Path(cleaned_dp)
                if dp_path.is_absolute():
                    resolved_dp = dp_path.resolve().as_posix()
                elif repo_dir_str:
                    resolved_dp = (Path(repo_dir_str) / dp_path).resolve().as_posix()
                else:
                    resolved_dp = cleaned_dp.replace("\\", "/")
            except OSError:
                resolved_dp = cleaned_dp.replace("\\", "/")
            if resolved_dp not in seen_denied:
                seen_denied.add(resolved_dp)
                denied_read_paths.append(resolved_dp)

        resolved_read_paths: list[str] = []
        resolved_write_paths: list[str] = []
        session_task_id: str | None = None
        if is_iso:
            existing_sessions = data.get("isolated_sessions", {})
            existing_session = (
                existing_sessions.get(conv_id)
                if conv_id is not None and isinstance(existing_sessions, dict)
                else None
            )
            existing_reads: list[str] = []
            existing_writes: list[str] = []
            if isinstance(existing_session, dict):
                raw_er = existing_session.get("allowed_read_paths")
                if isinstance(raw_er, list):
                    existing_reads = [str(p) for p in raw_er if isinstance(p, str) and p.strip()]
                raw_ew = existing_session.get("allowed_write_paths")
                if isinstance(raw_ew, list):
                    existing_writes = [str(p) for p in raw_ew if isinstance(p, str) and p.strip()]
                raw_task = existing_session.get("task")
                if isinstance(raw_task, str) and raw_task.strip():
                    session_task_id = raw_task.strip()

            resolved_read_paths = _merge_unique_paths(existing_reads, allow_read)
            resolved_write_paths = _merge_unique_paths(existing_writes, allow_write)

            if not existing_reads:
                isolated_reviews = data.get("isolated_reviews", {})
                tasks_map = data.get("tasks", {})
                matched_reviews: list[tuple[str, dict[str, Any]]] = []
                if isinstance(isolated_reviews, dict):
                    for tid, rev in sorted(isolated_reviews.items()):
                        if not isinstance(rev, dict):
                            continue
                        rev_worker = str(rev.get("worker") or "").strip()
                        task_rec = tasks_map.get(tid) if isinstance(tasks_map, dict) else None
                        task_owner = (
                            str(task_rec.get("owner_worker") or "").strip()
                            if isinstance(task_rec, dict)
                            else ""
                        )
                        if rev_worker == args.name or (not rev_worker and task_owner == args.name):
                            matched_reviews.append((str(tid), rev))
                    if not matched_reviews and not allow_read:
                        bound_tasks = {
                            str(s.get("task")).strip()
                            for s in (
                                existing_sessions.values()
                                if isinstance(existing_sessions, dict)
                                else ()
                            )
                            if isinstance(s, dict) and s.get("task")
                        }
                        unbound_active: list[tuple[str, dict[str, Any]]] = []
                        for tid, rev in sorted(isolated_reviews.items()):
                            if not isinstance(rev, dict):
                                continue
                            if str(rev.get("worker") or "").strip() or str(tid) in bound_tasks:
                                continue
                            task_rec = tasks_map.get(tid) if isinstance(tasks_map, dict) else None
                            if isinstance(task_rec, dict) and (
                                task_rec.get("status") == "done" or is_task_inactive(task_rec)
                            ):
                                continue
                            unbound_active.append((str(tid), rev))
                        if len(unbound_active) == 1:
                            matched_reviews = unbound_active

                if matched_reviews:
                    safe_worker = sanitize_filename_part(args.name)
                    staged_reads: list[str] = []
                    staged_writes: list[str] = []
                    for tid, rev in matched_reviews:
                        raw_sr = rev.get("allowed_read_paths")
                        if isinstance(raw_sr, list):
                            staged_reads.extend(
                                str(p) for p in raw_sr if isinstance(p, str) and p.strip()
                            )
                        raw_sw = rev.get("allowed_write_paths")
                        if isinstance(raw_sw, list):
                            staged_writes.extend(
                                str(p) for p in raw_sw if isinstance(p, str) and p.strip()
                            )
                        rev_art_dir = str(rev.get("artifact_dir") or "").strip()
                        if rev_art_dir:
                            staged_reads.append(
                                (Path(rev_art_dir) / "briefs" / f"{safe_worker}.md").resolve().as_posix()
                            )
                        reviews_dir = str(rev.get("reviews_dir") or "").strip()
                        if reviews_dir:
                            staged_writes.append(reviews_dir)
                        tmp_root = str(rev.get("tmp_root") or "").strip()
                        if tmp_root:
                            staged_writes.append((Path(tmp_root) / safe_worker).resolve().as_posix())
                    if len(matched_reviews) == 1 and session_task_id is None:
                        session_task_id = matched_reviews[0][0]
                    resolved_read_paths = _merge_unique_paths(staged_reads, resolved_read_paths)
                    resolved_write_paths = _merge_unique_paths(staged_writes, resolved_write_paths)

            if not resolved_read_paths:
                return _err(
                    "--isolated-review requires prior prepare-isolated-review "
                    "for a task owned by this worker or explicit --allow-read paths."
                )
            if dims.get("supports_vision") is False and _has_visual_artifacts(resolved_read_paths):
                return _err(
                    f"Cannot assign model '{args.model}' (supports_vision is False) "
                    f"to visual isolated review worker '{args.name}'."
                )

            safe_worker = sanitize_filename_part(args.name)
            worker_brief_paths: list[str] = []
            if artifact_dir_str:
                worker_brief_paths.append(
                    (Path(artifact_dir_str) / "briefs" / f"{safe_worker}.md").resolve().as_posix()
                )
            elif session_task_id:
                iso_rev = data.get("isolated_reviews", {}).get(session_task_id)
                if isinstance(iso_rev, dict):
                    rev_art_dir = str(iso_rev.get("artifact_dir") or "").strip()
                    if rev_art_dir:
                        worker_brief_paths.append(
                            (Path(rev_art_dir) / "briefs" / f"{safe_worker}.md").resolve().as_posix()
                        )
            if worker_brief_paths:
                resolved_read_paths = _merge_unique_paths(resolved_read_paths, worker_brief_paths)

            bundled_guides = _bundled_isolated_review_guides()
            if bundled_guides:
                resolved_read_paths = _merge_unique_paths(resolved_read_paths, bundled_guides)

        if any(tok in role_low for tok in ("verifier", "final-auditor", "auditor", "critic", "challenger")):
            if dims.get("critique_discipline") == "weak":
                role_warnings.append(
                    f"Model '{args.model}' has weak critique_discipline for role '{args.role}'."
                )
        if any(tok in role_low for tok in ("lead", "orchestrator", "coordinator")):
            if dims.get("planning_and_precision") == "weak":
                role_warnings.append(
                    f"Model '{args.model}' has weak planning_and_precision "
                    f"for wave lead role '{args.role}'."
                )
        if any(tok in role_low for tok in ("implementer", "fixer", "test-author", "author", "coder")):
            if dims.get("agentic_coding") == "weak":
                role_warnings.append(
                    f"Model '{args.model}' has weak agentic_coding for role '{args.role}'."
                )
        cat_entry = catalog_models.get(args.model) if isinstance(catalog_models, dict) else None
        if isinstance(cat_entry, dict) and cat_entry.get("source_tier") == 3:
            role_warnings.append(
                f"[sources] Model '{args.model}' catalog entry uses source_tier 3; verify capabilities directly."
            )

        now = utc_now()
        worker_entry: dict[str, Any] = {
            "name": args.name, "parent": args.parent, "tier": int(args.tier),
            "role": args.role, "model": args.model, "workspace": args.workspace,
            "milestone": args.milestone, "status": "active",
            "spawn_seq": int(data.get("last_milestone_seq", 0)),
            "assigned_tasks": assigned_tasks,
            "model_history": [],
            "added_at": now, "killed_at": None,
        }
        if artifact_dir_str is not None:
            worker_entry["artifact_dir"] = artifact_dir_str
        if conv_id is not None:
            worker_entry["conversation_id"] = conv_id
        if denied_read_paths:
            worker_entry["denied_read_paths"] = denied_read_paths
        if is_iso:
            worker_entry["isolated_review"] = True
            worker_entry["allowed_read_paths"] = resolved_read_paths
            worker_entry["allowed_write_paths"] = resolved_write_paths
            if conv_id is not None:
                session_entry: dict[str, Any] = {
                    "worker": args.name,
                    "allowed_read_paths": resolved_read_paths,
                    "allowed_write_paths": resolved_write_paths,
                    "updated_at": now,
                }
                if session_task_id is not None:
                    session_entry["task"] = session_task_id
                data.setdefault("isolated_sessions", {})[conv_id] = session_entry
        workers[args.name] = worker_entry
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    for warn_msg in role_warnings:
        print(f"WARNING: {warn_msg}", file=sys.stderr)
    print(f"Added worker '{args.name}' (tier {args.tier}, parent '{args.parent}').")
    return 0


def cmd_kill_worker(args: argparse.Namespace, state_path: Path) -> int:
    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.get("workers", {})
        if args.name not in workers:
            return _err(f"Worker '{args.name}' not found.")

        worker = workers[args.name]
        if worker.get("status") == "killed":
            print(f"Worker '{args.name}' is already killed.")
            return 0

        active_children = sorted(
            wname
            for wname, w in workers.items()
            if w.get("status") == "active" and w.get("parent") == args.name
        )
        if active_children and not args.force:
            return _err(
                f"Cannot kill worker '{args.name}' while active child workers exist: "
                f"{', '.join(active_children)}. Kill child workers first or pass --force."
            )

        worker["status"] = "killed"
        worker["killed_at"] = utc_now()
        _remove_worker_isolated_sessions(data, args.name, worker)
        refresh_schedule_cost_snapshots(data, state_path=state_path)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    if active_children:
        print(
            f"Force-killed worker '{args.name}'. Remaining active child workers requiring "
            f"coordinator cleanup: {', '.join(active_children)}."
        )
    else:
        print(f"Killed worker '{args.name}'.")
    return 0


def cmd_switch_model(args: argparse.Namespace, state_path: Path) -> int:
    new_model = args.model.strip()
    reason = args.reason.strip()
    if not new_model:
        return _err("--model must be non-empty.")
    if not reason:
        return _err("--reason must be non-empty.")

    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.get("workers", {})
        if args.name not in workers:
            return _err(f"Worker '{args.name}' not found.")

        worker = workers[args.name]
        if worker.get("status") == "killed":
            return _err(f"Cannot switch model for killed worker '{args.name}'.")

        old_model = str(worker.get("model", ""))
        if old_model == new_model:
            return _err(f"Worker '{args.name}' is already using model '{new_model}'.")

        cat_arg = getattr(args, "catalog", None)
        catalog_models = load_local_catalog_models(Path(cat_arg) if cat_arg else None, strict=bool(cat_arg))
        if not getattr(args, "force", False):
            cd_hit = _check_active_vendor_cooldown(data, new_model, catalog_models=catalog_models)
            if cd_hit is not None:
                vendor, until_desc = cd_hit
                return _err(
                    f"Cannot switch worker '{args.name}' to model '{new_model}': "
                    f"vendor '{vendor}' is in active cooldown until {until_desc}. "
                    "Select another vendor model or pass --force."
                )

        now = utc_now()
        worker.setdefault("model_history", []).append(
            {
                "from_model": old_model,
                "to_model": new_model,
                "reason": reason,
                "timestamp": now,
            }
        )
        worker["model"] = new_model
        append_replan_log(data, "switch-model", args.name, f"{old_model} -> {new_model}", reason)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    print(f"Switched worker '{args.name}' model: '{old_model}' -> '{new_model}'.")
    return 0


def cmd_vendor_cooldown(args: argparse.Namespace, state_path: Path) -> int:
    vendor = args.vendor.strip().lower()
    if not vendor:
        return _err("--vendor must be non-empty.")
    if not args.clear and (args.until is None or not str(args.until).strip()):
        return _err("--until is required unless --clear is specified.")
    reason = (
        args.reason.strip()
        if args.reason and str(args.reason).strip()
        else "quota cooldown"
    )

    with file_lock(state_path):
        data = load_schedule(state_path)
        cooldowns = data.setdefault("vendor_cooldowns", {})
        if args.clear:
            existed = vendor in cooldowns
            cooldowns.pop(vendor, None)
            data.pop("paused_until", None)
            detail = "cleared" if existed else "cleared (not set)"
            append_replan_log(data, "vendor-cooldown", vendor, detail, reason)
            save_schedule(state_path, data)
            sync_runtime_guards(state_path, data)
            print(f"Cleared vendor cooldown for '{vendor}'.")
        else:
            until_val = str(args.until).strip()
            now = utc_now()
            expires_at = parse_cooldown_expiry(until_val)
            entry: dict[str, Any] = {
                "until": until_val,
                "reason": reason,
                "updated_at": now,
            }
            if expires_at is not None:
                entry["expires_at"] = expires_at
            cooldowns[vendor] = entry
            append_replan_log(data, "vendor-cooldown", vendor, f"cooldown until {until_val}", reason)
            save_schedule(state_path, data)
            sync_runtime_guards(state_path, data)
            print(f"Set vendor cooldown for '{vendor}' until '{until_val}'.")
    return 0


def _parse_pct_value(entry: dict[str, Any]) -> float | None:
    """Extract remaining quota percentage (0..100) from a model or quota entry."""
    for key in (
        "quota_remaining_pct",
        "remaining_pct",
        "quota_pct",
        "pct",
        "remaining",
        "quota_remaining",
    ):
        val = entry.get(key)
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, str):
            cleaned = val.strip().rstrip("%").strip()
            if cleaned:
                try:
                    return float(cleaned)
                except ValueError:
                    continue
    for key in ("remaining_fraction", "quota_fraction"):
        val = entry.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val) * 100.0
    return None


def _parse_resets_value(entry: dict[str, Any]) -> str:
    """Extract a quota reset timestamp or duration string from a model or quota entry."""
    for key in ("quota_resets", "resets", "reset_in", "resets_at", "reset_at", "until"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _resolve_quota_vendor(
    name: str, entry: dict[str, Any] | None, catalog_models: dict[str, Any]
) -> str:
    if isinstance(entry, dict):
        raw_v = str(entry.get("vendor") or "").strip().lower()
        if raw_v and raw_v != "unknown":
            return raw_v
    inferred = infer_model_vendor(name, catalog_models)
    if inferred:
        return inferred
    low = str(name or "").strip().lower()
    if low in _KNOWN_VENDORS:
        return low
    return ""


def _extract_vendor_quotas(
    raw_payload: Any, catalog_models: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Group model and quota records by vendor, tracking max remaining pct and reset strings."""
    grouped: dict[str, dict[str, Any]] = {}

    def _record(vendor: str, pct: float | None, resets: str) -> None:
        if not vendor:
            return
        bucket = grouped.setdefault(vendor, {"max_pct": None, "pcts": [], "resets": []})
        if pct is not None:
            bucket["pcts"].append(pct)
            if bucket["max_pct"] is None or pct > bucket["max_pct"]:
                bucket["max_pct"] = pct
        if resets:
            bucket["resets"].append(resets)

    if isinstance(raw_payload, list):
        for item in raw_payload:
            if not isinstance(item, dict):
                continue
            mid = str(
                item.get("model") or item.get("id") or item.get("name") or item.get("model_id") or ""
            ).strip()
            _record(_resolve_quota_vendor(mid, item, catalog_models), _parse_pct_value(item), _parse_resets_value(item))
        return grouped

    if not isinstance(raw_payload, dict):
        return grouped

    quotas_obj = raw_payload.get("quotas")
    quotas_by_key: dict[str, dict[str, Any]] = {}
    if isinstance(quotas_obj, dict):
        for qk, qv in quotas_obj.items():
            if isinstance(qv, dict):
                quotas_by_key[str(qk)] = qv
    elif isinstance(quotas_obj, list):
        for item in quotas_obj:
            if not isinstance(item, dict):
                continue
            key = str(
                item.get("model") or item.get("id") or item.get("name") or item.get("vendor") or ""
            ).strip()
            if key:
                quotas_by_key[key] = item

    models_obj = raw_payload.get("models")
    seen_quota_keys: set[str] = set()
    if isinstance(models_obj, list):
        for item in models_obj:
            if isinstance(item, str):
                mid = item.strip()
                q_entry = quotas_by_key.get(mid)
                if q_entry is not None:
                    seen_quota_keys.add(mid)
                _record(
                    _resolve_quota_vendor(mid, q_entry, catalog_models),
                    _parse_pct_value(q_entry) if q_entry else None,
                    _parse_resets_value(q_entry) if q_entry else "",
                )
            elif isinstance(item, dict):
                mid = str(
                    item.get("model") or item.get("id") or item.get("name") or item.get("model_id") or ""
                ).strip()
                q_entry = quotas_by_key.get(mid)
                if q_entry is not None:
                    seen_quota_keys.add(mid)
                vendor = _resolve_quota_vendor(mid, item, catalog_models)
                if not vendor and q_entry is not None:
                    vendor = _resolve_quota_vendor(mid, q_entry, catalog_models)
                pct = _parse_pct_value(item)
                if pct is None and q_entry is not None:
                    pct = _parse_pct_value(q_entry)
                resets = _parse_resets_value(item) or (_parse_resets_value(q_entry) if q_entry else "")
                _record(vendor, pct, resets)
    elif isinstance(models_obj, dict):
        for mid, item in models_obj.items():
            item_dict = item if isinstance(item, dict) else {}
            q_entry = quotas_by_key.get(str(mid))
            if q_entry is not None:
                seen_quota_keys.add(str(mid))
            vendor = _resolve_quota_vendor(str(mid), item_dict, catalog_models)
            pct = _parse_pct_value(item_dict)
            if pct is None and q_entry is not None:
                pct = _parse_pct_value(q_entry)
            resets = _parse_resets_value(item_dict) or (_parse_resets_value(q_entry) if q_entry else "")
            _record(vendor, pct, resets)

    for qk, qv in quotas_by_key.items():
        if qk in seen_quota_keys:
            continue
        _record(_resolve_quota_vendor(qk, qv, catalog_models), _parse_pct_value(qv), _parse_resets_value(qv))

    return grouped


def cmd_check_quota(args: argparse.Namespace, state_path: Path) -> int:
    raw_input = str(args.models_json or "").strip()
    if not raw_input:
        return _err("--models-json must be non-empty.")
    min_pct = float(args.min_pct)
    if min_pct < 0.0:
        return _err("--min-pct must be non-negative.")

    raw_text = raw_input
    try:
        candidate_file = Path(raw_input)
        if candidate_file.exists() and candidate_file.is_file():
            raw_text = candidate_file.read_text(encoding="utf-8")
    except OSError:
        pass

    try:
        models_payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return _err(f"Invalid JSON in --models-json: {exc}")

    catalog_path = Path(args.catalog) if getattr(args, "catalog", None) else None
    catalog_models = load_local_catalog_models(catalog_path, strict=bool(catalog_path))
    grouped = _extract_vendor_quotas(models_payload, catalog_models)

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    exhausted_vendors: list[str] = []
    cleared_vendors: list[str] = []
    vendor_summary: dict[str, Any] = {}

    with file_lock(state_path):
        data = load_schedule(state_path)
        cooldowns = data.setdefault("vendor_cooldowns", {})

        if getattr(args, "clear_recovered", False):
            for vendor_key in sorted(list(cooldowns.keys())):
                if not is_cooldown_active(cooldowns[vendor_key], now_iso):
                    cooldowns.pop(vendor_key, None)
                    cleared_vendors.append(vendor_key)

        vendor_quotas = data.setdefault("vendor_quotas", {})
        for vendor in sorted(grouped):
            info = grouped[vendor]
            max_pct = info["max_pct"]
            resets_list: list[str] = info["resets"]
            vendor_summary[vendor] = {"max_remaining_pct": max_pct, "resets": resets_list}
            vendor_quotas[vendor] = {
                "max_remaining_pct": max_pct,
                "min_pct": min_pct,
                "resets": resets_list,
                "updated_at": now_iso,
            }
            if max_pct is None or max_pct > min_pct:
                continue

            exhausted_vendors.append(vendor)
            best_until = ""
            best_expires: str | None = None
            for r_str in resets_list:
                parsed_exp = parse_cooldown_expiry(r_str, now_dt=now_dt)
                if parsed_exp is not None:
                    if best_expires is None or parsed_exp < best_expires:
                        best_expires = parsed_exp
                        best_until = r_str
                elif not best_until:
                    best_until = r_str
            if not best_until:
                best_until = "1h"
                best_expires = parse_cooldown_expiry(best_until, now_dt=now_dt)

            existing = cooldowns.get(vendor)
            keep_existing = False
            if isinstance(existing, dict) and is_cooldown_active(existing, now_iso):
                existing_exp = str(existing.get("expires_at") or "").strip() or (
                    parse_cooldown_expiry(str(existing.get("until") or ""), now_dt=now_dt) or ""
                )
                if existing_exp and (best_expires is None or existing_exp >= best_expires):
                    keep_existing = True

            if not keep_existing:
                new_entry: dict[str, Any] = {
                    "until": best_until,
                    "reason": f"quota remaining {max_pct:g}% <= {min_pct:g}%",
                    "updated_at": now_iso,
                }
                if best_expires is not None:
                    new_entry["expires_at"] = best_expires
                cooldowns[vendor] = new_entry

        discovered_vendors = sorted(grouped.keys())
        active_cooldowns = sorted(
            v for v, cd in cooldowns.items() if is_cooldown_active(cd, now_iso)
        )
        all_exhausted = bool(discovered_vendors) and all(
            v in cooldowns and is_cooldown_active(cooldowns[v], now_iso) for v in discovered_vendors
        )

        paused_until: str | None = None
        sleep_seconds: int | None = None
        if all_exhausted:
            candidate_expiries: list[str] = []
            for v in discovered_vendors:
                cd = cooldowns[v]
                exp = str(cd.get("expires_at") or "").strip()
                if not exp:
                    parsed = parse_cooldown_expiry(str(cd.get("until") or ""), now_dt=now_dt)
                    if parsed:
                        exp = parsed
                if exp:
                    candidate_expiries.append(exp)
            if candidate_expiries:
                paused_until = min(candidate_expiries)
                data["paused_until"] = paused_until
                target_dt = datetime.strptime(paused_until, "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc
                )
                sleep_seconds = max(0, int((target_dt - now_dt).total_seconds()))
            else:
                data.pop("paused_until", None)
        else:
            data.pop("paused_until", None)

        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)

    result = {
        "vendors": vendor_summary,
        "exhausted_vendors": exhausted_vendors,
        "cleared_vendors": cleared_vendors,
        "active_cooldowns": active_cooldowns,
        "all_vendors_exhausted": all_exhausted,
        "paused_until": paused_until,
        "sleep_seconds": sleep_seconds,
    }
    print(json.dumps(result, indent=2))
    return 0


def cmd_prepare_isolated_review(args: argparse.Namespace, state_path: Path) -> int:
    raw_dir = str(args.artifact_dir or "").strip()
    if not raw_dir:
        return _err("--artifact-dir must be non-empty.")
    artifact_dir = Path(raw_dir)
    if not artifact_dir.exists() or not artifact_dir.is_dir():
        return _err(f"Artifact directory does not exist or is not a directory: {artifact_dir}")
    if is_unsafe_root_dir(artifact_dir):
        return _err(f"Refusing to prepare isolated review in filesystem or drive root: {artifact_dir.resolve()}")

    raw_sources = parse_csv_list(args.sources, normalize_paths=False)
    if not raw_sources:
        return _err("--sources must include at least one file path.")

    source_paths: list[Path] = []
    for raw_src in raw_sources:
        src_path = Path(raw_src)
        if not src_path.exists() or not src_path.is_file():
            return _err(f"Source file not found: {raw_src}")
        if (
            src_path.name.lower() in ISOLATED_DISALLOWED_FILENAMES
            or src_path.suffix.lower() in ISOLATED_DISALLOWED_EXTS
        ):
            return _err(f"Disallowed source or control file for isolated review: '{src_path.name}'.")
        source_paths.append(src_path)

    worker_name = str(args.worker).strip() if getattr(args, "worker", None) else ""
    conv_id = str(args.conversation_id).strip() if getattr(args, "conversation_id", None) else ""
    extra_reads = parse_csv_list(getattr(args, "extra_allow_read", ""), normalize_paths=False)

    with file_lock(state_path):
        data = load_schedule(state_path)
        if args.task not in data.get("tasks", {}):
            return _err(f"Task '{args.task}' not found.")

        safe_tid = sanitize_filename_part(args.task)
        isolated_dir = artifact_dir / "isolated" / safe_tid
        if not is_strictly_within(isolated_dir, artifact_dir):
            return _err(f"Computed isolated directory escapes artifact root: {isolated_dir}")

        if isolated_dir.exists():
            shutil.rmtree(isolated_dir)
        isolated_dir.mkdir(parents=True, exist_ok=True)

        manifest_items: list[dict[str, Any]] = []
        for idx, src_path in enumerate(source_paths, start=1):
            anon_name = f"item_{idx:02d}{src_path.suffix}"
            dest_path = isolated_dir / anon_name
            raw_bytes = src_path.read_bytes()
            dest_path.write_bytes(raw_bytes)
            manifest_items.append(
                {
                    "index": idx,
                    "filename": anon_name,
                    "bytes": len(raw_bytes),
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                }
            )

        manifest_path = isolated_dir / "manifest.json"
        atomic_write_text(
            manifest_path, json.dumps({"items": manifest_items}, indent=2, sort_keys=False) + "\n"
        )

        allowed_read_paths = [
            isolated_dir.resolve().as_posix(),
            (artifact_dir / "briefs" / f"{safe_tid}-isolated-reviewer.md").resolve().as_posix(),
        ]
        if worker_name:
            safe_worker = sanitize_filename_part(worker_name)
            worker_brief = (artifact_dir / "briefs" / f"{safe_worker}.md").resolve().as_posix()
            if worker_brief not in allowed_read_paths:
                allowed_read_paths.append(worker_brief)
        for bundled_guide in _bundled_isolated_review_guides():
            if bundled_guide not in allowed_read_paths:
                allowed_read_paths.append(bundled_guide)
        for extra in extra_reads:
            resolved_extra = Path(extra).resolve().as_posix()
            if resolved_extra not in allowed_read_paths:
                allowed_read_paths.append(resolved_extra)

        reviews_dir_posix = (artifact_dir / "reviews").resolve().as_posix()
        tmp_root_posix = (artifact_dir / "tmp").resolve().as_posix()
        staged_review: dict[str, Any] = {
            "task": args.task,
            "artifact_dir": artifact_dir.resolve().as_posix(),
            "isolated_dir": isolated_dir.resolve().as_posix(),
            "allowed_read_paths": list(allowed_read_paths),
            "reviews_dir": reviews_dir_posix,
            "tmp_root": tmp_root_posix,
        }
        allowed_write_paths: list[str] = []
        if worker_name:
            safe_worker = sanitize_filename_part(worker_name)
            allowed_write_paths = [
                reviews_dir_posix,
                (artifact_dir / "tmp" / safe_worker).resolve().as_posix(),
            ]
            staged_review["worker"] = worker_name
            staged_review["allowed_write_paths"] = list(allowed_write_paths)
        data.setdefault("isolated_reviews", {})[args.task] = staged_review

        registered_session = False
        updated_worker = False
        if worker_name:
            worker_rec = data.get("workers", {}).get(worker_name)
            if isinstance(worker_rec, dict):
                worker_rec["isolated_review"] = True
                worker_rec["allowed_read_paths"] = list(allowed_read_paths)
                worker_rec["allowed_write_paths"] = list(allowed_write_paths)
                if conv_id:
                    worker_rec["conversation_id"] = conv_id
                updated_worker = True
            if conv_id:
                now = utc_now()
                data.setdefault("isolated_sessions", {})[conv_id] = {
                    "worker": worker_name,
                    "task": args.task,
                    "allowed_read_paths": list(allowed_read_paths),
                    "allowed_write_paths": list(allowed_write_paths),
                    "updated_at": now,
                }
                registered_session = True

        save_schedule(state_path, data)
        if registered_session or updated_worker:
            sync_runtime_guards(state_path, data)

    summary = {
        "task": args.task,
        "isolated_dir": isolated_dir.as_posix(),
        "manifest_path": manifest_path.as_posix(),
        "item_count": len(manifest_items),
        "items": manifest_items,
        "registered_session": registered_session,
    }
    print(json.dumps(summary, indent=2))
    return 0
