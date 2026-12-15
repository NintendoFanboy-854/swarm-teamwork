#!/usr/bin/env python3
"""PreToolUse hook for isolated review, leaf role rules, cooldowns, and pause windows.

Uses Python 3.10+ standard library only and fails open on malformed input.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

_ISOLATED_DENIED_TOOLS = {
    "read_board", "run_command", "run_workflow", "grep_search",
    "find_by_name", "search_web", "view_code_item", "view_file_outline",
    "invoke_subagent", "define_subagent", "manage_subagents",
    "call_mcp_tool", "list_resources", "read_resource",
}
_LEAF_DENIED_TOOLS = {
    "invoke_subagent", "define_subagent", "manage_subagents", "run_workflow",
}
_UNREGISTERED_DENIED_TOOLS = {
    "run_command", "run_workflow",
    "invoke_subagent", "define_subagent", "manage_subagents",
}
_SHELL_WRITE_INDICATORS = (
    ">", "set-content", "out-file", "open(", "write_text",
    "sed -i", "tee ", "cp ", "mv ", "rm ",
)
_READ_PATH_TOOLS = {"read_file", "view_file", "list_dir"}
_CHALLENGER_READ_TOOLS = _READ_PATH_TOOLS | {
    "view_file_outline", "view_code_item", "grep_search", "find_by_name",
}
_CHALLENGER_BLOCKED_FILENAMES = {"plan.md", "decisions.md", "progress.md"}
_WRITE_PATH_TOOLS = {
    "write_file", "edit_file", "write_to_file",
    "replace_file_content", "multi_replace_file_content",
}
_LEAF_AUTHOR_ROLES = {"implementer", "fixer", "test-author"}
_LEAF_VERIFIER_ROLES = {
    "verifier", "critic", "challenger", "sec-auditor", "final-auditor",
}
_LEAF_BLOCKED_SWARM_ACTIONS = {"add", "kill", "model", "title"}
_PROTECTED_DOC_FILENAMES = {
    "schedule.json", "progress.md", "contracts.md", "codebase_map.md",
    "decisions.md", "plan.md", "request.md", "handoff.md", "runtime-guards.json",
}
_AUTHOR_FORBIDDEN_ARTIFACT_SUBDIRS = ("reviews", "briefs", "archive", "isolated")
_COORDINATOR_ONLY_REQ_TOKENS = {
    "lock-request", "add-req", "update-req", "confirm-intent",
}
_MUTATING_PM_TRACK_TOKENS = {
    "init", "apply-plan", "add-milestone", "activate-milestone", "close-milestone",
    "drop-milestone", "add-task", "update-task", "cancel-task",
    "set-task-status", "run-verify", "record-review", "resolve-challenge",
    "complete-task", "add-worker", "switch-model", "kill-worker",
    "vendor-cooldown", "check-quota", "prepare-isolated-review", "add-issue",
    "close-issue", "set-metric", "gc", "model-stats",
    "sync-models", "lock-request", "add-req", "update-req",
    "confirm-intent", "add-source", "--save-baseline",
}
_CHALLENGER_CMD_DOC_RE = re.compile(
    r"(?<![a-z0-9_-])(?:plan|decisions|progress)\.md(?![a-z0-9_-])", re.IGNORECASE
)
_CHALLENGER_CMD_ARCHIVE_RE = re.compile(
    r"(?:^|[\s\"'`/\\])archive(?:/|\\|$|[\s\"'`])", re.IGNORECASE
)
_TRANSCRIPT_WORKER_RE = re.compile(
    r"recorded on the board as #\d+ for @([a-z0-9][a-z0-9_-]{0,23})\)?:"
)
_PM_TRACK_CMD_RE = re.compile(r"(?<![A-Za-z0-9_-])pm_track\.py\b", re.IGNORECASE)
_SHELL_SEP_RE = re.compile(r"&&|\|\||[;|\r\n]")
_TOKEN_SPLIT_RE = re.compile(r"[\s()]+")
_LOCALE_STRIP_RE = re.compile(
    r"```.*?```|`[^`\r\n]+`|<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>|https?://\S+|[A-Za-z]:[\\/][^\s\"'<>`]+"
    r"|(?<![A-Za-z0-9_])/(?:[\w.-]+/)+[\w.-]*|</?USER_REQUEST>|/swarm-teamwork|\[skip-interview\]",
    re.DOTALL | re.IGNORECASE,
)
_USER_REQ_BLOCK_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL | re.IGNORECASE)


def _emit(
    decision: str,
    reason: str | None = None,
    overwrite: dict[str, Any] | None = None,
) -> int:
    payload: dict[str, Any] = {"decision": decision}
    if reason is not None:
        payload["reason"] = reason.replace("\x21", ".").replace("\u2014", "-")
    if overwrite:
        payload["overwrite"] = overwrite
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    return 0


def _get_guards_path_fast() -> Path:
    """Return runtime-guards.json path using only os and pathlib."""
    for env_key in ("SWARM_TEAMWORK_GUARDS_PATH", "SWARM_TEAMWORK_GUARDS_FILE"):
        override = os.environ.get(env_key, "").strip()
        if override:
            return Path(override)
    return Path.home() / ".gemini" / "config" / "swarm-teamwork" / "runtime-guards.json"


def _load_pm_track_storage() -> Any:
    """Import pm_track_lib.storage lazily after confirming active guard state."""
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from pm_track_lib import storage  # noqa: PLC0415

    return storage


def _has_local_schedule_file(cwd: str, artifact_dir: str) -> bool:
    """Return True if schedule.json exists under cwd or artifact_dir."""
    for base in (cwd, artifact_dir):
        cleaned = str(base or "").strip()
        if not cleaned:
            continue
        try:
            if (Path(cleaned) / "schedule.json").is_file():
                return True
        except OSError:
            continue
    return False


def _resolve_candidate_path(raw_path: str, cwd: str) -> Path | None:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return None
    try:
        p = Path(cleaned)
        if not p.is_absolute() and cwd:
            p = Path(cwd) / p
        return p.resolve()
    except OSError:
        return None


def _is_resolved_within_roots(candidate: Path, roots: list[Any], cwd: str) -> bool:
    for raw_root in roots:
        if not isinstance(raw_root, str) or not raw_root.strip():
            continue
        root = _resolve_candidate_path(raw_root, cwd)
        if root is not None and (candidate == root or candidate.is_relative_to(root)):
            return True
    return False


def _is_path_within_allowed(raw_path: str, allowed_roots: list[Any], cwd: str) -> bool:
    candidate = _resolve_candidate_path(raw_path, cwd)
    return candidate is not None and _is_resolved_within_roots(candidate, allowed_roots, cwd)


def _paths_related(p1: Path | None, p2: Path | None) -> bool:
    return p1 is not None and p2 is not None and (p1 == p2 or p1.is_relative_to(p2) or p2.is_relative_to(p1))


def _collect_entry_repos(entry: dict[str, Any]) -> list[str]:
    repos = [r] if (r := str(entry.get("repo_dir") or "").strip()) else []
    wguards = entry.get("worker_guards")
    if isinstance(wguards, dict):
        for wdata in wguards.values():
            if isinstance(wdata, dict) and (wr := str(wdata.get("repo_dir") or "").strip()) and wr not in repos:
                repos.append(wr)
    return repos


def _entry_priority(sched_key: str, entry: dict[str, Any], cwd: str, artifact_dir: str) -> tuple[int, str]:
    score = 0
    try:
        sched_dir = Path(sched_key).resolve().parent
    except OSError:
        sched_dir = None
    if sched_dir is not None and artifact_dir and _paths_related(_resolve_candidate_path(artifact_dir, cwd), sched_dir):
        score += 2
    if cwd:
        cwd_p = _resolve_candidate_path(cwd, "")
        if cwd_p is not None and (_paths_related(cwd_p, sched_dir) or _is_resolved_within_roots(cwd_p, _collect_entry_repos(entry), "")):
            score += 1
    return (score, str(entry.get("updated_at") or ""))


def _entry_matches_context(
    sched_key: str, entry: dict[str, Any], cwd: str, artifact_dir: str, conv_id: str, t_worker: str
) -> bool:
    """Return True if a runtime-guards entry applies to the current conversation or path context."""
    if not cwd and not artifact_dir:
        return True
    sessions, wguards = entry.get("isolated_sessions"), entry.get("worker_guards")
    if conv_id and (
        (isinstance(sessions, dict) and conv_id in sessions)
        or (isinstance(wguards, dict) and any(isinstance(w, dict) and str(w.get("conversation_id") or "").strip() == conv_id for w in wguards.values()))
    ):
        return True
    if t_worker and (
        (isinstance(wguards, dict) and t_worker in wguards)
        or (isinstance(sessions, dict) and any(isinstance(s, dict) and str(s.get("worker") or "").strip() == t_worker for s in sessions.values()))
    ):
        return True
    try:
        sched_dir = Path(sched_key).resolve().parent
    except OSError:
        sched_dir = None
    if artifact_dir:
        art_p = _resolve_candidate_path(artifact_dir, cwd)
        if _paths_related(art_p, sched_dir) or (
            art_p is not None and isinstance(wguards, dict) and any(
                isinstance(w, dict) and _paths_related(art_p, _resolve_candidate_path(str(w.get("artifact_dir") or ""), ""))
                for w in wguards.values()
            )
        ):
            return True
    if cwd:
        cwd_p = _resolve_candidate_path(cwd, "")
        if _paths_related(cwd_p, sched_dir) or (cwd_p is not None and _is_resolved_within_roots(cwd_p, _collect_entry_repos(entry), "")):
            return True
    return False


def _load_valid_guard_entries(cwd: str = "", artifact_dir: str = "") -> list[tuple[str, dict[str, Any]]]:
    """Load schema_version 2 or 3 runtime-guards.json (schedule_key, entry) pairs whose schedule exists."""
    guards_path = _get_guards_path_fast()
    try:
        if not guards_path.is_file() or guards_path.stat().st_size <= 2:
            return []
        raw = json.loads(guards_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    ver = raw.get("schema_version") if isinstance(raw, dict) else None
    schedules = raw.get("schedules") if isinstance(raw, dict) else None
    if isinstance(ver, bool) or ver not in (2, 3) or not isinstance(schedules, dict) or not schedules:
        return []
    scored: list[tuple[tuple[int, str], str, dict[str, Any]]] = []
    for sched_key, entry in schedules.items():
        if not isinstance(entry, dict):
            continue
        key_str = str(sched_key)
        try:
            if not Path(key_str).exists():
                continue
        except OSError:
            continue
        scored.append((_entry_priority(key_str, entry, cwd, artifact_dir), key_str, entry))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [(k, entry) for _, k, entry in scored]


def _load_local_schedules(cwd: str, artifact_dir: str) -> list[dict[str, Any]]:
    """Load local schema_version 3 schedule.json files under cwd or artifact_dir if present."""
    loaded: list[dict[str, Any]] = []
    seen: set[str] = set()
    for base in (cwd, artifact_dir):
        cleaned = str(base or "").strip()
        if not cleaned:
            continue
        try:
            sched = (Path(cleaned) / "schedule.json").resolve()
            key = sched.as_posix()
            if key in seen or not sched.is_file():
                continue
            seen.add(key)
            parsed = json.loads(sched.read_text(encoding="utf-8"))
            ver = parsed.get("schema_version") if isinstance(parsed, dict) else None
            if isinstance(parsed, dict) and not isinstance(ver, bool) and ver == 3:
                loaded.append(parsed)
        except (OSError, json.JSONDecodeError):
            continue
    return loaded


def _extract_tool_path(tool_input: dict[str, Any]) -> str:
    for key in (
        "Path", "AbsolutePath", "DirectoryPath", "TargetFile",
        "SearchPath", "SearchDirectory", "FilePath", "File",
        "path", "file_path", "target_file", "search_path",
    ):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_command_line(tool_input: dict[str, Any]) -> str:
    for key in ("CommandLine", "commandLine", "command", "cmd"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _read_transcript_head_tail(transcript_path: str, conv_id: str, cwd: str) -> str:
    """Read head (16 KB) and tail (32 KB) of transcript.jsonl if available."""
    resolved = _resolve_candidate_path(transcript_path, cwd) if transcript_path else None
    try:
        if (resolved is None or not resolved.is_file()) and conv_id:
            fallback = (
                Path.home()
                / ".gemini"
                / "antigravity"
                / "brain"
                / conv_id
                / ".system_generated"
                / "logs"
                / "transcript.jsonl"
            )
            if fallback.is_file():
                resolved = fallback
        if resolved is None or not resolved.is_file():
            return ""
        size = resolved.stat().st_size
        with resolved.open("rb") as handle:
            head_bytes = handle.read(16384)
            tail_bytes = b""
            sep = ""
            if size > 16384:
                tail_start = max(16384, size - 32768)
                handle.seek(tail_start)
                tail_bytes = handle.read(32768)
                sep = "" if tail_start == 16384 else "\n"
    except OSError:
        return ""
    return head_bytes.decode("utf-8", errors="ignore") + sep + tail_bytes.decode("utf-8", errors="ignore")


def _extract_worker_from_transcript(transcript_path: str, conv_id: str, cwd: str) -> str:
    """Return last assigned worker name from transcript head/tail."""
    text = _read_transcript_head_tail(transcript_path, conv_id, cwd)
    if not text:
        return ""
    matches = list(_TRANSCRIPT_WORKER_RE.finditer(text))
    return matches[-1].group(1) if matches else ""


def _detect_text_locale(raw_text: str) -> str:
    """Detect locale from user prompt or brief text using pure stdlib character counts."""
    cleaned = _LOCALE_STRIP_RE.sub(" ", str(raw_text or ""))
    kana = hangul = cjk = ascii_letters = 0
    for ch in cleaned:
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF:
            kana += 1
        elif 0xAC00 <= code <= 0xD7AF:
            hangul += 1
        elif 0x4E00 <= code <= 0x9FFF:
            cjk += 1
        elif (65 <= code <= 90) or (97 <= code <= 122):
            ascii_letters += 1
    east = kana + hangul + cjk
    if east >= 2 and ascii_letters <= east * 8:
        if kana >= 2 and kana >= hangul:
            return "ja"
        if hangul >= 2:
            return "ko"
        if cjk >= 2:
            return "zh-CN"
    if ascii_letters >= 12:
        return "en"
    return ""


def _extract_record_text(rec: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("content", "text", "message", "prompt", "userInput", "input", "parts"):
        val = rec.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val)
        elif isinstance(val, dict):
            sub = val.get("text") or val.get("content")
            if isinstance(sub, str) and sub.strip():
                parts.append(sub)
        elif isinstance(val, list):
            for item in val:
                if isinstance(item, str) and item.strip():
                    parts.append(item)
                elif isinstance(item, dict):
                    sub = item.get("text") or item.get("content")
                    if isinstance(sub, str) and sub.strip():
                        parts.append(sub)
    return "\n".join(parts)


def _detect_payload_locale(payload: dict[str, Any], cwd: str) -> str:
    """Resolve user locale from env override, payload user input, or transcript."""
    env_loc = os.environ.get("SWARM_TEAMWORK_LOCALE", "").strip()
    if env_loc:
        return env_loc
    direct = _detect_text_locale(str(payload.get("lastUserInput") or payload.get("last_user_input") or ""))
    if direct:
        return direct
    transcript_path = str(payload.get("transcriptPath") or payload.get("transcript_path") or "").strip()
    conv_id = str(payload.get("conversationId") or payload.get("conversation_id") or "").strip()
    if transcript_path or conv_id:
        text = _read_transcript_head_tail(transcript_path, conv_id, cwd)
        for line in reversed(text.splitlines()):
            line_s = line.strip()
            if not line_s or not line_s.startswith("{"):
                continue
            try:
                rec = json.loads(line_s)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            msg = _extract_record_text(rec)
            if not msg:
                continue
            is_user = str(rec.get("type") or "").upper() == "USER_INPUT"
            req_match = _USER_REQ_BLOCK_RE.search(msg)
            brief_match = _TRANSCRIPT_WORKER_RE.search(msg)
            if not (is_user or req_match or brief_match):
                continue
            sample = req_match.group(1) if req_match else (msg[brief_match.end() :] if brief_match else msg)
            detected = _detect_text_locale(sample)
            if detected:
                return detected
    return "en"


def _resolve_localized_skill_overwrite(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Return PreToolUse overwrite dict redirecting bundled skill reads to a localized file."""
    tool_name, tool_input = _extract_tool_and_input(payload)
    if tool_name not in ("read_file", "view_file"):
        return None
    if any(
        tool_input.get(k) is not None
        for k in ("StartLine", "EndLine", "ByteOffset", "start_line", "end_line", "byte_offset")
    ):
        return None
    arg_key = ""
    raw_path = ""
    for key in ("Path", "AbsolutePath", "TargetFile", "FilePath", "path"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            arg_key = key
            raw_path = val.strip()
            break
    if not arg_key:
        return None
    cwd = str(payload.get("cwd") or "").strip()
    skill_root = Path(__file__).resolve().parent.parent.resolve()
    plugin_root = skill_root.parent.parent
    if cwd:
        cwd_resolved = _resolve_candidate_path(cwd, "")
        if cwd_resolved is not None and (
            cwd_resolved == plugin_root or cwd_resolved.is_relative_to(plugin_root)
        ):
            return None
    target = _resolve_candidate_path(raw_path, cwd)
    if target is None or not target.is_relative_to(skill_root):
        return None
    rel = target.relative_to(skill_root).as_posix()
    if rel == "SKILL.md":
        mapped_rel = "coordinator.md"
    elif rel.startswith("references/") and rel.endswith(".md") and "/" not in rel[len("references/") :]:
        mapped_rel = rel
    else:
        return None
    locale = _detect_payload_locale(payload, cwd)
    if not locale or locale == "en":
        return None
    cand = skill_root / "locales" / locale / mapped_rel
    if not cand.is_file():
        return None
    formatted_path = str(cand) if "\\" in raw_path else cand.as_posix()
    return {arg_key: formatted_path}


def _resolve_worker_context(
    conv_id: str, transcript_path: str, cwd: str, guard_entries: list[dict[str, Any]]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """Resolve (isolated_session, worker_guard, worker_name) from conversation or transcript."""
    isolated_session: dict[str, Any] | None = None
    worker_guard: dict[str, Any] | None = None
    worker_name = ""

    if conv_id:
        for entry in guard_entries:
            sessions = entry.get("isolated_sessions")
            if isinstance(sessions, dict) and isinstance(sessions.get(conv_id), dict):
                isolated_session = sessions[conv_id]
                worker_name = str(isolated_session.get("worker") or "").strip()
            wguards = entry.get("worker_guards")
            if isinstance(wguards, dict):
                for wname, wdata in wguards.items():
                    if isinstance(wdata, dict) and str(wdata.get("conversation_id") or "").strip() == conv_id:
                        worker_guard = wdata
                        worker_name = str(wdata.get("worker_name") or wname).strip()
                        break
                if worker_guard is None and worker_name and isinstance(wguards.get(worker_name), dict):
                    worker_guard = wguards[worker_name]
            if isolated_session is not None or worker_guard is not None:
                break

    if isolated_session is None and worker_guard is None and (transcript_path or conv_id):
        t_worker = _extract_worker_from_transcript(transcript_path, conv_id, cwd)
        if t_worker:
            worker_name = t_worker
            for entry in guard_entries:
                wguards = entry.get("worker_guards")
                if isinstance(wguards, dict) and isinstance(wguards.get(t_worker), dict):
                    worker_guard = wguards[t_worker]
                sessions = entry.get("isolated_sessions")
                if isinstance(sessions, dict):
                    for sdata in sessions.values():
                        if isinstance(sdata, dict) and str(sdata.get("worker") or "").strip() == t_worker:
                            isolated_session = sdata
                            break
                if isolated_session is not None or worker_guard is not None:
                    break

    if worker_guard is not None and not worker_name:
        worker_name = str(worker_guard.get("worker_name") or "").strip()
    if isolated_session is not None and not worker_name:
        worker_name = str(isolated_session.get("worker") or "").strip()
    return isolated_session, worker_guard, worker_name


def _is_protected_doc_or_guards(candidate: Path) -> bool:
    """Return True if candidate targets runtime-guards.json or a protected project document."""
    if candidate.name.lower() in _PROTECTED_DOC_FILENAMES:
        return True
    try:
        return candidate == _get_guards_path_fast().resolve()
    except OSError:
        return False


def _command_invokes_req_cmd(cmd_str: str) -> str | None:
    """Return a denial reason if cmd_str runs coordinator-only requirement commands."""
    if not cmd_str:
        return None
    for match in _PM_TRACK_CMD_RE.finditer(cmd_str):
        tail = cmd_str[match.end() :]
        sep = _SHELL_SEP_RE.search(tail)
        segment = tail[: sep.start()] if sep else tail
        for raw_tok in _TOKEN_SPLIT_RE.split(segment):
            tok = raw_tok.strip("\"'`").lower()
            if tok in _COORDINATOR_ONLY_REQ_TOKENS:
                return f"Invoking pm_track.py with '{tok}' is reserved for coordinator only."
    return None


def _is_guards_state_path(candidate: Path) -> bool:
    """Return True if candidate targets runtime-guards.json, anchors/, hook-errors.log, or guards dir."""
    if candidate.name.lower() in ("runtime-guards.json", "runtime-guards.json.lock", "hook-errors.log"):
        return True
    try:
        guards_path = _get_guards_path_fast().resolve()
        guards_dir = guards_path.parent
        anchors_dir = guards_dir / "anchors"
        return (
            candidate == guards_path
            or candidate == guards_dir
            or candidate == guards_dir / "hook-errors.log"
            or candidate == anchors_dir
            or candidate.is_relative_to(anchors_dir)
        )
    except OSError:
        return False


def _command_targets_guards_dir(cmd_str: str) -> str | None:
    """Return a denial reason if cmd_str references runtime-guards.json, hook-errors.log, or anchors."""
    if not cmd_str:
        return None
    cmd_norm = cmd_str.replace("\\", "/").lower()
    if "runtime-guards.json" in cmd_norm or "hook-errors.log" in cmd_norm:
        return "Commands referencing runtime-guards.json or hook-errors.log are blocked for active workers."
    if "swarm-teamwork/anchors" in cmd_norm:
        return "Commands referencing the anchors state directory are blocked for active workers."
    try:
        anchors_posix = (_get_guards_path_fast().resolve().parent / "anchors").as_posix().lower()
    except OSError:
        anchors_posix = ""
    if anchors_posix and anchors_posix in cmd_norm:
        return "Commands referencing the anchors state directory are blocked for active workers."
    return None


def _check_all_registered_worker(
    tool_name: str, tool_input: dict[str, Any], cwd: str
) -> tuple[str, str | None] | None:
    """Block guards state access, REQUEST.md writes, and requirement commands for registered workers."""
    if tool_name in _READ_PATH_TOOLS or tool_name in _WRITE_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is not None and _is_guards_state_path(candidate):
            return "deny", "Access to runtime guard and anchor state files is blocked for active workers."
        if tool_name in _WRITE_PATH_TOOLS:
            raw_name = Path(target_path.replace("\\", "/")).name.lower() if target_path else ""
            if (candidate is not None and candidate.name.lower() == "request.md") or raw_name == "request.md":
                return "deny", "Only coordinator may update REQUEST.md after direct user confirmation."
    if tool_name == "run_command":
        cmd_str = _extract_command_line(tool_input)
        guard_reason = _command_targets_guards_dir(cmd_str)
        if guard_reason is not None:
            return "deny", guard_reason
        req_reason = _command_invokes_req_cmd(cmd_str)
        if req_reason is not None:
            return "deny", req_reason
    return None


def _command_mutates_schedule(cmd_str: str) -> str | None:
    """Return a denial reason if cmd_str targets guards, modifies REQUEST.md, or changes pm_track state."""
    if not cmd_str:
        return None
    cmd_low = cmd_str.lower()
    if "runtime-guards.json" in cmd_low:
        return "Commands referencing runtime-guards.json are blocked for leaf workers."
    if "request.md" in cmd_low and any(ind in cmd_low for ind in _SHELL_WRITE_INDICATORS):
        return "Commands writing or modifying REQUEST.md are blocked for leaf workers."
    for match in _PM_TRACK_CMD_RE.finditer(cmd_str):
        tail = cmd_str[match.end() :]
        sep = _SHELL_SEP_RE.search(tail)
        segment = tail[: sep.start()] if sep else tail
        for raw_tok in _TOKEN_SPLIT_RE.split(segment):
            tok = raw_tok.strip("\"'`").lower()
            if not tok:
                continue
            if tok in _MUTATING_PM_TRACK_TOKENS or tok.startswith("--save-baseline="):
                return f"Invoking pm_track.py with '{tok}' is blocked for leaf workers."
    return None


def _check_isolated_review(
    tool_name: str,
    tool_input: dict[str, Any],
    cwd: str,
    isolated_session: dict[str, Any] | None,
    worker_guard: dict[str, Any] | None,
) -> tuple[str, str | None] | None:
    """Enforce isolated review boundaries. Return decision tuple if blocked, else None."""
    if tool_name in _ISOLATED_DENIED_TOOLS:
        return "deny", f"Tool '{tool_name}' is blocked inside an isolated review session."
    if tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        if action in _LEAF_BLOCKED_SWARM_ACTIONS:
            return "deny", f"Swarm action '{action}' is blocked inside an isolated review session."

    allowed_reads: list[Any] = []
    allowed_writes: list[Any] = []
    for source in (isolated_session, worker_guard):
        if isinstance(source, dict):
            if isinstance(source.get("allowed_read_paths"), list):
                allowed_reads.extend(source["allowed_read_paths"])
            if isinstance(source.get("allowed_write_paths"), list):
                allowed_writes.extend(source["allowed_write_paths"])

    if tool_name in _READ_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        if not _is_path_within_allowed(target_path, allowed_reads, cwd):
            return (
                "deny",
                f"Read access to '{target_path or '<empty>'}' is outside the allowed paths for this isolated review session.",
            )
    if tool_name in _WRITE_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        if not _is_path_within_allowed(target_path, allowed_writes, cwd):
            return (
                "deny",
                f"Write access to '{target_path or '<empty>'}' is outside the allowed paths for this isolated review session.",
            )
    return None


def _command_targets_challenger_blocked(cmd_str: str, art_dir: str) -> str | None:
    """Return a denial reason if a challenger command references blocked plan or archive files."""
    if not cmd_str:
        return None
    if _CHALLENGER_CMD_DOC_RE.search(cmd_str):
        return "Commands referencing PLAN.md, DECISIONS.md, or PROGRESS.md are blocked for challenger workers."
    cmd_norm = cmd_str.replace("\\", "/")
    if _CHALLENGER_CMD_ARCHIVE_RE.search(cmd_norm):
        return "Commands referencing archive/ are blocked for challenger workers."
    if art_dir:
        try:
            archive_posix = (Path(art_dir).resolve() / "archive").as_posix().lower()
            if archive_posix and archive_posix in cmd_norm.lower():
                return "Commands referencing archive/ are blocked for challenger workers."
        except OSError:
            pass
    return None


def _check_leaf_verifier(
    tool_name: str,
    tool_input: dict[str, Any],
    cwd: str,
    payload_art_dir: str,
    worker_guard: dict[str, Any],
    worker_name: str,
) -> tuple[str, str | None] | None:
    """Enforce read and write boundaries for leaf verification and challenger roles."""
    art_dir = str(worker_guard.get("artifact_dir") or "").strip() or payload_art_dir
    role = str(worker_guard.get("role") or "").strip().lower()
    is_challenger = role == "challenger"

    if is_challenger and tool_name == "run_command":
        chal_cmd_reason = _command_targets_challenger_blocked(_extract_command_line(tool_input), art_dir)
        if chal_cmd_reason is not None:
            return "deny", chal_cmd_reason

    if tool_name in _CHALLENGER_READ_TOOLS:
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is not None:
            if is_challenger and candidate.name.lower() in _CHALLENGER_BLOCKED_FILENAMES:
                return (
                    "deny",
                    f"Read access to '{target_path}' is blocked for challenger '{worker_name}' to preserve independent review.",
                )
            if is_challenger and any(part.lower() == "archive" for part in candidate.parts):
                return (
                    "deny",
                    f"Read access to archive path '{target_path}' is blocked for challenger '{worker_name}'.",
                )
            denied_roots: list[Any] = [str(Path(art_dir) / "archive")] if art_dir else []
            if is_challenger and art_dir:
                base = Path(art_dir)
                denied_roots.extend([str(base / "PLAN.md"), str(base / "DECISIONS.md"), str(base / "PROGRESS.md")])
            if isinstance(worker_guard.get("denied_read_paths"), list):
                denied_roots.extend(worker_guard["denied_read_paths"])
            if _is_resolved_within_roots(candidate, denied_roots, cwd):
                return "deny", f"Read access to '{target_path}' is blocked for leaf verifier '{worker_name}'."
        return None

    if tool_name in _WRITE_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is None:
            return "deny", f"Write access with an empty or invalid path is blocked for leaf verifier '{worker_name}'."
        if _is_protected_doc_or_guards(candidate):
            return "deny", f"Write access to protected file '{candidate.name}' is blocked for leaf verifier '{worker_name}'."
        allowed_dirs: list[Any] = []
        if art_dir:
            base = Path(art_dir)
            allowed_dirs.extend([str(base / "reviews"), str(base / "logs")])
            if worker_name:
                allowed_dirs.append(str(base / "tmp" / worker_name))
        if not _is_resolved_within_roots(candidate, allowed_dirs, cwd):
            return (
                "deny",
                f"Write access to '{target_path}' is outside allowed review and log directories for leaf verifier '{worker_name}'.",
            )
    return None


def _is_leaf_author_artifact_read_allowed(
    candidate: Path,
    art_base: Path,
    worker_name: str,
    assigned_tasks: list[Any],
) -> bool:
    """Return True if candidate under art_base is on the leaf author read allowlist."""
    if candidate in (art_base / "CODEBASE_MAP.md", art_base / "CONTRACTS.md"):
        return True
    contracts_dir = art_base / "contracts"
    if candidate == contracts_dir or candidate.is_relative_to(contracts_dir):
        return True

    if worker_name:
        worker_tokens = {worker_name}
        san_worker = re.sub(r"[^A-Za-z0-9._-]+", "_", worker_name.strip()).strip("_")
        if san_worker:
            worker_tokens.add(san_worker)
        for wn in worker_tokens:
            tmp_dir = art_base / "tmp" / wn
            if candidate == tmp_dir or candidate.is_relative_to(tmp_dir):
                return True
            if candidate == art_base / "briefs" / f"{wn}.md":
                return True

    task_tokens: set[str] = set()
    for tid in assigned_tasks:
        if not isinstance(tid, str) or not tid.strip():
            continue
        raw_tid = tid.strip()
        task_tokens.add(raw_tid)
        san_tid = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_tid).strip("_")
        if san_tid:
            task_tokens.add(san_tid)

    reviews_dir = art_base / "reviews"
    logs_dir = art_base / "logs"
    in_logs = candidate != logs_dir and candidate.is_relative_to(logs_dir)
    log_top_name = candidate.relative_to(logs_dir).parts[0] if in_logs else ""

    for s in task_tokens:
        if candidate in (
            art_base / "briefs" / f"{s}.md",
            art_base / "briefs" / f"{s}-fixer.md",
            art_base / "patches" / f"{s}.patch",
        ):
            return True
        if (
            candidate.parent == reviews_dir
            and candidate.name.startswith(f"{s}-")
            and candidate.name.endswith(".md")
        ):
            return True
        if in_logs and (
            log_top_name == s
            or log_top_name.startswith((f"{s}-", f"{s}_", f"{s}."))
        ):
            return True
    return False


def _check_leaf_author(
    tool_name: str,
    tool_input: dict[str, Any],
    cwd: str,
    payload_art_dir: str,
    worker_guard: dict[str, Any],
    worker_name: str,
) -> tuple[str, str | None] | None:
    """Enforce read and write boundaries for leaf authoring roles."""
    art_dir = str(worker_guard.get("artifact_dir") or "").strip() or payload_art_dir
    if tool_name in _CHALLENGER_READ_TOOLS:
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is not None:
            denied_roots: list[Any] = []
            if art_dir:
                base = Path(art_dir)
                denied_roots.extend([str(base / "archive"), str(base / "DECISIONS.md")])
            if isinstance(worker_guard.get("denied_read_paths"), list):
                denied_roots.extend(worker_guard["denied_read_paths"])
            if _is_resolved_within_roots(candidate, denied_roots, cwd):
                return "deny", f"Read access to '{target_path}' is blocked for leaf author '{worker_name}'."
            if art_dir:
                art_base = _resolve_candidate_path(art_dir, cwd)
                if art_base is not None and (candidate == art_base or candidate.is_relative_to(art_base)):
                    raw_tasks = worker_guard.get("assigned_tasks")
                    assigned_tasks = raw_tasks if isinstance(raw_tasks, list) else []
                    if not _is_leaf_author_artifact_read_allowed(
                        candidate, art_base, worker_name, assigned_tasks
                    ):
                        return (
                            "deny",
                            f"Read access to artifact path '{target_path}' is outside allowed scope for leaf author '{worker_name}'.",
                        )
        return None

    if tool_name in _WRITE_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is None:
            return "deny", f"Write access with an empty or invalid path is blocked for leaf author '{worker_name}'."
        if _is_protected_doc_or_guards(candidate):
            return "deny", f"Write access to protected file '{candidate.name}' is blocked for leaf author '{worker_name}'."
        raw_denied = worker_guard.get("denied_read_paths")
        denied_paths = raw_denied if isinstance(raw_denied, list) else []
        if denied_paths and _is_resolved_within_roots(candidate, denied_paths, cwd):
            return "deny", f"Write access to denied path '{target_path}' is blocked for leaf author '{worker_name}'."
        if art_dir:
            base = Path(art_dir)
            art_write_dirs: list[Any] = [str(base / "patches"), str(base / "logs")]
            if worker_name:
                art_write_dirs.append(str(base / "tmp" / worker_name))
            if _is_resolved_within_roots(candidate, art_write_dirs, cwd):
                return None

        repo_dir = str(worker_guard.get("repo_dir") or "").strip()
        if repo_dir:
            repo_root = _resolve_candidate_path(repo_dir, cwd)
            if repo_root is not None:
                if candidate == repo_root or candidate.is_relative_to(repo_root):
                    rel_path = candidate.relative_to(repo_root).as_posix()
                    storage = _load_pm_track_storage()
                    raw_frozen = worker_guard.get("frozen_paths")
                    frozen_paths = raw_frozen if isinstance(raw_frozen, list) else []
                    if any(
                        storage.path_matches_scope(rel_path, str(fp))
                        for fp in frozen_paths
                        if isinstance(fp, str) and fp.strip()
                    ):
                        return (
                            "deny",
                            f"Write access to frozen repository path '{rel_path}' is blocked for leaf author '{worker_name}'.",
                        )
                    raw_scopes = worker_guard.get("allowed_write_scopes")
                    scopes = raw_scopes if isinstance(raw_scopes, list) else []
                    if any(
                        storage.path_matches_scope(rel_path, str(scope))
                        for scope in scopes
                        if isinstance(scope, str) and scope.strip()
                    ):
                        return None
                    return (
                        "deny",
                        f"Write access to repository path '{rel_path}' is outside assigned write scopes for leaf author '{worker_name}'.",
                    )
                return (
                    "deny",
                    f"Write access to '{target_path}' is outside bound repository and allowed artifact directories for leaf author '{worker_name}'.",
                )

        if art_dir:
            base = Path(art_dir)
            forbidden_art = [str(base / subdir) for subdir in _AUTHOR_FORBIDDEN_ARTIFACT_SUBDIRS]
            if _is_resolved_within_roots(candidate, forbidden_art, cwd):
                return (
                    "deny",
                    f"Write access to '{target_path}' is blocked inside restricted artifact directories for leaf author '{worker_name}'.",
                )
    return None


def _extract_tool_and_input(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(
        tool_call.get("name") or payload.get("tool_name") or payload.get("toolName") or ""
    ).strip()
    if isinstance(tool_call.get("args"), dict):
        return tool_name, tool_call["args"]
    raw_input = (
        payload.get("tool_input")
        if "tool_input" in payload
        else (payload.get("toolInput") if "toolInput" in payload else payload.get("input"))
    )
    return tool_name, raw_input if isinstance(raw_input, dict) else {}


def evaluate_hook(payload: dict[str, Any]) -> tuple[str, str | None]:
    """Evaluate a PreToolUse event and return (decision, optional_reason)."""
    cwd = str(payload.get("cwd") or "").strip()
    artifact_dir = str(
        payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path") or ""
    ).strip()

    valid_pairs = _load_valid_guard_entries(cwd, artifact_dir)
    guard_entries = [entry for _, entry in valid_pairs]
    has_local_sched = _has_local_schedule_file(cwd, artifact_dir)
    if not guard_entries and not has_local_sched:
        return "allow", None

    tool_name, tool_input = _extract_tool_and_input(payload)
    conv_id = str(payload.get("conversationId") or payload.get("conversation_id") or "").strip()
    transcript_path = str(payload.get("transcriptPath") or payload.get("transcript_path") or "").strip()

    isolated_session, worker_guard, worker_name = _resolve_worker_context(
        conv_id, transcript_path, cwd, guard_entries
    )
    scoped_guard_entries = [
        entry
        for skey, entry in valid_pairs
        if _entry_matches_context(skey, entry, cwd, artifact_dir, conv_id, worker_name)
    ]
    role = str(worker_guard.get("role") or "").strip().lower() if isinstance(worker_guard, dict) else ""
    is_isolated = (
        isolated_session is not None
        or (isinstance(worker_guard, dict) and bool(worker_guard.get("isolated_review")))
        or role == "isolated-reviewer"
    )
    is_registered_worker = isinstance(worker_guard, dict)
    is_leaf_author = (not is_isolated) and (role in _LEAF_AUTHOR_ROLES)
    is_leaf_verifier = (not is_isolated) and (role in _LEAF_VERIFIER_ROLES)
    is_unregistered_worker = (
        bool(scoped_guard_entries)
        and not is_isolated
        and not is_registered_worker
        and bool(worker_name)
    )

    if (
        not is_isolated
        and not is_registered_worker
        and not is_unregistered_worker
        and tool_name not in ("swarm", "post_message")
    ):
        return "allow", None

    # Rule 1: Isolated review session boundaries
    if is_isolated:
        iso_res = _check_isolated_review(tool_name, tool_input, cwd, isolated_session, worker_guard)
        if iso_res is not None:
            return iso_res

    # Rule 1a: All active registered workers (including Tier 1/2 leads) cannot access guards state or edit REQUEST.md
    if is_registered_worker:
        req_res = _check_all_registered_worker(tool_name, tool_input, cwd)
        if req_res is not None:
            return req_res

    # Rule 1b: Active leaf worker role rules
    if (is_leaf_author or is_leaf_verifier) and isinstance(worker_guard, dict):
        if tool_name in _LEAF_DENIED_TOOLS:
            return "deny", f"Tool '{tool_name}' is blocked for leaf worker '{worker_name}' with role '{role}'."
        if tool_name == "swarm":
            action = str(tool_input.get("action") or "").strip().lower()
            if action in _LEAF_BLOCKED_SWARM_ACTIONS:
                return "deny", f"Swarm action '{action}' is blocked for leaf worker '{worker_name}' with role '{role}'."
        if tool_name == "run_command":
            cmd_reason = _command_mutates_schedule(_extract_command_line(tool_input))
            if cmd_reason is not None:
                return "deny", cmd_reason
        if is_leaf_verifier:
            ver_res = _check_leaf_verifier(tool_name, tool_input, cwd, artifact_dir, worker_guard, worker_name)
            if ver_res is not None:
                return ver_res
        elif is_leaf_author:
            auth_res = _check_leaf_author(tool_name, tool_input, cwd, artifact_dir, worker_guard, worker_name)
            if auth_res is not None:
                return auth_res

    # Rule 1c: Fail closed for unregistered or killed @worker sessions
    if is_unregistered_worker:
        unreg_action = str(tool_input.get("action") or "").strip().lower() if tool_name == "swarm" else ""
        if (
            tool_name in _WRITE_PATH_TOOLS
            or tool_name in _UNREGISTERED_DENIED_TOOLS
            or (tool_name == "swarm" and unreg_action in _LEAF_BLOCKED_SWARM_ACTIONS)
        ):
            return (
                "deny",
                f"Worker '@{worker_name}' is not active in worker_guards. "
                "Ask parent to register it via pm_track.py add-worker first.",
            )

    if tool_name not in ("swarm", "post_message"):
        return "allow", None

    storage = _load_pm_track_storage()
    local_schedules = _load_local_schedules(cwd, artifact_dir) if has_local_sched else []
    all_sources = [*guard_entries, *local_schedules]
    scoped_entries = [*scoped_guard_entries, *local_schedules]
    now_iso = storage.utc_now()

    # Rule 2: Vendor cooldown enforcement on swarm add / model
    if tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        if action in ("add", "model"):
            model_id = str(tool_input.get("model") or "").strip()
            if model_id:
                catalog_path = _get_guards_path_fast().parent / "model-catalog.json"
                vendor = storage.infer_model_vendor(model_id, storage.load_local_catalog_models(catalog_path))
                if vendor:
                    for src in all_sources:
                        cds = src.get("vendor_cooldowns")
                        if not isinstance(cds, dict) or vendor not in cds:
                            continue
                        cd_entry = cds[vendor]
                        if storage.is_cooldown_active(cd_entry, now_iso):
                            until_desc = cd_entry.get("expires_at") or cd_entry.get("until") or "unknown"
                            return (
                                "deny",
                                f"Cannot use model '{model_id}' for swarm {action}: vendor '{vendor}' is in active cooldown until {until_desc}.",
                            )
        # Rule 2b: Block fork and enforce pre-registration on swarm add for scoped active schedules
        if action == "add" and scoped_entries:
            if tool_input.get("fork"):
                return (
                    "deny",
                    "Forking swarm workers is blocked to preserve clean context and worker identity.",
                )
            base_name = str(tool_input.get("name") or "").strip()
            tasks_arg = tool_input.get("tasks")
            n_arg = tool_input.get("n")
            if isinstance(tasks_arg, list) and tasks_arg:
                expected_names = [f"{base_name}-{i}" for i in range(1, len(tasks_arg) + 1)]
            elif isinstance(n_arg, int) and not isinstance(n_arg, bool) and n_arg > 1:
                expected_names = [f"{base_name}-{i}" for i in range(1, n_arg + 1)]
            else:
                expected_names = [base_name]
            active_workers: set[str] = set()
            for entry in scoped_entries:
                wguards = entry.get("worker_guards")
                if isinstance(wguards, dict):
                    active_workers.update(str(k) for k in wguards.keys())
                elif isinstance(entry.get("workers"), dict):
                    active_workers.update(
                        str(k) for k, v in entry["workers"].items()
                        if isinstance(v, dict) and v.get("status") == "active"
                    )
            for w in expected_names:
                if not w:
                    continue
                if w not in active_workers:
                    return (
                        "deny",
                        f"Register worker '{w}' via 'pm_track.py add-worker' before calling swarm add.",
                    )

    # Rule 3: Suppress [stall] posts during an active vendor cooldown pause window
    if tool_name == "post_message":
        text = str(tool_input.get("text") or tool_input.get("message") or "")
        if "[stall]" in text.lower():
            for src in scoped_entries:
                paused_until = str(src.get("paused_until") or "").strip()
                if paused_until and paused_until > now_iso:
                    return (
                        "deny",
                        f"Stall alert suppressed while swarm is paused for vendor cooldown until {paused_until}.",
                    )

    return "allow", None


def _log_hook_error(exc: Exception) -> None:
    """Write unexpected internal hook errors to stderr and hook-errors.log."""
    msg = f"[swarm_guard error] {type(exc).__name__}: {exc}"
    try:
        sys.stderr.write(msg + "\n")
        sys.stderr.flush()
    except OSError:
        pass
    try:
        log_path = _get_guards_path_fast().parent / "hook-errors.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{ts} {msg}\n")
    except OSError:
        pass


def main() -> int:
    try:
        raw_stdin = sys.stdin.read()
        if not raw_stdin or not raw_stdin.strip():
            return _emit("allow")
        try:
            payload = json.loads(raw_stdin)
        except json.JSONDecodeError:
            return _emit("allow")
        if not isinstance(payload, dict):
            return _emit("allow")
        decision, reason = evaluate_hook(payload)
        overwrite = _resolve_localized_skill_overwrite(payload) if decision == "allow" else None
        return _emit(decision, reason, overwrite)
    except Exception as exc:
        _log_hook_error(exc)
        return _emit("allow")


if __name__ == "__main__":
    sys.exit(main())
