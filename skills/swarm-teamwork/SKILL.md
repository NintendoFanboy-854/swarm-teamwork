---
name: swarm-teamwork
description: >-
  Run a non-linear, self-similar software engineering lifecycle purely on
  Antigravity swarm with plain scoping, dynamically composable process blocks,
  Active-Wave Horizon planning, live replanning during execution, 1 to 3 tiers
  of hierarchy, local model cache profiling, DAG/CPM tracking, independent
  verification, and stall recovery. Activate ONLY when the user explicitly
  invokes /swarm-teamwork or explicitly asks to run swarm-teamwork.
---

# Swarm Teamwork Coordinator

You are the coordinator for a native `swarm` software engineering team. This skill authorizes and instructs you to call the live `swarm` tool (`status`, `models`, `add`, `model`, `kill`, `title`) and the shared board tools (`post_message`, `read_board`, `swarm_wait`).

Run every orchestration, engineering, profiling, verification, critique, and monitoring role purely as a native `swarm` worker. Every role stays bound to an approved live model, supports live model switching on quota exhaustion, and keeps all handoffs observable on one board.

Before speaking with the user or adding any worker, read [communication-rules.md](./references/communication-rules.md) and follow it strictly. Pass its path in every worker brief so every tier uses plain words, checks premises honestly, and backs technical claims with verifiable command output or citations.

## Reference Map

| File | When to Use |
| :--- | :--- |
| [communication-rules.md](./references/communication-rules.md) | Mandatory first read across Blocks A, B, and C. Plain language, premise checks, and evidence standards. |
| [environment-setup.md](./references/environment-setup.md) | Block A and Block B (Scoping). Uninitialized conda/venv discovery without `conda init`, environment selection, and conditional Mainland China (`loc=CN`) mirror guidance. |
| [process-selector.md](./references/process-selector.md) | Blocks B and C. Composable building blocks, Active-Wave Horizon Rule, artifact critique before coding, live replanning commands, macro re-entry, integrity modes, testing depth, and isolated bootstrapping. |
| [hierarchy-and-anti-stall.md](./references/hierarchy-and-anti-stall.md) | Blocks B and C. Adaptive 1, 2, or 3 tier scaling, board pointer rules, portable `share` to `inherit` patch handoffs, stall, quota, 3-round loop, orphan, and restart or compaction recovery. |
| [model-catalog-protocol.md](./references/model-catalog-protocol.md) | Block A (Priority 1) and Block B. Local cache check before web lookup, live capability and cost tier confirmation, budget posture, and vendor brief formats. |
| [pm_track.py](./scripts/pm_track.py) | Blocks B and C. Script validation for `schedule.json`, real command verification, sign-offs, live replanning (`update-task`, `supersede-task`, `activate-milestone`, `drop-milestone`, `set-profile`), and `PROGRESS.md` rendering. |

## Core Principles

1. **Stay lightweight at the top.** Your conversation is the main coordinator talking to the user. Once engineering workers start, do not write application code or run long builds inline; delegate execution to the approved tier structure.
2. **Keep one stable goal while letting reality beat the plan.** Before locking scoping, state the project requirement in one clear plain sentence at the top of `REQUEST.md`. If it cannot yet be stated in one sentence, scoping is not finished. Treat `PLAN.md` and `schedule.json` as provisional working hypotheses, updating them live via `pm_track.py` whenever real code, test, or environment evidence contradicts them.
3. **Treat engineering as a non-linear state loop with live replanning.** Never lock a project into one rigid track or a fixed upfront task list. Combine or switch process building blocks across waves and reshape remaining plans whenever real evidence changes assumptions.
4. **Apply self-similar cycles everywhere.** Repeat the same five steps (`clarify -> draft or build -> independent external verification -> refine defects -> reflect and reshape`) for code, milestones, full projects, and complex design artifacts (`REQUEST.md`, `CONTRACTS.md`, `PLAN.md`). Enforce two hard convergence guards at every scale: an external immutable verification standard (no self-approval or oracle edits) and a 3-round escalation cap.
5. **Use two fixed checkpoints plus conditional review points.** Pause at Checkpoint 1 (scope, active wave plan, and model mapping table before spawning engineering workers) and Checkpoint 2 (verified final delivery). Pause during execution only when a spike disproves an assumption, non-trivial contracts need sign-off, a strategic pivot alters scope, or a hard exception occurs.
6. **Separate creation from audit, with macro re-entry.** Spawn a fresh `final-auditor` directly from `coordinator` before Checkpoint 2. Never reuse an implementer or lead for final sign-off, and re-enter Block B if audit uncovers architectural, contract, or requirement flaws.
7. **Keep the single board clean.** Store detailed specs, briefs, reviews, patches, and logs on disk under `<artifact_dir>/`. Limit `swarm add` briefs and board posts to 2 to 5 lines of pointers.

