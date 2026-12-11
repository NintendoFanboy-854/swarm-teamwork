# Composable Engineering Patterns, Recursive Refinement, and Live Replanning Standards

Software engineering is not a linear pipeline. No project should lock into one rigid track or fixed upfront task breakdown. Use this guide across Block B and Block C to compose process building blocks, enforce the Active-Wave Horizon Rule, run recursive refinement cycles, update plans via `pm_track.py`, and scale verification to real risk.

## 1. Four-Axis Composable Process Building Blocks

Evaluate the active scope along four dimensions during Scoping and at the close of each wave. Explain trade-offs to the user in plain words:

1. **Requirement clarity**: Are goals and external interfaces stable, or will feedback change them?
2. **Technical uncertainty**: Is the technical approach proven in this codebase, or are there unproven algorithms, APIs, or performance risks?
3. **Correctness and security rigor**: What is the cost of a defect, silent wrong answer, or security flaw?
4. **Module coupling**: Do files divide cleanly behind frozen interfaces, or are edits tightly coupled across shared state?

Treat the five patterns below as **composable building blocks**, not rigid tracks locked at the start. Different waves or subsystems may combine or switch building blocks as risks appear or resolve. For example, start with Investigation/Review and a Spiral spike on a risky subsystem, then switch to Contract-First V-Model once interfaces stabilize. You can also apply Strangler Migration to legacy code while another area uses Focused edits.

Record the active pattern combination in `PLAN.md` and log any shift in `DECISIONS.md`. Pass an initial label (such as `dynamic` or `spike+contract`) to `pm_track.py init --profile`, and record switches during execution with `pm_track.py set-profile --profile <new-label> --reason "<why>"`.

| Building Block | When to Apply or Combine | Workflow Shape | Extra Checkpoints |
| :--- | :--- | :--- | :--- |
| **Focused** | Small, localized feature or bug fix with clear requirements and low risk. | Single wave. Single-threaded author plus independent verifier (1 tier). | Checkpoint 1 and Checkpoint 2 only. |
| **Spiral (Spike-First)** | High technical uncertainty or unproven architecture in a wave or subsystem. | Start with a bounded, disposable spike prototype to test the riskiest unknown. Discard or refactor spike code before formal milestones. | Add a **Spike Review Checkpoint** if the spike disproves an assumption or requires a pivot. |
| **Contract-First V-Model** | Multi-module build, strict specification, or high correctness rigor. | Freeze `CONTRACTS.md` and acceptance test baseline first, then fan out parallel authors on disjoint files behind those contracts, verified wave by wave. | Add a **Contract Freeze Checkpoint** if external interfaces are non-trivial. |
| **Strangler Migration** | Refactoring, framework upgrade, or replacing legacy code. | First add characterization tests that lock existing observable behavior. Replace modules in small reversible steps, running full regression checks after each step. | Pause if legacy behavior contradicts `REQUEST.md`. |
| **Investigation / Review** | Root-cause debugging, architecture audit, or design critique with minimal code writes. | Parallel read-only explorers or reviewers inspecting separate angles, followed by a synthesis auditor verifying all cited evidence. | Checkpoint 1 (scope) and Checkpoint 2 (verified findings). |

## 2. One-Sentence Core Goal, Reality Beats Plan, and Active-Wave Horizon Rule

Keep requirements stable at the top while keeping execution plans responsive to real evidence:

1. **One-Sentence Core Goal (`REQUEST.md`):** Before finishing scoping, condense the entire project requirement into one clear plain sentence at the top of `REQUEST.md`. If the team cannot yet state the requirement in one sentence, scoping is not finished. Every tier treats that sentence as the stable target.
2. **Reality Beats Plan (`PLAN.md` and `schedule.json`):** Treat `PLAN.md` and `schedule.json` as provisional working hypotheses, not permanent commitments. Implementation often surfaces unknowns. Never stick blindly to an outdated plan when real code, test, or environment evidence contradicts it. Update the plan live through `pm_track.py` so execution keeps serving the One-Sentence Core Goal.
3. **Keep future milestones coarse and provisional:** In `PLAN.md` and `schedule.json`, record future milestones with high-level outcomes and `status: "planned"` only. Do not pre-assign fixed file lists, atomic tasks, or fixed dependency chains to future waves.
4. **Detail only the immediate active wave:** Register concrete tasks (`pm_track.py add-task` with disjoint `--files`, dependencies, and PERT estimates) strictly for the current `active` milestone. This gives workers a clear batch checked by script.
5. **Reshape at each wave boundary:** Run the **Mandatory Replan Check After Each Wave** once an active wave completes or a surprise appears (such as a failed spike, unexpected legacy behavior, or contract mismatch). Do this before activating the next milestone. Split, insert, reorder, or drop provisional milestones and tasks based on real evidence rather than following an outdated initial plan.

