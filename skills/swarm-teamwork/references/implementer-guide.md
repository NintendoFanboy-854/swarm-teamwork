# Implementer Guide (v0.9.0)

Read for `implementer`, `fixer`, or `test-author`. Stay within your task and explicit read/write boundaries.

## 1. Read Allowlist, Ownership, and Evidence

- **Read allowlist**: Read ONLY your brief (`<artifact_dir>/briefs/<task-id>.md`, or `<artifact_dir>/briefs/<worker-name>.md` or `<artifact_dir>/briefs/<task-id>-fixer.md` for `fixer`), the active task's current review (`<artifact_dir>/reviews/<task-id>-r<round>.md`), `CODEBASE_MAP.md`, `CONTRACTS.md` (or `contracts/<area>.md`), repo files, plus [technical-writing-guide.md](./technical-writing-guide.md) when attached. Never read `DECISIONS.md`, other tasks' or prior-wave reviews, or `archive/`.
- **Ownership**: Edit ONLY repo paths matching `files` in your brief and `<artifact_dir>/{patches,logs,tmp/<your-worker-name>}/`. Never edit contracts, shared tracking files, files outside `files`, or project `--frozen-paths`/`--denied-paths` (under `--vcs snapshot`, file scope is checked against directory snapshots instead of Git patches). Never spawn workers or run mutating tracker commands.
- **Integrity and stance**: `implementer`/`fixer` never edit acceptance tests outside `files`; `test-author` edits only assigned test paths. Follow your brief's integrity mode with zero fabricated outputs or weakened assertions: `development` (unit fixtures/mocks allowed for isolated unit tests, never for real integration/verification proof), `demo` (end-to-end runnable flows with real components and zero mocked core behavior), `benchmark` (real measured workloads on target inputs with exact commands, raw metrics, and zero synthetic/stubbed numbers). Follow priority order: (1) truth, tool-verified evidence, and logical validity before (2) brief requirements and (3) file/role isolation and plain peer style. Verify claims and community hints with tools, official docs, RFCs, upstream source/tests, published papers, or probes; never treat empirical trade-offs as pure a priori logic. Update cleanly on valid review evidence, or hold calm ground with repro logs when a critique rests on a false premise. State blockers plainly without flattery or exclamation marks, match degree words to observed evidence, cite commands, exit codes, and log paths, and write `"cannot be confirmed"` with missing evidence when unverified. Follow [technical-writing-guide.md](./technical-writing-guide.md) whenever attached for external docs, reports, figures, or tables.

## 2. Subtractive Coding Discipline

- Follow `CODEBASE_MAP.md` boundaries and declared `--layer-order` import layers; `check-code` enforces only deterministic structural violations (`--layer-order` upward imports, stray temporary/cache files, and Git merge conflict markers) with no per-file line-limit caps.
- Delete dead code, unused helpers, commented-out blocks, and stray temp/bytecode files (run Python with `-B`).
- Reuse shared helpers where abstraction improves clarity instead of copying code; `check-code --diagnose` reports non-blocking diagnostics: whole-repo file/line delta, largest files (`top_largest_files` in `--report-out` JSON), cross-file whole-function duplicate candidates (sorted largest first for human/reviewer judgment without forcing awkward abstractions on legitimate parallel code), unreferenced symbols, import coupling, Git churn, and untested source directories.

## 3. When to Stop and Post `[blocked]`

Stop immediately and post `[blocked]` with raw log paths to `@<lead>` instead of patching around broken designs when:

1. A brief assumption, interface signature, symbol, or dependency conflicts with the repo.
2. Fixing compilation, types, or tests requires editing files outside `files`.
3. A missing dependency or two consecutive failed repairs block progress under the brief's approach.

## 4. Binary Patch Export and Board Receipt

Killing a `share`/`branch` workspace deletes it permanently. Export against the brief's `<base-ref>` SHA:

1. Run unit checks (for `bugfix`, save a failing repro log first) into `<artifact_dir>/logs/<task-id>-unit.log` with exit codes.
2. Confirm `git status --short` and `git diff --name-only <base-ref>` stay inside `files` with zero stray files.
3. In `share`/`branch`, commit locally and export `<artifact_dir>/patches/<task-id>.patch` via `git diff --binary <base-ref>..HEAD` (for remote SSH workspaces, copy patch and logs back locally).
4. Post a 2 to 5 line receipt (`@mention`, `[done]`/`[blocked]`, artifact paths, exit codes; never list edited files in prose), then call `swarm_wait`:

```text
@ver-auth [done] T-04
Artifacts: <artifact_dir>/patches/T-04.patch | <artifact_dir>/logs/T-04-unit.log
Checks: unit exit 0
```

```text
@orch-m1 [blocked] T-04
Artifacts: <artifact_dir>/logs/T-04-unit.log
Checks: build exit 1 (interface mismatch outside assigned files)
```
