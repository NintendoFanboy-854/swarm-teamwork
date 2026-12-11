# Dynamic Model Card Catalog and Vendor Prompting Protocol

Never hardcode model names, rankings, or default model assignments inside this plugin. Instead, inspect live models from `swarm{action:"models", all:true}` and maintain a local profile cache updated on demand by a read-only `model-profiler` worker.

## 1. Local Cache Location and Schema

Store the user's machine-local cache outside the plugin directory so plugin updates never wipe local profiles and the repository stays free of stale model lists:

- Recommended global cache path: `~/.gemini/config/swarm-teamwork/model-catalog.json` (on Windows: `%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`).
- **Read local cache before any web lookup:** Always read `model-catalog.json` first. Reuse cached entries with **zero web requests** when:
  - `confidence` is `user_confirmed` (never refreshed from the web unless the user asks to refresh), OR
  - `last_verified` is within **30 days** (including `unverified` private or preview models, so the coordinator avoids re-searching unreleased models every run).
- Query the web only for unseen model IDs absent from `model-catalog.json` or expired (`> 30 days`) entries that are not `user_confirmed`. Write every result back to `model-catalog.json` right away.

Schema for each entry in `model-catalog.json`:

```json
{
  "schema_version": 1,
  "models": {
    "<exact-model-id>": {
      "display_name": "Human-readable model name",
      "vendor": "anthropic | google | openai | other | unknown",
      "reasoning_variant": "high | medium | low | thinking | default",
      "capability_tier": "deep_reasoning | strong_coding | balanced | fast_high_quota | unknown",
      "cost_tier": "low | medium | high | premium | unknown",
      "pricing_note": "e.g. OpenRouter/vendor per-1M token cost or quota burn note, or unknown",
      "last_verified": "YYYY-MM-DD",
      "confidence": "verified | partial | user_confirmed | unverified",
      "source_urls": [
        "https://..."
      ],
      "context_window": "e.g. 200k or unknown",
      "strengths": [
        "Concise strengths supported by evidence"
      ],
      "weaknesses": [
        "Known limits or failure modes from model cards or benchmarks"
      ],
      "best_roles": [
        "orchestration | architecture | implementation | verification | exploration"
      ],
      "avoid_roles": [
        "Roles where this model is a poor fit"
      ],
      "prompting_preferences": [
        "Concrete formatting or instruction habits from the vendor's prompting guide"
      ]
    }
  }
}
```

## 2. Priority 1 Upfront Discovery, Profiling, and Tier Confirmation

Run this flow as the **first mandatory technical step in Block A**, before Block B scoping and before planning any team roles. Run it even when `[skip-interview]` is passed:

1. **Inspect live inventory first:** Call `swarm{action:"models", all:true}` to fetch every live model ID, display name, reasoning variant, remaining quota, and quota note.
2. **Read local cache first (unseen or expired models only):** Read `~/.gemini/config/swarm-teamwork/model-catalog.json` if it exists. Compare it against live models that have remaining quota or AI credit coverage.
3. **Zero web calls for cached models:** Never re-fetch from the web for any model that is `user_confirmed` or has `last_verified <= 30 days` (even if `unverified`). If the cache already covers all candidate models, skip web lookup.
4. **Incremental web lookup for unseen or expired models:** Run a focused read-only web lookup (or temporary `model-profiler` worker) only when unseen model IDs or expired (`> 30 days`) entries appear and web search is permitted. Query only those missing or expired IDs, then write the updated entries back to `model-catalog.json`.
5. **Strict three-tier source order:**
   - **Tier 1 (Public metadata feeds):** Check OpenRouter Models API (`https://openrouter.ai/api/v1/models`) or LiteLLM model metadata (`models.litellm.ai`) for context window, tool support, and pricing (`cost_tier` and `pricing_note`).
   - **Tier 2 (Official Model Cards and Prompting Guides):** Search official vendor pages for capability boundaries, known weaknesses, and prompting preferences:
     - Anthropic: `https://platform.claude.ai/docs/en/resources/model-cards` and `https://docs.anthropic.com/en/docs/build-with-claude/prompt-engineering/overview`
     - Google DeepMind: `https://deepmind.google/discover/model-cards/` and `https://ai.google.dev/gemini-api/docs/models/gemini`
     - OpenAI: `https://platform.openai.com/docs/models` and `https://platform.openai.com/docs/guides/prompt-engineering`
   - **Tier 3 (Independent benchmarks):** Supplement with objective coding and latency benchmarks (for example Artificial Analysis) when official cards lack coding detail.
