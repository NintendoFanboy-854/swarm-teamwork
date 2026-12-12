# Model Profiling, Effort Provenance, and Thinking Ladder

Never hardcode model names, rankings, or default assignments inside this plugin. Inspect live models via `swarm{action:"models", all:true}` as Priority 1 in Block A (even when `[skip-interview]` is set) and cache profiles locally.

## 1. Local Cache First and Schema

Store the machine cache outside the plugin directory at `~/.gemini/config/swarm-teamwork/model-catalog.json` (Windows: `%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`). Read this file before any web lookup.

Reuse cached entries with zero web calls when `confidence` is `user_confirmed`, or when `last_verified` is within 30 days (including `unverified` private or preview models). Query the web only for unseen model IDs or expired entries (`> 30 days`) that are not `user_confirmed`, then save results back right away.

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
      "strengths": ["Strengths backed by evidence"],
      "weaknesses": ["Known limits or failure modes"],
      "best_roles": ["orchestration | architecture | implementation | verification | exploration"],
      "avoid_roles": ["Roles that fit poorly"],
      "prompting_preferences": ["Vendor formatting preferences"],
      "local_stats": {"tasks_total": 0, "tasks_done": 0, "first_pass_done": 0}
    }
  }
}
```

## 2. Provenance by Effort Variant

Inspect ONLY the discrete effort variants actually returned by `swarm{action:"models", all:true}`. Never invent or extrapolate effort levels that the platform omits.

Check sources in strict order for unseen or expired models:

1. OpenRouter (`https://openrouter.ai/api/v1/models`) or LiteLLM (`models.litellm.ai`) for pricing and context windows.
2. Official vendor model cards and prompting guides (Anthropic `https://platform.claude.ai/docs/en/resources/model-cards`, Google `https://deepmind.google/discover/model-cards/`, OpenAI `https://platform.openai.com/docs/models`).
3. Artificial Analysis (`https://artificialanalysis.ai`) for adjacent effort score gain versus thinking token burn and latency.

Set `variant_evidence` honestly based on available proof. Use `variant_verified` when public benchmarks test that exact effort variant, or `inferred_from_family` when only the base family has data. Use `local_observed` once updated from real runs via `pm_track.py model-stats --catalog <path>`, or `unverified` for private models with no public card. Never guess unknown pricing or capability tiers.

## 3. Thinking Effort Ladder and Cost Posture

Do not default to maximum thinking effort when a lower available variant fits the task cleanly:

- `low`: mechanical lookups, broad file scans, and routine documentation edits.
- `medium`: routine edits in one module and standard code reviews.
- `high`: architecture, orchestration, frozen contracts, changes across multiple files, and deep verification.
- `xhigh` or top available tier: escalate via `swarm{action:"model"}` after repeated failure or during hard root cause debugging.

Present a concise live table (`Model ID | Variant | Live Quota | Capability | Cost Tier | Confidence / Evidence | Suggested Roles`). Ask via `ask_question` to confirm tiers and choose a cost posture (`quality-first`, `balanced`, or `quota-saving`, plus the plain escape option per [comm-core.md](./comm-core.md)). Skip only if the user gave exact model IDs for every role upfront. Save confirmed edits as `user_confirmed` and pair each role with a live fallback model.

## 4. Vendor Brief Layouts

Keep requirements and acceptance checks identical across models. Adapt only disk brief layout (`<artifact_dir>/briefs/<task-id>.md`) using catalog `prompting_preferences`:

- **Anthropic**: Use clean XML sections (`<role>`, `<ownership>`, `<requirements>`, `<verification>`, `<handoff>`) with concise rationale.
- **Google Gemini**: Keep wording direct and concise; place hard constraints and exact output formats near the top and bottom.
- **OpenAI**: Use crisp Markdown headings, numbered checklists, and explicit stop or escalation rules.
- **Unknown or unverified**: Use plain structured Markdown with numbered checklists and exact file paths.
