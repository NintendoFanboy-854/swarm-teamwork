# Swarm Teamwork

Swarm Teamwork is an open-source Antigravity plugin for multi-tier software engineering on native `swarm` workers.

Every run confirms live models and effort variants before planning. Upper tiers give each lower worker one role playbook and an explicit artifact read allowlist so workers stay focused on current files.

Plans update live inside a ledger verified by script, finished artifacts are cleaned up between waves, and team depth scales from 1 to 3 tiers. Final audit can reopen Block B for a new wave if structural flaws appear.

## What Is Included

- `hooks.json` and `skills/swarm-teamwork/scripts/swarm_guard.py`: `PreToolUse` hook rules that block spawns or model switches to cooled vendors, block `[stall]` posts during active cooldown pauses, and enforce file and tool limits on isolated review sessions.
- `skills/swarm-teamwork/SKILL.md`: Coordinator runbook for `/swarm-teamwork` with a 4 level Conflict Priority Order, plain scoping rules, and a Role Routing Table across Blocks A, B, and C.
- Four role playbooks inside `skills/swarm-teamwork/references/` (every lower worker reads one playbook on startup):
  - `setup-models-and-env.md`: Read once at startup by `coordinator` or a Block A Step 3 `explorer`. Covers local `model-catalog.json`, `runtime-guards.json`, `check-quota`, effort provenance, the Thinking Effort Ladder, plain briefs, uninitialized Python discovery, and conditional `loc=CN` mirror guidance.
  - `lead-playbook.md`: Playbook for `program-lead`, `orch-m{N}`, `lead-<area>`, and Block B `coordinator`. Covers directed task graphs, wave planning, process blocks, 1 to 3 tier scaling, concurrency limits, verifier rotation, isolated review setup, remote SSH workflows, quota cooldowns, workspace cleanup, and all 26 `pm_track.py` subcommands.
  - `implementer-playbook.md`: Playbook for `implementer`, `fixer`, and `test-author` workers. Covers factual reporting, file and directory or glob ownership, `test-author` scope, `<artifact_dir>/tmp/<worker>/` scratch boundaries, portable patches, remote SSH `git worktree` handoffs, and 2 to 3 line board receipts.
  - `verifier-playbook.md`: Playbook for `verifier`, `critic`, `challenger`, `sec-auditor`, `final-auditor`, and `isolated-reviewer` roles. Covers read-only verification, local verification logs, integrity modes, STRIDE security checks, structured reviews, the 3 round limit, final convergence audit, and isolated output review.
- `skills/swarm-teamwork/scripts/pm_track.py` and `skills/swarm-teamwork/scripts/pm_track_lib/`: Python 3.10+ standard library CLI with 26 subcommands backed by modular storage, validation, rendering, command, and maintenance modules. Provides atomic JSON writes, file locking, directed task graph validation, directory and glob file scopes, live replanning, remote SSH Git checks, quota cooldowns, isolated review staging, workspace cleanup, additive `model-stats`, and compact `PROGRESS.md` rendering.
- `skills/swarm-teamwork/scripts/test_pm_track.py`: Standard library unit test suite covering `pm_track.py`, `pm_track_lib`, and `swarm_guard.py`.

## Workflow Architecture (v0.6.0)

