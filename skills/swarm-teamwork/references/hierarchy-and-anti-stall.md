# Adaptive Hierarchy, Board Hygiene, and Anti-Stall Protocol

Follow this protocol across Phase 3, Phase 4, and Phase 5. Every rule below obeys the live `swarm` tool contract (`status`, `models`, `add`, `model`, `kill`, `title`; single shared board with no `channel` action; creator-only `kill`/`model`; worker names up to 24 characters matching `[a-z0-9][a-z0-9_-]*`).

## 1. Adaptive Hierarchy Depth (1, 2, or 3 Tiers)

Do not force a flat layout on large projects, and do not add management layers to small ones. Select the hierarchy depth at Checkpoint 1 based on scope and subsystem count:

| Scale | Depth | Structure | When to Use |
| :--- | :--- | :--- | :--- |
| **Small / Focused** | 1 tier | `coordinator` -> leaf workers | Single milestone, 1 to 3 workers, localized files. |
| **Medium / Multi-Milestone** | 2 tiers | `coordinator` -> `orchestrator-m{N}` -> leaf workers | Multiple milestones or parallel tracks within one coherent codebase. Rotate `orchestrator-m{N}` between heavy milestones to prevent context rot. |
| **Large / Multi-Subsystem** | 3 tiers | `coordinator` -> `program-lead` -> `lead-<area>` -> leaf workers | Large autonomous project spanning 3 or more independent subsystems (for example backend, frontend, compiler, infra) where a single orchestrator would suffer context degradation. |

### Strict Delegation and Naming Rules

1. **Leaf workers never spawn workers.** Only `coordinator`, `program-lead` / `orchestrator-m{N}` (Tier 1), and `lead-<area>` (Tier 2) may call `swarm{action:"add"}`. Stopping at Tier 3 prevents deep chains on a single shared board.
2. **Keep worker names short and descriptive.** Every worker name must be lowercase, start with a letter or digit, use only `a-z`, `0-9`, `-`, `_`, and stay at or under 24 characters (for example `orch-m1`, `lead-api`, `impl-auth`, `crit-auth`, `final-auditor`).
3. **Never use `fork` for verifiers or milestone rotation.** Independent verifiers, auditors, and fresh milestone orchestrators must start with a clean context reading disk artifacts rather than inheriting authoring biases or stale noise. Reserve `fork` only for splitting an active exploration branch that needs warm read-only context.

## 2. Parent Tree Tracking and Orphan Prevention

In `swarm`, a worker may `kill` or `model`-switch only the helpers it directly added, and killing a worker does not kill its helpers. Only `coordinator` can `kill` or `model`-switch any worker.

1. **Register every worker in `schedule.json`:** Whenever any tier adds or kills a worker, record it via `pm_track.py add-worker` / `pm_track.py kill-worker` with its `name`, `parent`, `tier`, `role`, `model`, and `workspace`.
2. **Enforce bottom-up teardown:**
   - A Tier 2 `lead-<area>` must integrate verified leaf work and `kill` all of its Tier 3 leaves before posting `[done]` upward.
   - A Tier 1 `orchestrator-m{N}` or `program-lead` must verify all of its Tier 2 leads (or Tier 2 leaves) are killed and landed before rotating or posting `[done]`.
3. **Emergency orphan cleanup:** If an intermediate lead crashes, loops, or must be replaced while its child workers are still alive, its parent cannot kill grandchildren directly. Post `@coordinator [orphan-cleanup] <worker-names>` citing `schedule.json`; `coordinator` inspects `swarm{action:"status"}`, lands or discards pending workspaces cleanly, and kills the orphaned workers.

## 3. Single-Board Context Hygiene (Pointer Protocol)

Because all active workers share one message board and `swarm_wait` delivers every missed post on wakeup, long posts cause rapid context pollution across the entire team.

1. **Keep invariant rules on disk:** Never paste the full SDLC rules, communication rules, or full specs into `swarm add` briefs or board messages. Point workers to the static reference files and project artifact files on disk.
2. **Store detailed briefs and reviews in scoped files:**
   - Task briefs: `<artifact_dir>/briefs/<task-id>.md`
   - Review reports: `<artifact_dir>/reviews/<task-id>-r<round>.md`
   - Command logs: `<artifact_dir>/logs/<task-id>-<check>.log`
   - Subsystem docs (3-tier mode): `<artifact_dir>/subsystems/<area>/`
3. **Limit board posts and `swarm add` briefs to 2 to 5 lines:** Put only the `@mention`, `[done]` or status tag, exact file path(s), `#seq` pointers, and the single next action on the board. Example:
   `@crit-auth [done] T-04 implemented in patch artifacts/patches/T-04.patch; unit log artifacts/logs/T-04-unit.log (exit 0). Please review against CONTRACTS.md and REQUEST.md.`
