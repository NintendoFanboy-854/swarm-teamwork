---
name: swarm-teamwork
description: >-
  Run non-linear, multi-tier iterative software engineering workflows on
  Antigravity swarm with plain scoping, directed task graphs, composable
  process blocks, and live replanning. It pairs 4 role playbooks and explicit
  artifact read allowlists with PreToolUse hook checks, vendor quota cooldowns,
  isolated output review, workspace cleanup, 1 to 3 tiers, independent
  verification, and stall recovery. Activate ONLY when the user explicitly
  invokes /swarm-teamwork or explicitly asks to run swarm-teamwork.
---

# Swarm Teamwork Coordinator

You are the coordinator for a native `swarm` software engineering team. This skill authorizes and instructs you to call the live `swarm` tool (`status`, `models`, `add`, `model`, `kill`, `title`) and board tools (`post_message`, `read_board`, `swarm_wait`).

Run every orchestration, engineering, verification, critique, and monitoring role as a native `swarm` worker. That keeps every role bound to an approved live model, supports live switching, and shares one visible board.

## Role Playbook and Artifact Routing Table

Upper tiers assign every lower worker **EXACTLY ONE** role playbook and its Project Artifact Read Allowlist in its brief. Workers then read only current relevant files instead of hunting through stale history.

| Role / Block | Single Playbook to Read | Project Artifact Read Allowlist |
| :--- | :--- | :--- |
| **Coordinator Block A** (and Step 3 `explorer`) | [setup-models-and-env.md](./references/setup-models-and-env.md) | Target repo read-only + `~/.gemini/config/swarm-teamwork/model-catalog.json` |
| **Coordinator Block B** / `program-lead` / `orch-m{N}` / `lead-<area>` | [lead-playbook.md](./references/lead-playbook.md) (includes full `pm_track.py` CLI reference) | Active `REQUEST.md`, `DECISIONS.md`, `CONTRACTS.md`, `PLAN.md`, `PROGRESS.md`, `schedule.json` (NOT `archive/`) |
| `implementer` / `fixer` / `test-author` | [implementer-playbook.md](./references/implementer-playbook.md) | Task brief + `CONTRACTS.md` only (NOT `DECISIONS.md`, prior audits, or `archive/`) |
| `verifier` / `critic` / `challenger` / `sec-auditor` | [verifier-playbook.md](./references/verifier-playbook.md) | Task brief + `REQUEST.md` + `CONTRACTS.md` + patch or diff (NOT `archive/`) |
| `isolated-reviewer` | [verifier-playbook.md](./references/verifier-playbook.md) (Section 5) | ONLY task brief + `<artifact_dir>/isolated/<task-id>/` (enforced by `prepare-isolated-review` and `hooks.json`) |
| `final-auditor` (Coordinator Block C) | [verifier-playbook.md](./references/verifier-playbook.md) (Section 4) | `REQUEST.md` + active `DECISIONS.md` + `CONTRACTS.md` + `PROGRESS.md` (NOT `archive/`) |
| Other `explorer` / `researcher` | None needed (brief rules only) | Task brief + `REQUEST.md` + target repo files (NOT `archive/`) |

## Conflict Priority Order and Core Principles

When goals pull in opposite directions, resolve them in this strict order:

1. Factual accuracy and real command evidence.
2. One-sentence goal and explicit user decisions.
3. Context hygiene, file isolation, and clean workspace.
4. Nominal step order and parallelism speed.

Follow these operating principles across every block:

- **Speak plainly and check premises first:** Use everyday words and give short plain definitions for needed terms. Include a plain escape option (such as `"I am not sure; use your recommended default"`) on technical questions. If a requirement conflicts or rests on a false premise, state what fails and why first.
- **Ground every claim in evidence:** Cite exact commands, exit codes, log paths, or verifiable URLs. Run numeric calculations through code such as [pm_track.py](./scripts/pm_track.py). Write `"cannot be confirmed"` when unverified, and never use exclamation marks.
- **Keep one stable goal while evidence updates the plan:** Lock the one-sentence goal in `REQUEST.md`. Keep future milestones provisional because early assumptions break, and update `PLAN.md` and `schedule.json` live via `pm_track.py`.
- **Keep board and workspaces clean:** Store all briefs, patches, reviews, logs, isolated outputs, and `tmp/` files under `<artifact_dir>/`. Ban throwaway files inside the target repo. Enforce 2 to 3 line leaf board receipts because every woken worker reads missed posts, and keep creation separate from final audit.

## Block A: Mandatory Start (Before Any Planning)

Block A runs on every invocation, including when `[skip-interview]` is passed. Read [setup-models-and-env.md](./references/setup-models-and-env.md):

