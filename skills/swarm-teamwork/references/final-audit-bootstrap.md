# Final Audit, Clean Tree Check, and Isolated Bootstrapping

Read this guide ONLY when assigned the `final-auditor` role in Block C. Also read [comm-core.md](./comm-core.md) and [leaf-verifier.md](./leaf-verifier.md). Do not read unrelated orchestration or authoring guides.

## 1. Fresh Independent Context

Run directly under `coordinator` in `workspace: "inherit"` with a clean context (never `fork`, and never reuse an implementer or lead). Read `REQUEST.md`, `DECISIONS.md`, `CONTRACTS.md`, and `PROGRESS.md`. Never read `<artifact_dir>/archive/`.

Keep target repository files read-only. Store raw verification logs inside `<artifact_dir>/logs/` and any temporary helper scripts strictly inside `<artifact_dir>/tmp/final-auditor/`.

## 2. End-to-End Functional Verification

Inspect the integrated workspace diff directly instead of relying on earlier summaries:

1. Run the full build, unit, integration, and regression suites on the integrated target workspace.
2. Check every `MUST` criterion in `REQUEST.md` and every interface in `CONTRACTS.md`.
3. Enforce the active integrity mode (`development`, `demo`, or `benchmark`) and run security checks when the project touches authentication, permissions, network I/O, shell execution, file paths, serialization, or external plugins.

## 3. Clean Working Tree and Stray File Audit

Verify repository cleanliness directly against planned deliverables:

1. Run `git status --short` in the target repository to confirm zero untracked scratch files, leftover patches, debug logs, `.orig` or `.rej` files, or uncommitted edits.
2. Inspect the target file tree against the deliverables specified in `REQUEST.md` and `CONTRACTS.md`, flagging any stray scripts, disposable spike code, or unintended files.

## 4. Isolated Bootstrapping With External Oracles

Apply this check whenever the project builds a developer tool, compiler, build script, linter, test harness, or agent plugin:

1. **Isolated staging**: Copy the deliverable into a temporary staging directory outside the source repository so tests cannot rely on stale installed copies or pollute the workspace.
2. **External immutable oracle**: Keep test harnesses, golden fixtures, and validation scripts outside author write scope so no author can alter the oracle to force a pass.
3. **Two independent checks**: Verify both (a) realistic functional behavior on representative inputs and (b) structural and packaging invariants (manifest schema, valid relative links, zero leaked personal paths, zero missing dependencies).
4. **Cleanup**: Delete the temporary staging directory after saving raw logs and recording results.

## 5. Verdict Classification and Macro Re-Entry

Post `@coordinator [done]` with exact commands, exit codes, log paths, and one clear verdict:

- **PASS**: All functional, integrity, clean tree, and bootstrapping checks succeed.
- **Localized tactical defects** (contained inside existing files and contracts): List exact file paths, line numbers, and reproduction commands so `coordinator` spawns a targeted fixer and re-audits in Block C.
- **Structural flaws** (broken architecture, incompatible contracts, missing requirements, or systemic integrity violations): Recommend **Macro Re-Entry into Block B** instead of a workaround patch. Record an ADR in `DECISIONS.md`, update specs, and run a refinement wave.
