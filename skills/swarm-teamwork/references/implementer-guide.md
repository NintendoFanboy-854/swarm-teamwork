# Implementer Guide (v2.1.2)

For `implementer`, `fixer`, and `test-author`. Follow your brief, ownership boundaries, and `technical-writing-guide.md` when attached.

## 1. Evidence, Scope, and Quota Discipline

- Verify every claim in code and tests via tools; write `"cannot be confirmed"` if unverified.
- Match the project integrity mode (`development`, `demo`, or `benchmark`); never fabricate metrics, mock away core paths in `demo`/`benchmark`, or weaken assertions.
- Edit only owned task `files` inside the repository; never touch `frozen_paths`, `denied_paths`, `archive/`, `isolated/`, or blind governance files (`PLAN.md`, `DECISIONS.md`, `PROGRESS.md`, `HANDOFF.md`, `schedule.json`). Host transcript tool calls and filesystem/frozen hashes are audited at `gate`.
- Follow `CODEBASE_MAP.md` and `CONTRACTS.md`; delete dead code, unused helpers, and temporary files; invoke Python with `-B`.
- Fix valid review defects; verify every reviewer claim (including from cold reviews) against primary source files and data before overwriting verified artifacts, and counter false premises calmly with reproduced command logs.
- Never call `swarm{action:"model"}` yourself, even if the host injects a `[quota]` prompt. Report quota warnings to `@<parent>` or `@coordinator` and wait.

## 2. Escalate (`[blocked]`)

Stop and post `@<parent> [blocked]` with exact logs (never patch around broken designs) when:

1. Brief assumptions, interfaces, or dependencies conflict with repository or runtime reality.
2. Fixing the task requires editing files outside owned `files` or inside `frozen_paths`.
3. A missing dependency or two failed repair rounds block progress.

## 3. Logs, Export, and Receipt

- Write unit and reproduction logs (`bugfix` failing reproduction before the fix) with exit codes to `<artifact_dir>/logs/<task-id>-unit.log`; custom test or stress scripts must use a standard test runner or assert executed cases `> 0` (vacuous zero-case runs fail `verify`).
- In `git` mode, keep changes within `files`, commit cleanly, and export `<artifact_dir>/patches/<task-id>.patch` (`git diff --binary <base-ref>..HEAD`). In `fs` or `none` mode, keep modified files strictly within owned `files` and `code_roots`.
- Post a short board receipt (`@<parent>`, `[done]` or `[blocked]`, changed paths, log paths, exit codes), then call `swarm_wait`.
