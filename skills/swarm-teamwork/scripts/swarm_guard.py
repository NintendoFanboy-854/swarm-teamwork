#!/usr/bin/env python3
"""Minimal top-level PreToolUse startup and swarm lifecycle gate for swarm-teamwork v2.1.1."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

SCHEMA_VERSION = 5
_WRITE_PATH_TOOLS = frozenset({"write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"})
_DIRECT_PROTECTED_FILES = frozenset({"schedule.json", "progress.md", "handoff.md", "runtime-guards.json", "runtime-guards.json.lock", "python-path.txt", "verify-hooks-cache.json"})
_SCHEDULE_SIG_KEYS = frozenset({"milestones", "tasks", "request_anchor", "workers"})
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_SAFE_CONV_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_FENCED_BLOCK_RE = re.compile(r"(?P<fence>`{3,}|~{3,}).*?(?P=fence)", re.DOTALL)
_SKILL_ACT_RE = re.compile(r'<SKILL>\s*The user requested you read and use the "swarm-teamwork" skill\.', re.IGNORECASE)
_SLASH_ACT_RE = re.compile(r"^\s*/swarm-teamwork(?:\s|$)", re.IGNORECASE)
_USER_REQ_RE = re.compile(r"<USER_REQUEST>(.*?)</USER_REQUEST>", re.DOTALL | re.IGNORECASE)
_WORKER_ASSIGN_RE = re.compile(r"You have just started\.\s+(?:Your assignment \(|Assignment )recorded on the board as #\d+ for @([a-z0-9][a-z0-9_-]{0,23})")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def _get_guards_path() -> Path:
    return Path(p) if (p := os.environ.get("SWARM_TEAMWORK_GUARDS_PATH", "").strip()) else (Path.home() / ".gemini" / "config" / "swarm-teamwork" / "runtime-guards.json")

def _emit(decision: str, reason: str | None = None) -> int:
    out: dict[str, Any] = {"decision": decision}
    if reason is not None:
        out["reason"] = reason.replace("\x21", ".").replace("\u2014", "-")
    sys.stdout.write(json.dumps(out) + "\n")
    sys.stdout.flush()
    return 0

def _resolve_path(raw: str, cwd: str) -> Path | None:
    if not (cleaned := str(raw or "").strip()):
        return None
    try:
        p = Path(cleaned)
        return ((Path(cwd) / p) if (not p.is_absolute() and cwd) else p).resolve()
    except OSError:
        return None

def _paths_related(a: Path | None, b: Path | None) -> bool:
    return a is not None and b is not None and (a == b or a.is_relative_to(b) or b.is_relative_to(a))

def _extract_tool_and_input(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    name = str(tc.get("name") or payload.get("tool_name") or payload.get("toolName") or "").strip()
    raw_in = tc["args"] if isinstance(tc.get("args"), dict) else (payload.get("tool_input") if "tool_input" in payload else payload.get("toolInput", payload.get("input")))
    return name, raw_in if isinstance(raw_in, dict) else {}

def _extract_target_path(tool_input: dict[str, Any]) -> str:
    return next((str(tool_input[k]).strip() for k in ("Path", "AbsolutePath", "TargetFile", "FilePath", "path") if isinstance(tool_input.get(k), str) and tool_input[k].strip()), "")


def _read_transcript_head(tr_path: str, conv_id: str, cwd: str, limit: int = 16384) -> str:
    cands = [p] if (p := _resolve_path(tr_path, cwd)) is not None else []
    cid = str(conv_id or "").strip()
    if _SAFE_CONV_ID_RE.fullmatch(cid) and ".." not in cid:
        logs = Path.home() / ".gemini" / "antigravity" / "brain" / cid / ".system_generated" / "logs"
        cands.extend([logs / "transcript_full.jsonl", logs / "transcript.jsonl", logs / "chunks" / "transcript_full", logs / "chunks" / "transcript"])
    for p in cands:
        try:
            if p.is_symlink():
                continue
            if p.is_file():
                return p.read_bytes()[:limit].decode("utf-8", errors="ignore")
            if p.is_dir():
                buf = bytearray()
                for cf in sorted(p.glob("*.jsonl"), key=lambda x: x.name):
                    if len(buf) >= limit or cf.is_symlink():
                        break
                    buf.extend(cf.read_bytes()[: limit - len(buf)])
                if buf:
                    return bytes(buf).decode("utf-8", errors="ignore")
        except OSError:
            continue
    return ""


def _has_activation_text(raw: str, check_leading: bool = False) -> bool:
    if not raw:
        return False
    cleaned = _FENCED_BLOCK_RE.sub(" ", raw)
    return bool(_SKILL_ACT_RE.search(cleaned) or (check_leading and _SLASH_ACT_RE.match(cleaned)) or any(_SLASH_ACT_RE.match(m.group(1)) for m in _USER_REQ_RE.finditer(cleaned)))


def _is_session_activated(payload: dict[str, Any], cwd: str, conv_id: str, tr_path: str) -> bool:
    head = _read_transcript_head(tr_path, conv_id, cwd)
    if head and _WORKER_ASSIGN_RE.search(head):
        return False
    if _has_activation_text(str(payload.get("lastUserInput") or payload.get("last_user_input") or ""), check_leading=True):
        return True
    for line in head.splitlines():
        if not (s := line.strip()):
            continue
        if s.startswith("{"):
            try:
                rec = json.loads(s)
            except json.JSONDecodeError:
                if _has_activation_text(s.replace('\\"', '"')):
                    return True
                continue
            if isinstance(rec, dict) and any(isinstance(rec.get(k), str) and _has_activation_text(rec[k], check_leading=(str(rec.get("type") or "").upper() == "USER_INPUT")) for k in ("content", "text", "message", "prompt", "userInput", "input")):
                return True
        elif _has_activation_text(s):
            return True
    return False


def _infer_vendor(model_id: str, guards_dir: Path) -> str:
    if not (mid := str(model_id or "").strip()):
        return ""
    try:
        if (cat_path := guards_dir / "model-catalog.json").is_file():
            cat = json.loads(cat_path.read_text(encoding="utf-8"))
            if isinstance(cat, dict) and cat.get("schema_version") == SCHEMA_VERSION:
                if (v := str(((cat.get("models") or {}).get(mid) or {}).get("vendor") or "").strip().lower()) and v != "unknown":
                    return v
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    low = mid.lower()
    return next((v for prefs, v in ((("claude",), "anthropic"), (("gemini",), "google"), (("gpt-", "gpt4", "gpt5", "o1", "o3", "o4", "codex"), "openai"), (("qwen",), "qwen"), (("deepseek",), "deepseek")) if low.startswith(prefs)), "")


def _cooldown_until(cd: Any, now_iso: str) -> str | None:
    if not isinstance(cd, dict):
        return None
    for key in ("expires_at", "until"):
        val = str(cd.get(key) or "").strip()
        if _ISO_UTC_RE.match(val):
            return val if val > now_iso else None
    return str(cd.get("until") or "").strip() or None


def _collect_matched_schedules(cwd: str, artifact_dir: str, activated: bool) -> tuple[list[dict[str, Any]], tuple[str, Any] | None]:
    cwd_p, art_p = _resolve_path(cwd, ""), _resolve_path(artifact_dir, cwd)
    candidates: list[tuple[Path, bool]] = []
    seen: set[str] = set()
    for p, is_art in ((art_p, True), (cwd_p, False)):
        if p is not None and (sp := p / "schedule.json").is_file() and (key := sp.resolve().as_posix()) not in seen:
            seen.add(key)
            candidates.append((sp.resolve(), is_art))
    try:
        if (gp := _get_guards_path()).is_file():
            gdata = json.loads(gp.read_text(encoding="utf-8"))
            if isinstance(gdata, dict) and gdata.get("schema_version") == SCHEMA_VERSION:
                for skey, meta in (gdata.get("schedules") or {}).items():
                    if not isinstance(meta, dict) or not (sp := Path(str(skey))).is_file() or (key := sp.resolve().as_posix()) in seen:
                        continue
                    s_res, repo_p = sp.resolve(), _resolve_path(str(meta.get("repo_dir") or ""), "")
                    if (cwd_p is None and art_p is None) or _paths_related(art_p, s_res.parent) or _paths_related(cwd_p, s_res.parent) or _paths_related(cwd_p, repo_p):
                        seen.add(key)
                        candidates.append((s_res, True))
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    loaded: list[dict[str, Any]] = []
    for sp, is_scoped in candidates:
        try:
            parsed = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            if is_scoped and activated:
                return [], (sp.as_posix(), "invalid JSON")
            continue
        if not isinstance(parsed, dict):
            if is_scoped and activated:
                return [], (sp.as_posix(), type(parsed).__name__)
            continue
        has_sig, has_ver = any(k in parsed for k in _SCHEDULE_SIG_KEYS), "schema_version" in parsed
        if (not is_scoped and not (has_ver and has_sig)) or (is_scoped and not activated and not (has_ver or has_sig)):
            continue
        ver = parsed.get("schema_version")
        if isinstance(ver, bool) or ver != SCHEMA_VERSION:
            return [], (sp.as_posix(), ver)
        loaded.append(parsed)
    return loaded, None


def _is_write_outside_allowed(target_raw: str, cwd: str, artifact_dir: str, guards_dir: Path) -> bool:
    if (cand := _resolve_path(target_raw, cwd)) is None:
        return True
    roots = [guards_dir.resolve(), *([p] if (p := _resolve_path(artifact_dir, cwd)) is not None else [])]
    return not any(cand == r or cand.is_relative_to(r) for r in roots)


def evaluate_hook(payload: dict[str, Any]) -> tuple[str, str | None]:
    tool_name, tool_input = _extract_tool_and_input(payload)
    if tool_name not in ("swarm", "invoke_subagent", *_WRITE_PATH_TOOLS):
        return "allow", None
    cwd = str(payload.get("cwd") or "").strip()
    art_dir = str(payload.get("artifactDirectoryPath") or payload.get("artifact_directory_path") or "").strip()
    conv_id = str(payload.get("conversationId") or payload.get("conversation_id") or "").strip()
    tr_path = str(payload.get("transcriptPath") or payload.get("transcript_path") or "").strip()
    guards_dir = _get_guards_path().parent
    activated = _is_session_activated(payload, cwd, conv_id, tr_path)
    schedules, incompat = _collect_matched_schedules(cwd, art_dir, activated)

    if incompat is not None:
        bad_path, bad_ver = incompat
        if (tool_name == "swarm" and str(tool_input.get("action") or "").strip().lower() == "add") or tool_name == "invoke_subagent" or (tool_name in _WRITE_PATH_TOOLS and _is_write_outside_allowed(_extract_target_path(tool_input), cwd, art_dir, guards_dir)):
            return "deny", f"Incompatible schedule.json at '{bad_path}' (schema_version={bad_ver!r}, expected {SCHEMA_VERSION}). Initialize schema_version {SCHEMA_VERSION} via 'pm_track.py plan'."

    if not schedules:
        if not activated:
            return "allow", None
        if (tool_name == "swarm" and str(tool_input.get("action") or "").strip().lower() == "add") or tool_name == "invoke_subagent":
            return "deny", "Initialize schedule.json via 'pm_track.py plan' before spawning workers."
        if tool_name in _WRITE_PATH_TOOLS and _is_write_outside_allowed(_extract_target_path(tool_input), cwd, art_dir, guards_dir):
            return "deny", "Initialize schedule.json via 'pm_track.py plan' and lock Checkpoint 1 before writing repository files."
        return "allow", None

    if tool_name in _WRITE_PATH_TOOLS:
        raw_target = _extract_target_path(tool_input)
        if (cand := _resolve_path(raw_target, cwd)) is not None and cand.name.rstrip(". ").lower() in _DIRECT_PROTECTED_FILES:
            return "deny", f"Direct write to '{cand.name}' is blocked. Mutate state only through pm_track.py commands."
        if _is_write_outside_allowed(raw_target, cwd, art_dir, guards_dir) and any(not bool((s.get("request_anchor") or {}).get("locked", False)) for s in schedules):
            return "deny", "Repository writes are blocked before Checkpoint 1 is locked via 'pm_track.py plan' (lock_request)."
        return "allow", None

    if tool_name != "swarm":
        return "allow", None
    action, now_iso = str(tool_input.get("action") or "").strip().lower(), _utc_now()
    if action in ("add", "model") and (model_id := str(tool_input.get("model") or "").strip()) and (vendor := _infer_vendor(model_id, guards_dir)):
        for sched in schedules:
            if (until := _cooldown_until((sched.get("vendor_cooldowns") or {}).get(vendor), now_iso)) is not None:
                return "deny", f"Cannot use model '{model_id}' for swarm {action}: vendor '{vendor}' is in active cooldown until {until}."
    if action == "add":
        if tool_input.get("fork"):
            return "deny", "Forking swarm workers is blocked to preserve clean context and worker identity."
        base, tasks_arg, n_arg = str(tool_input.get("name") or "").strip(), tool_input.get("tasks"), tool_input.get("n")
        expected = ([f"{base}-{i}" for i in range(1, len(tasks_arg) + 1)] if isinstance(tasks_arg, list) and tasks_arg else ([f"{base}-{i}" for i in range(1, n_arg + 1)] if isinstance(n_arg, int) and not isinstance(n_arg, bool) and n_arg > 1 else [base]))
        active_w = {str(wn): wr for s in schedules for wn, wr in (s.get("workers") or {}).items() if isinstance(wr, dict) and wr.get("status") == "active"}
        for w in expected:
            if w and w not in active_w:
                return "deny", f"Register worker '{w}' via 'pm_track.py spawn' before calling swarm add."
        if not all(w.lower().startswith("monitor") or "monitor" in str((active_w.get(w) or {}).get("role") or "").lower() for w in expected if w):
            brief = str(tool_input.get("brief") or "")
            if "```" in brief or "~~~" in brief or sum(1 for ln in brief.splitlines() if ln.strip()) > 10 or len(brief) > 1200:
                return "deny", "Inline swarm add brief exceeds board budget (<=10 non-empty lines, <=1200 chars, no code fences). Pass board_pointer from 'pm_track.py spawn'."
    if action == "kill" and (target := str(tool_input.get("name") or "").strip()):
        for sched in schedules:
            if isinstance(wrec := (sched.get("workers") or {}).get(target), dict):
                dropped = {m for m, r in (sched.get("milestones") or {}).items() if isinstance(r, dict) and r.get("status") == "dropped"}
                if any(isinstance(t, dict) and t.get("owner_worker") == target and t.get("status") == "in_progress" and t.get("milestone") not in dropped for t in (sched.get("tasks") or {}).values()):
                    if (vendor := _infer_vendor(str(wrec.get("model") or ""), guards_dir)) and _cooldown_until((sched.get("vendor_cooldowns") or {}).get(vendor), now_iso):
                        return "deny", f"Cannot kill in-progress worker '{target}' while vendor '{vendor}' is in active quota cooldown. Switch model first."
    return "allow", None


def main() -> int:
    try:
        if not (raw := sys.stdin.read()) or not raw.strip():
            return _emit("allow")
        payload = json.loads(raw)
        return _emit(*evaluate_hook(payload)) if isinstance(payload, dict) else _emit("deny", "Invalid PreToolUse hook payload type; failing closed.")
    except json.JSONDecodeError:
        return _emit("deny", "Malformed PreToolUse hook JSON payload; failing closed.")
    except Exception as exc:
        try:
            log_path = _get_guards_path().parent / "hook-errors.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{_utc_now()} [swarm_guard error] {type(exc).__name__}: {exc}\n")
        except OSError:
            pass
        return _emit("deny", f"Internal swarm_guard error ({type(exc).__name__}); failing closed.")


if __name__ == "__main__":
    sys.exit(main())
