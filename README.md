# Swarm Teamwork

English | [简体中文](README.zh-CN.md)

Swarm Teamwork is an Antigravity plugin for iterative software engineering across 1 to 3 worker tiers: Tier 1 (`coordinator` to leaf workers), Tier 2 (`coordinator` to wave leads to leaf workers), and Tier 3 (`coordinator` to `program-lead` to wave leads to leaf workers).

Every run verifies `schema_version` 3 state files, confirms runtime boundary checks with `verify-hooks --use-cache`, syncs live model metadata, and confirms model routing before planning. Each worker receives one role guide and an explicit artifact read list, while `pm_track.py` tracks directed task graphs, requirement impacts, adversarial verification, architecture challenge reviews, and repository code structure.

## Positioning and Boundaries

**What Swarm Teamwork is for:**

- **Structured multi-module software engineering and numerical codebases**: Built for multi-file features, incremental refactors, and scientific or industrial solver repositories (Python, C/C++/CUDA, Rust, Go, JavaScript/TypeScript, Fortran, and Julia) that benefit from explicit task dependencies, disjoint file ownership, independent verification, and reproducible tracking.
- **Right-sized scaling**: Scales down cleanly to 1-task work (skipping optional planning documents and `final-auditor`) and up to 3-tier multi-wave projects.
- **Code-level localized skills**: Antigravity's `PreToolUse` hook (`swarm_guard.py`) detects the user's prompt language in Python code and transparently rewrites `SKILL.md` and `references/*.md` reads to native translated bundles under `skills/swarm-teamwork/locales/<locale>/` (currently `en` default and `zh-CN` Simplified Chinese) without prompt-level translation instructions inside the skills.

**What Swarm Teamwork is not for:**

- **Not for trivial single-file edits or pure Q&A**: Spawning a structured swarm adds unnecessary coordination overhead on one-line fixes or quick lookup questions.
- **Not a domain-specific solver or formal verifier**: `check-code` enforces only deterministic structural rules (`--layer-order` upward imports, stray temporary/cache files, and Git merge conflict markers) and reports non-blocking diagnostics. Domain correctness (such as Method of Manufactured Solutions, conservation laws, convergence order, hardware-in-the-loop checks, or business compliance) comes from project-specific tests, benchmarks, and metrics wired into `run-verify` and `set-metric`.
- **Not a full multi-language compiler or AST suite**: Scripts use Python 3.10+ standard library only with zero third-party packages. Python analysis uses `ast`; brace-delimited languages (C/C++/CUDA, JS/TS, Rust, Go) use deterministic comment, raw-string, and brace scanning without heuristic local-variable renaming or `#ifdef` preprocessing.
- **No bundled hosted backend or API keys**: Requires Antigravity native `swarm` tools, Python 3.10+, and `git`. Model routing uses whichever live models are available in your Antigravity session.

## Schema v3 Upgrade Note

Version `0.9.0` uses `schema_version` 3 and drops backward compatibility with `schema_version` 1 and 2 files (`schedule.json` and `model-catalog.json`). Run `pm_track.py check-schema` at startup to list outdated keys or versions so `coordinator` rewrites those files cleanly to `schema_version` 3 before starting work.

## What Is Included

- [SKILL.md](skills/swarm-teamwork/SKILL.md): Coordinator guide for `/swarm-teamwork` covering the role routing table, 1-task vs multi-task scaling, four external source tiers, Block A startup and intent scoping, Block B iterative waves, requirement rework rules, unanchored architecture challenge reviews, and Block C final audit.
- Five reference guides in `skills/swarm-teamwork/references/` (four role guides plus one on-demand external technical writing and cold-review guide):
  - [setup-models-and-env.md](skills/swarm-teamwork/references/setup-models-and-env.md): Block A startup and `explorer` guide for `check-schema`, `verify-hooks --use-cache`, `sync-models`, `vendor_cooldowns`, read-only Python discovery, and conditional mirror checks.
  - [lead-guide.md](skills/swarm-teamwork/references/lead-guide.md): Wave lead guide covering 1-worker-per-task defaults, base SHA handoffs, `needs_arch_challenge` and `resolve-challenge`, subtractive `check-code --diagnose` cleanup, quota recovery, 10 primary command examples, and all 38 CLI subcommands.
  - [implementer-guide.md](skills/swarm-teamwork/references/implementer-guide.md): Implementer guide covering strict file ownership, subtractive coding, `[blocked]` escalation triggers, `--binary` patch export, and 2 to 5 line board receipts.
  - [verifier-guide.md](skills/swarm-teamwork/references/verifier-guide.md): Independent verification guide covering detached worktrees, 4-category adversarial probes, unanchored `challenger` architecture reviews, `isolated-reviewer` checks, and Block C `final-auditor` end-to-end completion and goal-alignment checks.
  - [technical-writing-guide.md](skills/swarm-teamwork/references/technical-writing-guide.md): On-demand guide assigned alongside a role guide for external papers, reports, user guides, figures, or tables, covering reader boundaries, reproducible methodology, display math, literal labels, brief scrubbing, and fresh read-only cold review.
