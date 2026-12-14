# Wave Lead Guide

Read this guide as `program-lead`, `orch-m{N}`, or `lead-<area>`, and reference it as `coordinator` in Block B. Every action uses `swarm` (`status`, `models`, `add`, `model`, `kill`, `title`) on one board.

## 1. Iterative Planning, Requirements, Sources, Stubs, and Reopening

Keep the locked core goal in `REQUEST.md` fixed while `PLAN.md`, `CONTRACTS.md`, and `schedule.json` evolve via `pm_track.py`. Wave leads cannot edit `REQUEST.md`, access `<guards_dir>` (`runtime-guards.json`, `anchors/`, `hook-errors.log`), or run `lock-request`, `add-req`, `update-req`, or `confirm-intent` (`swarm_guard.py` blocks them). Escalate any `REQUEST.md` or `REQ-*` change to `@coordinator`.

Core files under `<artifact_dir>/`: in full mode (`--depth >= 2`, milestones `>= 2`, active tasks `>= 3`, or packaging a plugin, compiler, or developer tool), maintain `REQUEST.md`, `CODEBASE_MAP.md` (`<= 120` lines), `PLAN.md`, `CONTRACTS.md`, `contracts/<area>.md`, and `DECISIONS.md` (major trade offs), and generate `PROGRESS.md` via `render` and handoffs via `handoff`. In **Lightweight Single Wave Mode** (ONLY when `--depth 1`, `1` milestone, `<= 2` active tasks, and not packaging a plugin, compiler, or developer tool), keep ONLY a concise `REQUEST.md` (`<= 25` lines), `schedule.json` (created via `apply-plan`), and worker briefs, skipping `CODEBASE_MAP.md`, `PLAN.md`, `CONTRACTS.md`, `DECISIONS.md`, and a separate Block C `final-auditor`.

- **Atomic setup (`apply-plan`):** Prefer `pm_track.py apply-plan --plan-json <artifact_dir>/tmp/init-plan.json --render-out <artifact_dir>/PROGRESS.md` to validate and apply `init`, `sources`, `milestones`, `requirements`, `workers`, `tasks`, `metrics`, `issues`, `seq`, and `lock_request` in one atomic transaction. If any check fails, no files are modified.
- **Directed task graphs (`--profile adaptive`):** Detail only the active wave; keep future milestones `planned`. Tasks ordered by `deps` may share files sequentially; `--files` accepts paths, directory prefixes (`shaders`), or globs (`assets/models/*`).
- **Requirements, drift blocking, and sources (`--reqs`, `--sources`, `add-source`):** Link tasks to `REQ-*` via `--reqs` and external sources via `--sources`. Register sources via `add-source --id <sid> --tier <1|2|3> --locator <str> --title <text>` (attach `--verified-by <tier1-id-or-log>` on Tier 3). `validate` blocks `done` tasks or active `must` requirements backed only by unverified Tier 3 sources. Once the anchor is permanently locked, `update-req` escalates to `high` cost if a change erodes half or more of `baseline_must` requirements or pushes cumulative rework load past `50%` of `peak_done_load` (when `peak_done_load >= 4`). Dropping or demoting 100% of `baseline_must` requirements is rejected in code with no override.
- **Two stage `M0 --user-check` anchor:** When an unconfirmed `--user-check` sample milestone exists at Checkpoint 1, `lock-request` locks `REQUEST.md` in `provisional` status so lower workers cannot edit it while `coordinator` may refine `--goal` during `M0` via `lock-request --reason <text>` or `confirm-intent --milestone M0 --note <text> --goal <final-goal> [--reason <text>]`. `pm_track.py` blocks closing `M0` and starting later milestones until `confirm-intent` runs; confirming the last `--user-check` milestone automatically promotes the anchor to permanent locked status and snapshots active `must` requirements into `baseline_must`.
- **Stubs and early code checks:** Commit compilable stubs and update `contracts/<area>.md` before parallel coding. Run `check-code --save-rules --save-baseline` in `M0` for source limits (default 1000 lines), test limits (default 2000 lines), and bottom up `--layer-order` (Python, JS/TS, Rust, C/C++).
- **Competitive A/B spikes (`--competitive-group`):** Share `--competitive-group <id>` to permit overlapping `--files`, merge one winner, and cancel losers with `cancel-task --status cancelled --reason`.
- **Metrics and bugfixes:** Register baselines via `set-metric --name <n> --op <min|max> --target <v> [--unit <u>]` and pass `--metrics`. Require `run-verify --repro-fail` or `complete-task --repro-checked` on `--kind bugfix`.
- **Dead ends, reopening, wave tags:** Log failed approaches via `add-issue --kind dead_end --scope <area>`. Reopen upstream tasks via `set-task-status --reopen --cascade --reason` and inactive milestones via `activate-milestone --reopen --reason`. Enforce `REQUEST.md` integrity mode (`development`, `demo`, `benchmark`) and tag wave sections (`## [M1] ...`) in `DECISIONS.md` and `CONTRACTS.md` for `gc --archive-closed-milestones`.

