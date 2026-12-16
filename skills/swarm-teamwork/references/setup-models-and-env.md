# Startup Guide: Models and Environment (v1.0.1)

Read once in Block A (`coordinator`/`explorer`). Verify with tools first; write `"cannot be confirmed"` if unverified.

## 1. Model Selection (Coordinator)

- Run `swarm{action:"models", all:true}` and `pm_track.py sync-models --models-json <json-or-file> --catalog <catalog-path>`.
- Match effort (`low`, `medium`, `high`, or `xhigh` after repeated failures) to scope and risk.
- Present pricing, context, vision, quotas, sources; confirm models via `ask_question`.

## 2. Environment Probe (Block A Explorer)

- Run `python -B <plugin_dir>/skills/swarm-teamwork/scripts/pm_track.py env-probe --repo-dir <dir> --out <artifact_dir>/tmp/env-summary.md` (`--check-pypi` only if installs needed).
- Make zero edits, installs, or tracker mutations; post `[done]` to `@coordinator` and call `swarm_wait`.
