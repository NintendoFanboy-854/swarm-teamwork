# Wave Lead Guide (v1.0.0)

For `program-lead`, `orch-m{N}`, `lead-<area>`, or Block B `coordinator`. Run `pm_track.py <cmd> --help` for 40 subcommands; escalate requirement/goal edits to `@coordinator`.

## 1. Planning and Briefs

- Check state via `pm_track.py view --active` (`--milestone`/`--task`) instead of full `schedule.json`.
- Keep parallel `--files` disjoint (`--competitive-group <id>` for A/B overlap) and order shared files via `--deps`.
- Default to one fresh worker per task and lead per wave; rotate stale workers via `validate` metrics and `HANDOFF.md`.
- On `add-task`/`apply-plan`, pass `--review-lenses <csv>` (multi-angle), `--require-adversarial` (high-risk), and `--require-cold-review` (external deliverables).
- Set bounds via `set-metric --name <n> [--min <v>] [--max <v>]`. Register workers first via `add-worker --task <tid>` (or `apply-plan` `workers`), write briefs via `apply-plan --write-briefs` (`external_deliverable`) or `write-brief --external-deliverable`, then spawn via `swarm{action:"add"}` with `board_pointer`.
- Scrub raw code identifiers, CSV headers, and shorthand out of external-deliverable briefs.

## 2. Reviews, Challenges, and Merge

- On `FAIL`, run `record-review --result fail`, log blocking issues via `add-issue --blocking`, and send Round 1 fixes to `@<author>`.
- On `needs_arch_challenge`, spawn `challenger`, evaluate its report, and run `resolve-challenge --decision <replan|continue>` (update contracts/tasks first on `replan`).
- Before merge, confirm clean `git status --short`, commit to advance `HEAD`, then run `run-verify --check-files --check-code` and `complete-task`.

## 3. Cleanup, Close, and Quotas

- Run `check-code --diagnose` before wave close; delete dead code and unintended duplicates without awkward abstractions.
- Kill wave workers and `monitor-m{N}` bottom up, log `kill-worker`, and run `close-milestone --id <mid> --seq <seq> --close-wave`.
- Never kill workers for quotas. When `waiting`, call `swarm{action:"model"}` and `switch-model`. Run `check-quota` at `<= 5%` or `vendor-cooldown` on HTTP 429; pause with the UTC resume time if all vendors cool down.
