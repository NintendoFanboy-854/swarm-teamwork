"""Storage, locking, constants, and path/schedule helpers for pm_track."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import time
from typing import Any, Iterator

if sys.platform == "win32":
    import msvcrt  # type: ignore[import-not-found]
else:
    import fcntl  # type: ignore[import-not-found]


SCHEMA_VERSION = 1
WORKER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_DURATION_RE = re.compile(
    r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$", re.IGNORECASE
)
RESERVED_WORKER_NAMES = {"all", "coordinator"}
VALID_TASK_STATUSES = (
    "todo",
    "in_progress",
    "in_review",
    "done",
    "blocked",
    "superseded",
    "cancelled",
)
RETIRED_TASK_STATUSES = {"superseded", "cancelled"}
VALID_WAVES = ("active", "future")
VALID_WORKSPACES = ("inherit", "share", "branch")
VALID_INTEGRITY_MODES = ("development", "demo", "benchmark")
VALID_RAID_KINDS = ("risk", "assumption", "issue", "dependency")
VALID_RAID_SEVERITIES = ("low", "medium", "high")
VALID_MILESTONE_STATUSES = ("planned", "active", "closed", "completed", "dropped")
CLOSED_MILESTONE_STATUSES = {"closed", "completed"}
DROPPED_MILESTONE_STATUSES = {"dropped"}
EPSILON = 1e-9
MODEL_STAT_KEYS = (
    "tasks_total",
    "tasks_done",
    "first_pass_done",
    "total_rejection_rounds",
    "verify_runs",
    "verify_failures",
    "reviews_total",
    "reviews_rejected",
)
GC_CORE_FILES = {
    "request.md",
    "decisions.md",
    "contracts.md",
    "plan.md",
    "progress.md",
    "schedule.json",
}
UPGRADEABLE_VARIANT_EVIDENCE = {"inferred_from_family", "unverified"}


def utc_now() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_path(raw_path: str) -> str:
    """Normalize a file path to clean POSIX forward-slash relative form."""
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned:
        return ""
    normalized = posixpath.normpath(cleaned)
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized == ".":
        return ""
    return normalized


def is_safe_repo_relpath(path_str: str) -> bool:
    """Return True if path_str normalizes to a safe relative path inside the repository."""
    norm = normalize_path(path_str)
    if not norm:
        return False
    if norm.startswith("/") or _WINDOWS_DRIVE_RE.match(norm):
        return False
    if norm == ".." or norm.startswith("../"):
        return False
    return True


def is_glob_pattern(scope: str) -> bool:
    """Return True if normalized scope contains wildcard characters."""
    norm = normalize_path(scope)
    return any(ch in norm for ch in ("*", "?", "["))


def _segment_has_wildcard(seg: str) -> bool:
    return any(ch in seg for ch in ("*", "?", "["))


def _glob_segment_to_regex(seg: str) -> re.Pattern[str]:
    """Compile a single path-segment glob pattern into a full-match regex."""
    out: list[str] = ["^"]
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if ch == "*":
            out.append("[^/]*")
            i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and seg[j] in ("!", "^"):
                j += 1
            if j < n and seg[j] == "]":
                j += 1
            while j < n and seg[j] != "]":
                j += 1
            if j >= n:
                out.append(r"\[")
                i += 1
            else:
                inner = seg[i + 1 : j]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                inner = inner.replace("\\", r"\\")
                out.append(f"[{inner}]")
                i = j + 1
        else:
            out.append(re.escape(ch))
            i += 1
    out.append("$")
    return re.compile("".join(out))


def path_matches_scope(file_path: str, scope: str) -> bool:
    """Return True if file_path matches a plain file, directory prefix, or glob scope."""
    p = normalize_path(file_path)
    s = normalize_path(scope)
    if not p or not s:
        return False
    if not is_glob_pattern(s):
        return p == s or p.startswith(f"{s}/")
    p_segs = p.split("/")
    s_segs = s.split("/")
    p_len = len(p_segs)
    dp: list[bool] = [False] * (p_len + 1)
    dp[0] = True
    for s_seg in s_segs:
        next_dp: list[bool] = [False] * (p_len + 1)
        if s_seg == "**":
            running = False
            for j in range(p_len + 1):
                if dp[j]:
                    running = True
                next_dp[j] = running
        else:
            pat = _glob_segment_to_regex(s_seg)
            for j in range(p_len):
                if dp[j] and pat.match(p_segs[j]):
                    next_dp[j + 1] = True
        dp = next_dp
    return dp[p_len]


def _static_leading_prefix(segs: list[str]) -> str:
    prefix: list[str] = []
    for seg in segs:
        if _segment_has_wildcard(seg):
            break
        prefix.append(seg)
    return "/".join(prefix)


def _segment_fixed_prefix_suffix(seg: str) -> tuple[str, str]:
    first_wc = len(seg)
    for ch in ("*", "?", "["):
        idx = seg.find(ch)
        if idx != -1 and idx < first_wc:
            first_wc = idx
    prefix = seg[:first_wc]
    last_wc = -1
    for ch in ("*", "?", "[", "]"):
        idx = seg.rfind(ch)
        if idx > last_wc:
            last_wc = idx
    suffix = seg[last_wc + 1 :] if last_wc >= 0 else seg
    return prefix, suffix


def _glob_segments_compatible(seg_a: str, seg_b: str) -> bool:
    wc_a = _segment_has_wildcard(seg_a)
    wc_b = _segment_has_wildcard(seg_b)
    if not wc_a and not wc_b:
        return seg_a == seg_b
    if not wc_a:
        return bool(_glob_segment_to_regex(seg_b).match(seg_a))
    if not wc_b:
        return bool(_glob_segment_to_regex(seg_a).match(seg_b))
    pref_a, suf_a = _segment_fixed_prefix_suffix(seg_a)
    pref_b, suf_b = _segment_fixed_prefix_suffix(seg_b)
    if not (pref_a.startswith(pref_b) or pref_b.startswith(pref_a)):
        return False
    if not (suf_a.endswith(suf_b) or suf_b.endswith(suf_a)):
        return False
    return True


def _plain_overlaps_glob(plain: str, glob_scope: str) -> bool:
    if path_matches_scope(plain, glob_scope):
        return True
    p_segs = plain.split("/")
    g_segs = glob_scope.split("/")
    if "**" in g_segs:
        dd_idx = g_segs.index("**")
        for idx in range(min(len(p_segs), dd_idx)):
            if not _glob_segment_to_regex(g_segs[idx]).match(p_segs[idx]):
                return False
        return True
    if len(g_segs) <= len(p_segs):
        return False
    for idx, p_seg in enumerate(p_segs):
        if not _glob_segment_to_regex(g_segs[idx]).match(p_seg):
            return False
    return True


def scopes_overlap(scope_a: str, scope_b: str) -> bool:
    """Return True if two ownership scopes (file, directory prefix, or glob) overlap."""
    a = normalize_path(scope_a)
    b = normalize_path(scope_b)
    if not a or not b:
        return False
    a_glob = is_glob_pattern(a)
    b_glob = is_glob_pattern(b)
    if not a_glob and not b_glob:
        return a == b or a.startswith(f"{b}/") or b.startswith(f"{a}/")
    if not a_glob and b_glob:
        return _plain_overlaps_glob(a, b)
    if a_glob and not b_glob:
        return _plain_overlaps_glob(b, a)
    segs_a = a.split("/")
    segs_b = b.split("/")
    p1 = _static_leading_prefix(segs_a)
    p2 = _static_leading_prefix(segs_b)
    if (
        p1
        and p2
        and p1 != p2
        and not p1.startswith(f"{p2}/")
        and not p2.startswith(f"{p1}/")
    ):
        return False
    if "**" not in segs_a and "**" not in segs_b:
        if len(segs_a) != len(segs_b):
            return False
        for sa, sb in zip(segs_a, segs_b):
            if not _glob_segments_compatible(sa, sb):
                return False
    return True


def infer_model_vendor(
    model_id: str, catalog_models: dict[str, Any] | None = None
) -> str:
    """Infer vendor identifier for a model ID from catalog metadata or prefix rules."""
    mid = str(model_id or "").strip()
    if not mid:
        return ""
    if isinstance(catalog_models, dict):
        entry = catalog_models.get(mid)
        if isinstance(entry, dict):
            vendor = str(entry.get("vendor") or "").strip().lower()
            if vendor and vendor != "unknown":
                return vendor
    m = mid.lower()
    if m.startswith("claude"):
        return "anthropic"
    if m.startswith("gemini"):
        return "google"
    if (
        m.startswith("gpt-")
        or m.startswith("gpt4")
        or m.startswith("gpt5")
        or m.startswith("o1")
        or m.startswith("o3")
        or m.startswith("o4")
        or m.startswith("codex")
    ):
        return "openai"
    return ""


def parse_cooldown_expiry(
    until_str: str, now_dt: datetime | None = None
) -> str | None:
    """Parse an ISO-8601 timestamp or duration string into a UTC ISO-8601 string."""
    raw = str(until_str or "").strip()
    if not raw:
        return None
    if _ISO_UTC_RE.match(raw):
        try:
            parsed = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
            return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None
    dur_match = _DURATION_RE.match(raw)
    if dur_match and any(dur_match.groups()):
        days = int(dur_match.group(1) or 0)
        hours = int(dur_match.group(2) or 0)
        minutes = int(dur_match.group(3) or 0)
        seconds = int(dur_match.group(4) or 0)
        base = now_dt if now_dt is not None else datetime.now(timezone.utc)
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        else:
            base = base.astimezone(timezone.utc)
        target = base + timedelta(
            days=days, hours=hours, minutes=minutes, seconds=seconds
        )
        return target.strftime("%Y-%m-%dT%H:%M:%SZ")
    iso_candidate = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed_iso = datetime.fromisoformat(iso_candidate)
    except ValueError:
        return None
    if parsed_iso.tzinfo is None:
        parsed_iso = parsed_iso.replace(tzinfo=timezone.utc)
    else:
        parsed_iso = parsed_iso.astimezone(timezone.utc)
    return parsed_iso.strftime("%Y-%m-%dT%H:%M:%SZ")


def is_cooldown_active(
    cd_entry: dict[str, Any], now_iso: str | None = None
) -> bool:
    """Return True if a vendor cooldown entry is still active at now_iso."""
    if not isinstance(cd_entry, dict):
        return False
    now_val = now_iso or utc_now()
    until = str(cd_entry.get("until") or "").strip()
    if _ISO_UTC_RE.match(until):
        return until > now_val
    expires_at = str(cd_entry.get("expires_at") or "").strip()
    if _ISO_UTC_RE.match(expires_at):
        return expires_at > now_val
    return bool(until)


def resolve_worker_model(
    worker: dict[str, Any] | None, timestamp: str | None = None
) -> str | None:
    """Resolve historical worker model at a given timestamp using model_history."""
    if not isinstance(worker, dict):
        return None
    ts = str(timestamp).strip() if timestamp is not None else ""
    raw_history = worker.get("model_history")
    if ts and isinstance(raw_history, list):
        valid_history = sorted(
            (
                entry
                for entry in raw_history
                if isinstance(entry, dict) and str(entry.get("timestamp", "")).strip()
            ),
            key=lambda e: str(e.get("timestamp", "")).strip(),
        )
        if valid_history:
            first_ts = str(valid_history[0].get("timestamp", "")).strip()
            if ts < first_ts:
                from_model = str(valid_history[0].get("from_model", "")).strip()
                if from_model:
                    return from_model
            else:
                chosen_model = ""
                for entry in valid_history:
                    entry_ts = str(entry.get("timestamp", "")).strip()
                    if entry_ts <= ts:
                        chosen_model = str(entry.get("to_model", "")).strip()
                    else:
                        break
                if chosen_model:
                    return chosen_model
    raw_model = worker.get("model")
    if raw_model is None:
        return None
    return str(raw_model).strip() or None


def parse_csv_list(raw: str | None, normalize_paths: bool = False) -> list[str]:
    """Parse a comma-separated string into a deduplicated ordered list."""
    if not raw:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        item = normalize_path(part) if normalize_paths else part.strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def is_valid_worker_name(name: str) -> bool:
    """Check swarm worker naming rules (lowercase, <=24 chars, not reserved)."""
    if not isinstance(name, str):
        return False
    if name in RESERVED_WORKER_NAMES or name.startswith("coordinator-"):
        return False
    return bool(WORKER_NAME_RE.match(name))


def sanitize_filename_part(value: str) -> str:
    """Sanitize a string for safe use as part of a filename."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return cleaned or "item"


