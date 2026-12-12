# Lead Orchestration Playbook

Read this single playbook when acting as `program-lead`, `orch-m{N}`, or `lead-<area>`, and reference it as `coordinator` in Block B. Every action follows the live `swarm` contract (`status`, `models`, `add`, `model`, `kill`, `title`) on one shared board.

## 1. Core Planning, Process Blocks, and Live Replanning

Keep the **one-sentence goal** at the top of `REQUEST.md` fixed so every tier shares one stable target. Treat `PLAN.md` and `schedule.json` as provisional hypotheses updated live via `pm_track.py` because real code and test evidence beat early guesses.

Store core artifacts inside `<artifact_dir>/`: `REQUEST.md` (one-sentence goal, `MUST`/`SHOULD`/`COULD`/`WONT`, integrity mode, assumptions), `CONTRACTS.md` (frozen interfaces and ownership), and `PLAN.md` (active wave roadmap and model map). Create `DECISIONS.md` for multi-wave projects or non-obvious architectural trade-offs, not for tiny 1 tier focused tasks. Generate `PROGRESS.md` strictly with `pm_track.py render` so metrics stay accurate.

- **Detail only the active wave:** Keep future milestones provisional (`planned`) because early assumptions often break during implementation. Register concrete `add-task` items with disjoint `--files` and dependencies strictly for the active wave. Pass `--optimistic`, `--likely`, and `--pessimistic` only when weighted duration estimates add real value; otherwise omit them and rely on default unit weights.
- **Artifact critique before coding:** When `REQUEST.md`, `CONTRACTS.md`, or `PLAN.md` has high stakes or complexity, run an independent critic before Checkpoint 1 or coding. Cap critique at 3 rounds so contract flaws are caught before parallel coding begins.
- **Integrity modes (`REQUEST.md`):** Use `development` to ban fabricated output, mocked passes, weakened assertions, and stubs. Use `demo` for a reproducible clean deliverable (not a throwaway prototype) that also bans verbatim third-party core copies, black-box core shellouts, and reading hidden tests. Use `benchmark` when independent core logic must be verified against ground truth.
- **RAID tracking:** Call `add-raid` whenever a blocking risk, unverified assumption, issue, or external dependency appears, and call `close-raid` once resolved.

Combine or switch process blocks across waves via `pm_track.py set-profile`:

| Process Block | Trigger | Execution Shape | Conditional Pause |
| :--- | :--- | :--- | :--- |
| **Focused** | Clear localized change, low risk | Single wave, 1 tier, author plus verifier | Checkpoints 1 and 2 only |
| **Spiral (Spike First)** | High technical uncertainty | Bounded disposable spike in `tmp/` or isolated branch first | Spike disproves core assumption |
| **Contract First V-Model** | Multiple modules, strict specs | Freeze `CONTRACTS.md` and baseline tests, then parallel disjoint waves | External contract needs user approval |
| **Strangler Migration** | Legacy refactor or upgrade | Lock current behavior with characterization tests, then replace in small batches | Legacy behavior conflicts with `REQUEST.md` |
| **Investigation / Review** | Root cause debugging or audit | Parallel explorers on distinct angles plus synthesis auditor | Checkpoints 1 and 2 only |

Move freely across scoping, discovery, contracts, implementation, verification, and replanning as evidence arrives. Route plan updates through `pm_track.py` so `PROGRESS.md` logs every change: single task patch (`update-task`), active wave task addition or replacement (`add-task`, `update-task`, `supersede-task`), or cross wave replan (`set-profile`, `drop-milestone`, `add-milestone`, `activate-milestone --deactivate-others`, plus updated specs).

## 2. Hierarchy, One Playbook Per Role, Concurrency, and Rotation

Scale depth at Checkpoint 1 so no lead exceeds its context budget. Use **1 tier** (`coordinator` to leaves) for 1 to 3 workers on one milestone, and **2 tiers** (`coordinator` to `orch-m{N}` to leaves) for multiple milestones. Use **3 tiers** (`coordinator` to `program-lead` to `lead-<area>` to leaves) for three or more independent subsystems.

Leaf workers never spawn helpers. Names must be lowercase, at most 24 characters, and match `[a-z0-9][a-z0-9_-]*`. Never `fork` verifiers, auditors, or wave leads because shared history biases independent judgment and retains stale context.

Write every worker brief (`<artifact_dir>/briefs/<id>.md`) in plain structured Markdown and assign **EXACTLY ONE** playbook path plus its exact Project Artifact Read Allowlist so workers never hunt across files or read stale logs:

