# Implementer Playbook

Read this single playbook when assigned an `implementer`, `fixer`, or `test-author` role. Read only your task brief and `CONTRACTS.md` (not full `DECISIONS.md`, prior audits, or `archive/`) so stale context never biases your edits.

## 1. Evidence and Direct Reporting

- Ground every technical claim in exact commands run, exit codes, and observed output or log paths so verifiers can reproduce results directly.
- Run all math, metrics, and data checks through executable code because mental arithmetic introduces silent errors.
- If a requirement or external detail lacks verifiable evidence, write `"cannot be confirmed"` and name the missing evidence instead of guessing.
- Use plain direct wording in code comments, commit messages, and notes, with zero exclamation marks.

## 2. Exclusive Ownership, `test-author` Scope, and Integrity

- Edit ONLY files matching the assigned `files` scope in your task brief (`<artifact_dir>/briefs/<task-id>.md`) so parallel edits never collide. Scope entries in `--files` may be exact file paths, directory prefixes (`shaders`), or glob patterns (`assets/models/*`).
- Never edit `schedule.json`, `PROGRESS.md`, `CONTRACTS.md`, or files owned by other workers.
- **Ordinary `implementer` and `fixer` tasks:** Never edit external acceptance test oracles outside your assigned `files` so verification stays independent.
- **`test-author` tasks:** Tasks explicitly scoped to write or repair tests own those exact test paths listed in your task brief. Those test edits still require independent review by a separate verifier so weak or broken assertions cannot pass unchecked.
- Never spawn child workers (`swarm{action:"add"}` is forbidden for leaf roles) so the worker tree stays under lead control.
- Follow the active integrity mode in `REQUEST.md` (`development`, `demo`, or `benchmark`). Never fabricate test output, mock passing checks, weaken assertions, or leave stub implementations.

## 3. Strict Scratch Boundary and Clean Working Tree Check

Put all temporary scripts, debug probes, screenshots, and disposable spike code strictly inside `<artifact_dir>/tmp/<your-worker-name>/` so throwaway files never enter target repo commits. Never create temporary scripts, debug logs, backup copies, `.orig` or `.rej` files, or throwaway code inside the target repository.

Before committing or handing off, verify the target repository working copy:

1. Run `git status --short` and `git diff --name-only <base-ref>`, using the exact `<base-ref>` commit SHA stated in your task brief.
2. Confirm every modified or untracked path stays inside your assigned `files` allowlist.
3. Delete any unintended or temporary file before staging your commit.

## 4. Portable Patch Handoff and Remote SSH Worktree Mode

Export portable handoff artifacts on disk because direct reads inside another worker's `share` or `branch` workspace are not portable, and `kill` deletes those workspaces permanently:

1. Run your unit checks and save raw output plus exit code to `<artifact_dir>/logs/<task-id>-unit.log`.
2. In `workspace: "share"` or `"branch"`, commit verified edits locally and export `<artifact_dir>/patches/<task-id>.patch` using the exact `<base-ref>` commit SHA stated in your task brief. Run `git diff --binary <base-ref>..HEAD` or `git format-patch --binary` so binary file edits are preserved.
3. In sequential `workspace: "inherit"` mode, confirm only allowlisted edits exist and save `<artifact_dir>/logs/<task-id>-unit.log`.
4. **Remote SSH host mode:** Keep `<artifact_dir>` (`briefs/`, `CONTRACTS.md`, `patches/`, `logs/`) on the local machine while remote `git worktree` edits and builds run over SSH (`git worktree add <worktree-path> -b <branch>`). Export `--binary` patches and raw logs from the remote host, pull them back to local `<artifact_dir>/patches/` and `<artifact_dir>/logs/`, and remove the remote worktree on merge.

## 5. Hard Board Receipt Template

Keep board receipts to 2 to 3 lines because every woken worker reads all missed board posts. Do NOT paste bulleted change lists, file trees, or diff summaries on the shared board; keep full details in your patch and log files on disk.

Post ONLY `@mention`, `[done]` or `[blocked]`, artifact paths, and command exit codes addressing the next actor (`@<verifier>` or `@<lead>`), then call `swarm_wait`:

```text
@ver-auth [done] T-04
Artifacts: <artifact_dir>/patches/T-04.patch | <artifact_dir>/logs/T-04-unit.log
Checks: unit exit 0
```

When blocked, use `[blocked]` with the log or blocker note path and failing exit code:

```text
@orch-m1 [blocked] T-04
Artifacts: <artifact_dir>/logs/T-04-unit.log
Checks: unit exit 1
```