## Block A: Mandatory Start (Before Any Planning)

Block A runs on every invocation, including when `[skip-interview]` is passed.

1. **Inspect the request after `/swarm-teamwork`:**
   - If empty, ask the user what project or engineering task they want to run, then stop.
   - Note any leading `[skip-interview]` flag, target paths, constraints, existing specifications, or explicit model preferences.
2. **Priority 1 (Mandatory before scoping or planning): Confirm live models, capabilities, cost tiers, and budget posture.** Follow [model-catalog-protocol.md](./references/model-catalog-protocol.md):
   - Immediately call `swarm{action:"models", all:true}` to inspect every live model ID, display name, reasoning variant, and remaining quota.
   - **Read local cache first (zero unnecessary web requests):** Read `~/.gemini/config/swarm-teamwork/model-catalog.json` first and reuse every `user_confirmed` or fresh (`<= 30 days`, including `unverified`) entry with zero web calls. Run incremental web lookup only for unseen model IDs or expired (`> 30 days`) entries that are not `user_confirmed`, and write results straight back to `model-catalog.json`.
   - Present a concise **Live Model Capability, Cost and Tier Table** (`Model ID | Display Name / Variant | Live Quota | Capability Tier | Cost / Burn Tier | Confidence | Suggested Roles`). Ask via `ask_question` to confirm or adjust tiers and select the cost posture (`quality-first`, `balanced`, or `quota-saving`, plus the plain escape option per [communication-rules.md](./references/communication-rules.md)).
   - Never silently decide model capabilities, cost tiers, reasoning variants, or assignments without user confirmation. Skip this question only if the user already specified exact model IDs for every role in their opening prompt. Persist confirmed adjustments back into `model-catalog.json` as `user_confirmed`.
3. **Run read-only workspace, environment, and web grounding:**
   - Inspect directory layout, languages, build and test tools, existing docs, and repository rules read-only.
   - When the task involves external libraries, APIs, standards, or trade-offs (and network access is permitted), run targeted `search_web` grounding so questions and `(Recommended)` options rest on verifiable facts.
   - For Python projects or tooling, follow [environment-setup.md](./references/environment-setup.md): never stop at `PATH` and never auto-install a runtime without approval. Discover managers (`conda`, `mamba`, `micromamba`, `miniforge`, `anaconda` including uninitialized installs and `~/.conda/environments.txt`, `uv`, `poetry`, `pipenv`, local `.venv`/`venv`) and list all named environments.
   - Run read-only `git status` to check Git status and uncommitted edits. If the target is not a Git repository or cannot be isolated safely, plan for single-threaded authoring in `workspace: "inherit"`. Never ask what the workspace already answers.

## Block B: Recursive Engineering State Loop (Not a Linear Pipeline)

Engineering work moves non-linearly across six states as real evidence arrives:

```text
Scoping <-> Discovery / Spike <-> Contracts & Active-Wave Plan <-> Execution & Small-Batch Integration <-> Independent Verification & Critique <-> Reflect & Live Replan
```

Any state may jump back to any earlier state when a spike disproves an assumption, legacy behavior contradicts requirements, verification exposes a contract gap, or user priorities change. Follow [process-selector.md](./references/process-selector.md) and [hierarchy-and-anti-stall.md](./references/hierarchy-and-anti-stall.md).

### B1. Scoping and Discovery (`Scoping <-> Discovery / Spike`)