Switch plain process shapes across waves with `set-profile`:

| Process Shape | Trigger | Execution Pattern | Pause Condition |
| :--- | :--- | :--- | :--- |
| **Focused Change** | Localized low risk edit | Single wave, 1 tier, author + verifier | Checkpoints 1 and 2 |
| **Prototype First** | High technical uncertainty | Short spike or `--competitive-group` A/B run | Core assumption fails |
| **Interface Stubs First** | Multiple coupled modules | Commit stubs + `contracts/<area>.md`, then parallel edits | External contract approval |
| **Incremental Replacement** | Legacy refactor or upgrade | Characterization tests, then small batch swaps | Legacy conflicts with `REQUEST.md` |
| **Investigation and Audit** | Root cause debugging or audit | Parallel explorers + synthesis auditor | Checkpoints 1 and 2 |

## 2. Hierarchy, Hook Registration, Concurrency, and Rotation

Scale depth at Checkpoint 1: **1 tier** (`coordinator` to leaves) for 1 to 3 workers on one milestone, **2 tiers** (`orch-m{N}`) for multiple milestones, **3 tiers** (`program-lead` to `lead-<area>`) for three or more subsystems.

Worker names must be lowercase, `<= 24` chars (`[a-z0-9][a-z0-9_-]*`). Verify hooks at startup via `verify-hooks --use-cache`. `swarm_guard.py` scopes worker guards, `swarm add` registration checks, and pause windows to the matching conversation and project schedule while keeping `vendor_cooldowns` global across conversations. It blocks `swarm add` with `fork` and blocks `swarm add` for any worker other than `monitor` not registered first via `apply-plan` or `add-worker`. Unregistered `@<worker>` sessions fail closed on write, `run_command`, `run_workflow`, subagent, and mutating `swarm` calls.

**Register BEFORE spawning:** Call `add-worker` (`--artifact-dir`, `--catalog`) BEFORE `swarm{action:"add"}` so `runtime-guards.json` activates boundaries on tool call 1. Assign ONE guide and read list in `<artifact_dir>/briefs/<id>.md`:

- `implementer` / `fixer` / `test-author`: `implementer-guide.md`; brief + `CODEBASE_MAP.md` + contracts.
- `verifier` / `critic` / `challenger` / `sec-auditor`: `verifier-guide.md`; brief + `REQUEST.md` + `CODEBASE_MAP.md` + contracts + patch or diff.
- `isolated-reviewer`: `verifier-guide.md` (Sec 5); ONLY brief + `<artifact_dir>/isolated/<task-id>/`.
- Leads (`orch-m{N}`, `program-lead`, `lead-<area>`): `lead-guide.md`; active artifacts (NOT `archive/`).
- `explorer` / `researcher`: brief rules only; brief + `REQUEST.md` + `CODEBASE_MAP.md` + repo files.

- **Concurrency and base commits:** Sequence coupled tasks via `deps`. Parallelize writes only after stubs land in Git with disjoint `--files` (use sequential `inherit` without Git or with dirty trees). State exact `<base-ref>` SHA in briefs and reset reused `share` workspaces.
- **Recall rotation:** `pm_track.py` tracks load (`routine=1`, `coupled=2`, `hard=3`) and sequence span against budgets (`shallow`: 3/35 seq; `standard`/`unknown`: 8/80 seq; `deep`: 14/140 seq; override via `--recall-tier`). When flagged, kill the stale worker after its task lands and spawn a fresh replacement with `HANDOFF.md`.
- **Teardown and orphans:** Land patches, run `complete-task`, and `kill` direct children before posting `[done]` upward (never kill to pause). On a crashed lead, post `@coordinator [orphan-cleanup] <workers>` so coordinator runs `kill-worker --force`.