6. **Honest handling of unreleased, private, or preview models:** If a live `swarm` model ID (such as an internal preview or codename) has no verifiable public model card, do not guess capabilities or pricing. Write `"confidence": "unverified"`, `"capability_tier": "unknown"`, `"cost_tier": "unknown"`, `"pricing_note": "unknown"`, empty `source_urls`, and flag it for user confirmation.
7. **Mandatory User Confirmation of Capabilities, Cost Tiers, and Budget Posture:**
   - Present a concise table of live models with quota showing `Model ID | Display Name / Variant | Live Quota | Capability Tier | Cost / Burn Tier | Confidence | Suggested Roles`.
   - Ask the user via `ask_question` to confirm or adjust capability tiers, cost tiers, reasoning variants, and the project **cost posture** (`quality-first`, `balanced`, or `quota-saving`, plus the plain escape option per [communication-rules.md](./communication-rules.md)).
   - Never silently finalize model capabilities, cost tiers, reasoning variants, or role assignments without user confirmation. Skip this question only if the user already supplied exact model IDs for every role in their opening prompt.
   - Whenever the user confirms or corrects a model's capability or cost tier (especially for `unverified` models), save it to `~/.gemini/config/swarm-teamwork/model-catalog.json`. Set `"confidence": "user_confirmed"` and today's `last_verified` date so future runs reuse it.

## 3. Matching Roles to Models (Capability and Cost Efficiency)

When proposing the Checkpoint 1 role mapping table, balance capability against token cost, turn count, and remaining quota according to the chosen cost posture:

- **Program Lead / Orchestrator / Architecture / Hard Debugging**: Match `deep_reasoning` models with strong multi-file synthesis and planning stability. Even under `quota-saving`, keep strong reasoning on architecture decisions and root-cause debugging while keeping turn counts short.
- **Module Implementers**: Match `strong_coding` models with healthy remaining quota and sensible `cost_tier` for sustained edit and test turns. Avoid spending `premium` reasoning quota on mechanical or repetitive edits.
- **Independent Verifiers / Challengers / Final Auditor**: Prefer strong reasoning models. When two or more capable model families are available, recommend cross-model pairing (a different vendor or family from the implementer) to reduce shared blind spots. Under `quota-saving`, reserve `premium` models for `final-auditor` and high-risk reviews while using `balanced` models for routine checks.
- **Read-Only Explorers / Profilers / Routine Docs**: Use `low` or `medium` `cost_tier` (`fast_high_quota`) models so broad file scans and mechanical checks do not drain scarce high-tier quota.
- **Fallback Pairing**: Pair every assigned role with a live fallback model that has non-zero remaining quota (or AI credit coverage). Prefer a lower or comparable `cost_tier` fallback when quota is tight.

## 4. Formatting Briefs for Each Vendor

When writing worker briefs stored on disk (`<artifact_dir>/briefs/<task-id>.md`), keep requirements and acceptance criteria identical across all models. Adapt only the layout using `prompting_preferences` from the catalog:

- **Anthropic Claude family** (when confirmed by catalog): Organize sections with clean XML-style semantic tags (`<role>`, `<ownership>`, `<requirements>`, `<verification>`, `<handoff>`). State concrete rationale rather than repeating forceful slogans.
- **Google Gemini family** (when confirmed by catalog): Keep instructions direct, concise, and free of filler. Place hard constraints and exact output formats near the top and bottom of the brief, and avoid contradictory caveats.
- **OpenAI GPT family** (when confirmed by catalog): Use crisp Markdown headings, explicit numbered checklists, and unambiguous stop or escalation conditions.
- **Unknown or unverified vendor**: Use neutral, plain structured Markdown with numbered checklists and explicit file paths.