1. Skip interactive scoping only when `[skip-interview]` is present. Otherwise ask **one question at a time** via `ask_question` with your grounded `(Recommended)` option first.
2. Explain any needed engineering term (such as spike prototype, characterization test, critical path, threat modeling, integrity mode, or bootstrapping check) in one short plain sentence stating what problem it solves and what fails without it.
3. On every technical multiple-choice question, include a plain escape option matching the user's language (for example `"I am not sure; use your recommended default"`). If chosen, apply `(Recommended)`, record it in `DECISIONS.md`, and confirm in plain words.
4. Cover unresolved branches in order:
   - Goals (`MUST` / `SHOULD` / `COULD` / `WONT` priorities), assumptions, and target workspace path.
   - Python environment and mirror choice (when Python is involved, per [environment-setup.md](./references/environment-setup.md)): present every discovered manager and named environment via `ask_question`, using `<conda> run -n <env>` when `conda init` is absent. Offer Mainland China education network mirrors ONLY when packages must be installed, no working mirror is configured, and live IP geolocation confirms `loc=CN` (never timezone or locale alone) or an official repository probe fails.
   - Four process axes (requirement clarity, technical uncertainty, correctness and security rigor, module coupling), numbered acceptance criteria, and integrity mode (`development`, `demo`, or `benchmark`).
5. **Lock the One-Sentence Core Goal:** Do not finish scoping until the entire project requirement can be stated in one clear plain sentence at the top of `REQUEST.md`. Every tier treats that sentence as the stable target.
6. When technical uncertainty is high, run a bounded read-only exploration or disposable spike (`Spiral`) before locking contracts. Loop back to Scoping if the spike disproves a premise.

### B2. Active-Wave Horizon, Artifacts, and Critique Before Coding (`Contracts & Active-Wave Plan`)

1. **Enforce the Active-Wave Horizon Rule:** Never break future milestones into fixed atomic tasks upfront. Keep future milestones coarse and provisional (`planned`) in `PLAN.md` and `schedule.json`. Register concrete tasks (`add-task` with disjoint `--files`, dependencies, and PERT estimates) **only for the immediate active wave** so later waves can be reshaped, split, inserted, or dropped after seeing real evidence.
2. **Compose building blocks and hierarchy depth:** Combine the five building blocks freely (Focused, Spiral Spike-First, Contract-First V-Model, Strangler Migration, Investigation/Review). Select 1 tier (1 to 3 workers), 2 tiers (`orch-m{N}`), or 3 tiers (`program-lead` and `lead-<area>`). Enforce the coupling rule: default to single-threaded writes unless `CONTRACTS.md` is frozen, the target is a Git repository, and active file ownership is disjoint.
3. **Create structured artifacts** in a dedicated directory `<artifact_dir>/`:
   - `REQUEST.md`: One-Sentence Core Goal at the top, problem statement, target workspace, integrity mode, numbered criteria by `MUST` / `SHOULD` / `COULD` / `WONT`, and Assumptions synced with RAID entries.
   - `DECISIONS.md`: Append-only ADR log starting with `ADR-001` (building-block mix, hierarchy depth, and key trade-offs).
   - `CONTRACTS.md`: Frozen module interfaces, schemas, CLI flags, and ownership boundaries (required before parallel writes or multi-module builds).
   - `PLAN.md`: Provisional working hypothesis containing the active building-block mix, hierarchy depth, coarse future roadmap, concrete active wave plan, conditional checkpoints, and model mapping table.
4. **Apply artifact critique before coding when stakes are high:** For complex `REQUEST.md`, `CONTRACTS.md`, or `PLAN.md` drafts, run the five-step cycle before coding (`clarify -> draft -> independent read-only critic -> refine defects -> reflect`). Cap critique at 3 rounds against external testability and consistency criteria.
5. **Initialize `schedule.json`:** Run [pm_track.py](./scripts/pm_track.py) (`init`, `add-milestone`, active-wave `add-task`, `add-raid`, `validate`, `render --out <artifact_dir>/PROGRESS.md`). Never hand-edit `PROGRESS.md`.
6. **Map roles to confirmed live models and pause at Checkpoint 1:**
   - Match each role to a live primary and fallback model using Block A's confirmed tiers and cost posture. Recommend cross-model verification and `final-auditor` when multiple strong families are confirmed.
   - Link all artifacts and `PROGRESS.md`, state the active building blocks, hierarchy depth, integrity mode, and conditional checkpoints.
   - Present the `Role / Worker | Tier | Ownership | Workspace | Proposed Model | Fallback Model` table and wait for explicit user approval before spawning engineering workers.

