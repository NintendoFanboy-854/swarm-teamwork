# Wave Lead Guide (v1.0.2)

For `program-lead`, `orch-m{N}`, `lead-<area>`, or Block B `coordinator`. Run `pm_track.py <cmd> --help` for 40 commands; escalate req/goal edits to `@coordinator`.

## 1. Planning and Briefs

- Read state via `pm_track.py view --active` (`--milestone`/`--task`), not full `schedule.json`.
- Treat plans as revisable hypotheses: detail only the active wave, keep parallel `--files` disjoint (`--competitive-group <id>` for A/B explorations), and order shared files via `--deps`.
- Default to 1 fresh worker/task and lead/wave; rotate stale workers via `validate` metrics and `HANDOFF.md`.
- On `add-task`/`apply-plan`, pass `--review-lenses <csv>`, `--require-adversarial` (high-risk), and `--require-cold-review` (external deliverables).
- Set bounds (`set-metric --name <n> [--min <v>] [--max <v>]`; keep large parameter-sweep or positive/negative applicability test matrices as repo suites summarized via `set-metric`), register (`add-worker --task <tid>`/`apply-plan` `workers`), write briefs (`apply-plan --write-briefs`/`write-brief --external-deliverable`), spawn (`swarm{action:"add"}` + `board_pointer`).
- Cite exact contract/equation locators in briefs instead of paraphrasing formulas or indexing rules; scrub code identifiers, CSV headers, and shorthand from external briefs.

## 2. Reviews, Challenges, and Merge

- On `FAIL`, run `record-review --result fail`, `add-issue --blocking`, and send Round 1 fixes to `@<author>`.
- On `[blocked]` (falsified assumption/missing dep), revise tasks/contracts (`update-task`, `add-task`, `cancel-task`, `drop-milestone`, `set-task-status --reopen --reason`) or spawn read-only `challenger` on req-vs-reality conflicts instead of forcing the brief.
- On `needs_arch_challenge` or `[blocked]` conflicts, spawn `challenger` and run `resolve-challenge --decision <continue|replan|escalate-user>` (update contracts/tasks first on `replan`; `escalate-user` needs `--review-file` and locks `awaiting_user_decision` for `@coordinator`).
- Before merge: clean `git status --short`, commit to advance `HEAD`, run `run-verify --check-files --check-code`, and `complete-task`.

## 3. Cleanup, Close, and Quotas

- Run `check-code --diagnose` before wave close (`--ssh-host` runs structural/layer/conflict/stray-file checks only; run directly on remote host for AST duplicate/unreferenced diagnostics); delete dead code and unintended duplicates without awkward abstractions.
- Prefix `DECISIONS.md`/`CONTRACTS.md` wave sections with `## [<mid>]` so `close-milestone --id <mid> --seq <seq> --close-wave` auto-archives them; kill wave workers and `monitor-m{N}` bottom up and log `kill-worker`.
- Never kill workers for quotas. When `waiting`, run `swarm{action:"model"}` + `switch-model`; run `check-quota` at `<= 5%`, `vendor-cooldown` on 429, or pause with UTC resume time if all cool down.
