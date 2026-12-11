# Composable Engineering Patterns, Iterative Refinement, and Verification Standards

Software engineering does not have one single default lifecycle, nor must a project lock into one rigid track from start to finish. Use this guide during Phase 1, Phase 2, and milestone retrospectives to compose engineering building blocks, apply self-similar iterative refinement across scales, and scale verification depth to real risk.

## 1. Four-Axis Composable Process Building Blocks

Evaluate the active scope along four dimensions during scoping and at each milestone transition (explaining choices to the user in plain words):

1. **Requirement clarity**: Are goals and external interfaces stable, or will feedback change them?
2. **Technical uncertainty**: Is the technical approach proven in this codebase, or are there unproven algorithms, APIs, or performance risks?
3. **Correctness and security rigor**: What is the cost of a defect, silent wrong answer, or security flaw?
4. **Module coupling**: Do files divide cleanly behind frozen interfaces, or are edits tightly coupled across shared state?

Treat the five patterns below as **dynamically composable building blocks**, not five rigid tracks locked at Phase 1. Different milestones or subsystems in the same project may freely mix, combine, or switch building blocks as risks appear or resolve (for example, starting with a short Investigation/Review and a Spiral spike on one risky subsystem, switching to Contract-First V-Model once interfaces stabilize, and using Strangler Migration on a legacy module while another area uses Focused edits).

Record the active pattern combination in `PLAN.md`, log any shift in `DECISIONS.md`, and pass any concise dynamic label (such as `dynamic` or `spike+contract`) to `pm_track.py init --profile`.

| Building Block | When to Apply or Combine | Workflow Shape | Extra Checkpoints |
| :--- | :--- | :--- | :--- |
| **Focused** | Small, localized feature or bug fix with clear requirements and low risk. | Single wave. Single-threaded author plus independent verifier (1 tier). | Checkpoint 1 and Checkpoint 2 only. |
| **Spiral (Spike-First)** | High technical uncertainty or unproven architecture in a milestone or subsystem. | Start with a time-boxed, disposable spike prototype to test the riskiest unknown. Discard or refactor spike code before formal milestones. | Add a **Spike Review Checkpoint** if the spike disproves an assumption or requires a pivot. |
| **Contract-First V-Model** | Multi-module build, strict specification, or high correctness rigor. | Freeze `CONTRACTS.md` and acceptance test baseline first, then fan out parallel authors on disjoint files behind those contracts, verified milestone by milestone. | Add a **Contract Freeze Checkpoint** if external interfaces are non-trivial. |
| **Strangler Migration** | Refactoring, framework upgrade, or replacing legacy code. | First add characterization tests that lock existing observable behavior. Replace modules in small reversible steps, running full regression checks after each step. | Pause if legacy behavior contradicts `REQUEST.md`. |
| **Investigation / Review** | Root-cause debugging, architecture audit, or design critique with minimal code writes. | Parallel read-only explorers or reviewers inspecting separate angles, followed by a synthesis auditor verifying all cited evidence. | Checkpoint 1 (scope) and Checkpoint 2 (verified findings). |

## 2. Self-Similar Iterative Refinement Across Scales

Engineering work repeats the same five-step self-verifying loop at every scale:

**Clarify local boundaries -> draft or build -> independently verify against an external uneditable criterion -> refine defects -> reflect and dynamically reshape the next wave.**

- **Task or artifact scale**: Confirm task ownership and checks -> implement change or draft artifact -> independent verifier runs real checks without editing author files -> author fixes concrete defects -> log outcomes and update tracking.
- **Subsystem or milestone scale**: Refine active wave scope and building blocks -> execute small-batch tasks -> run integration, regression, and security checks -> fix surfaced defects -> append a short retrospective to `DECISIONS.md` and reshape the next wave's patterns, contracts, or tasks.
- **Full project scale**: Run scoping interview and Checkpoint 1 -> deliver milestones -> run independent `final-auditor` end-to-end and bootstrapping checks -> fix any final defects -> deliver Checkpoint 2.

Every scale must enforce **two hard convergence guards** so iterative refinement converges instead of looping endlessly or self-approving:

1. **External immutable verification standard**: The author never approves its own work and never edits the acceptance oracle, verification script, or requirement baseline to make failing checks pass.
2. **Bounded iteration budget**: Every refinement loop has a strict cap (such as the 3-round author-verifier rejection limit). Hitting the cap stops retries and forces root-cause diagnosis, dynamic re-scoping, or user escalation.

### Free State Transitions and Three-Tier Revision Routing

Engineering states (scoping, discovery, contracts, implementation, verification, and integration) are not a one-way railway. Any state may jump back to any earlier state whenever real evidence exposes missing requirements, broken assumptions, or interface contradictions.

Route mid-run user changes and audit fixes by impact tier instead of restarting from scratch:

- **Tactical**: Localized defect or wording fix inside existing files and contracts. Fix and re-verify directly with no re-planning.
- **Operational**: New bounded requirement or edge case within current goals. Append targeted tasks to the active wave in `PLAN.md` and `schedule.json`, then re-run `pm_track.py validate` and `render`.
- **Strategic**: Scope, architecture, or interface change. Update `REQUEST.md`, `DECISIONS.md`, and `CONTRACTS.md`, re-plan remaining waves, and explicitly preserve and reuse already verified work.

## 3. Integrity Modes (Verification Strictness)

