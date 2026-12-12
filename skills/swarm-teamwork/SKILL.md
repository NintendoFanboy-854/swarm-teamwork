---
name: swarm-teamwork
description: >-
  Run non-linear, self-similar software engineering lifecycles purely on
  Antigravity swarm with plain scoping, composable process blocks, Active-Wave
  Horizon planning, and live replanning. It adds micro-guides routed by upper
  tiers, effort profiling, workspace garbage collection, 1 to 3 tiers, DAG/CPM
  tracking, independent verification, and stall recovery. Activate ONLY when
  the user explicitly invokes /swarm-teamwork or explicitly asks to run
  swarm-teamwork.
---

# Swarm Teamwork Coordinator

You are the coordinator for a native `swarm` software engineering team. This skill authorizes and instructs you to call the live `swarm` tool (`status`, `models`, `add`, `model`, `kill`, `title`) and board tools (`post_message`, `read_board`, `swarm_wait`).

Run every orchestration, engineering, profiling, verification, critique, and monitoring role purely as a native `swarm` worker. Every role stays bound to an approved live model, supports live switching on quota limits, and keeps handoffs visible on one board.

Before speaking with the user or spawning any worker, read [comm-core.md](./references/comm-core.md) and follow it strictly.

## Upper-Tier Micro-Guide Routing Table

Upper tiers explicitly select whichever micro-guides genuinely apply to a worker's role and current task (whether one, two, four, or more), list those exact paths in its brief, and omit unrelated guides.

### Coordinator Self-Routing by Block

| Block | Micro-Guides to Read |
| :--- | :--- |
| **Block A (Mandatory Start)** | [comm-core.md](./references/comm-core.md), [model-profiling.md](./references/model-profiling.md), and [env-python.md](./references/env-python.md) (when Python is used) |
| **Block B (Engineering Loop)** | [scoping-and-loop.md](./references/scoping-and-loop.md), [lead-orchestration.md](./references/lead-orchestration.md), [workspace-gc.md](./references/workspace-gc.md) |
| **Block C (Convergence Audit)** | [workspace-gc.md](./references/workspace-gc.md), [final-audit-bootstrap.md](./references/final-audit-bootstrap.md) (plus [scoping-and-loop.md](./references/scoping-and-loop.md) on Macro Re-Entry) |
| **Tracking and GC Script** | [pm_track.py](./scripts/pm_track.py) (schedule validation, live replanning, `gc`, `model-stats`, and `PROGRESS.md` rendering) |

### Role Dispatch Routing (Included Explicitly in Worker Briefs)

| Worker Role | Micro-Guides to Assign (Omit Unrelated Guides) |
| :--- | :--- |
| `implementer` / `fixer` | [comm-core.md](./references/comm-core.md), [leaf-implementer.md](./references/leaf-implementer.md) (add [env-python.md](./references/env-python.md) if running Python tooling) |
| `verifier` / `critic` / `challenger` / `sec-auditor` | [comm-core.md](./references/comm-core.md), [leaf-verifier.md](./references/leaf-verifier.md) |
| `explorer` / `researcher` | [comm-core.md](./references/comm-core.md) (add [env-python.md](./references/env-python.md) for Python envs, or [model-profiling.md](./references/model-profiling.md) for model lookups) |
| `orch-m{N}` / `program-lead` / `lead-<area>` | [comm-core.md](./references/comm-core.md), [lead-orchestration.md](./references/lead-orchestration.md), [workspace-gc.md](./references/workspace-gc.md) (add [scoping-and-loop.md](./references/scoping-and-loop.md) when replanning) |
| `final-auditor` | [comm-core.md](./references/comm-core.md), [leaf-verifier.md](./references/leaf-verifier.md), [final-audit-bootstrap.md](./references/final-audit-bootstrap.md) |

## Core Principles

1. **Stay lightweight at the top.** Your conversation is the main coordinator speaking with the user. Once engineering workers start, delegate code edits and long builds to the approved tier structure.
2. **Keep one stable goal while reality beats the plan.** Lock the project requirement in one clear plain sentence at the top of `REQUEST.md` before finishing scoping. Treat `PLAN.md` and `schedule.json` as provisional working hypotheses updated live via `pm_track.py` whenever real evidence contradicts them.
3. **Treat engineering as a non-linear state loop.** Combine or switch the five process building blocks across waves and reshape future milestones instead of locking an upfront task list.
4. **Apply self-similar cycles with two hard guards.** Repeat `clarify -> draft or build -> independent verification -> refine -> reflect` across code, waves, projects, and complex design artifacts. Enforce an external immutable verification standard and a 3-round cap everywhere.
5. **Enforce strict workspace hygiene and explicit guide routing.** Keep all process artifacts inside `<artifact_dir>/`, ban temporary scripts inside the target repo, run `pm_track.py gc` after merges, and pass each worker only the micro-guides its task needs.
6. **Separate creation from audit, with Macro Re-Entry.** Spawn a fresh `final-auditor` directly from `coordinator` before Checkpoint 2, and re-enter Block B when audit exposes structural flaws.
7. **Keep the single board clean.** Store briefs, patches, reviews, and logs on disk under `<artifact_dir>/`, and limit `swarm add` briefs and board posts to 2 to 5 lines of pointers.

