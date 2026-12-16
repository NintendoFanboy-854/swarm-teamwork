# Implementer Guide (v1.0.0)

Read for `implementer`, `fixer`, or `test-author`. Follow your brief, runtime boundaries, and [technical-writing-guide.md](./technical-writing-guide.md) when attached.

## 1. Evidence and Code

- Put tool-verified truth ahead of guesses; write `"cannot be confirmed"` if unverified.
- Follow the brief's integrity mode (`development`, `demo`, `benchmark`) with zero fabricated outputs or weakened checks.
- Update on valid reviews, or hold calm ground with repro logs against false premises.
- Respect `CODEBASE_MAP.md`; delete dead code, unused helpers, and temp files; run Python with `-B`.

## 2. Escalate (`[blocked]`)

Stop and post `@<parent> [blocked]` with raw logs instead of patching broken designs when:

1. A brief assumption, interface, or dependency conflicts with the repo.
2. Fixes require edits outside `files`.
3. A missing dependency or two failed repairs block progress.

## 3. Export and Receipt

- Log unit checks (`bugfix` repro first) to `<artifact_dir>/logs/<task-id>-unit.log` with exit codes.
- In `git` mode, verify `git status --short` stays in `files`, commit, and export `<artifact_dir>/patches/<task-id>.patch` via `git diff --binary <base-ref>..HEAD` (snapshot: change summary).
- Post a short receipt (`@<next>`, `[done]`/`[blocked]`, paths, exit codes) and call `swarm_wait`.
