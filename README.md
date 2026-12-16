# Swarm Teamwork

English | [简体中文](README.zh-CN.md)

Swarm Teamwork is an Antigravity plugin for iterative software engineering across 1 to 3 worker tiers: Tier 1 (`coordinator` to leaf workers), Tier 2 (`coordinator` to wave leads to leaf workers), and Tier 3 (`coordinator` to `program-lead` to wave leads to leaf workers).

Every run checks `schema_version` 4 state files, confirms fail-closed `PreToolUse` guards with `verify-hooks --use-cache`, records the active Python 3.10+ path via `env-probe --write-python-path`, initializes tracking state before spawning workers, and syncs live model metadata.

Each worker receives one lean role guide and an explicit artifact read allowlist. `pm_track.py` manages directed task graphs, requirement rework scope, adversarial verification, architecture challenge reviews, deterministic brief generation, and subtractive code diagnostics.

## Positioning and Boundaries

**What Swarm Teamwork is for:**

- **Structured multi-module software engineering and numerical codebases**: Fits multi-file features, incremental refactors, and scientific or industrial solver repositories (Python, C/C++/CUDA, Rust, Go, JavaScript/TypeScript, Fortran, and Julia) that benefit from explicit task dependencies, disjoint file ownership, independent verification, and reproducible tracking.
- **Right-sized scaling**: Scales down cleanly to 1-task work (skipping optional planning documents and `final-auditor`) and up to 3-tier multi-wave projects.
- **Code-level localized skills**: Antigravity's `PreToolUse` hook (`swarm_guard.py`) detects prompt language (falling back to OS/system locale when prompts carry no language signal) and rewrites full reads (including `StartLine=1` full-from-top reads) of `SKILL.md` and `references/*.md` to native bundles under `skills/swarm-teamwork/locales/<locale>/` (`en` default and `zh-CN` Simplified Chinese).

**What Swarm Teamwork is not for:**

- **Not for trivial single-file edits or pure Q&A**: A structured swarm adds unnecessary coordination overhead on one-line fixes or quick lookup questions.
- **Not a domain-specific solver or formal verifier**: `check-code` enforces only deterministic structural rules (`--layer-order` upward imports, stray temporary/cache files, and Git merge conflict markers) and reports non-blocking diagnostics. Domain correctness comes from project-specific tests, benchmarks, and metrics wired into `run-verify` and `set-metric`.
- **Not a full multi-language compiler or AST suite**: Scripts use Python 3.10+ standard library only with zero third-party packages. Python analysis uses `ast`; brace-delimited languages (C/C++/CUDA, JS/TS, Rust, Go) use deterministic comment, raw-string, and brace scanning without heuristic local-variable renaming or `#ifdef` preprocessing.
- **No bundled hosted backend or API keys**: Requires Antigravity native `swarm` tools, Python 3.10+, and `git`. Model routing uses whichever live models are available in your Antigravity session.

## Fail-Closed `PreToolUse` Guard Launcher

`hooks.json` registers a non-optional `PreToolUse` launcher (`skills/swarm-teamwork/scripts/run_guard.cmd` on Windows, `skills/swarm-teamwork/scripts/run_guard.sh` on macOS and Linux) that enforces runtime boundaries globally across conversations while the plugin is enabled.

- **Python 3.10+ requirement and discovery**: The launcher checks `SWARM_TEAMWORK_PYTHON`, then the cached path in `~/.gemini/config/swarm-teamwork/python-path.txt` (written automatically or via `pm_track.py env-probe --write-python-path`), and otherwise auto-discovers standard Python 3.10+ installs across `PATH`, system Python folders, Conda/Miniforge, `uv`, and Homebrew.
- **Fail-closed behavior**: When Python 3.10+ is missing, invalid, or fails to execute `swarm_guard.py`, the launcher unconditionally exits `0` and prints `{"decision":"deny","reason":"..."}` with the exact cause and recovery steps.
- **How to resolve a missing-Python denial**: Install Python 3.10+ in an external terminal, or write its executable path to `~/.gemini/config/swarm-teamwork/python-path.txt`, or disable the `swarm-teamwork` plugin until Python 3.10+ is installed.

