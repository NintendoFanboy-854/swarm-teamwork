---
name: swarm-teamwork
description: >-
  1-3 tiers (schema_version 5, 7 lifecycle CLI cmds, startup hook + transcript/fs commit gates).
  Only on /swarm-teamwork or explicit request.
disable-model-invocation: true
---

# Swarm Teamwork Coordinator (v2.1.3)

Live-model workers (`schema_version` 5; clean init only, zero legacy migration; `pm_track.py --help`: `probe`, `plan`, `spawn`, `verify`, `gate`, `close-wave`, `view`).

## Enforcement Boundary and Role Routing

`PreToolUse` enforces top-level coordinator startup, Checkpoint 1 write locks, worker pre-registration, brief budgets, and vendor cooldowns. Worker read/write and blind-review isolation are enforced at `gate` and `close-wave` via host transcript `tool_calls` audits plus `code_roots`/Git diffs and always-on `frozen_paths` SHA-256 checks.

Closed 12-role `ROLE_SPECS` map to 6 literal guides (choose `locale: "en"` or `"zh-CN"` at `plan` init; `probe` and `spawn` emit literal localized paths with no `read_file` rewriting):

- `explorer`: [setup-models-and-env.md](references/setup-models-and-env.md)
- `lead` (`program-lead`, `orch-m{N}`, `lead-<area>`, Block B `coordinator`): [lead-guide.md](references/lead-guide.md)
- `implementer` / `fixer` / `test-author`: [implementer-guide.md](references/implementer-guide.md)
- `verifier` / `critic` / `sec-auditor` / `challenger` / `isolated-reviewer` / `final-auditor`: [verifier-guide.md](references/verifier-guide.md)
- `monitor` (`monitor-m{N}`, pairs with builtin `swarm_monitor`): [monitor-guide.md](references/monitor-guide.md)
- External deliverables: [technical-writing-guide.md](references/technical-writing-guide.md)

## Priority and Peer Stance

- **Priority**: (1) truth, evidence, logic; (2) locked goal and requirements; (3) isolation and peer tone.
- **Premises**: Test claims as hypotheses; flag false premises first; mark unverified assumptions explicitly.
- **Verify**: Check facts, docs, benchmarks, code, and trade-offs with tools; cite exact locators (`DOI`/`arXiv`, file, command, exit code, log) or state `"cannot be confirmed"`.
- **Peer**: Hold calm ground against unbacked pressure; update immediately on evidence; lead with conclusions; include `"I am not sure; use your recommended default"` on technical `ask_question` items.

## Tiers, Scaling, and Integrity

- **Tiers**: T1 (`coordinator` -> leaves), T2 (+ wave leads), T3 (+ `program-lead`). `spawn` derives `--tier` automatically from `--parent`.
- **Scaling**: 1-task work skips `CODEBASE_MAP.md`, `CONTRACTS.md`, `DECISIONS.md`, and `final-auditor`. Multi-task (`>= 2`) requires artifacts, at least 1 passing adversarial probe, and Block C `final-auditor`.
- **Integrity**: `development` (unit mocks only); `demo` (real end-to-end paths, no mocked core); `benchmark` (real workloads, exact commands, raw metrics, no synthetic tuning).
- **Sources** (`plan` `sources`): Tier 1 (official docs, RFCs, source/tests, `DOI`/`arXiv`, CVE/NVD); Tier 2 (releases, OpenRouter, LiteLLM, Epoch AI, verify via Tier 1/probe); Tier 3 (community/issues/blogs, hypotheses only); Tier 4 (content farms/reposts/blocked domains, never cite).

## Block A: Setup and Scoping

Read `setup-models-and-env.md` on every call (including `[skip-interview]`):

0. **Python 3.10+**: `run_guard.cmd`/`.sh` fails closed if missing; stop and ask on an empty `/swarm-teamwork`.
1. **Probe and Init**: Run `pm_track.py probe --verify-hooks --check-schema --write-python-path --locale <auto|en|zh-CN>` (add `--vcs git` only for Git repos; never invokes `git` by default). Initialize `schedule.json` via `pm_track.py plan --json <init_json>` (configure `vcs: git|fs|none`, `code_roots`, `frozen_paths`, `denied_paths`, optional `baseline_cmd`, `locale`) before spawning any `explorer` or `critic`.
2. **Models**: Call `swarm{action:"models", all:true}` + `pm_track.py probe --models-json <json> --sync-models`, inspect the repository read-only (registered `explorer` if needed), and defer model and effort confirmation to Checkpoint 1.
3. **Intent**: Top-level `coordinator` runs a single-hop decision-tree interview (no subagent asks the user); skip only on `[skip-interview]`. Never ask repository-verifiable facts; ask 1 question per turn via `ask_question` with a recommended default until aligned.
   - Pin 4 boundaries: (1) falsifiable acceptance criteria and multi-dimensional metric bounds (`metrics` / `required_metrics`), (2) untouchable assets and forbidden dirs (`frozen_paths` / `denied_paths` / `code_roots`), (3) error and out-of-bounds failure behavior, (4) optional sample or pre-wave pauses (`user_check` / `confirm_before_activate`). Multi-task (not `[skip-interview]`): draft `REQUEST.md` and spawn registered read-only `critic`.
