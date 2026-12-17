"""Internal stdlib-only library package backing scripts/pm_track.py (v2.0.0)."""

from __future__ import annotations

from .close_wave_cmd import cmd_close_wave, render_handoff_markdown
from .gate_cmd import cmd_gate
from .plan_cmd import cmd_plan
from .probe_cmd import cmd_probe
from .render_view import cmd_view, render_progress_markdown
from .roles import AUTHOR_ROLES, REVIEWER_ROLES, ROLE_SPECS, canonicalize_role, is_monitor_worker, resolve_localized_guides
from .spawn_cmd import cmd_spawn
from .storage import (
    SCHEMA_VERSION,
    VALID_INTEGRITY_MODES,
    VALID_LOCALES,
    VALID_PROBE_KINDS,
    VALID_VCS_MODES,
    VALID_WORKSPACES,
    load_schedule,
    register_progress_renderer,
    save_schedule,
    sync_runtime_guards,
)
from .telemetry import (
    compute_model_stats,
    compute_project_cost_telemetry,
    compute_weighted_critical_path,
    sync_models_catalog,
)
from .transcript_audit import audit_worker_transcript, discover_swarm_members, resolve_transcript_files
from .validation import check_task_done_requirements, detect_cycles_kahn, validate_schedule
from .verify_cmd import cmd_verify, run_code_check
from .workspace_fs import (
    capture_code_roots_snapshot,
    capture_frozen_baseline,
    check_task_file_scope,
    detect_vacuous_probe_output,
    diff_task_snapshot,
    save_task_pre_snapshot,
    verify_frozen_baseline,
)

register_progress_renderer(render_progress_markdown)

__all__ = [
    "AUTHOR_ROLES",
    "REVIEWER_ROLES",
    "ROLE_SPECS",
    "SCHEMA_VERSION",
    "VALID_INTEGRITY_MODES",
    "VALID_LOCALES",
    "VALID_PROBE_KINDS",
    "VALID_VCS_MODES",
    "VALID_WORKSPACES",
    "audit_worker_transcript",
    "canonicalize_role",
    "capture_code_roots_snapshot",
    "capture_frozen_baseline",
    "check_task_done_requirements",
    "check_task_file_scope",
    "cmd_close_wave",
    "cmd_gate",
    "cmd_plan",
    "cmd_probe",
    "cmd_spawn",
    "cmd_verify",
    "cmd_view",
    "compute_model_stats",
    "compute_project_cost_telemetry",
    "compute_weighted_critical_path",
    "detect_cycles_kahn",
    "detect_vacuous_probe_output",
    "diff_task_snapshot",
    "discover_swarm_members",
    "is_monitor_worker",
    "load_schedule",
    "render_handoff_markdown",
    "render_progress_markdown",
    "resolve_localized_guides",
    "resolve_transcript_files",
    "run_code_check",
    "save_schedule",
    "save_task_pre_snapshot",
    "sync_models_catalog",
    "sync_runtime_guards",
    "validate_schedule",
    "verify_frozen_baseline",
]
