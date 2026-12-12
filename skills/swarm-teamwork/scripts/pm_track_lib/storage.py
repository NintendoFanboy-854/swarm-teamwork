"""Storage, locking, constants, and path/schedule helpers for pm_track."""

from __future__ import annotations

import contextlib
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import posixpath
import re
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
    """Update last_milestone_seq and append a burnup history snapshot."""
    data["last_milestone_seq"] = int(seq)
    tasks = data.get("tasks", {})
    active_tasks = [t for t in tasks.values() if not is_task_retired(t)]
    snapshot = {
        "seq": int(seq),
        "timestamp": utc_now(),
        "total_tasks": len(active_tasks),
        "done_tasks": sum(1 for t in active_tasks if t.get("status") == "done"),
    }
    data.setdefault("burnup_history", []).append(snapshot)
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