1. **Block A: Mandatory Start (Before Any Planning)**: Call `swarm{action:"models", all:true}` and read `~/.gemini/config/swarm-teamwork/model-catalog.json` first. Run web lookups only for unseen or expired models, confirm tiers and cost posture with the user, and inspect the workspace and Python environments in read-only mode. This block runs even with `[skip-interview]`.
2. **Block B: Iterative Engineering Loop**: Move across scoping, discovery, contracts, directed wave execution, independent verification, and live replanning as evidence arrives.
   - **Iterative Decision Tree Scoping**: Walk unresolved design branches one question at a time, interleaving codebase and web checks with questioning. Critique the requirements draft before locking `REQUEST.md`.
   - **Directed Task Graphs and Reopening**: Treat each wave as a directed task graph rather than a flat parallel batch. Tasks ordered by `deps` may share files in sequence, and `--files` accepts directories and glob patterns. Reopen flawed upstream tasks with `--reopen --cascade` so finished downstream checks reset to `todo`.
   - **One Playbook Per Role, Hook Guards, and Isolated Review**: Give each worker one playbook and an explicit read allowlist. Use `hooks.json` and `swarm_guard.py` to block cooled vendors, pause noisy stall alerts, and restrict `isolated-reviewer` sessions to staged outputs.
   - **Local Project Folder for Remote SSH**: Keep `<artifact_dir>`, `schedule.json`, `PROGRESS.md`, `CONTRACTS.md`, and `model-catalog.json` on the local machine. Pass `--ssh-host` and `--repo-dir` at `init` so `pm_track.py` runs Git file checks and worktree pruning over SSH.
   - **Quota Cooldowns and Wave Cleanup**: Track low quotas and HTTP 429 cooldowns with `check-quota` and `vendor-cooldown`. At wave close, run `pm_track.py gc --archive-closed-milestones` to archive wave reviews, `logs/` subdirectories, and tagged closed wave sections in `DECISIONS.md` and `CONTRACTS.md`.
   - Pause at Checkpoint 1 before spawning engineering workers. Pause during execution only when core assumptions fail, external contracts need approval, or scope changes.
3. **Block C: Convergence Audit and Delivery (Checkpoint 2)**: Spawn a fresh `final-auditor` directly for integrated verification, clean tree checks, and isolated testing with external oracles for developer tools or plugins. Fix local defects in Block C, or return to Block B for a new wave on structural flaws. Run final `pm_track.py gc` and `pm_track.py model-stats --catalog` before delivery.

## Key Ledger and Guard Commands

`skills/swarm-teamwork/scripts/pm_track.py` exposes 26 subcommands to manage `schedule.json`, local `runtime-guards.json`, and compact `PROGRESS.md` reports:

- `init` / `add-task` / `update-task`: Store optional `--ssh-host` and `--repo-dir` settings, accept directory and glob `--files` scopes, and allow tasks ordered by dependencies to share files in sequence.
- `set-task-status` / `supersede-task`: Reopen a finished task with `--reopen --cascade --reason` to reset finished downstream tasks to `todo`, or retire obsolete tasks and rewire or detach downstream dependencies.
- `activate-milestone` / `close-milestone` / `drop-milestone` / `set-profile`: Promote waves, close milestones with monotonic `--seq`, drop obsolete milestones, and record process block switches.
- `check-quota` / `vendor-cooldown` / `switch-model`: Parse `swarm models` output against a remaining quota threshold, block cooled vendors in `runtime-guards.json`, and log live model switches without killing workers.
- `prepare-isolated-review` / `add-worker`: Stage anonymized output files into `<artifact_dir>/isolated/<task-id>/` and register an isolated review session's `conversation_id` so `swarm_guard.py` enforces strict read and tool limits.
- `run-verify` / `complete-task`: Run verification commands with `--timeout`, check `--files` allowlists over local or SSH Git, or record an existing verifier log with `--verify-log` and `--verify-cmd` without rebuilding on slow machines.
- `gc` / `render` / `model-stats`: Prune finished patches, briefs, reviews, worker `tmp/` folders, and linked Git worktrees locally or over SSH. Archive closed wave reviews, `logs/` subdirectories, and tagged `DECISIONS.md` and `CONTRACTS.md` sections, render compact `PROGRESS.md`, and merge empirical model counts into `model-catalog.json`.

## Installation

Clone this repository into your Antigravity global plugins directory:

```bash
git clone https://github.com/NintendoFanboy-854/swarm-teamwork.git ~/.gemini/config/plugins/swarm-teamwork
```

Antigravity automatically discovers the plugin, registers `hooks.json`, and loads `/swarm-teamwork` on your next turn.

## Usage

```text
/swarm-teamwork Build a local sync CLI with full contract tests and migration support
```

Skip the interactive scoping interview when requirements are already written (Block A model confirmation and workspace checks still run):

```text
/swarm-teamwork [skip-interview] Implement the specification in REQUEST.md
```

## Testing the Tracking Script and Hook Guard

Run the standard library test suite from the plugin directory:

```bash
python -B -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v
```

## License

Licensed under the [MIT License](LICENSE).
