# Startup Guide: Models and Python Environments

Read ONCE at startup as `coordinator` (or a Block A `explorer` after model confirmation). Never pass it to leads, implementers, or verifiers.

## 1. Schema Check, Hook Verification, Live Sync, and Local Cache

Run two checks before spawning any worker:

1. Run `pm_track.py check-schema --no-schedule --catalog <catalog-path>` on `~/.gemini/config/swarm-teamwork/model-catalog.json` (Windows: `%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`). Omit `--no-schedule` and add `-f <artifact_dir>/schedule.json --artifact-dir <artifact_dir>` when resuming. On exit `1`, keep confirmed facts, rewrite to `schema_version` 2, and rerun until exit `0`.
2. Run `pm_track.py verify-hooks --use-cache` (optional `--plugin-dir <dir>`) to check `hooks.json` against four isolated probes (idle allow, leaf write outside scope deny, wave lead `REQUEST.md` deny, unregistered worker deny) and confirm `hook-errors.log` is empty. With `--use-cache`, a passing result is cached for 24 hours in `<guards_dir>/verify-hooks-cache.json` under a composite SHA-256 fingerprint of `hooks.json`, `swarm_guard.py`, `pm_track_lib/storage.py`, platform, `PATH`, `CONDA_PREFIX`, and resolved `python`, `python3`, and `py` binaries. Any change in those files, shell Python binaries, or a non empty `hook-errors.log` invalidates the cache and reruns all four probes automatically. Fix hook setup if exit is not `0`.

Never hardcode models. Call `swarm{action:"models", all:true}` in `coordinator` before spawning workers (even with `[skip-interview]`), then run `pm_track.py sync-models --models-json <json-or-file> --catalog <catalog-path>`.

`sync-models` fetches pricing, context windows, and `supports_vision` from OpenRouter (`https://openrouter.ai/api/v1/models`) with LiteLLM JSON fallback (`https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json`). It preserves `user_confirmed` entries and entries updated within 30 days, and tags host composite `orchestrator*` modes as `vendor: "composite"` offline.

When quotas hit `<= 5%` or HTTP 429, run `check-quota --models-json <json-or-file> --catalog <catalog-path>` to update `vendor_cooldowns` and sync `~/.gemini/config/swarm-teamwork/runtime-guards.json`.

```json
{"schema_version":2,"models":{"<exact-model-id>":{"display_name":"Label","vendor":"anthropic","reasoning_variant":"high","cost_tier":"medium","pricing_note":"$3/$15 per 1M","last_verified":"YYYY-MM-DD","confidence":"verified","variant_evidence":"variant_verified","source_tier":1,"source_urls":["https://..."],"context_window":200000,"supports_vision":true,"dimensions":{"planning_and_precision":"strong","agentic_coding":"strong","critique_discipline":"strong","long_context_recall":"deep"},"local_stats":{"tasks_total":0,"tasks_done":0,"first_pass_done":0,"total_rejection_rounds":0,"verify_runs":0,"verify_failures":0,"reviews_total":0,"reviews_rejected":0,"by_project":{}}}}}
```

## 2. Capability Dimensions, Source Tiers, Effort Ladder, and Calibration

Inspect ONLY discrete variants returned by `swarm{action:"models", all:true}`. Track `supports_vision` (`true`, `false`, or `null`), `source_tier`, and four `dimensions`:

- `planning_and_precision`, `agentic_coding`, `critique_discipline`: `strong`, `standard`, `weak`, or `unknown`.
- `long_context_recall`: `deep`, `standard`, `shallow`, or `unknown`.
- `source_tier`: `1` official vendor model cards and APIs, `2` curated feeds (OpenRouter, LiteLLM, Epoch AI, Artificial Analysis), or `3` community reports (triggers an `add-worker` warning to verify capabilities directly).

Leave unverified dimensions `"unknown"`. For unseen or expired entries (`> 30 days`, not `user_confirmed`), check public sources in order:

1. **OpenRouter or LiteLLM JSON** (`source_tier: 2`): automatic via `sync-models`.
2. **Epoch AI Benchmarking Hub** (`https://epoch.ai/benchmarks`, `source_tier: 2`): coding and reasoning scores.
3. **Artificial Analysis** (`https://artificialanalysis.ai`, `source_tier: 2`): `AA-LCR` for `long_context_recall`, cost per task, reasoning burn.
4. **Official vendor model cards** (`source_tier: 1`; Anthropic `https://platform.claude.ai/docs/en/resources/model-cards`, Google `https://deepmind.google/discover/model-cards/`, OpenAI `https://platform.openai.com/docs/models`): `MRCR`, `RULER`, `SciCode`, `SEC-bench`.

Set `variant_evidence` (`variant_verified`, `inferred_from_family`, `local_observed`, `unverified`). Run `model-stats --catalog <catalog-path>` after milestones or delivery so observed runs calibrate routing and upgrade entries to `local_observed`.

Thinking Effort Ladder: `low` for broad scans and simple docs, `medium` for single module edits and routine reviews, `high` for architecture, orchestration, contracts, edits across files, and deep verification, and `xhigh` via `swarm{action:"model"}` after repeated failures.

Show a live table (`Model ID | Variant | Quota | Vision | Plan/Code/Critique/Recall | Cost | Evidence`). Confirm models and cost preference (`quality-first`, `balanced`, `quota-saving`, plus escape option) via `ask_question` unless exact models were named upfront. Save edits as `user_confirmed` and pair fallbacks.

For broad scans or multiple model lookups, spawn a short Block A `explorer` on a low cost model after confirmation, read `<artifact_dir>/tmp/`, and kill it.

## 3. Plain Brief Layout

Use one plain Markdown layout for `<artifact_dir>/briefs/<id>.md` across all vendors because workers may switch models mid run.

## 4. Python Discovery Without `conda init`

Inspect existing Python environments without editing files or installing runtimes:

1. Check `CONDA_EXE`, `MAMBA_EXE`, `CONDA_PREFIX`, `VIRTUAL_ENV`, and `PATH` for `conda`, `mamba`, `micromamba`, `uv`, `poetry`, `pipenv`, `python`/`python3`.
2. Read `~/.conda/environments.txt` (Windows: `%USERPROFILE%\.conda\environments.txt`) for uninitialized Conda installs.
3. Check Windows (`%USERPROFILE%`, `%LOCALAPPDATA%`, `%ProgramData%` under `miniconda3`, `anaconda3`, `miniforge3`, `mambaforge`) and POSIX (`~/miniconda3`, `~/anaconda3`, `~/miniforge3`, `~/mambaforge`, `~/micromamba`, `/opt/conda`, `/opt/miniconda3`, `/opt/homebrew/Caskroom/miniforge/base`) paths, plus `uv python list`, `poetry env list --full-path`, `pipenv --venv`, and `.venv`/`venv`.

Run via the discovered binary (`<conda> run -n <env> --no-capture-output <cmd>`, `uv run`, `poetry run`, or `.venv` Python with `-B`). Offer `base`, named environments, a new isolated option, and an escape option via `ask_question` (`(Recommended)` first, preferring `.venv` or named envs over `base`).

## 5. Conditional Mainland China Mirror Guidance

Offer mirror switching ONLY when all three hold:
1. Python packages must be installed (`pip`, `uv`, `conda`, `mamba`).
2. No working mirror exists in `pip.ini`, `pip.conf`, `~/.condarc`, or `PIP_INDEX_URL`.
3. Live geolocation returns `CN` via `https://www.cloudflare.com/cdn-cgi/trace` (`loc=CN`) or `https://ipinfo.io/country` (`CN`) with a 2 to 3 second timeout. Never infer Mainland China from timezone or locale (`MO`, `HK`, `TW`, `SG` share `UTC+8` and Chinese locales).

If geolocation is blocked, offer a mirror only if a `HEAD` probe to `https://pypi.org/simple/` or an install times out. Explain in one plain sentence that a domestic university mirror serves identical packages faster without altering code. Offer `(Recommended)` CERNET (`https://mirrors.cernet.edu.cn/`, TUNA or USTC fallbacks), official sources, or an escape option via `ask_question`. Apply via `-i`/`PIP_INDEX_URL`, `--default-index`/`UV_DEFAULT_INDEX`, or `-c`/`CONDARC` and record in `DECISIONS.md` or `PLAN.md`.
