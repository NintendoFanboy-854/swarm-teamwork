# Startup Playbook: Models and Python Environments

Read this playbook ONCE at startup as `coordinator` (or as a Block A Step 3 `explorer` spawned after models are confirmed). Never pass it to leads, implementers, or verifiers because setup rules waste their context window.

## 1. Live Model Inventory and Local Cache

Never hardcode model names, rankings, or defaults because available models and quotas change across environments. Run Block A Step 2 directly in `coordinator`, even with `[skip-interview]`, and never spawn a swarm worker before models are confirmed. Call `swarm{action:"models", all:true}` first to inspect live model IDs, discrete effort variants, and remaining quota.

When remaining quotas are low (`<= 5%`) or any vendor is in HTTP 429 cooldown, run `pm_track.py check-quota --models-json <json-or-file>` on the `swarm{action:"models", all:true}` output. That updates `vendor_cooldowns` in `schedule.json` and syncs `~/.gemini/config/swarm-teamwork/runtime-guards.json` so `hooks.json` blocks cooled vendors automatically.

Read `~/.gemini/config/swarm-teamwork/model-catalog.json` (Windows: `%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`) before any web lookup so repeated runs avoid redundant web latency. Reuse cached entries with zero web calls when `confidence` is `user_confirmed`, or when `last_verified` is within 30 days (including `unverified` private models).

```json
{
  "schema_version": 1,
  "models": {
    "<exact-model-id>": {
      "display_name": "Human label",
      "vendor": "anthropic | google | openai | other | unknown",
      "reasoning_variant": "low | medium | high | xhigh | thinking | default",
      "capability_tier": "deep_reasoning | strong_coding | balanced | fast_high_quota | unknown",
      "cost_tier": "low | medium | high | premium | unknown",
      "pricing_note": "Per-1M token cost, thinking burn note, or unknown",
      "last_verified": "YYYY-MM-DD",
      "confidence": "verified | partial | user_confirmed | unverified",
      "variant_evidence": "variant_verified | inferred_from_family | local_observed | unverified",
      "source_urls": ["https://..."],
      "context_window": "e.g. 200k or unknown",
      "strengths": ["Evidence-backed strengths"],
      "weaknesses": ["Known limits"],
      "best_roles": ["orchestration | architecture | implementation | verification | exploration"],
      "avoid_roles": ["Poorly suited roles"],
      "local_stats": {"tasks_total": 0, "tasks_done": 0, "first_pass_done": 0, "reviews_total": 0, "reviews_rejected": 0, "by_project": {}}
    }
  }
}
```

## 2. Effort Provenance, Thinking Ladder, and Cost Posture

Inspect ONLY discrete effort variants returned by `swarm{action:"models", all:true}` so planning never targets unavailable variants. For unseen or expired entries (`> 30 days` and not `user_confirmed`), check these sources in order and save results right away:

1. OpenRouter (`https://openrouter.ai/api/v1/models`) or LiteLLM (`models.litellm.ai`) for pricing and context windows.
2. Official vendor model cards (Anthropic `https://platform.claude.ai/docs/en/resources/model-cards`, Google `https://deepmind.google/discover/model-cards/`, OpenAI `https://platform.openai.com/docs/models`).
3. Artificial Analysis (`https://artificialanalysis.ai`) for effort score gain versus thinking token burn and latency.

Set `variant_evidence` from visible proof so confidence stays honest. Use `variant_verified` for exact variant benchmarks, `inferred_from_family` for base family data only, `local_observed` after real runs, or `unverified` when no public card exists. Never guess unknown pricing or capability tiers.

Match roles to the Thinking Effort Ladder instead of defaulting to maximum effort, because unnecessary maximum effort burns quota and slows routine work:

- `low`: broad file scans, mechanical lookups, and simple doc edits.
- `medium`: single module edits and standard code reviews.
- `high`: architecture, orchestration, contracts, edits across multiple files, and deep verification.
- `xhigh` or top variant: escalate via `swarm{action:"model"}` after repeated failure or during hard root cause debugging.

