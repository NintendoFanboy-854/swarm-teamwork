# Dynamic Model Card Catalog and Vendor Prompting Protocol

Never hardcode model names, rankings, or default model assignments inside this plugin. Instead, inspect live models from `swarm{action:"models", all:true}` and maintain a lazy local profile cache updated on demand by a read-only `model-profiler` worker.

## 1. Local Cache Location and Schema

Store the user's machine-local cache outside the plugin directory so updates to the plugin never wipe local profiles and the plugin repository stays free of stale model lists:

- Recommended global cache path: `~/.gemini/config/swarm-teamwork/model-catalog.json` (on Windows: `%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`).
- **Strict cache-first rule (never re-fetch on every run):** Always read `model-catalog.json` before making any web call. Reuse all cached entries with **zero web requests** when:
  - `confidence` is `user_confirmed` (never auto-refreshed from the web unless the user explicitly asks to refresh), OR
  - `last_verified` is within **30 days** (including `unverified` private/preview models, so the coordinator never wastes web calls re-searching an unreleased model every run).
- Only query the web incrementally for **newly unseen** model IDs absent from `model-catalog.json` or expired (`> 30 days`) non-`user_confirmed` entries, and write every result back to `model-catalog.json` immediately.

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
        "Concise evidence-backed strengths"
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

Run this flow as the **first mandatory technical step in Phase 0** (before Phase 1 scoping and before planning any team roles, even when `[skip-interview]` is passed):

1. **Inspect live inventory first:** Call `swarm{action:"models", all:true}` to fetch every live model ID, display name, reasoning variant, remaining quota, and quota notes.
2. **Read local cache first (cache-first, delta-only):** Read `~/.gemini/config/swarm-teamwork/model-catalog.json` (if it exists) and compare against live models that have remaining quota or AI-credit coverage.
3. **Zero web calls for cached models:** Never re-fetch from the web for any model that is already `user_confirmed` or has `last_verified <= 30 days` (even if `unverified`). If all candidate models are already covered by cache, skip web lookup completely.
4. **Incremental web lookup only for unseen or expired models:** Only when genuinely unseen model IDs (not in `model-catalog.json`) or expired (`> 30 days`) non-`user_confirmed` entries appear and web search is permitted, run a focused read-only lookup (or short-lived `model-profiler` worker) for **only those delta IDs** and write the updated entries back to `model-catalog.json` immediately.
5. **Strict three-tier source order:**
   - **Tier 1 (Machine-readable registries):** Check public metadata feeds such as OpenRouter Models API (`https://openrouter.ai/api/v1/models`) or LiteLLM model metadata (`models.litellm.ai`) for context window, tool support, pricing (`cost_tier` and `pricing_note`), and basic positioning.
   - **Tier 2 (Official Model Cards and Prompting Guides):** Search official vendor pages for deep capability boundaries, known weaknesses, and prompting preferences:
     - Anthropic: `https://platform.claude.ai/docs/en/resources/model-cards` and `https://docs.anthropic.com/en/docs/build-with-claude/prompt-engineering/overview`
     - Google DeepMind: `https://deepmind.google/discover/model-cards/` and `https://ai.google.dev/gemini-api/docs/models/gemini`
     - OpenAI: `https://platform.openai.com/docs/models` and `https://platform.openai.com/docs/guides/prompt-engineering`
   - **Tier 3 (Independent benchmarks):** Optionally supplement with objective coding and latency benchmarks (for example Artificial Analysis) when official cards lack coding detail.
6. **Honest handling of unreleased, private, or preview models:** If a live `swarm` model ID (such as an internal preview or codename) has no verifiable public model card, **do not guess or invent capabilities or pricing**. Write an entry with `"confidence": "unverified"`, `"capability_tier": "unknown"`, `"cost_tier": "unknown"`, `"pricing_note": "unknown"`, empty `source_urls`, and explicitly flag it for user confirmation.
7. **Mandatory User Confirmation of Capabilities, Cost Tiers, and Budget Posture (No Silent Lock-In):**
   - Present a concise table of live models with quota showing `Model ID | Display Name / Variant | Live Quota | Capability Tier | Cost / Burn Tier | Confidence | Suggested Roles`.
   - Ask the user via `ask_question` to confirm or adjust the capability and cost tiers, preferred reasoning variants, and the project's **cost posture** (`quality-first`, `balanced`, or `quota-saving`, plus the plain-language escape option per [communication-rules.md](./communication-rules.md)).
   - Never silently finalize model capabilities, cost tiers, reasoning variants, or role assignments without user confirmation, unless the user already supplied exact model IDs for every role in their opening prompt.
   - Whenever the user confirms or corrects a model's capability or cost tier (especially for `unverified` preview models), write that confirmation back to `~/.gemini/config/swarm-teamwork/model-catalog.json` with `"confidence": "user_confirmed"` and today's `last_verified` date so future runs reuse it cleanly.

## 3. Role-to-Model Matching Rules (Capability + Cost Efficiency)

When proposing the Checkpoint 1 mapping table, balance capability against token cost, turn count, and remaining quota according to the user's chosen cost posture:

- **Program Lead / Orchestrator / Architecture / Hard Debugging**: Match `deep_reasoning` models with strong multi-file synthesis and planning stability. Even under a `quota-saving` posture, keep strong reasoning on architecture decisions and tricky root-cause debugging while keeping turn counts short.
- **Module Implementers**: Match `strong_coding` models with healthy remaining quota and sensible `cost_tier` for sustained edit-and-test turns; avoid burning `premium` reasoning quota on mechanical or repetitive edits.
- **Independent Verifiers / Challengers / Final Auditor**: Prefer strong reasoning models; when two or more capable model families are available, recommend cross-model pairing (a different vendor/family from the implementer) to reduce shared blind spots. Under `quota-saving`, reserve `premium` models for `final-auditor` and high-risk reviews while using `balanced` models for routine checks.
- **Read-Only Explorers / Profilers / Routine Docs**: Use `low` or `medium` `cost_tier` (`fast_high_quota`) models so broad file scans and mechanical checks do not drain scarce high-tier quota.
- **Fallback Pairing**: Every assigned role must pair with a live fallback model that currently has non-zero remaining quota (or AI-credit coverage), preferring a lower or comparable `cost_tier` fallback when quota is tight.

## 4. Vendor-Aware Brief Adaptation

When writing disk-backed worker briefs (`<artifact_dir>/briefs/<task-id>.md`), preserve identical requirements and acceptance criteria across all models, while lightly adapting formatting using `prompting_preferences` from the catalog:

- **Anthropic Claude family** (when confirmed by catalog): Organize sections with clean XML-style semantic tags (`<role>`, `<ownership>`, `<requirements>`, `<verification>`, `<handoff>`); state concrete rationale rather than repeating forceful slogans.
- **Google Gemini family** (when confirmed by catalog): Keep instructions direct, concise, and free of filler; place hard constraints and exact output formats near the top and bottom of the brief; avoid contradictory caveats.
- **OpenAI GPT family** (when confirmed by catalog): Use crisp Markdown headings, explicit numbered checklists, and unambiguous stop/escalation conditions.
- **Unknown or unverified vendor**: Use neutral, plain structured Markdown with numbered checklists and explicit file paths.