- `skills/swarm-teamwork/locales/`: Bundled localized skill guides (`zh-CN` Simplified Chinese alongside the default English guides) routed in code by `hooks.json` (`swarm_guard.py`).
- `skills/swarm-teamwork/scripts/pm_track.py` and `skills/swarm-teamwork/scripts/pm_track_lib/`: Python 3.10+ standard library CLI with 38 subcommands for schedule state, requirement impact, code diagnostics, verification, quota cooldowns, rendering, and archiving.
- `hooks.json`: Runtime boundary configuration checked by `pm_track.py verify-hooks --use-cache` to enforce worker read/write boundaries, worker registration, isolated review, challenger isolation, and vendor cooldowns.
- Unit test suite in `skills/swarm-teamwork/scripts/tests/`: modular domain `unittest` package (`skills/swarm-teamwork/scripts/tests/test_*.py`).

## Workflow Overview (v0.9.0)

1. **Block A (Setup and Scoping)**: Run `check-schema` and `verify-hooks --use-cache`, sync live model metadata with `sync-models`, inspect the repository and Python environment without edits, and confirm models. Scope intent with diverging concrete examples before planning, then run `init` (WIP defaults `--wip-author 3` and `--wip-review 2`; `0` disables numeric limits; optional `--vcs snapshot|none`, `--frozen-paths`, and `--denied-paths` for non-Git or protected paths), `add-req` (`must`, `optional`, `wont`), optional `add-milestone --user-check` for an `M0` sample milestone or `--confirm-before-activate` for later waves needing user alignment, and `lock-request` at Checkpoint 1 (pre-execution approval). With an unconfirmed `--user-check` milestone, `lock-request` locks the one-sentence core goal provisionally until `confirm-intent` promotes it to permanent locked status after user review of `M0`; otherwise `lock-request` locks permanently at Checkpoint 1.
2. **Block B (Iterative Waves)**: Apply wave plans atomically with `apply-plan` and inspect active state with `view`. Default to 1 fresh worker per task and 1 fresh lead per wave while deterministic role-reuse guards block cross-task reviewer/challenger reuse, concurrent or unrelated author reuse, and wave-monitor leaks across milestones; `validate` also reports observed worker reuse metrics (tasks handled, reuse after rejection, transcript size).
   - **1-Task vs Multi-Task Scaling**: A 1-task project skips optional planning documents (`CODEBASE_MAP.md`, `CONTRACTS.md`, `DECISIONS.md`) and `final-auditor`, requiring 1 independent `verifier` (plus adversarial probes only when `--require-adversarial` is set or the task kind is `bugfix` or `benchmark`). For projects with 2 or more active or completed tasks (excluding cancelled or replaced tasks), `validate --check-completion` requires at least one passing adversarial verification recorded in the project (exercising cross-task boundaries when applicable), and Block C requires an independent read-only `final-auditor`. Tasks can also opt into `--review-lenses` (distinct reviewers per lens) and `--required-metrics` with `set-metric --min-target`/`--max-target` range checks.
   - **Dependency-Graph Requirement Updates**: Once permanently locked, only `coordinator` may amend the core goal after explicit user approval via `lock-request --amend-goal` (recording append-only `goal_history`), and only `coordinator` edits requirements via `update-req`. Changes affecting 0 verified tasks apply directly with `--reason`; changes affecting 1 or more verified tasks require `--confirm-rework` plus `--reopen-affected` (or `--keep-done` when lowering `must` to `optional` without changing title).
   - **Unanchored Architecture Challenge**: Repeated review failures, post-reopen failures, or overlapping `dead_end` issues set `needs_arch_challenge` and block task execution until a fresh read-only `challenger` (strictly blocked from reading `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, and `archive/`) reviews the problem from first principles and the lead records `resolve-challenge`.
   - **Subtractive Code Diagnostics**: `check-code` enforces only deterministic structural violations (`--layer-order` upward imports, stray temporary/cache files, and Git merge conflict markers) with no per-file line-limit caps. `check-code --diagnose` reports non-blocking diagnostics: whole-repo file/line delta, largest files (`top_largest_files` in `--report-out` JSON), cross-file whole-function duplicate candidates (sorted largest first for human/reviewer judgment without forcing awkward abstractions on legitimate parallel code), unreferenced symbols, import coupling, Git churn, and untested source directories. `check-code --save-baseline` saves the file/line baseline (and `--layer-order` if passed) into `schedule.json`.
   - **External Deliverables and Cold Review**: For papers, reports, user guides, figures, or tables, delegators attach `technical-writing-guide.md`, scrub raw code identifiers, CSV headers, and informal shorthand out of task briefs, and require a fresh read-only cold review (`verifier` or `isolated-reviewer` reading ONLY the deliverable or `<artifact_dir>/isolated/<task-id>/`, where `<artifact_dir>` is the per-run artifact directory, plus the brief, `technical-writing-guide.md`, and its role guide, with no source code, raw logs, or prior history) before finalizing.
3. **Block C (Final Audit and Close)**: Run `validate --check-completion` and `check-code --diagnose`, run `final-auditor` on multi-task projects, kill remaining workers and record `kill-worker`, compact and archive closed waves losslessly with `gc --archive-closed-milestones`, update `model-stats`, generate `handoff`, and deliver Checkpoint 2 (final delivery).

## CLI Subcommands (38 Total)

Run `python -B skills/swarm-teamwork/scripts/pm_track.py <command> --help` for exact flags and defaults:

| Group | Subcommands |
| :--- | :--- |
| **Setup and Plan (7)** | `init`, `check-schema`, `verify-hooks`, `sync-models`, `apply-plan`, `lock-request`, `confirm-intent` |
| **Requirements and Sources (3)** | `add-req`, `update-req`, `add-source` |
| **Milestones and Tasks (8)** | `add-milestone`, `activate-milestone`, `close-milestone`, `drop-milestone`, `add-task`, `update-task`, `cancel-task`, `set-task-status` |
| **Verification and Review (7)** | `run-verify`, `record-review`, `resolve-challenge`, `complete-task`, `prepare-isolated-review`, `check-code`, `set-metric` |
| **Workers and Quota (5)** | `add-worker`, `switch-model`, `kill-worker`, `vendor-cooldown`, `check-quota` |
| **Issues, Reports, and Cleanup (8)** | `add-issue`, `close-issue`, `validate`, `render`, `handoff`, `gc`, `model-stats`, `view` |

## Installation

Install directly with the Antigravity CLI from GitHub:

```bash
agy plugin install https://github.com/NintendoFanboy-854/swarm-teamwork
```

Or clone manually into your Antigravity global plugins directory:

```bash
git clone https://github.com/NintendoFanboy-854/swarm-teamwork.git ~/.gemini/config/plugins/swarm-teamwork
```

Antigravity discovers the plugin, registers `hooks.json`, and loads `/swarm-teamwork` on your next turn. Requires Python 3.10+ and `git`.

## Usage

```text
/swarm-teamwork Build a local sync CLI with full contract tests and incremental migration
```

Skip the interactive scoping interview when requirements are already written (Block A checks, model confirmation, and workspace inspection still run):

```text
/swarm-teamwork [skip-interview] Implement the specification in REQUEST.md
```

## Running Tests and Validation

Run the standard library test suite from the plugin directory without writing bytecode caches:

```bash
python -B -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v
```

Validate the plugin manifest and components with the Antigravity CLI before packaging or submitting:

```bash
agy plugin validate --strict .
```

## License

Licensed under the [MIT License](LICENSE).
