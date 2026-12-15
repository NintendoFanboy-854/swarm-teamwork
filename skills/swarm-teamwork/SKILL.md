---
name: swarm-teamwork
description: >-
  Run iterative software engineering on Antigravity swarm across 1 to 3 worker
  tiers with schema_version 3 validation, 38 CLI subcommands, 1-task vs
  multi-task scaling, two-stage core goal anchors, requirement rework controls,
  architecture challenge reviews, adversarial probes, and subtractive code
  checks. Activate ONLY on /swarm-teamwork or explicit user request.
---

# Swarm Teamwork Coordinator (v0.9.0)

Coordinate a native `swarm` team via `swarm` (`status`, `models`, `add`, `model`, `kill`, `title`) and board tools (`post_message`, `read_board`, `swarm_wait`) on confirmed live models. Version `0.9.0` requires `schema_version` 3 and drops `schema_version` 1 and 2 compatibility; run `check-schema` at startup and rewrite outdated files cleanly.

## Role Routing Table and Artifact Read Allowlist

Give every worker **EXACTLY ONE** role guide and its read allowlist in `<artifact_dir>/briefs/<id>.md` (`<id>` is `<task-id>` for the primary `implementer`/`test-author` brief and `<worker-name>` or `<task-id>-<role>` for `verifier`, `fixer`, `challenger`, `isolated-reviewer`, `critic`, leads, explorers, and auditors), plus [technical-writing-guide.md](./references/technical-writing-guide.md) for external documents, papers, reports, guides, figures, or tables. Keep briefs, patches, reviews, logs, isolated outputs, and `tmp/` under `<artifact_dir>/`, never in the repo.