## Schema v4 Upgrade Note

Version `1.1.0` uses `schema_version` 4 and drops backward compatibility with older schemas (`schema_version` 1, 2, and 3) in `schedule.json`, `model-catalog.json`, and `runtime-guards.json`. Run `pm_track.py check-schema` at startup to list outdated files so `coordinator` rewrites them cleanly to `schema_version` 4; older `runtime-guards.json` files are ignored and cleanly rewritten on the next v4 sync.

## What Is Included

- [SKILL.md](skills/swarm-teamwork/SKILL.md): Lean coordinator guide (`disable-model-invocation: true`, explicit `/swarm-teamwork` trigger only) covering role routing, priority order, 1-task vs multi-task scaling, four external source tiers, Block A setup and scoping, Block B rolling-wave execution, reality-conflict escalation, and Block C final audit.
- Five lean reference guides in `skills/swarm-teamwork/references/` (four role guides plus one on-demand external technical writing and cold-review guide):
  - [setup-models-and-env.md](skills/swarm-teamwork/references/setup-models-and-env.md): Block A model selection (`sync-models` and effort matching) and read-only `explorer` probe (`env-probe`).
  - [lead-guide.md](skills/swarm-teamwork/references/lead-guide.md): Wave lead guide covering `view`, disjoint task decomposition, deterministic brief writing (`apply-plan --write-briefs` / `write-brief`), review routing, `resolve-challenge`, `check-code --diagnose`, `close-milestone --close-wave`, and quota recovery.
  - [implementer-guide.md](skills/swarm-teamwork/references/implementer-guide.md): Implementer guide covering evidence discipline, integrity modes, subtractive coding, `[blocked]` escalation triggers, binary patch export, and short board receipts.
  - [verifier-guide.md](skills/swarm-teamwork/references/verifier-guide.md): Independent verification guide segmented by role (`critic`, `verifier`/`sec-auditor` with detached worktrees and 4-category adversarial probes, unanchored `challenger`, `isolated-reviewer`, and Block C `final-auditor`).
  - [technical-writing-guide.md](skills/swarm-teamwork/references/technical-writing-guide.md): On-demand guide assigned alongside a role guide for external papers, reports, user guides, figures, or tables, covering reader boundaries, reproducible methodology, display math, literal labels, brief scrubbing, and fresh read-only cold review.
- `skills/swarm-teamwork/locales/`: Native `zh-CN` Simplified Chinese mirrors of all six skill guides, routed in code by `swarm_guard.py`.
- `skills/swarm-teamwork/scripts/pm_track.py` and `skills/swarm-teamwork/scripts/pm_track_lib/`: Python 3.10+ standard library CLI with 40 subcommands for schedule state, environment probing, brief generation, requirement impact, code diagnostics, verification, quota cooldowns, wave closing, rendering, and archiving.
- `hooks.json`, `run_guard.cmd`, `run_guard.sh`, and `swarm_guard.py`: Fail-closed `PreToolUse` boundary launcher and guard verified by `pm_track.py verify-hooks --use-cache`.
- Unit test suite in `skills/swarm-teamwork/scripts/tests/`: Modular domain `unittest` package (`skills/swarm-teamwork/scripts/tests/test_*.py`).

## Workflow Overview (v1.1.0)

1. **Block A (Setup and Scoping)**: Confirm Python 3.10+ through the fail-closed guard launcher. Run `check-schema`, `verify-hooks --use-cache`, `env-probe --write-python-path`, and `pm_track.py init` before spawning any Block A `explorer` or `critic`.
   - **Models and Inspection**: Call `swarm{action:"models", all:true}` and `sync-models`, inspect the repository read-only (registered `explorer` if needed), and defer model and effort confirmation to Checkpoint 1.
   - **Intent and Checkpoint 1**: Top-level `coordinator` runs a 1-question-at-a-time decision-tree interview (skip on `[skip-interview]`), spawns `critic` on multi-task runs, reports probe-exposed conflicts instead of locking, registers `>= 1` active `must` (`add-req`) + optional `M0`/`--confirm-before-activate`, confirms models/effort and scope at Checkpoint 1, kills Block A workers, and runs `lock-request` (`confirm-intent` promotes `M0`).
