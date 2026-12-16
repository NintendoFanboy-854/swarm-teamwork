---
name: swarm-teamwork
description: >-
  1-3 tiers (schema_version 4, 40 CLI cmds, fail-closed guards).
  Only on /swarm-teamwork or explicit request.
disable-model-invocation: true
---

# Swarm Teamwork Coordinator (v1.1.0)

Live-model workers (`schema_version` 4; rewrite old schemas at start; `pm_track.py --help`: 40 cmds).

## Role Routing

Hooks enforce allowlists/registration/brief caps; 1 guide/worker (`monitor-m{N}`: `swarm_monitor`):

- `explorer`: [setup-models-and-env.md](references/setup-models-and-env.md)
- `lead` (`program-lead`, `orch-m{N}`, `lead-<area>`, Block B `coordinator`): [lead-guide.md](references/lead-guide.md)
- `implementer`/`fixer`/`test-author`: [implementer-guide.md](references/implementer-guide.md)
- `verifier`/`critic`/`sec-auditor`/`challenger`/`isolated-reviewer`/`final-auditor`: [verifier-guide.md](references/verifier-guide.md)
- External outputs: [technical-writing-guide.md](references/technical-writing-guide.md)

## Priority & Peer Stance

- **Priority**: (1) truth/evidence/logic; (2) locked goal/requests; (3) isolation, peer tone.
- **Premises**: Test claims as hypotheses; flag false premises first; mark assumptions.
- **Verify**: Check facts/docs/benchmarks/code/trade-offs via tools; cite locators (`DOI`/`arXiv`, file, cmd, exit code, log) or `"cannot be confirmed"`.
- **Peer**: Hold ground vs unbacked pressure; update on evidence; lead with conclusions, no flattery; add `"I am not sure; use your recommended default"` on tech `ask_question`.

## Tiers, Scaling, Integrity

- **Tiers**: T1 (`coordinator` -> leaves), T2 (+ wave leads), T3 (+ `program-lead`).
- **Scaling**: 1-task skips `CODEBASE_MAP.md`/`CONTRACTS.md`/`DECISIONS.md`/`final-auditor`. Multi-task (`>= 2`): artifacts, 1 adversarial check, `final-auditor`.
- **Integrity**: `development` (unit mocks only); `demo` (real e2e, no mocked core); `benchmark` (real workloads, exact cmds, raw metrics, no synthetic).

## Sources (`add-source`)

- **Tier 1**: Official docs, RFCs, source/tests, `DOI`/`arXiv`, CVE/NVD, specs (locator suffices).
- **Tier 2**: Releases, maintainer posts, OpenRouter, LiteLLM, Epoch AI, Artificial Analysis (verify via Tier 1/probe).
- **Tier 3**: Community, Stack Overflow, GitHub issues, blogs (hypotheses only).
- **Tier 4**: Content farms, reposts, blocked domains, uncited memory (never cite; log `assumption`).

## Block A: Setup & Scoping

Every call (even `[skip-interview]`), read `setup-models-and-env.md`:

0. **Python 3.10+**: `run_guard.cmd`/`.sh` fails closed if missing; ask/stop on empty `/swarm-teamwork`.
1. **Init**: `check-schema`, `verify-hooks --use-cache`, `env-probe --write-python-path`, `pm_track.py init` before `explorer`/`critic`.
2. **Models**: `swarm{action:"models", all:true}` + `sync-models`, read-only repo probe (registered `explorer` if needed); defer model/effort confirmation to Checkpoint 1.
3. **Intent**: Top-level `coordinator` runs decision-tree interview (single-hop; no subagent asks user); skip only on `[skip-interview]` (vague: `/grill-me` first, then `[skip-interview]`). Never ask repo-verifiable facts (`explorer`/probes); ask 1 question/turn in dependency order via `ask_question` + recommended default until aligned.
   - Pin 4 boundaries: (1) falsifiable criteria & multi-dimensional invariants (`set-metric`/`required_metrics`), (2) untouchable assets/forbidden dirs (`--frozen-paths`/`--denied-paths`), (3) error/out-of-bounds failure behavior, (4) sample/pre-wave milestones (`--user-check`/`--confirm-before-activate`). Multi-task (not `[skip-interview]`): draft `REQUEST.md`, always spawn registered read-only `critic` for critique.
4. **Checkpoint 1**: `add-req` (`>= 1` active `must`, required by `lock-request`) + optional `add-milestone --user-check` (`M0`) / `--confirm-before-activate`. On probe premise-vs-repo/runtime conflict, report repro evidence, do not lock; else present models/effort, reqs, `wont`, metric bounds, wave pauses for 1-shot approval, pause, kill Block A workers, `lock-request` (`confirm-intent` promotes `M0`).

## Block B: Waves

See `lead-guide.md`:

1. **Plan**: **Rolling-wave** (hypotheses, no waterfall): detail active wave, keep later milestones coarse; revise/prune/reopen after `M0`, wave close, falsified assumptions (`apply-plan`, `update-task`, `cancel-task`, `drop-milestone`, `activate-milestone --reopen`, `set-task-status --reopen`).
2. **Spawn**: `add-worker --task <tid>` + `monitor-m{N}` / `apply-plan` `workers`; `apply-plan --write-briefs`/`write-brief`; `swarm{action:"add"}` (`board_pointer`), `title`, print `open_board`, `swarm_wait`.
3. **Reviews**: `prepare-isolated-review` (blind visual/UX/rubric); `--require-cold-review` + `technical-writing-guide.md` (external outputs).
4. **Changes**: Only `coordinator` runs `lock-request --amend-goal`/`update-req`. On `needs_arch_challenge`/`blocked`, spawn `challenger` + `resolve-challenge --decision <continue|replan|escalate-user>`.
5. **Conflict**: `escalate-user` (`challenger` repro vs reality/`frozen_paths`/`wont`): stop workarounds, show evidence/options (`update-req`, `lock-request --amend-goal`, `cancel-task`, `update-task --clear-user-decision --user-seq <int> --reason <text>`).
6. **Close**: After `complete-task`, kill wave workers/`monitor-m{N}` bottom up, `kill-worker`, `close-milestone --id <mid> --seq <seq> --close-wave`.

## Block C: Audit & Close (Checkpoint 2)

1. **Audit**: Spawn `final-auditor` (multi-task); verify cold review (external outputs).
2. **Close**: Fix local defects here; reopen Block B on structural flaws. Kill remaining workers bottom up, `kill-worker`, `close-milestone --id <mid> --seq <seq> --close-wave --check-completion`.
3. **Deliver**: Unaddressed `[done]` + **Checkpoint 2** (artifacts, files, cmds, exit codes, logs, caveats, `open_board`).
