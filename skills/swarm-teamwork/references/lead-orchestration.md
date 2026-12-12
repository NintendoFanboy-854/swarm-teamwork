# Lead Orchestration, Explicit Dispatch, and Recovery

Read this guide when acting as `coordinator`, `program-lead`, `orch-m{N}`, or `lead-<area>`. All rules obey the live `swarm` tool contract (`status`, `models`, `add`, `model`, `kill`, `title`) on one shared board.

## 1. Adaptive 1, 2, or 3 Tier Hierarchy

Choose hierarchy depth at Checkpoint 1 based on scope:

| Scale | Depth | Structure | When to Use |
| :--- | :--- | :--- | :--- |
| **Small / Focused** | 1 tier | `coordinator` -> leaf workers | Single milestone, 1 to 3 workers, localized files. |
| **Medium / Multi-Milestone** | 2 tiers | `coordinator` -> `orch-m{N}` -> leaf workers | Multiple milestones or parallel tracks. Rotate `orch-m{N}` between heavy waves. |
| **Large / Multi-Subsystem** | 3 tiers | `coordinator` -> `program-lead` -> `lead-<area>` -> leaf workers | Three or more independent subsystems where one lead would lose context accuracy. |

**Delegation and naming rules:** Leaf workers never spawn helpers. Names must be lowercase, at most 24 characters, and match `[a-z0-9][a-z0-9_-]*`. Never use `fork` for verifiers, auditors, or milestone rotation; reserve `fork` only for warm exploration splits.

## 2. Upper-Tier Explicit Micro-Guide Dispatch Rule

Never let lower workers guess which reference guides to read. Every upper tier (`coordinator`, `program-lead`, `orch-m{N}`, `lead-<area>`) MUST explicitly select whichever micro-guides apply to that worker's role and task (whether one, two, four, or more). List those exact file paths in its brief and omit unrelated guides:

| Worker Role | Typical Micro-Guides (Select Only Applicable Paths) |
| :--- | :--- |
| `implementer` / `fixer` | `comm-core.md`, `leaf-implementer.md` (add `env-python.md` if running Python tooling) |
| `verifier` / `critic` / `challenger` / `sec-auditor` | `comm-core.md`, `leaf-verifier.md` |
| `explorer` / `researcher` | `comm-core.md` (add `env-python.md` for Python envs, or `model-profiling.md` for model lookups) |
| `orch-m{N}` / `program-lead` / `lead-<area>` | `comm-core.md`, `lead-orchestration.md`, `workspace-gc.md` (add `scoping-and-loop.md` when replanning) |
| `final-auditor` | `comm-core.md`, `leaf-verifier.md`, `final-audit-bootstrap.md` |

## 3. Concurrency Limits, Context Dependencies, and Context Pollution

- **Never force parallelism on coupled or sequential work:** Run tightly coupled modules, shared state edits, and sequential discovery chains single-threaded in order. Parallelize writes only after `CONTRACTS.md` is frozen and active file ownership is disjoint.
- **Respect context dependencies when splitting tasks:** If task B relies on subtle invariants or trade-offs discovered during task A, keep B in the same worker while its context stays clean and focused. When moving work to a fresh worker or a new wave, pass a written handoff note listing exact changed interfaces, invariants, and pitfalls instead of a brief summary.
- **Prevent context pollution:** Never feed unrelated micro-guides, archived waves, or noisy board chatter into a worker. Prune finished intermediate artifacts via `pm_track.py gc`.

## 4. Worker Tree Tracking, Teardown, and Board Pointers

In `swarm`, a worker may `kill` or switch the model only for helpers it directly added. Only `coordinator` may `kill` or switch any worker.

- **Track `parent` and `tier`:** Record every spawn and teardown in `schedule.json` via `pm_track.py add-worker` and `kill-worker`.
- **Bottom-up teardown:** Land verified patches, confirm commit SHAs, run `pm_track.py run-verify` and `record-signoff`, and `kill` all direct children before posting `[done]` upward. Never kill a worker just to pause it; `waiting` workers cost zero tokens.
- **Orphan cleanup:** If a lead crashes or loops while children still run, post `@coordinator [orphan-cleanup] <worker-names>` citing `schedule.json`. The coordinator inspects `status`, lands or discards workspaces safely, kills orphans, and runs `kill-worker --force`.
- **Board pointers (2 to 5 lines):** Keep full briefs, patches, reviews, and logs on disk under `<artifact_dir>/`. Limit `swarm add` briefs and board posts to 2 to 5 lines containing the `@mention`, `[done]` or status tag, exact file paths, `#seq` references, and next action. Tag `@name` only to wake the next actor, never as a CC.

## 5. Monitor, Quota Switching, Loop Breaker, and Recovery

- **Conditional `monitor`:** Add `monitor` ONLY when `swarm_monitor` appears in available skills. Never assign tasks to `monitor`, reply to it, or kill it unless asked. On `@coordinator [stall]`, inspect cited `#seq` posts and `status` and unblock in the same turn. Before Checkpoint 2, post one unaddressed line `[done] <summary>` so `monitor` goes quiet. If `swarm_monitor` is absent, inspect `swarm{action:"status"}` on each wakeup.
- **Quota switching and effort escalation:** Never `kill` and add a new worker on quota errors or `[quota]` warnings. Wait until `waiting`, check `swarm{action:"models", all:true}`, and call `swarm{action:"model"}` to switch to an approved fallback (or escalate to a higher effort variant on hard failures). Log every switch in `DECISIONS.md` and `schedule.json`.
- **3-round loop breaker:** Stop any author and verifier pair after 3 consecutive failures in `schedule.json`. Diagnose from review files and apply one corrective step (clarify contract, switch or escalate model, or replace worker), or escalate to the user.
- **Restart and compaction recovery:** On restart, post `@monitor resume` (if active), check `status`, read `last_milestone_seq` from `schedule.json`, call `read_board{since:<last_milestone_seq>}`, and wake `stopped` workers with unfinished work. After compaction, never call `read_board{since:0}`; read disk artifacts and `schedule.json` first, then `read_board{since:<last_milestone_seq>}` and `status`.