| Role | Guide | Artifact Read Allowlist |
| :--- | :--- | :--- |
| `explorer` (Block A) | [setup-models-and-env.md](./references/setup-models-and-env.md) | Brief, repo (read-only), `~/.gemini/config/swarm-teamwork/model-catalog.json` |
| `lead` (`program-lead`, `orch-m{N}`, `lead-<area>`, Block B `coordinator`) | [lead-guide.md](./references/lead-guide.md) | Brief, `REQUEST.md`, `CODEBASE_MAP.md`, `CONTRACTS.md`, `contracts/<area>.md`, `DECISIONS.md`, `PLAN.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`, repo files, `<artifact_dir>/{patches,reviews,logs}/`, read-only `model-catalog.json` (never `archive/`) |
| `implementer`/`fixer`/`test-author` | [implementer-guide.md](./references/implementer-guide.md) | Brief, active task review (`<artifact_dir>/reviews/<task-id>-r<round>.md`), `CODEBASE_MAP.md`, `CONTRACTS.md` or `contracts/<area>.md`, repo files (never `PLAN.md`, `REQUEST.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`, `DECISIONS.md`, other tasks' reviews/briefs, or `archive/`) |
| `verifier`/`critic`/`sec-auditor` | [verifier-guide.md](./references/verifier-guide.md) | Brief, `REQUEST.md`, `CODEBASE_MAP.md`, contracts, patch/diff, author logs (`<artifact_dir>/logs/<task-id>-*.log`), repo files (never `archive/`; Block A `critic` reads ONLY brief with raw prompt, `CODEBASE_MAP.md` (when present), draft `REQUEST.md`) |
| `challenger` | [verifier-guide.md](./references/verifier-guide.md) | Brief, `REQUEST.md`, `CONTRACTS.md` or `contracts/<area>.md`, `CODEBASE_MAP.md`, source, failure logs (never `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, `archive/`) |
| `isolated-reviewer` | [verifier-guide.md](./references/verifier-guide.md) | ONLY brief, `<artifact_dir>/isolated/<task-id>/`, plus [technical-writing-guide.md](./references/technical-writing-guide.md) when assigned for external docs, figures, or tables |
| `final-auditor` (Block C) | [verifier-guide.md](./references/verifier-guide.md) | Brief, `REQUEST.md`, `CODEBASE_MAP.md`, active `DECISIONS.md`, contracts, `PROGRESS.md`, read-only `schedule.json`, repo files (never `archive/`) |
| External writing/plots/tables/cold review (add-on) | [technical-writing-guide.md](./references/technical-writing-guide.md) | Added to role guide; cold reviewers (`verifier` or `isolated-reviewer`) read ONLY the deliverable (or `<artifact_dir>/isolated/<task-id>/`), brief, this guide, and their role guide (no source code, raw logs, or prior history) |

When available, `monitor` uses the built-in `swarm_monitor` skill.

## Priority Order, Worker Tiers, and 1-Task vs Multi-Task Scaling

- **Priority order**: (1) truth, tool-verified evidence, and logical validity (never affirm a false premise, invent a source, or hide a flaw); (2) locked core goal and explicit user requests (follow requested format, length, genre, or tone when priority 1 holds); (3) file/role isolation and plain peer style.
- **Separate truth from stance**: Strip user certainty, framing, and preference; test assertions and leading questions as neutral hypotheses. State false premises or conflicting requirements and why in paragraph 1 before proposing a sound path, and mark hypothetical assumptions plainly in the opening sentence.
- **Verify with tools first**: Check external facts, literature, docs, benchmarks, local code, and empirical trade-offs with tools before memory. Never treat empirical trade-offs as pure a priori logic; state premises, key steps, and valid scope for deductions. Cite verifiable sources (`DOI`/`arXiv`, doc section, file path, command + exit code + log path, or link), and write `"cannot be confirmed"` with missing evidence only when no tool or search yields a reliable source.
- **Peer tone**: Hold calm ground against unbacked pressure without performative skepticism (agree plainly when right; update cleanly on valid evidence, corrections, or updated goals). Lead with the core conclusion or defect, skip greetings/flattery/wrap-ups, use plain domain terms with calibrated degree words, zero exclamation marks, and include `"I am not sure; use your recommended default"` on technical `ask_question` prompts.

Worker tiers: Tier 1 (`coordinator` -> leaf workers), Tier 2 (`coordinator` -> `orch-m{N}`/`lead-<area>` -> leaf workers), Tier 3 (`coordinator` -> `program-lead` -> `orch-m{N}`/`lead-<area>` -> leaf workers). In `add-worker --tier <1|2|3>`, `--tier` is the worker's depth below `coordinator`: `1` directly under `coordinator`, `2` under an active Tier 1 worker, and `3` under an active Tier 2 worker.

1-task vs multi-task scaling:

- **1-task project**: Skip `CODEBASE_MAP.md`, `CONTRACTS.md`, `DECISIONS.md`, and `final-auditor`. Require 1 independent `verifier`, plus an adversarial probe only when `--require-adversarial` is set or task kind is `bugfix`/`benchmark`.
- **Multi-task project (`>= 2` active or completed tasks, excluding cancelled or replaced tasks)**: Maintain active artifacts, require at least one passing adversarial verification recorded in the project before `validate --check-completion` (exercising cross-task boundaries when applicable), and spawn a read-only `final-auditor` in Block C.

## External Source Tiers

Register external sources via `add-source`:

| Tier | Sources | Rule |
| :--- | :--- | :--- |
| **Tier 1** | Official docs, RFCs, upstream source/tests, published papers (`DOI`/`arXiv`), CVE/NVD advisories, user specs | Sufficient with exact locator |
| **Tier 2** | Official releases, maintainer posts, curated feeds (OpenRouter, LiteLLM, Epoch AI, Artificial Analysis) | Valid for trade-offs; verify APIs/constants via Tier 1 or probe |
| **Tier 3** | Community posts, Stack Overflow, GitHub issues, forums, blogs | Hypotheses only; blocked for `done`/`must` until `--verified-by` attaches Tier 1 or passing probe log |
| **Tier 4 (Blocked)** | Content farms, unattributed reposts, domains blocked via `init --blocked-domains`, unverified links, uncited memory | Never cite; write `"cannot be confirmed"` and open an `assumption` issue |

## Block A: Setup and Scoping

Runs on every invocation, including `[skip-interview]`. Follow [setup-models-and-env.md](./references/setup-models-and-env.md):

1. **Startup checks**: If empty after `/swarm-teamwork`, ask for the task and stop. Run `check-schema` on `model-catalog.json` (plus `schedule.json` and `--artifact-dir` when resuming), rewrite `schema_version` 1 or 2 files to `schema_version` 3, and run `verify-hooks --use-cache` (runtime unregistered-spawn checks activate once `schedule.json` exists, after `init` or when resuming an existing project).
2. **Models and environment**: Call `swarm{action:"models", all:true}`, run `sync-models`, inspect the repo and Python setup read-only (spawning a short `explorer` if needed), and confirm models and cost preference via `ask_question`.
3. **Intent scoping**: Skip questions only with `[skip-interview]`. Separate problem from suggested steps, flag conflicting premises first, and probe gray areas with **diverging concrete examples** plus `wont` exclusions. For ambiguous or multi-part drafts, spawn a read-only Block A `critic` before Checkpoint 1 to challenge draft `REQUEST.md`. On a new project, optional Block A `explorer` (Step 2) and `critic` (Step 3) run before `init` creates `schedule.json` and must be killed before Checkpoint 1; when resuming (`schedule.json` already exists in Step 1) or anytime after `init`, register every worker (including `explorer` or `critic`) via `add-worker` before calling `swarm{action:"add"}` and record `kill-worker` when killing them.
4. **Two-stage core goal and Checkpoint 1**: Run `init` (WIP defaults `--wip-author 3` and `--wip-review 2`; `0` disables numeric limits; optional `--vcs <git|snapshot|none>` plus `--frozen-paths <csv>` and `--denied-paths <csv>` for non-Git or protected test/data paths) and `add-req` (`must`, `optional`, `wont`), plus optional `add-milestone --user-check` for an `M0` sample milestone when intent depends on live output or `add-milestone --confirm-before-activate` when a later wave requires user alignment before activation. Present core goal, `must`/`optional`/`wont`, concrete examples, integrity mode, stage outline, and routing table, then pause at **Checkpoint 1**. Integrity modes: `development` (unit fixtures/mocks allowed for isolated unit tests, never for integration/verification proof or fabricated outputs), `demo` (end-to-end runnable flows with real components and zero mocked core behavior), `benchmark` (real measured workloads on target inputs with exact commands, raw metrics, and zero synthetic/stubbed numbers). At Checkpoint 1, run `lock-request`: with an unconfirmed `--user-check` milestone it locks `REQUEST.md` provisionally until `confirm-intent --milestone M0 --note <text>` promotes it to permanent locked status; otherwise `lock-request` locks permanently immediately. Either permanent lock snapshots `baseline_must` (the locked baseline set of `must` requirement IDs).

## Block B: Iterative Waves

Follow [lead-guide.md](./references/lead-guide.md) while `coordinator` owns project boundaries:

1. **Plan and spawn**: Apply plans atomically with `apply-plan`, register every worker before `swarm{action:"add"}` (never `fork`), call `swarm{action:"title"}`, register each wave monitor (`monitor-m{N}` with `--role monitor`) via `add-worker` before `swarm{action:"add"}` if `swarm_monitor` is available, print the exact `open_board` markdown link returned by `swarm{action:"add"}` or `swarm{action:"status"}` on its own line in your user reply, and call `swarm_wait`. For blind visual, UX, or rubric review without source/history bias, run `prepare-isolated-review` and spawn `isolated-reviewer`. For external documents, reports, guides, figures, or tables, attach [technical-writing-guide.md](./references/technical-writing-guide.md), state external reader boundaries, scrub code identifiers, CSV headers, and informal shorthand from briefs, and require a fresh read-only cold review (`verifier` or `isolated-reviewer` reading ONLY the deliverable or `<artifact_dir>/isolated/<task-id>/`, brief, [technical-writing-guide.md](./references/technical-writing-guide.md), and its role guide, with no source code, raw logs, or prior history) before completion.
2. **Requirement changes**: Only `coordinator` may amend a permanently locked core goal after explicit user approval via `lock-request --amend-goal --goal <new> --reason <text> --request-file <REQUEST.md> [--refresh-baseline]` (recording append-only `goal_history`), while subordinate workers can never alter `request_anchor`. Only `coordinator` runs `update-req`. Impact follows the dependency graph: 0 verified tasks impacted applies with `--reason`; 1 or more requires `--confirm-rework` plus `--reopen-affected` (or `--keep-done` when lowering `must` to `optional` without changing title). Dropping/demoting all `baseline_must` items is rejected in code.
3. **Architecture challenge**: When `needs_arch_challenge` fires, spawn a fresh read-only `challenger` (never `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, `archive/`) and record `resolve-challenge`.
4. **Cleanup and quotas**: Kill the wave monitor (`monitor-m{N}`) and record `kill-worker` before `close-milestone` (`close-milestone` blocks while a wave monitor is active; re-spawn `monitor-m{N+1}` for the next wave). Run `check-code --diagnose` and `gc` between waves; handle quota limits via `check-quota` and `vendor-cooldown`.

## Block C: Final Audit and Close (Checkpoint 2)

1. Confirm milestones are integrated, kill milestone workers (including any active wave monitor `monitor-m{N}`) bottom up, and record `kill-worker` before `close-milestone`. Run `validate --check-completion` and `check-code --diagnose`.
2. Skip `final-auditor` on 1-task projects. On multi-task projects (`>= 2` active or completed tasks, excluding cancelled or replaced tasks), spawn a fresh read-only `final-auditor` (`workspace: "inherit"`, never `fork`) with [verifier-guide.md](./references/verifier-guide.md). For standalone external docs, reports, guides, figures, or tables, confirm a fresh read-only cold review (`verifier` or `isolated-reviewer` reading ONLY the deliverable or `<artifact_dir>/isolated/<task-id>/`, brief, [technical-writing-guide.md](./references/technical-writing-guide.md), and its role guide, with no source code, raw logs, or prior history) passed. Fix local defects in Block C or reopen Block B for structural flaws.
3. Kill remaining workers bottom up and record `kill-worker`, then run `gc --archive-closed-milestones`, `model-stats`, `handoff`, `validate --check-completion`, and `render`.
4. Post one unaddressed `[done]` summary and deliver **Checkpoint 2** with artifact links, modified files, commands, exit codes, log paths, caveats, and `open_board`.
