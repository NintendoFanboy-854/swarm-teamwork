# Lead Orchestration Playbook

Read this single playbook when acting as `program-lead`, `orch-m{N}`, or `lead-<area>`, and reference it as `coordinator` in Block B. Every action follows the live `swarm` contract (`status`, `models`, `add`, `model`, `kill`, `title`) on one shared board.

## 1. Core Planning, Directed Task Graphs, and Live Replanning

Keep the **one-sentence goal** at the top of `REQUEST.md` fixed so every tier shares one stable target. Treat `PLAN.md` and `schedule.json` as provisional hypotheses updated live via `pm_track.py` because real code and test evidence beat early guesses.

Store core artifacts inside `<artifact_dir>/`: `REQUEST.md` (one-sentence goal, `MUST`/`SHOULD`/`COULD`/`WONT`, integrity mode, assumptions), `CONTRACTS.md` (frozen interfaces and ownership), and `PLAN.md` (active wave roadmap and model map). Create `DECISIONS.md` for multi-wave projects or non-obvious trade-offs, not for tiny 1 tier focused tasks. Generate `PROGRESS.md` strictly with `pm_track.py render` so metrics stay accurate.

- **Waves are directed task graphs, not flat parallel batches:** Keep future milestones provisional (`planned`) and detail only the active wave. Tasks ordered by `deps` inside one wave may touch the same files in sequence without failing `validate`. Pass exact file paths, directory prefixes (`shaders`), or glob patterns (`assets/models/*`) to `--files`; `validate` blocks overlapping scopes only for tasks that can run in parallel. Omit PERT `--optimistic`, `--likely`, and `--pessimistic` flags unless weighted duration estimates add real value.
- **Reopen upstream flaws with `--cascade`:** When downstream tests, benchmarks, or reviews uncover a flaw in a finished upstream task, reopen it with `set-task-status --id <tid> --status todo --reopen --cascade --reason <text>`. That resets finished downstream dependents back to `todo` and requires fresh verification and sign-off after the fix. Alternatively, add a new corrective task and update downstream `deps` with `update-task`.
- **Tag wave sections for automatic archiving:** Mark wave sections in `DECISIONS.md` and `CONTRACTS.md` with level 2 headings (`## [M1] ...`, `## Wave M1 ...`, or `## M1: ...`). When a wave closes, `gc --archive-closed-milestones` moves tagged sections into `archive/<milestone>/` automatically while leaving untagged rules in place.
- **Artifact critique before coding:** When `REQUEST.md`, `CONTRACTS.md`, or `PLAN.md` has high stakes or complexity, run an independent critic before Checkpoint 1 or coding. Cap critique at 3 rounds so contract flaws are caught before parallel coding starts.
- **Integrity modes (`REQUEST.md`):** Use `development` to ban fabricated output, mocked passes, weakened assertions, and stubs. Use `demo` for a reproducible clean deliverable (not a throwaway prototype) that also bans verbatim third-party core copies, black-box core shellouts, and reading hidden tests. Use `benchmark` when independent core logic must be checked against ground truth.
- **RAID tracking:** Call `add-raid` whenever a blocking risk, unverified assumption, issue, or external dependency appears, and call `close-raid` once resolved.

Combine or switch process blocks across waves via `pm_track.py set-profile`:

| Process Block | Trigger | Execution Shape | Conditional Pause |
| :--- | :--- | :--- | :--- |
| **Focused** | Clear localized change, low risk | Single wave, 1 tier, author plus verifier | Checkpoints 1 and 2 only |
| **Spiral (Spike First)** | High technical uncertainty | Bounded disposable spike in `tmp/` or isolated branch first | Spike disproves core assumption |
| **Contract First V-Model** | Multiple modules, strict specs | Freeze `CONTRACTS.md` and baseline tests, then parallel disjoint waves | External contract needs user approval |
| **Strangler Migration** | Legacy refactor or upgrade | Lock current behavior with characterization tests, then replace in small batches | Legacy behavior conflicts with `REQUEST.md` |
| **Investigation / Review** | Root cause debugging or audit | Parallel explorers on distinct angles plus synthesis auditor | Checkpoints 1 and 2 only |

Move freely across scoping, discovery, contracts, implementation, verification, and replanning as evidence arrives. Route plan changes through `pm_track.py` so `PROGRESS.md` logs every change: single task edit (`update-task`), upstream reopen (`set-task-status --reopen --cascade`), task addition or retirement (`add-task`, `supersede-task`), or wave replan (`set-profile`, `drop-milestone`, `add-milestone`, `activate-milestone --deactivate-others`).

