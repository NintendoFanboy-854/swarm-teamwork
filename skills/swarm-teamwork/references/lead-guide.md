# Wave Lead Guide (v2.1.3)

For `program-lead`, `orch-m{N}`, `lead-<area>`, and Block B `coordinator`. Run `pm_track.py <cmd> --help` (`probe`, `plan`, `spawn`, `verify`, `gate`, `close-wave`, `view`). Escalate requirement or goal edits to `@coordinator`.

## 1. Planning and Spawning

- Inspect state, `ready_tasks`, and `parallel_layers` with `pm_track.py view --active` (`--milestone`, `--task`, `--stats`, `--validate`), not by reading `schedule.json` directly.
- Treat plans as revisable hypotheses and align wave decomposition to task coupling: detail only the active wave; split decouplable modules, cases, extractors, figures, or test suites into `contracts/interfaces -> disjoint parallel leaves -> integration` (`competitive_group` for A/B variants); keep tightly coupled sequential logic serial rather than forcing artificial splits; never claim a whole `code_roots` directory on one task when sub-units can run in parallel.
- Use `pm_track.py plan --json <json|file>` to configure tasks (`review_lenses`, `required_metrics`, `resource_lock`, `require_adversarial`, `require_cold_review`), metric bounds (`metrics`), optional `baseline_cmd`, `code_roots` / `frozen_paths`, and runtime `wip_limits` (raise `wip_limits` or `depth` when vendor quotas and `--resource-lock` support wider fan-out, rather than collapsing independent tasks into mega-workers).
- Launch ready independent tasks from `view --active` (`ready_tasks`) together in parallel batches within `wip_limits`. Register workers, stage isolated blind-review deliverables (`--sources`), and generate localized briefs in one atomic call via `pm_track.py spawn`; pass the returned `board_pointer` to `swarm{action:"add"}`. Spawn a fresh `monitor-m{N}` for every wave.
- Respect deterministic role reuse boundaries: zero cross-task or cross-lens reviewer reuse; authors may be reused serially within the same wave only on overlapping `files` or direct `deps`, never across waves, and must be replaced by a fresh fixer after a `replan` architecture challenge (a `continue` verdict does not force a dummy fixer).
- Cite contract and equation locators verbatim rather than paraphrasing formulas or indexing; scrub internal code identifiers, raw CSV column headers, and shorthand from external deliverable briefs.
- Upstream solver or code conservation checks never exempt downstream extractors, figures, tables, or headline claims from primary-data and cross-observable checks.
- Shard heavy domain or physical truth audits into small per-case or per-figure batches (one fresh `verifier` per batch); keep initial review briefs neutral and omit user-suspected subsets so every case receives equal scrutiny.
- Keep `isolated-reviewer` focused on the target deliverable rather than multi-PDF reference libraries; run exact bibliographic or citation metadata checks via a tool-enabled `verifier` script.

## 2. Verification, Reviews, and Challenges

- Run or register task tests, registered baseline checks (`--baseline`), adversarial probes, and `--resource-lock` serialized builds/solvers via `pm_track.py verify --task <tid>`.
- On `FAIL`, run `pm_track.py gate --task <tid> --reviewer <w> --result fail`, log a blocking issue via `plan`, and route Round 1 fixes to `@<author>`. Treat review findings (even zero-violation cold reviews) as falsifiable claims to verify against primary files before overwriting verified data or bibliographies; fix rounds must independently spot-check headline quantitative outputs, not only prior defects.
- On `[blocked]`, revise tasks or contracts via `plan` or spawn a fresh read-only `challenger` rather than forcing the original brief.
- On `needs_arch_challenge` or reality conflicts, spawn a fresh `challenger` and run `pm_track.py gate --task <tid> --challenger <w> --decision <continue|replan|escalate-user> --reason <text>`. On `replan`, assign a fresh fixer; on `escalate-user` (requires `--review-file`), stop workarounds and escalate to `@coordinator`.
- Before completion, verify clean file scope via `pm_track.py verify --task <tid> --check-files` (checking `frozen_paths` SHA-256 across `git`, `fs`, and `none`), run `pm_track.py verify --check-code --diagnose`, and complete via `pm_track.py gate --task <tid> --reviewer <w> --result pass --complete`.

## 3. Wave Close and Quotas

- Prefix `DECISIONS.md` and `CONTRACTS.md` wave sections with `## [<mid>]` for automatic archiving.
- Destroy all wave workers and `monitor-m{N}` bottom up (`swarm{action:"kill"}` + `pm_track.py spawn --worker <csv> --kill`; if a worker aborted before contributing any accepted work or review and was cleanly replaced, retire it via `pm_track.py spawn --worker <w> --kill --discard --reason <text>` so it is transparently logged in `HANDOFF.md`), then run `pm_track.py close-wave --milestone <mid> --seq <seq>` (monotonic wave sequence number) to verify transcripts, `frozen_paths`, cost backfill, `archive/<mid>/schedule_slice.json`, `HANDOFF.md`, and `PROGRESS.md`.
- Never kill an `in_progress` worker for quota limits. Remember `vendor_quotas` (`quotas_checked_at`) is a static `probe` snapshot; react to live host `[quota]` notices immediately by re-running `pm_track.py probe --models-json <json> --check-quota`, switching waiting workers via `swarm{action:"model"}` + `pm_track.py spawn --worker <w> --switch-model <m> --reason <text>`, recording 429 cooldowns via `plan` (`vendor_cooldowns`), or pausing until UTC reset.
