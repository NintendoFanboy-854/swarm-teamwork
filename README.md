# Swarm Teamwork

Swarm Teamwork is an open-source Antigravity plugin that runs non-linear, multi-tier iterative software engineering lifecycles purely on native `swarm` workers.

Every run begins with live model and effort variant confirmation before planning. Upper tiers assign every lower worker exactly one cohesive role playbook plus an explicit Project Artifact Read Allowlist so workers never hunt across files or ingest stale history. Plans evolve live inside a ledger verified by script, finished artifacts are garbage collected, and team depth scales from 1 to 3 tiers. Final audit can reopen Block B for a new wave if structural flaws appear.

## What Is Included

- `skills/swarm-teamwork/SKILL.md`: Lean coordinator runbook for `/swarm-teamwork` with a 4 level Conflict Priority Order, plain scoping rules, and a Role Routing Table across Blocks A, B, and C.
- Four cohesive role playbooks inside `skills/swarm-teamwork/references/` (every lower worker reads exactly one playbook on startup):
  - `setup-models-and-env.md`: Read once at startup by `coordinator` (or a Block A Step 3 `explorer` after models are confirmed). Covers local `model-catalog.json` caching, effort variant provenance, Thinking Effort Ladder, plain Markdown brief layout, uninitialized Python environment discovery without `conda init`, and strict `loc=CN` mirror guidance.
  - `lead-playbook.md`: Single playbook for `program-lead`, `orch-m{N}`, `lead-<area>`, and Block B `coordinator`. Covers the one-sentence goal, active wave planning, composable process blocks, 1 to 3 tier scaling, concurrency limits, and verifier rotation on large waves. Also covers bottom up teardown, quota switching, vendor cooldowns, additive `model-stats`, RAID tracking, workspace GC, remote SSH `git worktree` teardown, wave archiving, and a concise CLI reference for all 24 `pm_track.py` subcommands.
  - `implementer-playbook.md`: Single playbook for `implementer`, `fixer`, and `test-author` workers. Covers factual evidence rules, exclusive file ownership, explicit `test-author` test file scope, and strict `<artifact_dir>/tmp/<worker>/` scratch boundaries. Also covers clean working tree checks, portable patch and remote SSH `git worktree` handoffs, and strict 2 to 3 line board receipts.
  - `verifier-playbook.md`: Single playbook for `verifier`, `critic`, `challenger`, `sec-auditor`, and `final-auditor` roles. Covers read-only independence, real command verification, integrity modes, STRIDE security checks, blind review, and structured review files. Also covers strict 2 to 3 line board receipts, the 3 round cap, clean tree audits, returning to Block B on structural flaws, and isolated bootstrapping with external oracles.
- `skills/swarm-teamwork/scripts/pm_track.py` and `skills/swarm-teamwork/scripts/pm_track_lib/`: Thin Python 3.10+ standard library CLI entrypoint backed by an internal modular package (`storage.py`, `validation.py`, `render.py`, `commands.py`, `maintenance.py`). Provides atomic JSON writes, cross-platform file locking, DAG/CPM validation, live replanning, live model switches, vendor cooldown tracking, expanded artifact garbage collection (`gc`), additive empirical `model-stats`, and compact `PROGRESS.md` rendering.
- `skills/swarm-teamwork/scripts/test_pm_track.py`: Standard library unit test suite for `pm_track.py` and `pm_track_lib`.

## Workflow Architecture (v0.5.2)