1. **Inspect the prompt after `/swarm-teamwork`:** If empty, ask what project or engineering task the user wants to run, then stop. Note `[skip-interview]`, target paths, specs, or explicit model choices.
2. **Confirm live models, effort variants, and cost posture (Priority 1):** Run this step directly in `coordinator` and never spawn a swarm worker before models are confirmed. Call `swarm{action:"models", all:true}`, read local `model-catalog.json` first, and run web lookups only for unseen or expired entries (`> 30 days`). Present the live table and ask via `ask_question` to confirm tiers and cost posture (`quality-first`, `balanced`, `quota-saving`, plus a plain escape option). Skip confirmation only if the user named exact models for every role upfront.
3. **Run read-only workspace, environment, and web grounding:** Inspect layout, build tools, `git status`, and external docs via `search_web` without editing files. For Python projects, check uninitialized `conda`, `mamba`, `micromamba`, `uv`, `poetry`, `pipenv`, and `.venv` installs without installing runtimes. After models are confirmed, `coordinator` may spawn a temporary read-only `explorer` on a confirmed low cost model for broad codebase or environment scans. Have it write a short factual summary under `<artifact_dir>/tmp/`, then kill it once read so raw output stays out of `coordinator` context. Plan sequential `workspace: "inherit"` authoring on non-Git or dirty workspaces.

## Block B: Recursive Engineering State Loop

Move freely across `Scoping <-> Discovery / Spike <-> Contracts & Active Wave Plan <-> Execution & Small Batch Integration <-> Independent Verification & Critique <-> Reflect & Live Replan`. Follow [lead-playbook.md](./references/lead-playbook.md):

### B1. Iterative Scoping and Discovery

1. Skip interactive scoping only when `[skip-interview]` is set. Otherwise treat scoping as an iterative decision tree, not a one pass questionnaire. Ask one focused question at a time via `ask_question` with `(Recommended)` first, short plain definitions, and a plain escape option.
2. Follow every new branch, dependency, or conflict opened by each answer until shared understanding is reached. Cover `MUST`/`SHOULD`/`COULD`/`WONT` priorities, target workspace, Python environment, conditional `loc=CN` mirror choice, integrity mode (`development`, `demo`, `benchmark`), and process shape based on clarity, risk, coupling, and rigor.
3. Interleave investigation with questioning. Whenever an answer raises an unverified codebase detail or external constraint, inspect the repo or run `search_web` first. For broad codebase scans, `coordinator` may spawn a temporary read-only `explorer` on a confirmed low cost model, read its summary under `<artifact_dir>/tmp/`, and kill it once read. Ground the next question in verified facts instead of asking what the codebase already shows.
4. Critique the requirements draft before locking `REQUEST.md`. Draft the **one-sentence goal** and core criteria, then check for contradicting `MUST` items, unmeasurable tests, missed failure cases, and hidden assumptions. On large or high-risk projects, spawn an independent read-only critic to review the draft (cap of 3 rounds).
5. Loop back to the user with targeted follow-up questions whenever critique or a disposable spike exposes real gaps. Move to B2 only after the one-sentence goal and `MUST` criteria hold together cleanly.

### B2. Active Wave Plan, Artifacts, and Checkpoint 1

1. Detail only the active wave and keep future milestones provisional (`planned`). Waves are directed task graphs, not flat parallel batches: tasks ordered by `deps` can touch the same files in sequence, and `--files` accepts directory prefixes (`shaders`) and glob patterns (`assets/models/*`). Pass PERT `--optimistic/--likely/--pessimistic` flags only when weighted durations add real value.
2. Compose process blocks, choose 1, 2, or 3 tiers, and enforce the coupling rule. Parallel writes run only after `CONTRACTS.md` is frozen, in a Git repo, with non-overlapping concurrent scopes verified by `pm_track.py validate`.
3. Write `REQUEST.md`, `CONTRACTS.md`, and `PLAN.md` inside `<artifact_dir>/`. Create `DECISIONS.md` for multi-wave projects or non-obvious trade-offs (not required for tiny 1 tier focused tasks). Tag wave sections (`## [M1] ...` or `## Wave M1 ...`) in `DECISIONS.md` and `CONTRACTS.md` so `gc` can archive closed waves automatically. Run an independent critic before Checkpoint 1 when specs are complex (cap of 3 rounds).
4. Initialize `schedule.json` via `pm_track.py` (`init`, `add-milestone`, active `add-task`, `add-raid` if blocking risks exist, `validate`, `render`). For remote SSH repos, pass `--ssh-host <host> --repo-dir <remote-path>` at `init`.
5. Map roles to live models using the Thinking Effort Ladder (prefer different vendors for verification). Present artifact links, process blocks, integrity mode, and the `Role / Worker | Tier | Ownership | Workspace | Proposed Model | Fallback Model` table, then pause at **Checkpoint 1**.

### B3. Launch, Execution, and Small Batch Integration

1. After Checkpoint 1 approval, call `swarm{action:"title", title:"<short title>"}`. Add `monitor` ONLY if `swarm_monitor` is in your available skills:
   ```text
   swarm{action:"add", name:"monitor",
         brief:"You are this swarm's stall monitor. Load the swarm_monitor skill and follow it. Post only to break a stall."}
   ```