def is_milestone_closed(milestone: dict[str, Any]) -> bool:
    """Return True if a milestone is marked closed or completed."""
    status = str(milestone.get("status", "")).lower()
    return status in CLOSED_MILESTONE_STATUSES or bool(milestone.get("closed"))


def is_milestone_dropped(milestone: dict[str, Any]) -> bool:
    """Return True if a milestone is marked dropped."""
    status = str(milestone.get("status", "")).lower()
    return status in DROPPED_MILESTONE_STATUSES


def is_task_retired(task: dict[str, Any]) -> bool:
    """Return True if a task is superseded or cancelled."""
    return task.get("status") in RETIRED_TASK_STATUSES


def append_replan_log(
    data: dict[str, Any],
    action: str,
    target: str,
    detail: str,
    reason: str,
) -> dict[str, Any]:
    """Append a structured plan evolution entry to replan_log."""
    entry = {
        "timestamp": utc_now(),
        "action": action,
        "target": target,
        "detail": detail,
        "reason": reason,
    }
    data.setdefault("replan_log", []).append(entry)
    return entry


def record_seq_snapshot(data: dict[str, Any], seq: int) -> dict[str, Any]:
    """Update last_milestone_seq monotonically and record or update burnup history."""
    seq_int = int(seq)
    data["last_milestone_seq"] = max(int(data.get("last_milestone_seq", 0)), seq_int)
    tasks = data.get("tasks", {})
    active_tasks = [t for t in tasks.values() if not is_task_retired(t)]
    snapshot = {
        "seq": seq_int,
        "timestamp": utc_now(),
        "total_tasks": len(active_tasks),
        "done_tasks": sum(1 for t in active_tasks if t.get("status") == "done"),
    }
    history = data.setdefault("burnup_history", [])
    if (
        history
        and isinstance(history[-1], dict)
        and int(history[-1].get("seq", -1)) == seq_int
    ):
        history[-1]["timestamp"] = snapshot["timestamp"]
        history[-1]["total_tasks"] = snapshot["total_tasks"]
        history[-1]["done_tasks"] = snapshot["done_tasks"]
        return history[-1]
    history.append(snapshot)
    return snapshot


