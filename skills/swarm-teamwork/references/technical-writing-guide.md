# Technical Writing and Cold-Review Guide (v1.0.0)

## 1. Reader Boundary and Reproducible Exposition

Keep internal artifacts separate from external deliverables. Never mention unshown scratch files, raw CSV column names, script variables, or internal debug notes in external text, figures, or tables.

Do not hide methodology with scaffolding. When an implementation detail (rounding, indexing, clipping, tolerances, or safeguards) affects reported results, state it in standard mathematical or methodological terms reproducible from the document alone.

## 2. Clear Math and Direct Structure

Define every unfamiliar symbol, parameter, and concept before use; show non-obvious algebraic or logical steps in order. Put multi-part equations and key conditions on display lines, not dense inline prose.

Give each paragraph one logical unit. Keep subject and main verb close, avoid nested clauses or long participial openers, keep mid-sentence dashes rare, and state setup parameters separately from outcomes when mixing blurs inputs and results.

## 3. Grounded Wording and Literal Labels

Use standard field terminology; repeat exact technical terms rather than decorative synonyms. Prefer plain verbs and nouns over filler or buzzword metaphors; keep rarer words only for real technical distinctions.

Name plot titles, axis labels, legends, table headers, and highlights literally after the measured or computed quantity. Avoid invented shorthand, opaque stacked modifiers outside reference literature, and anthropomorphic verbs implying properties absent from equations. Keep exclamation marks out of prose, headings, captions, figure labels, and highlights. Match degree words strictly to shown results.

## 4. Brief Scrubbing and Cold Review

Delegators (`coordinator`/`lead`) must state what outside readers can and cannot see and scrub raw code identifiers, CSV headers, and shorthand from briefs.

Run a fresh read-only cold review before finalizing a standalone paper, report, figure/table deliverable, or external guide. Never approve an unclear label merely because an equation defines it.