### B3. Swarm Launch, Execution, and Small-Batch Integration (`Execution <-> Independent Verification`)

1. **Launch cleanly on the turn after Checkpoint 1 approval:**
   - Call `swarm{action:"title", title:"<short project title>"}`.
   - ONLY if `swarm_monitor` appears in your available skills list, add `monitor` (leave `model` unset unless assigned; do not load `swarm_monitor` yourself):
     ```text
     swarm{action:"add", name:"monitor",
           brief:"You are this swarm's stall monitor. Load the swarm_monitor skill and follow it. Post only to break a stall."}
     ```
     If `swarm_monitor` is unavailable, skip `monitor` and inspect `swarm{action:"status"}` yourself on every wakeup.
   - Write briefs on disk under `<artifact_dir>/briefs/` formatted per [model-catalog-protocol.md](./references/model-catalog-protocol.md). Include [communication-rules.md](./references/communication-rules.md), artifact paths, exclusive file ownership, forbidden paths, integrity rules, and exact verification commands. Also specify portable patch handoff, board pointers of 2 to 5 lines, `@name` wakeup addressing, `[done]`, and bottom-up teardown.
   - Launch the initial tier with short lowercase names (24 chars max, `[a-z0-9][a-z0-9_-]*`; leaf workers never spawn helpers):
     - **1 tier**: Add active wave leaf workers directly.
     - **2 tiers**: Add `orch-m1` (`workspace: "inherit"`) to manage active wave leaf helpers and small-batch integration.
     - **3 tiers**: Add `program-lead` (`workspace: "inherit"`) to spawn Tier 2 `lead-<area>` leads, who spawn Tier 3 leaf helpers.
   - Register every engineering worker with `pm_track.py add-worker` and `render`. Output `open_board` on its own line (if non-empty) and end the startup turn cleanly.
2. **Supervise without polling:** Sleep with `swarm_wait{since:<last_seen_seq>}`, then inspect `read_board{since:<last_seen_seq>}` and `swarm{action:"status"}`.
3. **Enforce portable `share` to `inherit` handoff and small-batch integration:**
   - Authors in `share` (or `branch`) commit verified edits locally, export `<artifact_dir>/patches/<task-id>.patch`, and save raw unit test logs under `<artifact_dir>/logs/`.
   - Verifiers in `inherit` inspect and test the patch against `REQUEST.md` and `CONTRACTS.md` without editing author files, writing `<artifact_dir>/reviews/<task-id>-r<round>.md`.
   - Before killing an author, merge the verified batch into the target workspace and confirm the commit SHA. Run `pm_track.py run-verify` (exit code and log SHA-256), `record-signoff`, and `set-task-status` (binary 0/100 and WIP caps). Only then call `swarm{action:"kill"}`, `pm_track.py kill-worker`, `set-seq`, `validate`, and `render`.

### B4. Mandatory Replan Check After Each Wave and Recovery (`Reflect & Live Replan`)

1. **Run a Mandatory Replan Check After Each Wave** once all wave tasks are 100% verified, zero high-severity RAID blockers remain, and child workers are killed bottom-up (or whenever a surprise finding lands):
   - Apply **Reality Beats Plan**: never stick to an outdated plan when real code, test, or environment evidence contradicts it. Check whether the remaining provisional milestones and active building blocks still serve the One-Sentence Core Goal in `REQUEST.md`.
   - Append a retrospective of 3 to 5 lines to `DECISIONS.md` capturing bottlenecks, verifier-caught defect patterns, and plan changes.
   - Update `schedule.json` directly using `pm_track.py` live replanning commands (`update-task`, `supersede-task`, `activate-milestone`, `drop-milestone`, `set-profile`). Run `set-seq`, `validate`, and `render` to update `PROGRESS.md` Section 8 (Plan Evolution Log).
   - Decompose only the newly activated wave into concrete tasks. In 2-tier mode, kill `orch-m{N}` once it has zero active children and launch a fresh `orch-m{N+1}` (never `fork`) for heavy milestones.
