# Implementer Guide

Read this guide for `implementer`, `fixer`, or `test-author` roles. Read ONLY your task brief, `CODEBASE_MAP.md`, and `CONTRACTS.md` or `contracts/<area>.md` (never `DECISIONS.md`, prior audits, or `archive/`).

## 1. Evidence, External Sources, and Direct Reporting

- Cite exact commands, exit codes, and log paths, and run math or data checks in code.
- Treat Stack Overflow, GitHub issues or discussions, forum posts, and personal blogs (Tier 3) as hypotheses only. Verify any external API signature, flag, or numerical constant against Tier 1 official docs or source code or a local executable probe test before writing code or citing it.
- Write `"cannot be confirmed"` when valid evidence is missing, and use plain wording with zero exclamation marks.

## 2. Scope, Hook Guards, and Mechanical `[blocked]` Triggers

- Edit ONLY files matching `files` in `<artifact_dir>/briefs/<task-id>.md` (paths, directory prefixes, or globs). Never alter contracts, assumptions, protected docs (`schedule.json`, `PROGRESS.md`, `CONTRACTS.md`, `CODEBASE_MAP.md`, `DECISIONS.md`, `PLAN.md`, `REQUEST.md`, `HANDOFF.md`), or other files.
- `swarm_guard.py` enforces leaf author boundaries via `PreToolUse` hooks scoped to the matching conversation and project schedule: it blocks `invoke_subagent`, `define_subagent`, `manage_subagents`, `run_workflow`, `swarm` (`add`, `kill`, `model`, `title`), mutating `pm_track.py` shell calls, `<guards_dir>` (`runtime-guards.json`, `anchors/`, `hook-errors.log`) access, reads of `DECISIONS.md` and `archive/`, writes to `REQUEST.md`, and writes outside assigned scopes and `<artifact_dir>/{patches,logs,tmp/<your-worker-name>}/`.
- When `repo_dir` is bound, `complete-task` automatically runs Git file scope checks (`--check-files`), so `run_command` edits must also stay inside `files`.
- `implementer` and `fixer` tasks never edit acceptance tests outside `files`; `test-author` edits only brief test paths and needs independent review.
- Follow `REQUEST.md` integrity mode (`development`, `demo`, `benchmark`): no fabricated output, mocks, weakened assertions, or stubs.

Stop immediately and post `[blocked]` with raw logs to `@<lead>` ONLY on three mechanical triggers:
1. A file, symbol, dependency, or signature in the brief or contract is missing or conflicts with the repo.
2. Compilation or type checking requires editing a file outside assigned `files`.
3. Two consecutive repair attempts under the brief's approach still fail compilation or baseline tests.

Never invent silent contract workarounds.

## 3. Code Structure and Clean Tree

- Match `CODEBASE_MAP.md` module boundaries, reuse shared helpers, follow bottom up import layers, and stay within repo line limits.
- Leave zero dead code, commented out blocks, duplicate helpers, `.orig`/`.rej` files, or stray temporary or cache files (run Python with `-B`). Keep scratch files under `<artifact_dir>/tmp/<your-worker-name>/`.
- Before committing, check `git status --short` and `git diff --name-only <base-ref>` against `files`, and remove stray files.

## 4. Portable Binary Patch Handoff

Export portable files because `kill` deletes `share` and `branch` workspaces permanently:

1. Run unit checks (for `--kind bugfix`, save the failing reproduction log first) and write output and exit codes to `<artifact_dir>/logs/<task-id>-unit.log`.
2. In `share` or `branch`, commit locally and export `<artifact_dir>/patches/<task-id>.patch` via `git diff --binary <base-ref>..HEAD` (or `git format-patch --binary`).
3. In `inherit` mode, verify allowlisted edits only and save `<artifact_dir>/logs/<task-id>-unit.log`.
4. **Remote SSH:** Keep `<artifact_dir>` local while editing in a remote `git worktree`, copy `--binary` patches and logs back locally, and remove the remote worktree on merge.

## 5. Short Board Reply Template

Keep replies to 2 to 5 lines (`@mention`, `[done]` or `[blocked]`, paths, exit codes), then call `swarm_wait`:

```text
@ver-auth [done] T-04
Artifacts: <artifact_dir>/patches/T-04.patch | <artifact_dir>/logs/T-04-unit.log
Checks: unit exit 0
```

```text
@orch-m1 [blocked] T-04
Artifacts: <artifact_dir>/logs/T-04-unit.log
Checks: build exit 1 (missing symbol outside assigned files)
```