## 3. Self-Similar Iterative Refinement Across Scales

Engineering work repeats the same five-step independent verification cycle at every scale:

**Clarify local boundaries -> draft or build -> independently verify against an external uneditable criterion -> refine defects -> reflect and reshape.**

- **Design artifact scale before coding (`REQUEST.md`, `CONTRACTS.md`, `PLAN.md`)**: When requirements, external interfaces, or multi-subsystem plans are complex or critical, do not treat the first draft as final. Assign an independent read-only critic worker with a clean context to check completeness, contradictions, missing failure modes, and testability against the user request and repository evidence. Revise concrete defects and cap critique at 3 rounds before entering Checkpoint 1 or launching coding workers.
- **Task scale**: Confirm task ownership and checks -> implement change -> independent verifier runs real checks without editing author files -> author fixes concrete defects -> log outcomes and update tracking.
- **Wave or subsystem scale**: Refine active wave scope and building blocks, execute small-batch tasks, and run integration, regression, and security checks. Fix surfaced defects, append a short retrospective to `DECISIONS.md`, and reshape remaining milestones with `pm_track.py`.
- **Full project scale**: Run Block A mandatory start and Block B waves, then run independent `final-auditor` end-to-end and bootstrapping checks in Block C. Resolve defects (or re-enter Block B on structural flaws), and deliver Checkpoint 2.

Every scale enforces **two hard convergence guards**:

1. **External immutable verification standard**: The author or drafter never approves its own work and never edits the acceptance oracle, verification script, or requirement baseline to make failing checks pass.
2. **Bounded iteration budget**: Every refinement loop has a strict cap (such as the 3-round rejection limit). When a loop hits the cap, stop retries and run root-cause diagnosis, re-scope the work, or escalate to the user.

## 4. Free State Transitions, Revision Routing, and Live Replanning Commands

Engineering states (`Scoping <-> Discovery / Spike <-> Contracts & Active-Wave Plan <-> Execution & Small-Batch Integration <-> Independent Verification & Critique <-> Reflect & Live Replan`) allow backward and forward transitions whenever evidence exposes missing requirements, broken assumptions, or interface contradictions.

Map changes during execution, wave reflections, and audit fixes to three revision tiers. Apply them directly through [pm_track.py](../scripts/pm_track.py) so `schedule.json` stays accurate and `PROGRESS.md` Section 8 (**Plan Evolution Log**) records every change automatically:

- **Tactical revision**: Localized defect, wording fix, or minor adjustment inside existing files and contracts. Fix and re-verify directly. If an unfinished task needs updated estimates, files, dependencies, or owner, run `pm_track.py update-task`.
- **Operational revision**: New bounded requirement, edge case, task split, or replacement task inside current goals. Add active tasks with `add-task`, adjust unfinished tasks with `update-task`, or retire obsolete tasks with `supersede-task` (`--rewire-deps --replaced-by <new-id>` to redirect downstream dependencies, or `--detach-deps` to remove them). Run `validate` and `render`.
- **Strategic revision**: Scope, architecture, process-mix, or interface pivot. Update `REQUEST.md`, `DECISIONS.md`, and `CONTRACTS.md`. Switch building blocks with `set-profile`, drop obsolete unstarted milestones with `drop-milestone`, and promote the revised wave with `add-milestone` and `activate-milestone`. Preserve already verified `done` work, then run `validate` and `render`.

### Live Replanning Command Reference (`pm_track.py`)

Every command below appends a timestamped entry (`Timestamp | Action | Target | Change | Reason`) to `replan_log` in `schedule.json`. `pm_track.py render` writes these entries into `PROGRESS.md` Section 8 (**Plan Evolution Log**):