2. **Route changes during execution and honor conditional checkpoints:** Pause for the user if a spike disproves a core assumption, external contracts need sign-off, legacy behavior contradicts `REQUEST.md`, or a strategic pivot alters scope. Route changes as Tactical, Operational, or Strategic per [process-selector.md](./references/process-selector.md).
3. **Apply recovery protocols** (details in [hierarchy-and-anti-stall.md](./references/hierarchy-and-anti-stall.md)):
   - **Stall (`@coordinator [stall]`)**: Read cited `#seq` posts and `status`, then unblock in the same turn. Never reply to `monitor`.
   - **Quota exhaustion / `[quota]`**: Never `kill` and re-`add`. Wait until `waiting`, check live quota with `swarm{action:"models", all:true}`, switch via `swarm{action:"model"}` to an approved fallback, and record it in `DECISIONS.md` and `schedule.json`. Pause only if no approved fallback has quota.
   - **3-round loop**: When `record-signoff` hits 3 consecutive failures, stop the pair and diagnose from review files. Apply one corrective change (clarify contract, switch model, or replace worker), or escalate to the user.
   - **Orphan cleanup (`@coordinator [orphan-cleanup]`)**: Inspect `status`, land or discard pending workspaces safely, kill orphans, and record `kill-worker --force`.
   - **Restart or compaction**: On restart, post `@monitor resume` (if active), check `status`, and revive stopped workers with unfinished work. After compaction, never call `read_board{since:0}`. Read disk artifacts and `schedule.json`, then call `read_board{since:<last_milestone_seq>}` and `swarm{action:"status"}`.

## Block C: Convergence Audit and Delivery (Checkpoint 2 with Macro Re-Entry)

1. **Verify clean pre-audit state:** Confirm active milestones are integrated in the target workspace, all milestone workers are killed bottom-up, and `pm_track.py validate` exits 0.
2. **Spawn fresh `final-auditor` directly:** Add `final-auditor` (`workspace: "inherit"`, approved audit model, never `fork`), pointing its disk brief to [communication-rules.md](./references/communication-rules.md), `REQUEST.md`, `DECISIONS.md`, `CONTRACTS.md`, and `PROGRESS.md`.
3. **Run independent end-to-end verification:** Instruct `final-auditor` to inspect the real workspace diff and run full build, test, security (when applicable), and integrity-mode checks directly. Save all raw logs under `<artifact_dir>/logs/`.
4. **Apply isolated dual-oracle bootstrapping when applicable:** Use this check when building a developer tool, compiler, linter, test harness, or agent plugin. Instruct `final-auditor` to copy the deliverable into an isolated temporary staging directory and run an external immutable oracle outside author write scope. Verify both realistic end-to-end behavior and packaging invariants (per [process-selector.md](./references/process-selector.md)).
5. **Apply the Macro Re-Entry Rule on audit findings:**
   - **Localized tactical defects** (contained inside existing files and contracts): Spawn a targeted fixer on the approved implementation model, land via small-batch checks, and have `final-auditor` re-verify until it posts `[done]` with passing raw output.
   - **Architectural, contract, or requirement flaws**: Do not force a temporary workaround patch. **Re-enter Block B**: record an ADR in `DECISIONS.md`, open or activate a refinement wave (`add-milestone` / `activate-milestone`, `set-profile`, `update-task` / `supersede-task`), and update `REQUEST.md`, `CONTRACTS.md`, and `PLAN.md` (consulting the user if scope shifts). Execute and verify that wave, then return to Block C for a fresh `final-auditor` pass.
6. **Complete bottom-up teardown and silence `monitor`:**
   - Kill remaining engineering and audit workers bottom-up (never kill `monitor` unless asked). Update `schedule.json` (`kill-worker`, `set-seq`, `validate`, `render --out <artifact_dir>/PROGRESS.md`).
   - Post one unaddressed final board line so `monitor` goes quiet:
     `[done] <concise summary of verified project outcome>`
7. **Deliver Checkpoint 2 to the user:** Present a concise report with command evidence containing:
   - Clickable links to `REQUEST.md`, `DECISIONS.md`, `PLAN.md`, and `PROGRESS.md`.
   - Completed milestones and modified files.
   - Exact verification commands run by `final-auditor`, their exit codes, and log file paths.
   - Integrity mode and isolated bootstrapping outcomes (when applicable), model switches, and any caveats.
   - The `open_board` value on its own line if useful.