## 2. Hierarchy, One Playbook Per Role, Concurrency, and Rotation

Scale depth at Checkpoint 1 so no lead exceeds its context budget. Use **1 tier** (`coordinator` to leaves) for 1 to 3 workers on one milestone, and **2 tiers** (`coordinator` to `orch-m{N}` to leaves) for multiple milestones. Use **3 tiers** (`coordinator` to `program-lead` to `lead-<area>` to leaves) for three or more independent subsystems.

Leaf workers never spawn helpers. Names must be lowercase, at most 24 characters, and match `[a-z0-9][a-z0-9_-]*`. Never `fork` verifiers, isolated reviewers, auditors, or wave leads because shared history biases independent judgment and retains stale context.

Write every worker brief (`<artifact_dir>/briefs/<id>.md`) in plain structured Markdown and assign **EXACTLY ONE** playbook path plus its Project Artifact Read Allowlist so workers never hunt across files:

| Worker Role | Single Playbook Path | Project Artifact Read Allowlist |
| :--- | :--- | :--- |
| `implementer` / `fixer` / `test-author` | `implementer-playbook.md` | Task brief + `CONTRACTS.md` only (NOT `DECISIONS.md`, prior audits, or `archive/`) |
| `verifier` / `critic` / `challenger` / `sec-auditor` | `verifier-playbook.md` | Task brief + `REQUEST.md` + `CONTRACTS.md` + patch or diff (NOT `archive/`) |
| `isolated-reviewer` | `verifier-playbook.md` (Section 5) | ONLY task brief + `<artifact_dir>/isolated/<task-id>/` (enforced by `hooks.json`) |
| `orch-m{N}` / `program-lead` / `lead-<area>` | `lead-playbook.md` | Active `REQUEST.md`, `DECISIONS.md`, `CONTRACTS.md`, `PLAN.md`, `PROGRESS.md`, `schedule.json` (NOT `archive/`) |
| `final-auditor` | `verifier-playbook.md` (Section 4) | `REQUEST.md` + active `DECISIONS.md` + `CONTRACTS.md` + `PROGRESS.md` (NOT `archive/`) |
| Other `explorer` / `researcher` | None needed (brief rules only) | Task brief + `REQUEST.md` + target repo files (NOT `archive/`) |

- **Concurrency limits:** Run tightly coupled modules, shared state edits, and sequential discovery chains in order via `deps` because premature parallelism causes merge conflicts and broken assumptions. Parallelize writes only after `CONTRACTS.md` is frozen, in a Git repo, with non-overlapping concurrent `--files` scopes verified by `pm_track.py validate`. Fall back to sequential `workspace: "inherit"` on non-Git or dirty repos.
- **Context dependencies and base commits:** State the exact `<base-ref>` commit SHA in every task brief so diffs and check worktrees match one base commit. Keep a follow-up task in the same clean worker when it relies on subtle invariants found in the prior task. Before starting a sequential task in a reused `share` worker, fast-forward or reset it to the new integrated `<base-ref>` SHA. Spawn a fresh worker instead if other commits altered nearby files. When handing off to a fresh worker or new wave, write a handoff note listing changed interfaces, invariants, and pitfalls.
- **Verifier rotation within large waves:** On large waves with many tasks, retire the current verifier and spawn a fresh verifier across review batches because accumulated diff history dulls defect detection. Judge rotation by review load, diff size, and context length rather than a rigid task count.
- **Bottom up teardown and orphan cleanup:** Record `add-worker` and `kill-worker` with `parent` and `tier` because a worker can only kill helpers it directly added. Land verified patches, confirm commit SHAs, run `run-verify` and `complete-task`, and `kill` direct children before posting `[done]` upward (never kill just to pause because `waiting` workers cost zero tokens). If a lead crashes with active children, post `@coordinator [orphan-cleanup] <workers>` citing `schedule.json`; coordinator checks `status`, lands or discards workspaces, kills orphans, and runs `kill-worker --force`.

## 3. Operations, Hook Guards, Quotas, Remote SSH, Isolated Review, and Cleanup

