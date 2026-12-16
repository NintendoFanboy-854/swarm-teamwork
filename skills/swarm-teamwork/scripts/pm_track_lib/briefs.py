"""Deterministic Markdown brief generator (write-brief) for swarm-teamwork."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
from typing import Any

from .storage import (
    atomic_write_text,
    err_exit as _err,
    file_lock,
    load_schedule,
    run_git_cmd,
    sanitize_filename_part,
)

_AUTHOR_ROLES = frozenset({"implementer", "fixer", "test-author"})
_NON_TASK_ROLES = frozenset({"explorer", "critic", "final-auditor", "lead", "program-lead", "monitor"})
_INTEGRITY_RULES: dict[str, str] = {
    "development": "Verify behavior with real tests and logs; never bypass checks.",
    "demo": "Validate real executable paths and visible outputs without fabricated metrics.",
    "benchmark": "Measure against primary references and record exact metrics without tuning shortcuts.",
}


def _references_dir() -> Path:
    """Return the bundled references/ directory path."""
    return Path(__file__).resolve().parents[2] / "references"


def _is_non_task_role(role_low: str) -> bool:
    """Return True if role_low is permitted to generate a worker brief without --task."""
    return (
        role_low in _NON_TASK_ROLES
        or role_low.startswith("orch-")
        or role_low.startswith("lead-")
        or role_low.startswith("monitor-")
    )


def _resolve_role_guides(
    role_low: str,
    *,
    external_deliverable: bool = False,
    require_cold_review: bool = False,
) -> tuple[str, list[str]]:
    """Return (primary_role_guide_posix, extra_guides_posix) for role_low."""
    refs = _references_dir()
    if role_low in ("verifier", "challenger", "isolated-reviewer", "sec-auditor", "final-auditor", "critic"):
        primary_name = "verifier-guide.md"
    elif role_low in ("lead", "program-lead") or role_low.startswith(("orch-", "lead-")):
        primary_name = "lead-guide.md"
    elif role_low in ("explorer", "setup"):
        primary_name = "setup-models-and-env.md"
    else:
        primary_name = "implementer-guide.md"

    primary_path = (refs / primary_name).resolve().as_posix()
    extra_guides: list[str] = []
    if external_deliverable or require_cold_review or role_low == "isolated-reviewer":
        tw_path = (refs / "technical-writing-guide.md").resolve().as_posix()
        if tw_path != primary_path:
            extra_guides.append(tw_path)
    return primary_path, extra_guides


def _resolve_git_head(
    repo_dir: str | None, ssh_host: str | None = None
) -> str | None:
    """Resolve git HEAD SHA for repo_dir, or return None if unavailable."""
    cleaned_repo = str(repo_dir or "").strip()
    if not cleaned_repo:
        return None
    host = str(ssh_host or "").strip()
    if host:
        if shutil.which("ssh") is None:
            return None
    else:
        repo_path = Path(cleaned_repo)
        if not repo_path.exists() or not repo_path.is_dir() or shutil.which("git") is None:
            return None
    proc = run_git_cmd(cleaned_repo, ["rev-parse", "HEAD"], ssh_host=host or None)
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").strip() or None


def _resolve_notes_text(raw_notes: str | None) -> str:
    """Load UTF-8 contents when raw_notes points to an existing file, else return literal text."""
    cleaned = str(raw_notes or "").strip()
    if not cleaned:
        return ""
    if "\n" not in cleaned and "\r" not in cleaned and len(cleaned) < 1024:
        try:
            cand = Path(cleaned)
            if cand.exists() and cand.is_file():
                return cand.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return cleaned


def _format_metric_bounds(name: str, baselines: dict[str, Any]) -> str:
    """Format canonical min/max metric bounds for brief display."""
    base = baselines.get(name) if isinstance(baselines, dict) else None
    if not isinstance(base, dict):
        return f"`{name}` (no registered baseline)"
    min_v = base.get("min")
    max_v = base.get("max")
    unit = str(base.get("unit") or "").strip()
    suffix = f" {unit}" if unit else ""
    if min_v is not None and max_v is not None:
        return f"`{name}`: [{float(min_v):g}, {float(max_v):g}]{suffix}"
    if min_v is not None:
        return f"`{name}`: >= {float(min_v):g}{suffix}"
    if max_v is not None:
        return f"`{name}`: <= {float(max_v):g}{suffix}"
    return f"`{name}` (no registered bounds)"


def _role_boundary_summary(role_low: str, artifact_dir: Path, worker_name: str | None) -> str:
    """Return a concise literal read/write boundary summary for role_low."""
    art = artifact_dir.resolve().as_posix()
    w_part = sanitize_filename_part(worker_name) if worker_name else "<worker>"
    if role_low == "isolated-reviewer":
        return (
            f"Read only staged isolated deliverables, this brief, and the listed guides. "
            f"Write only to `{art}/reviews/` and `{art}/tmp/{w_part}/`. "
            "No repository, source code, board, or shell access."
        )
    if role_low == "critic":
        return (
            f"Read only this brief, the role guide, `{art}/CODEBASE_MAP.md`, and `{art}/REQUEST.md`. "
            f"Write only to `{art}/reviews/` and `{art}/tmp/{w_part}/`. "
            "No repository reads or shell commands."
        )
    if role_low == "explorer":
        return (
            f"Read repository files, this brief, and the role guide (never `{art}/archive/` or denied paths). "
            f"Write only `{art}/tmp/env-summary.md` or inside `{art}/tmp/{w_part}/`."
        )
    if role_low in ("verifier", "sec-auditor", "challenger"):
        return (
            f"Read repository files, this brief, the role guide, `{art}/REQUEST.md`, `{art}/CODEBASE_MAP.md`, "
            f"`{art}/CONTRACTS.md`, and assigned task artifacts. "
            "Never read `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`, or `archive/`. "
            f"Write only to `{art}/reviews/`, `{art}/logs/`, and `{art}/tmp/{w_part}/`."
        )
    if role_low == "final-auditor":
        return (
            f"Read repository files and active project artifacts (never `{art}/archive/`). "
            f"Write only to `{art}/reviews/`, `{art}/logs/`, and `{art}/tmp/{w_part}/`."
        )
    if role_low in ("lead", "program-lead") or role_low.startswith(("orch-", "lead-")):
        return (
            "Coordinate assigned wave via `pm_track.py`. Never edit `REQUEST.md`, `schedule.json`, "
            f"`PROGRESS.md`, or `HANDOFF.md` directly; never read `{art}/archive/` or denied paths."
        )
    return (
        f"Read repository files, this brief, the role guide, `{art}/CODEBASE_MAP.md`, `{art}/CONTRACTS.md`, "
        f"`{art}/contracts/`, and assigned task brief, reviews, patch, logs, or `{art}/tmp/{w_part}/` "
        f"(never `{art}/archive/` or unassigned project artifacts). "
        f"Write only owned task `files` (never frozen or denied paths) plus `{art}/patches/`, `{art}/logs/`, and `{art}/tmp/{w_part}/`."
    )


def _sanitize_pointer(text: str) -> str:
    """Enforce board_pointer invariants: single line, < 500 chars, no fences, '!', or em-dash."""
    cleaned = (
        text.replace("\r", " ")
        .replace("\n", " ")
        .replace("```", "")
        .replace("~~~", "")
        .replace("!", "")
        .replace("\u2014", "-")
    )
    cleaned = " ".join(cleaned.split())
    if len(cleaned) >= 500:
        cleaned = cleaned[:496].rstrip() + "..."
    return cleaned


def _build_board_pointer(
    brief_posix: str,
    role_guide_posix: str,
    extra_guides: list[str],
) -> str:
    """Build a compact < 500 char single-line board pointer for swarm add."""
    parts = [f"Read your full brief at {brief_posix} and your role guide at {role_guide_posix}."]
    if extra_guides:
        extra_str = ", ".join(extra_guides)
        cand = f"{parts[0]} Also read {extra_str}."
        if len(_sanitize_pointer(cand)) < 500:
            return _sanitize_pointer(cand)
    base = _sanitize_pointer(parts[0])
    if len(base) < 500:
        return base
    return _sanitize_pointer(f"Read your full brief at {brief_posix}.")


def _resolve_brief_target(
    data: dict[str, Any],
    *,
    task_id: str | None = None,
    worker_name: str | None = None,
    role: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, str, str, bool]:
    """Resolve (task_obj, eff_worker, eff_role, role_low, explicit_worker) or raise ValueError."""
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}

    clean_tid = str(task_id or "").strip() or None
    clean_worker = str(worker_name or "").strip() or None
    clean_role = str(role or "").strip() or None
    explicit_worker = clean_worker is not None

    if not clean_tid and not clean_worker:
        raise ValueError("Specify --task <tid> or --worker <wname>.")

    task_obj: dict[str, Any] | None = None
    if clean_tid is not None:
        raw_task = tasks.get(clean_tid)
        if not isinstance(raw_task, dict):
            raise ValueError(f"Task '{clean_tid}' not found.")
        task_obj = raw_task

    if clean_tid is not None and clean_worker is None:
        if clean_role is None or clean_role.lower() in _AUTHOR_ROLES:
            owner = str(task_obj.get("owner_worker") or "").strip() if task_obj else ""
            if owner:
                clean_worker = owner

    worker_obj = workers.get(clean_worker) if clean_worker and isinstance(workers, dict) else None
    if clean_role is None:
        if isinstance(worker_obj, dict) and str(worker_obj.get("role") or "").strip():
            clean_role = str(worker_obj["role"]).strip()
        elif clean_tid is not None:
            clean_role = "implementer"
        else:
            raise ValueError(
                f"Worker '{clean_worker}' is not registered with a role; pass --role <role>."
            )

    role_low = clean_role.lower()
    if clean_tid is None and not _is_non_task_role(role_low):
        raise ValueError(
            f"--task <tid> is required for role '{clean_role}'. "
            "Omitting --task is allowed only for non-task roles (explorer, critic, final-auditor, lead)."
        )

    return task_obj, clean_worker, clean_role, role_low, explicit_worker


def _default_brief_out_path(
    artifact_dir: Path,
    *,
    task_id: str | None,
    worker_name: str | None,
    role_low: str,
    explicit_worker: bool,
) -> Path:
    """Compute default deterministic output path under <artifact_dir>/briefs/."""
    briefs_dir = artifact_dir / "briefs"
    if task_id and role_low in ("implementer", "test-author"):
        return briefs_dir / f"{sanitize_filename_part(task_id)}.md"
    if task_id and role_low == "isolated-reviewer" and not explicit_worker:
        return briefs_dir / f"{sanitize_filename_part(task_id)}-isolated-reviewer.md"
    if worker_name:
        return briefs_dir / f"{sanitize_filename_part(worker_name)}.md"
    return briefs_dir / f"{sanitize_filename_part(task_id or 'task')}-{sanitize_filename_part(role_low)}.md"


def render_brief_markdown(
    data: dict[str, Any],
    *,
    artifact_dir: Path,
    task_id: str | None = None,
    worker_name: str | None = None,
    role: str | None = None,
    base_ref: str | None = None,
    notes: str | None = None,
    external_deliverable: bool = False,
) -> str:
    """Render deterministic Markdown for a task or worker brief."""
    task_obj, eff_worker, eff_role, role_low, _ = _resolve_brief_target(
        data, task_id=task_id, worker_name=worker_name, role=role
    )
    clean_tid = str(task_id or "").strip() or None
    require_cold = bool(task_obj.get("require_cold_review", False)) if task_obj else False
    role_guide, extra_guides = _resolve_role_guides(
        role_low,
        external_deliverable=external_deliverable,
        require_cold_review=require_cold,
    )

    project = str(data.get("project") or "Unnamed Project").strip()
    integrity_mode = str(data.get("integrity_mode") or "development").strip().lower()
    integrity_rule = _INTEGRITY_RULES.get(integrity_mode, _INTEGRITY_RULES["development"])
    notes_text = _resolve_notes_text(notes)
    boundary = _role_boundary_summary(role_low, artifact_dir, eff_worker)

    subject = clean_tid if clean_tid else (eff_worker or eff_role)
    if role_low == "isolated-reviewer":
        lines: list[str] = [
            f"# Cold Review Brief: {subject}",
            "",
            f"- Role: `{eff_role}`",
        ]
        if eff_worker:
            lines.append(f"- Worker: `{eff_worker}`")
        if task_obj is not None and clean_tid is not None:
            lines.append(f"- Task: `{clean_tid}` ({str(task_obj.get('title') or '').strip()})")
        lines.extend(
            [
                f"- Integrity Mode: `{integrity_mode}` ({integrity_rule})",
                f"- Role Guide: `{role_guide}`",
            ]
        )
        for eg in extra_guides:
            lines.append(f"- Additional Guide: `{eg}`")
        lines.extend(["", "## Staged Deliverables", ""])

        iso_reviews = data.get("isolated_reviews") if isinstance(data.get("isolated_reviews"), dict) else {}
        staged_rec = iso_reviews.get(clean_tid) if clean_tid else None
        if isinstance(staged_rec, dict) and str(staged_rec.get("isolated_dir") or "").strip():
            iso_dir_str = str(staged_rec["isolated_dir"]).strip()
        else:
            safe_tid = sanitize_filename_part(clean_tid or "task")
            iso_dir_str = (artifact_dir / "isolated" / safe_tid).resolve().as_posix()
        lines.append(f"- Isolated directory: `{iso_dir_str}`")
        iso_dir_path = Path(iso_dir_str)
        if iso_dir_path.is_dir():
            staged_files = sorted(
                p.resolve().as_posix()
                for p in iso_dir_path.iterdir()
                if p.is_file() and p.name != "manifest.json"
            )
            for sf in staged_files:
                lines.append(f"- Deliverable: `{sf}`")

        lines.extend(["", "## Read and Write Boundary", "", boundary])
        if notes_text:
            lines.extend(["", "## Task Notes", "", notes_text])
        lines.append("")
        return "\n".join(lines)

    vcs = str(data.get("vcs") or "git").strip().lower()
    repo_dir = str(data.get("repo_dir") or "").strip() or None
    ssh_host = str(data.get("ssh_host") or "").strip() or None
    eff_base = str(base_ref or "").strip() or None
    if vcs == "git" and eff_base is None and repo_dir:
        eff_base = _resolve_git_head(repo_dir, ssh_host=ssh_host)

    lines = [
        f"# Brief: {subject}",
        "",
        f"- Project: {project}",
        f"- Role: `{eff_role}`",
    ]
    if eff_worker:
        lines.append(f"- Worker: `{eff_worker}`")
    if task_obj is not None and clean_tid is not None:
        lines.append(f"- Task: `{clean_tid}` ({str(task_obj.get('title') or '').strip()})")
        lines.append(f"- Milestone: `{str(task_obj.get('milestone') or '').strip()}`")
        lines.append(f"- Kind: `{str(task_obj.get('kind') or 'feature').strip()}`")
        deps = [str(d).strip() for d in (task_obj.get("deps") or []) if str(d).strip()]
        if deps:
            lines.append("- Dependencies: " + ", ".join(f"`{d}`" for d in deps))
    lines.append(f"- VCS Mode: `{vcs}`")
    if vcs == "git":
        lines.append(f"- Base Ref: `{eff_base}`" if eff_base else "- Base Ref: unset")
    if repo_dir:
        lines.append(f"- Repository Directory: `{repo_dir}`")
    lines.append(f"- Integrity Mode: `{integrity_mode}` ({integrity_rule})")
    lines.append(f"- Role Guide: `{role_guide}`")
    for eg in extra_guides:
        lines.append(f"- Additional Guide: `{eg}`")

    lines.extend(["", "## Read and Write Boundary", "", boundary])

    frozen_paths = [str(p).strip() for p in (data.get("frozen_paths") or []) if str(p).strip()]
    denied_paths = [str(p).strip() for p in (data.get("denied_paths") or []) if str(p).strip()]
    task_files = (
        [str(p).strip() for p in (task_obj.get("files") or []) if str(p).strip()]
        if task_obj is not None
        else []
    )
    if task_obj is not None or frozen_paths or denied_paths:
        lines.extend(["", "## Ownership and Path Boundaries", ""])
        if task_obj is not None:
            files_desc = ", ".join(f"`{p}`" for p in task_files) if task_files else "none"
            lines.append(f"- Owned files: {files_desc}")
        frozen_desc = ", ".join(f"`{p}`" for p in frozen_paths) if frozen_paths else "none"
        denied_desc = ", ".join(f"`{p}`" for p in denied_paths) if denied_paths else "none"
        lines.append(f"- Frozen paths: {frozen_desc}")
        lines.append(f"- Denied paths: {denied_desc}")

    reqs_map = data.get("requirements") if isinstance(data.get("requirements"), dict) else {}
    task_reqs = (
        [str(r).strip() for r in (task_obj.get("reqs") or []) if str(r).strip()]
        if task_obj is not None
        else []
    )
    active_wont = [
        (rid, reqs_map[rid])
        for rid in sorted(reqs_map)
        if isinstance(reqs_map[rid], dict)
        and reqs_map[rid].get("status") == "active"
        and reqs_map[rid].get("kind") == "wont"
    ]
    if task_reqs or active_wont:
        lines.extend(["", "## Requirements", ""])
        if task_reqs:
            for rid in task_reqs:
                rec = reqs_map.get(rid) if isinstance(reqs_map.get(rid), dict) else {}
                r_title = str(rec.get("title") or "").strip()
                r_kind = str(rec.get("kind") or "must").strip()
                lines.append(f"- `{rid}` [{r_kind}]: {r_title}" if r_title else f"- `{rid}` [{r_kind}]")
        if active_wont:
            lines.append("- Active exclusions (wont):")
            for rid, rec in active_wont:
                lines.append(f"  - `{rid}`: {str(rec.get('title') or '').strip()}")

    sources_map = data.get("sources") if isinstance(data.get("sources"), dict) else {}
    task_srcs = (
        [str(s).strip() for s in (task_obj.get("sources") or []) if str(s).strip()]
        if task_obj is not None
        else []
    )
    if task_srcs:
        lines.extend(["", "## External Sources", ""])
        for sid in task_srcs:
            src = sources_map.get(sid) if isinstance(sources_map.get(sid), dict) else {}
            tier = src.get("tier", "-")
            verified = "yes" if src.get("verified") else "no"
            s_title = str(src.get("title") or "").strip()
            locator = str(src.get("locator") or "").strip()
            lines.append(f"- `{sid}` (tier {tier}, verified={verified}): {s_title} (`{locator}`)")

    if task_obj is not None:
        baselines = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
        req_metrics = [str(m).strip() for m in (task_obj.get("required_metrics") or []) if str(m).strip()]
        review_lenses = [str(l).strip() for l in (task_obj.get("review_lenses") or []) if str(l).strip()]
        req_adv = bool(task_obj.get("require_adversarial", False))
        lines.extend(["", "## Verification and Review Gates", ""])
        if req_metrics:
            lines.append("- Required metrics:")
            for m_name in req_metrics:
                lines.append(f"  - {_format_metric_bounds(m_name, baselines)}")
        else:
            lines.append("- Required metrics: none")
        lenses_desc = ", ".join(f"`{l}`" for l in review_lenses) if review_lenses else "general"
        lines.append(f"- Review lenses: {lenses_desc}")
        lines.append(f"- Require adversarial probe: {'yes' if req_adv else 'no'}")
        lines.append(f"- Require cold review: {'yes' if require_cold else 'no'}")

    if notes_text:
        lines.extend(["", "## Task Notes", "", notes_text])

    lines.append("")
    return "\n".join(lines)


def write_task_or_worker_brief(
    data: dict[str, Any],
    state_path: Path,
    *,
    task_id: str | None = None,
    worker_name: str | None = None,
    role: str | None = None,
    base_ref: str | None = None,
    notes: str | None = None,
    external_deliverable: bool = False,
    out_path: str | Path | None = None,
) -> dict[str, Any]:
    """Render and atomically write a deterministic brief file, returning path and board pointer."""
    artifact_dir = state_path.resolve().parent
    task_obj, eff_worker, _, role_low, explicit_worker = _resolve_brief_target(
        data, task_id=task_id, worker_name=worker_name, role=role
    )
    clean_tid = str(task_id or "").strip() or None
    require_cold = bool(task_obj.get("require_cold_review", False)) if task_obj else False
    role_guide, extra_guides = _resolve_role_guides(
        role_low,
        external_deliverable=external_deliverable,
        require_cold_review=require_cold,
    )

    if out_path is not None and str(out_path).strip():
        dest = Path(str(out_path).strip())
    else:
        dest = _default_brief_out_path(
            artifact_dir,
            task_id=clean_tid,
            worker_name=eff_worker,
            role_low=role_low,
            explicit_worker=explicit_worker,
        )

    markdown = render_brief_markdown(
        data,
        artifact_dir=artifact_dir,
        task_id=clean_tid,
        worker_name=eff_worker,
        role=role,
        base_ref=base_ref,
        notes=notes,
        external_deliverable=external_deliverable,
    )
    atomic_write_text(dest, markdown)
    brief_posix = dest.resolve().as_posix()
    board_pointer = _build_board_pointer(brief_posix, role_guide, extra_guides)
    return {
        "brief_path": brief_posix,
        "role_guide": role_guide,
        "board_pointer": board_pointer,
    }


def cmd_write_brief(args: argparse.Namespace, state_path: Path) -> int:
    """CLI handler for 'pm_track.py write-brief'."""
    with file_lock(state_path):
        data = load_schedule(state_path)
    try:
        result = write_task_or_worker_brief(
            data,
            state_path,
            task_id=getattr(args, "task", None),
            worker_name=getattr(args, "worker", None),
            role=getattr(args, "role", None),
            base_ref=getattr(args, "base", None),
            notes=getattr(args, "notes", None),
            external_deliverable=bool(getattr(args, "external_deliverable", False)),
            out_path=getattr(args, "out", None),
        )
    except ValueError as exc:
        return _err(str(exc))
    print(json.dumps(result, indent=2))
    return 0