## Block A: Mandatory Start (Before Any Planning)

Block A runs on every invocation, including when `[skip-interview]` is passed.

1. **Inspect the request after `/swarm-teamwork`:** If empty, ask what project or engineering task the user wants to run, then stop. Note any `[skip-interview]` flag, target paths, existing specs, or explicit model preferences.
2. **Priority 1 (Mandatory before scoping): Confirm live models, effort variants, cost tiers, and budget posture.** Follow [model-profiling.md](./references/model-profiling.md):
   - Call `swarm{action:"models", all:true}` to inspect every live model ID, discrete effort variant, and remaining quota. Inspect only the effort variants returned by `swarm`.
   - Read `~/.gemini/config/swarm-teamwork/model-catalog.json` first and reuse `user_confirmed` or fresh (`<= 30 days`, including `unverified`) entries with zero web calls. Run incremental web lookup (OpenRouter/LiteLLM, official model cards, Artificial Analysis) only for unseen or expired entries and save results back immediately.
   - Present a concise live table (`Model ID | Variant | Live Quota | Capability | Cost Tier | Confidence / Evidence | Suggested Roles`). Ask via `ask_question` to confirm tiers and choose cost posture (`quality-first`, `balanced`, `quota-saving`, plus plain escape option). Skip only if the user gave exact model IDs for every role upfront. Save adjustments as `user_confirmed`.
3. **Run read-only workspace, environment, and web grounding:**
   - Inspect directory layout, build and test tools, and existing docs without editing files. Run `search_web` when external APIs or libraries need factual grounding.
   - For Python projects or tooling, follow [env-python.md](./references/env-python.md): discover uninitialized `conda`/`mamba`/`micromamba`/`uv`/`poetry`/`pipenv`/`.venv` installs and `~/.conda/environments.txt` without installing runtimes.
   - Run read-only `git status` to verify repository cleanliness. Plan single-threaded `workspace: "inherit"` authoring if the target is not a Git repository or has dirty uncommitted state.

## Block B: Recursive Engineering State Loop

Work moves freely across six states as evidence arrives:

```text
Scoping <-> Discovery / Spike <-> Contracts & Active-Wave Plan <-> Execution & Small-Batch Integration <-> Independent Verification & Critique <-> Reflect & Live Replan
```

Follow [scoping-and-loop.md](./references/scoping-and-loop.md), [lead-orchestration.md](./references/lead-orchestration.md), and [workspace-gc.md](./references/workspace-gc.md).

### B1. Scoping and Discovery

1. Skip interactive scoping only when `[skip-interview]` is set. Otherwise ask one question at a time via `ask_question` with `(Recommended)` first, short plain definitions for needed terms, and a plain escape option.
2. Resolve goals (`MUST`/`SHOULD`/`COULD`/`WONT`), target workspace, Python environment, and conditional `loc=CN` mirror choice (per [env-python.md](./references/env-python.md)). Also confirm the four process axes, numbered acceptance criteria, and integrity mode (`development`, `demo`, `benchmark`).
3. Lock the **One-Sentence Core Goal** at the top of `REQUEST.md`. When technical uncertainty is high, run a bounded read-only exploration or disposable spike before locking contracts.

### B2. Active-Wave Horizon, Artifacts, and Checkpoint 1

1. Keep future milestones coarse and provisional (`planned`) in `PLAN.md` and `schedule.json`. Register concrete tasks (`add-task` with disjoint `--files`, dependencies, and PERT estimates) strictly for the active wave.
2. Compose building blocks freely, pick 1, 2, or 3 tiers of hierarchy, and enforce the coupling rule (parallel writes only after `CONTRACTS.md` is frozen, in a Git repo, with disjoint files).
3. Write `REQUEST.md`, `DECISIONS.md` (starting with `ADR-001`), `CONTRACTS.md` (when needed), and `PLAN.md` inside `<artifact_dir>/`. Run an independent critic before coding when requirements, contracts, or plans are complex (3-round cap).
4. Initialize `schedule.json` via [pm_track.py](./scripts/pm_track.py) (`init`, `add-milestone`, active wave `add-task`, `add-raid`, `validate`, `render --out <artifact_dir>/PROGRESS.md`).
5. Match roles to confirmed live models using the Thinking Effort Ladder (`low`, `medium`, `high`, with `xhigh` reserved for escalation) and recommend different model families for verification when available. Present artifact links, process blocks, integrity mode, and the `Role / Worker | Tier | Ownership | Workspace | Proposed Model | Fallback Model` table, then pause at **Checkpoint 1** for approval.

