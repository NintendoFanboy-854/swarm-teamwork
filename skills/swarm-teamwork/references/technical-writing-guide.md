# Technical Writing Guide (v1.1.0)

## 1. Reader Boundary and Reproducibility

Exclude internal artifacts from external text, figures, tables (scratch files, raw CSV columns, script variables, debug notes).

State result-affecting details (rounding, indexing, clipping, tolerances, safeguards) in standard reproducible math/methods.

## 2. Math and Structure

Define unfamiliar symbols, parameters, concepts first; show non-obvious steps in order; display multi-part equations/key conditions.

One logical unit/paragraph; subject near verb; minimal nested clauses/dashes; no long participial openers; setup separate from outcomes.

## 3. Wording and Labels

Repeat exact field terms, not synonyms; plain words over filler/buzzwords, rarer terms only for real distinctions.

Label titles, axes, legends, headers, highlights literally by measured/computed quantity; ban invented shorthand, stacked modifiers, non-equation anthropomorphic verbs, exclamation marks; match scope to results.

## 4. Briefs and Cold Review

Delegators (`coordinator`/`lead`) set reader visibility; scrub code IDs, CSV headers, shorthand from briefs.

Cold-review standalone papers, reports, figures/tables, guides fresh, read-only; reject unclear labels even if equation-defined.