def atomic_write_text(path: Path, text: str) -> None:
    """Write UTF-8 text atomically via a same-directory temp file, fsync, and os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if sys.platform == "win32":
            for attempt in range(5):
                try:
                    os.replace(tmp_path, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.02)
        else:
            os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


@contextlib.contextmanager
def file_lock(target_path: Path, timeout: float = 5.0) -> Iterator[None]:
    """Acquire a cross-platform advisory lock using a sidecar <target>.lock file."""
    lock_path = target_path.parent / f"{target_path.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    acquired = False
    deadline = time.monotonic() + max(0.0, float(timeout))
    try:
        while True:
            try:
                if sys.platform == "win32":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except OSError as exc:
                if sys.platform == "win32":
                    retryable = (
                        exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK)
                        or getattr(exc, "winerror", None) in (32, 33, 36, 167)
                    )
                else:
                    retryable = exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK)
                if not retryable:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for lock on {target_path} after {timeout:.2f}s."
                    ) from exc
                time.sleep(min(0.05, max(0.005, remaining)))
        yield
    finally:
        try:
            if acquired:
                try:
                    if sys.platform == "win32":
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            handle.close()


def load_schedule(path: Path) -> dict[str, Any]:
    """Load schedule.json from disk."""
    if not path.exists():
        raise FileNotFoundError(f"State file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"State file must contain a JSON object: {path}")
    data.setdefault("replan_log", [])
    data.setdefault("vendor_cooldowns", {})
    return data


def save_schedule(path: Path, data: dict[str, Any]) -> None:
    """Write schedule.json atomically with UTF-8 encoding."""
    text = json.dumps(data, indent=2, sort_keys=False) + "\n"
    atomic_write_text(path, text)


def is_unsafe_root_dir(path: Path) -> bool:
    """Return True if path resolves to filesystem root or a drive root."""
    resolved = path.resolve()
    return resolved == resolved.parent or len(resolved.parts) <= 1


def is_strictly_within(candidate: Path, parent_dir: Path) -> bool:
    """Return True if candidate resolves strictly inside parent_dir."""
    try:
        resolved_parent = parent_dir.resolve()
        resolved_candidate = candidate.resolve()
    except OSError:
        return False
    return (
        resolved_candidate != resolved_parent
        and resolved_candidate.is_relative_to(resolved_parent)
    )


def get_guards_path() -> Path:
    """Return the path to the machine-local runtime-guards.json file."""
    override = os.environ.get("SWARM_TEAMWORK_GUARDS_PATH", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".gemini" / "config" / "swarm-teamwork" / "runtime-guards.json"


def load_local_catalog_models(catalog_path: Path | None = None) -> dict[str, Any]:
    """Read local model-catalog.json models dict if readable, else return empty dict."""
    target = catalog_path if catalog_path is not None else (get_guards_path().parent / "model-catalog.json")
    try:
        if not target.exists() or not target.is_file():
            return {}
        with target.open("r", encoding="utf-8") as handle:
            parsed = json.load(handle)
        if isinstance(parsed, dict) and isinstance(parsed.get("models"), dict):
            return parsed["models"]
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def sync_runtime_guards(state_path: Path, data: dict[str, Any]) -> None:
    """Synchronize cooldowns, pause window, and isolated sessions to runtime-guards.json."""
    guards_path = get_guards_path()
    state_key = state_path.resolve().as_posix()
    with file_lock(guards_path):
        guards_data: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "schedules": {}}
        if guards_path.exists() and guards_path.is_file():
            try:
                with guards_path.open("r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict) and isinstance(loaded.get("schedules"), dict):
                    guards_data = {
                        "schema_version": int(loaded.get("schema_version", SCHEMA_VERSION)),
                        "schedules": dict(loaded["schedules"]),
                    }
            except (OSError, json.JSONDecodeError, ValueError, TypeError):
                guards_data = {"schema_version": SCHEMA_VERSION, "schedules": {}}

        schedules = guards_data["schedules"]
        for existing_key in list(schedules.keys()):
            if existing_key == state_key:
                continue
            try:
                if not Path(existing_key).exists():
                    schedules.pop(existing_key, None)
            except OSError:
                schedules.pop(existing_key, None)

        raw_cooldowns = data.get("vendor_cooldowns")
        vendor_cooldowns = dict(raw_cooldowns) if isinstance(raw_cooldowns, dict) else {}
        raw_paused = data.get("paused_until")
        paused_until = str(raw_paused).strip() if raw_paused else None
        raw_isolated = data.get("isolated_sessions")
        isolated_sessions = dict(raw_isolated) if isinstance(raw_isolated, dict) else {}

        if not vendor_cooldowns and not paused_until and not isolated_sessions:
            schedules.pop(state_key, None)
        else:
            schedules[state_key] = {
                "updated_at": utc_now(),
                "vendor_cooldowns": vendor_cooldowns,
                "paused_until": paused_until,
                "isolated_sessions": isolated_sessions,
            }

        text = json.dumps(guards_data, indent=2, sort_keys=False) + "\n"
        atomic_write_text(guards_path, text)


def run_git_cmd(
    repo_dir: str | Path,
    git_args: list[str],
    ssh_host: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run a git command locally or over non-interactive SSH."""
    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        repo_str = str(repo_dir).replace("\\", "/")
        tokens = ["git", "-C", repo_str, *git_args]
        remote_cmd = " ".join(shlex.quote(tok) for tok in tokens)
        cmd = ["ssh", "-o", "BatchMode=yes", host, remote_cmd]
    else:
        cmd = ["git", "-C", str(repo_dir), *git_args]
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
