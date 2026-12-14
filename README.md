# Swarm Teamwork

Swarm Teamwork is an Antigravity plugin for iterative software engineering across 1 to 3 tiers of native `swarm` workers.

Every run verifies `schema_version` 2 state files, proves `hooks.json` interception with real shell probes, syncs live model metadata, and confirms model routing before planning. Upper tiers give each lower worker one role guide and an explicit file read list, while three enforcement layers protect role boundaries, locked core goals, and Git file scopes in code.

Plans evolve inside a tracked `schedule.json` file checked by script, finished working files are cleaned up between waves, and final audits can reopen Block B whenever structural flaws appear.

## What Is Included

- `hooks.json` and `skills/swarm-teamwork/scripts/swarm_guard.py`: Three enforcement layers combine `PreToolUse` hook guards, `pm_track.py verify-hooks --use-cache` startup shell probes, external anchor mirrors under `<guards_dir>/anchors/`, and automatic Git file scope checks on `complete-task`. Hooks scope worker guards, `swarm add` registration checks, and pause windows to the matching conversation and project schedule while keeping vendor quota cooldowns global across conversations. They block subagent and workflow bypasses, block worker edits to `REQUEST.md` and `<guards_dir>`, block `fork` and unregistered workers on `swarm add`, enforce leaf read and write scopes, suppress `[stall]` alerts during cooldowns, and isolate output review sessions.
- [SKILL.md](skills/swarm-teamwork/SKILL.md): Coordinator guide for `/swarm-teamwork` with a Conflict Priority Order, Role Guide and Artifact Routing Table, four external source reliability tiers, mandatory Block A checks (`check-schema` and `verify-hooks --use-cache`), atomic `apply-plan` setup, Lightweight Single Wave Mode, Block B early intent calibration, two stage `M0` provisional anchor and `baseline_must` drift rules, and Block C completion checks.
- Four role guides inside `skills/swarm-teamwork/references/` (each lower worker reads one guide on startup):
  - [setup-models-and-env.md](skills/swarm-teamwork/references/setup-models-and-env.md): Read once at startup by `coordinator` or a Block A `explorer`. Covers `check-schema`, `verify-hooks --use-cache` (keyed by file and shell Python environment fingerprints), `sync-models`, `model-catalog.json` (`schema_version` 2) with `supports_vision`, `source_tier`, and 4 capability dimensions, public benchmark sources, the Thinking Effort Ladder, empirical `model-stats`, Python discovery without `conda init`, and conditional `loc=CN` mirror guidance.
  - [lead-guide.md](skills/swarm-teamwork/references/lead-guide.md): Guide for `program-lead`, `orch-m{N}`, `lead-<area>`, and Block B `coordinator`. Covers `apply-plan` atomic setup, Lightweight Single Wave Mode vs full multi wave mode, directed task graphs, `--reqs` and `--sources` links, `add-source`, two stage `--user-check` sample milestones, `baseline_must` drift blocking, escalating `REQUEST.md` and `REQ-*` changes to `coordinator`, plain process shapes, compilable stubs, `CODEBASE_MAP.md`, `contracts/<area>.md`, early `check-code` rules, competitive prototypes, merge queue base and automatic Git file scope checks, `set-metric`, bugfix reproduction, `handoff`, cross wave reopening, recall rotation, and all 38 subcommands.
  - [implementer-guide.md](skills/swarm-teamwork/references/implementer-guide.md): Guide for `implementer`, `fixer`, and `test-author` workers. Covers allowed reads, Tier 3 external source verification rules, the three objective mechanical `[blocked]` triggers, concrete code structure rules, conversation scoped hook enforcement, Git file scope checks, portable binary patch handoffs, remote SSH worktrees, and short board replies.
  - [verifier-guide.md](skills/swarm-teamwork/references/verifier-guide.md): Guide for `verifier`, `critic`, `challenger`, `sec-auditor`, `final-auditor`, and `isolated-reviewer` roles. Covers detached scratch worktrees, the Cold Intent Critic checklist, Tier 1 source verification, escalating contract or brief flaws on Round 1, code structure and metric checks, bugfix reproduction evidence, Lightweight Single Wave Mode leaf verification, final convergence audits with semantic drift checks against `request_anchor`, and isolated output review.