| Worker Role | Single Playbook Path | Project Artifact Read Allowlist |
| :--- | :--- | :--- |
| `implementer` / `fixer` / `test-author` | `implementer-playbook.md` | Task brief + `CONTRACTS.md` only (NOT `DECISIONS.md`, prior audits, or `archive/`) |
| `verifier` / `critic` / `challenger` / `sec-auditor` | `verifier-playbook.md` | Task brief + `REQUEST.md` + `CONTRACTS.md` + patch or diff (NOT `archive/`) |
| `orch-m{N}` / `program-lead` / `lead-<area>` | `lead-playbook.md` | Active `REQUEST.md`, `DECISIONS.md`, `CONTRACTS.md`, `PLAN.md`, `PROGRESS.md`, `schedule.json` (NOT `archive/`) |
| `final-auditor` | `verifier-playbook.md` | `REQUEST.md` + active `DECISIONS.md` + `CONTRACTS.md` + `PROGRESS.md` (NOT `archive/`) |
| Other `explorer` / `researcher` | None needed (brief rules only) | Task brief + `REQUEST.md` + target repo files (NOT `archive/`) |

- **Concurrency limits:** Run tightly coupled modules, shared state edits, and sequential discovery chains in order because premature parallelism causes merge conflicts and broken assumptions. Parallelize writes only after `CONTRACTS.md` is frozen, in a Git repo, with disjoint `files` verified by `pm_track.py validate`. Fall back to sequential `workspace: "inherit"` on non-Git or dirty repos.
- **Context dependencies and base commits:** State the exact `<base-ref>` commit SHA in every task brief so diffs and check worktrees match one base commit. Keep a follow-up task in the same clean worker when it relies on subtle invariants found in the prior task. Before starting a sequential task in a reused `share` worker, fast-forward or reset it to the new integrated `<base-ref>` SHA. Spawn a fresh worker instead if other commits altered nearby files. When handing off to a fresh worker or new wave, write an explicit handoff note listing changed interfaces, invariants, and pitfalls.
- **Verifier rotation within large waves:** On large waves with many tasks, retire the current verifier and spawn a fresh verifier across review batches because accumulated diff history dulls defect detection. Judge rotation by review load, diff size, and context length rather than a rigid task count.
- **Bottom up teardown and orphan cleanup:** Record `add-worker` and `kill-worker` with `parent` and `tier` because a worker can only kill helpers it directly added. Land verified patches, confirm commit SHAs, run `run-verify` and `complete-task`, and `kill` direct children before posting `[done]` upward (never kill just to pause because `waiting` workers cost zero tokens). If a lead crashes with active children, post `@coordinator [orphan-cleanup] <workers>` citing `schedule.json`; coordinator checks `status`, lands or discards workspaces, kills orphans, and runs `kill-worker --force`.

## 3. Operations, Quotas, Recovery, and Workspace GC

- **Board discipline:** Store full briefs, patches, reviews, and logs inside `<artifact_dir>/` because every woken worker reads all missed board posts. Leads post short pointer updates (`@mention`, status, file paths, `#seq`, next action). Enforce strict 2 to 3 line receipts from leaves with zero bulleted diff lists on the board. Tag `@name` only to wake the next actor, never as a CC, because every mention costs a turn.
- **Conditional `monitor`:** Add `monitor` only if `swarm_monitor` is in available skills; never assign tasks or reply to it. On `@coordinator [stall]`, inspect cited `#seq` posts and `status` and unblock in the same turn. Post one unaddressed `[done] <summary>` before Checkpoint 2 so `monitor` goes quiet. Without `swarm_monitor`, check `swarm{action:"status"}` on each wakeup.
- **Quota switching and vendor cooldowns:** Never kill and respawn on quota limits because killing destroys worker context and workspace state. Wait until `waiting`, call `swarm{action:"model"}`, run `pm_track.py switch-model`, and note the switch in `DECISIONS.md` (if present). When a vendor returns a long HTTP 429 cooldown despite reported quota, run `pm_track.py vendor-cooldown` and render `PROGRESS.md`. Route subsequent spawns to fallback vendors so workers do not hit HTTP 429 one by one, and pair distinct sibling model subfamilies when one vendor remains.
- **Catalog model stats:** Run `pm_track.py model-stats --catalog <path>` after milestones or delivery so local reliability accumulates across projects. It merges author tasks and verifier signoffs (`reviews_total`, `reviews_rejected`) additively under `by_project`, skips unassigned `todo` tasks, and upgrades `inferred_from_family` or `unverified` to `local_observed`.
- **Loop breaker and recovery:** Stop any author and verifier pair after 3 consecutive failures so stuck loops do not burn quota. Diagnose from review files and fix contract, model, or worker (or escalate to the user). On restart, post `@monitor resume` (if active), read `last_milestone_seq` from `schedule.json`, call `read_board{since:<last_milestone_seq>}`, check `status`, and wake `stopped` workers. After compaction, read disk artifacts and `schedule.json` first, then `read_board{since:<last_milestone_seq>}` (never `since:0`, so old chatter does not refill context).
- **Workspace hygiene and merge checks:** Keep all process files in `<artifact_dir>/` (`briefs/`, `patches/`, `reviews/`, `logs/`, `snapshots/`, `tmp/`, `archive/`), never inside the target repo, so commits stay clean. Before every merge, check `git status --short` and run `run-verify --check-files` (with `--base` or `--patch`) against `schedule.json` `files`, removing any stray files. After merging and confirming the commit SHA, run `complete-task` for atomic signoff, status update, optional worker teardown, `--seq` update, and `PROGRESS.md` render. Kill the author afterward. Note that `set-task-status` emits a warning when multiple `workspace: "inherit"` write tasks run in parallel. That layout is safe only when each worker uses a separate remote or linked `git worktree`. For remote SSH `git worktree` tasks, sync patches and raw logs back to local `<artifact_dir>/` and run remote `git worktree remove` plus branch cleanup on merge.
- **Garbage collection and wave archiving:** After task merges and kills, run `pm_track.py gc` with `--seq` and `--repo-dir` (`--dry-run` to preview) so obsolete artifacts and stray worktrees do not pile up. It prunes finished `patches/<tid>.patch`, `briefs/<tid>.md`, `briefs/<killed-worker>.md`, all `reviews/<tid>-*.md`, and `tmp/<killed-worker>/`, updates `last_milestone_seq`, and checks for leftover linked git worktrees. On milestone close or drop, run `close-milestone` with `--seq` and run `gc` with `--archive-closed-milestones` to archive logs, stage reports, and `snapshots/<ms>`. Archive completed wave entries from `DECISIONS.md` and `CONTRACTS.md` into `archive/` so active design files stay compact, then run `model-stats --catalog`, `validate`, and `render`.

