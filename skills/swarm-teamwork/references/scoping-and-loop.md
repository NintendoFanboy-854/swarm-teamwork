# Scoping, Process Building Blocks, and Live Replanning

Software engineering is a non-linear state loop, not a rigid upfront pipeline. Use this guide in Block B to run plain scoping, compose process blocks, enforce the Active-Wave Horizon Rule, and replan through `pm_track.py`.

## 1. Plain Scoping, Grounding, and Core Goal

Skip interactive scoping only when `[skip-interview]` is passed. Otherwise ask one question at a time via `ask_question` with your grounded `(Recommended)` option first, plain definitions, and a plain escape option per [comm-core.md](./comm-core.md).

When external libraries, APIs, standards, or trade-offs are involved and network access is allowed, run targeted `search_web` checks so recommendations rest on verified facts.

Lock the **One-Sentence Core Goal** at the top of `REQUEST.md` before ending scoping. If the team cannot state the requirement in one clear plain sentence, scoping is not finished. Every tier treats that sentence as the stable target.

Treat `PLAN.md` and `schedule.json` under **Reality Beats Plan**: both files are provisional working hypotheses. Update them live through `pm_track.py` whenever real code, test, or environment evidence contradicts them.

## 2. Five Composable Process Building Blocks

Evaluate the active scope along four axes (requirement clarity, technical uncertainty, correctness and security rigor, and module coupling). Combine or switch these five blocks across waves and record shifts with `pm_track.py set-profile`:

| Building Block | When to Apply or Combine | Workflow Shape | Conditional Checkpoint |
| :--- | :--- | :--- | :--- |
| **Focused** | Localized change with clear goals and low risk. | Single wave; one author and independent verifier (1 tier). | Checkpoints 1 and 2 only. |
| **Spiral (Spike-First)** | High technical uncertainty or unproven approach. | Bounded disposable spike prototype in scratch or isolated branch first; discard or rewrite before formal tasks. | Pause if the spike disproves a core assumption. |
| **Contract-First V-Model** | Multiple modules, strict specs, or high correctness rigor. | Freeze `CONTRACTS.md` and baseline tests first; run parallel authors on disjoint files wave by wave. | Pause if external contracts need user sign-off. |
| **Strangler Migration** | Legacy refactor or framework upgrade. | Add characterization tests locking current behavior first; replace modules in small reversible steps. | Pause if legacy behavior contradicts `REQUEST.md`. |
| **Investigation / Review** | Debugging root causes, audits, or design critique. | Parallel explorers or reviewers on distinct angles plus one synthesis auditor checking cited evidence. | Checkpoints 1 and 2 only. |

**Concurrency limits, context dependencies, and context pollution:**

- Never force parallelism on tightly coupled modules, shared state edits, or sequential discovery chains. Run those tasks single-threaded in order, and parallelize writes only when `CONTRACTS.md` is frozen, the target is a Git repository, and `pm_track.py validate` confirms disjoint file ownership. Fall back to single-threaded `workspace: "inherit"` on non-Git or dirty workspaces.
- Respect context dependencies when splitting tasks. If task B depends heavily on subtle invariants or trade-offs discovered during task A, keep B in the same worker while its context stays clean. When switching to a fresh worker or across waves, write an explicit handoff note stating exact changed interfaces, invariants, and pitfalls rather than a vague summary.
- Prevent context pollution by omitting unrelated micro-guides, archived waves, and noisy board chatter from worker briefs, and by pruning finished intermediate files via `pm_track.py gc`.

## 3. Active-Wave Horizon, Five Artifacts, and Critique Before Coding

Keep future milestones coarse and provisional (`status: "planned"`) in `PLAN.md` and `schedule.json`. Register concrete tasks (`add-task` with disjoint `--files`, dependencies, and PERT estimates) strictly for the immediate `active` wave.

Store five shared artifacts inside `<artifact_dir>/`:

- `REQUEST.md`: One-Sentence Core Goal, `MUST`/`SHOULD`/`COULD`/`WONT` criteria, and Assumptions synced with RAID.
- `DECISIONS.md`: Append-only ADRs and 3 to 5 line wave retrospectives.
- `CONTRACTS.md`: Frozen interfaces and ownership boundaries.
- `PLAN.md`: Provisional active wave roadmap and approved model mapping table.
- `PROGRESS.md`: Generated strictly by `pm_track.py render` (never hand-edited).

Repeat the same cycle of five steps (`clarify -> draft or build -> independent external verification -> refine defects -> reflect and reshape`, capped at 3 rounds) at every scale. For complex `REQUEST.md`, `CONTRACTS.md`, or `PLAN.md` drafts, run an independent critic before coding or Checkpoint 1 to catch contradictions, missing failure modes, and untestable claims.

## 4. Free Transitions, Revision Routing, and Integrity Modes

Move freely across `Scoping <-> Discovery / Spike <-> Contracts & Active-Wave Plan <-> Execution & Small-Batch Integration <-> Independent Verification & Critique <-> Reflect & Live Replan` as evidence arrives. Route revisions through [pm_track.py](../scripts/pm_track.py) so `PROGRESS.md` Section 8 (`Plan Evolution Log`) logs every update:

- **Tactical**: Localized fix or unfinished task adjustment (`update-task`).
- **Operational**: Bounded task split, new edge case, or replacement (`add-task`, `update-task`, `supersede-task --rewire-deps --replaced-by <id>` or `--detach-deps`).
- **Strategic**: Scope, architecture, or process pivot (`set-profile`, `drop-milestone`, `add-milestone`, `activate-milestone --deactivate-others`, plus updated `REQUEST.md`, `DECISIONS.md`, and `CONTRACTS.md`).

Confirm the **integrity mode** during scoping and record it in `REQUEST.md`:

- `development` (default): Forbid fabricated output, mocked passes, weakened assertions, and stub code. Standard libraries and packages are allowed.
- `demo`: Includes `development` rules. Also forbids copying core logic verbatim from third-party repos, shelling out core logic to black-box tools, or reading hidden test sources.
- `benchmark`: Includes `demo` rules. Core logic must be built independently using only permitted libraries and verified against ground truth.
