# Workspace Hygiene, Artifact Boundary, and Garbage Collection

Read this guide when acting as `coordinator`, `program-lead`, `orch-m{N}`, or `lead-<area>`. Keep process files outside the target repository and prune finished artifacts. This prevents workspace pollution and keeps fresh worker contexts lean.

## 1. Strict Artifact Boundary

Store all project management and temporary files inside `<artifact_dir>/` outside the target repository:

- Core specs and tracking: `REQUEST.md`, `DECISIONS.md`, `CONTRACTS.md`, `PLAN.md`, `PROGRESS.md`, `schedule.json`.
- Working directories: `briefs/`, `patches/`, `reviews/`, `logs/`, `tmp/`, and `archive/`.

Never place temporary scripts, debug dumps, screenshots, `.orig` or `.rej` files, backup copies, or disposable spike code inside the target repository. Every worker must put scratch files exclusively inside `<artifact_dir>/tmp/<worker-name>/`.

## 2. Deliverable Allowlist Check on Every Merge

Before merging any verified patch into the target workspace or committing a small batch:

1. Inspect `git status --short` and `git diff --name-only` against the task's assigned `files` list in `schedule.json`.
2. Reject or remove any stray, untracked, or unassigned file before accepting the batch.
3. Run integration checks via `pm_track.py run-verify`, record sign-off via `pm_track.py record-signoff`, mark the task `done`, and confirm the commit SHA before killing the author worker.

## 3. Task Merge Garbage Collection (`pm_track.py gc`)

After a task is merged and marked `done` (or retired as `superseded` or `cancelled`) and its worker is killed, run garbage collection:

```bash
python <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py --file <artifact_dir>/schedule.json gc --artifact-dir <artifact_dir>
```

Pass `--dry-run` first when previewing cleanup. `pm_track.py gc` safely removes only expected finished artifacts inside `<artifact_dir>/`:

- Obsolete `<tid>.patch` files in `patches/` and `<tid>.md` task briefs in `briefs/`.
- Intermediate `<tid>-r*.md` review drafts in `reviews/` once the task verdict and verification evidence are recorded in `schedule.json`.
- Scratch trees in `tmp/<killed-worker>/` for workers already marked `killed`.

Each live `gc` run appends a summary entry to `replan_log` in `schedule.json`.

## 4. Milestone Close Archival and Compact Progress

When closing or dropping a milestone at a wave boundary, archive historical logs and refresh `PROGRESS.md`:

```bash
python <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py --file <artifact_dir>/schedule.json gc --artifact-dir <artifact_dir> --archive-closed-milestones
python <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py --file <artifact_dir>/schedule.json render --out <artifact_dir>/PROGRESS.md
```

This moves logs of closed or dropped milestones into `<artifact_dir>/archive/<milestone>/logs/` and collapses those milestones into a compact summary table in `PROGRESS.md`. Workers in new waves MUST NOT read `archive/`.

## 5. Pre-Delivery Staging Cleanup

Before delivering Checkpoint 2, remove any temporary verification or bootstrap staging directories outside `<artifact_dir>/`, run one final `git status --short` inside the target repository, and confirm zero stray files remain.
