# Models & Environment (v1.1.0)

Block A (`coordinator`/`explorer`). Verify via tools first; else `"cannot be confirmed"`.

## 1. Models (Coordinator)

- `swarm{action:"models", all:true}` + `pm_track.py sync-models --models-json <json|file> --catalog <path>`; `model-catalog.json` tracks effective cost, reviewer escapes.
- Match effort (`low`/`medium`/`high`; `xhigh` on repeated fails) to scope/risk.
- Prepare pricing, context, vision, live quotas, sources; confirm models/effort at Checkpoint 1.

## 2. Env Probe (Explorer)

- `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py env-probe --repo-dir <dir> --out <artifact_dir>/tmp/env-summary.md` (`--check-pypi` if installing).
- No edits, installs, or state mutations; post `[done]` to `@coordinator`, `swarm_wait`.