Present a concise live table (`Model ID | Variant | Live Quota | Capability | Cost Tier | Confidence / Evidence | Suggested Roles`). Ask via `ask_question` to confirm tiers and choose cost posture (`quality-first`, `balanced`, `quota-saving`, plus a plain escape option). Skip only if the user gave exact model IDs for every role upfront. Save confirmed edits as `user_confirmed` and pair each role with a fallback model.

After models are confirmed, `coordinator` may spawn a temporary read-only `explorer` on a confirmed low cost model for broad codebase or environment discovery. This helps on large repos or `[skip-interview]` runs. Have it write a short factual summary under `<artifact_dir>/tmp/`, then kill it once read so raw output stays out of `coordinator` context.

## 3. Plain Brief Layout

Use one plain, structured Markdown layout for every worker brief (`<artifact_dir>/briefs/<id>.md`) across all vendors. Keep exact task scope, assigned files, read allowlist, verification commands, and receipt format identical regardless of which model runs the worker, because workers may switch models mid-run.

## 4. Python Environment Discovery Without `conda init`

When the project uses Python or Python tooling, inspect existing environments in read-only mode without automatically installing runtimes because unapproved installs can corrupt the host machine:

1. Check `CONDA_EXE`, `MAMBA_EXE`, `CONDA_PREFIX`, `VIRTUAL_ENV`, and `PATH` for `conda`, `mamba`, `micromamba`, `uv`, `poetry`, `pipenv`, and `python` or `python3`.
2. Read `~/.conda/environments.txt` (Windows: `%USERPROFILE%\.conda\environments.txt`) because uninitialized Conda installs omit `conda` from `PATH`.
3. Check standard paths on Windows (`%USERPROFILE%`, `%LOCALAPPDATA%`, `%ProgramData%` under `miniconda3`, `anaconda3`, `miniforge3`, `mambaforge`) and POSIX (`~/miniconda3`, `~/anaconda3`, `~/miniforge3`, `~/mambaforge`, `~/micromamba`, `/opt/conda`, `/opt/miniconda3`, `/opt/homebrew/Caskroom/miniforge/base`).
4. Check `uv python list`, `poetry env list --full-path`, `pipenv --venv`, and local `.venv` or `venv` directories.

Run commands directly via the discovered binary (`<conda> run -n <env> --no-capture-output <cmd>`, `uv run <cmd>`, `poetry run <cmd>`, or `.venv` Python) so shells work without `conda init`. Present `base`, named environments, a new isolated environment option, and a plain escape option via `ask_question` (`(Recommended)` first, preferring `.venv` or a named environment over `base`). If none exist, report checked paths and ask before installing.

## 5. Conditional Mainland China Mirror Guidance

Offer mirror switching ONLY when all three conditions hold:

1. The task must install Python packages (`pip`, `uv`, `conda`, or `mamba`).
2. No working mirror is configured in `pip.ini`, `pip.conf`, `~/.condarc`, or `PIP_INDEX_URL`.
3. Live IP geolocation returns ISO code `CN` via `https://www.cloudflare.com/cdn-cgi/trace` (`loc=CN`) or `https://ipinfo.io/country` (`CN`) with a 2 to 3 second timeout. Never infer Mainland China from timezone or locale because users in `MO`, `HK`, `TW`, `SG`, and elsewhere share `UTC+8` and Chinese locales.

If geolocation is blocked by policy, offer a mirror only if a `HEAD` probe to `https://pypi.org/simple/` or an install times out. When triggered, explain in one plain sentence that a domestic university mirror fetches identical packages from nearby servers without altering project code.

Offer via `ask_question`: `(Recommended)` CERNET (`https://mirrors.cernet.edu.cn/`, with TUNA or USTC fallbacks), official sources untouched, or a plain escape option. Apply via command flags or env vars (`-i`/`PIP_INDEX_URL`, `--default-index`/`UV_DEFAULT_INDEX`, `-c`/`CONDARC`) so global host configs stay untouched, and record the choice in `DECISIONS.md` (or `PLAN.md` on small single wave tasks).