## 3. Merge Queue, Quotas, Remote SSH, Isolated Review, and Cleanup

- **Board discipline:** Keep briefs, patches, reviews, and logs under `<artifact_dir>/`, enforce 2 to 5 line leaf replies with paths and exit codes, and `@mention` only the next actor.
- **Merge queue, base commit, and Git file checks:** `run-verify` records `tested_base_commit`. Before merging, run `git status --short`, `run-verify --check-files --check-code`, and `complete-task`. With a bound `repo_dir` and populated `files`, `complete-task` runs `--check-files` automatically unless a prior passing run already passed `file_check_passed` or `--skip-file-check --reason <text>` is supplied. `complete-task` rejects stale checks if `HEAD` moved past `tested_base_commit` (except `HEAD^` matching `--commit`) unless `--allow-stale-base --reason <text>` is given. Pass `--verify-log <log> --verify-cmd <cmd>` to hash real logs without rebuilding.
- **Quotas and cooldowns:** Never kill a worker solely for quota limits; wait until `waiting`, call `swarm{action:"model"}`, and run `switch-model`. Run `check-quota` or set `vendor-cooldown` on HTTP 429 so `swarm_guard.py` blocks cooled vendors. If all vendors cool down, post an unaddressed `[done] Paused until <UTC> ...` (or kill `monitor`), then set one `schedule` timer or pause for the user.
- **Remote SSH and isolated review:** Keep `<artifact_dir>` and `model-catalog.json` local; pass `--ssh-host <host> --repo-dir <remote-path>` at `init`. For isolated review, run `prepare-isolated-review`, register `add-worker --isolated-review --conversation-id <id>`, spawn fresh, and kill after one turn.
- **Escalations, recovery, and cleanup:** Act immediately on Round 1 `[blocked]` contract or brief flaws; cap local retries at 3 rounds. On restart, read `HANDOFF.md`, `schedule.json`, and `read_board{since:<last_milestone_seq>}`. Schedule cleanup waves after major feature waves, run `gc` after merges, and run `close-milestone --seq <n>`, `gc --archive-closed-milestones`, `model-stats --catalog <path>`, `validate`, and `render` at wave close.

## 4. `pm_track.py` CLI Reference (All 38 Subcommands)

Invoke `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py -f <artifact_dir>/schedule.json <subcommand> [flags]`:

