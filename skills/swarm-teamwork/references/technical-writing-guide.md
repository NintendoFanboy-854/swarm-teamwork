# Technical Writing and Cold-Review Guide (v1.0.2)

## 1. Reader Boundary and Reproducible Exposition

Separate internal artifacts from external deliverables. Never cite unshown scratch files, raw CSV columns, script variables, or debug notes in external text, figures, or tables.

Do not hide methodology with scaffolding. State result-affecting details (rounding, indexing, clipping, tolerances, safeguards) in standard reproducible math or methods.

## 2. Clear Math and Direct Structure

Define unfamiliar symbols, parameters, and concepts before use; show non-obvious steps in order. Put multi-part equations and key conditions on display lines.

Keep one logical unit per paragraph, subject close to main verb, minimal nested clauses/dashes, no long participial openers, and setup parameters separate from outcomes.

## 3. Grounded Wording and Literal Labels

Repeat standard field terms over synonyms; prefer plain words over filler/buzzwords, keeping rarer terms only for real distinctions.

Name titles, axes, legends, headers, and highlights literally after the measured/computed quantity. Avoid invented shorthand, stacked modifiers, anthropomorphic verbs absent from equations, and exclamation marks; match scope words to shown results.

## 4. Brief Scrubbing and Cold Review

Delegators (`coordinator`/`lead`) define reader visibility and scrub code identifiers, CSV headers, and shorthand from briefs.

Run a fresh read-only cold review before finalizing any standalone paper, report, figure/table, or external guide; reject unclear labels even if equation-defined.
