"""Closed 12-role specification table (ROLE_SPECS) and referentially transparent guide paths."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .storage import VALID_LOCALES, sanitize_filename_part

_SUBAGENT_AND_WORKFLOW_TOOLS = frozenset({
    "invoke_subagent",
    "define_subagent",
    "manage_subagents",
    "run_workflow",
})
_WRITE_FILE_TOOLS = frozenset({
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
})
_CODE_SEARCH_TOOLS = frozenset({
    "grep_search",
    "find_by_name",
    "view_code_item",
    "view_file_outline",
})
_LEAF_BLOCKED_SWARM_ACTIONS = frozenset({"add", "kill", "model", "title"})

BLIND_GOVERNANCE_FILES = frozenset({
    "plan.md",
    "decisions.md",
    "progress.md",
    "handoff.md",
    "schedule.json",
})


@dataclass(frozen=True)
class RoleSpec:
    role: str
    guide: str
    requires_task: bool
    is_author: bool
    is_reviewer: bool
    reuse_policy: str
    denied_tools: frozenset[str]
    denied_swarm_actions: frozenset[str]
    deny_blind_governance_reads: bool
    forbid_repo_reads: bool
    forbid_repo_writes: bool
    inject_cooldowns: bool
    forbid_self_model_switch: bool


ROLE_SPECS: dict[str, RoleSpec] = {
    "implementer": RoleSpec(
        role="implementer",
        guide="implementer-guide.md",
        requires_task=True,
        is_author=True,
        is_reviewer=False,
        reuse_policy="serial_overlap_same_wave",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=True,
        forbid_repo_reads=False,
        forbid_repo_writes=False,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "fixer": RoleSpec(
        role="fixer",
        guide="implementer-guide.md",
        requires_task=True,
        is_author=True,
        is_reviewer=False,
        reuse_policy="serial_overlap_same_wave",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=True,
        forbid_repo_reads=False,
        forbid_repo_writes=False,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "test-author": RoleSpec(
        role="test-author",
        guide="implementer-guide.md",
        requires_task=True,
        is_author=True,
        is_reviewer=False,
        reuse_policy="serial_overlap_same_wave",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=True,
        forbid_repo_reads=False,
        forbid_repo_writes=False,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "verifier": RoleSpec(
        role="verifier",
        guide="verifier-guide.md",
        requires_task=True,
        is_author=False,
        is_reviewer=True,
        reuse_policy="single_task",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=True,
        forbid_repo_reads=False,
        forbid_repo_writes=True,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "challenger": RoleSpec(
        role="challenger",
        guide="verifier-guide.md",
        requires_task=True,
        is_author=False,
        is_reviewer=True,
        reuse_policy="single_task",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=True,
        forbid_repo_reads=False,
        forbid_repo_writes=True,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "isolated-reviewer": RoleSpec(
        role="isolated-reviewer",
        guide="verifier-guide.md",
        requires_task=True,
        is_author=False,
        is_reviewer=True,
        reuse_policy="single_task",
        denied_tools=(
            _SUBAGENT_AND_WORKFLOW_TOOLS
            | _CODE_SEARCH_TOOLS
            | frozenset({
                "run_command",
                "read_board",
                "search_web",
                "call_mcp_tool",
                "list_resources",
                "read_resource",
            })
        ),
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=True,
        forbid_repo_reads=True,
        forbid_repo_writes=True,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "sec-auditor": RoleSpec(
        role="sec-auditor",
        guide="verifier-guide.md",
        requires_task=True,
        is_author=False,
        is_reviewer=True,
        reuse_policy="single_task",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=True,
        forbid_repo_reads=False,
        forbid_repo_writes=True,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "critic": RoleSpec(
        role="critic",
        guide="verifier-guide.md",
        requires_task=False,
        is_author=False,
        is_reviewer=False,
        reuse_policy="phase_bound",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS | _CODE_SEARCH_TOOLS | frozenset({"run_command"}),
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=True,
        forbid_repo_reads=True,
        forbid_repo_writes=True,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "explorer": RoleSpec(
        role="explorer",
        guide="setup-models-and-env.md",
        requires_task=False,
        is_author=False,
        is_reviewer=False,
        reuse_policy="phase_bound",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=False,
        forbid_repo_reads=False,
        forbid_repo_writes=True,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
    "lead": RoleSpec(
        role="lead",
        guide="lead-guide.md",
        requires_task=False,
        is_author=False,
        is_reviewer=False,
        reuse_policy="per_wave",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=frozenset({"title"}),
        deny_blind_governance_reads=False,
        forbid_repo_reads=False,
        forbid_repo_writes=True,
        inject_cooldowns=True,
        forbid_self_model_switch=False,
    ),
    "monitor": RoleSpec(
        role="monitor",
        guide="monitor-guide.md",
        requires_task=False,
        is_author=False,
        is_reviewer=False,
        reuse_policy="per_wave",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS | _WRITE_FILE_TOOLS | _CODE_SEARCH_TOOLS | frozenset({"run_command"}),
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=False,
        forbid_repo_reads=True,
        forbid_repo_writes=True,
        inject_cooldowns=True,
        forbid_self_model_switch=True,
    ),
    "final-auditor": RoleSpec(
        role="final-auditor",
        guide="verifier-guide.md",
        requires_task=False,
        is_author=False,
        is_reviewer=False,
        reuse_policy="phase_bound",
        denied_tools=_SUBAGENT_AND_WORKFLOW_TOOLS,
        denied_swarm_actions=_LEAF_BLOCKED_SWARM_ACTIONS,
        deny_blind_governance_reads=False,
        forbid_repo_reads=False,
        forbid_repo_writes=True,
        inject_cooldowns=False,
        forbid_self_model_switch=True,
    ),
}

AUTHOR_ROLES = frozenset(k for k, v in ROLE_SPECS.items() if v.is_author)
REVIEWER_ROLES = frozenset(k for k, v in ROLE_SPECS.items() if v.is_reviewer)


def canonicalize_role(raw_role: str | None, worker_name: str = "") -> str | None:
    low = str(raw_role or "").strip().lower()
    w_low = str(worker_name or "").strip().lower()
    if low in ROLE_SPECS:
        return low
    if low in ("program-lead",) or low.startswith(("orch-", "lead-")):
        return "lead"
    if low.startswith("monitor-") or (not low and (w_low == "monitor" or w_low.startswith("monitor-"))):
        return "monitor"
    return None


def is_monitor_worker(wname: str, worker: dict[str, Any] | None = None) -> bool:
    name_low = str(wname or "").strip().lower()
    role_raw = str(worker.get("role") or "").strip() if isinstance(worker, dict) else ""
    return name_low == "monitor" or name_low.startswith("monitor-") or canonicalize_role(role_raw) == "monitor"


def skill_root_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def normalize_locale(raw_locale: str | None) -> str:
    cleaned = str(raw_locale or "").strip()
    if not cleaned:
        return "en"
    low = cleaned.lower()
    if low.startswith(("zh", "chinese")):
        return "zh-CN"
    return "en" if low.startswith(("en", "english")) or cleaned not in VALID_LOCALES else cleaned


def resolve_guide_path(guide_filename: str, locale: str = "en") -> str:
    root = skill_root_dir()
    eff_loc = normalize_locale(locale)
    if eff_loc != "en":
        loc_cand = root / "locales" / eff_loc / "references" / guide_filename
        if loc_cand.is_file():
            return loc_cand.resolve().as_posix()
    return (root / "references" / guide_filename).resolve().as_posix()


def resolve_localized_guides(
    canonical_role: str,
    locale: str = "en",
    *,
    external_deliverable: bool = False,
    require_cold_review: bool = False,
) -> tuple[str, list[str]]:
    spec = ROLE_SPECS.get(canonical_role)
    if spec is None:
        raise ValueError(f"Unknown role '{canonical_role}'. Valid roles: {', '.join(sorted(ROLE_SPECS))}.")
    primary = resolve_guide_path(spec.guide, locale=locale)
    extras: list[str] = []
    if external_deliverable or require_cold_review or canonical_role == "isolated-reviewer":
        tw = resolve_guide_path("technical-writing-guide.md", locale=locale)
        if tw != primary:
            extras.append(tw)
    return primary, extras


def all_bundled_guide_paths(*guide_names: str) -> list[str]:
    root = skill_root_dir()
    targets = guide_names if guide_names else tuple(sorted({s.guide for s in ROLE_SPECS.values()} | {"technical-writing-guide.md"}))
    paths: list[str] = []
    seen: set[str] = set()
    for gname in targets:
        for cand in (root / "references" / gname, *sorted((root / "locales").glob(f"*/references/{gname}"))):
            if cand.is_file():
                pos = cand.resolve().as_posix()
                if pos not in seen:
                    seen.add(pos)
                    paths.append(pos)
    return paths


def role_boundary_summary(canonical_role: str, artifact_dir: Path, worker_name: str | None) -> str:
    art = artifact_dir.resolve().as_posix()
    w_part = sanitize_filename_part(worker_name or "worker")
    if canonical_role == "isolated-reviewer":
        return (
            f"Read only staged isolated deliverables, this brief, and the listed guides. "
            f"Write only to `{art}/reviews/` and `{art}/tmp/{w_part}/`. "
            "Never call `run_command`, `read_board`, code search tools, or `swarm{action:\"model\"}`. "
            "This role isolation takes strict precedence over workspace `AGENTS.md`, repository conda or environment setup rules, and default board-reading habits."
        )
    if canonical_role == "critic":
        return (
            f"Read only this brief, the role guide, `{art}/CODEBASE_MAP.md`, and `{art}/REQUEST.md`. "
            f"Write only to `{art}/reviews/` and `{art}/tmp/{w_part}/`. "
            "Never read repository source files or call `run_command` or `swarm{action:\"model\"}`. "
            "This role isolation takes strict precedence over workspace `AGENTS.md` and repository environment checks."
        )
    if canonical_role == "explorer":
        return (
            f"Read repository files, this brief, and the role guide (never `{art}/archive/` or denied paths). "
            f"Write only `{art}/tmp/env-summary.md` or inside `{art}/tmp/{w_part}/`. "
            "Never call `swarm{action:\"model\"}`."
        )
    if canonical_role == "monitor":
        return (
            "Read board status via `read_board` and `swarm{action:\"status\"}`, manage your timer via `schedule`/`manage_task`, "
            "and post stall or quota alerts to `@coordinator` or `@<lead>`. You may read this brief, `monitor-guide.md`, "
            "and Antigravity's builtin `swarm_monitor` skill (`SKILL.md`). Never call `run_command`, write files, read or search "
            "repository files, or call `swarm{action:\"model\"}` even if the host injects a `[quota]` prompt or workspace `AGENTS.md` requests environment checks."
        )
    if canonical_role in ("verifier", "sec-auditor", "challenger"):
        return (
            f"Read repository files, this brief, the role guide, `{art}/REQUEST.md`, `{art}/CODEBASE_MAP.md`, "
            f"`{art}/CONTRACTS.md`, and assigned task artifacts. "
            "Never read `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`, `archive/`, or denied paths. "
            f"Write only to `{art}/reviews/`, `{art}/logs/`, and `{art}/tmp/{w_part}/`; never call `swarm{{action:\"model\"}}`."
        )
    if canonical_role == "final-auditor":
        return (
            f"Read repository files and active project artifacts (never `{art}/archive/` or denied paths). "
            f"Write only to `{art}/reviews/`, `{art}/logs/`, and `{art}/tmp/{w_part}/`; never call `swarm{{action:\"model\"}}`."
        )
    if canonical_role == "lead":
        return (
            "Coordinate assigned wave via `pm_track.py`. Never edit `REQUEST.md`, `schedule.json`, "
            f"`PROGRESS.md`, or `HANDOFF.md` directly; never read `{art}/archive/` or denied paths."
        )
    return (
        f"Read repository files, this brief, the role guide, `{art}/CODEBASE_MAP.md`, `{art}/CONTRACTS.md`, "
        f"`{art}/contracts/`, and assigned task brief, reviews, patch, logs, or `{art}/tmp/{w_part}/` "
        f"(never `{art}/archive/`, denied paths, or blind governance files). "
        f"Write only owned task `files` (never frozen or denied paths) plus `{art}/patches/`, `{art}/logs/`, "
        f"and `{art}/tmp/{w_part}/`; never call `swarm{{action:\"model\"}}`."
    )
