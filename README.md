# Swarm Teamwork

English | [简体中文](README.zh-CN.md)

Swarm Teamwork is an Antigravity plugin for structured multi-agent software engineering and scientific computing across 1 to 3 worker tiers: Tier 1 (`coordinator` to leaf workers), Tier 2 (`coordinator` to wave leads to leaf workers), and Tier 3 (`coordinator` to `program-lead` to wave leads to leaf workers).

Version `2.1.1` uses `schema_version` 5, consolidates the CLI into 7 lifecycle transaction commands (`probe`, `plan`, `spawn`, `verify`, `gate`, `close-wave`, `view`), shrinks `PreToolUse` to a fast top-level coordinator startup gate, and enforces worker read/write and blind-review isolation at commit and wave-close gates using two ground-truth sources: host transcript `tool_calls` audits and filesystem/Git checks with an always-on `frozen_paths` SHA-256 baseline.

## Positioning and Boundaries

**What Swarm Teamwork is for:**

- **Multi-module software engineering and numerical solver repositories**: Fits multi-file features, incremental refactors, and scientific computing codebases (Python, C/C++/CUDA, Rust, Go, JavaScript/TypeScript, Fortran, and Julia) that benefit from directed task graphs, disjoint file ownership, multi-wave human review checkpoints, and reproducible verification logs.
- **Large non-Git data workspaces (`vcs: "fs"` and `code_roots`)**: Decouples tracked source, test, and manuscript roots (`code_roots`) from large simulation output directories using `(size, mtime_ns)` metadata-first indexing (zero bytes read for unchanged files), while keeping large data directories readable to `verifier` workers and enforcing an independent `frozen_paths` SHA-256 baseline across all VCS modes (`git`, `fs`, and `none`).
- **Right-sized scaling**: Scales down cleanly to 1-task work (skipping optional planning artifacts and `final-auditor`) and up to 3-tier multi-wave projects with optional user review pauses (`user_check` and `confirm_before_activate`).
- **Referentially transparent localization**: Choose `locale: "en"` or `"zh-CN"` at initialization (`plan` or `probe`). `probe` and `spawn` emit literal localized guide paths under `skills/swarm-teamwork/references/` or `skills/swarm-teamwork/locales/zh-CN/references/` without silently rewriting `read_file` paths.

**What Swarm Teamwork is not for:**

- **Not for trivial single-file edits or pure Q&A**: Structured multi-agent orchestration adds unnecessary overhead on one-line fixes or quick lookup questions.
- **Not a kernel-level process sandbox**: Antigravity's native `swarm` workers do not dispatch plugin `PreToolUse` hooks. `PreToolUse` guards top-level coordinator startup, Checkpoint 1 write locks (blocking repository edits until initial scope and models are locked), worker pre-registration, brief budgets, and vendor cooldowns. Worker tool and path isolation is enforced deterministically at `gate` and `close-wave` from host transcripts (`members.json` and `chunks/transcript_full` or `chunks/transcript`) plus disk and `frozen_paths` diffs.
- **Not a domain-specific solver or formal verifier**: `verify --check-code` enforces deterministic structural rules (`--layer-order` upward imports, stray temporary/cache files, and merge conflict markers) and reports AST duplicate blocks and unreferenced symbols. Domain correctness comes from project tests, adversarial probes, and metric bounds registered in `plan` and executed in `verify`.
- **No bundled hosted backend or API keys**: Uses Python 3.10+ standard library only with zero external packages. Model routing uses live models available in your Antigravity session.

## Fail-Closed `PreToolUse` Startup Launcher

`hooks.json` registers a minimal `PreToolUse` launcher (`skills/swarm-teamwork/scripts/run_guard.cmd` on Windows, `skills/swarm-teamwork/scripts/run_guard.sh` on macOS and Linux) scoped strictly to top-level lifecycle and write tools (`swarm`, `invoke_subagent`, and file-write tools). Read-only, search, board, MCP, and shell tools incur zero hook process launches.

