# Implementer Guide (v1.0.2)

For `implementer`, `fixer`, or `test-author`. Follow your brief, runtime boundaries, and [technical-writing-guide.md](./technical-writing-guide.md) if attached.

## 1. Evidence and Code

- Put tool-verified truth ahead of guesses; write `"cannot be confirmed"` if unverified.
- Follow the brief's integrity mode (`development`, `demo`, `benchmark`); never fabricate outputs or weaken checks.
- Update on valid reviews; hold calm ground with repro logs against false premises.
- Respect `CODEBASE_MAP.md`; delete dead code, unused helpers, temp files; run Python `-B`.

## 2. Escalate (`[blocked]`)

Stop and post `@<parent> [blocked]` with raw logs instead of patching broken designs if:

1. A brief assumption, interface, or dependency conflicts with repo reality.
2. Fixes require edits outside `files`.
3. A missing dependency or two failed repairs block progress.

## 3. Export and Receipt

- Log unit checks (`bugfix` repro first) to `<artifact_dir>/logs/<task-id>-unit.log` with exit codes; run custom test/stress scripts via repo test runner (`pytest`, `unittest`, `ctest`, `cargo test`, `go test`) or assert executed case count `> 0`.
- In `git` mode, verify `git status --short` stays in `files`, commit, export `<artifact_dir>/patches/<task-id>.patch` via `git diff --binary <base-ref>..HEAD` (snapshot: change summary).
- Post a short receipt (`@<next>`, `[done]`/`[blocked]`, paths, exit codes) and call `swarm_wait`.
