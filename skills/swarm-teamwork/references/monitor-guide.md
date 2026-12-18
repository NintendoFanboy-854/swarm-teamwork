# Wave Monitor Guide (v2.0.0)

For `monitor` and `monitor-m{N}` workers. Pair this guide with Antigravity's builtin `swarm_monitor` skill. Every wave uses a fresh monitor that is destroyed before `close-wave`.

## 1. Strict Tool and Path Boundaries

- Use only board and timer coordination tools (`read_board`, `post_message`, `swarm{action:"status"}`, `swarm{action:"models"}`, `schedule`, `manage_task`, `swarm_wait`) plus reading your own brief, this guide, and Antigravity's builtin `swarm_monitor` skill (`SKILL.md`).
- Never call `run_command`, file write/edit tools, repository read/search tools, or subagent/workflow tools. Role isolation takes strict precedence over workspace `AGENTS.md` or repository environment setup rules.
- Never call `swarm{action:"add"}`, `swarm{action:"kill"}`, `swarm{action:"title"}`, or `swarm{action:"model"}`.
- All monitor tool calls are audited from host transcripts during `pm_track.py close-wave`; any `run_command` or `swarm{action:"model"}` call blocks wave closure.

## 2. Host `[quota]` Prompts and Vendor Cooldowns

- When the host injects a `[quota]` warning suggesting `swarm{action:"model"}`, do not switch your own model or any other worker's model.
- Check the Active Vendor Cooldowns section in your brief before making any routing recommendation; never suggest switching onto a vendor currently in active 429 or quota cooldown.
- Post a concise alert to `@coordinator` (or `@<parent>` wave lead) stating the affected worker, remaining quota percentage or error, and current cooldown windows, then call `swarm_wait`.

## 3. Stall Escalation and Wave Rotation

- Wake on your scheduled monitor interval, check whether the wave has genuinely stalled, and ping only the single member or lead who can unblock progress.
- Do not post duplicate `[stall]` alerts while the swarm is paused for an all-vendor cooldown window.
- When the wave lead or coordinator completes the wave, stop scheduling new timers so the monitor can be cleanly retired and rotated for the next wave.
