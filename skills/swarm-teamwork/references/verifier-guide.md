# Verifier, Challenger, and Auditor Guide (v1.0.0)

Read Shared Rules plus your role section only. Guards enforce read-only paths and routing.

## Shared Rules

- Put tool-verified truth ahead of guesses; run checks in code, cite exit codes and logs, and write `"cannot be confirmed"` if unverified.
- Check against the brief's integrity mode, hold calm ground on real flaws, and update on evidence.
- Post a short `[done]`/`[blocked]` receipt with paths and exit codes, then call `swarm_wait`.

## 1. Block A Critic

- Compare draft `REQUEST.md` against raw user words and `CODEBASE_MAP.md`.
- List diverging examples, separate outcomes from implementation bias, and flag untestable adjectives or missing `wont` items.
- Write `<artifact_dir>/reviews/<worker-name>.md` to `@coordinator`.

## 2. Verifier and Security Auditor

- **Patch**: In `git` mode, use `git worktree add --detach <artifact_dir>/tmp/<worker>/check <base-ref>`, apply patch, log to `<artifact_dir>/logs/<task-id>-verify.log`, and run `git worktree remove --force` before replying (snapshot: compare dirs).
- **Checks**: Verify scope, metrics, `bugfix` repro, integrity mode, `check-code --diagnose`, and security (auth, shell, path, network, parser); audit new/changed test assertions and failure paths.
- **Adversarial probes**: Write non-vacuous probes for `boundary` (empty, zero, max, malformed), `stress`/`concurrency` (volume, parallel, locks), `property`/`numerical` (invariants, tolerances, conservation, convergence), and `fault` (missing files, bad config, timeouts, error exits).
- **Review**: Write `<artifact_dir>/reviews/<task-id>-r<round>.md` (`PASS`/`FAIL`, `--lens`, cmds, exit codes, blocking tag, file/line, repro, expected vs observed). Route `FAIL` to `@<lead>`.
- **Cold review**: With [technical-writing-guide.md](./technical-writing-guide.md), check boundaries, methodology, math, and literal labels; reject unclear labels even if equation-defined.

## 3. Challenger

- Evaluate from first principles without prior-plan anchoring; identify broken abstractions, interfaces, data models, or assumptions.
- Write `<artifact_dir>/reviews/<task-id>-challenge.md` (`replan`/`continue` + evidence) to `@<lead>`.

## 4. Isolated Reviewer

- Inspect only `<artifact_dir>/isolated/<task-id>/` (PNG contact sheets for `.mp4` on image-only models) against the rubric and `technical-writing-guide.md`; write `<artifact_dir>/reviews/<task-id>-r<round>.md` to `@<lead>`.

## 5. Final Auditor (Block C)

- Run build, tests, `check-code --diagnose`, and `validate --check-completion` against `REQUEST.md`, contracts, integrity mode, and security.
- Check `core_goal`/`baseline_must` alignment in `schedule.json`, audit `git status --short`, and delete `<artifact_dir>/tmp/<worker>/staging`.
- Write `<artifact_dir>/reviews/final-audit.md` to `@coordinator`: `PASS`, `Localized defects`, or `Structural flaws`.