Confirm during Phase 1 which shortcuts are disallowed and record the mode in `REQUEST.md`:

| Mode | Typical Use | Verification Rules |
| :--- | :--- | :--- |
| `development` | Everyday software engineering (default). | Flag fabricated output, mocked-out test passes, weakened assertions, and stubbed implementations. Standard libraries and packages are permitted. |
| `demo` | Reproducible demos and clean reference builds. | Includes `development` rules, plus: do not copy core logic verbatim from third-party repos, do not shell out core logic to external black-box tools, and do not inspect hidden test sources to reverse-engineer expected outputs. |
| `benchmark` | Strict evaluations and clean-room builds. | Includes `demo` rules, plus: implement core logic independently from scratch using only explicitly permitted libraries, verified against real ground-truth execution. |

## 4. Five Structured Project Artifacts

Store these files in a dedicated project artifact directory (for example `<artifact_dir>/`) so every tier and rotated worker reads one shared ground truth:

1. **`REQUEST.md`** (human-approved goals): Problem statement, target workspace path, integrity mode, numbered testable acceptance criteria organized by `MUST` / `SHOULD` / `COULD` / `WONT` priority tiers, and an Assumptions and Mitigation table synced with `schedule.json` RAID entries.
2. **`DECISIONS.md`** (immutable ADR log): Append-only architecture decision records (`ADR-001`, `ADR-002`, ...) capturing context, chosen option, rejected alternatives, trade-offs, pattern switches, and milestone retrospective takeaways. Never overwrite prior ADRs; supersede them with a new entry.
3. **`CONTRACTS.md`** (frozen interfaces): Module boundaries, API schemas, CLI flags, file formats, and ownership rules. Required before unlocking parallel writes across multiple authors.
4. **`PLAN.md`** (rolling-wave roadmap): Active composable pattern mix (per milestone or subsystem), hierarchy depth (1, 2, or 3 tiers), coarse milestone roadmap, detailed active-milestone plan, and approved role-to-model table (with fallback models).
5. **`PROGRESS.md`** (auto-generated only): Never hand-edit `PROGRESS.md`. Maintain live state in `schedule.json` and regenerate `PROGRESS.md` via `scripts/pm_track.py render`.

## 5. Coupling Rule for Parallel Writes

Multi-agent studies show sharp drops in accuracy when concurrent agents edit tightly coupled code without frozen boundaries. Apply this rule strictly:

- **Coupled work**: Default to single-threaded code writing combined with parallel read-only exploration, code review, and adversarial test design.
- **Parallel writing**: Allow concurrent `workspace: "share"` (or `"branch"`) authors only after `CONTRACTS.md` is frozen and `pm_track.py validate` confirms zero overlapping file ownership across active tasks.
- **Non-Git workspaces**: If Phase 0 shows the target directory is not a Git repository (or has conflicting uncommitted work that cannot be isolated safely), fall back to single-threaded authoring in `workspace: "inherit"`.

## 6. Risk-Scaled Verification, Security, and Retrospectives

Scale verification depth to the task's risk and integrity mode. Verifiers never edit author files; they report concrete defects with reproduction commands back to `@<author>`.

- **Baseline (all coding tasks)**: Unit tests + small-batch integration test after every merged track + independent code review against `REQUEST.md` and `CONTRACTS.md`.
- **Computation separation**: Run all numerical calculations, CPM/PERT math, benchmark aggregations, and data checks via executable code (`pm_track.py` or verification scripts), never by LLM mental arithmetic.
- **Migrations**: Characterization tests capturing legacy behavior before any structural edits.
- **High correctness or `demo`/`benchmark` tasks**: Add adversarial edge-case and stress tests (`challenger`), property-based or fuzz checks where inputs are structured, and spot mutation checks (verify tests actually fail when key logic is broken).
- **Security review (conditional)**: Whenever a task touches authentication, permissions, network I/O, shell execution, file path handling, serialization, or external plugins, add a read-only `sec-auditor` pass covering STRIDE risks (spoofing, tampering, repudiation, information disclosure, denial of service, elevation of privilege) and supply-chain or injection checks.
- **Cross-model blind audit (when multiple strong models are available)**: When the user approves heterogeneous models, assign verification or final audit to a different model family than the primary implementer, giving the auditor `REQUEST.md`, `CONTRACTS.md`, and the real diff/output rather than the author's self-summary.
- **Milestone retrospective**: At the end of each completed milestone, append 3 to 5 concise lines to `DECISIONS.md` noting what slowed execution, any defect pattern caught by verifiers, and how the next wave's pattern mix or plan should adjust.

## 7. Isolated Bootstrapping Verification (Self-Hosting)

When the project builds a developer tool, compiler, build script, linter, test harness, or an agent plugin such as `swarm-teamwork` itself, apply dual-oracle bootstrapping before Checkpoint 2:

1. **Isolated staging**: Test the new version in a temporary directory separate from the source repository so self-tests cannot silently depend on stale installed files or pollute the workspace.
2. **External immutable oracle**: Keep the test harness, golden fixtures, or validation script outside the authoring worker's write scope (or owned solely by the verifier/auditor). An authoring worker must never modify the acceptance oracle to make failing checks pass.
3. **Two independent checks**: Verify both (a) functional behavior on realistic end-to-end inputs and (b) structural and packaging invariants (manifest schema, broken links, self-containment with zero leaked local paths or external dependencies).
