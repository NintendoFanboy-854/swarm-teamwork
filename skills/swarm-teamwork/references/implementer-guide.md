# Implementer Guide (v1.1.0)

For `implementer`, `fixer`, `test-author`. Follow brief, guards, [technical-writing-guide.md](./technical-writing-guide.md) if attached.

## 1. Evidence and Code

- Verify via tools; write `"cannot be confirmed"` if unverified.
- Match integrity mode (`development`, `demo`, `benchmark`); never fake outputs or weaken checks.
- Fix valid reviews; counter false premises calmly via repro logs.
- Follow `CODEBASE_MAP.md`; drop dead code, unused helpers, temp files; run Python `-B`.

## 2. Escalate (`[blocked]`)

Stop, post `@<parent> [blocked]` + logs (never patch broken designs) if:

1. Brief assumptions/interfaces/deps conflict with repo.
2. Fixes edit outside `files`.
3. A missing dep or two failed repairs block work.

## 3. Export and Receipt

- Log unit checks (`bugfix` repro first) + exit codes to `<artifact_dir>/logs/<task-id>-unit.log`; custom test/stress scripts use runner (`pytest`/`unittest`/`ctest`/`cargo test`/`go test`) or assert cases `> 0`.
- `git`: keep `git status --short` in `files`, commit, export `<artifact_dir>/patches/<task-id>.patch` (`git diff --binary <base-ref>..HEAD`; snapshot: summary).
- Receipt (`@<next>`, `[done]`/`[blocked]`, paths, exit codes), then `swarm_wait`.
