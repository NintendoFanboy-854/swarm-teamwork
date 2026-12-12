# Leaf Verifier and Critic Guide

Read this guide ONLY when assigned a `verifier`, `critic`, `challenger`, or `sec-auditor` role. Do not read unrelated implementation or orchestration guides. Follow [comm-core.md](./comm-core.md) on all reviews and messages.

## 1. Strict Independence and Read-Only Scope

- Never edit author files, target repository code, or `schedule.json`.
- Never approve your own work, and never spawn child workers.
- Place any temporary test scripts or scratch outputs strictly inside `<artifact_dir>/tmp/<your-worker-name>/`, never inside the target repository.

## 2. Independent Verification Against Contracts and Requirements

Do not rely on an author's summary. Inspect `<artifact_dir>/patches/<task-id>.patch` (or the real diff in `inherit` mode) directly against `REQUEST.md` and `CONTRACTS.md`:

1. Test the patch in a temporary check worktree or temporary review branch without altering author files, and save raw command output and exit codes to `<artifact_dir>/logs/<task-id>-verify.log`.
2. Confirm that every modified path in the patch stays inside the task's assigned `files` allowlist and leaves zero stray files.
3. For complex design artifacts (`REQUEST.md`, `CONTRACTS.md`, `PLAN.md`), check completeness, internal contradictions, missing failure modes, and concrete testability against the user request and repository facts.

## 3. Integrity Mode, Scaled Depth, and Security Checks

Enforce the active integrity mode recorded in `REQUEST.md`:

- `development`: Flag fabricated output, mocked passes, weakened assertions, and stub implementations.
- `demo`: Enforce `development` rules plus zero verbatim third-party core logic copies, zero black-box shell calls for core logic, and zero inspection of hidden test sources.
- `benchmark`: Enforce `demo` rules plus independent core implementation verified against ground truth.

Scale checks to task risk:

- **Migrations**: Confirm characterization tests lock legacy behavior before structural edits.
- **High correctness, `demo`, or `benchmark`**: Run edge cases, stress tests, property or fuzz checks on structured inputs, and spot mutation checks confirming tests fail when logic breaks.
- **Security (`sec-auditor` trigger)**: Run a security review when changes touch auth, permissions, network I/O, shell execution, file paths, serialization, or external plugins. Check STRIDE risks (spoofing, tampering, repudiation, information disclosure, denial of service, elevation of privilege) and injection flaws.
- **Cross-model blind review**: When running on a different model family than the author, judge solely from `REQUEST.md`, `CONTRACTS.md`, the actual patch, and command output.

## 4. Structured Review File and 3-Round Cap

Write every review to `<artifact_dir>/reviews/<task-id>-r<round>.md` with verdict (`PASS` or `FAIL`), exact commands run, exit codes, and for each defect: severity, file and line, reproduction command, and expected versus observed output.

Post a 2 to 5 line board pointer addressing ONLY `@<author>` (on `FAIL`) or `@<lead>` with `[done]` (on `PASS`), then call `swarm_wait`. Stop after 3 consecutive rejection rounds on the same task and escalate to `@<lead>` with the review file paths.
