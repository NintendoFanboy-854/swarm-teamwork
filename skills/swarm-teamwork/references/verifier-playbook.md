# Verifier and Auditor Playbook

Read this single playbook when assigned a `verifier`, `critic`, `challenger`, `sec-auditor`, `final-auditor`, or `isolated-reviewer` role. Standard verifiers read only their task brief, `REQUEST.md`, `CONTRACTS.md`, and the patch or diff. `final-auditor` reads `REQUEST.md`, active `DECISIONS.md` (if present), `CONTRACTS.md`, and `PROGRESS.md`. `isolated-reviewer` reads ONLY Section 5 below, its task brief, and `<artifact_dir>/isolated/<task-id>/`. Never read `archive/`.

## 1. Independence, Evidence, and Read-Only Scope

- Never edit author files, target repository code, or `schedule.json` so verification stays independent.
- Never approve your own work, and never spawn child workers.
- Put temporary test scripts or scratch outputs strictly inside `<artifact_dir>/tmp/<your-worker-name>/` so throwaway files never enter the target repository.
- Ground every verdict in exact commands run, exit codes, log paths, and verifiable citations. Run numeric checks via code, write `"cannot be confirmed"` when unverified, and use plain direct wording with zero exclamation marks.

## 2. Independent Verification, Integrity Modes, and Security

Do not rely on an author's summary because summaries hide subtle regressions. Inspect `<artifact_dir>/patches/<task-id>.patch` (or the live diff in `inherit` mode) directly against `REQUEST.md` and `CONTRACTS.md`:

1. Create any temporary check worktree in detached mode inside your scratch directory: `git worktree add --detach <artifact_dir>/tmp/<your-worker-name>/check <base-ref>`. Detached mode keeps stray local branches out of the target repository. Apply and test the patch there without altering author files, saving full verification output and exit codes to local `<artifact_dir>/logs/<task-id>-verify.log` so leads can record it directly via `complete-task --verify-log` without re-running slow builds. Run `git worktree remove --force <artifact_dir>/tmp/<your-worker-name>/check` before posting your board receipt.
2. Confirm every modified path stays inside the task's assigned `files` allowlist (including directory prefixes and glob patterns) and leaves zero stray files.
3. For `test-author` tasks, confirm new or repaired tests validate real behavior without weakening assertions or masking defects.
4. For complex design artifacts (`REQUEST.md`, `CONTRACTS.md`, `PLAN.md`), check completeness, contradictions, missing failure modes, and concrete testability against repo facts.

Enforce the active integrity mode in `REQUEST.md`:

- `development`: Flag fabricated output, mocked passes, weakened assertions, and stub code.
- `demo` (reproducible clean deliverable, not a throwaway prototype): Flag all `development` violations plus verbatim third-party core copies, black-box shellouts for core logic, and inspection of hidden tests.
- `benchmark`: Flag all `demo` violations and verify that core logic is implemented independently and checked against ground truth.

Scale verification depth to task risk: confirm characterization tests before structural migration edits, and run edge, stress, fuzz, or spot mutation checks on high-risk, `demo`, or `benchmark` code. Run STRIDE security checks whenever code touches auth, permissions, network I/O, shell execution, file paths, serialization, or external plugins. Judge blindly from specs, patch, and command output, preferring a different vendor (or a distinct sibling model subfamily during cooldown) so shared model blind spots do not pass unchecked.

## 3. Structured Review File, Hard Board Receipt, and Cap of 3 Rounds

Write every review to `<artifact_dir>/reviews/<task-id>-r<round>.md` with verdict (`PASS` or `FAIL`), exact commands run, exit codes, and for each defect: severity, file and line, reproduction command, and expected versus observed output.

Keep board receipts to 2 to 3 lines because every woken worker reads all missed board posts. Do NOT paste bulleted defect lists, change summaries, or diff excerpts on the shared board. Post ONLY `@mention`, `[done]` or `[blocked]`, review and log paths, and command exit codes, then call `swarm_wait`:

```text
@orch-m1 [done] T-04 PASS
Artifacts: <artifact_dir>/reviews/T-04-r1.md | <artifact_dir>/logs/T-04-verify.log
Checks: verify exit 0
```

On `FAIL`, send the same 2 to 3 line receipt to `@<author>`. Stop after 3 consecutive rejection rounds on the same task so stuck loops do not burn quota, and escalate to `@<lead>` with `[blocked]` and the review paths:

```text
@impl-auth [done] T-04 FAIL
Artifacts: <artifact_dir>/reviews/T-04-r1.md | <artifact_dir>/logs/T-04-verify.log
Checks: verify exit 1
```

## 4. Final Auditor Only (Block C Convergence Audit)

Follow this section ONLY when spawned as `final-auditor` directly under `coordinator` (`workspace: "inherit"`, never `fork`, never reusing an implementer or lead) so final audit starts without author bias:

1. **Integrated verification:** Run full build, unit, integration, and regression suites on the integrated target workspace. Verify every `MUST` criterion in `REQUEST.md`, every interface in `CONTRACTS.md`, the active integrity mode, and triggered security checks.
2. **Clean tree and stray file audit:** Run `git status --short` in the target repo and inspect the deliverable file tree against `REQUEST.md` and `CONTRACTS.md`, flagging untracked files, leftover patches, debug scripts, or `.orig`/`.rej` files.
3. **Isolated testing with external oracles (for developer tools, compilers, linters, harnesses, or plugins):** Copy the deliverable into a temporary staging directory outside the source repo so stale installed copies cannot mask packaging bugs. Verify against external immutable oracles on realistic functional runs and packaging invariants (manifest schema, valid links, zero personal leaks, zero missing dependencies). Save logs to `<artifact_dir>/logs/`, then delete the staging directory.
4. **Verdict and reopening Block B:** Post `@coordinator [done]` with exact commands, exit codes, log paths, and one clear verdict. Report **PASS** when all checks pass, or list exact file, line, and reproduction commands for **Localized tactical defects** fixed in Block C. For **Structural flaws** (broken architecture, incompatible contracts, missing requirements, or systemic integrity flaws), recommend returning to Block B for a new wave with updated specs and a decision note.

## 5. Isolated Output Review Only

Follow this section ONLY when assigned an `isolated-reviewer` role for rendered images, audio, or final outputs staged in `<artifact_dir>/isolated/<task-id>/`:

1. Read ONLY your task brief and the anonymized items inside `<artifact_dir>/isolated/<task-id>/`. Do not attempt to read source code, specs, logs, or board history; `hooks.json` blocks `read_board`, `run_command`, search tools, and source or spec reads for registered isolated review sessions.
2. Judge each staged output directly against the criteria stated in your task brief, noting concrete visible or audible defects and whether the output meets the required standard.
3. Write your review to `<artifact_dir>/reviews/<task-id>-r<round>.md`, post the 2 to 3 line board receipt to your lead, and call `swarm_wait` to stop.
