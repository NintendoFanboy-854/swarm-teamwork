# Swarm Teamwork

Swarm Teamwork is an open-source Antigravity plugin that runs non-linear, self-similar software engineering workflows purely on native `swarm` workers.

Every run begins with live model confirmation before any planning. The coordinator plans only the active wave in detail, composes process building blocks as evidence arrives, and updates plans during execution in a script-checked ledger. Team depth scales from 1 to 3 tiers, and final audit can reopen engineering waves if structural flaws appear.

## What Is Included

- `skills/swarm-teamwork/SKILL.md`: Main coordinator runbook for `/swarm-teamwork`. It uses three blocks: Mandatory Start, Recursive Engineering State Loop, and Convergence Audit with Macro Re-Entry.
- `skills/swarm-teamwork/references/communication-rules.md`: Rules for plain language, explaining terms, beginner default options, premise checks, and verifiable evidence. Every worker reads this file first.
- `skills/swarm-teamwork/references/environment-setup.md`: Virtual environment discovery without requiring `conda init`, named environment listing, guardrails against automatic runtime installs, and conditional Mainland China (`loc=CN`) mirror guidance.
- `skills/swarm-teamwork/references/process-selector.md`: Composable engineering building blocks (Focused, Spiral Spike-First, Contract-First V-Model, Strangler Migration, Investigation/Review) and the Active-Wave Horizon Rule. It also covers artifact critique before coding, live replanning commands, macro re-entry, integrity modes, testing depth, security checks, and isolated bootstrapping.
- `skills/swarm-teamwork/references/hierarchy-and-anti-stall.md`: Adaptive 1, 2, or 3 tier governance, short board pointers, portable `share` to `inherit` patch handoffs, and orphan cleanup. It also covers stall monitoring, quota switching, 3-round loop recovery, and restart or compaction recovery.
- `skills/swarm-teamwork/references/model-catalog-protocol.md`: Model registry schema with no hardcoded model names, local cache lookup before web search, and live capability and cost tier confirmation. It also covers `unverified` handling for private models and vendor brief formatting.
- `skills/swarm-teamwork/scripts/pm_track.py`: Python standard library CLI for validating `schedule.json` (DAG cycles, disjoint file ownership, WIP caps, CPM/PERT math, command logs, RAID items, and worker trees). It also runs live replanning and generates `PROGRESS.md`, including Section 8 (Plan Evolution Log).
- `skills/swarm-teamwork/scripts/test_pm_track.py`: Standard library unit tests for `pm_track.py`.

## Workflow Architecture (v0.3.0)

1. **Block A: Mandatory Start (Before Any Planning)**: Query live models with `swarm{action:"models", all:true}` and read `~/.gemini/config/swarm-teamwork/model-catalog.json` first. Run web lookup only for unseen or expired models. Confirm capabilities, cost tiers, reasoning variants, and budget posture with the user. Then inspect the workspace, Python environments, and external facts read-only. This block runs even with `[skip-interview]`.
2. **Block B: Recursive Engineering State Loop**: Move freely across `Scoping <-> Discovery / Spike <-> Contracts & Active-Wave Plan <-> Execution & Small-Batch Integration <-> Independent Verification & Critique <-> Reflect & Live Replan` as evidence arrives.
   - **Active-Wave Horizon Rule**: Keep future milestones coarse and provisional. Register concrete tasks in `schedule.json` only for the active wave.
   - **Self-Similar Cycles Everywhere**: Repeat the same five steps (`clarify -> draft or build -> independent external verification -> refine defects -> reflect and reshape`, capped at 3 rounds) for code and for complex design artifacts (`REQUEST.md`, `CONTRACTS.md`, `PLAN.md`).
   - **Mandatory Replan Check After Each Wave**: After each wave or surprise finding, re-evaluate remaining milestones, append a short retrospective to `DECISIONS.md`, and update `schedule.json` with live replanning commands.
   - Pause at Checkpoint 1 (scope, active wave plan, and role mapping table) before adding engineering workers. Pause during execution only when assumptions fail, external contracts need approval, or a blocker requires user input.
3. **Block C: Convergence Audit and Delivery (Checkpoint 2 with Macro Re-Entry)**: The coordinator adds a fresh `final-auditor` directly to run end-to-end checks and isolated bootstrapping for developer tools or plugins. Localized tactical defects trigger targeted fixes and re-audit. Architectural, contract, or requirement flaws trigger macro re-entry into Block B for a new refinement wave instead of a temporary workaround patch.

## Live Replanning Commands

`skills/swarm-teamwork/scripts/pm_track.py` records plan changes in `schedule.json` and renders them into Section 8 (`Plan Evolution Log`) of `PROGRESS.md`:

- `update-task`: Revise an unfinished task's title, milestone, owner, files, dependencies, PERT estimates, or wave while checking DAG cycles and disjoint file ownership.
- `supersede-task`: Mark an unfinished task `superseded` or `cancelled`, release its file locks, and optionally rewire (`--rewire-deps --replaced-by <id>`) or detach (`--detach-deps`) downstream dependencies.
- `activate-milestone`: Promote a provisional or refinement milestone to active work (optionally with `--deactivate-others`).
- `drop-milestone`: Drop an unclosed milestone that has no `done` tasks or active workers, cancelling its remaining unfinished tasks.
- `set-profile`: Record a switch in active engineering building blocks during execution (for example `spike -> contract+strangler`) with a reason.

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
