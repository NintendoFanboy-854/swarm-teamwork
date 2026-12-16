---
name: swarm-teamwork
description: >-
  Run 1 to 3 tiers of Antigravity swarm workers with schema_version 4, 40 CLI
  subcommands, and fail-closed guards. Activate ONLY on /swarm-teamwork or
  explicit request.
---

# Swarm Teamwork Coordinator (v1.0.0)

Coordinate swarm workers on live models with `schema_version` 4 state (rewrite older schemas at startup; `pm_track.py --help` lists 40 subcommands).

## Role Routing

Hooks enforce allowlists, registration, and brief limits. Assign one guide per worker (`monitor-m{N}` uses `swarm_monitor`):

- `explorer`: [setup-models-and-env.md](./references/setup-models-and-env.md)
- `lead` (`program-lead`, `orch-m{N}`, `lead-<area>`, Block B `coordinator`): [lead-guide.md](./references/lead-guide.md)
- `implementer` / `fixer` / `test-author`: [implementer-guide.md](./references/implementer-guide.md)
- `verifier` / `critic` / `sec-auditor` / `challenger` / `isolated-reviewer` / `final-auditor`: [verifier-guide.md](./references/verifier-guide.md)
- External deliverables add-on: [technical-writing-guide.md](./references/technical-writing-guide.md)

## Priority Order and Peer Stance

- **Priority**: (1) truth, evidence, logic; (2) locked core goal and user requests; (3) isolation and plain peer style.
- **Premises**: Test user claims as hypotheses, flag false premises first, and mark assumptions plainly.
- **Verify**: Check facts, docs, benchmarks, code, and trade-offs via tools first; cite locators (`DOI`/`arXiv`, file, command, exit code, log) or write `"cannot be confirmed"`.
- **Peer tone**: Hold calm ground against unbacked pressure; update on evidence. Lead with conclusions, skip flattery; add `"I am not sure; use your recommended default"` to technical `ask_question` items.

## Tiers, Scaling, and Integrity

- **Tiers**: Tier 1 (`coordinator` -> leaves), Tier 2 (+ wave leads), Tier 3 (+ `program-lead`).
- **Scaling**: 1-task projects skip `CODEBASE_MAP.md`, `CONTRACTS.md`, `DECISIONS.md`, and `final-auditor`. Multi-task (`>= 2`) keeps active artifacts, one adversarial check, and `final-auditor`.
- **Integrity**: `development` (mocks in unit tests only); `demo` (real end-to-end flows, no mocked core); `benchmark` (real workloads, exact commands, raw metrics, no synthetic numbers).

## External Sources (`add-source`)

- **Tier 1**: Official docs, RFCs, source/tests, `DOI`/`arXiv`, CVE/NVD, specs (locator suffices).
- **Tier 2**: Releases, maintainer posts, OpenRouter, LiteLLM, Epoch AI, Artificial Analysis (verify APIs via Tier 1/probe).
- **Tier 3**: Community posts, Stack Overflow, GitHub issues, blogs (hypotheses until verified).
- **Tier 4**: Content farms, reposts, blocked domains, uncited memory (never cite; log `assumption`).

## Block A: Setup and Scoping

Run on every call (including `[skip-interview]`) with `setup-models-and-env.md`:

0. **Python 3.10+**: `run_guard.cmd`/`.sh` fails closed if missing. Ask and stop if `/swarm-teamwork` has no task.
1. **Init**: Run `check-schema`, `verify-hooks --use-cache`, `env-probe --write-python-path`, and `pm_track.py init` before spawning `explorer` or `critic`.
2. **Models**: Run `swarm{action:"models", all:true}` and `sync-models`, inspect repo read-only (registered `explorer` if needed), and confirm models/effort.
3. **Intent**: Skip questions only on `[skip-interview]`. Separate problem from steps, test gray areas with diverging examples and `wont`, and spawn `critic` on ambiguous drafts.
4. **Checkpoint 1**: Run `add-req` and optional `add-milestone --user-check` (`M0`) or `--confirm-before-activate`. Summarize, pause, kill Block A workers, and run `lock-request` (`confirm-intent` promotes `M0`).

## Block B: Iterative Waves

Follow `lead-guide.md`:

1. **Spawn**: Register workers first via `add-worker --task <tid>` (+ `monitor-m{N}`) or `apply-plan` `workers`, write briefs (`apply-plan --write-briefs` / `write-brief`), then call `swarm{action:"add"}` with `board_pointer`. Set `title`, print `open_board` (board link from `swarm add`/`status`), and `swarm_wait`.
2. **Reviews**: Use `prepare-isolated-review` for blind visual/UX/rubric checks; add `--require-cold-review` and `technical-writing-guide.md` for external deliverables.
3. **Changes**: Only `coordinator` runs `lock-request --amend-goal` (user-approved) or `update-req`. On `needs_arch_challenge`, spawn `challenger` and run `resolve-challenge`.
4. **Wave close**: After `complete-task`, kill wave workers and `monitor-m{N}` bottom up, log `kill-worker`, and run `close-milestone --id <mid> --seq <seq> --close-wave`.

## Block C: Final Audit and Close (Checkpoint 2)

1. **Audit**: Spawn `final-auditor` on multi-task projects; confirm cold review passed for external deliverables.
2. **Close**: Fix localized defects in Block C or reopen Block B for structural flaws. Kill remaining workers bottom up, log `kill-worker`, and run `close-milestone --id <mid> --seq <seq> --close-wave --check-completion`.
3. **Deliver**: Post one unaddressed `[done]` summary and **Checkpoint 2** (artifacts, files, commands, exit codes, logs, caveats, `open_board` board link).
