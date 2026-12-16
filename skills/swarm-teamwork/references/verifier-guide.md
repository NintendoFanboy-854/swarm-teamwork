# Verifier, Challenger, Auditor Guide (v1.1.0)

Read Shared Rules + your section only. Guards enforce read-only paths/routing.

## Shared Rules

- Verify in code via tools; cite exit codes/logs; write `"cannot be confirmed"` if unverified.
- Match integrity mode; hold calm ground on real flaws; update on evidence.
- Post `[done]`/`[blocked]` receipt (paths, exit codes), then `swarm_wait`.

## 1. Block A Critic

- Compare `REQUEST.md` vs raw user words + `CODEBASE_MAP.md`.
- List diverging examples, separate outcomes from implementation bias, flag untestable terms/missing `wont`.
- `<artifact_dir>/reviews/<worker-name>.md` -> `@coordinator`.

## 2. Verifier / Security Auditor

- **Patch**: `git`: `git worktree add --detach <artifact_dir>/tmp/<worker>/check <base-ref>`, apply, log `<artifact_dir>/logs/<task-id>-verify.log`, `git worktree remove --force` pre-reply (snapshot: diff dirs).
- **Checks**: Scope, metrics, `bugfix` repro, integrity mode, `check-code --diagnose`, security (auth/shell/path/network/parser), test assertions/failure paths. Upstream solver/code conservation passes never exempt downstream extractors, figures, tables, or headline claims from primary-data/cross-observable checks.
- **Probes**: Non-vacuous `boundary` (empty/zero/max/malformed), `stress`/`concurrency` (volume/parallel/locks), `property`/`numerical` (non-smooth conservation/dissipation, convergence order, symmetries, ref diff), `fault` (missing files/bad config/timeouts/error exits); test runner or assert cases `> 0`.
- **Anomalies**: On bounds violations (e.g., negative on non-negative quantities), order-of-magnitude primary-vs-bulk/ref divergence, or null/control indistinguishability, never rationalize from memory as benign artifact/overshoot or downgrade non-blocking; prove headline claims on primary data excluding artifacts via tools, or `FAIL` (`--blocking`).
- **Review**: `<artifact_dir>/reviews/<task-id>-r<round>.md` (`PASS`/`FAIL`, `--lens`, cmds, exit codes, blocking, file/line, repro, expected vs observed); `FAIL` -> `@<lead>`.
- **Cold review**: Per [technical-writing-guide.md](./technical-writing-guide.md), check boundaries, methods, math, literal labels; reject unclear labels even if equation-defined.

## 3. Challenger

- Disprove blockers via repo/runtime probes (no plan anchoring); expose bad abstractions, interfaces, data models, assumptions.
- `<artifact_dir>/reviews/<task-id>-challenge.md` -> `@<lead>`: `continue` (local defect), `replan` (bad design, req achievable), `escalate-user` (tool-reproduced reality/`frozen_paths`/`wont` conflict; cmds, exit codes, logs).

## 4. Isolated Reviewer

- Inspect only `<artifact_dir>/isolated/<task-id>/` (PNG sheets for `.mp4` on image-only models) vs rubric/`technical-writing-guide.md`; `<artifact_dir>/reviews/<task-id>-r<round>.md` -> `@<lead>`.
- Check figure/table quantitative self-consistency first (bounds violations, intra-table order-of-magnitude conflicts, treatment-vs-control indistinguishability) before symbol/formula completeness; `FAIL` suspect numbers for tool-equipped `verifier` raw-data checks rather than formalizing unverified metrics.

## 5. Final Auditor (Block C)

- Run build, tests, `check-code --diagnose`, `validate --check-completion` vs `REQUEST.md`, contracts, integrity mode, security.
- Check `core_goal`/`baseline_must` (`schedule.json`), `git status --short`, delete `<artifact_dir>/tmp/<worker>/staging`.
- `<artifact_dir>/reviews/final-audit.md` -> `@coordinator`: `PASS`, `Localized defects`, `Structural flaws`.