- **Python 3.10+ discovery**: Checks `SWARM_TEAMWORK_PYTHON`, then `~/.gemini/config/swarm-teamwork/python-path.txt` (written by `pm_track.py probe --write-python-path`), then standard system, Conda/Miniforge, `uv`, and Homebrew locations.
- **Fail-closed behavior**: If Python 3.10+ is missing or `swarm_guard.py` fails, the launcher exits `0` and returns `{"decision":"deny","reason":"..."}` with exact recovery instructions.
- **Zero shadow worker state**: `runtime-guards.json` (`schema_version` 5) stores only active `schedule.json` path pointers; `swarm_guard.py` reads the active `schedule.json` directly.

## Schema v5 Upgrade Note

Version `2.1.1` uses `schema_version` 5 and drops backward compatibility with `schema_version` 4 and earlier state files (`schedule.json`, `model-catalog.json`, `runtime-guards.json`). Initialize new work cleanly with `pm_track.py plan --json <init_json>` and verify files with `pm_track.py probe --check-schema`.

## What Is Included

- [SKILL.md](skills/swarm-teamwork/SKILL.md): Lean coordinator protocol (`disable-model-invocation: true`, explicit `/swarm-teamwork` trigger only) covering enforcement boundaries, closed 12-role routing, Block A single-hop scoping interview, Block B rolling waves, reality-conflict escalation, and Block C final audit.
- Six 1:1 bilingual reference guides in `skills/swarm-teamwork/references/` (`en`) and `skills/swarm-teamwork/locales/zh-CN/references/` (`zh-CN`):
  - [setup-models-and-env.md](skills/swarm-teamwork/references/setup-models-and-env.md): Block A model catalog sync (`probe --sync-models`) and read-only `explorer` environment probing without implicit `git` execution.
  - [lead-guide.md](skills/swarm-teamwork/references/lead-guide.md): Wave lead workflow covering `view`, declarative `plan` updates, atomic `spawn`, sharded physical truth verification, `gate`, `close-wave`, and vendor cooldown handling.
  - [implementer-guide.md](skills/swarm-teamwork/references/implementer-guide.md): Author guide (`implementer`, `fixer`, `test-author`) covering evidence discipline, `code_roots` and `files` ownership, `frozen_paths`, host `[quota]` escalation rules, and non-vacuous test logs.
  - [verifier-guide.md](skills/swarm-teamwork/references/verifier-guide.md): Role-segmented verification guide (`critic`, `verifier`/`sec-auditor` with raw-data anomaly discipline and 4-category adversarial probes, unanchored `challenger`, two-stage `isolated-reviewer` with `.mp4` PNG keyframe sheet support, and Block C `final-auditor`).
  - [monitor-guide.md](skills/swarm-teamwork/references/monitor-guide.md): Dedicated monitor guide paired with builtin `swarm_monitor`, banning `run_command`, file writes, repository reads, and self `swarm{action:"model"}` switches while respecting injected `vendor_cooldowns`.
  - [technical-writing-guide.md](skills/swarm-teamwork/references/technical-writing-guide.md): On-demand guide for external papers, reports, figures, tables, and user guides covering reader boundaries, reproducible methodology, display math, literal labels, and fresh two-stage cold review.
- `skills/swarm-teamwork/scripts/pm_track.py` and `skills/swarm-teamwork/scripts/pm_track_lib/`: Python 3.10+ standard library CLI exposing 7 lifecycle commands backed by a single closed 12-role `ROLE_SPECS` table, chunked host transcript auditor, `code_roots`/`frozen_paths` engine, AST/brace code scanner, and DAG cost telemetry.
- `hooks.json`, `run_guard.cmd`, `run_guard.sh`, and `swarm_guard.py`: Minimal fail-closed top-level `PreToolUse` startup gate verified by `pm_track.py probe --verify-hooks`.
- Unit test suite in `skills/swarm-teamwork/scripts/tests/`: Modular `unittest` coverage across all 7 commands, hook probes, sanitized real-host chunked transcript replay evals, `code_roots`/`frozen_paths`, and local deployment.

