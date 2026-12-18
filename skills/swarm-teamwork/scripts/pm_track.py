#!/usr/bin/env python3
"""Swarm Teamwork v2.1.2 lifecycle CLI (7 commands, Python 3.10+ stdlib only)."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

if sys.version_info < (3, 10):
    sys.exit("Error: swarm-teamwork requires Python 3.10+.")

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from pm_track_lib import (  # noqa: E402
    VALID_PROBE_KINDS,
    VALID_VCS_MODES,
    VALID_WORKSPACES,
    cmd_close_wave,
    cmd_gate,
    cmd_plan,
    cmd_probe,
    cmd_spawn,
    cmd_verify,
    cmd_view,
)


def build_parser() -> argparse.ArgumentParser:
    file_parent = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    file_parent.add_argument(
        "-f", "--file", dest="sub_file", default=argparse.SUPPRESS,
        help="Path to schedule.json state file (default: schedule.json).",
    )

    parser = argparse.ArgumentParser(
        prog="pm_track.py",
        description="Swarm Teamwork v2.1.2 lifecycle CLI: probe, plan, spawn, verify, gate, close-wave, view.",
        allow_abbrev=False,
    )
    parser.add_argument("-f", "--file", default="schedule.json", help="Path to schedule.json state file.")
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. probe
    p_probe = sub.add_parser("probe", parents=[file_parent], help="Probe Python, hooks, schema v5, models, and quotas.")
    p_probe.add_argument("--repo-dir", default=None, help="Optional repository directory.")
    p_probe.add_argument("--ssh-host", default=None, help="Optional SSH host for remote git probe.")
    p_probe.add_argument("--vcs", choices=VALID_VCS_MODES, default="none", help="VCS mode to probe (default: none; never invokes git unless git).")
    p_probe.add_argument("--locale", default="auto", help="Guide locale (auto, en, or zh-CN).")
    p_probe.add_argument("--write-python-path", action="store_true", help="Write active Python path to <guards_dir>/python-path.txt.")
    p_probe.add_argument("--verify-hooks", action="store_true", help="Run isolated top-level PreToolUse hook self-test.")
    p_probe.add_argument("--plugin-dir", default=None, help="Plugin directory containing hooks.json.")
    p_probe.add_argument("--use-cache", action="store_true", help="Reuse valid 24h verify-hooks cache.")
    p_probe.add_argument("--check-schema", action="store_true", help="Validate schema_version 5 across schedule, catalog, and guards.")
    p_probe.add_argument("--artifact-dir", default=None, help="Artifact directory to inspect for schema checks.")
    p_probe.add_argument("--check-pypi", action="store_true", help="Probe PyPI reachability and latency.")
    p_probe.add_argument("--models-json", default=None, help="Live models/quota JSON string or file path.")
    p_probe.add_argument("--catalog", default=None, help="Path to model-catalog.json.")
    p_probe.add_argument("--sync-models", action="store_true", help="Sync live model IDs into model-catalog.json.")
    p_probe.add_argument("--check-quota", action="store_true", help="Evaluate vendor quotas and update vendor_cooldowns.")
    p_probe.add_argument("--min-pct", type=float, default=5.0, help="Remaining quota percentage threshold (default: 5.0).")
    p_probe.add_argument("--clear-recovered", action="store_true", help="Clear expired vendor cooldowns.")
    p_probe.add_argument("--fetch-openrouter", action="store_true", help="Enrich catalog with Tier-2 OpenRouter metadata.")
    p_probe.add_argument("--fetch-litellm", action="store_true", help="Enrich catalog with Tier-2 LiteLLM metadata.")
    p_probe.add_argument("-o", "--out", default=None, help="Write JSON or Markdown probe report to file.")
    p_probe.set_defaults(handler=cmd_probe)

    # 2. plan
    p_plan = sub.add_parser("plan", parents=[file_parent], help="Apply an atomic declarative JSON plan transaction.")
    p_plan.add_argument("--json", dest="plan_json", required=True, help="JSON object string or UTF-8 JSON file path.")
    p_plan.add_argument("-o", "--out", "--render-out", dest="render_out", default=None, help="Optional path to render PROGRESS.md.")
    p_plan.add_argument("--dry-run", action="store_true", help="Validate and compute requirement impact without saving.")
    p_plan.set_defaults(handler=cmd_plan)

    # 3. spawn
    p_spawn = sub.add_parser("spawn", parents=[file_parent], help="Register worker, stage blind review, write localized brief, switch model, or kill.")
    p_spawn.add_argument("--worker", required=True, help="Worker name (or comma-separated worker names with --kill).")
    p_spawn.add_argument("--role", default=None, help="Canonical role name (closed 12-role ROLE_SPECS).")
    p_spawn.add_argument("--model", default=None, help="Model ID for the worker.")
    p_spawn.add_argument("--parent", default="coordinator", help="Parent worker name (default: coordinator; tier derived automatically).")
    p_spawn.add_argument("--workspace", choices=VALID_WORKSPACES, default="inherit", help="Workspace mode (default: inherit).")
    p_spawn.add_argument("--task", default=None, help="Assigned task ID (or comma-separated IDs).")
    p_spawn.add_argument("--milestone", default=None, help="Milestone ID.")
    p_spawn.add_argument("--bind-owner", action="store_true", help="Bind this worker as owner_worker on the primary --task.")
    p_spawn.add_argument("--sources", action="append", default=None, help="Deliverable file path(s) to anonymize for isolated-reviewer (repeatable, JSON array, or comma-separated).")
    p_spawn.add_argument("--extra-allow-read", action="append", default=None, help="Extra read path(s) for isolated-reviewer (repeatable, JSON array, or comma-separated).")
    p_spawn.add_argument("--deny-read", action="append", default=None, help="Extra denied read path(s) for this worker (repeatable, JSON array, or comma-separated).")
    p_spawn.add_argument("--external-deliverable", action="store_true", help="Attach technical-writing-guide.md to the brief.")
    p_spawn.add_argument("--base", default=None, help="Optional git base ref for the brief.")
    p_spawn.add_argument("--notes", default=None, help="Task notes text or UTF-8 file path.")
    p_spawn.add_argument("--conversation-id", default=None, help="Optional explicit host conversation ID.")
    p_spawn.add_argument("--catalog", default=None, help="Optional model-catalog.json path.")
    p_spawn.add_argument("--switch-model", default=None, help="Switch existing worker to a new model ID.")
    p_spawn.add_argument("--kill", action="store_true", help="Retire worker(s) listed in --worker.")
    p_spawn.add_argument("--discard", action="store_true", help="Mark aborted zero-contribution worker(s) discarded with --kill and --reason.")
    p_spawn.add_argument("--reason", default=None, help="Reason for --switch-model or --kill --discard.")
    p_spawn.add_argument("--force", action="store_true", help="Override cooldown or child checks.")
    p_spawn.add_argument("-o", "--out", default=None, help="Optional output path for brief Markdown.")
    p_spawn.set_defaults(handler=cmd_spawn)

    # 4. verify
    p_verify = sub.add_parser("verify", parents=[file_parent], help="Run or log task verifications, adversarial probes, or whole-repo AST checks.")
    p_verify.add_argument("--task", default=None, help="Task ID to verify (omit for standalone --check-code).")
    p_verify.add_argument("--cmd", default=None, help="Shell verification command to execute and log.")
    p_verify.add_argument("--baseline", action="store_true", help="Run the registered schedule baseline_cmd (standalone or for --task).")
    p_verify.add_argument("--verify-log", default=None, help="Existing non-empty verification log file to register.")
    p_verify.add_argument("--label", default="test", help="Verification label (default: test).")
    p_verify.add_argument("--cwd", default=None, help="Working directory for --cmd.")
    p_verify.add_argument("--log-dir", default=None, help="Directory for generated verification logs.")
    p_verify.add_argument("--timeout", type=float, default=300.0, help="Command timeout in seconds (default: 300).")
    p_verify.add_argument("--resource-lock", default=None, help="Machine-wide host compute mutex name.")
    p_verify.add_argument("--lock-timeout", type=float, default=1800.0, help="Resource lock wait timeout in seconds (default: 1800).")
    p_verify.add_argument("--metrics", default=None, help="Measured metrics JSON object or k=v CSV.")
    p_verify.add_argument("--adversarial", action="store_true", help="Mark run as adversarial probe.")
    p_verify.add_argument("--probe-kind", choices=VALID_PROBE_KINDS, default=None, help="Adversarial probe category.")
    p_verify.add_argument("--repro-fail", action="store_true", help="Record failing bugfix reproduction run.")
    p_verify.add_argument("--check-files", action="store_true", help="Verify file ownership scope and always-on frozen_paths baseline.")
    p_verify.add_argument("--patch-file", default=None, help="Patch file to inspect with --check-files.")
    p_verify.add_argument("--base", default=None, help="Git base ref for --check-files.")
    p_verify.add_argument("--commit", default=None, help="Git commit SHA for --check-files.")
    p_verify.add_argument("--check-code", action="store_true", help="Run AST code structure and layer checks.")
    p_verify.add_argument("--diagnose", action="store_true", help="Include whole-repo structural diagnostics.")
    p_verify.add_argument("--save-baseline", action="store_true", help="Save repo_mass baseline to schedule.json.")
    p_verify.add_argument("--repo-dir", default=None, help="Repository directory override.")
    p_verify.add_argument("--ssh-host", default=None, help="SSH host for remote git or code_scanner streaming.")
    p_verify.add_argument("--layer-order", default=None, help="Comma-separated bottom-up layer order.")
    p_verify.add_argument("-o", "--out", default=None, help="Write standalone --check-code JSON report.")
    p_verify.set_defaults(handler=cmd_verify)

    # 5. gate
    p_gate = sub.add_parser("gate", parents=[file_parent], help="Dual ground-truth commit gate: transcript audit, disk/frozen check, review, challenge, completion.")
    p_gate.add_argument("--task", required=True, help="Task ID.")
    p_gate.add_argument("--reviewer", default=None, help="Independent reviewer worker name.")
    p_gate.add_argument("--result", choices=("pass", "fail"), default=None, help="Review verdict (pass or fail).")
    p_gate.add_argument("--lens", default="general", help="Review lens name (default: general).")
    p_gate.add_argument("--review-file", default=None, help="Review or challenge Markdown file path.")
    p_gate.add_argument("--round", type=int, default=None, help="Explicit review round number.")
    p_gate.add_argument("--complete", action="store_true", help="Atomically complete the task after passing all gates.")
    p_gate.add_argument("--challenger", default=None, help="Independent challenger worker name.")
    p_gate.add_argument("--decision", choices=("continue", "replan", "escalate-user"), default=None, help="Architecture challenge decision.")
    p_gate.add_argument("--commit", default=None, help="Commit SHA recorded on completion.")
    p_gate.add_argument("--verify-log", default=None, help="Optional passing verification log to attach on completion.")
    p_gate.add_argument("--probe-log", default=None, help="Optional passing adversarial probe log to attach on completion.")
    p_gate.add_argument("--probe-kind", choices=VALID_PROBE_KINDS, default=None, help="Probe category for --probe-log.")
    p_gate.add_argument("--metrics", default=None, help="Measured metrics JSON or k=v CSV.")
    p_gate.add_argument("--check-files", action="store_true", help="Explicitly run file-scope and frozen_paths check.")
    p_gate.add_argument("--check-code", action="store_true", help="Run AST code structure check before completion.")
    p_gate.add_argument("--patch-file", default=None, help="Patch file to verify during completion.")
    p_gate.add_argument("--base", default=None, help="Git base ref.")
    p_gate.add_argument("--repo-dir", default=None, help="Repository directory override.")
    p_gate.add_argument("--ssh-host", default=None, help="SSH host override.")
    p_gate.add_argument("--skip-file-check", action="store_true", help="Skip file-scope check with mandatory --reason.")
    p_gate.add_argument("--allow-stale-base", action="store_true", help="Allow completion past tested_base_commit with --reason.")
    p_gate.add_argument("--repro-checked", action="store_true", help="Mark bugfix reproduction check as satisfied.")
    p_gate.add_argument("--kill-worker", action="store_true", help="Mark finished author and reviewer workers killed.")
    p_gate.add_argument("--seq", type=int, default=None, help="Monotonic sequence number snapshot.")
    p_gate.add_argument("--reason", default=None, help="Audit reason for challenge decision or override flags.")
    p_gate.add_argument("--transcript-dir", default=None, help="Override host brain/transcript directory.")
    p_gate.add_argument("--require-transcript", action="store_true", help="Fail closed if host transcript cannot be located.")
    p_gate.add_argument("-o", "--out", "--render-out", dest="render_out", default=None, help="Optional path to render PROGRESS.md.")
    p_gate.set_defaults(handler=cmd_gate)

    # 6. close-wave
    p_cw = sub.add_parser("close-wave", parents=[file_parent], help="Close milestone wave, enforce monitor rotation, archive slice, backfill stats, render HANDOFF.")
    p_cw.add_argument("--milestone", required=True, help="Milestone ID to close.")
    p_cw.add_argument("--seq", type=int, required=True, help="Monotonic wave close sequence number.")
    p_cw.add_argument("--check-completion", action="store_true", help="Enforce full project completion checks.")
    p_cw.add_argument("--catalog", default=None, help="Optional model-catalog.json path.")
    p_cw.add_argument("--transcript-dir", default=None, help="Override host brain/transcript directory.")
    p_cw.add_argument("--require-transcript", action="store_true", help="Fail closed if wave worker transcripts are missing.")
    p_cw.add_argument("--handoff-out", default=None, help="Output path for HANDOFF.md.")
    p_cw.add_argument("-o", "--out", "--render-out", dest="render_out", default=None, help="Output path for PROGRESS.md.")
    p_cw.set_defaults(handler=cmd_close_wave)

    # 7. view
    p_view = sub.add_parser("view", parents=[file_parent], help="Progressive read-only state, stats, and invariant validation.")
    p_view.add_argument("--active", action="store_true", help="Show active milestones and tasks (default).")
    p_view.add_argument("--all", action="store_true", help="Show all milestones including closed and dropped.")
    p_view.add_argument("--milestone", default=None, help="Show a single milestone.")
    p_view.add_argument("--task", default=None, help="Show full detail for a single task.")
    p_view.add_argument("--stats", action="store_true", help="Show per-model empirical statistics.")
    p_view.add_argument("--validate", action="store_true", help="Run full schedule invariant validation.")
    p_view.add_argument("--check-completion", action="store_true", help="Include final project completion gates with --validate.")
    p_view.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_view.add_argument("--transcript-dir", default=None, help="Override host transcript directory for stats/validation.")
    p_view.set_defaults(handler=cmd_view)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    state_file = getattr(args, "sub_file", args.file)
    state_path = Path(str(state_file))
    try:
        return int(args.handler(args, state_path))
    except (FileNotFoundError, ValueError, OSError) as exc:
        print(f"Error: {str(exc).replace(chr(33), '.').replace(chr(8212), '-')}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
