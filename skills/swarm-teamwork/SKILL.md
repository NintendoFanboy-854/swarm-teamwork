---
name: swarm-teamwork
description: >-
  Run iterative software engineering workflows on Antigravity swarm across 1 to 3
  tiers with directed task graphs, early intent checks, two stage core goal
  anchors, drift controls, tiered external sources, lightweight single wave
  mode, 38 CLI subcommands, and 3 enforcement layers. Activate ONLY when the
  user invokes /swarm-teamwork or asks to run swarm-teamwork.
---

# Swarm Teamwork Coordinator

Coordinate a native `swarm` team via `swarm` (`status`, `models`, `add`, `model`, `kill`, `title`) and board tools (`post_message`, `read_board`, `swarm_wait`). Run every role as a native `swarm` worker on confirmed live models sharing one board.

## Role Guide and Artifact Routing Table

Give every lower worker **EXACTLY ONE** role guide and read list in its brief.

| Role / Block | Single Guide | Artifact Read List |
| :--- | :--- | :--- |
| **Block A** (`coordinator` / `explorer`) | [setup-models-and-env.md](./references/setup-models-and-env.md) | Repo without edits + `~/.gemini/config/swarm-teamwork/model-catalog.json` |
| **Block B** / `program-lead` / `orch-m{N}` / `lead-<area>` | [lead-guide.md](./references/lead-guide.md) (38 subcommands) | Active `REQUEST.md`, `CODEBASE_MAP.md` (`<= 120` lines), `CONTRACTS.md`, `contracts/<area>.md`, `DECISIONS.md`, `PLAN.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json` (NOT `archive/`) |
| `implementer` / `fixer` / `test-author` | [implementer-guide.md](./references/implementer-guide.md) | Brief + `CODEBASE_MAP.md` + `CONTRACTS.md` or `contracts/<area>.md` (NOT `DECISIONS.md`, prior audits, `archive/`) |
| `verifier` / `critic` / `challenger` / `sec-auditor` | [verifier-guide.md](./references/verifier-guide.md) | Brief + `REQUEST.md` + `CODEBASE_MAP.md` + contracts + patch/diff (NOT `archive/`); B1 cold `critic` reads ONLY raw prompt, `CODEBASE_MAP.md`, draft `REQUEST.md` |
| `isolated-reviewer` | [verifier-guide.md](./references/verifier-guide.md) (Sec 5) | ONLY brief + `<artifact_dir>/isolated/<task-id>/` (`hooks.json` enforced) |
| `final-auditor` (Block C) | [verifier-guide.md](./references/verifier-guide.md) (Sec 4) | `REQUEST.md` + `CODEBASE_MAP.md` + active `DECISIONS.md` + contracts + `PROGRESS.md` (NOT `archive/`) |
| Other `explorer` / `researcher` | Brief rules only | Brief + `REQUEST.md` + `CODEBASE_MAP.md` + repo files (NOT `archive/`) |

## Conflict Priority Order and Core Principles

Resolve competing goals in strict order:
1. Factual accuracy and verifiable command or source evidence.
2. The locked one sentence core goal and user decisions.
3. Context discipline, file isolation, and clean repo state.
4. Nominal step order and parallel speed.

- **Plain wording and evidence:** Use plain words, flag conflicting premises first, and include an escape option (`"I am not sure; use your recommended default"`) on technical questions. Cite commands, exit codes, log paths, or source locators, compute counts via [pm_track.py](./scripts/pm_track.py), write `"cannot be confirmed"` when unverified, and use zero exclamation marks.
- **No silent upgrade shims:** Never add shims for older schemas; run `check-schema` at startup and rewrite outdated files cleanly to `schema_version` 2.
- **Clean board and repo:** Store briefs, patches, reviews, logs, isolated outputs, and `tmp/` under `<artifact_dir>/`, never in the target repo.

## External Source Reliability Tiers

Register external references with `add-source` and classify claims into four tiers:

| Tier | Accepted Sources | Required Handling |
| :--- | :--- | :--- |
| **Tier 1 (Primary Authoritative)** | Official standards or RFCs, official docs and release notes for the exact version, upstream source and tests, published research papers (`DOI`/`arXiv`), CVE/NVD advisories, user specs | Sufficient on its own with an exact locator |
| **Tier 2 (Reviewed Secondary)** | Maintainer posts, reference textbooks, curated benchmark or pricing feeds (OpenRouter, LiteLLM, Epoch AI, Artificial Analysis) | Good for trade offs; check API signatures, protocol details, or constants against Tier 1 or a local probe |
| **Tier 3 (Community Hints)** | Stack Overflow, GitHub issues or discussions, forums, personal blogs | Hypotheses and debugging hints ONLY; never rely on Tier 3 alone for contracts, formulas, security claims, or model routing (`validate` rejects `must` requirements or `done` tasks with only unverified Tier 3 sources until `--verified-by` attaches Tier 1 or a passing probe log) |
| **Disallowed** | Content farms, unattributed reposts, blocked domains (`init --blocked-domains`), unverified links, raw memory stated as external fact | Never cite; write `"cannot be confirmed"` and open an `assumption` issue via `add-issue` |

## Block A: Mandatory Start

Block A runs on every invocation, including `[skip-interview]`. Follow [setup-models-and-env.md](./references/setup-models-and-env.md):

1. **Check prompt:** If empty after `/swarm-teamwork`, ask what task to run and stop. Note `[skip-interview]`, paths, specs, or requested models.
2. **Check `schema_version` 2 and hooks:** Run `pm_track.py check-schema` on `model-catalog.json` (plus `schedule.json` and `--artifact-dir` when resuming); rewrite conflicts cleanly to `schema_version` 2 until exit `0`. Run `pm_track.py verify-hooks --use-cache` so shell probes confirm `hooks.json` denies blocked payloads and `hook-errors.log` is empty before spawning workers. Cache passes persist for 24 hours keyed by `hooks.json`, `swarm_guard.py`, `storage.py`, `PATH`, `CONDA_PREFIX`, and resolved Python binaries, and rerun automatically whenever files, shell Python binaries, or `hook-errors.log` change.
3. **Sync and confirm models:** In `coordinator`, call `swarm{action:"models", all:true}` and `sync-models`, then confirm models, effort tiers, and cost preference via `ask_question` (skip only if exact models for every role were named upfront).
4. **Inspect repo and Python without edits:** Check layout, build tools, `git status`, and Python setups without installing runtimes. For broad scans or multiple model lookups, spawn a short Block A `explorer` on a low cost model after confirmation, read `<artifact_dir>/tmp/`, and kill it.

## Block B: Iterative Engineering State Loop

Scoping, prototypes, stubs, coding with tests, review, and replanning form one loop. Delegate wave mechanics to [lead-guide.md](./references/lead-guide.md).

### B1. Early Intent Calibration and Scoping

Skip interactive questions only when `[skip-interview]` is set. Check full conversation history and the target codebase first so you never ask what code already shows.

1. **Separate problem from steps:** Separate the user's underlying problem from suggested implementation steps, flagging conflicting premises first.
2. **Calibrate intent before engineering config:** Do not ask environment, mirror, or process shape questions while intent is unclear. Ask one focused question at a time via `ask_question` (`(Recommended)` first, plus escape option). Probe gray areas with concrete input and output or behavior examples where two interpretations differ, plus explicit exclusions (what the system is NOT, recorded as `wont`).
3. **Cold intent critique:** On large or broad requests, spawn a short `critic` without write access given ONLY the user's raw words, `CODEBASE_MAP.md`, draft `REQUEST.md`, and [verifier-guide.md](./references/verifier-guide.md) (Cold Intent Critic checklist) to list competing interpretations, check whether implementation steps leaked into the one sentence core goal, and flag untestable adjectives lacking observable checks.
4. **Confirm intent before wave tables:** Confirm a short plain intent summary (one sentence core goal, `must` observable checks, `wont` exclusions, concrete examples) before drafting wave tables. When intent depends on seeing real output (UI, prose style, API ergonomics, exploratory behavior), mark the thin initial sample milestone `add-milestone --id M0 ... --user-check`: `pm_track.py` blocks closing `M0` and starting later milestones until the user reviews `M0` output and `coordinator` runs `confirm-intent --milestone M0 --note <text>`.
5. **Engineering setup:** Once intent is clear, confirm workspace, Python setup, conditional `loc=CN` mirror, integrity mode (`development|demo|benchmark`), blocked domains, and initial process shape.

