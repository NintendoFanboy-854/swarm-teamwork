# Technical Writing and Cold-Review Guide (v0.9.0)

`coordinator` or a wave lead assigns this guide alongside a worker's role guide when drafting, editing, plotting, or reviewing standalone external deliverables: papers, abstracts, highlights, figures, plots, tables, captions, technical reports, or external guides.

## 1. Reader Boundary and Reproducible Exposition

Keep internal workspace artifacts separate from what outside readers see. Never mention unshown scratch files, raw CSV column names, script variable names, or internal debugging notes in external text, figures, or tables.

Do not confuse hiding internal scaffolding with hiding methodology. If an implementation detail (rounding, indexing, clipping, tolerances, or numerical safeguards) affects reported results, state it in standard mathematical or methodological terms reproducible from the document alone.

## 2. Clear Math and Direct Structure

Define every unfamiliar symbol, parameter, and concept before use, and show non-obvious algebraic or logical steps in order. Place multi-part equations and key conditions on display lines rather than packing dense inline formulas into prose.

Give each paragraph one logical unit (a claim plus its grounds or caveat). Keep subject and main verb close together, avoid nested clauses or long participial openers, keep mid-sentence dash interruptions rare, and state setup parameters separately when mixing setup with outcomes blurs inputs and results.

## 3. Grounded Wording and Literal Labels

Use standard field terminology and repeat exact technical terms instead of decorative synonyms. Prefer plain verbs and nouns over academic filler or buzzword metaphors; keep rarer words only for real technical distinctions.

Name plot titles, axis labels, legends, table headers, and highlights literally after the measured or computed quantity shown. Avoid invented shorthand, opaque stacked modifiers outside reference literature, and anthropomorphic verbs or object metaphors implying properties absent from the equations.

Keep prose, headings, captions, figure labels, and highlights free of exclamation marks, and match degree words strictly to shown results.

## 4. Brief Scrubbing, Cold Review, and Pre-Delivery Check

Delegators (`coordinator` or `lead`) must state what outside readers can and cannot see and scrub raw code identifiers, CSV headers, and informal shorthand from briefs because workers copy brief strings into deliverables.

Before finalizing a standalone paper, report, figure/table deliverable, or external guide, run a fresh read-only cold review (`verifier` or `isolated-reviewer` via `prepare-isolated-review`) reading ONLY the deliverable (or `<artifact_dir>/isolated/<task-id>/`), brief, this guide, and its role guide, with no source code, raw logs, or prior history. Never approve an unclear label merely because an equation defines it.

Pre-Delivery Check:
1. **Boundary and reproducibility**: No internal leaks; result-affecting methodology reproducible.
2. **Exposition and math**: Defined symbols, explicit steps, display math, direct sentences.
3. **Wording and labels**: Standard terms, literal labels, calibrated scope, zero exclamation marks.
4. **Delegation and cold review**: Scrubbed briefs; fresh read-only cold review passed.
