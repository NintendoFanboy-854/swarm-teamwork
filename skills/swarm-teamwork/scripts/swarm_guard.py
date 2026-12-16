#!/usr/bin/env python3
"""PreToolUse hook fast-path entrypoint and localized skill read router.

Uses Python 3.10+ standard library only and fails closed on malformed non-empty input
or unexpected internal errors. Active-session policy rules live in
pm_track_lib/guard_policy.py and are imported lazily only when active guard state,
a local schedule.json, or Turn-0 /swarm-teamwork activation is detected.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat
import sys
from typing import Any

sys.dont_write_bytecode = True

_WRITE_PATH_TOOLS = {
    "write_file", "edit_file", "write_to_file",
    "replace_file_content", "multi_replace_file_content",
}
_TRANSCRIPT_WORKER_RE = re.compile(
    r"(?:^|\bcontent=)You have just started\.\s+(?:Your assignment \(|Assignment )"
    r"recorded on the board as #\d+ for @([a-z0-9][a-z0-9_-]{0,23})\)?:",
    re.MULTILINE,
)
_FENCED_BLOCK_RE = re.compile(r"(?P<fence>`{3,}|~{3,}).*?(?P=fence)", re.DOTALL)
_SKILL_ACTIVATION_RE = re.compile(
    r'<SKILL>\s*The user requested you read and use the "swarm-teamwork" skill\.',
    re.IGNORECASE,
)
_LEADING_SLASH_ACTIVATION_RE = re.compile(r"^\s*/swarm-teamwork(?:\s|$)", re.IGNORECASE)
_LOCALE_STRIP_RE = re.compile(
    r"```.*?```|`[^`\r\n]+`|<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>|https?://\S+|[A-Za-z]:[\\/][^\s\"'<>`]+"
    r"|(?<![A-Za-z0-9_])/(?:[\w.-]+/)+[\w.-]*|</?USER_REQUEST>|/swarm-teamwork|\[skip-interview\]",
    re.DOTALL | re.IGNORECASE,
)
_USER_REQ_BLOCK_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL | re.IGNORECASE)
_SAFE_CONV_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_REPARSE_LINK_TAGS = frozenset(
    tag
    for tag in (
        getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0),
        getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0),
    )
    if tag
)


def _is_link_or_junction(p: Path) -> bool:
    """Return True if p is a symlink or Windows directory junction/reparse link."""
    try:
        if p.is_symlink():
            return True
        if _REPARSE_LINK_TAGS:
            tag = getattr(os.lstat(p), "st_reparse_tag", 0)
            if tag in _REPARSE_LINK_TAGS:
                return True
    except OSError:
        return False
    return False


def _is_safe_path_under(base: Path, target: Path) -> bool:
    """Return True if target stays under base with no symlinks or junctions along the path."""
    try:
        rel = target.relative_to(base)
    except ValueError:
        return False
    cur = base
    try:
        if _is_link_or_junction(cur):
            return False
        for part in rel.parts:
            cur = cur / part
            if _is_link_or_junction(cur):
                return False
        return target.resolve().is_relative_to(base.resolve())
    except OSError:
        return False


def _brain_logs_dir(conv_id: str) -> Path | None:
    cleaned = str(conv_id or "").strip()
    if not _SAFE_CONV_ID_RE.fullmatch(cleaned) or ".." in cleaned:
        return None
    return Path.home() / ".gemini" / "antigravity" / "brain" / cleaned / ".system_generated" / "logs"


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


def _read_valid_guard_schedules() -> list[tuple[str, dict[str, Any]]]:
    """Read schema_version 4 runtime-guards.json entries whose schedule file exists."""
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
    entries: list[tuple[str, dict[str, Any]]] = []
    for sched_key, entry in schedules.items():
        if not isinstance(entry, dict):
            continue
        key_str = str(sched_key)
        try:
            if not Path(key_str).exists():
                continue
        except OSError:
            continue
        entries.append((key_str, entry))
    return entries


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


def _raw_explicit_path(raw_path: str, cwd: str) -> Path | None:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return None
    p = Path(cleaned)
    return (Path(cwd) / p) if (not p.is_absolute() and cwd) else p


def _resolve_transcript_path(transcript_path: str, conv_id: str, cwd: str) -> Path | None:
    resolved: Path | None = None
    raw_p = _raw_explicit_path(transcript_path, cwd)
    if raw_p is not None:
        if _is_link_or_junction(raw_p):
            return None
        resolved = _resolve_candidate_path(transcript_path, cwd)
    try:
        if resolved is None or not resolved.is_file():
            logs_dir = _brain_logs_dir(conv_id)
            if logs_dir is not None:
                brain_root = Path.home() / ".gemini" / "antigravity" / "brain"
                fallback = logs_dir / "transcript.jsonl"
                if _is_safe_path_under(brain_root, fallback) and fallback.is_file():
                    resolved = fallback
        if resolved is None or not resolved.is_file():
            return None
        return resolved
    except OSError:
        return None


def _resolve_transcript_chunks(transcript_path: str, conv_id: str, cwd: str) -> list[Path]:
    """Locate sorted chunked transcript *.jsonl files when flat transcript.jsonl is absent."""
    cand_dirs: list[tuple[Path, Path | None]] = []
    raw_p = _raw_explicit_path(transcript_path, cwd)
    if raw_p is not None:
        if _is_link_or_junction(raw_p):
            return []
        resolved = _resolve_candidate_path(transcript_path, cwd)
        if resolved is not None:
            try:
                if resolved.is_dir():
                    cand_dirs.extend(
                        [(resolved, None), (resolved / "chunks" / "transcript", resolved)]
                    )
                else:
                    cand_dirs.append(
                        (resolved.parent / "chunks" / "transcript", resolved.parent)
                    )
            except OSError:
                pass
    logs_dir = _brain_logs_dir(conv_id)
    if logs_dir is not None:
        brain_root = Path.home() / ".gemini" / "antigravity" / "brain"
        cand_dirs.append((logs_dir / "chunks" / "transcript", brain_root))
    for cdir, safe_base in cand_dirs:
        try:
            if safe_base is not None:
                if not _is_safe_path_under(safe_base, cdir):
                    continue
            elif _is_link_or_junction(cdir):
                continue
            if not cdir.is_dir():
                continue
            chunks = sorted(
                (
                    p
                    for p in cdir.iterdir()
                    if p.suffix.lower() == ".jsonl"
                    and (
                        _is_safe_path_under(safe_base, p)
                        if safe_base is not None
                        else not _is_link_or_junction(p)
                    )
                    and p.is_file()
                ),
                key=lambda p: p.name,
            )
            if chunks:
                return chunks
        except OSError:
            continue
    return []


def _read_chunks_slice(chunks: list[tuple[Path, int]], start: int, length: int) -> bytes:
    """Read byte range [start, start + length) across ordered (path, size) transcript chunks."""
    if length <= 0:
        return b""
    end = start + length
    offset = 0
    parts: list[bytes] = []
    for path, size in chunks:
        chunk_end = offset + size
        if chunk_end <= start:
            offset = chunk_end
            continue
        if offset >= end:
            break
        local_start = max(0, start - offset)
        to_read = min(chunk_end, end) - (offset + local_start)
        with path.open("rb") as handle:
            if local_start:
                handle.seek(local_start)
            parts.append(handle.read(to_read))
        offset = chunk_end
    return b"".join(parts)


def _read_transcript_head(transcript_path: str, conv_id: str, cwd: str, max_bytes: int = 16384) -> str:
    """Read head (default 16 KB) of flat or chunked transcript.jsonl if available."""
    resolved = _resolve_transcript_path(transcript_path, conv_id, cwd)
    if resolved is not None:
        try:
            with resolved.open("rb") as handle:
                return handle.read(max_bytes).decode("utf-8", errors="ignore")
        except OSError:
            return ""
    chunks = _resolve_transcript_chunks(transcript_path, conv_id, cwd)
    if not chunks:
        return ""
    try:
        sized = [(p, p.stat().st_size) for p in chunks]
        return _read_chunks_slice(sized, 0, max_bytes).decode("utf-8", errors="ignore")
    except OSError:
        return ""


def _read_transcript_head_tail(transcript_path: str, conv_id: str, cwd: str) -> str:
    """Read head (16 KB) and tail (32 KB) of flat or chunked transcript.jsonl if available."""
    resolved = _resolve_transcript_path(transcript_path, conv_id, cwd)
    if resolved is not None:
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
    chunks = _resolve_transcript_chunks(transcript_path, conv_id, cwd)
    if not chunks:
        return ""
    try:
        sized = [(p, p.stat().st_size) for p in chunks]
        total_size = sum(s for _, s in sized)
        head_bytes = _read_chunks_slice(sized, 0, 16384)
        tail_bytes = b""
        sep = ""
        if total_size > 16384:
            tail_start = max(16384, total_size - 32768)
            tail_bytes = _read_chunks_slice(sized, tail_start, 32768)
            sep = "" if tail_start == 16384 else "\n"
    except OSError:
        return ""
    return head_bytes.decode("utf-8", errors="ignore") + sep + tail_bytes.decode("utf-8", errors="ignore")


def _extract_worker_from_transcript(transcript_path: str, conv_id: str, cwd: str) -> str:
    """Return last assigned worker name from transcript head/tail."""
    text = _read_transcript_head_tail(transcript_path, conv_id, cwd)
    if not text:
        return ""
    saw_json = False
    last_worker = ""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        saw_json = True
        src_val = rec.get("source")
        if src_val is not None and str(src_val).strip().upper() != "SYSTEM":
            continue
        if str(rec.get("role") or "").strip().lower() in ("assistant", "model", "tool"):
            continue
        content = rec.get("content")
        if isinstance(content, str) and content:
            for match in _TRANSCRIPT_WORKER_RE.finditer(content):
                last_worker = match.group(1)
    if saw_json:
        return last_worker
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


def _load_guard_policy() -> Any:
    """Load pm_track_lib/guard_policy.py directly without importing pm_track_lib/__init__.py."""
    cached = sys.modules.get("_swarm_guard_policy")
    if cached is not None:
        return cached
    sys.modules.setdefault("swarm_guard", sys.modules[__name__])
    import importlib.util  # noqa: PLC0415

    policy_path = Path(__file__).resolve().parent / "pm_track_lib" / "guard_policy.py"
    spec = importlib.util.spec_from_file_location("_swarm_guard_policy", policy_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load guard policy from {policy_path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_swarm_guard_policy"] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception:
        sys.modules.pop("_swarm_guard_policy", None)
        raise
    return mod


def evaluate_hook(payload: dict[str, Any]) -> tuple[str, str | None]:
    """Evaluate a PreToolUse event with a zero-import fast path for idle sessions."""
    cwd = str(payload.get("cwd") or "").strip()
    artifact_dir = str(
        payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path") or ""
    ).strip()
    tool_name, tool_input = _extract_tool_and_input(payload)
    conv_id = str(payload.get("conversationId") or payload.get("conversation_id") or "").strip()
    transcript_path = str(payload.get("transcriptPath") or payload.get("transcript_path") or "").strip()

    raw_guard_entries = _read_valid_guard_schedules()
    has_local_sched = _has_local_schedule_file(cwd, artifact_dir)

    if not raw_guard_entries and not has_local_sched:
        if tool_name not in ("swarm", *_WRITE_PATH_TOOLS):
            return "allow", None
        if not _is_swarm_teamwork_session_activated(payload, cwd, conv_id, transcript_path):
            return "allow", None
        policy = _load_guard_policy()
        return policy.evaluate_active_hook(
            payload,
            cwd=cwd,
            artifact_dir=artifact_dir,
            tool_name=tool_name,
            tool_input=tool_input,
            conv_id=conv_id,
            transcript_path=transcript_path,
            raw_guard_entries=raw_guard_entries,
            has_local_sched=False,
            prechecked_turn0_active=True,
        )

    policy = _load_guard_policy()
    return policy.evaluate_active_hook(
        payload,
        cwd=cwd,
        artifact_dir=artifact_dir,
        tool_name=tool_name,
        tool_input=tool_input,
        conv_id=conv_id,
        transcript_path=transcript_path,
        raw_guard_entries=raw_guard_entries,
        has_local_sched=has_local_sched,
    )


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
        overwrite = (
            _resolve_localized_skill_overwrite(payload)
            if decision == "allow" and _extract_tool_and_input(payload)[0] in ("read_file", "view_file")
            else None
        )
        return _emit(decision, reason, overwrite)
    except Exception as exc:
        _log_hook_error(exc)
        return _emit("deny", f"Internal swarm_guard error ({type(exc).__name__}); failing closed.")


def __getattr__(name: str) -> Any:
    if name.startswith("__") and name.endswith("__"):
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    policy = _load_guard_policy()
    if hasattr(policy, name):
        return getattr(policy, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    sys.exit(main())
