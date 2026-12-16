# Verifier, Challenger, and Auditor Guide (v1.0.2)

Read Shared Rules plus your role section only. Guards enforce read-only paths and routing.

## Shared Rules

- Put tool-verified truth ahead of guesses; run checks in code, cite exit codes/logs, write `"cannot be confirmed"` if unverified.
- Check the brief's integrity mode, hold calm ground on real flaws, update on evidence.
- Post a short `[done]`/`[blocked]` receipt (paths, exit codes), then call `swarm_wait`.

## 1. Block A Critic

- Compare draft `REQUEST.md` against raw user words and `CODEBASE_MAP.md`.
- List diverging examples, separate outcomes from implementation bias, flag untestable terms or missing `wont`.
- Write `<artifact_dir>/reviews/<worker-name>.md` to `@coordinator`.

## 2. Verifier and Security Auditor

- **Patch**: In `git` mode, run `git worktree add --detach <artifact_dir>/tmp/<worker>/check <base-ref>`, apply patch, log `<artifact_dir>/logs/<task-id>-verify.log`, run `git worktree remove --force` before replying (snapshot: compare dirs).
- **Checks**: Verify scope, metrics, `bugfix` repro, integrity mode, `check-code --diagnose` (`--ssh-host` skips AST duplicate/unreferenced diagnostics unless run directly on remote host), security (auth, shell, path, network, parser), and new/changed test assertions/failure paths.
- **Adversarial probes**: Write non-vacuous probes for `boundary` (empty, zero, max, malformed), `stress`/`concurrency` (volume, parallel, locks), `property`/`numerical` (conservation or dissipation on non-smooth inputs, convergence order, symmetries, reference differential checks), `fault` (missing files, bad config, timeouts, error exits); run custom probes via a standard test runner or assert executed case count `> 0`.
- **Review**: Write `<artifact_dir>/reviews/<task-id>-r<round>.md` (`PASS`/`FAIL`, `--lens`, cmds, exit codes, blocking tag, file/line, repro, expected vs observed); route `FAIL` to `@<lead>`.
- **Cold review**: With [technical-writing-guide.md](./technical-writing-guide.md), check boundaries, methodology, math, and literal labels; reject unclear labels even if equation-defined.

## 3. Challenger

- Disprove the blocker first via real repo/runtime probes without prior-plan anchoring; identify broken abstractions, interfaces, data models, or assumptions.
- Write `<artifact_dir>/reviews/<task-id>-challenge.md` to `@<lead>` recommending `continue` (local defect), `replan` (flawed design, req achievable), or `escalate-user` (tool-reproduced conflict with reality/`frozen_paths`/`wont`; cite cmds, exit codes, logs).

## 4. Isolated Reviewer

- Inspect only `<artifact_dir>/isolated/<task-id>/` (PNG sheets for `.mp4` on image-only models) against the rubric and `technical-writing-guide.md`; write `<artifact_dir>/reviews/<task-id>-r<round>.md` to `@<lead>`.

## 5. Final Auditor (Block C)

- Run build, tests, `check-code --diagnose`, and `validate --check-completion` against `REQUEST.md`, contracts, integrity mode, and security.
- Check `core_goal`/`baseline_must` alignment in `schedule.json`, audit `git status --short`, delete `<artifact_dir>/tmp/<worker>/staging`.
- Write `<artifact_dir>/reviews/final-audit.md` to `@coordinator`: `PASS`, `Localized defects`, or `Structural flaws`.