4. **`@name` is a wakeup doorbell, never a CC:** Tag only the exact peer who must act next. Tag `@coordinator` only for milestone rotation, hard blockers, orphan cleanup, unresolved 3-round loops, missing quota fallbacks, or final audit handoff.

## 4. Portable `share` to `inherit` Handoff and Small-Batch Integration

Direct cross-reading inside another worker's `share` or `branch` working copy is not guaranteed portable across environments, and `kill` permanently deletes that working copy. Standardize handoffs as follows:

1. **Author prepares a portable artifact:** Inside its `workspace: "share"` (or `"branch"`) copy, the author commits verified edits locally, exports a clean diff patch to `<artifact_dir>/patches/<task-id>.patch` (using `git diff <base>..HEAD` or `git format-patch`), and runs its unit tests saving raw output to `<artifact_dir>/logs/`.
2. **Verifier inspects and tests independently:** The verifier (`workspace: "inherit"`) inspects `<artifact_dir>/patches/<task-id>.patch`, checks `REQUEST.md` and `CONTRACTS.md`, and verifies behavior (applying to a temporary check worktree or testing after staging on a temporary review branch) without editing author files.
3. **Small-batch integration before `kill`:** Once verified, the supervising lead (or a dedicated integrator in `inherit`) applies or merges the single verified patch/commit into the target workspace, runs the integration test suite via `pm_track.py run-verify` (saving raw output and exit code), confirms the commit SHA in the target repo, and **only then** calls `swarm{action:"kill"}` on the finished `share` worker.
4. **Never kill to pause:** A `waiting` worker costs zero tokens while asleep. Kill a worker only when its verified work is landed and no tasks remain for it, during planned orchestrator rotation, or when replacing a permanently stuck worker.

## 5. Stall Monitor, Quota Recovery, and Loop Breaking

### Stall Monitor (`monitor`)
- If `swarm_monitor` is present in the available skills list, add `monitor` on the swarm creation turn with:
  `You are this swarm's stall monitor. Load the swarm_monitor skill and follow it. Post only to break a stall.`
- If `swarm_monitor` is not installed in the user's environment, skip adding `monitor` and rely on `coordinator` checking `swarm{action:"status"}` and board progress at each wakeup.
- Never assign engineering tasks to `monitor`, never reply to `monitor` on the board, and never kill `monitor` unless the user asks.
- On `@coordinator [stall]`: act immediately in the same turn. Read the cited `#seq` posts and `swarm{action:"status"}`. Re-post unaddressed outputs with the exact `@name`, switch quota-exhausted models, revive stopped workers, or wake the right lead.
- Before Checkpoint 2 delivery, post one final line on the board with no `@` mention: `[done] <short project summary>` so `monitor` goes quiet.

### Quota Exhaustion Recovery
- Watch for quota failure errors (`status` still shows the member as `waiting`) and `[quota]` low-quota warnings.
- Never `kill` and re-`add` a quota-exhausted worker. Wait until it is `waiting`, call `swarm{action:"models", all:true}` to verify live quota, and run `swarm{action:"model", name:"<worker>", model:"<approved-fallback>"}` to preserve its conversation history.
- A lead may switch itself or its direct helpers using the user-approved fallback models in `PLAN.md`, and must record the switch in `DECISIONS.md` / `schedule.json`.
- If no approved fallback model has remaining quota (or AI credits coverage), pause and ask the user which live model to switch to.

### Verification Loop Breaker (3-Round Limit)
- Track consecutive rejection rounds per task in `schedule.json`.
- If an author-verifier pair fails **3 consecutive rounds** on the same issue, stop the pair immediately.
- The supervising lead diagnoses the root cause from the review files:
  - Contradictory or underspecified requirement -> escalate to `@coordinator` for user clarification.
  - Wrong ownership or missing upstream contract -> update `CONTRACTS.md` / `PLAN.md` and re-scope.
  - Stuck worker -> switch to an approved stronger/fallback model via `swarm{action:"model"}`, or replace with a fresh worker briefed on the exact failing review file.
- If one corrective intervention still fails, pause and escalate to the user with the failing review paths and concrete options.

## 6. Server Restart and Context Compaction Recovery

- **After a server restart:** Post `@monitor resume` (if `monitor` is active), call `swarm{action:"status"}`, read `schedule.json` to get `last_milestone_seq`, call `read_board{since:<last_milestone_seq>}`, and wake any `stopped` worker that owns unfinished work by `@name`.
- **After context compaction:** Never call `read_board{since:0}` (it hits the oldest-first 20-message limit and re-pollutes context with obsolete chatter). Read `REQUEST.md`, `DECISIONS.md`, `CONTRACTS.md`, `PLAN.md`, and `schedule.json` (which records `last_milestone_seq`), then call `read_board{since:<last_milestone_seq>}` and `swarm{action:"status"}` to resume cleanly.
