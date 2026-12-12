# Swarm Teamwork

Swarm Teamwork is an open-source Antigravity plugin that runs non-linear, self-similar software engineering lifecycles purely on native `swarm` workers.

Every run begins with live model and effort variant confirmation before planning. Upper tiers explicitly dispatch only the focused micro-guides each worker needs for its current role and task. Plans evolve live inside a ledger verified by script, finished artifacts are garbage collected, team depth scales from 1 to 3 tiers, and final audit can reopen engineering waves if structural flaws appear.

## What Is Included

- `skills/swarm-teamwork/SKILL.md`: Lean coordinator runbook for `/swarm-teamwork` with an explicit Upper-Tier Micro-Guide Routing Table across Blocks A, B, and C.
- Nine focused micro-guides inside `skills/swarm-teamwork/references/` (explicitly routed by upper tiers so workers never read unrelated guides):
  - `comm-core.md`: Plain language, short definitions for needed terms, beginner escape options, premise checking, command or citation evidence, and computation via code.
  - `model-profiling.md`: Local cache lookup first (`~/.gemini/config/swarm-teamwork/model-catalog.json`) and live `swarm{action:"models", all:true}` inventory. Covers effort variant provenance (`variant_evidence`, `local_stats`), Thinking Effort Ladder (`low`, `medium`, `high`, and escalation to `xhigh`), cost posture, and vendor brief layouts.
  - `env-python.md`: Uninitialized `conda`, `mamba`, `micromamba`, `uv`, `poetry`, and `.venv` discovery without `conda init`, guardrails against automatic runtime installs, and strict live IP geolocation (`loc=CN` only) mirror guidance.
  - `scoping-and-loop.md`: Plain scoping interviews, `search_web` grounding, One-Sentence Core Goal (`REQUEST.md`), and Reality Beats Plan (`PLAN.md`). Covers five composable process blocks, Active-Wave Horizon Rule, artifact critique before coding, live replanning, and integrity modes.
  - `lead-orchestration.md`: Adaptive 1, 2, or 3 tier hierarchy, Upper-Tier Explicit Micro-Guide Dispatch Rule, `parent` and `tier` tracking, bottom-up teardown, and orphan cleanup. Also covers 2 to 5 line board pointers, conditional `monitor`, quota switching, 3-round loop breaking, and recovery.
  - `leaf-implementer.md`: Focused authoring card covering exclusive file ownership, scratch directory rule (`<artifact_dir>/tmp/<worker>/`), clean working tree allowlist check, portable `share` to `inherit` patch export, unit logs, and compact `[done]` handoffs.
  - `leaf-verifier.md`: Focused independent review card covering read-only isolation, real command execution against `REQUEST.md` and `CONTRACTS.md`, integrity mode checks, STRIDE security checks, cross-model blind review, structured reviews, and the 3-round cap.
  - `workspace-gc.md`: Strict artifact boundary outside the target repo, ban on temporary scripts inside the target repo, and merge allowlist checks. Covers `pm_track.py gc` cleanup, milestone archival (`--archive-closed-milestones`), compact closed milestones in `PROGRESS.md`, and staging cleanup.
  - `final-audit-bootstrap.md`: Focused `final-auditor` card covering integrated verification, clean working tree and stray file audits, Macro Re-Entry into Block B on structural flaws, and isolated bootstrapping with external oracles.
- `skills/swarm-teamwork/scripts/pm_track.py`: Python standard library CLI for validating `schedule.json` (DAG cycles, disjoint file ownership, WIP caps, CPM/PERT math, command logs, RAID items, and worker trees). Also runs live replanning, artifact garbage collection (`gc`), empirical model stats (`model-stats`), and compact `PROGRESS.md` rendering.
- `skills/swarm-teamwork/scripts/test_pm_track.py`: Standard library unit test suite for `pm_track.py`.

## Workflow Architecture (v0.4.0)

1. **Block A: Mandatory Start (Before Any Planning)**: Query live models and discrete effort variants with `swarm{action:"models", all:true}` and check `~/.gemini/config/swarm-teamwork/model-catalog.json` first. Run incremental web lookups only for unseen or expired entries, recording `variant_evidence`. Confirm capability tiers, effort levels, cost tiers, and cost posture with the user, then inspect the workspace, Python environments, and external facts read-only. This block runs even with `[skip-interview]`.
2. **Block B: Recursive Engineering State Loop**: Move freely across `Scoping <-> Discovery / Spike <-> Contracts & Active-Wave Plan <-> Execution & Small-Batch Integration <-> Independent Verification & Critique <-> Reflect & Live Replan`.
   - **Upper-Tier Explicit Micro-Guide Routing**: Upper tiers choose whichever micro-guides genuinely apply to each worker's role and task (whether one, two, four, or more), list those exact paths in its brief, and omit unrelated guides.
   - **Active-Wave Horizon and Live Replanning**: Keep future milestones coarse (`planned`), decompose only the active wave, append wave retrospectives to `DECISIONS.md`, and update `schedule.json` live via `pm_track.py`.
   - **Workspace Hygiene and Garbage Collection**: Workers keep all scratch scripts inside `<artifact_dir>/tmp/<worker>/`, and leads check file allowlists on every merge. `pm_track.py gc` prunes finished task artifacts, and `--archive-closed-milestones` archives historical logs while collapsing closed milestones in `PROGRESS.md`.
   - Pause at Checkpoint 1 (scope, active wave plan, and model mapping table) before spawning engineering workers, and during execution only when assumptions fail, external contracts need approval, or scope shifts.
3. **Block C: Convergence Audit and Delivery (Checkpoint 2 with Macro Re-Entry)**: Spawn a fresh `final-auditor` directly for integrated verification, clean working tree audit, and isolated bootstrapping for developer tools or plugins. Fix tactical defects in Block C, or trigger Macro Re-Entry into Block B on structural flaws. Run final `pm_track.py gc` and `pm_track.py model-stats` before delivery.

## Live Replanning, Garbage Collection, and Model Stats Commands

`skills/swarm-teamwork/scripts/pm_track.py` tracks live state in `schedule.json` and renders compact `PROGRESS.md` reports:

- `update-task`: Revise an unfinished task's title, milestone, owner, files, dependencies, PERT estimates, or wave while enforcing DAG and disjoint ownership rules.
- `supersede-task`: Mark an unfinished task `superseded` or `cancelled`, release file locks, and rewire (`--rewire-deps --replaced-by <id>`) or detach (`--detach-deps`) downstream dependencies.
- `activate-milestone` / `drop-milestone` / `set-profile`: Promote waves, cancel obsolete unstarted milestones, and log building block switches in `PROGRESS.md` Section 8 (`Plan Evolution Log`).
- `gc`: Remove obsolete patches, task briefs, intermediate review drafts, and `tmp/` directories of killed workers (`--artifact-dir <dir>`, optional `--dry-run`). With `--archive-closed-milestones`, move historical logs of closed or dropped milestones into `archive/<milestone>/logs/`.
- `model-stats`: Aggregate task counts, first pass completion rates, rejection rounds, and verification runs for each model (`--format json|markdown`). Pass `--catalog <path>` to merge `local_stats` into `model-catalog.json`.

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
python -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v
```

## License

Licensed under the [MIT License](LICENSE).