## 4. `pm_track.py` CLI Reference (All 24 Subcommands)

Invoke `python <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py -f <artifact_dir>/schedule.json <subcommand> [flags]` (use this table instead of reading Python source):

- `init --project <name> --profile <name> --depth <1|2|3> [--wip-author 3] [--wip-review 2] [--integrity-mode development|demo|benchmark]`
- `add-milestone --id <mid> --title <text> [--active] [--status planned|active|closed|completed|dropped]`
- `activate-milestone --id <mid> [--deactivate-others] [--reason <text>]`
- `close-milestone --id <mid> [--seq <int>] [--force]`
- `drop-milestone --id <mid> --reason <text> [--detach-deps]`
- `add-task --id <tid> --milestone <mid> --title <text> --owner-worker <name> [--files <csv>] [--deps <csv>] [--optimistic 1.0] [--likely 2.0] [--pessimistic 3.0] [--wave active|future]`
- `update-task --id <tid> [--title <text>] [--milestone <mid>] [--owner-worker <name>] [--files <csv>] [--deps <csv>] [--optimistic <f>] [--likely <f>] [--pessimistic <f>] [--wave active|future] [--reason <text>]`
- `supersede-task --id <tid> --reason <text> [--status superseded|cancelled] [--replaced-by <tid>] [--rewire-deps] [--detach-deps]`
- `set-task-status --id <tid> --status <todo|in_progress|in_review|done|blocked> [--commit <sha>] [--reopen --reason <text>]`
- `set-profile --profile <name> --reason <text>`
- `run-verify --task <tid> --cmd <shell> [--log-dir logs] [--cwd <dir>] [--label check] [--timeout 300.0] [--check-files] [--repo-dir <dir>] [--base <ref>] [--patch <path>]`
- `record-signoff --task <tid> --verifier <name> --verdict <pass|fail> [--review-file <path>] [--round <n>]`
- `complete-task --id <tid> --verifier <name> [--verdict pass] [--review-file <path>] [--round <n>] [--commit <sha>] [--kill-worker] [--seq <int>] [--render-out <path>]`
- `add-worker --name <name> --parent <name> --tier <1|2|3> --role <text> --model <id> --workspace <inherit|share|branch> [--milestone <mid>]`
- `switch-model --name <name> --model <id> --reason <text>`
- `kill-worker --name <name> [--force]`
- `vendor-cooldown --vendor <name> [--until <time>] [--reason <text>] [--clear]`
- `add-raid --id <rid> --kind <risk|assumption|issue|dependency> --severity <low|medium|high> --title <text> --owner <name> [--milestone <mid>]`
- `close-raid --id <rid> --resolution <text>`
- `set-seq --seq <int>`
- `validate`
- `render [--out PROGRESS.md]`
- `gc --artifact-dir <dir> [--dry-run] [--archive-closed-milestones] [--seq <int>] [--repo-dir <path>]`
- `model-stats [--catalog <path>] [--format json|markdown]`
