# Wave Lead Guide (v1.1.0)

For `program-lead`, `orch-m{N}`, `lead-<area>`, Block B `coordinator`. Run `pm_track.py <cmd> --help` (40 commands); escalate req/goal edits to `@coordinator`.

## 1. Planning and Briefs

- Read `pm_track.py view --active` (`--milestone`/`--task`), not `schedule.json`.
- Detail active wave only (revisable plans); keep parallel `--files` disjoint (`--competitive-group <id>` A/B), shared files via `--deps`.
- 1 fresh worker/task, lead/wave; rotate stale workers via `validate` metrics + `HANDOFF.md`.
- On `add-task`/`apply-plan`: `--review-lenses <csv>`, `--require-adversarial` (high-risk), `--require-cold-review` (external docs), `--required-metrics <csv>`, `--resource-lock <name>`.
- Bounds (`set-metric --name <n> [--min <v>] [--max <v>]`; sweep or positive/negative applicability suites logged via `set-metric`), register (`add-worker --task <tid>`/`apply-plan` `workers`), briefs (`apply-plan --write-briefs`/`write-brief --external-deliverable`), spawn (`swarm{action:"add"}` + `board_pointer`).
- Cite contract/equation locators, never paraphrase formulas/indexing; scrub code IDs, CSV headers, shorthand from external briefs.
- Upstream code/solver conservation passes never exempt downstream extractors, figures, tables, or headline claims from primary-data/cross-observable checks.
- Shard high-risk data/domain truth audits in small batches (fresh `verifier`/batch, not 1 auditor outnumbered by presentation lenses); omit user-suspected subsets from initial briefs for equal scrutiny.

## 2. Reviews, Challenges, and Merge

- On `FAIL`: `record-review --result fail`, `add-issue --blocking`, Round 1 fixes to `@<author>`; fix rounds independently spot-check headline quantitative outputs, not only prior defects.
- On `[blocked]` (false assumption/missing dep): revise tasks/contracts (`update-task`, `add-task`, `cancel-task`, `drop-milestone`, `set-task-status --reopen --reason`) or spawn read-only `challenger` on req-reality conflicts; never force briefs.
- On `needs_arch_challenge`/`[blocked]` conflicts: spawn `challenger`, `resolve-challenge --decision <continue|replan|escalate-user>` (`replan`: update contracts/tasks first; `escalate-user`: `--review-file`, locks `awaiting_user_decision` for `@coordinator`).
- Pre-merge: clean `git status --short`, commit (`HEAD`), `run-verify --check-files --check-code [--resource-lock <name>]` (heavy builds/solvers), `complete-task`.

## 3. Cleanup, Close, and Quotas

- Run `check-code --diagnose` pre-close; delete dead code/duplicates without awkward abstractions.
- Prefix `DECISIONS.md`/`CONTRACTS.md` sections `## [<mid>]` for `close-milestone --id <mid> --seq <seq> --close-wave` auto-archive; kill workers/`monitor-m{N}` bottom up, log `kill-worker`.
- Never kill workers for quotas; when `waiting`: `swarm{action:"model"}` + `switch-model`; `check-quota` `<= 5%`, `vendor-cooldown` on 429, else pause with UTC resume time.
