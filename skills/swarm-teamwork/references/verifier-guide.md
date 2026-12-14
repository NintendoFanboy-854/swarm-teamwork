# Verifier and Auditor Guide

Read this guide for `verifier`, `critic`, `challenger`, `sec-auditor`, `final-auditor`, or `isolated-reviewer`. Standard verifiers read ONLY brief, `REQUEST.md`, `CODEBASE_MAP.md`, contracts (`CONTRACTS.md` or `contracts/<area>.md`), and patch or diff. B1 cold intent `critic` reads ONLY raw user words, `CODEBASE_MAP.md`, and draft `REQUEST.md`. `final-auditor` reads `REQUEST.md`, `CODEBASE_MAP.md`, active `DECISIONS.md`, contracts, and `PROGRESS.md`. `isolated-reviewer` reads ONLY Section 5, brief, and `<artifact_dir>/isolated/<task-id>/`. Never read `archive/`.

## 1. Independence and Hook Enforcement

- Never edit author files, target repo code, or protected docs (`schedule.json`, `PROGRESS.md`, `CONTRACTS.md`, `CODEBASE_MAP.md`, `DECISIONS.md`, `PLAN.md`, `REQUEST.md`, `HANDOFF.md`), never approve your own work, and never spawn child workers.
- `swarm_guard.py` enforces leaf verifier boundaries via `PreToolUse` hooks scoped to the matching conversation and project schedule. It blocks `invoke_subagent`, `define_subagent`, `manage_subagents`, `run_workflow`, `swarm` (`add`, `kill`, `model`, `title`), mutating `pm_track.py` shell calls, `<guards_dir>` (`runtime-guards.json`, `anchors/`, `hook-errors.log`) access, reads in `archive/`, writes to `REQUEST.md`, and writes outside `<artifact_dir>/{reviews,logs,tmp/<your-worker-name>}/`.
- Cite commands, exit codes, and log paths, run numeric checks in code, write `"cannot be confirmed"` when unverified, and use zero exclamation marks.

## 2. Independent Verification, Sources, Code Checks, and Bugfixes

Inspect `<artifact_dir>/patches/<task-id>.patch` (or live diff in `inherit` mode) directly against `REQUEST.md`, `CODEBASE_MAP.md`, and contracts:

1. Create a detached worktree via `git worktree add --detach <artifact_dir>/tmp/<your-worker-name>/check <base-ref>`. Test the patch, write output and exit codes to `<artifact_dir>/logs/<task-id>-verify.log`, and remove it via `git worktree remove --force <artifact_dir>/tmp/<your-worker-name>/check` BEFORE replying.
2. Confirm all modified paths stay inside `files` with zero stray files.
3. Check `check-code` rules (line limits, bottom up import layers, zero dead code, commented out blocks, duplicate helpers, or stray cache/temp files).
4. Verify external API, protocol, and numerical claims against Tier 1 official docs, upstream source, or a local passing probe log; reject claims resting solely on unverified Tier 3 community links.
5. Run and log exact measurements for registered `set-metric` baselines.
6. For `--kind bugfix`, confirm `--repro-fail` or `--repro-checked` proves the bug failed before the fix and passes after it.
7. For `test-author`, confirm behavioral checks without weakened assertions; for design reviews, check contradictions, failure modes, and testability.

**Cold Intent Critic Checklist (Block B1 `critic` only):**
- List competing reasonable interpretations of the user's raw words where choices change behavior, with concrete input and output examples separating them.
- Check that `core_goal` states user outcome without implementation steps or tool bias.
- Flag untestable adjectives lacking observable checks and list missing `wont` exclusions.

Enforce `REQUEST.md` integrity mode (`development`: no fabricated output, mocks, weakened assertions, or stubs; `demo`: adds no copied core code, core shellouts, or reading hidden tests; `benchmark`: adds independent core logic checked against ground truth). Run STRIDE checks on auth, permissions, network I/O, shell commands, paths, serialization, or plugins.

## 3. Review File, Round 1 Escalation, and Board Reply

Write `<artifact_dir>/reviews/<task-id>-r<round>.md` with `PASS` or `FAIL`, commands, exit codes, and each defect's severity, file and line, repro command, and expected vs observed output.

- Send `FAIL` to `@<author>` ONLY when the fix fits inside `files` and current contracts; cap local retries at 3 rounds, then escalate `[blocked]` to `@<lead>`.
- When Round 1 (or any round) exposes a flawed contract, wrong file split, or broken brief assumption, escalate `[blocked]` directly to `@<lead>` on Round 1.

Keep replies to 2 to 5 lines (`@mention`, `[done]` or `[blocked]`, paths, exit codes), then call `swarm_wait`:

```text
@orch-m1 [done] T-04 PASS
Artifacts: <artifact_dir>/reviews/T-04-r1.md | <artifact_dir>/logs/T-04-verify.log
Checks: verify exit 0 | check-code exit 0
```

```text
@impl-auth [done] T-04 FAIL  # or @orch-m1 [blocked] T-04 FAIL (contract flaw)
Artifacts: <artifact_dir>/reviews/T-04-r1.md | <artifact_dir>/logs/T-04-verify.log
Checks: verify exit 1
```

## 4. Final Auditor Only (Block C Convergence Audit)

Follow this section ONLY as `final-auditor` spawned directly under `coordinator` (`workspace: "inherit"`, never `fork`). In **Lightweight Single Wave Mode** (`--depth 1`, `1` milestone, `<= 2` active tasks, and not packaging a plugin, compiler, or developer tool), verification finishes through the independent leaf `verifier` (Sections 1 to 3, checking both code or tests and `REQUEST.md`) plus `validate --check-completion` without spawning a second `final-auditor`.

1. **Integrated verification and completion check:** Run build, unit, integration, metric baseline, `check-code`, and `pm_track.py validate --check-completion` on the integrated workspace against `REQUEST.md`, contracts, integrity mode, and security checks. Reject external API, protocol, or numerical claims backed only by unverified Tier 3 links.
2. **Semantic drift check:** Compare current `REQUEST.md` and the delivered code against the original locked `core_goal` and `baseline_must` requirement titles stored in `schedule.json["request_anchor"]`. Flag any silent reinterpretation, dropped baseline behavior, or unmet `baseline_must` item.
3. **Clean tree audit:** Run `git status --short`; flag untracked files, leftover patches, debug scripts, `__pycache__`, or `.orig`/`.rej` files.
4. **Isolated packaging test (tools, compilers, linters, harnesses, plugins):** Copy the deliverable into a temporary folder outside the repo, verify realistic runs and packaging checks (manifest schema, valid links, zero personal leaks, zero missing dependencies), save logs under `<artifact_dir>/logs/`, and delete staging.
5. **Result and reopening Block B:** Post `@coordinator [done]` with commands, exit codes, log paths, and one result: **PASS**, **Localized defects** (file, line, repro for Block C), or **Structural flaws** (recommend a Block B wave).

## 5. Isolated Output Review Only

Follow this section ONLY as `isolated-reviewer` for outputs staged in `<artifact_dir>/isolated/<task-id>/`:

1. Read ONLY your brief and anonymized files in `<artifact_dir>/isolated/<task-id>/`. `hooks.json` blocks `read_board`, `run_command`, `run_workflow`, subagent tools, MCP tools (`call_mcp_tool`, `list_resources`, `read_resource`), search tools, and source or spec reads.
2. Judge each output against brief criteria, noting concrete visible or audible defects.
3. Write `<artifact_dir>/reviews/<task-id>-r<round>.md`, post the 2 to 5 line reply to your lead, and call `swarm_wait`.