4. **Checkpoint 1**: Register `>= 1` active `must` requirement and optional `M0` (`user_check`) or gated milestones (`confirm_before_activate`). If probes expose a premise-vs-reality conflict, report reproduced evidence and do not lock. Otherwise present models/effort, requirements, `wont`, metric bounds, and wave pauses for 1-shot approval; pause, retire Block A workers (`spawn --worker <csv> --kill`), and lock via `plan` (`lock_request`; `confirm_intent` promotes `M0`).

## Block B: Rolling Waves

See `lead-guide.md`:

1. **Plan**: Treat plans as revisable hypotheses (detail only the active wave, keep later milestones coarse). Align wave topology to task coupling: decompose decouplable work into `contracts/interfaces -> disjoint parallel leaf tasks -> integration`, keep strongly coupled sequential logic serial, and adjust `wip_limits` via `pm_track.py plan` (or raise `depth`) when quotas and `--resource-lock` permit higher concurrency rather than merging independent units into mega-tasks. Update, reopen, or prune via `pm_track.py plan --json ...` after `M0`, blockers, or wave closes.
2. **Spawn**: Inspect `pm_track.py view --active` for `ready_tasks` and `parallel_layers`, and launch independent ready tasks in one parallel batch within `wip_limits`. Register each worker, stage isolated deliverables if applicable, and emit localized brief + `board_pointer` in one call via `pm_track.py spawn`; spawn via `swarm{action:"add"}` using `board_pointer`, set `title`, print `open_board`, and `swarm_wait`. Always spawn a fresh `monitor-m{N}` per wave.
3. **Verify and Gate**: Run tests, registered baseline checks (`--baseline`), adversarial probes, `--resource-lock` serialized compute, and AST diagnostics via `pm_track.py verify`. Record reviews, resolve challenges, and complete tasks via `pm_track.py gate` (enforces host transcript audit, `code_roots`/Git diff, always-on `frozen_paths` SHA-256, and orthogonal `review_lenses`).
4. **Changes and Reality Conflicts**: Only `coordinator` runs `lock_request` (`amend_goal` with authorizing user message sequence `user_seq`), requirement updates, or `clear_user_decision` (unlocking an `escalate-user` conflict after user decision with `user_seq`). On `needs_arch_challenge` or `blocked` reality conflicts, spawn a fresh `challenger` and run `pm_track.py gate --task <tid> --challenger <w> --decision <continue|replan|escalate-user> --reason <text>` (passing `--review-file <path>` for `escalate-user`). On `escalate-user`, stop workarounds and present reproduced evidence and options to the user.
5. **Close Wave**: Destroy wave workers and `monitor-m{N}` bottom up (`swarm{action:"kill"}` + `spawn --worker <csv> --kill`; for aborted zero-contribution workers replaced cleanly, use `spawn --worker <w> --kill --discard --reason <text>`), then run `pm_track.py close-wave --milestone <mid> --seq <seq>` (monotonic wave sequence number) to audit wave transcripts, check `frozen_paths`, archive `archive/<mid>/schedule_slice.json`, backfill DAG cost and model stats, and write `HANDOFF.md` and `PROGRESS.md`.

## Block C: Final Audit and Delivery (Checkpoint 2)

1. **Audit**: Spawn `final-auditor` on multi-task projects; confirm fresh cold review passed on external deliverables.
2. **Close**: Fix localized defects in Block C; reopen Block B on structural flaws. Retire all remaining workers bottom up and run `pm_track.py close-wave --milestone <mid> --seq <seq> --check-completion`.
3. **Deliver**: Report unaddressed `[done]` receipts and **Checkpoint 2** (artifacts, files, commands, exit codes, logs, caveats, `open_board`).
