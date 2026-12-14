#!/usr/bin/env python3
"""PreToolUse hook enforcing isolated review rules, vendor cooldowns, and pause windows.

Uses Python 3.10+ standard library only and fails open on malformed input.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from pm_track_lib.storage import (  # noqa: E402
    get_guards_path,
    infer_model_vendor,
    is_cooldown_active,
    load_local_catalog_models,
    utc_now,
)

_ISOLATED_DENIED_TOOLS = {
    "read_board",
    "run_command",
    "run_workflow",
    "grep_search",
    "find_by_name",
    "search_web",
    "view_code_item",
    "view_file_outline",
}
_READ_PATH_TOOLS = {"read_file", "view_file", "list_dir"}
_WRITE_PATH_TOOLS = {
    "write_file",
    "edit_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
}


def _emit(decision: str, reason: str | None = None) -> int:
    payload: dict[str, Any] = {"decision": decision}
    if reason is not None:
        cleaned = reason.replace("!", ".").replace("\u2014", "-")
        payload["reason"] = cleaned
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()
    return 0


def _load_valid_guard_entries() -> list[dict[str, Any]]:
    """Load runtime-guards.json entries whose schedule_path still exists on disk."""
    guards_path = get_guards_path()
    if not guards_path.exists() or not guards_path.is_file():
        return []
    try:
        raw = json.loads(guards_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, dict):
        return []
    schedules = raw.get("schedules")
    if not isinstance(schedules, dict):
        return []
    valid: list[dict[str, Any]] = []
    for sched_key, entry in schedules.items():
        if not isinstance(entry, dict):
            continue
        try:
            if not Path(str(sched_key)).exists():
                continue
        except OSError:
            continue
        valid.append(entry)
    return valid


def _load_local_schedules(cwd: str, artifact_dir: str) -> list[dict[str, Any]]:
    """Load local schedule.json files under cwd or artifact_dir if present."""
    candidates: list[Path] = []
    seen: set[str] = set()
    for base in (cwd, artifact_dir):
        cleaned = str(base or "").strip()
        if not cleaned:
            continue
        try:
            sched = (Path(cleaned) / "schedule.json").resolve()
        except OSError:
            continue
        key = sched.as_posix()
        if key in seen:
            continue
        seen.add(key)
        candidates.append(sched)

    loaded: list[dict[str, Any]] = []
    for sched_path in candidates:
        try:
            if not sched_path.exists() or not sched_path.is_file():
                continue
            parsed = json.loads(sched_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                loaded.append(parsed)
        except (OSError, json.JSONDecodeError):
            continue
    return loaded


def _extract_tool_path(tool_input: dict[str, Any]) -> str:
    for key in (
        "Path",
        "AbsolutePath",
        "DirectoryPath",
        "TargetFile",
        "path",
        "file_path",
        "target_file",
    ):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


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


def _is_path_within_allowed(
    raw_path: str, allowed_roots: list[Any], cwd: str
) -> bool:
    candidate = _resolve_candidate_path(raw_path, cwd)
    if candidate is None:
        return False
    for raw_root in allowed_roots:
        if not isinstance(raw_root, str) or not raw_root.strip():
            continue
        root = _resolve_candidate_path(raw_root, cwd)
        if root is None:
            continue
        if candidate == root or candidate.is_relative_to(root):
            return True
    return False


def evaluate_hook(payload: dict[str, Any]) -> tuple[str, str | None]:
    """Evaluate a PreToolUse event and return (decision, optional_reason)."""
    tool_call = (
        payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    )
    tool_name = str(
        tool_call.get("name")
        or payload.get("tool_name")
        or payload.get("toolName")
        or ""
    ).strip()
    if isinstance(tool_call.get("args"), dict):
        tool_input = tool_call["args"]
    else:
        raw_input = (
            payload.get("tool_input")
            if "tool_input" in payload
            else (
                payload.get("toolInput")
                if "toolInput" in payload
                else payload.get("input")
            )
        )
        tool_input = raw_input if isinstance(raw_input, dict) else {}
    conv_id = str(
        payload.get("conversationId") or payload.get("conversation_id") or ""
    ).strip()
    cwd = str(payload.get("cwd") or "").strip()
    artifact_dir = str(
        payload.get("artifactDirectoryPath")
        or payload.get("artifact_directory_path")
        or ""
    ).strip()

    guard_entries = _load_valid_guard_entries()
    active_isolated: dict[str, dict[str, Any]] = {}
    for entry in guard_entries:
        sessions = entry.get("isolated_sessions")
        if isinstance(sessions, dict):
            for sid, sdata in sessions.items():
                if isinstance(sdata, dict):
                    active_isolated[str(sid)] = sdata

    # Fast path for non-swarm, non-post_message tools outside isolated sessions
    if tool_name not in ("swarm", "post_message") and conv_id not in active_isolated:
        return "allow", None

    # Rule 1: Isolated review session boundaries
    if conv_id and conv_id in active_isolated:
        session = active_isolated[conv_id]
        if tool_name in _ISOLATED_DENIED_TOOLS:
            return (
                "deny",
                f"Tool '{tool_name}' is blocked inside an isolated review session.",
            )
        if tool_name == "swarm":
            action = str(tool_input.get("action") or "").strip().lower()
            if action == "add":
                return (
                    "deny",
                    "Spawning workers with swarm add is blocked inside an isolated review session.",
                )
        if tool_name in _READ_PATH_TOOLS:
            target_path = _extract_tool_path(tool_input)
            allowed_reads = session.get("allowed_read_paths")
            allowed_list = allowed_reads if isinstance(allowed_reads, list) else []
            if not _is_path_within_allowed(target_path, allowed_list, cwd):
                return (
                    "deny",
                    f"Read access to '{target_path or '<empty>'}' is outside the allowed paths for this isolated review session.",
                )
        if tool_name in _WRITE_PATH_TOOLS:
            target_path = _extract_tool_path(tool_input)
            allowed_writes = session.get("allowed_write_paths")
            allowed_list = allowed_writes if isinstance(allowed_writes, list) else []
            if not _is_path_within_allowed(target_path, allowed_list, cwd):
                return (
                    "deny",
                    f"Write access to '{target_path or '<empty>'}' is outside the allowed paths for this isolated review session.",
                )

    local_schedules = _load_local_schedules(cwd, artifact_dir)
    all_sources = [*guard_entries, *local_schedules]
    now_iso = utc_now()

    # Rule 2: Vendor cooldown enforcement on swarm add / model
    if tool_name == "swarm":
        action = str(tool_input.get("action") or "").strip().lower()
        if action in ("add", "model"):
            model_id = str(tool_input.get("model") or "").strip()
            if model_id:
                catalog_models = load_local_catalog_models()
                vendor = infer_model_vendor(model_id, catalog_models)
                if vendor:
                    for src in all_sources:
                        cds = src.get("vendor_cooldowns")
                        if not isinstance(cds, dict) or vendor not in cds:
                            continue
                        cd_entry = cds[vendor]
                        if is_cooldown_active(cd_entry, now_iso):
                            until_desc = (
                                cd_entry.get("expires_at")
                                or cd_entry.get("until")
                                or "unknown"
                            )
                            return (
                                "deny",
                                f"Cannot use model '{model_id}' for swarm {action}: vendor '{vendor}' is in active cooldown until {until_desc}.",
                            )

    # Rule 3: Suppress [stall] posts during an active vendor-cooldown pause window
    if tool_name == "post_message":
        text = str(tool_input.get("text") or tool_input.get("message") or "")
        if "[stall]" in text.lower():
            for src in all_sources:
                paused_until = str(src.get("paused_until") or "").strip()
                if paused_until and paused_until > now_iso:
                    return (
                        "deny",
                        f"Stall alert suppressed while swarm is paused for vendor cooldown until {paused_until}.",
                    )

    return "allow", None


def main() -> int:
    try:
        raw_stdin = sys.stdin.read()
        if not raw_stdin or not raw_stdin.strip():
            return _emit("allow")
        payload = json.loads(raw_stdin)
        if not isinstance(payload, dict):
            return _emit("allow")
        decision, reason = evaluate_hook(payload)
        return _emit(decision, reason)
    except Exception:
        return _emit("allow")


if __name__ == "__main__":
    sys.exit(main())
