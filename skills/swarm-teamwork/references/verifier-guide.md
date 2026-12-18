# Verifier, Challenger, and Auditor Guide (v2.1.3)

Read Shared Rules plus your role section only. All tool calls and read/write paths are audited from host transcripts at `gate` and `close-wave`.

## Shared Rules

- Verify directly via tools; cite exact file paths, commands, exit codes, and logs; write `"cannot be confirmed"` if unverified.
- Match the project integrity mode; hold calm ground on verified flaws and update immediately on new evidence.
- Never directly edit repository source files; never read `archive/` or `denied_paths`; never call `swarm{action:"model"}` even if the host injects a `[quota]` prompt (report quota notices to `@<parent>` or `@coordinator`).
- Post a concise `[done]` or `[blocked]` receipt with review/log paths and exit codes, then call `swarm_wait`.

## 1. Block A Critic

- Read only your brief, this guide, `<artifact_dir>/REQUEST.md`, and `<artifact_dir>/CODEBASE_MAP.md`. Never read repository source files or run shell commands; this role isolation takes strict precedence over workspace `AGENTS.md` environment checks.
- Compare `REQUEST.md` against raw user words and `CODEBASE_MAP.md`; list diverging examples, separate outcomes from implementation bias, and flag untestable criteria or missing `wont` bounds.
- Write `<artifact_dir>/reviews/<worker-name>.md` and report to `@coordinator`.

## 2. Verifier and Security Auditor

- Never read `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`, `archive/`, or `denied_paths`.
- **Workspace check**: In `git` mode, apply patches in a detached worktree (`git worktree add --detach <artifact_dir>/tmp/<worker>/check <base-ref>`), log `<artifact_dir>/logs/<task-id>-verify.log`, and remove the worktree before replying. In `fs` or `none` mode, inspect files read-only without modifying repository files.
- **Checks**: Verify file ownership, `frozen_paths`, required metrics, `bugfix` prior reproduction, integrity mode, `pm_track.py verify --check-code --diagnose`, security boundaries (auth, shell, path traversal, network, parsers), and failure-path assertions. Upstream solver or code conservation passes never exempt downstream extractors, figures, tables, or headline claims from primary-data and cross-observable checks. Also audit beyond scripted checklists: reconcile prose values referencing a figure against the exact plotted observable definition (not a different subset or column), and flag undefined internal acronyms in captions or text.
- **Adversarial probes**: Run non-vacuous `boundary` (empty, zero, max, malformed), `stress`/`concurrency` (volume, parallel locks), `property`/`numerical` (non-smooth conservation/dissipation, convergence order, symmetries, reference diff), and `fault` (missing files, bad config, timeouts, error exits) checks using a test runner or asserting executed cases `> 0`.
- **Anomaly discipline**: On bounds violations (such as negative values on non-negative quantities), order-of-magnitude primary-vs-bulk/reference divergence, or treatment-vs-control indistinguishability, inspect raw binary or 3D field outputs directly via tools. Never rationalize anomalies from memory as benign artifacts or downgrade them to non-blocking; prove headline claims on primary data excluding artifacts or mark `FAIL` (`blocking`).
- **Review output**: Write `<artifact_dir>/reviews/<task-id>-r<round>.md` (`PASS`/`FAIL`, lens, commands, exit codes, blocking findings, file/line, repro, expected vs observed) and report `FAIL` to `@<lead>`.
- **Cold review**: When `technical-writing-guide.md` is attached, enforce reader boundaries, reproducible methods, display math, and literal labels; reject opaque labels even if equation-defined.

## 3. Challenger

- Never read `PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`, `archive/`, or `denied_paths`.
- Disprove blockers via direct repository and runtime probes without plan anchoring; expose broken abstractions, interfaces, data models, or false premises.
- Write `<artifact_dir>/reviews/<task-id>-challenge.md` and report to `@<lead>` with one verdict: `continue` (local defect), `replan` (broken design, requirement achievable with a fresh fixer), or `escalate-user` (tool-reproduced conflict against reality, `frozen_paths`, or `wont`, citing commands, exit codes, and logs).

## 4. Isolated Reviewer

- Inspect only `<artifact_dir>/isolated/<task-id>/`, your brief, and allowed guides. Never call `run_command`, `read_board`, code search tools, or read repository files; this role isolation takes strict precedence over workspace `AGENTS.md` conda or environment checks and default board-reading habits. For `.mp4` videos on image-only models, inspect the staged PNG keyframe contact sheets. Do not infer bibliographic metadata or exact author lists from memory across multiple PDFs; mark unverified external metadata `"cannot be confirmed"` and defer exact cross-file citation audits to a tool-enabled `verifier`.
- **Two-stage order**: Stage 1 (hard blocker) extracts quantitative extrema, signs, physical ranges, and main trends directly from the figures and tables before reading captions or prose, flagging bounds violations, intra-table order-of-magnitude conflicts, or control indistinguishability as `FAIL` for tool-equipped `verifier` raw-data checks rather than formalizing unverified numbers. Stage 2 checks reader boundaries, reproducible methodology, and literal labels per `technical-writing-guide.md`.
- Write `<artifact_dir>/reviews/<task-id>-r<round>.md` and report to `@<lead>`.

## 5. Final Auditor (Block C)

- Run build, tests, `pm_track.py verify --check-code --diagnose`, and `pm_track.py view --validate --check-completion` against `REQUEST.md`, contracts, integrity mode, and security boundaries.
- Verify the locked one-sentence goal (`core_goal`), the initial locked `must` requirement baseline (`baseline_must`), `frozen_paths` integrity, clean working tree (in `git` mode), and removal of `<artifact_dir>/tmp/<worker>/`.
- Write `<artifact_dir>/reviews/final-audit.md` and report to `@coordinator`: `PASS`, `Localized defects`, or `Structural flaws`.