| Command | Revision Tier | Key Flags | Governance Guards |
| :--- | :--- | :--- | :--- |
| `update-task` | Tactical / Operational | `--id`, optional `--title`, `--milestone`, `--owner-worker`, `--files`, `--deps`, `--optimistic`, `--likely`, `--pessimistic`, `--wave`, `--reason` | Rejects editing `done`, `superseded`, or `cancelled` tasks. Validates that the target milestone is open, dependencies are active, DAG stays acyclic, and file ownership stays disjoint. |
| `supersede-task` | Operational / Strategic | `--id`, `--status superseded\|cancelled`, `--reason`, optional `--replaced-by <id>`, `--rewire-deps`, `--detach-deps` | Rejects retiring a `done` task and releases file locks. Blocks retiring if downstream non-retired tasks still depend on `--id` unless `--rewire-deps` or `--detach-deps` resolves them safely. |
| `activate-milestone` | Operational / Strategic | `--id`, optional `--deactivate-others`, `--reason` | Rejects activating a `closed`, `completed`, or `dropped` milestone. Sets `status="active"` so the next wave enters concrete planning. |
| `drop-milestone` | Strategic | `--id`, `--reason`, optional `--detach-deps` | Rejects dropping a closed milestone, a milestone with any `done` task, or one with active workers. Marks remaining unfinished tasks in that milestone `cancelled` and checks external downstream dependencies. |
| `set-profile` | Strategic | `--profile <label>`, `--reason` | Updates the active process label (for example `spike -> contract+strangler`) and logs the change in `PROGRESS.md` Section 8. |

`pm_track.py validate` ignores `superseded` and `cancelled` tasks for file-overlap, WIP, and milestone-close checks. It ignores `dropped` milestones when checking active work, and fails validation if any non-retired task still depends on a `superseded` or `cancelled` task.

## 5. Macro Re-Entry from Convergence Audit (Block C to Block B)

When `final-auditor` reports failures during Block C, classify the root cause before choosing the fix path:

- **Tactical audit defect** (isolated bug, edge-case test gap, or formatting error within existing contracts): Stay in Block C. Spawn a targeted fixer on the approved implementation model, land via small-batch verification, and have `final-auditor` re-verify.
- **Structural audit flaw** (broken architecture assumption, incompatible contract across modules, missing requirement, or systemic integrity violation): Do not apply a temporary workaround patch inside Block C. **Re-enter Block B**:
  1. Record the root cause and decision in `DECISIONS.md`.
  2. Update `REQUEST.md`, `CONTRACTS.md`, and `PLAN.md` (consulting the user first if goals or external interfaces change).
  3. Open and activate a refinement wave in `schedule.json` using `pm_track.py add-milestone` and `activate-milestone` (plus `set-profile`, `update-task`, or `supersede-task` as needed), then run `validate` and `render`.
  4. Execute and independently verify the refinement wave in Block B, then return to Block C for a fresh `final-auditor` pass.

## 6. Integrity Modes (Verification Strictness)

Confirm during Block B Scoping which shortcuts are disallowed and record the mode in `REQUEST.md`:

| Mode | Typical Use | Verification Rules |
| :--- | :--- | :--- |
| `development` | Everyday software engineering (default). | Flag fabricated output, mocked-out test passes, weakened assertions, and stubbed implementations. Standard libraries and packages are permitted. |
| `demo` | Reproducible demos and clean reference builds. | Includes `development` rules. Also forbids copying core logic verbatim from third-party repos, shelling out core logic to black-box tools, or reading hidden test sources to reverse-engineer outputs. |
| `benchmark` | Strict evaluations and clean-room builds. | Includes `demo` rules. Core logic must be implemented independently from scratch using only permitted libraries and verified against ground-truth execution. |

## 7. Five Structured Project Artifacts

Store these files in a dedicated project artifact directory (for example `<artifact_dir>/`) so every tier and rotated worker reads one shared ground truth:

1. **`REQUEST.md`** (goals approved by the user): Starts with the **One-Sentence Core Goal** (the stable target for every tier), followed by the problem statement, target workspace path, and integrity mode. It also lists numbered testable criteria by `MUST` / `SHOULD` / `COULD` / `WONT` priority and an Assumptions table synced with `schedule.json` RAID entries.
2. **`DECISIONS.md`** (immutable ADR log): Append-only architecture decision records (`ADR-001`, `ADR-002`, ...) covering context, chosen option, rejected alternatives, trade-offs, pattern switches, wave retrospectives, and macro re-entry decisions. Never overwrite prior ADRs; supersede them with a new entry.
3. **`CONTRACTS.md`** (frozen interfaces): Module boundaries, API schemas, CLI flags, file formats, and ownership rules. Required before unlocking parallel writes across multiple authors.
4. **`PLAN.md`** (provisional active wave roadmap): A working hypothesis, never a permanent commitment. It records the active building-block mix, hierarchy depth (1, 2, or 3 tiers), coarse provisional future roadmap, concrete active wave plan, conditional checkpoints, and approved model mapping table with fallbacks.
5. **`PROGRESS.md`** (generated by script only): Never hand-edit `PROGRESS.md`. Maintain live state in `schedule.json` and regenerate `PROGRESS.md` (including Section 8: Plan Evolution Log) via `scripts/pm_track.py render`.

## 8. Coupling Rule for Parallel Writes

Accuracy drops sharply when concurrent agents edit tightly coupled code without frozen boundaries. Apply this rule strictly:

- **Coupled work**: Default to single-threaded code writing combined with parallel read-only exploration, code review, and adversarial test design.
- **Parallel writing**: Allow concurrent `workspace: "share"` (or `"branch"`) authors only after `CONTRACTS.md` is frozen and `pm_track.py validate` confirms zero overlapping file ownership across active non-retired tasks.
- **Non-Git workspaces**: If Block A shows the target directory is not a Git repository (or has uncommitted work that cannot be isolated safely), fall back to single-threaded authoring in `workspace: "inherit"`.

## 9. Verification Depth, Security, and Retrospectives

Scale verification depth to the task's risk and integrity mode. Verifiers never edit author files; they report concrete defects with reproduction commands back to `@<author>`.

- **Baseline (all coding tasks)**: Run unit tests, small-batch integration tests after every merged track, and independent code review against `REQUEST.md` and `CONTRACTS.md`.
- **Computation separation**: Run all numerical calculations, CPM/PERT math, benchmark aggregations, and data checks via executable code (`pm_track.py` or verification scripts), never by LLM mental arithmetic.
- **Migrations**: Add characterization tests capturing legacy behavior before any structural edits.
- **High correctness or `demo`/`benchmark` tasks**: Add adversarial edge-case and stress tests (`challenger`), property-based or fuzz checks for structured inputs, and spot mutation checks to confirm tests fail when key logic breaks.
- **Security review (conditional)**: Add a read-only `sec-auditor` pass whenever a task touches authentication, permissions, network I/O, shell execution, file paths, serialization, or external plugins. Cover STRIDE risks (spoofing, tampering, repudiation, information disclosure, denial of service, elevation of privilege) and injection checks.
- **Cross-model blind audit**: When the user approves multiple strong model families, assign verification or final audit to a different model family than the implementer. Give the auditor `REQUEST.md`, `CONTRACTS.md`, and the real diff or command output instead of the author's summary.
- **Wave retrospective and live replan**: At the end of each completed wave, append 3 to 5 concise lines to `DECISIONS.md`. Note what slowed execution, defect patterns caught by verifiers, and how remaining milestones or building blocks will change via `pm_track.py`.

## 10. Isolated Bootstrapping Verification (Self-Hosting)

When the project builds a developer tool, compiler, build script, linter, test harness, or an agent plugin such as `swarm-teamwork` itself, apply dual-oracle bootstrapping before Checkpoint 2:

1. **Isolated staging**: Test the new version in a temporary directory separate from the source repository so self-tests cannot silently depend on stale installed files or pollute the workspace.
2. **External immutable oracle**: Keep the test harness, golden fixtures, or validation script outside the authoring worker's write scope (or owned solely by the verifier or auditor). An authoring worker must never modify the acceptance oracle to make failing checks pass.
3. **Two independent checks**: Verify both (a) functional behavior on realistic end-to-end inputs and (b) structural and packaging invariants (manifest schema, broken links, self-containment with zero leaked local paths or external dependencies).