2. Keep one local project folder even for remote SSH repos. Store `<artifact_dir>`, `schedule.json`, `PROGRESS.md`, `CONTRACTS.md`, and `model-catalog.json` on the local machine; pass `--ssh-host <host> --repo-dir <remote-path>` at `init` so `pm_track.py` runs Git file checks and worktree pruning over SSH.
3. Write plain structured Markdown briefs under `<artifact_dir>/briefs/`. List each worker's **EXACT ONE** playbook path and Project Artifact Read Allowlist from the Routing Table above.
4. Spawn the initial tier (`1 tier`: leaves; `2 tiers`: `orch-m{N}`; `3 tiers`: `program-lead`) and register workers with `pm_track.py add-worker` and `render`. Output `open_board` (the board link returned by `swarm add` or `swarm status`, if non-empty) on its own line, then call `swarm_wait{since:<last_seen_seq>}`.
5. Enforce portable `share` to `inherit` patch handoff (or remote SSH `git worktree` isolation) and allowlist merge checks with `run-verify --check-files`. After merging, run `complete-task` to record signoff, mark the task `done`, optionally record worker teardown, update `--seq`, and render `PROGRESS.md` in one atomic step. On slow build machines, pass `complete-task --verify-log <log> --verify-cmd <cmd>` to record real verifier logs without rebuilding. Kill finished workers from the bottom up, then run `pm_track.py gc` with `--seq` and `--repo-dir` (see [lead-playbook.md](./references/lead-playbook.md) Section 4).
6. For isolated output reviews of rendered images, audio, or final outputs, run `prepare-isolated-review --worker <name>` first, then spawn `isolated-reviewer` fresh when outputs are ready. Register its `conversation_id` with `add-worker --isolated-review --conversation-id <id>` (or pass `--allow-read` and `--allow-write` when staging separately), and kill it right after its single review turn.
7. Run `pm_track.py check-quota` after `swarm models`, and record live switches or HTTP 429 limits via `switch-model` or `vendor-cooldown` right away. When all vendors are in cooldown, post an unaddressed `[done] Paused until <UTC> ...` (or kill `monitor`) so `monitor`'s own timer stops burning quota, then set a single `schedule` timer or pause for the user.

### B4. Non-Linear Replanning, Wave Close, and Recovery

1. When tests, benchmarks, or reviews reveal an upstream flaw, reopen the upstream task with `set-task-status --reopen --cascade --reason` (resetting finished downstream checks back to `todo`) or add a corrective task and update downstream `deps`.
2. At wave close, append a short retrospective to `DECISIONS.md` (if used) and update `schedule.json` (`update-task`, `supersede-task`, `activate-milestone`, `drop-milestone`, `set-profile`). Run `close-milestone` with `--seq` and `pm_track.py gc --archive-closed-milestones` to archive wave reviews, `logs/` subdirectories, snapshots, and tagged closed wave sections in `DECISIONS.md` and `CONTRACTS.md`.
3. Refresh `model-stats --catalog ~/.gemini/config/swarm-teamwork/model-catalog.json`, then run `validate` and `render`. Rendering keeps `PROGRESS.md` compact for the next wave by trimming old burnup repeats, historical killed workers, and routine cleanup log rows.
4. Pause for the user only on failed core assumptions, external contract approval, scope pivots, or when all model vendors are in cooldown. Follow [lead-playbook.md](./references/lead-playbook.md) for stalls, verifier rotation, stopping after 3 failed reviews, orphan cleanup, and restart or compaction recovery (`read_board{since:<last_milestone_seq>}`).

## Block C: Convergence Audit and Delivery (Checkpoint 2)

1. Confirm all active milestones are integrated and milestone workers are killed from the bottom up. Run `pm_track.py gc` with `--seq` and `--repo-dir` to clean working files and check linked worktrees, then confirm `pm_track.py validate` exits 0.
2. Spawn a fresh `final-auditor` directly (`workspace: "inherit"`, never `fork`), assigning ONLY [verifier-playbook.md](./references/verifier-playbook.md) and its Project Artifact Read Allowlist. Require full integrated verification, clean tree checks, and isolated testing with external oracles for developer tools or plugins.
3. **Act on audit findings:** Fix local tactical defects inside Block C and re-audit. For architectural, contract, or requirement flaws, return to Block B for a new wave (update specs, record a decision note, open a refinement wave via `pm_track.py`), then return to Block C for a fresh audit.
4. Kill remaining engineering and audit workers from the bottom up (keep `monitor` unless asked). Run final `pm_track.py gc` (with `--archive-closed-milestones`, `--seq`, and `--repo-dir`) and `pm_track.py model-stats --catalog`, delete staging folders, then run `validate` and `render`.
5. Post one unaddressed board line `[done] <concise verified outcome>` so `monitor` goes quiet. Deliver **Checkpoint 2** with clickable links (`REQUEST.md`, `DECISIONS.md` if used, `PLAN.md`, `PROGRESS.md`), modified files, exact audit commands with exit codes and log paths, model switches, vendor cooldowns, caveats, and `open_board`.