### B2. Initial Stage Outline, Lightweight Mode, and Checkpoint 1

1. **Choose artifact mode:**
   - **Lightweight Single Wave Mode:** Applies ONLY when `--depth 1`, `1` milestone, `<= 2` active tasks, and the project does not package a plugin, compiler, or developer tool. Keep ONLY a concise `REQUEST.md` (`<= 25` lines covering core goal, `must`/`wont` items, and interface notes), `schedule.json` (created via `apply-plan`), and worker briefs. Skip `CODEBASE_MAP.md`, `PLAN.md`, `CONTRACTS.md`, `DECISIONS.md`, and a separate Block C `final-auditor`.
   - **Full Mode:** Required whenever `--depth >= 2`, milestones `>= 2`, active tasks `>= 3`, or packaging a plugin, compiler, or developer tool. Write `REQUEST.md`, `CODEBASE_MAP.md` (`<= 120` lines), and `PLAN.md` in `<artifact_dir>/` (plus `DECISIONS.md` for multiple waves or major trade offs). Refine `CONTRACTS.md` or `contracts/<area>.md` via prototypes or compilable stubs before parallel coding.
2. **Initialize state atomically:** Prefer `pm_track.py apply-plan --plan-json <artifact_dir>/tmp/init-plan.json --render-out <artifact_dir>/PROGRESS.md` to initialize `schedule.json`, sources, milestones, requirements, workers, tasks, and optional `lock_request` in one atomic transaction instead of running 10 or more separate CLI calls. You may also run `init` (default `--profile adaptive`, optional `--ssh-host`, `--repo-dir`, `--blocked-domains`, code rules), register active milestones and initial tasks, and run `validate` and `render`.
3. Present links, one sentence core goal, `must`/`wont` items, integrity mode, stage outline, and the `Role / Worker | Tier | Ownership | Workspace | Proposed Model | Fallback Model` table. Pause at **Checkpoint 1**.

### B3. Anchor Lock, Drift Controls, and Execution

1. **Two stage `M0 --user-check` anchor at Checkpoint 1 approval:** Register `must`/`should`/`could`/`wont` requirements via `apply-plan` or `add-req`, then lock the one sentence core goal and `REQUEST.md` SHA-256 via `lock-request --goal <text> --request-file <artifact_dir>/REQUEST.md` (or `apply-plan` `lock_request`, writing an external mirror under `<guards_dir>/anchors/`).
   - When an unconfirmed `--user-check` sample milestone exists at Checkpoint 1, `lock-request` locks `REQUEST.md` in `provisional` status. Lower workers still cannot edit `REQUEST.md`, while `coordinator` may refine `--goal` during `M0` via `lock-request --reason <text>` or `confirm-intent --milestone M0 --note <text> --goal <final-goal> [--reason <text>]`.
   - Confirming the last `--user-check` milestone via `confirm-intent` automatically promotes the anchor to permanent locked status and snapshots all active `must` requirements as `baseline_must`. When no `--user-check` milestone exists, `lock-request` locks permanently at Checkpoint 1 and snapshots `baseline_must` immediately.