1. **Block A: Mandatory Start (Before Any Planning)**: Query live models and discrete effort variants with `swarm{action:"models", all:true}` and check `~/.gemini/config/swarm-teamwork/model-catalog.json` first. Run incremental web lookups only for unseen or expired entries, recording `variant_evidence`. Confirm capability tiers, effort levels, cost tiers, and cost posture with the user, then inspect the workspace, Python environments, and external facts in read-only mode. This block runs even with `[skip-interview]`.
2. **Block B: Recursive Engineering State Loop**: Move freely across iterative scoping, discovery, contracts, active wave execution, independent verification, and live replanning as evidence arrives.
   - **Iterative Decision Tree Scoping**: Walk every unresolved design branch one question at a time, interleaving codebase and web checks with questioning. Critique the requirements draft (with an independent critic on large projects) and loop back with follow-up questions before locking `REQUEST.md`.
   - **One Playbook Per Role and Read Allowlists**: Upper tiers assign each worker exactly one role playbook and its explicit project artifact read allowlist. Leaf workers post strict 2 to 3 line receipts on the board instead of bulleted diff summaries.
   - **Active Wave Planning, Verifier Rotation, and Live Replanning**: Detail only the active wave while keeping future milestones provisional (`planned`), rotate fresh verifiers across heavy review batches, and update `schedule.json` live via `pm_track.py`. Archive completed wave entries from `DECISIONS.md` and `CONTRACTS.md` into `archive/` at wave boundaries.
   - **Vendor Cooldowns and Workspace Hygiene**: Record long HTTP 429 cooldowns via `vendor-cooldown` and route directly to fallback pools, pairing sibling model subfamilies when only one vendor remains. Keep scratch scripts inside `<artifact_dir>/tmp/<worker>/`, check file allowlists on every merge, and run `pm_track.py gc` with `--seq` and `--repo-dir`.
   - Pause at Checkpoint 1 (scope, active wave plan, and model mapping table) before spawning engineering workers. Pause during execution only when assumptions fail, external contracts need approval, or scope shifts.
3. **Block C: Convergence Audit and Delivery (Checkpoint 2)**: Spawn a fresh `final-auditor` directly for integrated verification, clean working tree audit, and isolated bootstrapping with external oracles for developer tools or plugins. Fix tactical defects in Block C, or return to Block B for a new wave on structural flaws. Run final `pm_track.py gc` and `pm_track.py model-stats --catalog` before delivery.

## Live Replanning, Quota, Garbage Collection, and Model Stats Commands

`skills/swarm-teamwork/scripts/pm_track.py` tracks live state in `schedule.json` and renders compact `PROGRESS.md` reports:

- `update-task`: Revise an unfinished task's title, milestone, owner, files, dependencies, optional PERT estimates, or wave while enforcing DAG and disjoint ownership rules.
- `supersede-task`: Mark an unfinished task `superseded` or `cancelled`, release file locks, and rewire (`--rewire-deps --replaced-by <id>`) or detach (`--detach-deps`) downstream dependencies.
- `activate-milestone` / `close-milestone` / `drop-milestone` / `set-profile`: Promote waves, close milestones with `--seq`, cancel obsolete unstarted milestones, and log building block switches in `PROGRESS.md` Section 8 (`Plan Evolution Log`).
- `switch-model` / `vendor-cooldown`: Record live worker model switches in `model_history` and `replan_log`, and track or clear active vendor HTTP 429 cooldowns rendered in `PROGRESS.md` Section 1.
- `run-verify` / `complete-task`: Run verification commands with a configurable `--timeout` and `--check-files` allowlist checks (via `--base` or `--patch`). Use `complete-task` after merge for atomic signoff, `done` status, optional worker teardown, `--seq` update, and `PROGRESS.md` render.
- `gc`: Remove finished task patches, task and killed worker briefs, matched `reviews/<tid>-*.md` files using longest-prefix task ID matching, and killed worker `tmp/` trees (`--artifact-dir <dir>`, optional `--dry-run`, `--seq <int>`, `--repo-dir <path>`). With `--repo-dir`, `gc` runs `git worktree prune` and reports leftover linked worktrees. With `--archive-closed-milestones`, it moves closed milestone logs, stage reports, and `snapshots/<ms>` directories into `archive/<milestone>/`.
- `model-stats`: Aggregate author tasks and verifier signoffs per model (`--format json|markdown`), skipping unassigned `todo` tasks. Each task and signoff is attributed to the historical model active at that time across `switch-model` changes. With `--catalog <path>`, merge counts additively by project under `by_project` and upgrade `variant_evidence` to `local_observed`.

## Installation

Clone this repository into your Antigravity global plugins directory:

```bash
git clone https://github.com/NintendoFanboy-854/swarm-teamwork.git ~/.gemini/config/plugins/swarm-teamwork
```

Antigravity automatically discovers the plugin and loads `/swarm-teamwork` on your next turn.

## Usage

```text
/swarm-teamwork Build a local sync CLI with full contract tests and migration support
```

Skip the interactive scoping interview when requirements are already documented (Block A model confirmation and workspace grounding still run):

```text
/swarm-teamwork [skip-interview] Implement the specification in REQUEST.md
```

## Testing the Tracking Script

Run the standard library test suite from the plugin directory:

```bash
python -B -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v
```

## License

Licensed under the [MIT License](LICENSE).