## CLI Commands (7 Lifecycle Transactions)

Run `python -B skills/swarm-teamwork/scripts/pm_track.py <command> --help` for exact flags:

| Command | Core Responsibility |
| :--- | :--- |
| `probe` | Zero-side-effect environment probe, Python path cache (`--write-python-path`), top-level hook self-test (`--verify-hooks`), schema v5 check (`--check-schema`), and model catalog/quota sync (`--sync-models`, `--check-quota`). Never calls `git` unless `--vcs git` is passed. |
| `plan` | Single atomic declarative JSON transaction (`--json`) for initialization (`init`), optional `baseline_cmd` and runtime `wip_limits`, sources, metric bounds, requirements (with causal DAG rework impact and `--dry-run`), milestones (`user_check`, `confirm_before_activate`, `confirm_intent`), `lock_request` (with audited `amend_goal` and authorizing `user_seq` message sequence number), tasks, issues, and `vendor_cooldowns`. |
| `spawn` | Atomic worker registration (deterministic `--tier` derived from `--parent`), role reuse and cooldown checks, anonymized `isolated-reviewer` staging (with visual and `.mp4` keyframe sheet checks), localized brief generation emitting a single-line `board_pointer`, plus `--switch-model`, batch `--kill`, and auditable zero-contribution `--kill --discard --reason`. |
| `verify` | Task verification, registered `--baseline` checks (standalone or per-task), and adversarial probes with machine-wide `--resource-lock` mutexes, vacuous zero-case output rejection, metric evaluation, `code_roots`/`frozen_paths`/Git file checks (`--check-files`), and standalone or task-level `--check-code [--diagnose]` AST scanning (local or streamed over `--ssh-host`). |
| `gate` | Dual ground-truth commit gate: audits worker host transcripts against `ROLE_SPECS` and verifies `code_roots`/Git scope (`--check-files`) plus always-on `frozen_paths` SHA-256; records multi-lens reviews, resolves architecture challenges (`continue`, `replan`, `escalate-user`), and atomically completes tasks (`--complete`). |
| `close-wave` | Enforces wave worker and `monitor` retirement, audits wave worker transcripts (with fail-closed replacement checks for `--discard` workers) and `frozen_paths`, backfills DAG cost (`pass0`, `local_rework`, `escaped_rework`) and `model-catalog.json` stats, reports structural entropy checks against saved baselines, compacts closed waves to `archive/<milestone>/schedule_slice.json`, supports final project verification (`--check-completion`), and renders `HANDOFF.md` and `PROGRESS.md`. |
| `view` | Progressive read-only inspection (`--active`, `--all`, `--milestone`, `--task`) with `ready_tasks` and topological `parallel_layers`, empirical model stats (`--stats`), and full invariant validation (`--validate [--check-completion]`). |

## Installation

Install directly with the Antigravity CLI from GitHub:

```bash
agy plugin install https://github.com/NintendoFanboy-854/swarm-teamwork
```

Or clone manually into your Antigravity global plugins directory:

```bash
git clone https://github.com/NintendoFanboy-854/swarm-teamwork.git ~/.gemini/config/plugins/swarm-teamwork
```

Requires Python 3.10+. `git` is required only when using `vcs: "git"`.

## Usage

```text
/swarm-teamwork Build a local sync CLI with full contract tests and incremental migration
```

Skip the interactive scoping interview when requirements are already written (Block A probes, model confirmation, and read-only repo inspection still run):

```text
/swarm-teamwork [skip-interview] Implement the specification in REQUEST.md
```

## Tests and Validation

Run the standard library test suite without bytecode caches:

```bash
python -B -m unittest discover -s skills/swarm-teamwork/scripts/tests -p "test_*.py" -t skills/swarm-teamwork/scripts -v
```

Validate the plugin manifest and components with the Antigravity CLI:

```bash
agy plugin validate --strict .
```

## License

Licensed under the [MIT License](LICENSE).