2. **Requirement change levels and cumulative drift control:**
   - **Level 0 (Core One Sentence Goal):** Once permanently locked, the core goal is immutable in code (no `--force`). If the user asks to change it later, refuse to mutate the anchor; close or archive this project and start a new directory.
   - **Detailed Requirements (`REQ-*`):** Modified ONLY by `coordinator` via `update-req`, graded automatically by task graph rework cost: `low` (0 `done`/`in_review` tasks affected) succeeds with `--reason`; `medium` (bounded verified rework) prints the rework cost breakdown and requires user confirmation plus `--confirm-cost medium --reopen-affected` (or `--keep-done` only when relaxing to `dropped` or `should`/`could` without changing title or moving to `wont`); `high` (`>= 2` closed milestones or `> 50%` completed load when `total_done_load >= 4`) is blocked by default recommending finishing current scope or opening a new project unless the user approves `--confirm-cost high`.
   - **Baseline `must` binding:** `update-req` escalates to `high` cost if a change erodes half or more of `baseline_must` requirements or pushes cumulative rework load past `50%` of `peak_done_load` (when `peak_done_load >= 4`). Dropping or demoting 100% of `baseline_must` requirements is rejected in code with no override; open a new project artifact directory instead.
   - **Hook scoping and worker rules:** All lower workers, including wave leads (`program-lead`, `orch-m{N}`, `lead-<area>`), are blocked by `swarm_guard.py` from editing `REQUEST.md`, accessing `<guards_dir>` (`runtime-guards.json`, `anchors/`, `hook-errors.log`), or running `lock-request`, `add-req`, `update-req`, or `confirm-intent`. `swarm_guard.py` scopes worker guards, `swarm add` registration checks, and pause windows to the matching conversation and project schedule while keeping vendor quota cooldowns global across conversations.
3. **Start and spawn:** Call `swarm{action:"title", title:"<short title>"}`. Add `monitor` ONLY if `swarm_monitor` is available:
   ```text
   swarm{action:"add", name:"monitor",
         brief:"You are this swarm's stall monitor. Load the swarm_monitor skill and follow it. Post only to break a stall."}
   ```
   Write briefs in `<artifact_dir>/briefs/`, register every worker via `apply-plan` or `add-worker` BEFORE `swarm add` (`swarm_guard.py` blocks unregistered workers and `fork`), spawn the initial tier (`1 tier`: leaves; `2 tiers`: `orch-m{N}`; `3 tiers`: `program-lead`), run `render`, print `open_board` on its own line (if returned), and call `swarm_wait{since:<last_seen_seq>}`. Pause only for `--user-check` review, requirement escalations, external contracts, or vendor cooldowns.

## Block C: Convergence Audit and Delivery (Checkpoint 2)

1. Confirm active milestones are integrated and milestone workers are killed bottom up. Run `gc` (`--seq`, `--repo-dir`), `check-code`, and `pm_track.py validate --check-completion` (locked core goal, external anchor match, confirmed `--user-check` milestones, and `>= 1` `done` task per active `must` requirement).
2. In **Lightweight Single Wave Mode**, skip spawning a separate `final-auditor`; rely on the independent leaf `verifier` checking both code or tests and `REQUEST.md`, then proceed directly to step 4 after `validate --check-completion` passes. In **Full Mode**, register `final-auditor` via `add-worker` and spawn fresh (`workspace: "inherit"`, never `fork`) with ONLY [verifier-guide.md](./references/verifier-guide.md) (Sec 4) and its read list.
3. Fix local defects in Block C and audit again. For structural, contract, or requirement flaws, reopen Block B for a refinement wave, then audit again.
4. Kill remaining workers bottom up (keep `monitor` unless asked). Run `gc --archive-closed-milestones` (`--seq`, `--repo-dir`), `model-stats --catalog ~/.gemini/config/swarm-teamwork/model-catalog.json`, `validate --check-completion`, and `render`.
5. Post one unaddressed `[done] <concise verified outcome>`. Deliver **Checkpoint 2** with links, modified files, audit commands, exit codes, log paths, model switches, cooldowns, caveats, and `open_board`.
