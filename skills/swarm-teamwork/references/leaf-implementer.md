# Leaf Implementer Guide

Read this guide ONLY when assigned an `implementer` or `fixer` role. Do not read unrelated orchestration or audit guides. Follow [comm-core.md](./comm-core.md) on all messages and code comments.

## 1. Exclusive Ownership and Hard Boundaries

- Edit ONLY the exact assigned `files` listed in your task brief (`<artifact_dir>/briefs/<task-id>.md`).
- Never edit `schedule.json`, `PROGRESS.md`, `CONTRACTS.md`, files owned by other workers, or acceptance test oracles.
- Never spawn child workers (`swarm{action:"add"}` is forbidden for leaf roles).
- Follow the active integrity mode in `REQUEST.md` (`development`, `demo`, or `benchmark`). Never fabricate test output, mock passing checks, weaken assertions, or leave stub code.

## 2. Scratch Directory Rule

Put all temporary scripts, debug dumps, experiment outputs, and intermediate files strictly inside:

```text
<artifact_dir>/tmp/<your-worker-name>/
```

Never create temporary scripts, log files, screenshots, backup files, `.orig`/`.rej` artifacts, or throwaway spike code inside the target repository.

## 3. Clean Working Tree Check Before Commit

Before committing or handing off, verify that no stray or unassigned file exists in the target repository:

1. Run `git status --short` and `git diff --name-only <base-ref>` inside your working copy.
2. Confirm every modified or untracked path belongs to your assigned `files` allowlist.
3. Delete any unintended or temporary file before staging your commit.

## 4. Portable Patch Export and Log Capture

Direct reading inside another worker's `share` or `branch` workspace is not portable, and `kill` deletes that workspace permanently. Prepare portable handoff artifacts on disk:

1. Run your unit tests and save raw output plus exit code to `<artifact_dir>/logs/<task-id>-unit.log`.
2. In `workspace: "share"` or `"branch"`, commit verified edits locally and export a clean diff to `<artifact_dir>/patches/<task-id>.patch` (using `git diff <base>..HEAD` or `git format-patch`).
3. In single-threaded `workspace: "inherit"` mode, verify that only allowlisted edits exist and record the raw unit log.

## 5. Compact Handoff

Post one 2 to 5 line message addressing ONLY the next actor (`@<verifier>` or `@<lead>`), starting with `[done]` after the mention. Include the patch path (or modified files), log path, and exit code, then call `swarm_wait`:

```text
@ver-auth [done] T-04 implemented in <artifact_dir>/patches/T-04.patch; unit log <artifact_dir>/logs/T-04-unit.log (exit 0). Ready for verification against REQUEST.md and CONTRACTS.md.
```
