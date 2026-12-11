# Swarm Teamwork

An open-source Antigravity plugin that runs structured software engineering workflows purely on native `swarm`, without `subagent` orchestration. Instead of forcing one default template or hardcoded model list, it composes engineering building blocks dynamically across milestones and subsystems, repeats self-similar iterative refinement across task, milestone, and project scales (bounded by external immutable verification and iteration caps), scales hierarchy from 1 to 3 tiers, profiles live models dynamically from public sources, and enforces machine-checked progress tracking.

## What Is Included

- `skills/swarm-teamwork/SKILL.md`: Main coordinator runbook for `/swarm-teamwork`.
- `skills/swarm-teamwork/references/communication-rules.md`: Plain-language communication, term explanation, beginner-friendly default escape options, premise checking, and factual evidence rules passed to all workers.
- `skills/swarm-teamwork/references/environment-setup.md`: Virtual environment discovery without requiring `conda init`, named environment enumeration, non-installing discovery guardrails, and conditional Mainland China package mirror guidance.
- `skills/swarm-teamwork/references/process-selector.md`: Dynamically composable engineering building blocks (Focused, Spiral Spike-First, Contract-First V-Model, Strangler Migration, Investigation/Review), self-similar iterative refinement across scales (external immutable verification + bounded iteration budget), integrity modes, five design artifacts, layered testing, security checks, retrospectives, and isolated bootstrapping verification.
- `skills/swarm-teamwork/references/hierarchy-and-anti-stall.md`: Adaptive 1/2/3-tier governance, flat-board pointer rules, portable `share` to `inherit` patch handoff, parent/tier orphan cleanup, stall monitoring, quota switching, 3-round loop recovery, and restart/compaction recovery.
- `skills/swarm-teamwork/references/model-catalog-protocol.md`: Zero-hardcoded model registry schema, lazy `model-profiler` worker workflow, `unverified` handling for private or preview models, and vendor prompting format adaptation.
- `skills/swarm-teamwork/scripts/pm_track.py`: Zero-dependency Python standard library CLI for `schedule.json` validation (DAG cycle check, disjoint file ownership, WIP caps, rolling-wave CPM/PERT, binary 0/100 command log capture, RAID checks, parent/tier tree tracking) and automatic `PROGRESS.md` rendering.
- `skills/swarm-teamwork/scripts/test_pm_track.py`: Standard library unit tests for `pm_track.py`.

## Workflow Overview

1. **Priority 1 Model Capability, Cost & Tier Confirmation + Workspace Grounding**: Immediately query live models via `swarm{action:"models", all:true}`, load cached profiles from `~/.gemini/config/swarm-teamwork/model-catalog.json` first (fetching incrementally only for unseen or expired models), confirm model capabilities, cost/burn tiers, reasoning variants, and cost posture with the user, and inspect the repository read-only.
2. **Scoping Interview**: Walk down unresolved decision branches one question at a time in plain language using `ask_question`, confirming goals, verification criteria, integrity strictness, and initial engineering building blocks. Skip with `[skip-interview]` (Priority 1 model confirmation still runs).
3. **Artifacts and Schedule Blueprint (Checkpoint 1)**: Write `REQUEST.md`, `DECISIONS.md`, `CONTRACTS.md` (when applicable), `PLAN.md`, and initialize `schedule.json`, map roles to the confirmed live model tiers with fallbacks, and wait for user approval of scope, initial composable pattern mix, hierarchy depth, and final role-to-model table.
4. **Pure-Swarm Tiered Execution and Iterative Refinement**: Scale hierarchy from 1 to 3 tiers based on project size. Repeat the self-verifying clarify, build, verify, refine, and reflect loop at task and milestone scales, reshaping process patterns as risks change. Keep board posts to 2-to-5 line pointers while storing detailed specs, patches, and logs on disk. Merge verified changes in small batches with immediate integration checks and automated `PROGRESS.md` updates.
5. **Independent Final Audit and Delivery (Checkpoint 2)**: The coordinator spawns a fresh `final-auditor` worker directly to re-run end-to-end checks against `REQUEST.md` and integrity rules before presenting verified deliverables.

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

To skip the interactive scoping interview when requirements are already documented:

```text
/swarm-teamwork [skip-interview] Implement the specification in REQUEST.md
```

## Testing the Tracking Script

Run the included standard library test suite from the plugin directory:

```bash
python -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v
```

## License

Licensed under the [MIT License](LICENSE).