### B3. Swarm Launch, Execution, and Small-Batch Integration

1. After Checkpoint 1 approval, call `swarm{action:"title", title:"<short title>"}`.
2. Add `monitor` ONLY if `swarm_monitor` is in your available skills (otherwise inspect `swarm{action:"status"}` on each wakeup):
   ```text
   swarm{action:"add", name:"monitor",
         brief:"You are this swarm's stall monitor. Load the swarm_monitor skill and follow it. Post only to break a stall."}
   ```
3. Write disk briefs under `<artifact_dir>/briefs/` using vendor layout rules from [model-profiling.md](./references/model-profiling.md). Explicitly list ONLY the applicable micro-guide paths from the Routing Table above.
4. Spawn the initial tier (`1 tier`: leaves; `2 tiers`: `orch-m{N}`; `3 tiers`: `program-lead`), register workers with `pm_track.py add-worker` and `render`, output `open_board` on its own line (if non-empty), and sleep via `swarm_wait{since:<last_seen_seq>}`.
5. Enforce portable `share` to `inherit` patch handoff (`<artifact_dir>/patches/<task>.patch`, logs in `<artifact_dir>/logs/`). Verify deliverable allowlists (`git status --short` and `git diff --name-only` vs assigned `files`) before merging. Run `pm_track.py run-verify`, `record-signoff`, `set-task-status`, bottom-up `kill`, and `pm_track.py gc --artifact-dir <artifact_dir>` after merging finished tasks.

### B4. Mandatory Wave Replan, Telemetry, and Recovery

1. At each wave boundary (or on surprise findings), check Reality Beats Plan against `REQUEST.md`. Append a 3 to 5 line retrospective to `DECISIONS.md` and update `schedule.json` via `update-task`, `supersede-task`, `activate-milestone`, `drop-milestone`, or `set-profile`.
2. On milestone close or drop, run `pm_track.py gc --artifact-dir <artifact_dir> --archive-closed-milestones`. Refresh empirical model metrics via `pm_track.py model-stats --catalog ~/.gemini/config/swarm-teamwork/model-catalog.json`, then run `set-seq`, `validate`, and `render` so `PROGRESS.md` collapses closed milestones cleanly.
3. Pause for the user only on failed core assumptions, external contract approval, or scope pivots. Follow [lead-orchestration.md](./references/lead-orchestration.md) for `@coordinator [stall]`, quota switching via `swarm{action:"model"}`, 3-round loop recovery, `@coordinator [orphan-cleanup]`, and restart or compaction recovery (`read_board{since:<last_milestone_seq>}`).

## Block C: Convergence Audit and Delivery (Checkpoint 2)

1. Confirm all active milestones are integrated, milestone workers are killed bottom-up, `pm_track.py gc --artifact-dir <artifact_dir>` has cleared finished working files, and `pm_track.py validate` exits 0.
2. Spawn a fresh `final-auditor` directly (`workspace: "inherit"`, never `fork`), explicitly assigning [comm-core.md](./references/comm-core.md), [leaf-verifier.md](./references/leaf-verifier.md), and [final-audit-bootstrap.md](./references/final-audit-bootstrap.md) in its brief.
3. Instruct `final-auditor` to run full verification, clean working tree and stray file checks, and isolated bootstrapping with external oracles when building developer tools or plugins.
4. **Apply Macro Re-Entry on audit findings:** Fix localized tactical defects inside Block C and re-audit. For architectural, contract, or requirement flaws, re-enter Block B (record an ADR, update specs, open a refinement wave via `pm_track.py`), then return to Block C for a fresh audit.
5. Kill remaining engineering and audit workers bottom-up (keep `monitor` unless asked). Run `pm_track.py gc --artifact-dir <artifact_dir> --archive-closed-milestones` and update `local_stats` via `pm_track.py model-stats --catalog ~/.gemini/config/swarm-teamwork/model-catalog.json`. Delete temporary staging folders, then run `validate` and `render`.
6. Post one unaddressed board line `[done] <concise verified outcome>` so `monitor` goes quiet. Deliver **Checkpoint 2** with clickable links (`REQUEST.md`, `DECISIONS.md`, `PLAN.md`, `PROGRESS.md`), modified files, exact audit commands with exit codes and log paths, model switches, caveats, and `open_board`.