- `skills/swarm-teamwork/scripts/pm_track.py` and `skills/swarm-teamwork/scripts/pm_track_lib/`: Python 3.10+ standard library CLI with 38 subcommands split across layered modules (`storage`, `schema_check`, `code_checks`, `validation`, `requirements`, `batch_plan`, `git_verify`, `task_commands`, `worker_commands`, `gc_archive`, `model_stats`, `render`).
- Standard library unit test suites in `skills/swarm-teamwork/scripts/`: `test_pm_track.py`, `test_pm_track_verify.py`, `test_pm_track_maint.py`, `test_pm_track_guards.py`, `test_pm_track_v070.py`, and `test_pm_track_reqs.py`.

## Workflow Overview (v0.7.1)

1. **Block A: Mandatory Start**: Run `pm_track.py check-schema` on `model-catalog.json` (and on `schedule.json` when resuming a project), rewriting any conflicting files cleanly to `schema_version` 2. Run `pm_track.py verify-hooks --use-cache` to confirm `hooks.json` denies blocked payloads and `hook-errors.log` is empty before spawning workers, reusing a 24 hour cache keyed by `hooks.json`, `swarm_guard.py`, `storage.py`, `PATH`, `CONDA_PREFIX`, and resolved Python binaries. Call `swarm{action:"models", all:true}`, run `pm_track.py sync-models`, confirm live models and cost preference, and inspect the workspace and Python setup without editing files. This block runs even when `[skip-interview]` is passed.
2. **Block B: Iterative Engineering State Loop**: Move freely across early intent calibration, exploration or competitive prototypes, compilable interface stubs, implementation with tests, independent review, and replanning as evidence arrives. Initialize schedules, sources, milestones, requirements, workers, tasks, and `lock_request` in one atomic call with `pm_track.py apply-plan`.
   - **Lightweight Single Wave Mode**: When `--depth 1`, `1` milestone, `<= 2` active tasks, and the project does not package a plugin, compiler, or developer tool, keep only a concise `REQUEST.md` (`<= 25` lines), `schedule.json`, and worker briefs, skipping `CODEBASE_MAP.md`, `PLAN.md`, `CONTRACTS.md`, `DECISIONS.md`, and a separate Block C `final-auditor`. Use the full artifact set and a fresh Block C `final-auditor` for multi wave, multi tier, `>= 3` active tasks, or packaging work.
   - **Two Stage `M0` Provisional Anchor**: Separate the user's underlying problem from suggested implementation steps, probe gray areas with concrete input and output examples plus `wont` exclusions, run a cold intent `critic` on broad requests, and confirm intent before drafting wave tables. When an unconfirmed `--user-check` sample milestone exists at Checkpoint 1, `lock-request` locks `REQUEST.md` in `provisional` status so lower workers cannot edit it while `coordinator` can still refine `--goal` during `M0` via `lock-request --reason` or `confirm-intent --milestone M0 --note <text> --goal <final-goal>`. Confirming the last `--user-check` milestone automatically promotes the anchor to permanent locked status and snapshots active `must` requirements into `baseline_must`.
   - **Baseline `must` Drift Control**: Once permanently locked, the one sentence core goal is immutable in code (with an external mirror under `<guards_dir>/anchors/`). Detailed requirement changes go only through `coordinator` via `update-req`, graded automatically into `low`, `medium`, and `high` rework cost tiers. `update-req` escalates to `high` cost if a change erodes half or more of `baseline_must` requirements or pushes cumulative rework load past `50%` of `peak_done_load` (when `peak_done_load >= 4`). Dropping or demoting 100% of `baseline_must` requirements is rejected in code with no override.
   - **Four External Source Tiers**: Classify external references via `add-source` across Tier 1 (official docs, standards, source, papers), Tier 2 (maintainer posts, curated feeds), Tier 3 (community hints requiring `--verified-by`), and disallowed sources (`init --blocked-domains`).
   - **Three Enforcement Layers**: Pair `hooks.json` and `swarm_guard.py` (scoping worker guards, `swarm add` checks, and pause windows per conversation and project while keeping vendor cooldowns global) with cached `verify-hooks` shell probes, external anchor mirror verification, and automatic Git `--check-files` proofs on `complete-task`.
   - **Code Structure, Merge Queue, and Rotation**: Configure `check-code` rules early (`M0`), register quantitative baselines with `set-metric`, require failing reproduction runs (`--repro-fail`) on bugfixes, verify `tested_base_commit` against `HEAD`, track worker `long_context_recall` budgets, log dead ends, and write `HANDOFF.md` snapshots.
