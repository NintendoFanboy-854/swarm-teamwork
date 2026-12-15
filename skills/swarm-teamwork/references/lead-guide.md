# Wave Lead Guide (v0.8.4)

Read as `program-lead`, `orch-m{N}`, `lead-<area>`, or Block B `coordinator`. Manage native `swarm` workers (`status`, `models`, `add`, `model`, `kill`; plus `title` in `coordinator` only) using `schema_version` 3 state (`v0.8.4` drops `schema_version` 1 and 2 compatibility).

## 1. Wave Orchestration, Subordinate Routing, and Scope Isolation

**Lead read/write allowlist**: Read your brief, `REQUEST.md`, `CODEBASE_MAP.md`, `CONTRACTS.md`, `contracts/<area>.md`, `DECISIONS.md`, `PLAN.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`, repo files, `<artifact_dir>/{patches,reviews,logs}/`, and read-only `~/.gemini/config/swarm-teamwork/model-catalog.json` (never `archive/`). Edit `PLAN.md`, `CONTRACTS.md`, `contracts/<area>.md`, `CODEBASE_MAP.md`, `DECISIONS.md`, `<artifact_dir>/briefs/`, and `<artifact_dir>/tmp/` directly, merge verified patches into the repo, and update `schedule.json` (plus rendered `PROGRESS.md` and `HANDOFF.md`) via `pm_track.py`; wave leads cannot edit `REQUEST.md` or run `lock-request`, `add-req`, `update-req`, or `confirm-intent` (escalate requirement changes to `@coordinator`).

Keep the locked core goal in `REQUEST.md` fixed. Follow priority order: (1) truth, tool-verified evidence, and logical validity before (2) locked core goal and explicit user requests, and (3) file/role isolation and plain peer style. Separate truth from user or sunk-cost framing, verify empirical trade-offs and code claims with tools before memory (never treat empirical trade-offs as pure a priori logic), and hold calm ground on real flaws without performative skepticism while updating cleanly on valid new evidence. Cite concrete sources (docs, file paths, commands, exit codes, log paths), match degree words to observed evidence, write `"cannot be confirmed"` with missing evidence when unverified, and use plain peer wording with zero exclamation marks.

