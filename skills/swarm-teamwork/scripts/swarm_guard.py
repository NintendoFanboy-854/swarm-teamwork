#!/usr/bin/env python3
"""PreToolUse hook for isolated review, leaf role rules, cooldowns, and pause windows.

Uses Python 3.10+ standard library only and fails closed on malformed non-empty input
or unexpected internal errors.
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
_CRITIC_DENIED_TOOLS = _LEAF_DENIED_TOOLS | {
    "run_command", "grep_search", "find_by_name", "view_code_item", "view_file_outline",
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
_CHALLENGER_BLOCKED_FILENAMES = {
    "plan.md", "decisions.md", "progress.md", "handoff.md", "schedule.json",
}
_NON_LEAF_DIRECT_WRITE_BLOCKED = {"schedule.json", "progress.md", "handoff.md"}
_WRITE_PATH_TOOLS = {
    "write_file", "edit_file", "write_to_file",
    "replace_file_content", "multi_replace_file_content",
}
_LEAF_AUTHOR_ROLES = {"implementer", "fixer", "test-author"}
_LEAF_VERIFIER_ROLES = {
    "verifier", "critic", "challenger", "sec-auditor", "final-auditor",
}
_SCOPED_VERIFIER_ROLES = {"verifier", "sec-auditor", "challenger"}
_LEAF_POST_ROLES = _LEAF_AUTHOR_ROLES | _LEAF_VERIFIER_ROLES | {"explorer", "isolated-reviewer"}
_REVIEW_ROUTING_ROLES = {"verifier", "challenger", "isolated-reviewer", "sec-auditor"}
_LEAF_AND_SPECIAL_ROLES = (
    _LEAF_AUTHOR_ROLES | _LEAF_VERIFIER_ROLES | {"explorer", "monitor", "isolated-reviewer"}
)
_LEAF_BLOCKED_SWARM_ACTIONS = {"add", "kill", "model", "title"}
_PROTECTED_DOC_FILENAMES = {
    "schedule.json", "progress.md", "contracts.md", "codebase_map.md",
    "decisions.md", "plan.md", "request.md", "handoff.md", "runtime-guards.json",
}
_AUTHOR_FORBIDDEN_ARTIFACT_SUBDIRS = ("reviews", "briefs", "archive", "isolated")
_REPO_ARTIFACT_LEAK_DIRS = {"briefs", "reviews", "patches", "isolated"}
_VERIFIER_SCOPED_SUBDIRS = {"briefs", "patches", "reviews", "logs"}
_COORDINATOR_ONLY_REQ_TOKENS = {
    "init", "lock-request", "add-req", "update-req", "confirm-intent", "--clear-user-decision",
}
_APPLY_PLAN_COORDINATOR_SECTIONS = ("lock_request", "requirements", "init")
_ESCALATED_RETIRE_DENY_MSG = (
    "Retiring task/milestone with a challenger-verified awaiting_user_decision conflict "
    "is reserved for coordinator after user decision."
)
_MUTATING_PM_TRACK_TOKENS = {
    "init", "apply-plan", "add-milestone", "activate-milestone", "close-milestone",
    "drop-milestone", "add-task", "update-task", "cancel-task",
    "set-task-status", "run-verify", "record-review", "resolve-challenge",
    "complete-task", "add-worker", "switch-model", "kill-worker",
    "vendor-cooldown", "check-quota", "prepare-isolated-review", "add-issue",
    "close-issue", "set-metric", "gc", "render", "handoff", "model-stats",
    "sync-models", "lock-request", "add-req", "update-req",
    "confirm-intent", "add-source", "write-brief", "--write-python-path",
    "--save-baseline",
}
_SWARM_SCHEDULE_SIGNATURE_KEYS = frozenset({"milestones", "tasks", "request_anchor", "workers"})
_CHALLENGER_CMD_DOC_RE = re.compile(
    r"(?<![a-z0-9_-])(?:(?:plan|decisions|progress|handoff)\.md|schedule\.json)(?![a-z0-9_-])",
    re.IGNORECASE,
)
_CHALLENGER_CMD_ARCHIVE_RE = re.compile(
    r"(?:^|[\s\"'`/\\])archive(?:/|\\|$|[\s\"'`])", re.IGNORECASE
)
_TRANSCRIPT_WORKER_RE = re.compile(
    r"You have just started\.\s+(?:Your assignment \(|Assignment )recorded on the board as #\d+ for @([a-z0-9][a-z0-9_-]{0,23})\)?:"
)
_BRAIN_UUID_RE = re.compile(r"brain/([0-9a-f-]{36})", re.IGNORECASE)
_PM_TRACK_CMD_RE = re.compile(r"(?<![A-Za-z0-9_-])pm_track\.py\b", re.IGNORECASE)
_SHELL_SEP_RE = re.compile(r"&&|\|\||[;|\r\n]")
_TOKEN_SPLIT_RE = re.compile(r"[\s()]+")
_FENCED_BLOCK_RE = re.compile(r"(?P<fence>`{3,}|~{3,}).*?(?P=fence)", re.DOTALL)
_SKILL_ACTIVATION_RE = re.compile(
    r'<SKILL>\s*The user requested you read and use the "swarm-teamwork" skill\.',
    re.IGNORECASE,
)
_LEADING_SLASH_ACTIVATION_RE = re.compile(r"^\s*/swarm-teamwork(?:\s|$)", re.IGNORECASE)
_AT_ALL_RE = re.compile(r"(?<![A-Za-z0-9_.-])@all(?![A-Za-z0-9_-])", re.IGNORECASE)
_BOARD_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9_.-])@([a-z0-9][a-z0-9_-]{0,23})\b", re.IGNORECASE
)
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
    override = os.environ.get("SWARM_TEAMWORK_GUARDS_PATH", "").strip()
    return (
        Path(override)
        if override
        else (Path.home() / ".gemini" / "config" / "swarm-teamwork" / "runtime-guards.json")
    )


def _load_pm_track_storage() -> Any:
    """Import pm_track_lib.storage lazily after confirming active guard state."""
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from pm_track_lib import storage  # noqa: PLC0415

    return storage


def _sanitize_token(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("_")


def _norm_path_for_search(raw: str) -> str:
    norm = raw.replace("\\", "/")
    return norm.lower() if sys.platform == "win32" else norm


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


def _find_incompatible_local_schedule(
    cwd: str,
    artifact_dir: str,
    *,
    session_activated: bool = False,
    has_matching_guard: bool = False,
) -> tuple[str, Any] | None:
    """Return (schedule_path, found_version_or_error) if a swarm-teamwork schedule.json is not schema_version 4."""
    seen: set[str] = set()
    scoped_active = session_activated or has_matching_guard
    for base, is_art_dir in ((artifact_dir, True), (cwd, False)):
        cleaned = str(base or "").strip()
        if not cleaned:
            continue
        try:
            sched = (Path(cleaned) / "schedule.json").resolve()
            key = sched.as_posix()
            if key in seen or not sched.is_file():
                continue
            seen.add(key)
            raw_text = sched.read_text(encoding="utf-8")
        except OSError:
            continue
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            if scoped_active and is_art_dir:
                return key, "invalid JSON"
            continue
        if not isinstance(parsed, dict):
            if scoped_active and is_art_dir:
                return key, type(parsed).__name__
            continue
        has_sig = any(k in parsed for k in _SWARM_SCHEDULE_SIGNATURE_KEYS)
        has_ver = "schema_version" in parsed
        if is_art_dir:
            if not scoped_active and not (has_ver or has_sig):
                continue
        else:
            if not (has_ver and has_sig):
                continue
        ver = parsed.get("schema_version")
        if isinstance(ver, bool) or ver != 4:
            return key, ver
    return None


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


def _is_write_outside_art_and_guards(tool_input: dict[str, Any], cwd: str, artifact_dir: str) -> bool:
    """Return True if a write target resolves outside artifact_dir and guards_dir."""
    target_path = _extract_tool_path(tool_input)
    candidate = _resolve_candidate_path(target_path, cwd)
    if candidate is None:
        return True
    allowed_roots: list[Any] = []
    if artifact_dir:
        allowed_roots.append(artifact_dir)
    try:
        allowed_roots.append(str(_get_guards_path_fast().resolve().parent))
    except OSError:
        pass
    return not _is_resolved_within_roots(candidate, allowed_roots, cwd)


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
    sched_key: str,
    entry: dict[str, Any],
    cwd: str,
    artifact_dir: str,
    conv_id: str,
    matched_sched_key: str,
    worker_name: str = "",
) -> bool:
    """Return True if a runtime-guards entry applies to the current conversation or path context."""
    if matched_sched_key and sched_key == matched_sched_key:
        return True
    sessions, wguards = entry.get("isolated_sessions"), entry.get("worker_guards")
    if conv_id and (
        (isinstance(sessions, dict) and conv_id in sessions)
        or (
            isinstance(wguards, dict)
            and any(
                isinstance(w, dict) and str(w.get("conversation_id") or "").strip() == conv_id
                for w in wguards.values()
            )
        )
    ):
        return True
    if not cwd and not artifact_dir:
        return not worker_name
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
    """Load schema_version 4 runtime-guards.json (schedule_key, entry) pairs whose schedule exists."""
    guards_path = _get_guards_path_fast()
    try:
        if not guards_path.is_file() or guards_path.stat().st_size <= 2:
            return []
        raw = json.loads(guards_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    ver = raw.get("schema_version") if isinstance(raw, dict) else None
    schedules = raw.get("schedules") if isinstance(raw, dict) else None
    if isinstance(ver, bool) or ver != 4 or not isinstance(schedules, dict) or not schedules:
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
    """Load local schema_version 4 schedule.json files under cwd or artifact_dir if present."""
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
            if isinstance(parsed, dict) and not isinstance(ver, bool) and ver == 4:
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


def _resolve_transcript_path(transcript_path: str, conv_id: str, cwd: str) -> Path | None:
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
            return None
        return resolved
    except OSError:
        return None


def _read_transcript_head(transcript_path: str, conv_id: str, cwd: str, max_bytes: int = 16384) -> str:
    """Read head (default 16 KB) of transcript.jsonl if available."""
    resolved = _resolve_transcript_path(transcript_path, conv_id, cwd)
    if resolved is None:
        return ""
    try:
        with resolved.open("rb") as handle:
            return handle.read(max_bytes).decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _read_transcript_head_tail(transcript_path: str, conv_id: str, cwd: str) -> str:
    """Read head (16 KB) and tail (32 KB) of transcript.jsonl if available."""
    resolved = _resolve_transcript_path(transcript_path, conv_id, cwd)
    if resolved is None:
        return ""
    try:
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


def _extract_record_text_parts(rec: dict[str, Any]) -> list[str]:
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
    return parts


def _extract_record_text(rec: dict[str, Any]) -> str:
    return "\n".join(_extract_record_text_parts(rec))


def _text_has_activation_signal(raw_text: str, check_leading: bool = False) -> bool:
    """Check stripped text for swarm-teamwork SKILL tag or leading /swarm-teamwork command."""
    if not raw_text:
        return False
    cleaned = _FENCED_BLOCK_RE.sub(" ", raw_text)
    if _SKILL_ACTIVATION_RE.search(cleaned):
        return True
    if check_leading and _LEADING_SLASH_ACTIVATION_RE.match(cleaned):
        return True
    for req_match in _USER_REQ_BLOCK_RE.finditer(cleaned):
        if _LEADING_SLASH_ACTIVATION_RE.match(req_match.group(1)):
            return True
    return False


def _is_swarm_teamwork_session_activated(
    payload: dict[str, Any], cwd: str, conv_id: str, transcript_path: str
) -> bool:
    """Return True if the coordinator session activated the /swarm-teamwork skill."""
    if _extract_worker_from_transcript(transcript_path, conv_id, cwd):
        return False
    last_user = str(payload.get("lastUserInput") or payload.get("last_user_input") or "")
    if _text_has_activation_signal(last_user, check_leading=True):
        return True
    head_text = _read_transcript_head(transcript_path, conv_id, cwd, max_bytes=16384)
    if not head_text:
        return False
    non_json_lines: list[str] = []
    for line in head_text.splitlines():
        line_s = line.strip()
        if not line_s:
            continue
        if line_s.startswith("{"):
            try:
                rec = json.loads(line_s)
            except json.JSONDecodeError:
                approx = (
                    line_s.replace('\\"', '"')
                    .replace("\\n", "\n")
                    .replace("\\r", "\r")
                    .replace("\\t", "\t")
                )
                if _text_has_activation_signal(approx, check_leading=False):
                    return True
                if re.search(r'"type"\s*:\s*"USER_INPUT"', approx, re.IGNORECASE):
                    m_val = re.search(
                        r'"(?:content|text|message|prompt|userInput|input)"\s*:\s*"([^"]*)"',
                        approx,
                    )
                    if m_val and _text_has_activation_signal(m_val.group(1), check_leading=True):
                        return True
                continue
            if not isinstance(rec, dict):
                continue
            is_user = str(rec.get("type") or "").upper() == "USER_INPUT"
            for part in _extract_record_text_parts(rec):
                if _text_has_activation_signal(part, check_leading=is_user):
                    return True
        else:
            non_json_lines.append(line)
    if non_json_lines and _text_has_activation_signal("\n".join(non_json_lines), check_leading=False):
        return True
    return False


def _is_schedule_request_unlocked(entry: dict[str, Any]) -> bool:
    if entry.get("request_locked") is False:
        return True
    anchor = entry.get("request_anchor")
    return isinstance(anchor, dict) and anchor.get("locked") is False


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


def _normalize_locale_tag(raw: str) -> str:
    """Normalize a locale string to a supported language tag, or empty string if unrecognized."""
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return ""
    if cleaned.startswith(("zh", "chinese")):
        return "zh-CN"
    if cleaned.startswith(("ja", "japanese")):
        return "ja"
    if cleaned.startswith(("ko", "korean")):
        return "ko"
    if cleaned.startswith(("en", "english")):
        return "en"
    return ""


def _detect_system_locale() -> str:
    """Detect system locale with SWARM_TEAMWORK_SYSTEM_LOCALE, POSIX env, Windows UI, and locale fallback."""
    env_override = os.environ.get("SWARM_TEAMWORK_SYSTEM_LOCALE", "").strip()
    if env_override:
        return _normalize_locale_tag(env_override) or "en"
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        raw_val = os.environ.get(env_key, "").strip()
        if not raw_val:
            continue
        parts = raw_val.split(":") if env_key == "LANGUAGE" else [raw_val]
        for part in parts:
            tok = part.strip()
            if not tok:
                continue
            base_tok = tok.split(".", 1)[0].split("@", 1)[0].upper()
            if base_tok in ("C", "POSIX"):
                continue
            norm = _normalize_locale_tag(tok)
            if norm:
                return norm
    if sys.platform == "win32":
        try:
            import ctypes  # noqa: PLC0415
            import locale as _locale  # noqa: PLC0415

            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            win_tag = _locale.windows_locale.get(lang_id, "")
            norm = _normalize_locale_tag(win_tag)
            if norm:
                return norm
        except Exception:
            pass
    try:
        import locale as _locale  # noqa: PLC0415

        loc_name = _locale.getlocale()[0] or ""
        base_loc = loc_name.split(".", 1)[0].split("@", 1)[0].upper()
        if base_loc not in ("", "C", "POSIX"):
            norm = _normalize_locale_tag(loc_name)
            if norm:
                return norm
    except Exception:
        pass
    return "en"


def _parse_optional_int(val: Any) -> tuple[bool, int | None]:
    """Parse an optional int value (rejecting booleans). Return (valid, parsed_or_none)."""
    if val is None:
        return True, None
    if isinstance(val, bool):
        return False, None
    if isinstance(val, int):
        return True, val
    if isinstance(val, str) and val.strip():
        try:
            return True, int(val.strip())
        except ValueError:
            return False, None
    return False, None


def _detect_payload_locale(payload: dict[str, Any], cwd: str) -> str:
    """Resolve user locale from env override, payload user input, transcript, or system locale."""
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
    return _detect_system_locale()


def _resolve_localized_skill_overwrite(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Return PreToolUse overwrite dict redirecting bundled skill reads to a localized file."""
    tool_name, tool_input = _extract_tool_and_input(payload)
    if tool_name not in ("read_file", "view_file"):
        return None
    if tool_input.get("ByteOffset") is not None or tool_input.get("byte_offset") is not None:
        return None
    for skey in ("StartLine", "start_line"):
        if tool_input.get(skey) is not None:
            start_ok, start_int = _parse_optional_int(tool_input.get(skey))
            if not start_ok or (start_int is not None and start_int > 1):
                return None
    end_ints: list[int] = []
    for ekey in ("EndLine", "end_line"):
        if tool_input.get(ekey) is not None:
            end_ok, end_int = _parse_optional_int(tool_input.get(ekey))
            if not end_ok or end_int is None:
                return None
            end_ints.append(end_int)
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
    if end_ints:
        try:
            if not target.is_file():
                return None
            target_line_count = len(target.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            return None
        if any(ei < target_line_count for ei in end_ints):
            return None
    locale = _detect_payload_locale(payload, cwd)
    if not locale or locale == "en":
        return None
    try:
        locales_root = (skill_root / "locales").resolve()
        cand = (skill_root / "locales" / locale / mapped_rel).resolve()
    except OSError:
        return None
    if not cand.is_relative_to(locales_root) or not cand.is_file():
        return None
    formatted_path = str(cand) if "\\" in raw_path else cand.as_posix()
    return {arg_key: formatted_path}


def _resolve_worker_context(
    conv_id: str,
    transcript_path: str,
    cwd: str,
    artifact_dir: str,
    valid_pairs: list[tuple[str, dict[str, Any]]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str, str]:
    """Resolve (isolated_session, worker_guard, worker_name, matched_sched_key)."""
    isolated_session: dict[str, Any] | None = None
    worker_guard: dict[str, Any] | None = None
    worker_name = ""
    matched_sched_key = ""

    if conv_id:
        for skey, entry in valid_pairs:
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
                    cand_wg = wguards[worker_name]
                    cand_cid = str(cand_wg.get("conversation_id") or "").strip()
                    if not cand_cid or cand_cid == conv_id:
                        worker_guard = cand_wg
            if isolated_session is not None or worker_guard is not None:
                matched_sched_key = skey
                break

    if isolated_session is None and worker_guard is None and (transcript_path or conv_id):
        t_worker = _extract_worker_from_transcript(transcript_path, conv_id, cwd)
        if t_worker:
            worker_name = t_worker
            head_text = _read_transcript_head(transcript_path, conv_id, cwd, max_bytes=16384)
            head_slash = head_text.replace("\\", "/")
            head_cmp = _norm_path_for_search(head_text)
            head_low = head_slash.lower()
            conv_low = conv_id.lower()
            transcript_uuids = {
                u.lower() for u in _BRAIN_UUID_RE.findall(head_slash) if u.lower() != conv_low
            }
            art_p = _resolve_candidate_path(artifact_dir, cwd) if artifact_dir else None
            cwd_p = _resolve_candidate_path(cwd, "") if cwd else None

            best_rank: tuple[int, str] | None = None
            best_match: tuple[dict[str, Any] | None, dict[str, Any] | None, str] | None = None

            for skey, entry in valid_pairs:
                cand_wg: dict[str, Any] | None = None
                cand_iso: dict[str, Any] | None = None
                wguards = entry.get("worker_guards")
                if isinstance(wguards, dict) and isinstance(wguards.get(t_worker), dict):
                    wg_item = wguards[t_worker]
                    wg_cid = str(wg_item.get("conversation_id") or "").strip()
                    if not wg_cid or wg_cid == conv_id:
                        cand_wg = wg_item
                sessions = entry.get("isolated_sessions")
                if isinstance(sessions, dict):
                    for sid, sdata in sessions.items():
                        if isinstance(sdata, dict) and str(sdata.get("worker") or "").strip() == t_worker:
                            sid_s = str(sid or "").strip()
                            if sid_s and sid_s != conv_id:
                                continue
                            cand_iso = sdata
                            break
                if cand_wg is None and cand_iso is None:
                    continue

                try:
                    sched_dir = Path(skey).resolve().parent
                except OSError:
                    sched_dir = None
                wg_art_raw = str(cand_wg.get("artifact_dir") or "").strip() if isinstance(cand_wg, dict) else ""
                wg_art_p = _resolve_candidate_path(wg_art_raw, "") if wg_art_raw else None

                entry_uuids: set[str] = set()
                if sched_dir is not None:
                    entry_uuids.update(u.lower() for u in _BRAIN_UUID_RE.findall(sched_dir.as_posix()))
                if wg_art_p is not None:
                    entry_uuids.update(u.lower() for u in _BRAIN_UUID_RE.findall(wg_art_p.as_posix()))
                if wg_art_raw:
                    entry_uuids.update(u.lower() for u in _BRAIN_UUID_RE.findall(wg_art_raw.replace("\\", "/")))

                score = 0
                head_hits_sched = False
                if head_text:
                    if sched_dir is not None and _norm_path_for_search(sched_dir.as_posix()) in head_cmp:
                        head_hits_sched = True
                    elif wg_art_raw and _norm_path_for_search(wg_art_raw) in head_cmp:
                        head_hits_sched = True
                    elif wg_art_p is not None and _norm_path_for_search(wg_art_p.as_posix()) in head_cmp:
                        head_hits_sched = True
                    elif any(f"brain/{eu}" in head_low for eu in entry_uuids):
                        head_hits_sched = True
                if head_hits_sched:
                    score += 8
                if art_p is not None and (
                    _paths_related(art_p, sched_dir) or _paths_related(art_p, wg_art_p)
                ):
                    score += 2
                if cwd_p is not None and (
                    _paths_related(cwd_p, sched_dir)
                    or _is_resolved_within_roots(cwd_p, _collect_entry_repos(entry), "")
                ):
                    score += 1

                if score == 0:
                    if art_p is not None or cwd_p is not None:
                        continue
                    if transcript_uuids and bool(transcript_uuids - entry_uuids):
                        continue

                rank = (score, str(entry.get("updated_at") or ""))
                if best_rank is None or rank > best_rank:
                    best_rank = rank
                    best_match = (cand_iso, cand_wg, skey)

            if best_match is not None:
                isolated_session, worker_guard, matched_sched_key = best_match

    if worker_guard is not None and not worker_name:
        worker_name = str(worker_guard.get("worker_name") or "").strip()
    if isolated_session is not None and not worker_name:
        worker_name = str(isolated_session.get("worker") or "").strip()
    return isolated_session, worker_guard, worker_name, matched_sched_key


def _is_protected_doc_or_guards(candidate: Path) -> bool:
    """Return True if candidate targets runtime-guards.json or a protected project document."""
    if candidate.name.lower() in _PROTECTED_DOC_FILENAMES:
        return True
    try:
        return candidate == _get_guards_path_fast().resolve()
    except OSError:
        return False


def _strip_leading_quotes(tail: str) -> str:
    idx = 0
    while idx < len(tail) and tail[idx] in "\"'`":
        idx += 1
    return tail[idx:]


def _tokenize_pm_track_segment(tail: str) -> list[str] | None:
    """Tokenize a pm_track.py argument segment up to the first unquoted shell separator.

    Preserves Windows backslashes outside quotes and inside single quotes, unescapes \\" inside
    double quotes, and returns None when quotes are unclosed.
    """
    tokens: list[str] = []
    buf: list[str] = []
    in_token = False
    quote: str | None = None
    i = 0
    n = len(tail)
    while i < n:
        ch = tail[i]
        if quote is None:
            if ch in ";|\r\n":
                break
            if ch == "&" and i + 1 < n and tail[i + 1] == "&":
                break
            if ch.isspace():
                if in_token:
                    tokens.append("".join(buf))
                    buf.clear()
                    in_token = False
                i += 1
                continue
            if ch in ("'", '"'):
                quote = ch
                in_token = True
                i += 1
                continue
            buf.append(ch)
            in_token = True
            i += 1
        elif quote == "'":
            if ch == "'":
                quote = None
            else:
                buf.append(ch)
            i += 1
        else:
            if ch == "\\" and i + 1 < n and tail[i + 1] == '"':
                buf.append('"')
                i += 2
            elif ch == '"':
                quote = None
                i += 1
            else:
                buf.append(ch)
                i += 1
    if quote is not None:
        return None
    if in_token:
        tokens.append("".join(buf))
    return tokens


def _extract_pm_track_subcommand(tokens: list[str]) -> str:
    """Return the pm_track.py subcommand name from tokenized arguments, skipping global -f/--file."""
    i = 0
    while i < len(tokens):
        low = tokens[i].lower()
        if low in ("-f", "--file"):
            i += 2
            continue
        if low.startswith("--file=") or (low.startswith("-f") and len(low) > 2):
            i += 1
            continue
        if low.startswith("-"):
            i += 1
            continue
        return low
    return ""


def _extract_option_values(tokens: list[str], opt_names: tuple[str, ...]) -> tuple[list[str], bool]:
    """Extract all values for options in opt_names (supporting --opt val and --opt=val)."""
    values: list[str] = []
    missing = False
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        matched_eq = False
        for opt in opt_names:
            prefix = f"{opt}="
            if low.startswith(prefix):
                values.append(tok[len(prefix) :])
                matched_eq = True
                break
        if matched_eq:
            i += 1
            continue
        if low in opt_names:
            if i + 1 < len(tokens):
                values.append(tokens[i + 1])
                i += 2
            else:
                missing = True
                i += 1
            continue
        i += 1
    return values, missing


def _extract_pm_track_file_args(tokens: list[str]) -> list[str]:
    """Extract schedule file paths passed via -f / --file in pm_track.py tokens."""
    values, _ = _extract_option_values(tokens, ("-f", "--file"))
    for tok in tokens:
        if tok.lower().startswith("-f") and len(tok) > 2 and not tok.lower().startswith("-f="):
            values.append(tok[2:])
    return [v for v in values if v.strip()]


def _load_plan_json_arg(raw_val: str, cwd: str) -> dict[str, Any] | None:
    """Parse an apply-plan --plan-json argument (inline JSON object or file path)."""
    cleaned = raw_val.strip()
    if not cleaned:
        return None
    try:
        if cleaned.startswith("{"):
            parsed = json.loads(cleaned)
        else:
            candidate = _resolve_candidate_path(cleaned, cwd)
            if candidate is None or not candidate.is_file():
                return None
            parsed = json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _collect_escalated_tasks_from_schedule_dict(sched: dict[str, Any]) -> dict[str, str]:
    """Extract {task_id: milestone_id} for non-inactive tasks with awaiting_user_decision=True."""
    tasks = sched.get("tasks")
    if not isinstance(tasks, dict):
        return {}
    out: dict[str, str] = {}
    for tid, task in tasks.items():
        if not isinstance(task, dict):
            continue
        if str(task.get("status") or "") in ("replaced", "cancelled"):
            continue
        if task.get("awaiting_user_decision") is True:
            out[str(tid)] = str(task.get("milestone") or "").strip()
    return out


def _get_escalated_tasks_map(
    matched_entry: dict[str, Any] | None,
    matched_sched_key: str,
    local_schedules: list[dict[str, Any]] | None,
    explicit_file_args: list[str],
    cwd: str,
) -> dict[str, str]:
    """Collect active escalated_tasks {task_id: milestone_id} from guard entry or local schedule."""
    escalated: dict[str, str] = {}
    has_guard_field = False
    if isinstance(matched_entry, dict) and isinstance(matched_entry.get("escalated_tasks"), dict):
        has_guard_field = True
        for tid, mid in matched_entry["escalated_tasks"].items():
            escalated[str(tid)] = str(mid or "").strip()

    if not has_guard_field:
        if matched_sched_key:
            sched_path = _resolve_candidate_path(matched_sched_key, "")
            if sched_path is not None and sched_path.is_file():
                try:
                    loaded = json.loads(sched_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        escalated.update(_collect_escalated_tasks_from_schedule_dict(loaded))
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
        for sched in local_schedules or []:
            if isinstance(sched, dict):
                escalated.update(_collect_escalated_tasks_from_schedule_dict(sched))

    for raw_f in explicit_file_args:
        f_path = _resolve_candidate_path(raw_f, cwd)
        if f_path is not None and f_path.is_file():
            try:
                loaded = json.loads(f_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    escalated.update(_collect_escalated_tasks_from_schedule_dict(loaded))
            except (OSError, json.JSONDecodeError, ValueError):
                pass
    return escalated


def _command_invokes_req_cmd(cmd_str: str) -> str | None:
    """Return a denial reason if cmd_str runs coordinator-only requirement or init commands."""
    if not cmd_str:
        return None
    for match in _PM_TRACK_CMD_RE.finditer(cmd_str):
        tail = cmd_str[match.end() :]
        tokens = _tokenize_pm_track_segment(_strip_leading_quotes(tail))
        if tokens is None:
            sep = _SHELL_SEP_RE.search(tail)
            segment = tail[: sep.start()] if sep else tail
            for raw_tok in _TOKEN_SPLIT_RE.split(segment):
                tok = raw_tok.strip("\"'`").lower()
                if tok in _COORDINATOR_ONLY_REQ_TOKENS or tok.startswith("--clear-user-decision="):
                    return f"Invoking pm_track.py with '{tok}' is reserved for coordinator only."
            continue
        subcmd = _extract_pm_track_subcommand(tokens)
        if subcmd in _COORDINATOR_ONLY_REQ_TOKENS:
            return f"Invoking pm_track.py with '{subcmd}' is reserved for coordinator only."
        for raw_tok in tokens:
            tok = raw_tok.strip("\"'`").lower()
            if (
                (tok in _COORDINATOR_ONLY_REQ_TOKENS and tok != "init")
                or tok.startswith("--clear-user-decision=")
            ):
                return f"Invoking pm_track.py with '{tok}' is reserved for coordinator only."
    return None


def _command_checks_lead_boundaries(
    cmd_str: str,
    cwd: str,
    matched_entry: dict[str, Any] | None,
    matched_sched_key: str,
    local_schedules: list[dict[str, Any]] | None,
) -> str | None:
    """Enforce apply-plan coordinator section lock and escalated task/milestone retirement lock."""
    if not cmd_str:
        return None
    for match in _PM_TRACK_CMD_RE.finditer(cmd_str):
        tail = cmd_str[match.end() :]
        tokens = _tokenize_pm_track_segment(_strip_leading_quotes(tail))
        if tokens is None:
            sep = _SHELL_SEP_RE.search(tail)
            seg_low = (tail[: sep.start()] if sep else tail).lower()
            if "apply-plan" in seg_low:
                return "Applying plan via apply-plan failed closed: unable to parse --plan-json arguments."
            if "cancel-task" in seg_low or "drop-milestone" in seg_low:
                if _get_escalated_tasks_map(matched_entry, matched_sched_key, local_schedules, [], cwd):
                    return _ESCALATED_RETIRE_DENY_MSG
            continue

        subcmd = _extract_pm_track_subcommand(tokens)
        if subcmd == "apply-plan":
            plan_vals, missing_val = _extract_option_values(tokens, ("--plan-json",))
            if missing_val or not plan_vals:
                return "Applying plan via apply-plan failed closed: missing or unreadable --plan-json."
            for pv in plan_vals:
                parsed_plan = _load_plan_json_arg(pv, cwd)
                if parsed_plan is None:
                    return "Applying plan via apply-plan failed closed: --plan-json must be a readable JSON object."
                if any(sec in parsed_plan for sec in _APPLY_PLAN_COORDINATOR_SECTIONS):
                    return (
                        "Applying plan sections 'lock_request', 'requirements', or 'init' "
                        "via apply-plan is reserved for coordinator only."
                    )
        elif subcmd in ("cancel-task", "drop-milestone"):
            file_args = _extract_pm_track_file_args(tokens)
            escalated = _get_escalated_tasks_map(
                matched_entry, matched_sched_key, local_schedules, file_args, cwd
            )
            if not escalated:
                continue
            id_vals, missing_id = _extract_option_values(tokens, ("--id",))
            clean_ids = [v.strip() for v in id_vals if v.strip()]
            if missing_id or not clean_ids:
                return _ESCALATED_RETIRE_DENY_MSG
            if subcmd == "cancel-task":
                if any(tid in escalated for tid in clean_ids):
                    return _ESCALATED_RETIRE_DENY_MSG
            else:
                esc_milestones = {ms for ms in escalated.values() if ms}
                if any(mid in esc_milestones for mid in clean_ids):
                    return _ESCALATED_RETIRE_DENY_MSG
    return None


def _is_guards_state_path(candidate: Path) -> bool:
    """Return True if candidate targets runtime-guards.json, python-path.txt, anchors/, hook-errors.log, or guards dir."""
    if candidate.name.lower() in (
        "runtime-guards.json", "runtime-guards.json.lock", "hook-errors.log", "python-path.txt"
    ):
        return True
    try:
        guards_path = _get_guards_path_fast().resolve()
        guards_dir = guards_path.parent
        anchors_dir = guards_dir / "anchors"
        return (
            candidate == guards_path
            or candidate == guards_dir
            or candidate == guards_dir / "hook-errors.log"
            or candidate == guards_dir / "python-path.txt"
            or candidate == anchors_dir
            or candidate.is_relative_to(anchors_dir)
        )
    except OSError:
        return False


def _command_targets_guards_dir(cmd_str: str) -> str | None:
    """Return a denial reason if cmd_str references guards state files or anchors."""
    if not cmd_str:
        return None
    cmd_norm = cmd_str.replace("\\", "/").lower()
    if (
        "runtime-guards.json" in cmd_norm
        or "hook-errors.log" in cmd_norm
        or "python-path.txt" in cmd_norm
    ):
        return "Commands referencing runtime-guards.json, hook-errors.log, or python-path.txt are blocked for active workers."
    if "swarm-teamwork/anchors" in cmd_norm:
        return "Commands referencing the anchors state directory are blocked for active workers."
    try:
        anchors_posix = (_get_guards_path_fast().resolve().parent / "anchors").as_posix().lower()
    except OSError:
        anchors_posix = ""
    if anchors_posix and anchors_posix in cmd_norm:
        return "Commands referencing the anchors state directory are blocked for active workers."
    return None


def _is_monitor_worker(role: str, worker_name: str) -> bool:
    return role == "monitor" or worker_name == "monitor" or worker_name.startswith("monitor-")


def _check_all_registered_worker(
    tool_name: str,
    tool_input: dict[str, Any],
    cwd: str,
    worker_guard: dict[str, Any],
    payload_art_dir: str,
    worker_name: str,
    is_isolated: bool,
    matched_entry: dict[str, Any] | None = None,
    matched_sched_key: str = "",
    local_schedules: list[dict[str, Any]] | None = None,
) -> tuple[str, str | None] | None:
    """Enforce universal guard boundaries for all registered workers and non-leaf workers."""
    art_dir = str(worker_guard.get("artifact_dir") or "").strip() or payload_art_dir
    role = str(worker_guard.get("role") or "").strip().lower()
    is_monitor = _is_monitor_worker(role, worker_name)
    is_non_leaf = (not is_isolated) and (not is_monitor) and (role not in _LEAF_AND_SPECIAL_ROLES)

    if tool_name in _CHALLENGER_READ_TOOLS or tool_name in _WRITE_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is not None:
            if _is_guards_state_path(candidate):
                return "deny", "Access to runtime guard and anchor state files is blocked for active workers."
            denied_roots: list[Any] = [str(Path(art_dir) / "archive")] if art_dir else []
            if isinstance(worker_guard.get("denied_read_paths"), list):
                denied_roots.extend(worker_guard["denied_read_paths"])
            if denied_roots and _is_resolved_within_roots(candidate, denied_roots, cwd):
                return "deny", f"Access to denied or archive path '{target_path}' is blocked for active worker '{worker_name}'."
        if tool_name in _WRITE_PATH_TOOLS:
            raw_name = Path(target_path.replace("\\", "/")).name.lower() if target_path else ""
            cand_name = candidate.name.lower() if candidate is not None else ""
            if cand_name == "request.md" or raw_name == "request.md":
                return "deny", "Only coordinator may update REQUEST.md after direct user confirmation."
            if is_non_leaf and (
                cand_name in _NON_LEAF_DIRECT_WRITE_BLOCKED or raw_name in _NON_LEAF_DIRECT_WRITE_BLOCKED
            ):
                blocked_name = candidate.name if candidate is not None else raw_name
                return (
                    "deny",
                    f"Direct writes to '{blocked_name}' are blocked for non-leaf worker '{worker_name}'; use pm_track.py instead.",
                )

    if is_non_leaf and tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        if action == "title":
            return "deny", "Swarm action 'title' is reserved for coordinator only."

    if tool_name == "run_command":
        cmd_str = _extract_command_line(tool_input)
        guard_reason = _command_targets_guards_dir(cmd_str)
        if guard_reason is not None:
            return "deny", guard_reason
        req_reason = _command_invokes_req_cmd(cmd_str)
        if req_reason is not None:
            return "deny", req_reason
        lead_reason = _command_checks_lead_boundaries(
            cmd_str, cwd, matched_entry, matched_sched_key, local_schedules
        )
        if lead_reason is not None:
            return "deny", lead_reason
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
            if tok in _MUTATING_PM_TRACK_TOKENS or tok.startswith(("--save-baseline=", "--write-python-path=")):
                return f"Invoking pm_track.py with '{tok}' is blocked for leaf workers."
    return None


def _check_repo_artifact_leak(
    candidate: Path, worker_guard: dict[str, Any], cwd: str, worker_name: str
) -> tuple[str, str | None] | None:
    """Block writes into <repo_dir>/{briefs,reviews,patches,isolated}/ unless explicitly in allowed_write_scopes."""
    repo_dir = str(worker_guard.get("repo_dir") or "").strip()
    if not repo_dir:
        return None
    repo_root = _resolve_candidate_path(repo_dir, cwd)
    if repo_root is None or not (candidate == repo_root or candidate.is_relative_to(repo_root)):
        return None
    rel_path = candidate.relative_to(repo_root).as_posix()
    top_dir = rel_path.split("/", 1)[0].lower() if rel_path else ""
    if top_dir not in _REPO_ARTIFACT_LEAK_DIRS:
        return None
    raw_scopes = worker_guard.get("allowed_write_scopes")
    scopes = raw_scopes if isinstance(raw_scopes, list) else []
    if scopes:
        storage = _load_pm_track_storage()
        if any(
            storage.path_matches_scope(rel_path, str(scope))
            for scope in scopes
            if isinstance(scope, str) and scope.strip()
        ):
            return None
    return (
        "deny",
        f"Write access to repository path '{rel_path}' is blocked for '{worker_name}' to prevent repo artifact leaks; write swarm artifacts under artifact_dir.",
    )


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
    """Return a denial reason if a challenger command references blocked plan, handoff, schedule, or archive files."""
    if not cmd_str:
        return None
    if _CHALLENGER_CMD_DOC_RE.search(cmd_str):
        return "Commands referencing PLAN.md, DECISIONS.md, PROGRESS.md, HANDOFF.md, or schedule.json are blocked for challenger workers."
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


def _matches_scoped_artifact_token(sub_name: str, allowed_tokens: set[str]) -> bool:
    sub_low = sub_name.lower()
    for tok in allowed_tokens:
        t_low = tok.lower()
        if sub_low == t_low or sub_low.startswith((f"{t_low}-", f"{t_low}_", f"{t_low}.")):
            return True
    return False


def _check_critic(
    tool_name: str,
    tool_input: dict[str, Any],
    cwd: str,
    payload_art_dir: str,
    worker_guard: dict[str, Any],
    worker_name: str,
) -> tuple[str, str | None] | None:
    """Enforce strict read/write/tool allowlists for critic workers."""
    art_dir = str(worker_guard.get("artifact_dir") or "").strip() or payload_art_dir
    if tool_name in _CRITIC_DENIED_TOOLS:
        return "deny", f"Tool '{tool_name}' is blocked for critic worker '{worker_name}'."
    if tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        if action in _LEAF_BLOCKED_SWARM_ACTIONS:
            return "deny", f"Swarm action '{action}' is blocked for critic worker '{worker_name}'."

    skill_root = Path(__file__).resolve().parent.parent.resolve()
    if tool_name in _READ_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        allowed_reads: list[Any] = [
            str(skill_root / "references"),
            str(skill_root / "locales"),
        ]
        if art_dir:
            base = Path(art_dir)
            allowed_reads.extend([
                str(base / "CODEBASE_MAP.md"),
                str(base / "REQUEST.md"),
                str(base / "briefs" / "critic.md"),
            ])
            if worker_name:
                allowed_reads.append(str(base / "briefs" / f"{worker_name}.md"))
                san = _sanitize_token(worker_name)
                if san and san != worker_name:
                    allowed_reads.append(str(base / "briefs" / f"{san}.md"))
        if isinstance(worker_guard.get("allowed_read_paths"), list):
            allowed_reads.extend(worker_guard["allowed_read_paths"])
        if not _is_path_within_allowed(target_path, allowed_reads, cwd):
            return (
                "deny",
                f"Read access to '{target_path or '<empty>'}' is outside the allowed paths for critic '{worker_name}'.",
            )
        return None

    if tool_name in _WRITE_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is None:
            return "deny", f"Write access with an empty or invalid path is blocked for critic '{worker_name}'."
        if _is_protected_doc_or_guards(candidate):
            return "deny", f"Write access to protected file '{candidate.name}' is blocked for critic '{worker_name}'."
        leak_res = _check_repo_artifact_leak(candidate, worker_guard, cwd, worker_name)
        if leak_res is not None:
            return leak_res
        allowed_writes: list[Any] = []
        if art_dir:
            base = Path(art_dir)
            allowed_writes.append(str(base / "reviews"))
            if worker_name:
                allowed_writes.append(str(base / "tmp" / worker_name))
                san = _sanitize_token(worker_name)
                if san and san != worker_name:
                    allowed_writes.append(str(base / "tmp" / san))
        if not _is_resolved_within_roots(candidate, allowed_writes, cwd):
            return (
                "deny",
                f"Write access to '{target_path}' is outside allowed review and tmp directories for critic '{worker_name}'.",
            )
    return None


def _check_explorer(
    tool_name: str,
    tool_input: dict[str, Any],
    cwd: str,
    payload_art_dir: str,
    worker_guard: dict[str, Any],
    worker_name: str,
) -> tuple[str, str | None] | None:
    """Enforce read-only repository and tmp-only write boundaries for explorer workers."""
    if tool_name in _LEAF_DENIED_TOOLS:
        return "deny", f"Tool '{tool_name}' is blocked for explorer worker '{worker_name}'."
    if tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        if action in _LEAF_BLOCKED_SWARM_ACTIONS:
            return "deny", f"Swarm action '{action}' is blocked for explorer worker '{worker_name}'."
    if tool_name == "run_command":
        cmd_reason = _command_mutates_schedule(_extract_command_line(tool_input))
        if cmd_reason is not None:
            return "deny", cmd_reason
    if tool_name in _WRITE_PATH_TOOLS:
        art_dir = str(worker_guard.get("artifact_dir") or "").strip() or payload_art_dir
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is None:
            return "deny", f"Write access with an empty or invalid path is blocked for explorer '{worker_name}'."
        if _is_protected_doc_or_guards(candidate):
            return "deny", f"Write access to protected file '{candidate.name}' is blocked for explorer '{worker_name}'."
        leak_res = _check_repo_artifact_leak(candidate, worker_guard, cwd, worker_name)
        if leak_res is not None:
            return leak_res
        allowed_writes: list[Any] = []
        if art_dir:
            base = Path(art_dir)
            allowed_writes.append(str(base / "tmp" / "env-summary.md"))
            if worker_name:
                allowed_writes.append(str(base / "tmp" / worker_name))
                san = _sanitize_token(worker_name)
                if san and san != worker_name:
                    allowed_writes.append(str(base / "tmp" / san))
        if not _is_resolved_within_roots(candidate, allowed_writes, cwd):
            return (
                "deny",
                f"Write access to '{target_path}' is blocked for explorer '{worker_name}'; only tmp/env-summary.md and tmp/{worker_name}/ are writable.",
            )
    return None


def _check_monitor(
    tool_name: str,
    tool_input: dict[str, Any],
    cwd: str,
    payload_art_dir: str,
    worker_guard: dict[str, Any],
    worker_name: str,
) -> tuple[str, str | None] | None:
    """Enforce read-only stall monitoring boundaries for monitor workers."""
    if tool_name in _WRITE_PATH_TOOLS or tool_name == "run_command" or tool_name in _LEAF_DENIED_TOOLS:
        return "deny", f"Tool '{tool_name}' is blocked for monitor worker '{worker_name}'."
    if tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        if action in _LEAF_BLOCKED_SWARM_ACTIONS:
            return "deny", f"Swarm action '{action}' is blocked for monitor worker '{worker_name}'."
    if tool_name in _CHALLENGER_READ_TOOLS:
        art_dir = str(worker_guard.get("artifact_dir") or "").strip() or payload_art_dir
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is not None and art_dir:
            if _is_resolved_within_roots(candidate, [str(Path(art_dir) / "archive")], cwd):
                return "deny", f"Read access to archive path '{target_path}' is blocked for monitor '{worker_name}'."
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
    if role == "critic":
        return _check_critic(tool_name, tool_input, cwd, payload_art_dir, worker_guard, worker_name)

    is_challenger = role == "challenger"
    is_scoped_verifier = role in _SCOPED_VERIFIER_ROLES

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
            if is_scoped_verifier and art_dir:
                base = Path(art_dir)
                denied_roots.extend([
                    str(base / "PLAN.md"),
                    str(base / "DECISIONS.md"),
                    str(base / "PROGRESS.md"),
                    str(base / "HANDOFF.md"),
                    str(base / "schedule.json"),
                ])
            if isinstance(worker_guard.get("denied_read_paths"), list):
                denied_roots.extend(worker_guard["denied_read_paths"])
            if _is_resolved_within_roots(candidate, denied_roots, cwd):
                return "deny", f"Read access to '{target_path}' is blocked for leaf verifier '{worker_name}'."

            if is_scoped_verifier and art_dir:
                raw_tasks = worker_guard.get("assigned_tasks")
                assigned_tasks = (
                    [t.strip() for t in raw_tasks if isinstance(t, str) and t.strip()]
                    if isinstance(raw_tasks, list)
                    else []
                )
                art_base = _resolve_candidate_path(art_dir, cwd)
                if assigned_tasks and art_base is not None and candidate != art_base and candidate.is_relative_to(art_base):
                    rel_parts = candidate.relative_to(art_base).parts
                    top_dir = rel_parts[0].lower() if rel_parts else ""
                    if top_dir in _VERIFIER_SCOPED_SUBDIRS:
                        allowed_tokens: set[str] = set()
                        for tid in assigned_tasks:
                            allowed_tokens.add(tid)
                            san_tid = _sanitize_token(tid)
                            if san_tid:
                                allowed_tokens.add(san_tid)
                        if worker_name:
                            allowed_tokens.add(worker_name)
                            san_w = _sanitize_token(worker_name)
                            if san_w:
                                allowed_tokens.add(san_w)
                        if len(rel_parts) < 2 or not _matches_scoped_artifact_token(rel_parts[1], allowed_tokens):
                            return (
                                "deny",
                                f"Read access to '{target_path}' is outside assigned tasks {assigned_tasks} for {role} '{worker_name}'.",
                            )
        return None

    if tool_name in _WRITE_PATH_TOOLS:
        target_path = _extract_tool_path(tool_input)
        candidate = _resolve_candidate_path(target_path, cwd)
        if candidate is None:
            return "deny", f"Write access with an empty or invalid path is blocked for leaf verifier '{worker_name}'."
        if _is_protected_doc_or_guards(candidate):
            return "deny", f"Write access to protected file '{candidate.name}' is blocked for leaf verifier '{worker_name}'."
        leak_res = _check_repo_artifact_leak(candidate, worker_guard, cwd, worker_name)
        if leak_res is not None:
            return leak_res
        allowed_dirs: list[Any] = []
        if art_dir:
            base = Path(art_dir)
            allowed_dirs.extend([str(base / "reviews"), str(base / "logs")])
            if worker_name:
                allowed_dirs.append(str(base / "tmp" / worker_name))
                san = _sanitize_token(worker_name)
                if san and san != worker_name:
                    allowed_dirs.append(str(base / "tmp" / san))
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
        san_worker = _sanitize_token(worker_name)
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
        san_tid = _sanitize_token(raw_tid)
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
        leak_res = _check_repo_artifact_leak(candidate, worker_guard, cwd, worker_name)
        if leak_res is not None:
            return leak_res
        if art_dir:
            base = Path(art_dir)
            art_write_dirs: list[Any] = [str(base / "patches"), str(base / "logs")]
            if worker_name:
                art_write_dirs.append(str(base / "tmp" / worker_name))
                san = _sanitize_token(worker_name)
                if san and san != worker_name:
                    art_write_dirs.append(str(base / "tmp" / san))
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


def _check_worker_post_message(
    tool_input: dict[str, Any],
    effective_role: str,
    is_monitor: bool,
    worker_guard: dict[str, Any] | None,
    worker_name: str,
    matched_entry: dict[str, Any] | None,
) -> tuple[str, str | None] | None:
    """Enforce leaf receipt budget, @all restriction, review routing, and author [blocked] routing."""
    text = str(tool_input.get("text") or tool_input.get("message") or "")
    if effective_role in _LEAF_POST_ROLES or is_monitor:
        if _AT_ALL_RE.search(text):
            return (
                "deny",
                f"Posting '@all' is blocked for '{worker_name}' (role '{effective_role or 'monitor'}'); mention only your parent or the single stalled member.",
            )

    if effective_role in _LEAF_POST_ROLES:
        non_empty_lines = sum(1 for ln in text.splitlines() if ln.strip())
        if "```" in text or "~~~" in text or non_empty_lines > 8 or len(text) > 1200:
            return (
                "deny",
                f"Board post from leaf worker '{worker_name}' exceeds receipt budget (<=8 non-empty lines, <=1200 chars, no fenced code blocks). Write details to artifact files and post a compact receipt.",
            )

    parent = str(worker_guard.get("parent") or "").strip() if isinstance(worker_guard, dict) else ""
    mentions = {m.group(1).lower() for m in _BOARD_MENTION_RE.finditer(text)}

    if effective_role in _REVIEW_ROUTING_ROLES and matched_entry is not None:
        author_workers: set[str] = set()
        wguards = matched_entry.get("worker_guards")
        if isinstance(wguards, dict):
            for wname, wg in wguards.items():
                if isinstance(wg, dict) and str(wg.get("role") or "").strip().lower() in _LEAF_AUTHOR_ROLES:
                    author_workers.add(str(wname).strip().lower())
        task_owners = matched_entry.get("task_owners")
        if isinstance(task_owners, dict):
            for owner in task_owners.values():
                if isinstance(owner, str) and owner.strip():
                    author_workers.add(owner.strip().lower())
        if parent:
            author_workers.discard(parent.lower())
        if worker_name:
            author_workers.discard(worker_name.lower())
        forbidden_mentions = sorted(mentions & author_workers)
        if forbidden_mentions:
            route_target = f"@{parent}" if parent else "your parent lead or @coordinator"
            targets_str = ", ".join(f"@{m}" for m in forbidden_mentions)
            return (
                "deny",
                f"Review worker '{worker_name}' must not mention author worker(s) {targets_str} directly; route findings to {route_target}.",
            )

    if effective_role in _LEAF_AUTHOR_ROLES and "[blocked]" in text.lower() and parent:
        if parent.lower() not in mentions:
            return (
                "deny",
                f"Author '[blocked]' post from '{worker_name}' must mention parent '@{parent}'.",
            )
    return None


def _is_monitor_target(
    base_name: str, expected_names: list[str], scoped_entries: list[dict[str, Any]]
) -> bool:
    if base_name == "monitor" or base_name.startswith("monitor-"):
        return True
    if any(w == "monitor" or w.startswith("monitor-") for w in expected_names):
        return True
    for entry in scoped_entries:
        for container_key in ("worker_guards", "workers"):
            container = entry.get(container_key)
            if not isinstance(container, dict):
                continue
            for w in expected_names:
                rec = container.get(w)
                if isinstance(rec, dict) and str(rec.get("role") or "").strip().lower() == "monitor":
                    return True
    return False


def _entry_in_progress_owners(entry: dict[str, Any]) -> set[str]:
    owners: set[str] = set()
    raw_ipo = entry.get("in_progress_owners")
    if isinstance(raw_ipo, list):
        for owner in raw_ipo:
            if isinstance(owner, str) and owner.strip():
                owners.add(owner.strip())
    elif isinstance(entry.get("tasks"), dict):
        for task in entry["tasks"].values():
            if isinstance(task, dict) and task.get("status") == "in_progress":
                owner = str(task.get("owner_worker") or "").strip()
                if owner:
                    owners.add(owner)
    return owners


def _entry_worker_model(entry: dict[str, Any], worker_name: str) -> str:
    for container_key in ("worker_guards", "workers"):
        container = entry.get(container_key)
        if isinstance(container, dict) and isinstance(container.get(worker_name), dict):
            model = str(container[worker_name].get("model") or "").strip()
            if model:
                return model
    return ""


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


def _check_turn0_activation_guard(
    tool_name: str,
    tool_input: dict[str, Any],
    payload: dict[str, Any],
    cwd: str,
    artifact_dir: str,
    conv_id: str,
    transcript_path: str,
) -> tuple[str, str | None] | None:
    """Block swarm add and repo writes when /swarm-teamwork is activated without a v4 schedule."""
    if tool_name not in ("swarm", *_WRITE_PATH_TOOLS):
        return None
    if not _is_swarm_teamwork_session_activated(payload, cwd, conv_id, transcript_path):
        return None
    if tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        if action == "add":
            return (
                "deny",
                "Session activated /swarm-teamwork, but no schema_version 4 schedule.json exists yet. "
                "Complete Block A Step 0-1 (check-schema, verify-hooks, env-probe, pm_track.py init, and add-worker) "
                "before calling swarm add.",
            )
    elif tool_name in _WRITE_PATH_TOOLS and _is_write_outside_art_and_guards(tool_input, cwd, artifact_dir):
        return (
            "deny",
            "Session activated /swarm-teamwork; repository writes are blocked before Block A init and Checkpoint 1 lock-request.",
        )
    return None


def evaluate_hook(payload: dict[str, Any]) -> tuple[str, str | None]:
    """Evaluate a PreToolUse event and return (decision, optional_reason)."""
    cwd = str(payload.get("cwd") or "").strip()
    artifact_dir = str(
        payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path") or ""
    ).strip()
    tool_name, tool_input = _extract_tool_and_input(payload)
    conv_id = str(payload.get("conversationId") or payload.get("conversation_id") or "").strip()
    transcript_path = str(payload.get("transcriptPath") or payload.get("transcript_path") or "").strip()

    valid_pairs = _load_valid_guard_entries(cwd, artifact_dir)
    guard_entries = [entry for _, entry in valid_pairs]
    has_local_sched = _has_local_schedule_file(cwd, artifact_dir)

    # Incompatible local schedule.json guard (schema_version != 4 or invalid JSON)
    if has_local_sched and tool_name in ("swarm", *_WRITE_PATH_TOOLS):
        has_matching_guard = any(
            _entry_matches_context(skey, entry, cwd, artifact_dir, conv_id, "")
            for skey, entry in valid_pairs
        )
        session_activated = (
            True
            if has_matching_guard
            else _is_swarm_teamwork_session_activated(payload, cwd, conv_id, transcript_path)
        )
        incompat = _find_incompatible_local_schedule(
            cwd,
            artifact_dir,
            session_activated=session_activated,
            has_matching_guard=has_matching_guard,
        )
        if incompat is not None:
            incompat_path, bad_ver = incompat
            if tool_name == "swarm" and str(tool_input.get("action") or "").strip().lower() == "add":
                return (
                    "deny",
                    f"Incompatible local schedule.json at '{incompat_path}' (found schema_version={bad_ver!r}, expected 4). "
                    f"Run 'pm_track.py check-schema -f {incompat_path}' and rewrite it to schema_version 4 before calling swarm add.",
                )
            if tool_name in _WRITE_PATH_TOOLS and _is_write_outside_art_and_guards(tool_input, cwd, artifact_dir):
                return (
                    "deny",
                    f"Incompatible local schedule.json at '{incompat_path}' (found schema_version={bad_ver!r}, expected 4). "
                    f"Run 'pm_track.py check-schema -f {incompat_path}' and rewrite it to schema_version 4 before writing outside artifact_dir.",
                )

    if not guard_entries and not has_local_sched:
        turn0_res = _check_turn0_activation_guard(
            tool_name, tool_input, payload, cwd, artifact_dir, conv_id, transcript_path
        )
        return turn0_res if turn0_res is not None else ("allow", None)

    isolated_session, worker_guard, worker_name, matched_sched_key = _resolve_worker_context(
        conv_id, transcript_path, cwd, artifact_dir, valid_pairs
    )
    scoped_guard_entries = [
        entry
        for skey, entry in valid_pairs
        if _entry_matches_context(skey, entry, cwd, artifact_dir, conv_id, matched_sched_key, worker_name)
    ]
    local_schedules = _load_local_schedules(cwd, artifact_dir) if has_local_sched else []
    scoped_entries = [*scoped_guard_entries, *local_schedules]

    role = str(worker_guard.get("role") or "").strip().lower() if isinstance(worker_guard, dict) else ""
    is_isolated = (
        isolated_session is not None
        or (isinstance(worker_guard, dict) and bool(worker_guard.get("isolated_review")))
        or role == "isolated-reviewer"
    )
    is_registered_worker = isinstance(worker_guard, dict)
    is_monitor = is_registered_worker and (not is_isolated) and _is_monitor_worker(role, worker_name)
    is_explorer = is_registered_worker and (not is_isolated) and (role == "explorer")
    is_leaf_author = is_registered_worker and (not is_isolated) and (role in _LEAF_AUTHOR_ROLES)
    is_leaf_verifier = is_registered_worker and (not is_isolated) and (role in _LEAF_VERIFIER_ROLES)
    is_unregistered_worker = (
        bool(scoped_guard_entries)
        and not is_isolated
        and not is_registered_worker
        and bool(worker_name)
    )

    # Turn-0 pre-init and Checkpoint 1 pre-lock-request guards for non-worker (coordinator) calls
    if not is_registered_worker and not is_isolated and not is_unregistered_worker:
        if not scoped_entries:
            turn0_res = _check_turn0_activation_guard(
                tool_name, tool_input, payload, cwd, artifact_dir, conv_id, transcript_path
            )
            if turn0_res is not None:
                return turn0_res
        elif (
            tool_name in _WRITE_PATH_TOOLS
            and _is_write_outside_art_and_guards(tool_input, cwd, artifact_dir)
            and any(_is_schedule_request_unlocked(entry) for entry in scoped_entries)
        ):
            return (
                "deny",
                "Repository writes are blocked before Checkpoint 1 is locked via 'pm_track.py lock-request'.",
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

    matched_entry = next((e for skey, e in valid_pairs if skey == matched_sched_key), None)

    # Rule 1a: All active registered workers (including Tier 1/2 leads) universal and non-leaf rules
    if is_registered_worker and isinstance(worker_guard, dict):
        req_res = _check_all_registered_worker(
            tool_name,
            tool_input,
            cwd,
            worker_guard,
            artifact_dir,
            worker_name,
            is_isolated,
            matched_entry=matched_entry,
            matched_sched_key=matched_sched_key,
            local_schedules=local_schedules,
        )
        if req_res is not None:
            return req_res

    # Rule 1b: Active leaf, explorer, and monitor role rules
    if is_monitor and isinstance(worker_guard, dict):
        mon_res = _check_monitor(tool_name, tool_input, cwd, artifact_dir, worker_guard, worker_name)
        if mon_res is not None:
            return mon_res
    elif is_explorer and isinstance(worker_guard, dict):
        exp_res = _check_explorer(tool_name, tool_input, cwd, artifact_dir, worker_guard, worker_name)
        if exp_res is not None:
            return exp_res
    elif (is_leaf_author or is_leaf_verifier) and isinstance(worker_guard, dict):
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

    # Rule 1d: Worker post_message bloat, @all, review routing, and author [blocked] guards
    if tool_name == "post_message" and (is_registered_worker or is_isolated):
        effective_role = "isolated-reviewer" if is_isolated else role
        post_res = _check_worker_post_message(
            tool_input, effective_role, is_monitor, worker_guard, worker_name, matched_entry
        )
        if post_res is not None:
            return post_res

    if tool_name not in ("swarm", "post_message"):
        return "allow", None

    storage = _load_pm_track_storage()
    all_sources = [*guard_entries, *local_schedules]
    now_iso = storage.utc_now()

    # Rule 2: Vendor cooldown enforcement on swarm add / model, pre-registration, brief bloat, and quota-kill guard
    if tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        catalog_models: dict[str, Any] | None = None
        if action in ("add", "model"):
            model_id = str(tool_input.get("model") or "").strip()
            if model_id:
                catalog_path = _get_guards_path_fast().parent / "model-catalog.json"
                catalog_models = storage.load_local_catalog_models(catalog_path)
                vendor = storage.infer_model_vendor(model_id, catalog_models)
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
        # Rule 2b: Block fork, enforce pre-registration, and guard inline brief bloat on swarm add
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
            if not _is_monitor_target(base_name, expected_names, scoped_entries):
                brief = str(tool_input.get("brief") or "")
                non_empty_brief_lines = sum(1 for ln in brief.splitlines() if ln.strip())
                if "```" in brief or "~~~" in brief or non_empty_brief_lines > 10 or len(brief) > 1200:
                    return (
                        "deny",
                        "Inline swarm add brief exceeds board budget (<=10 non-empty lines, <=1200 chars, no fenced code blocks). "
                        "Write the full brief to briefs/<worker>.md via pm_track.py write-brief and pass a compact pointer.",
                    )

        # Rule 2c: Block killing an in-progress worker whose model vendor is in active quota cooldown
        if action == "kill" and scoped_entries:
            target_name = str(tool_input.get("name") or "").strip()
            if target_name:
                for entry in scoped_entries:
                    if target_name not in _entry_in_progress_owners(entry):
                        continue
                    w_model = _entry_worker_model(entry, target_name)
                    if not w_model:
                        continue
                    if catalog_models is None:
                        catalog_path = _get_guards_path_fast().parent / "model-catalog.json"
                        catalog_models = storage.load_local_catalog_models(catalog_path)
                    vendor = storage.infer_model_vendor(w_model, catalog_models)
                    if not vendor:
                        continue
                    cds = entry.get("vendor_cooldowns")
                    if isinstance(cds, dict) and vendor in cds and storage.is_cooldown_active(cds[vendor], now_iso):
                        return (
                            "deny",
                            f"Cannot kill in-progress worker '{target_name}' while its model '{w_model}' (vendor '{vendor}') is in active quota cooldown. "
                            "Switch its model via swarm{action:'model'} and 'pm_track.py switch-model', or reassign/cancel its in-progress task via pm_track.py first.",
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
            return _emit("deny", "Malformed PreToolUse hook JSON payload; failing closed.")
        if not isinstance(payload, dict):
            return _emit("deny", "Invalid PreToolUse hook payload type; failing closed.")
        decision, reason = evaluate_hook(payload)
        overwrite = _resolve_localized_skill_overwrite(payload) if decision == "allow" else None
        return _emit(decision, reason, overwrite)
    except Exception as exc:
        _log_hook_error(exc)
        return _emit("deny", f"Internal swarm_guard error ({type(exc).__name__}); failing closed.")


if __name__ == "__main__":
    sys.exit(main())
