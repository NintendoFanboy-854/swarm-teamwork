# Wave Lead Guide (v1.0.1)

For `program-lead`, `orch-m{N}`, `lead-<area>`, or Block B `coordinator`. Run `pm_track.py <cmd> --help` for 40 commands; escalate req/goal edits to `@coordinator`.

## 1. Planning and Briefs

- Read state via `pm_track.py view --active` (`--milestone`/`--task`), not full `schedule.json`.
- Treat plans as revisable hypotheses: detail concrete tasks only for the active wave, keep parallel `--files` disjoint (`--competitive-group <id>` for parallel A/B explorations), and order shared files via `--deps`.
- Default to one fresh worker/task and lead/wave; rotate stale workers via `validate` metrics and `HANDOFF.md`.
- On `add-task`/`apply-plan`, pass `--review-lenses <csv>`, `--require-adversarial` (high-risk), and `--require-cold-review` (external deliverables).
- Set bounds (`set-metric --name <n> [--min <v>] [--max <v>]`), register workers (`add-worker --task <tid>` / `apply-plan` `workers`), write briefs (`apply-plan --write-briefs` / `write-brief --external-deliverable`), and spawn (`swarm{action:"add"}` + `board_pointer`).
- Scrub raw code identifiers, CSV headers, and shorthand from external-deliverable briefs.

## 2. Reviews, Challenges, and Merge

- On `FAIL`, run `record-review --result fail`, log `add-issue --blocking`, and send Round 1 fixes to `@<author>`.
- On `[blocked]` (falsified assumption or missing dependency), revise tasks/contracts (`update-task`, `add-task`, `cancel-task`, `drop-milestone`, `set-task-status --reopen --reason`) or spawn read-only `challenger` on suspected requirement-vs-reality conflicts instead of forcing the brief.
- On `needs_arch_challenge` or `[blocked]` conflicts, spawn `challenger` and run `resolve-challenge --decision <continue|replan|escalate-user>` (update contracts/tasks first on `replan`; `escalate-user` requires `--review-file` and locks `awaiting_user_decision` for `@coordinator`).
- Before merge, confirm clean `git status --short`, commit to advance `HEAD`, run `run-verify --check-files --check-code`, and `complete-task`.

## 3. Cleanup, Close, and Quotas

- Run `check-code --diagnose` before wave close; delete dead code and unintended duplicates without awkward abstractions.
- Kill wave workers and `monitor-m{N}` bottom up, log `kill-worker`, run `close-milestone --id <mid> --seq <seq> --close-wave`.
- Never kill workers for quotas. When `waiting`, run `swarm{action:"model"}` + `switch-model`; run `check-quota` at `<= 5%`, `vendor-cooldown` on HTTP 429, or pause with UTC resume time if all vendors cool down.
