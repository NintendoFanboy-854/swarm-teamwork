"""Atomic worker registration, blind isolated staging, localized brief generation, model switch, and kill."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
from typing import Any

from .roles import (
    ROLE_SPECS,
    all_bundled_guide_paths,
    canonicalize_role,
    normalize_locale,
    resolve_localized_guides,
    role_boundary_summary,
)
from .storage import (
    VALID_WORKSPACES,
    append_replan_log,
    atomic_write_text,
    err_exit,
    file_lock,
    infer_model_vendor,
    is_cooldown_active,
    is_milestone_dropped,
    is_protected_output_path,
    is_strictly_within,
    is_task_inactive,
    is_unsafe_root_dir,
    is_valid_worker_name,
    load_local_catalog_models,
    load_schedule,
    parse_csv_list,
    parse_path_list,
    resolve_model_dimensions,
    run_git_cmd,
    sanitize_filename_part,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)
from .telemetry import refresh_schedule_cost_snapshots
from .validation import check_author_reuse_transition, find_reviewer_other_tasks, find_worker_task_contributions
from .workspace_fs import save_task_pre_snapshot

ISOLATED_DISALLOWED_EXTS = frozenset({
    ".py", ".pyc", ".cpp", ".cc", ".c", ".h", ".hpp", ".rs", ".go", ".ts", ".tsx",
    ".js", ".jsx", ".java", ".cs", ".glsl", ".vert", ".frag", ".comp", ".hlsl",
    ".sh", ".ps1", ".bat", ".cmake", ".patch", ".diff", ".log", ".jsonl",
})
ISOLATED_DISALLOWED_FILENAMES = frozenset({
    "cmakelists.txt", "makefile", "schedule.json", "progress.md",
    "contracts.md", "decisions.md", "plan.md", "request.md",
})
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"})
_VIDEO_EXTS = frozenset({".mp4", ".webm", ".mov", ".mkv", ".avi"})
_VISUAL_EXTS = _IMAGE_EXTS | _VIDEO_EXTS
_INTEGRITY_RULES = {
    "development": "Verify behavior with real tests and logs; never bypass checks.",
    "demo": "Validate real executable paths and visible outputs without fabricated metrics.",
    "benchmark": "Measure against primary references and record exact metrics without shortcuts.",
}


def _check_cooldown(data: dict[str, Any], model_id: str, catalog_models: dict[str, Any]) -> tuple[str, str] | None:
    vendor = infer_model_vendor(model_id, catalog_models)
    cds = data.get("vendor_cooldowns")
    if vendor and isinstance(cds, dict) and vendor in cds and is_cooldown_active(cds[vendor]):
        until = str(cds[vendor].get("expires_at") or cds[vendor].get("until") or "unknown")
        return vendor, until
    return None


def _resolve_notes(raw: str | None) -> str:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return ""
    if "\n" not in cleaned and "\r" not in cleaned and len(cleaned) < 1024 and Path(cleaned).is_file():
        return Path(cleaned).read_text(encoding="utf-8").strip()
    return cleaned


def _sanitize_pointer(text: str) -> str:
    cleaned = (
        text.replace("\r", " ")
        .replace("\n", " ")
        .replace("```", "")
        .replace("~~~", "")
        .replace("\x21", "")
        .replace("\u2014", "-")
    )
    cleaned = " ".join(cleaned.split())
    return (cleaned[:896].rstrip() + "...") if len(cleaned) >= 900 else cleaned


def _count_isolated_pdfs(sources_raw: list[str], extra_reads: list[str], staged_iso: dict[str, Any] | None) -> int:
    count = 0
    if sources_raw:
        count += sum(1 for s in sources_raw if Path(s).suffix.lower() == ".pdf")
    elif isinstance(staged_iso, dict) and staged_iso.get("isolated_dir"):
        iso_dir = Path(str(staged_iso["isolated_dir"]))
        if iso_dir.is_dir():
            count += sum(1 for p in iso_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    for raw_p in extra_reads:
        ep = Path(raw_p)
        if ep.is_dir():
            try:
                count += sum(1 for p in ep.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
            except OSError:
                pass
        elif ep.suffix.lower() == ".pdf":
            count += 1
    return count


def _format_metric_bounds(name: str, baselines: dict[str, Any]) -> str:
    base = baselines.get(name) if isinstance(baselines, dict) else None
    if not isinstance(base, dict):
        return f"`{name}` (no registered baseline)"
    min_v, max_v, unit = base.get("min"), base.get("max"), str(base.get("unit") or "").strip()
    suf = f" {unit}" if unit else ""
    if min_v is not None and max_v is not None:
        return f"`{name}`: [{float(min_v):g}, {float(max_v):g}]{suf}"
    if min_v is not None:
        return f"`{name}`: >= {float(min_v):g}{suf}"
    if max_v is not None:
        return f"`{name}`: <= {float(max_v):g}{suf}"
    return f"`{name}` (no registered bounds)"


def _stage_isolated_deliverables(
    data: dict[str, Any],
    *,
    artifact_dir: Path,
    task_id: str,
    worker_name: str,
    sources_raw: list[str],
    extra_reads: list[str],
) -> tuple[dict[str, Any] | None, str | None, list[str]]:
    if is_unsafe_root_dir(artifact_dir):
        return None, f"Refusing to stage isolated review under root directory: {artifact_dir.resolve()}", []
    src_paths: list[Path] = []
    for raw_src in sources_raw:
        sp = Path(raw_src)
        if not sp.is_file():
            return None, f"Source file not found: {raw_src}", []
        if sp.name.lower() in ISOLATED_DISALLOWED_FILENAMES or sp.suffix.lower() in ISOLATED_DISALLOWED_EXTS:
            return None, f"Disallowed source or control file for isolated review: '{sp.name}'.", []
        src_paths.append(sp)

    safe_tid = sanitize_filename_part(task_id)
    iso_dir = artifact_dir / "isolated" / safe_tid
    if not is_strictly_within(iso_dir, artifact_dir):
        return None, f"Computed isolated directory escapes artifact root: {iso_dir}", []
    if iso_dir.exists():
        shutil.rmtree(iso_dir)
    iso_dir.mkdir(parents=True, exist_ok=True)

    manifest_items: list[dict[str, Any]] = []
    has_video, has_image = False, False
    for idx, sp in enumerate(src_paths, start=1):
        ext_low = sp.suffix.lower()
        if ext_low in _VIDEO_EXTS:
            has_video = True
        if ext_low in _IMAGE_EXTS:
            has_image = True
        anon = f"item_{idx:02d}{sp.suffix}"
        raw_bytes = sp.read_bytes()
        (iso_dir / anon).write_bytes(raw_bytes)
        manifest_items.append({"index": idx, "filename": anon, "bytes": len(raw_bytes), "sha256": hashlib.sha256(raw_bytes).hexdigest()})

    atomic_write_text(iso_dir / "manifest.json", json.dumps({"items": manifest_items}, indent=2) + "\n")
    safe_worker = sanitize_filename_part(worker_name)
    allowed_reads = list(dict.fromkeys([
        iso_dir.resolve().as_posix(),
        (artifact_dir / "briefs" / f"{safe_worker}.md").resolve().as_posix(),
        (artifact_dir / "briefs" / f"{safe_tid}-isolated-reviewer.md").resolve().as_posix(),
        *all_bundled_guide_paths("verifier-guide.md", "technical-writing-guide.md"),
        *(Path(p).resolve().as_posix() for p in extra_reads if p),
    ]))
    staged = {
        "task": task_id,
        "worker": worker_name,
        "artifact_dir": artifact_dir.resolve().as_posix(),
        "isolated_dir": iso_dir.resolve().as_posix(),
        "allowed_read_paths": allowed_reads,
        "item_count": len(manifest_items),
        "has_video": has_video,
        "has_image_sheet": has_image,
    }
    data.setdefault("isolated_reviews", {})[task_id] = staged
    warns: list[str] = []
    if has_video and not has_image:
        warns.append(
            f"Staged video deliverable for task '{task_id}' without companion PNG/JPG keyframe contact sheet; "
            "image-only models require pre-extracted keyframe sheets."
        )
    return staged, None, warns


def _render_brief(
    data: dict[str, Any],
    *,
    artifact_dir: Path,
    worker_name: str,
    canon_role: str,
    task_id: str | None,
    role_guide: str,
    extra_guides: list[str],
    base_ref: str | None,
    notes_text: str,
) -> str:
    spec = ROLE_SPECS[canon_role]
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    task_obj = tasks.get(task_id) if task_id else None
    project = str(data.get("project") or "Unnamed Project").strip()
    integrity_mode = str(data.get("integrity_mode") or "development").strip().lower()
    integrity_rule = _INTEGRITY_RULES.get(integrity_mode, _INTEGRITY_RULES["development"])
    boundary = role_boundary_summary(canon_role, artifact_dir, worker_name)
    now_iso = utc_now()

    if canon_role == "isolated-reviewer":
        lines = [
            f"# Cold Review Brief: {task_id or worker_name}",
            "",
            f"- Role: `{canon_role}`",
            f"- Worker: `{worker_name}`",
            f"- Integrity Mode: `{integrity_mode}` ({integrity_rule})",
            f"- Role Guide: `{role_guide}`",
            *(f"- Additional Guide: `{eg}`" for eg in extra_guides),
            "",
            "## Staged Deliverables",
            "",
        ]
        iso_rec = (data.get("isolated_reviews") or {}).get(task_id or "")
        iso_dir = Path(str(iso_rec.get("isolated_dir"))) if isinstance(iso_rec, dict) and iso_rec.get("isolated_dir") else (artifact_dir / "isolated" / sanitize_filename_part(task_id or "task"))
        lines.append(f"- Isolated directory: `{iso_dir.resolve().as_posix()}`")
        if iso_dir.is_dir():
            for p in sorted(iso_dir.iterdir()):
                if p.is_file() and p.name != "manifest.json":
                    lines.append(f"- Deliverable: `{p.resolve().as_posix()}`")
        lines.extend([
            "",
            "## Read and Write Boundary",
            "",
            boundary,
            "",
            "## Host Quota Directive",
            "",
            "Never call `swarm{action:\"model\"}` yourself, even if the host injects a `[quota]` warning. "
            "Report low-quota or 429 notices to `@coordinator` or your parent lead and wait for routing.",
        ])
        if notes_text:
            lines.extend(["", "## Task Notes", "", notes_text])
        lines.append("")
        return "\n".join(lines)

    vcs = str(data.get("vcs") or "git").strip().lower()
    repo_dir = str(data.get("repo_dir") or "").strip() or None
    eff_base = base_ref
    if vcs == "git" and not eff_base and repo_dir:
        proc = run_git_cmd(repo_dir, ["rev-parse", "HEAD"], ssh_host=data.get("ssh_host"))
        if proc.returncode == 0:
            eff_base = proc.stdout.decode("utf-8", errors="replace").strip() or None

    lines = [
        f"# Brief: {task_id or worker_name}",
        "",
        f"- Project: {project}",
        f"- Role: `{canon_role}`",
        f"- Worker: `{worker_name}`",
        f"- Locale: `{data.get('locale', 'en')}`",
        f"- VCS Mode: `{vcs}`",
    ]
    if task_obj is not None and task_id:
        lines.append(f"- Task: `{task_id}` ({str(task_obj.get('title') or '').strip()})")
        lines.append(f"- Milestone: `{str(task_obj.get('milestone') or '').strip()}`")
        lines.append(f"- Kind: `{str(task_obj.get('kind') or 'feature').strip()}`")
        if (deps := [str(d) for d in (task_obj.get("deps") or []) if str(d).strip()]):
            lines.append("- Dependencies: " + ", ".join(f"`{d}`" for d in deps))
    if vcs == "git":
        lines.append(f"- Base Ref: `{eff_base}`" if eff_base else "- Base Ref: unset")
    if repo_dir:
        lines.append(f"- Repository Directory: `{repo_dir}`")
    if not spec.forbid_repo_reads and (bcmd := str(data.get("baseline_cmd") or "").strip()):
        lines.append(f"- Baseline Command: `{bcmd}`")
    lines.extend([
        f"- Integrity Mode: `{integrity_mode}` ({integrity_rule})",
        f"- Role Guide: `{role_guide}`",
        *(f"- Additional Guide: `{eg}`" for eg in extra_guides),
        "",
        "## Read and Write Boundary",
        "",
        boundary,
    ])

    if spec.forbid_self_model_switch:
        lines.extend([
            "",
            "## Host Quota Directive",
            "",
            "Never call `swarm{action:\"model\"}` yourself, even if the host injects a `[quota]` warning. "
            "Report low-quota or 429 notices to `@coordinator` or your parent lead and wait for routing.",
        ])

    if spec.inject_cooldowns:
        active_cds = [
            (v, cd.get("expires_at") or cd.get("until"), cd.get("reason") or "")
            for v, cd in sorted((data.get("vendor_cooldowns") or {}).items())
            if isinstance(cd, dict) and is_cooldown_active(cd, now_iso)
        ]
        lines.extend(["", "## Active Vendor Cooldowns", ""])
        if active_cds:
            for v, u, r in active_cds:
                lines.append(f"- `{v}`: cooldown until `{u}` ({r})")
        else:
            lines.append("- None active at spawn time.")

    frozen = [str(p) for p in (data.get("frozen_paths") or []) if str(p).strip()]
    denied = [str(p) for p in (data.get("denied_paths") or []) if str(p).strip()]
    if task_obj is not None or frozen or denied:
        lines.extend(["", "## Ownership and Path Boundaries", ""])
        if task_obj is not None:
            tfiles = [str(p) for p in (task_obj.get("files") or []) if str(p).strip()]
            lines.append("- Owned files: " + (", ".join(f"`{p}`" for p in tfiles) if tfiles else "none"))
        lines.append("- Frozen paths: " + (", ".join(f"`{p}`" for p in frozen) if frozen else "none"))
        lines.append("- Denied paths: " + (", ".join(f"`{p}`" for p in denied) if denied else "none"))

    if task_obj is not None:
        reqs_map = data.get("requirements") or {}
        t_reqs = [str(r) for r in (task_obj.get("reqs") or []) if str(r).strip()]
        active_wont = [(rid, r) for rid, r in sorted(reqs_map.items()) if isinstance(r, dict) and r.get("status") == "active" and r.get("kind") == "wont"]
        if t_reqs or active_wont:
            lines.extend(["", "## Requirements", ""])
            for rid in t_reqs:
                r = reqs_map.get(rid) if isinstance(reqs_map.get(rid), dict) else {}
                lines.append(f"- `{rid}` [{r.get('kind', 'must')}]: {r.get('title', '')}")
            if active_wont:
                lines.append("- Active exclusions (wont):")
                for rid, r in active_wont:
                    lines.append(f"  - `{rid}`: {r.get('title', '')}")

        baselines = data.get("metrics") or {}
        req_m = [str(m) for m in (task_obj.get("required_metrics") or []) if str(m).strip()]
        lenses = [str(l) for l in (task_obj.get("review_lenses") or []) if str(l).strip()]
        lines.extend(["", "## Verification and Review Gates", ""])
        if req_m:
            lines.append("- Required metrics:")
            for m in req_m:
                lines.append(f"  - {_format_metric_bounds(m, baselines)}")
        else:
            lines.append("- Required metrics: none")
        lines.append("- Review lenses: " + (", ".join(f"`{l}`" for l in lenses) if lenses else "general"))
        lines.append(f"- Require adversarial probe: {'yes' if task_obj.get('require_adversarial') else 'no'}")
        lines.append(f"- Require cold review: {'yes' if task_obj.get('require_cold_review') else 'no'}")

    if notes_text:
        lines.extend(["", "## Task Notes", "", notes_text])
    lines.append("")
    return "\n".join(lines)


def _handle_kill(args: argparse.Namespace, state_path: Path) -> int:
    names = parse_csv_list(args.worker)
    if not names:
        return err_exit("--worker must be non-empty.")
    force = bool(getattr(args, "force", False))
    discard = bool(getattr(args, "discard", False))
    reason = str(getattr(args, "reason", None) or "").strip()
    if discard and not reason:
        return err_exit("--discard requires non-empty --reason explaining why the worker was aborted and replaced.")
    killed: list[str] = []
    already: list[str] = []
    discarded: list[str] = []
    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.get("workers") or {}
        now = utc_now()
        for wn in names:
            if wn not in workers:
                return err_exit(f"Worker '{wn}' not found.")
            w = workers[wn]
            if discard:
                contribs = find_worker_task_contributions(data, wn)
                if contribs:
                    return err_exit(
                        f"Cannot discard worker '{wn}' because it contributed to active/done task(s): {', '.join(contribs)}. "
                        "Reassign ownership or do not discard workers with accepted reviews."
                    )
            if w.get("status") != "killed":
                active_kids = sorted(
                    k for k, v in workers.items()
                    if isinstance(v, dict) and v.get("status") == "active" and v.get("parent") == wn and k not in names
                )
                if active_kids and not force:
                    return err_exit(f"Cannot kill worker '{wn}' while active children exist: {', '.join(active_kids)}. Kill children first or pass --force.")
                w["status"] = "killed"
                w["killed_at"] = now
                killed.append(wn)
            elif not discard or w.get("discarded") is True:
                already.append(wn)
            if discard and w.get("discarded") is not True:
                w["discarded"] = True
                w["discard_reason"] = reason
                w["discarded_at"] = now
                discarded.append(wn)
                append_replan_log(
                    data,
                    "discard-worker",
                    wn,
                    f"role={w.get('role') or 'unknown'}; milestone={w.get('milestone') or 'none'}",
                    reason,
                )
        refresh_schedule_cost_snapshots(data, state_path=state_path)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    out: dict[str, Any] = {"killed": killed, "already_killed": already}
    if discard:
        out["discarded"] = discarded
    print(json.dumps(out, indent=2))
    return 0


def _handle_switch_model(args: argparse.Namespace, state_path: Path) -> int:
    wn = str(args.worker or "").strip()
    new_model = str(args.switch_model or "").strip()
    reason = str(getattr(args, "reason", None) or "").strip()
    if not wn or not new_model or not reason:
        return err_exit("--switch-model requires --worker, non-empty model ID, and non-empty --reason.")
    cat_arg = getattr(args, "catalog", None)
    cat_models = load_local_catalog_models(Path(cat_arg) if cat_arg else None, strict=bool(cat_arg))
    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.get("workers") or {}
        if wn not in workers:
            return err_exit(f"Worker '{wn}' not found.")
        w = workers[wn]
        if w.get("status") == "killed":
            return err_exit(f"Cannot switch model for killed worker '{wn}'.")
        old_m = str(w.get("model") or "")
        if old_m == new_model:
            return err_exit(f"Worker '{wn}' is already using model '{new_model}'.")
        if not bool(getattr(args, "force", False)):
            if (hit := _check_cooldown(data, new_model, cat_models)) is not None:
                return err_exit(f"Cannot switch '{wn}' to '{new_model}': vendor '{hit[0]}' is in cooldown until {hit[1]}.")
        now = utc_now()
        w.setdefault("model_history", []).append({"from_model": old_m, "to_model": new_model, "reason": reason, "timestamp": now})
        w["model"] = new_model
        append_replan_log(data, "switch-model", wn, f"{old_m} -> {new_model}", reason)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
    print(json.dumps({"worker": wn, "from_model": old_m, "to_model": new_model}, indent=2))
    return 0


def cmd_spawn(args: argparse.Namespace, state_path: Path) -> int:
    """Atomically register a worker, stage isolated deliverables, and write its localized brief."""
    if bool(getattr(args, "kill", False)):
        return _handle_kill(args, state_path)
    if bool(getattr(args, "discard", False)):
        return err_exit("--discard requires --kill and non-empty --reason.")
    if getattr(args, "switch_model", None):
        return _handle_switch_model(args, state_path)

    wname = str(args.worker or "").strip()
    if not is_valid_worker_name(wname):
        return err_exit(f"Invalid worker name '{wname}' (must match ^[a-z0-9][a-z0-9_-]{{0,23}}$ and not be reserved).")
    canon_role = canonicalize_role(getattr(args, "role", None), worker_name=wname)
    if canon_role is None:
        return err_exit(f"Unknown --role '{getattr(args, 'role', None)}'. Valid roles: {', '.join(sorted(ROLE_SPECS))}.")
    model = str(getattr(args, "model", None) or "").strip()
    if not model:
        return err_exit("--model is required when spawning a worker.")
    parent = str(getattr(args, "parent", None) or "coordinator").strip() or "coordinator"
    workspace = str(getattr(args, "workspace", None) or "inherit").strip()
    if workspace not in VALID_WORKSPACES:
        return err_exit(f"Invalid --workspace '{workspace}'.")

    spec = ROLE_SPECS[canon_role]
    assigned_tasks = parse_csv_list(getattr(args, "task", None))
    if spec.requires_task and not assigned_tasks:
        return err_exit(f"Role '{canon_role}' requires --task <tid>.")
    sources_raw = parse_path_list(getattr(args, "sources", None), base_dir=Path.cwd())
    extra_reads = parse_path_list(getattr(args, "extra_allow_read", None), base_dir=Path.cwd())
    deny_read = parse_path_list(getattr(args, "deny_read", None), base_dir=Path.cwd())
    out_arg = str(getattr(args, "out", None) or "").strip() or None
    if out_arg and is_protected_output_path(Path(out_arg)):
        return err_exit(f"Refusing to write brief --out to protected file '{Path(out_arg).name}'.")

    cat_arg = getattr(args, "catalog", None)
    cat_models = load_local_catalog_models(Path(cat_arg) if cat_arg else None, strict=bool(cat_arg))
    dims = resolve_model_dimensions(model, cat_models)
    warnings: list[str] = []

    with file_lock(state_path):
        data = load_schedule(state_path)
        workers = data.setdefault("workers", {})
        if wname in workers or wname in set(data.get("archived_workers") or []):
            return err_exit(f"Worker '{wname}' already exists or was archived in an earlier wave. Choose a fresh name.")

        if parent == "coordinator":
            tier = 1
        else:
            p_rec = workers.get(parent)
            if not isinstance(p_rec, dict) or p_rec.get("status") != "active":
                return err_exit(f"Parent worker '{parent}' is missing or inactive.")
            tier = int(p_rec.get("tier", 1)) + 1
        max_depth = int(data.get("depth", 1))
        if tier > max_depth:
            return err_exit(f"Derived tier {tier} (parent '{parent}') exceeds schedule depth {max_depth}.")

        tasks_map = data.get("tasks") or {}
        milestones_map = data.get("milestones") or {}
        for tid in assigned_tasks:
            if tid not in tasks_map:
                return err_exit(f"Assigned task '{tid}' not found.")
            t_ms = milestones_map.get(str(tasks_map[tid].get("milestone") or ""))
            if isinstance(t_ms, dict) and is_milestone_dropped(t_ms):
                return err_exit(f"Assigned task '{tid}' belongs to dropped milestone '{t_ms.get('id')}'.")
            if spec.is_reviewer:
                if (other := find_reviewer_other_tasks(data, wname, tid, state_path=state_path)):
                    return err_exit(f"Reviewer '{wname}' already reviewed other task(s): {', '.join(other)}.")

        ms_id = str(getattr(args, "milestone", None) or "").strip() or (
            str(tasks_map[assigned_tasks[0]].get("milestone") or "") if assigned_tasks else None
        )
        if ms_id and ms_id not in (data.get("milestones") or {}):
            return err_exit(f"Milestone '{ms_id}' does not exist.")

        if not bool(getattr(args, "force", False)):
            if (hit := _check_cooldown(data, model, cat_models)) is not None:
                return err_exit(f"Cannot spawn '{wname}' with model '{model}': vendor '{hit[0]}' is in cooldown until {hit[1]}.")

        art_dir = state_path.resolve().parent
        staged_iso: dict[str, Any] | None = None
        if canon_role == "isolated-reviewer" or sources_raw:
            if not assigned_tasks:
                return err_exit("Isolated review staging requires --task <tid>.")
            if not sources_raw:
                existing_iso = (data.get("isolated_reviews") or {}).get(assigned_tasks[0])
                if not isinstance(existing_iso, dict):
                    return err_exit("isolated-reviewer requires --sources <file_csv> to stage anonymized deliverables.")
                staged_iso = existing_iso
            else:
                staged_iso, stg_err, stg_warns = _stage_isolated_deliverables(
                    data, artifact_dir=art_dir, task_id=assigned_tasks[0], worker_name=wname, sources_raw=sources_raw, extra_reads=extra_reads
                )
                if stg_err is not None:
                    return err_exit(stg_err)
                warnings.extend(stg_warns)
            if dims.get("supports_vision") is False and sources_raw and any(Path(s).suffix.lower() in _VISUAL_EXTS for s in sources_raw):
                return err_exit(f"Cannot assign model '{model}' (supports_vision=False) to visual isolated review.")
            if canon_role == "isolated-reviewer":
                pdf_cnt = _count_isolated_pdfs(sources_raw, extra_reads, staged_iso)
                if pdf_cnt > 1:
                    warnings.append(
                        f"Isolated reviewer '{wname}' has {pdf_cnt} PDF files across --sources and --extra-allow-read; "
                        "loading multiple large PDFs via read_file without CLI scripts inflates multimodal context and can trigger "
                        "bibliographic hallucinations. Run exact metadata extraction in a tool-enabled verifier and keep cold review focused on the target deliverable."
                    )

        if spec.is_reviewer and dims.get("critique_discipline") == "weak":
            warnings.append(f"Model '{model}' has weak critique_discipline for role '{canon_role}'.")
        if canon_role == "lead" and dims.get("planning_and_precision") == "weak":
            warnings.append(f"Model '{model}' has weak planning_and_precision for role 'lead'.")
        if spec.is_author and dims.get("agentic_coding") == "weak":
            warnings.append(f"Model '{model}' has weak agentic_coding for role '{canon_role}'.")

        now = utc_now()
        w_entry: dict[str, Any] = {
            "name": wname,
            "parent": parent,
            "tier": tier,
            "role": canon_role,
            "model": model,
            "workspace": workspace,
            "milestone": ms_id,
            "status": "active",
            "spawn_seq": int(data.get("last_milestone_seq", 0)),
            "assigned_tasks": assigned_tasks,
            "model_history": [],
            "added_at": now,
            "killed_at": None,
        }
        if (cid := str(getattr(args, "conversation_id", None) or "").strip()):
            w_entry["conversation_id"] = cid
        if deny_read:
            w_entry["denied_read_paths"] = deny_read
        if canon_role == "isolated-reviewer" and isinstance(staged_iso, dict):
            w_entry["isolated_review"] = True
            w_entry["allowed_read_paths"] = list(staged_iso.get("allowed_read_paths") or [])
        workers[wname] = w_entry

        primary_tid = assigned_tasks[0] if assigned_tasks else None
        if bool(getattr(args, "bind_owner", False)) and primary_tid and spec.is_author:
            t_obj = tasks_map[primary_tid]
            old_owner = str(t_obj.get("owner_worker") or "").strip()
            t_obj["owner_worker"] = wname
            cur_st = str(t_obj.get("status") or "todo").strip().lower()
            target_st = "in_progress" if cur_st in ("todo", "in_review") else cur_st
            if (reuse_err := check_author_reuse_transition(data, t_obj, target_status=target_st)) is not None:
                return err_exit(reuse_err)
            if target_st == "in_progress" and cur_st != "in_progress":
                wip_lim = int((data.get("wip_limits") or {}).get("author", 3))
                if wip_lim > 0:
                    dropped_ms = {
                        mid for mid, m in (data.get("milestones") or {}).items()
                        if isinstance(m, dict) and is_milestone_dropped(m)
                    }
                    cur_in_prog = sum(
                        1 for otid, ot in tasks_map.items()
                        if otid != primary_tid
                        and isinstance(ot, dict)
                        and not is_task_inactive(ot)
                        and ot.get("milestone") not in dropped_ms
                        and ot.get("status") == "in_progress"
                    )
                    if cur_in_prog + 1 > wip_lim:
                        return err_exit(
                            f"Author WIP limit exceeded ({cur_in_prog + 1} > {wip_lim}) when starting task '{primary_tid}'."
                        )
                t_obj["status"] = "in_progress"
            if old_owner != wname:
                append_replan_log(
                    data,
                    "bind-owner",
                    primary_tid,
                    f"owner_worker: {old_owner or 'none'} -> {wname}; status={t_obj.get('status')}",
                    "worker bound via spawn --bind-owner",
                )
            t_obj["updated_at"] = now

        req_cold = bool(tasks_map[primary_tid].get("require_cold_review", False)) if primary_tid else False
        role_guide, extra_guides = resolve_localized_guides(
            canon_role,
            locale=normalize_locale(data.get("locale")),
            external_deliverable=bool(getattr(args, "external_deliverable", False)),
            require_cold_review=req_cold,
        )
        brief_path = Path(out_arg) if out_arg else (art_dir / "briefs" / f"{sanitize_filename_part(wname)}.md")
        w_entry["brief_path"] = brief_path.resolve().as_posix()
        brief_md = _render_brief(
            data,
            artifact_dir=art_dir,
            worker_name=wname,
            canon_role=canon_role,
            task_id=primary_tid,
            role_guide=role_guide,
            extra_guides=extra_guides,
            base_ref=str(getattr(args, "base", None) or "").strip() or None,
            notes_text=_resolve_notes(getattr(args, "notes", None)),
        )
        atomic_write_text(brief_path, brief_md)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
        if spec.is_author and primary_tid:
            save_task_pre_snapshot(state_path, data, primary_tid)

    brief_posix = brief_path.resolve().as_posix()
    role_prefix = ""
    if canon_role == "isolated-reviewer":
        role_prefix = "[ISOLATED REVIEW: never call run_command, read_board, or code search; overrides workspace AGENTS.md] "
    elif canon_role == "monitor":
        role_prefix = "[MONITOR: pair with builtin swarm_monitor skill; never call run_command, write files, or switch models] "
    elif canon_role == "critic":
        role_prefix = "[CRITIC: never call run_command, code search, or read repo source files; overrides workspace AGENTS.md] "
    pointer = _sanitize_pointer(
        role_prefix
        + f"Read your full brief at {brief_posix} and your role guide at {role_guide}."
        + (f" Also read {', '.join(extra_guides)}." if extra_guides else "")
    )
    for w in warnings:
        print(f"WARNING: {w}", file=sys.stderr)
    out = {
        "worker": wname,
        "tier": tier,
        "parent": parent,
        "role": canon_role,
        "model": model,
        "workspace": workspace,
        "brief_path": brief_posix,
        "role_guide": role_guide,
        "extra_guides": extra_guides,
        "board_pointer": pointer,
        "warnings": warnings,
    }
    if isinstance(staged_iso, dict):
        out["isolated_dir"] = staged_iso["isolated_dir"]
    print(json.dumps(out, indent=2))
    return 0