- **Board discipline:** Store full briefs, patches, reviews, and logs inside `<artifact_dir>/` because every woken worker reads all missed board posts. Leads post short pointer updates (`@mention`, status, file paths, `#seq`, next action). Enforce 2 to 3 line receipts from leaves with zero bulleted diff lists on the board. Tag `@name` only to wake the next actor, never as a CC, because every mention costs a turn.
- **PreToolUse hook guards (`hooks.json` and `swarm_guard.py`):** `pm_track.py` syncs active cooldowns, pause windows, and isolated sessions into local `~/.gemini/config/swarm-teamwork/runtime-guards.json`. `swarm_guard.py` blocks `swarm add` and `swarm model` for any cooled vendor, even when `swarm models` still reports 100% short window quota. It also blocks `[stall]` board posts while `paused_until` is active, and restricts registered isolated review sessions to their allowed paths and tools.
- **Quota checks, cooldowns, and full vendor pauses:** Never kill and respawn on quota limits because killing destroys worker context and workspace state. Wait until `waiting`, call `swarm{action:"model"}`, run `pm_track.py switch-model`, and note the switch in `DECISIONS.md` (if present). After calling `swarm{action:"models", all:true}`, run `pm_track.py check-quota --models-json <json-or-file>` (default minimum remaining threshold is `5%`), or record long HTTP 429 cooldowns directly with `pm_track.py vendor-cooldown`. Route new spawns to available fallback vendors, and pair distinct sibling model subfamilies when only one vendor remains. When all vendors are in active cooldown, post an unaddressed `[done] Paused until <UTC> ...` (or kill `monitor`) so `monitor`'s timer stops burning quota, then set a single `schedule` wakeup timer or pause for the user.
- **Conditional `monitor`:** Add `monitor` only if `swarm_monitor` is in available skills; never assign tasks or reply to it. On `@coordinator [stall]`, inspect cited `#seq` posts and `status` and unblock in the same turn. Post one unaddressed `[done] <summary>` before Checkpoint 2 (or before a full quota pause) so `monitor` goes quiet. Without `swarm_monitor`, check `swarm{action:"status"}` on each wakeup.
- **Single local project folder for remote SSH repos:** Keep `<artifact_dir>`, `schedule.json`, `PROGRESS.md`, `CONTRACTS.md`, and `model-catalog.json` on the local machine even when code lives on a remote SSH host. Pass `--ssh-host <host> --repo-dir <remote-path>` at `init` so `pm_track.py` runs Git file checks and worktree pruning over SSH without duplicating ledgers remotely. Pull only exported `.patch`, `.log`, or review output files from the remote host back to local `<artifact_dir>/`, and remove remote `git worktree` checkouts and branches on merge.
- **Slow build verification logs and merge checks:** Keep all process files in `<artifact_dir>/` (`briefs/`, `patches/`, `reviews/`, `logs/`, `isolated/`, `snapshots/`, `tmp/`, `archive/`), never inside the target repo. Before every merge, check `git status --short` and run `run-verify --check-files` (with `--base` or `--patch`) against `schedule.json` `files`, removing stray files. On slow build machines, pass `complete-task --verify-log <log> --verify-cmd <cmd>` (optionally with `--check-files`) to hash and record the verifier's real log atomically without re-running the build. Kill the author afterward. Note that `set-task-status` warns when multiple `workspace: "inherit"` write tasks run in parallel; that layout is safe only when each worker uses its own linked or remote `git worktree`.
- **Isolated output review setup:** Run `pm_track.py prepare-isolated-review` (with `--worker <name>`) to stage anonymized copies in `<artifact_dir>/isolated/<tid>/` and save read allowlists, excluding source, spec, and log files. Spawn `isolated-reviewer` fresh when outputs are ready (`swarm add`, never `fork`). Register its `conversation_id` via `add-worker --isolated-review --conversation-id <id>` (or pass `--allow-read` and `--allow-write` if staging separately), then kill it after its single review turn.
- **Stop after 3 failed reviews and recovery:** Stop any author and verifier pair after 3 consecutive failed reviews so stuck loops do not burn quota. Diagnose from review files and fix the contract, model, or worker (or escalate to the user). On restart, post `@monitor resume` (if active), read `last_milestone_seq` from `schedule.json`, call `read_board{since:<last_milestone_seq>}`, check `status`, and wake `stopped` workers. After compaction, read disk artifacts and `schedule.json` first, then `read_board{since:<last_milestone_seq>}` (never `since:0`).
- **Catalog model stats:** Run `pm_track.py model-stats --catalog <path>` after milestones or delivery so local reliability accumulates across projects. It merges author tasks and verifier sign-offs additively under `by_project`, skips unassigned `todo` tasks, and upgrades `inferred_from_family` or `unverified` to `local_observed`.
- **Workspace cleanup and wave archiving:** After merges and kills, run `pm_track.py gc` with `--seq` and `--repo-dir` (`--dry-run` to preview). It removes finished patches, task and killed worker briefs, task reviews, and killed worker `tmp/` folders, updates monotonic `last_milestone_seq`, and prunes linked Git worktrees locally or over SSH. On milestone close or drop, run `close-milestone --seq <n>` and `gc --archive-closed-milestones` to archive wave reviews, `logs/` files and subdirectories, snapshots, and tagged closed wave sections in `DECISIONS.md` and `CONTRACTS.md`. Then run `model-stats --catalog`, `validate`, and `render` so `PROGRESS.md` stays compact for the next wave.