3. **Block C: Convergence Audit and Delivery (Checkpoint 2)**: Run `pm_track.py validate --check-completion` to verify the locked core goal, external anchor mirror, confirmed `--user-check` milestones, and `done` coverage for every active `must` requirement. In full mode, spawn a fresh `final-auditor` directly for integrated testing, semantic drift checks against `request_anchor`, clean tree checks, and isolated packaging checks (Lightweight Single Wave Mode relies on the independent leaf `verifier` plus `validate --check-completion`). Fix local defects in Block C, or reopen Block B for a new wave if structural flaws appear. Run final `pm_track.py gc --archive-closed-milestones` and `pm_track.py model-stats --catalog` before delivery.

## Key CLI Subcommands (38 Total)

`skills/swarm-teamwork/scripts/pm_track.py` manages `schedule.json`, `runtime-guards.json`, `model-catalog.json`, `PROGRESS.md`, and `HANDOFF.md`:

- `check-schema` / `verify-hooks` / `apply-plan`: Inspect `schedule.json`, `model-catalog.json`, and artifact directories for `schema_version` 2 conflicts without modifying files, verify `hooks.json` with four live shell probes (optional `--use-cache`), and validate plus apply a full project or wave plan in one atomic transaction.
- `lock-request` / `add-req` / `update-req` / `confirm-intent` / `add-source`: Manage the two stage `M0` provisional and permanent core goal anchor, `baseline_must` snapshots, external anchor mirror, `must`/`should`/`could`/`wont` requirements with rework and drift checks, `--user-check` sample milestone confirmation (with optional `--goal` revision during `M0`), and tiered external sources.
- `sync-models` / `model-stats`: Sync pricing, context windows, and vision support from OpenRouter with LiteLLM JSON fallback, and merge empirical per model stats across projects.
- `init` / `add-milestone` / `activate-milestone` / `close-milestone` / `drop-milestone`: Manage iterative waves, `--user-check` sample milestones, `--blocked-domains`, `--ssh-host`, `--repo-dir`, code rules, and milestone reopening.
- `add-task` / `update-task` / `cancel-task` / `set-task-status` / `set-profile`: Manage directed task graphs with `--reqs`, `--sources`, `--complexity`, `--kind`, `--competitive-group`, directory or glob `--files` scopes, and cascading `--reopen --cascade`.
- `check-code` / `set-metric` / `run-verify` / `record-review` / `complete-task`: Enforce line limits, import layers, stray file checks, metric baselines, and bugfix reproduction. Verify Git file ownership and `tested_base_commit` locally or over SSH.
- `add-worker` / `switch-model` / `kill-worker` / `vendor-cooldown` / `check-quota` / `prepare-isolated-review`: Register worker guard boundaries, handle quota cooldowns, switch models live, and stage anonymized outputs for isolated review.
- `add-issue` / `close-issue` / `set-seq` / `validate` / `render` / `handoff` / `gc`: Track risks, assumptions, issues, dependencies, and dead ends, run `validate --check-completion`, render `PROGRESS.md` and `HANDOFF.md`, and archive closed waves.

## Installation

Clone this repository into your Antigravity global plugins directory:

```bash
git clone https://github.com/NintendoFanboy-854/swarm-teamwork.git ~/.gemini/config/plugins/swarm-teamwork
```

Antigravity discovers the plugin, registers `hooks.json`, and loads `/swarm-teamwork` on your next turn.

## Usage

```text
/swarm-teamwork Build a local sync CLI with full contract tests and incremental migration
```

Skip the interactive scoping interview when requirements are already written (Block A schema checks, hook probes, model confirmation, and workspace inspection still run):

```text
/swarm-teamwork [skip-interview] Implement the specification in REQUEST.md
```

## Running Tests

Run the standard library test suite from the plugin directory without writing bytecode caches:

```bash
python -B -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v
```

## License

Licensed under the [MIT License](LICENSE).
