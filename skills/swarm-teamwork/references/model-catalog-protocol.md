# Dynamic Model Card Catalog and Vendor Prompting Protocol

Never hardcode model names, rankings, or default model assignments inside this plugin. Instead, inspect live models from `swarm{action:"models", all:true}` and maintain a lazy local profile cache updated on demand by a read-only `model-profiler` worker.

## 1. Local Cache Location and Schema

Store the user's machine-local cache outside the plugin directory so updates to the plugin never wipe local profiles and the plugin repository stays free of stale model lists:

- Recommended global cache path: `~/.gemini/config/swarm-teamwork/model-catalog.json` (on Windows: `%USERPROFILE%\.gemini\config\swarm-teamwork\model-catalog.json`).
- Staleness window: treat entries older than **30 days** (`last_verified`) as stale unless the user asks to keep or refresh them.

Schema for each entry in `model-catalog.json`:

```json
{
  "schema_version": 1,
  "models": {
    "<exact-model-id>": {
      "display_name": "Human-readable model name",
      "vendor": "anthropic | google | openai | other | unknown",
      "last_verified": "YYYY-MM-DD",
      "confidence": "verified | partial | unverified",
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

## 2. Lazy Auto-Profiling Flow (`model-profiler` Worker)

Run this flow during Phase 2 right after calling `swarm{action:"models", all:true}`:

1. **Diff against local cache:** Read `~/.gemini/config/swarm-teamwork/model-catalog.json` (if it exists) and compare against the live models returned by `swarm{action:"models", all:true}` that have remaining quota or AI-credit coverage.
2. **Skip profiling if everything needed is fresh:** If the candidate models already have fresh (`<= 30 days`) entries, use them directly without extra web calls.
3. **Profile unknown or stale models on demand:** If live models are missing or stale (and web search is permitted), either run a brief read-only lookup before Checkpoint 1 or spawn a short-lived read-only `model-profiler` worker pinned to a known stable model (or the coordinator's current model) to research only the missing/stale model IDs.
4. **Strict three-tier source order:**
   - **Tier 1 (Machine-readable registries):** Check public metadata feeds such as OpenRouter Models API (`https://openrouter.ai/api/v1/models`) or LiteLLM model metadata (`models.litellm.ai`) for context window, tool support, and basic positioning.
   - **Tier 2 (Official Model Cards and Prompting Guides):** Search official vendor pages for deep capability boundaries, known weaknesses, and prompting preferences:
     - Anthropic: `https://platform.claude.ai/docs/en/resources/model-cards` and `https://docs.anthropic.com/en/docs/build-with-claude/prompt-engineering/overview`
     - Google DeepMind: `https://deepmind.google/discover/model-cards/` and `https://ai.google.dev/gemini-api/docs/models/gemini`
     - OpenAI: `https://platform.openai.com/docs/models` and `https://platform.openai.com/docs/guides/prompt-engineering`
   - **Tier 3 (Independent benchmarks):** Optionally supplement with objective coding and latency benchmarks (for example Artificial Analysis) when official cards lack coding detail.
5. **Honest handling of unreleased, private, or preview models:** If a live `swarm` model ID (such as an internal preview or codename) has no verifiable public model card, **do not guess or invent capabilities**. Write an entry with `"confidence": "unverified"`, empty `source_urls`, and note in the Checkpoint 1 role table: `"No public model card found; confirm role fit manually."`

## 3. Role-to-Model Matching Rules

When proposing the Checkpoint 1 mapping table:

- **Program Lead / Orchestrator / Architecture**: Match models with strong multi-file reasoning, structured planning, and stable long-horizon tool adherence.
- **Module Implementers**: Match strong coding models with healthy remaining quota for sustained edit-and-test turns.
- **Independent Verifiers / Challengers / Final Auditor**: Prefer strong reasoning models; when two or more capable model families are available, recommend cross-model pairing (a different vendor/family from the implementer) to reduce shared blind spots.
- **Read-Only Explorers / Profilers / Routine Docs**: Fast, high-quota models work well when deep synthesis is not needed.
- **Fallback Pairing**: Every assigned role must pair with a live fallback model that currently has non-zero remaining quota (or AI-credit coverage).

## 4. Vendor-Aware Brief Adaptation

When writing disk-backed worker briefs (`<artifact_dir>/briefs/<task-id>.md`), preserve identical requirements and acceptance criteria across all models, while lightly adapting formatting using `prompting_preferences` from the catalog:

- **Anthropic Claude family** (when confirmed by catalog): Organize sections with clean XML-style semantic tags (`<role>`, `<ownership>`, `<requirements>`, `<verification>`, `<handoff>`); state concrete rationale rather than repeating forceful slogans.
- **Google Gemini family** (when confirmed by catalog): Keep instructions direct, concise, and free of filler; place hard constraints and exact output formats near the top and bottom of the brief; avoid contradictory caveats.
- **OpenAI GPT family** (when confirmed by catalog): Use crisp Markdown headings, explicit numbered checklists, and unambiguous stop/escalation conditions.
- **Unknown or unverified vendor**: Use neutral, plain structured Markdown with numbered checklists and explicit file paths.