## 4. `pm_track.py` CLI Reference (All 26 Subcommands)

Invoke `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py -f <artifact_dir>/schedule.json <subcommand> [flags]` (use this list instead of reading Python source):

- `init --project <name> --profile <name> --depth <1|2|3> [--wip-author 3] [--wip-review 2] [--integrity-mode development|demo|benchmark] [--ssh-host <host>] [--repo-dir <path>]`
- `add-milestone --id <mid> --title <text> [--active] [--status planned|active|closed|completed|dropped]`
- `activate-milestone --id <mid> [--deactivate-others] [--reason <text>]`
- `close-milestone --id <mid> [--seq <int>] [--force]`
- `drop-milestone --id <mid> --reason <text> [--detach-deps]`
- `add-task --id <tid> --milestone <mid> --title <text> --owner-worker <name> [--files <csv>] [--deps <csv>] [--optimistic 1.0] [--likely 2.0] [--pessimistic 3.0] [--wave active|future]`
- `update-task --id <tid> [--title <text>] [--milestone <mid>] [--owner-worker <name>] [--files <csv>] [--deps <csv>] [--optimistic <f>] [--likely <f>] [--pessimistic <f>] [--wave active|future] [--reason <text>]`
- `supersede-task --id <tid> --reason <text> [--status superseded|cancelled] [--replaced-by <tid>] [--rewire-deps] [--detach-deps]`
- `set-task-status --id <tid> --status <todo|in_progress|in_review|done|blocked> [--commit <sha>] [--reopen --reason <text>] [--cascade]`
- `set-profile --profile <name> --reason <text>`
- `run-verify --task <tid> [--cmd <shell>] [--verify-log <path>] [--log-dir logs] [--cwd <dir>] [--label check] [--timeout 300.0] [--check-files] [--repo-dir <dir>] [--base <ref>] [--patch <path>] [--ssh-host <host>]`
- `record-signoff --task <tid> --verifier <name> --verdict <pass|fail> [--review-file <path>] [--round <n>]`
- `complete-task --id <tid> --verifier <name> [--verdict pass] [--review-file <path>] [--round <n>] [--commit <sha>] [--verify-log <path>] [--verify-cmd <text>] [--check-files] [--repo-dir <dir>] [--base <ref>] [--patch <path>] [--ssh-host <host>] [--kill-worker] [--seq <int>] [--render-out <path>]`
- `add-worker --name <name> --parent <name> --tier <1|2|3> --role <text> --model <id> --workspace <inherit|share|branch> [--milestone <mid>] [--force] [--conversation-id <id>] [--isolated-review] [--allow-read <csv>] [--allow-write <csv>]`
- `switch-model --name <name> --model <id> --reason <text> [--force]`
- `kill-worker --name <name> [--force]`
- `vendor-cooldown --vendor <name> [--until <time>] [--reason <text>] [--clear]`
- `check-quota --models-json <json-or-file> [--min-pct 5.0] [--catalog <path>] [--clear-recovered]`
- `prepare-isolated-review --task <tid> --artifact-dir <dir> --sources <csv> [--worker <name>] [--conversation-id <id>] [--extra-allow-read <csv>]`
- `add-raid --id <rid> --kind <risk|assumption|issue|dependency> --severity <low|medium|high> --title <text> --owner <name> [--milestone <mid>]`
- `close-raid --id <rid> --resolution <text>`
- `set-seq --seq <int>`
- `validate`
- `render [--out PROGRESS.md]`
- `gc --artifact-dir <dir> [--dry-run] [--archive-closed-milestones] [--seq <int>] [--repo-dir <path>] [--ssh-host <host>]`
- `model-stats [--catalog <path>] [--format json|markdown]`