2. **Block B (Rolling-Wave Execution)**: Treat plans as revisable hypotheses (detail only the active wave; emit rolling-wave JIT hints on `[blocked]` tasks and wave closes to revise, prune, or reopen). Register workers via `add-worker --task <tid>` (or `apply-plan` `workers`), write briefs (`apply-plan --write-briefs` / `write-brief`), spawn via `swarm{action:"add"}` with `board_pointer`, and inspect state with `view`.
   - **1-Task vs Multi-Task Scaling**: A 1-task project skips optional planning documents and `final-auditor`. Projects with 2 or more active or completed tasks require at least one passing adversarial verification and an independent Block C `final-auditor`. Tasks support `--review-lenses`, `--require-adversarial`, `--require-cold-review`, `--required-metrics` (`set-metric --min`/`--max`), and `--resource-lock` (with `run-verify`) to serialize heavy compute.
   - **Requirement Changes and Architecture Challenge**: Only `coordinator` runs `lock-request --amend-goal`, `update-req`, or `update-task --clear-user-decision`. Repeated review failures, post-reopen failures, overlapping `dead_end` issues, or `blocked` conflicts trigger a fresh read-only `challenger` review and 3-way `resolve-challenge --decision <continue|replan|escalate-user>`.
   - **Reality-Conflict Lock (`escalate-user`)**: When `challenger` reproduces a conflict between a requirement and repo/runtime reality (or `frozen_paths`/`wont`), `resolve-challenge --decision escalate-user --review-file <path>` sets `awaiting_user_decision`, blocking workarounds or completion until `coordinator` records the user's decision.
   - **Subtractive Diagnostics and Cold Review**: `check-code` blocks only upward `--layer-order` imports, stray temp/cache files, and Git conflict markers; `check-code --diagnose` reports non-blocking structural and AST diagnostics locally or over `--ssh-host`. External deliverables attach `technical-writing-guide.md`, scrub code identifiers from briefs, and pass a fresh read-only cold review before completion.
   - **Atomic Wave Close**: After `complete-task`, kill wave workers and `monitor-m{N}` bottom up, record `kill-worker`, and run `close-milestone --id <mid> --seq <seq> --close-wave` to validate, close, archive-GC, merge `model-stats` and render `HANDOFF.md` with DAG transcript cost and rework accounting alongside `PROGRESS.md`, and re-validate in one step.
3. **Block C (Final Audit and Close)**: Run `final-auditor` on multi-task projects and confirm cold review passed on external deliverables. Fix localized defects in Block C or reopen Block B for structural flaws. Kill remaining workers bottom up, record `kill-worker`, run `close-milestone --id <mid> --seq <seq> --close-wave --check-completion`, and deliver Checkpoint 2.

## CLI Subcommands (40 Total)

Run `python -B skills/swarm-teamwork/scripts/pm_track.py <command> --help` for exact flags and defaults:

| Group | Subcommands |
| :--- | :--- |
| **Setup and Plan (9)** | `init`, `check-schema`, `verify-hooks`, `env-probe`, `sync-models`, `write-brief`, `apply-plan`, `lock-request`, `confirm-intent` |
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

Skip the interactive scoping interview when requirements are already written (Block A checks, model confirmation, and read-only repo inspection still run):

```text
/swarm-teamwork [skip-interview] Implement the specification in REQUEST.md
```

## Tests and Validation

Run the standard library test suite from the plugin directory without bytecode caches:

```bash
python -B -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v
```

Validate the plugin manifest and components with the Antigravity CLI before packaging or submitting:

```bash
agy plugin validate --strict .
```

## License

Licensed under the [MIT License](LICENSE).
