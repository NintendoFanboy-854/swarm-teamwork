# Startup Guide: Models and Environment (v0.9.0)

Read once in Block A as `coordinator` or Block A `explorer` (never pass to leads, implementers, or verifiers). Invoke tracker commands via `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py -f <artifact_dir>/schedule.json <cmd>` (omit `-f` for `--no-schedule`, `verify-hooks`, and `sync-models`). Verify model, repository, and environment facts with tools or files before relying on memory; cite concrete sources (official model cards, live catalog output, file paths, or command logs with exit codes), match degree words to observed evidence, write `"cannot be confirmed"` with missing evidence when unverified, and use plain peer wording with zero exclamation marks.

## 1. Schema Check (`schema_version` 3) and Hook Verification (Coordinator only)

1. Run `check-schema --no-schedule --catalog <catalog-path>` on `~/.gemini/config/swarm-teamwork/model-catalog.json` (Windows: `%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`). Omit `--no-schedule` and add `-f <artifact_dir>/schedule.json --artifact-dir <artifact_dir>` when resuming. Version `0.9.0` drops `schema_version` 1 and 2 compatibility; on exit `1`, preserve confirmed facts, rewrite cleanly to `schema_version` 3, and rerun until exit `0`.
2. Run `verify-hooks --use-cache`. It confirms runtime rules allow idle sessions, deny out-of-scope worker writes, deny worker writes to `REQUEST.md`, deny unregistered spawns once `schedule.json` exists (after `init` or when resuming an existing project), and keep the hook error log empty. On a new project, optional Block A `explorer` and `critic` workers run before `init` creates `schedule.json` and must be killed before Checkpoint 1; when resuming an existing project (`schedule.json` already exists) or anytime after `init`, register every worker (including `explorer` or `critic`) via `add-worker` before calling `swarm{action:"add"}` and record `kill-worker` when killing them. Passing checks cache 24 hours unless plugin files, Python paths, or error logs change.

## 2. Live Model Sync and Vendor Cooldowns (Coordinator only)

Never hardcode model IDs or rely on memory for live API or model specs. Call `swarm{action:"models", all:true}` in `coordinator`, then run `sync-models --models-json <json-or-file> --catalog <catalog-path>`.

`sync-models` fetches pricing, context windows, and `supports_vision` from OpenRouter (LiteLLM fallback) into `model-catalog.json` (`schema_version: 3`), preserving `user_confirmed` entries and entries updated within 30 days. Inspect live quotas from `swarm{action:"models", all:true}` (plus `vendor_cooldowns` in `schedule.json` when resuming). Once `schedule.json` exists (after `init` or when resuming), run `check-quota --models-json <json-or-file> --catalog <catalog-path>` when quota hits `<= 5%` (default `--min-pct 5.0` wrap-up reserve; or run `vendor-cooldown --vendor <name> --until <duration-or-iso>` on HTTP 429).

Track discrete variants with `supports_vision`, `source_tier` (`1` official cards, `2` OpenRouter/LiteLLM/Epoch AI/Artificial Analysis, `3` community), and `dimensions` (`planning_and_precision`, `agentic_coding`, `critique_discipline`: `strong|standard|weak|unknown`). Leave unverified fields `"unknown"` and calibrate via `model-stats`.

Match effort (`low`, `medium`, `high`, or `xhigh` after repeated failures) to scope. Present pricing, context, vision, quota, and capability evidence with concrete sources, then confirm models and cost preference via `ask_question` unless named upfront.

## 3. Read-Only Repo, Python, and Mirror Checks (Coordinator or explorer)

Verify repo layout, build tools, `git status` (or non-Git `--vcs snapshot` / `--frozen-paths` / `--denied-paths` needs), and Python environments with read-only commands without edits or installs:

1. Check `CONDA_EXE`, `MAMBA_EXE`, `CONDA_PREFIX`, `VIRTUAL_ENV`, `PATH`, `~/.conda/environments.txt`, Conda/Miniforge folders, `uv`, `poetry`, `pipenv`, and `.venv`/`venv` without `conda init`.
2. Run Python with `-B` (zero `__pycache__`). Prefer `.venv` or named environments over `base`.
3. Offer a domestic mirror ONLY when installs are needed, none is configured, and live geolocation (`https://www.cloudflare.com/cdn-cgi/trace` `loc=CN` or `https://ipinfo.io/country` `CN`) confirms Mainland China (never infer from timezone/locale). If blocked, offer a mirror only if `https://pypi.org/simple/` times out.

## 4. Explorer Allowlist and Summary

- **Read allowlist**: Your brief, the repository (read-only), and read-only `~/.gemini/config/swarm-teamwork/model-catalog.json` (Windows: `%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`) for pricing, context, and capability facts (never `archive/`).
- **Write boundary**: Write ONLY `<artifact_dir>/tmp/env-summary.md`; make zero repository edits, package installs, or tracker mutations.
- **Output**: As Block A `explorer`, write repo layout, Python commands, and pricing/context facts to `<artifact_dir>/tmp/env-summary.md`, post a 2 to 5 line `[done]` receipt to `@coordinator`, and call `swarm_wait`.
