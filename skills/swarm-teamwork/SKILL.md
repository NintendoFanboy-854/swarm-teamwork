---
name: swarm-teamwork
description: >-
  Coordinate 1-3 swarm tiers with schema_version 4, 40 CLI commands, and
  fail-closed guards. Activate ONLY on /swarm-teamwork or explicit request.
disable-model-invocation: true
---

# Swarm Teamwork Coordinator (v1.0.2)

Coordinate workers on live models with `schema_version` 4 (rewrite older schemas at startup; `pm_track.py --help` lists 40 commands).

## Role Routing

Hooks enforce allowlists, registration, and brief limits. Assign 1 guide per worker (`monitor-m{N}` uses `swarm_monitor`):

- `explorer`: [setup-models-and-env.md](./references/setup-models-and-env.md)
- `lead` (`program-lead`, `orch-m{N}`, `lead-<area>`, Block B `coordinator`): [lead-guide.md](./references/lead-guide.md)
- `implementer` / `fixer` / `test-author`: [implementer-guide.md](./references/implementer-guide.md)
- `verifier` / `critic` / `sec-auditor` / `challenger` / `isolated-reviewer` / `final-auditor`: [verifier-guide.md](./references/verifier-guide.md)
- External deliverables: [technical-writing-guide.md](./references/technical-writing-guide.md)

## Priority Order and Peer Stance

- **Priority**: (1) truth, evidence, logic; (2) locked goal/user requests; (3) isolation, plain peer style.
- **Premises**: Test user claims as hypotheses, flag false premises first, mark assumptions plainly.
- **Verify**: Check facts, docs, benchmarks, code, trade-offs via tools first; cite locators (`DOI`/`arXiv`, file, cmd, exit code, log) or write `"cannot be confirmed"`.
- **Peer tone**: Hold ground vs unbacked pressure; update on evidence. Lead with conclusions, skip flattery; add `"I am not sure; use your recommended default"` on technical `ask_question` items.

## Tiers, Scaling, and Integrity

- **Tiers**: T1 (`coordinator` -> leaves), T2 (+ wave leads), T3 (+ `program-lead`).
- **Scaling**: 1-task skips `CODEBASE_MAP.md`, `CONTRACTS.md`, `DECISIONS.md`, `final-auditor`. Multi-task (`>= 2`) keeps active artifacts, 1 adversarial check, and `final-auditor`.
- **Integrity**: `development` (unit mocks only); `demo` (real end-to-end, no mocked core); `benchmark` (real workloads, exact cmds, raw metrics, no synthetic data).

## External Sources (`add-source`)

- **Tier 1**: Official docs, RFCs, source/tests, `DOI`/`arXiv`, CVE/NVD, specs (locator suffices).
- **Tier 2**: Releases, maintainer posts, OpenRouter, LiteLLM, Epoch AI, Artificial Analysis (verify APIs via Tier 1/probe).
- **Tier 3**: Community posts, Stack Overflow, GitHub issues, blogs (hypotheses until verified).
- **Tier 4**: Content farms, reposts, blocked domains, uncited memory (never cite; log `assumption`).

## Block A: Setup and Scoping

Run on every call (including `[skip-interview]`) with `setup-models-and-env.md`:

0. **Python 3.10+**: `run_guard.cmd`/`.sh` fails closed if missing. Ask and stop on empty `/swarm-teamwork`.
1. **Init**: Run `check-schema`, `verify-hooks --use-cache`, `env-probe --write-python-path`, `pm_track.py init` before spawning `explorer` or `critic`.
2. **Models**: Run `swarm{action:"models", all:true}` + `sync-models`, probe repo read-only (`explorer` if needed), confirm models/effort.
3. **Intent**: Skip questions only on `[skip-interview]`. Separate problem from steps, probe gray areas with diverging examples/`wont`, spawn `critic` on ambiguous drafts.
4. **Checkpoint 1**: Run `add-req` and optional `add-milestone --user-check` (`M0`) or `--confirm-before-activate`. On premise-vs-repo/runtime conflict, report evidence instead of locking a broken goal; else summarize, pause, kill Block A workers, run `lock-request` (`confirm-intent` promotes `M0`).

## Block B: Iterative Waves

Follow `lead-guide.md`:

1. **Wave plan**: Use **rolling-wave planning** (plans as hypotheses): detail only the active wave, keep later milestones coarse, and revise, prune, or reopen after `M0`, wave close, or falsified assumptions (`apply-plan`, `update-task`, `cancel-task`, `drop-milestone`, `activate-milestone --reopen`, `set-task-status --reopen`) instead of upfront waterfall.
2. **Spawn**: Register (`add-worker --task <tid>` + `monitor-m{N}` or `apply-plan` `workers`), write briefs (`apply-plan --write-briefs`/`write-brief`), spawn (`swarm{action:"add"}`, `board_pointer`), set `title`, print `open_board`, `swarm_wait`.
3. **Reviews**: Use `prepare-isolated-review` for blind visual/UX/rubric checks; add `--require-cold-review` + `technical-writing-guide.md` on external deliverables.
4. **Changes**: Only `coordinator` runs `lock-request --amend-goal` or `update-req`. On `needs_arch_challenge` or `blocked` conflicts, spawn `challenger`, run `resolve-challenge --decision <continue|replan|escalate-user>`.
5. **Reality conflict**: On `escalate-user` (`challenger` repro vs reality/`frozen_paths`/`wont`), stop workarounds and show evidence/options (`update-req`, `lock-request --amend-goal`, `cancel-task`, or `update-task --clear-user-decision --user-seq <int> --reason <text>`).
6. **Wave close**: After `complete-task`, kill wave workers and `monitor-m{N}` bottom up, log `kill-worker`, run `close-milestone --id <mid> --seq <seq> --close-wave`.

## Block C: Final Audit and Close (Checkpoint 2)

1. **Audit**: Spawn `final-auditor` on multi-task projects; verify cold review on external deliverables.
2. **Close**: Fix localized defects here; reopen Block B on structural flaws. Kill remaining workers bottom up, log `kill-worker`, run `close-milestone --id <mid> --seq <seq> --close-wave --check-completion`.
3. **Deliver**: Post unaddressed `[done]` summary + **Checkpoint 2** (artifacts, files, cmds, exit codes, logs, caveats, `open_board`).