- `init --project <name> [--profile adaptive] --depth <1|2|3> [--wip-author 3] [--wip-review 2] [--integrity-mode development|demo|benchmark] [--ssh-host <host>] [--repo-dir <path>] [--max-source-lines <int>] [--max-test-lines <int>] [--layer-order <csv>] [--blocked-domains <csv>]`
- `lock-request --goal <text> [--request-file <path>] [--refresh-hash] [--reason <text>]`
- `add-req --id <rid> --kind <must|should|could|wont> --title <text> [--sources <csv>] [--reason <text>] [--request-file <path>]`
- `update-req --id <rid> [--title <text>] [--kind <must|should|could|wont>] [--status <active|dropped>] [--sources <csv>] --reason <text> [--confirm-cost <low|medium|high>] [--reopen-affected] [--keep-done] [--request-file <path>] [--dry-run]`
- `confirm-intent --milestone <mid> --note <text> [--goal <text>] [--reason <text>] [--request-file <path>]`
- `add-source --id <sid> --tier <1|2|3> --locator <str> --title <text> [--verified-by <ref>]`
- `check-schema [--no-schedule] [--catalog <path>] [--artifact-dir <dir>]`
- `verify-hooks [--plugin-dir <dir>] [--use-cache]`
- `apply-plan --plan-json <json-or-file> [--render-out <path>] [--catalog <path>]`
- `add-milestone --id <mid> --title <text> [--active] [--status <planned|active|closed|completed|dropped>] [--user-check]`
- `activate-milestone --id <mid> [--deactivate-others] [--reopen] [--reason <text>]`
- `close-milestone --id <mid> [--force] [--seq <int>]`
- `drop-milestone --id <mid> --reason <text> [--detach-deps]`
- `add-task --id <tid> --milestone <mid> --title <text> --owner-worker <name> [--files <csv>] [--deps <csv>] [--complexity <routine|coupled|hard>] [--kind <feature|bugfix|refactor|spike|test>] [--competitive-group <id>] [--wave <active|future>] [--reqs <csv>] [--sources <csv>]`
- `update-task --id <tid> [--title <text>] [--milestone <mid>] [--owner-worker <name>] [--files <csv>] [--deps <csv>] [--complexity <routine|coupled|hard>] [--kind <feature|bugfix|refactor|spike|test>] [--competitive-group <id>] [--wave <active|future>] [--reqs <csv>] [--sources <csv>] [--reason <text>]`
- `cancel-task --id <tid> [--status <cancelled|replaced>] --reason <text> [--replaced-by <tid>] [--rewire-deps] [--detach-deps]`
- `set-profile --profile <name> --reason <text>`
- `set-task-status --id <tid> --status <todo|in_progress|in_review|done|blocked|replaced|cancelled> [--commit <sha>] [--reopen] [--reason <text>] [--skip-file-check] [--cascade]`
- `run-verify --task <tid> [--cmd <shell>] [--verify-log <path>] [--log-dir logs] [--cwd <dir>] [--label check] [--timeout 300.0] [--check-files] [--repo-dir <dir>] [--base <ref>] [--patch <path>] [--ssh-host <host>] [--check-code] [--max-source-lines <int>] [--max-test-lines <int>] [--layer-order <csv>] [--metrics <spec>] [--repro-fail]`
- `record-review --task <tid> --reviewer <name> --result <pass|fail> [--review-file <path>] [--round <int>]`
- `complete-task --id <tid> --reviewer <name> [--result <pass|fail>] [--review-file <path>] [--round <int>] [--commit <sha>] [--kill-worker] [--seq <int>] [--render-out <path>] [--verify-log <path>] [--verify-cmd <text>] [--check-files] [--repo-dir <dir>] [--base <ref>] [--patch <path>] [--ssh-host <host>] [--check-code] [--metrics <spec>] [--repro-checked] [--allow-stale-base] [--skip-file-check] [--reason <text>]`
- `add-worker --name <name> --parent <name> --tier <1|2|3> --role <text> --model <id> --workspace <inherit|share|branch> [--milestone <mid>] [--force] [--conversation-id <id>] [--isolated-review] [--allow-read <csv>] [--allow-write <csv>] [--artifact-dir <dir>] [--recall-tier <deep|standard|shallow>] [--catalog <path>]`
- `switch-model --name <name> --model <id> --reason <text> [--force] [--catalog <path>]`
- `kill-worker --name <name> [--force]`
- `vendor-cooldown --vendor <name> [--until <time>] [--reason <text>] [--clear]`
- `check-quota --models-json <json-or-file> [--min-pct 5.0] [--catalog <path>] [--clear-recovered]`
- `prepare-isolated-review --task <tid> --artifact-dir <dir> --sources <csv> [--worker <name>] [--conversation-id <id>] [--extra-allow-read <csv>]`
- `add-issue --id <iid> --kind <risk|assumption|issue|dependency|dead_end> --severity <low|medium|high> --title <text> --owner <name> [--milestone <mid>] [--scope <text>] [--sources <csv>]`
- `close-issue --id <iid> --resolution <text>`
- `set-metric --name <name> [--op <min|max>] [--target <float>] [--unit <text>] [--clear]`
- `set-seq --seq <int>`
- `check-code [--repo-dir <dir>] [--ssh-host <host>] [--max-source-lines <int>] [--max-test-lines <int>] [--layer-order <csv>] [--save-baseline] [--save-rules]`
- `validate [--catalog <path>] [--check-completion]`
- `render [--out PROGRESS.md] [--catalog <path>]`
- `handoff [--out HANDOFF.md] [--repo-dir <dir>] [--ssh-host <host>] [--catalog <path>]`
- `gc --artifact-dir <dir> [--dry-run] [--archive-closed-milestones] [--seq <int>] [--repo-dir <path>] [--ssh-host <host>]`
- `model-stats [--catalog <path>] [--format <json|markdown>]`
- `sync-models --models-json <json-or-file> [--catalog <path>] [--timeout 5.0] [--offline] [--api-url <url>] [--litellm-url <url>]`
