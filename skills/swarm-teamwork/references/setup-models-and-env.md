# Models and Environment (v2.1.3)

Block A guide for `coordinator` and `explorer`. Verify every empirical fact via tools first; otherwise write `"cannot be confirmed"`.

## 1. Models (Coordinator)

- Call `swarm{action:"models", all:true}` and sync live IDs via `pm_track.py probe --models-json <json|file> --sync-models` (optionally `--fetch-openrouter` or `--fetch-litellm`, recorded as Tier 2 metadata).
- `model-catalog.json` (`schema_version` 5) tracks empirical effective tokens per completed task and reviewer escaped-regression counts across projects.
- Match reasoning effort (`low`, `medium`, `high`, or `xhigh` on repeated failures) to task scope and risk; confirm models and effort at Checkpoint 1.

## 2. Environment Probe (Explorer)

- Run `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py probe --repo-dir <dir> --locale <en|zh-CN> -o <artifact_dir>/tmp/env-summary.md` (add `--vcs git` only for Git repositories; `--vcs none` and `--vcs fs` never invoke `git`; add `--check-pypi` only if packages will be installed).
- Never edit repository files, install packages, mutate schedule state, or call `swarm{action:"model"}`.
- Post a concise `[done]` receipt with paths and exit codes to `@coordinator`, then call `swarm_wait`.
