# Technical Writing Guide (v2.1.2)

On-demand guide attached alongside a role guide for standalone papers, technical reports, figures, tables, READMEs, and user guides.

## 1. Reader Boundary and Reproducibility

- Exclude internal workspace artifacts from external prose, figures, and tables (scratch files, raw CSV column headers, internal script variable names, debug logs, and private machine paths).
- State every implementation detail that affects reported results (rounding, indexing, clipping, tolerances, and numerical safeguards) in standard reproducible mathematical or methodological terms.

## 2. Quantitative Consistency, Math, and Structure

- Reconcile every headline number, sign, extremum, and trend against the exact plotted observable definition (never mixing a subset with a total) and primary curves, tables, and fields before polishing prose; block delivery on any unphysical value, contradiction, or undefined acronym.
- Define every unfamiliar symbol, parameter, and concept before use; show non-obvious algebraic or logical steps in order; place multi-part equations and key conditions on display lines.
- Keep one clear logical unit per paragraph, subject near main verb, minimal nested clauses, and setup parameters separate from outcomes.

## 3. Grounded Wording and Literal Labels

- Repeat exact field terms instead of decorative synonyms; prefer plain verbs and nouns over filler or buzzwords.
- Name plot titles, axis labels, legends, table headers, and highlights literally after the measured or computed quantity shown; avoid invented shorthand, stacked modifiers, anthropomorphic verbs for mathematical objects, exclamation marks, and em-dashes.
- Match scope and strength strictly to verified results shown inside the deliverable.
- Learn from exemplar papers by auditing the scientific causal chain (where prior models fail, how the new derivation resolves that mechanism, what each test case probes, and where approximations break down), never by turning surface footprints (abstract word counts, caption sentence counts, or page-to-figure ratios) into mechanical quotas.

## 4. Scrubbed Briefs and Two-Stage Cold Review

- Delegators (`coordinator` and `lead`) specify reader visibility and scrub code variable names, CSV headers, and informal shorthand from briefs before delegation.
- Run a fresh read-only cold review (`isolated-reviewer`) passing only the deliverable and guides (no workspace source code, raw logs, or chat history) in two ordered stages: Stage 1 independent quantitative and physical check (hard blocker), then Stage 2 reader boundary, exposition, and literal-label check.