| Role | Guide | Read Allowlist |
| :--- | :--- | :--- |
| `lead` (`orch-m{N}`, `lead-<area>`, Tier 3 subordinate) | [lead-guide.md](./lead-guide.md) | Brief, `REQUEST.md`, `CODEBASE_MAP.md`, `CONTRACTS.md`, `contracts/<area>.md`, `DECISIONS.md`, `PLAN.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`, repo files, `<artifact_dir>/{patches,reviews,logs}/`, read-only `model-catalog.json` (never `archive/`) |
| `implementer`/`fixer`/`test-author` | [implementer-guide.md](./implementer-guide.md) | Brief, active task review (`<artifact_dir>/reviews/<task-id>-r<round>.md`), `CODEBASE_MAP.md`, contracts, repo (never `DECISIONS.md`, other/prior-wave reviews, `archive/`) |
| `verifier`/`sec-auditor` | [verifier-guide.md](./verifier-guide.md) | Brief, `REQUEST.md`, `CODEBASE_MAP.md`, contracts, patch/diff, `<artifact_dir>/logs/<task-id>-*.log`, repo (never `archive/`) |
| `challenger` | [verifier-guide.md](./verifier-guide.md) | Brief, `REQUEST.md`, `CONTRACTS.md`/`contracts/<area>.md`, `CODEBASE_MAP.md`, source, failure logs (never `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, `archive/`) |
| `isolated-reviewer` | [verifier-guide.md](./verifier-guide.md) | ONLY brief, `<artifact_dir>/isolated/<task-id>/`, plus [technical-writing-guide.md](./technical-writing-guide.md) when assigned for external docs, figures, or tables |
| External writing/plots/tables/cold review (add-on) | [technical-writing-guide.md](./technical-writing-guide.md) | Added to role guide; cold reviewers (`verifier` or `isolated-reviewer`) read ONLY the deliverable (or `<artifact_dir>/isolated/<task-id>/`), brief, this guide, and their role guide (no source code, raw logs, or prior history) |

- **Worker tiers and fresh workers**: Topologies are Tier 1 (`coordinator` -> leaf workers), Tier 2 (`coordinator` -> `orch-m{N}`/`lead-<area>` -> leaf workers), and Tier 3 (`coordinator` -> `program-lead` -> `orch-m{N}`/`lead-<area>` -> leaf workers). In `add-worker --tier <1|2|3>`, `--tier` is the worker's depth below `coordinator` (`1` directly under `coordinator`, `2` under an active Tier 1 worker, `3` under an active Tier 2 worker). Project WIP defaults are `--wip-author 3` and `--wip-review 2` in `init` (`0` disables either numeric limit). Default to **1 fresh worker per task** and **1 fresh lead per wave**; `validate` reports observed worker reuse metrics (tasks handled, reuse after rejection, transcript size) for rotating stale workers via `HANDOFF.md`.
- **Spawn and isolated review**: Run `apply-plan` or `add-worker` before `swarm{action:"add"}` (never `fork`). Write one role guide and read allowlist in `<artifact_dir>/briefs/<id>.md` (`<id>` is `<task-id>` for the primary `implementer`/`test-author` brief and `<worker-name>` or `<task-id>-<role>` for `verifier`, `fixer`, `challenger`, `isolated-reviewer`, `critic`, leads, explorers, and auditors). For blind visual, UX, or rubric review without source/history bias, run `prepare-isolated-review` and spawn `isolated-reviewer`.
- **External deliverables and cold review**: Attach [technical-writing-guide.md](./technical-writing-guide.md) alongside a worker's role guide for external docs, papers, reports, guides, figures, or tables. State reader boundaries, scrub code identifiers, CSV headers, and informal shorthand from briefs, and require a fresh read-only cold review (`verifier` or `isolated-reviewer` via `prepare-isolated-review`, reading ONLY the deliverable or `<artifact_dir>/isolated/<task-id>/`, brief, [technical-writing-guide.md](./technical-writing-guide.md), and its role guide, with no source code, raw logs, or prior history) before completion.
- **Base SHA and scopes**: Put exact `<base-ref>` commit SHA in every brief. Keep `--files` disjoint across parallel tasks (`--competitive-group <id>` allows A/B overlap). Order dependencies with `--deps`; sequential tasks may share files after merge advances `HEAD`. Reset reused `share` workspaces to `<base-ref>`.
- **Plans, integrity modes, sources, metrics, and adversarial rules**: Prefer `apply-plan`. Copy the project's integrity mode into every task brief: `development` (unit fixtures/mocks allowed for isolated unit tests, never for real integration/verification proof), `demo` (end-to-end runnable flows with real components and zero mocked core behavior), or `benchmark` (real measured workloads on target inputs with exact commands, raw metrics, and zero synthetic/stubbed numbers). Link `--reqs` (`must`, `optional`, `wont`) and `--sources` (Tier 1 primary docs/papers/source; Tier 2 releases/curated feeds; Tier 3 community posts needing Tier 1 or probe-log `--verified-by` before `done`/`must`; Tier 4 blocked: never cite, write `"cannot be confirmed"`, and open an `assumption` issue). Register targets via `set-metric` and copy them into task briefs. Pass `--require-adversarial` on high-risk tasks (`bugfix`/`benchmark` require probes automatically; for `>= 2` active or completed tasks, excluding cancelled or replaced tasks, `validate --check-completion` requires at least one passing adversarial verification recorded in the project, exercising cross-task boundaries when applicable). Valid `--probe-kind` values are `boundary`, `stress`, `concurrency`, `property`, `numerical`, and `fault`; `run-verify --adversarial` and `complete-task --probe-log` reject vacuous logs (`0 passed` or `collected 0 items`).
- **Review routing and merge**: Every `verifier` `FAIL` routes to `@<lead>`: run `record-review --result fail` (and track milestone-blocking defects with `add-issue --blocking`), dispatch Round 1 local fixes to `@<author>`, and on a 2nd `FAIL` (when `needs_arch_challenge` fires automatically) spawn `challenger` and run `resolve-challenge` before retrying. Before merge, verify clean `git status --short`. Apply/merge the verified patch and commit so `HEAD` advances, then run `run-verify --check-files --check-code` on that `HEAD` commit and close via `complete-task` (checks Git file scope and confirms the verified commit recorded by `run-verify` matches `HEAD`; pass `--ssh-host` for remote workspaces). Keep board replies 2 to 5 lines and `@mention` only the next actor.

## 2. Unanchored Architecture Challenge (`needs_arch_challenge`)

`pm_track.py` sets `needs_arch_challenge` automatically on: (1) a 2nd `record-review --result fail`, (2) a failing `run-verify` or `record-review` after `set-task-status --reopen` or `update-req --reopen-affected`, or (3) a 2nd open `dead_end` issue overlapping the task's files. While active, `set-task-status --status in_progress` and `complete-task` are blocked:

1. Register and spawn a fresh read-only `challenger` (`--role challenger`, never task owner, never `fork`) using [verifier-guide.md](./verifier-guide.md).
2. Never share or quote `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, or `archive/`; runtime guards block those reads.
3. Record `resolve-challenge --task <tid> --challenger <name> --decision <replan|continue> --reason <text> --review-file <path>`. On `replan`, update contracts or tasks first.

## 3. Subtractive Cleanup and Archiving

`check-code` enforces only deterministic structural violations (`--layer-order` upward imports, stray temporary/cache files, and Git merge conflict markers) with no per-file line-limit caps. Run `check-code --save-baseline` to save the file/line baseline (and `--layer-order` if passed) into `schedule.json`. Before closing a milestone, run `check-code --diagnose` to inspect non-blocking diagnostics: whole-repo file/line delta, largest files (`top_largest_files` in `--report-out` JSON), cross-file whole-function duplicate candidates (sorted largest first for human/reviewer judgment without forcing awkward abstractions on legitimate parallel code), unreferenced symbols, import coupling, Git churn, and untested source directories, then remove dead code and clear unintended duplication.

Run `gc` after merges. At wave close, kill children bottom up and record `kill-worker`, then run `close-milestone --id <mid> --seq <board-seq>` (`<board-seq>` = latest board sequence number), `gc --archive-closed-milestones`, `model-stats`, `handoff`, `validate`, and `render`.

## 4. Quota Exhaustion Recovery

Never kill a worker for quota limits. Wait until `waiting`, call `swarm{action:"model"}`, and record `switch-model`. Run `check-quota --models-json <json-or-file> --catalog ~/.gemini/config/swarm-teamwork/model-catalog.json` when quota hits `<= 5%` (default `--min-pct 5.0` wrap-up reserve, configurable via `--min-pct`; or run `vendor-cooldown --vendor <name> --until <duration-or-iso>` on HTTP 429) and switch to another confirmed vendor or same-vendor fallback. When starting concurrent work, `set-task-status --status in_progress` also warns if recorded vendor quota drops below the concurrent slot reserve (concurrent slots multiplied by `--min-pct`, where concurrent slots are the maximum of in-progress tasks, active workers on that vendor, and `--wip-author` or `2` when disabled) so you can limit parallelism or switch vendors early. If all vendors are in cooldown, post `@coordinator [done] Paused until <UTC> ...` (or unaddressed when `coordinator` pauses for the user) and pause cleanly.

## 5. CLI Quick Reference (37 Subcommands)

Invoke as `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py -f <artifact_dir>/schedule.json <cmd> [flags]` (`<cmd> --help` for full options).

### 10 Primary Wave-Lead Examples

```text
apply-plan --plan-json <artifact_dir>/tmp/plan.json --render-out <artifact_dir>/PROGRESS.md
add-worker --name impl-1 --parent orch-m1 --tier 2 --role implementer --model <model> --workspace share
run-verify --task T-01 --cmd "<test>" --check-files --check-code --adversarial --probe-kind boundary
record-review --task T-01 --reviewer ver-1 --result fail --review-file <artifact_dir>/reviews/T-01-r1.md
resolve-challenge --task T-01 --challenger chal-1 --decision replan --reason "<why>" --review-file <path>
complete-task --id T-01 --reviewer ver-1 --commit <sha> --probe-log <log> --probe-kind stress --render-out <artifact_dir>/PROGRESS.md
check-code --repo-dir <repo> --diagnose --save-baseline
switch-model --name impl-1 --model <model> --reason "quota fallback"
close-milestone --id M1 --seq <board-seq>
handoff --out <artifact_dir>/HANDOFF.md
```

### All 37 Subcommands (`*` = coordinator only)

| Group | Subcommands |
| :--- | :--- |
| **Setup and Plan (7)** | `init`*, `check-schema`*, `verify-hooks`*, `sync-models`*, `apply-plan`, `lock-request`*, `confirm-intent`* |
| **Requirements and Sources (3)** | `add-req`*, `update-req`*, `add-source` |
| **Milestones and Tasks (8)** | `add-milestone`, `activate-milestone`, `close-milestone`, `drop-milestone`, `add-task`, `update-task`, `cancel-task`, `set-task-status` |
| **Verification and Review (7)** | `run-verify`, `record-review`, `resolve-challenge`, `complete-task`, `prepare-isolated-review`, `check-code`, `set-metric` |
| **Workers and Quota (5)** | `add-worker`, `switch-model`, `kill-worker`, `vendor-cooldown`, `check-quota` |
| **Issues, Reports, and Cleanup (7)** | `add-issue`, `close-issue`, `validate`, `render`, `handoff`, `gc`, `model-stats` |
