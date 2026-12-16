"""Storage, locking, constants, and path/schedule helpers for pm_track."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
import errno
import hashlib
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
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

if sys.platform == "win32":
    import msvcrt  # type: ignore[import-not-found]
else:
    import fcntl  # type: ignore[import-not-found]


SCHEMA_VERSION = 4
WORKER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
RESOURCE_LOCK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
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
    "replaced",
    "cancelled",
)
INACTIVE_TASK_STATUSES = {"replaced", "cancelled"}
VALID_WORKSPACES = ("inherit", "share", "branch")
VALID_VCS_MODES = ("git", "snapshot", "none")
VALID_INTEGRITY_MODES = ("development", "demo", "benchmark")
VALID_ISSUE_KINDS = ("risk", "assumption", "issue", "dependency", "dead_end")
VALID_REQ_KINDS = ("must", "optional", "wont")
VALID_REQ_STATUSES = ("active", "dropped")
VALID_SOURCE_TIERS = (1, 2, 3)
VALID_TASK_KINDS = ("feature", "bugfix", "refactor", "spike", "test", "benchmark")
VALID_PROBE_KINDS = ("stress", "boundary", "property", "concurrency", "numerical", "fault")
VALID_DIMENSION_TIERS = ("strong", "standard", "weak", "unknown")
VALID_MILESTONE_STATUSES = ("planned", "active", "closed", "dropped")
CLOSED_MILESTONE_STATUSES = {"closed"}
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
    "codebase_map.md",
    "handoff.md",
    "plan.md",
    "progress.md",
    "schedule.json",
}
PROTECTED_OUTPUT_FILENAMES = GC_CORE_FILES | {
    "runtime-guards.json",
    "runtime-guards.json.lock",
    "hook-errors.log",
    "python-path.txt",
    "verify-hooks-cache.json",
}
UPGRADEABLE_VARIANT_EVIDENCE = {"inferred_from_family", "unverified"}


def is_protected_output_path(out_path: Path) -> bool:
    """Return True if out_path targets a protected project document or runtime guard file."""
    if out_path.name.rstrip(". ").lower() in PROTECTED_OUTPUT_FILENAMES:
        return True
    try:
        return out_path.resolve().name.rstrip(". ").lower() in PROTECTED_OUTPUT_FILENAMES
    except OSError:
        return False


def utc_now() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def err_exit(msg: str) -> int:
    """Print an error message to stderr and return exit code 1."""
    print(f"Error: {msg}", file=sys.stderr)
    return 1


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
    if m.startswith("qwen"):
        return "qwen"
    if m.startswith("deepseek"):
        return "deepseek"
    return ""


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of file bytes."""
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            h.update(chunk)
    return h.hexdigest()


def extract_url_host(locator: str) -> str:
    """Extract lowercase hostname from an http:// or https:// URL, else empty string."""
    cleaned = str(locator or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    return (parsed.hostname or "").strip().lower().rstrip(".")


def host_matches_blocked(host: str, blocked_domains: list[str]) -> str | None:
    """Return matching blocked domain if host equals it or is a subdomain, else None."""
    clean_host = str(host or "").strip().lower().rstrip(".")
    if not clean_host or not isinstance(blocked_domains, list):
        return None
    for raw_dom in blocked_domains:
        dom = str(raw_dom or "").strip().lower().lstrip(".").rstrip(".")
        if dom and (clean_host == dom or clean_host.endswith("." + dom)):
            return dom
    return None


def resolve_model_dimensions(
    model_id: str, catalog_models: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Read structured model capability dimensions and vision flag from v4 catalog metadata."""
    result: dict[str, Any] = {
        "planning_and_precision": "unknown",
        "agentic_coding": "unknown",
        "critique_discipline": "unknown",
        "supports_vision": None,
    }
    mid = str(model_id or "").strip()
    if not mid or not isinstance(catalog_models, dict):
        return result
    entry = catalog_models.get(mid)
    if not isinstance(entry, dict):
        return result

    vis = entry.get("supports_vision")
    if isinstance(vis, bool):
        result["supports_vision"] = vis

    dims = entry.get("dimensions")
    if isinstance(dims, dict):
        for key in ("planning_and_precision", "agentic_coding", "critique_discipline"):
            val = str(dims.get(key) or "").strip().lower()
            if val in VALID_DIMENSION_TIERS:
                result[key] = val
    return result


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


def is_valid_resource_lock_name(name: str) -> bool:
    """Check host compute resource lock naming rules (1-32 chars, [A-Za-z0-9][A-Za-z0-9_-]{0,31})."""
    if not isinstance(name, str):
        return False
    return bool(RESOURCE_LOCK_NAME_RE.match(name))


def sanitize_filename_part(value: str) -> str:
    """Sanitize a string for safe use as part of a filename."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return cleaned or "item"


def is_milestone_closed(milestone: dict[str, Any]) -> bool:
    """Return True if a milestone is marked closed."""
    status = str(milestone.get("status", "")).lower()
    return status in CLOSED_MILESTONE_STATUSES or bool(milestone.get("closed"))


def is_milestone_dropped(milestone: dict[str, Any]) -> bool:
    """Return True if a milestone is marked dropped."""
    status = str(milestone.get("status", "")).lower()
    return status in DROPPED_MILESTONE_STATUSES


def is_task_inactive(task: dict[str, Any]) -> bool:
    """Return True if a task is replaced or cancelled."""
    return task.get("status") in INACTIVE_TASK_STATUSES


def append_replan_log(
    data: dict[str, Any],
    action: str,
    target: str,
    detail: str,
    reason: str,
) -> dict[str, Any]:
    """Append a structured plan change entry to replan_log."""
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
    """Update last_milestone_seq monotonically and record or update completion history."""
    seq_int = int(seq)
    data["last_milestone_seq"] = max(int(data.get("last_milestone_seq", 0)), seq_int)
    tasks = data.get("tasks", {})
    active_tasks = [t for t in tasks.values() if not is_task_inactive(t)]
    snapshot = {
        "seq": seq_int,
        "timestamp": utc_now(),
        "total_tasks": len(active_tasks),
        "done_tasks": sum(1 for t in active_tasks if t.get("status") == "done"),
    }
    history = data.setdefault("completion_history", [])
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
def file_lock(
    target_path: Path,
    timeout_sec: float = 60.0,
    *,
    timeout: float | None = None,
) -> Iterator[None]:
    """Acquire a cross-platform advisory lock using a sidecar <target>.lock file."""
    eff_timeout = float(timeout_sec if timeout is None else timeout)
    if eff_timeout < 0.0:
        raise ValueError("timeout_sec must be non-negative.")
    lock_path = (
        target_path
        if target_path.name.endswith(".lock")
        else target_path.parent / f"{target_path.name}.lock"
    )
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    acquired = False
    deadline = time.monotonic() + eff_timeout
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
                        f"Timed out waiting for lock on {target_path} after {eff_timeout:.2f}s."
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


_OBSOLETE_SCHEDULE_KEYS = (
    "profile",
    "raid",
    "burnup_history",
    "hygiene_rules",
    "hygiene_baseline",
    "code_baseline",
    "wip_author",
    "wip_review",
)
_OBSOLETE_CODE_RULES_KEYS = (
    "max_source_lines",
    "max_test_lines",
)
_OBSOLETE_CATALOG_ENTRY_KEYS = (
    "capability_tier",
    "best_roles",
    "avoid_roles",
    "context_durability",
    "recall_tier",
    "cost_tier",
)


def load_schedule(path: Path) -> dict[str, Any]:
    """Load and validate schema_version 4 schedule.json from disk."""
    if not path.exists():
        raise FileNotFoundError(f"State file not found: {path}")
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"State file must contain a JSON object: {path}")
    ver = data.get("schema_version")
    if isinstance(ver, bool) or ver != SCHEMA_VERSION:
        raise ValueError(
            f"Schedule '{path}' has unsupported schema_version '{ver}' (expected {SCHEMA_VERSION}). "
            f"Run 'pm_track.py check-schema -f {path.as_posix()}' and rewrite directly in schema_version {SCHEMA_VERSION} format."
        )
    obsolete = [k for k in _OBSOLETE_SCHEDULE_KEYS if k in data]
    if obsolete:
        raise ValueError(
            f"Schedule '{path}' contains obsolete top-level key(s): {', '.join(obsolete)}. "
            f"Run 'pm_track.py check-schema -f {path.as_posix()}' and rewrite directly in schema_version {SCHEMA_VERSION} format."
        )
    code_rules = data.get("code_rules")
    if isinstance(code_rules, dict):
        obsolete_rules = [k for k in _OBSOLETE_CODE_RULES_KEYS if k in code_rules]
        if obsolete_rules:
            raise ValueError(
                f"Schedule '{path}' code_rules contains obsolete key(s): {', '.join(obsolete_rules)}. "
                f"Run 'pm_track.py check-schema -f {path.as_posix()}' and rewrite directly in schema_version {SCHEMA_VERSION} format."
            )
    data.setdefault("replan_log", [])
    data.setdefault("vendor_cooldowns", {})
    data.setdefault("metrics", {})
    anchor_def: dict[str, Any] = {
        "locked": False,
        "provisional": False,
        "core_goal": "",
        "request_file": None,
        "request_sha256": None,
        "baseline_must": [],
        "goal_history": [],
        "locked_at": None,
        "updated_at": None,
    }
    anchor_val = data.setdefault("request_anchor", anchor_def)
    if isinstance(anchor_val, dict):
        for ak, av in anchor_def.items():
            anchor_val.setdefault(ak, av)
    data.setdefault("requirements", {})
    data.setdefault("sources", {})
    data.setdefault("blocked_domains", [])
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


def get_anchor_mirror_path(state_path: Path) -> Path:
    """Return the out-of-band anchor mirror path under <guards_dir>/anchors/."""
    digest = hashlib.sha256(state_path.resolve().as_posix().encode("utf-8")).hexdigest()[:16]
    return get_guards_path().parent / "anchors" / f"{digest}.json"


def get_resource_lock_path(lock_name: str) -> Path:
    """Return the machine-wide host compute lock file path under <guards_dir>/resource-locks/."""
    if not is_valid_resource_lock_name(lock_name):
        raise ValueError(
            f"Invalid resource lock name '{lock_name}': "
            "must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$."
        )
    return get_guards_path().parent / "resource-locks" / f"{lock_name}.lock"


def load_local_catalog_models(
    catalog_path: Path | None = None, strict: bool = False
) -> dict[str, Any]:
    """Read local v4 model-catalog.json models dict, rejecting older catalogs when strict."""
    target = catalog_path if catalog_path is not None else (get_guards_path().parent / "model-catalog.json")
    try:
        if not target.exists() or not target.is_file():
            return {}
        with target.open("r", encoding="utf-8") as handle:
            parsed = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise ValueError(f"Invalid catalog file '{target}': {exc}") from exc
        return {}

    if not isinstance(parsed, dict) or not isinstance(parsed.get("models"), dict):
        if strict:
            raise ValueError(
                f"Catalog '{target}' must be a JSON object with a 'models' object. "
                f"Run 'pm_track.py check-schema --catalog {target.as_posix()}'."
            )
        return {}

    ver = parsed.get("schema_version")
    if isinstance(ver, bool) or ver != SCHEMA_VERSION:
        if strict:
            raise ValueError(
                f"Catalog '{target}' has unsupported schema_version '{ver}' (expected {SCHEMA_VERSION}). "
                f"Run 'pm_track.py check-schema --catalog {target.as_posix()}' and rewrite in schema_version {SCHEMA_VERSION} format."
            )
        return {}

    models = parsed["models"]
    for mid, entry in models.items():
        if not isinstance(entry, dict):
            continue
        legacy_hits = [k for k in _OBSOLETE_CATALOG_ENTRY_KEYS if k in entry]
        if legacy_hits:
            if strict:
                raise ValueError(
                    f"Catalog '{target}' model '{mid}' contains obsolete key(s): {', '.join(legacy_hits)}. "
                    f"Run 'pm_track.py check-schema --catalog {target.as_posix()}' and rewrite in schema_version {SCHEMA_VERSION} format."
                )
            return {}
    return models


_PROGRESS_RENDERER: Callable[..., str] | None = None


def register_progress_renderer(fn: Callable[..., str]) -> None:
    """Register the PROGRESS.md renderer callback from the top render layer."""
    global _PROGRESS_RENDERER
    _PROGRESS_RENDERER = fn


def get_progress_renderer() -> Callable[..., str]:
    """Return the registered PROGRESS.md renderer callback."""
    if _PROGRESS_RENDERER is None:
        raise RuntimeError("Progress renderer is not registered.")
    return _PROGRESS_RENDERER


def _format_md_code(text: str) -> str:
    """Format text as a Markdown inline code span safe inside table cells."""
    escaped = text.replace("|", "\\|").replace("\n", " ").replace("\r", " ").strip()
    if "`" not in escaped:
        return f"`{escaped}`"
    max_run = max(len(m.group(0)) for m in re.finditer(r"`+", escaped))
    fence = "`" * (max_run + 1)
    pad = " " if (escaped.startswith("`") or escaped.endswith("`")) else ""
    return f"{fence}{pad}{escaped}{pad}{fence}"


def _remove_worker_isolated_sessions(
    data: dict[str, Any],
    worker_name: str,
    worker_dict: dict[str, Any] | None = None,
) -> bool:
    """Remove any isolated_sessions entries bound to worker_name."""
    sessions = data.get("isolated_sessions")
    if not isinstance(sessions, dict):
        return False
    conv_id = (
        str(worker_dict.get("conversation_id") or "").strip()
        if isinstance(worker_dict, dict)
        else ""
    )
    removed = False
    for key in list(sessions.keys()):
        entry = sessions.get(key)
        if (isinstance(entry, dict) and entry.get("worker") == worker_name) or (
            conv_id and key == conv_id
        ):
            sessions.pop(key, None)
            removed = True
    return removed


def _extract_project_vcs_and_paths(
    data: dict[str, Any],
) -> tuple[str, list[str], list[str]]:
    """Extract normalized VCS mode, frozen_paths, and denied_paths from schedule data."""
    raw_vcs = str(data.get("vcs") or "git").strip().lower()
    vcs = raw_vcs if raw_vcs in VALID_VCS_MODES else "git"
    raw_frozen = data.get("frozen_paths")
    frozen_paths = (
        [str(p).strip() for p in raw_frozen if isinstance(p, str) and str(p).strip()]
        if isinstance(raw_frozen, list)
        else []
    )
    raw_denied = data.get("denied_paths")
    denied_paths = (
        [str(p).strip() for p in raw_denied if isinstance(p, str) and str(p).strip()]
        if isinstance(raw_denied, list)
        else []
    )
    return vcs, frozen_paths, denied_paths


def _build_worker_guards(state_path: Path, data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build per-active-worker guard records for runtime-guards.json."""
    workers = data.get("workers")
    if not isinstance(workers, dict):
        return {}
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    dropped_ms = {
        mid for mid, ms in milestones.items() if isinstance(ms, dict) and is_milestone_dropped(ms)
    }
    repo_dir = str(data.get("repo_dir") or "").strip()
    default_artifact_dir = state_path.resolve().parent.as_posix()
    vcs, frozen_paths, raw_project_denied = _extract_project_vcs_and_paths(data)

    project_denied_resolved: list[str] = []
    for dp in raw_project_denied:
        try:
            dp_path = Path(dp)
            if dp_path.is_absolute():
                resolved_dp = dp_path.resolve().as_posix()
            elif repo_dir:
                resolved_dp = (Path(repo_dir) / dp_path).resolve().as_posix()
            else:
                resolved_dp = dp
        except OSError:
            resolved_dp = dp
        if resolved_dp and resolved_dp not in project_denied_resolved:
            project_denied_resolved.append(resolved_dp)

    scopes_by_worker: dict[str, set[str]] = {}
    tasks_by_worker: dict[str, set[str]] = {}
    for tid, task in tasks.items():
        if not isinstance(task, dict):
            continue
        if task.get("status") == "done" or is_task_inactive(task):
            continue
        if task.get("milestone") in dropped_ms:
            continue
        owner = str(task.get("owner_worker") or "").strip()
        if not owner:
            continue
        tasks_by_worker.setdefault(owner, set()).add(str(tid))
        bucket = scopes_by_worker.setdefault(owner, set())
        for raw_file in task.get("files", []):
            norm = normalize_path(str(raw_file))
            if norm:
                bucket.add(norm)

    worker_guards: dict[str, dict[str, Any]] = {}
    for wname in sorted(workers):
        worker = workers[wname]
        if not isinstance(worker, dict) or worker.get("status") != "active":
            continue
        raw_art = str(worker.get("artifact_dir") or "").strip()
        if raw_art:
            try:
                art_dir = Path(raw_art).resolve().as_posix()
            except OSError:
                art_dir = raw_art.replace("\\", "/")
        else:
            art_dir = default_artifact_dir
        raw_reads = worker.get("allowed_read_paths")
        raw_writes = worker.get("allowed_write_paths")
        raw_worker_denied = worker.get("denied_read_paths")
        merged_denied: list[str] = []
        seen_denied: set[str] = set()
        for dp_item in project_denied_resolved:
            if dp_item not in seen_denied:
                seen_denied.add(dp_item)
                merged_denied.append(dp_item)
        if isinstance(raw_worker_denied, list):
            for wp in raw_worker_denied:
                if isinstance(wp, str) and wp.strip():
                    cleaned_wp = wp.strip()
                    if cleaned_wp not in seen_denied:
                        seen_denied.add(cleaned_wp)
                        merged_denied.append(cleaned_wp)
        wkey = str(wname)
        merged_tasks: set[str] = set(tasks_by_worker.get(wkey, set()))
        raw_assigned = worker.get("assigned_tasks")
        if isinstance(raw_assigned, list):
            for raw_tid in raw_assigned:
                if isinstance(raw_tid, str) and raw_tid.strip():
                    merged_tasks.add(raw_tid.strip())
        worker_guards[wkey] = {
            "worker_name": wkey,
            "conversation_id": str(worker.get("conversation_id") or "").strip(),
            "role": str(worker.get("role") or "").strip(),
            "tier": int(worker.get("tier", 1)),
            "parent": str(worker.get("parent") or "").strip(),
            "model": str(worker.get("model") or "").strip(),
            "workspace": str(worker.get("workspace") or "").strip(),
            "repo_dir": repo_dir,
            "artifact_dir": art_dir,
            "vcs": vcs,
            "frozen_paths": list(frozen_paths),
            "assigned_tasks": sorted(merged_tasks),
            "allowed_write_scopes": sorted(scopes_by_worker.get(wkey, set())),
            "allowed_read_paths": [str(p) for p in raw_reads if isinstance(p, str) and p.strip()]
            if isinstance(raw_reads, list)
            else [],
            "allowed_write_paths": [str(p) for p in raw_writes if isinstance(p, str) and p.strip()]
            if isinstance(raw_writes, list)
            else [],
            "denied_read_paths": merged_denied,
            "isolated_review": bool(worker.get("isolated_review", False)),
        }
    return worker_guards


def _collect_active_task_owner_state(
    data: dict[str, Any],
) -> tuple[dict[str, str], list[str]]:
    """Collect active non-done task_owners mapping and sorted in_progress_owners list."""
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    dropped_ms = {
        mid for mid, ms in milestones.items() if isinstance(ms, dict) and is_milestone_dropped(ms)
    }
    task_owners: dict[str, str] = {}
    in_progress_set: set[str] = set()
    for tid in sorted(tasks):
        task = tasks[tid]
        if not isinstance(task, dict):
            continue
        if task.get("status") == "done" or is_task_inactive(task):
            continue
        if task.get("milestone") in dropped_ms:
            continue
        owner = str(task.get("owner_worker") or "").strip()
        if not owner:
            continue
        task_owners[str(tid)] = owner
        if task.get("status") == "in_progress":
            in_progress_set.add(owner)
    return task_owners, sorted(in_progress_set)


def sync_runtime_guards(state_path: Path, data: dict[str, Any]) -> None:
    """Synchronize cooldowns, pause window, isolated sessions, and worker guards."""
    guards_path = get_guards_path()
    state_key = state_path.resolve().as_posix()
    with file_lock(guards_path):
        guards_data: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "schedules": {}}
        if guards_path.exists() and guards_path.is_file():
            try:
                with guards_path.open("r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                loaded_ver = loaded.get("schema_version") if isinstance(loaded, dict) else None
                if (
                    isinstance(loaded, dict)
                    and not isinstance(loaded_ver, bool)
                    and loaded_ver == SCHEMA_VERSION
                    and isinstance(loaded.get("schedules"), dict)
                ):
                    guards_data = {
                        "schema_version": SCHEMA_VERSION,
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
        raw_paused_reason = data.get("paused_reason")
        paused_reason = str(raw_paused_reason).strip() if raw_paused_reason else None
        raw_isolated = data.get("isolated_sessions")
        isolated_sessions = dict(raw_isolated) if isinstance(raw_isolated, dict) else {}
        worker_guards = _build_worker_guards(state_path, data)
        milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
        all_milestones_terminal = bool(milestones) and all(
            isinstance(ms, dict) and (is_milestone_closed(ms) or is_milestone_dropped(ms))
            for ms in milestones.values()
        )
        all_runtime_empty = (
            not vendor_cooldowns
            and not paused_until
            and not isolated_sessions
            and not worker_guards
        )

        if not state_path.exists() or (all_milestones_terminal and all_runtime_empty):
            schedules.pop(state_key, None)
        else:
            vcs, frozen_paths, denied_paths = _extract_project_vcs_and_paths(data)
            task_owners, in_progress_owners = _collect_active_task_owner_state(data)
            raw_tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
            escalated_tasks = {
                str(tid): str(t.get("milestone") or "").strip()
                for tid, t in sorted(raw_tasks.items())
                if isinstance(t, dict)
                and not is_task_inactive(t)
                and t.get("awaiting_user_decision") is True
            }
            anchor = data.get("request_anchor")
            request_locked = bool(anchor.get("locked", False)) if isinstance(anchor, dict) else False
            schedule_entry: dict[str, Any] = {
                "initialized": True,
                "request_locked": request_locked,
                "updated_at": utc_now(),
                "repo_dir": str(data.get("repo_dir") or "").strip(),
                "vcs": vcs,
                "frozen_paths": frozen_paths,
                "denied_paths": denied_paths,
                "task_owners": task_owners,
                "in_progress_owners": in_progress_owners,
                "escalated_tasks": escalated_tasks,
                "vendor_cooldowns": vendor_cooldowns,
                "paused_until": paused_until,
                "paused_reason": paused_reason,
                "isolated_sessions": isolated_sessions,
                "worker_guards": worker_guards,
            }
            schedules[state_key] = schedule_entry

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


def emit_jit_hints(
    data: dict[str, Any],
    context: str | None = None,
    max_lines: int = 4,
    stream: Any = None,
) -> list[str]:
    """Print up to max_lines actionable 'Next: ' hints when state triggers fire."""
    if not isinstance(data, dict) or max_lines <= 0:
        return []
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}

    dropped_ms = {
        mid for mid, ms in milestones.items() if isinstance(ms, dict) and is_milestone_dropped(ms)
    }
    hints: list[str] = []

    # Trigger 0: Challenger-verified requirement-vs-reality conflict awaiting user decision
    esc_tids = sorted(
        tid
        for tid, t in tasks.items()
        if isinstance(t, dict)
        and not is_task_inactive(t)
        and t.get("milestone") not in dropped_ms
        and t.get("awaiting_user_decision") is True
    )
    esc_set = set(esc_tids)
    if esc_tids:
        hints.append(
            f"Next: Task(s) {', '.join(esc_tids)} hit a challenger-verified requirement-vs-reality conflict; "
            "stop workarounds and present the reproduced evidence and options directly to the user."
        )

    # Trigger 1: Any non-inactive task needs an architecture challenge (excluding escalated tasks)
    challenge_tids = sorted(
        tid
        for tid, t in tasks.items()
        if isinstance(t, dict)
        and tid not in esc_set
        and not is_task_inactive(t)
        and t.get("milestone") not in dropped_ms
        and t.get("needs_arch_challenge") is True
    )
    challenge_set = set(challenge_tids)
    if challenge_tids:
        hints.append(
            f"Next: Spawn a fresh read-only challenger for {', '.join(challenge_tids)} and run resolve-challenge."
        )

    # Trigger 1b: Blocked tasks not already covered by Trigger 0 or Trigger 1
    blocked_tids = sorted(
        tid
        for tid, t in tasks.items()
        if isinstance(t, dict)
        and tid not in esc_set
        and tid not in challenge_set
        and not is_task_inactive(t)
        and t.get("milestone") not in dropped_ms
        and t.get("status") == "blocked"
    )
    if blocked_tids:
        hints.append(
            f"Next: Task(s) {', '.join(blocked_tids)} hit a blocker; treat the plan as a hypothesis "
            "and replan (update-task, add-task, cancel-task, drop-milestone, or spawn challenger) "
            "instead of forcing the original brief."
        )

    # Trigger 2: Open user-check milestone has all tasks done and intent_confirmed == False
    ready_user_check_ms: list[str] = []
    for mid in sorted(milestones):
        ms = milestones[mid]
        if (
            not isinstance(ms, dict)
            or is_milestone_closed(ms)
            or is_milestone_dropped(ms)
            or ms.get("needs_user_check") is not True
            or ms.get("intent_confirmed") is True
        ):
            continue
        ms_tasks = [
            t
            for t in tasks.values()
            if isinstance(t, dict) and t.get("milestone") == mid and not is_task_inactive(t)
        ]
        if ms_tasks and all(t.get("status") == "done" for t in ms_tasks):
            ready_user_check_ms.append(mid)
    if ready_user_check_ms:
        hints.append(
            f"Next: Pause for user confirmation on {', '.join(ready_user_check_ms)} and run confirm-intent."
        )

    # Trigger 2b: Wave-boundary rolling-wave trigger on close-milestone / close-wave
    if context in ("close-milestone", "close-wave"):
        open_mids = sorted(
            mid
            for mid, ms in milestones.items()
            if isinstance(ms, dict)
            and not is_milestone_closed(ms)
            and not is_milestone_dropped(ms)
        )
        if open_mids:
            hints.append(
                f"Next: Re-evaluate open milestone(s) {', '.join(open_mids)} against findings from this wave "
                "(apply-plan, update-task, cancel-task, or drop-milestone) before detailing or activating the next wave."
            )

    # Trigger 3: Done task whose owner_worker is still active with zero remaining non-done tasks
    done_owners = {
        str(t.get("owner_worker") or "").strip()
        for t in tasks.values()
        if isinstance(t, dict)
        and t.get("status") == "done"
        and str(t.get("owner_worker") or "").strip()
    }
    busy_owners = {
        str(t.get("owner_worker") or "").strip()
        for t in tasks.values()
        if isinstance(t, dict)
        and t.get("status") != "done"
        and not is_task_inactive(t)
        and t.get("milestone") not in dropped_ms
        and str(t.get("owner_worker") or "").strip()
    }
    idle_workers = sorted(
        wname
        for wname in done_owners
        if wname not in busy_owners
        and wname != "monitor"
        and isinstance(workers.get(wname), dict)
        and workers[wname].get("status") == "active"
    )
    if idle_workers:
        hints.append(
            f"Next: Kill idle worker(s) {', '.join(idle_workers)} and run gc."
        )

    # Trigger 4: Latest check-code mass shows net growth with unreferenced symbols or duplicate clusters
    code_rules = data.get("code_rules") if isinstance(data.get("code_rules"), dict) else {}
    last_mass = code_rules.get("last_repo_mass") if isinstance(code_rules.get("last_repo_mass"), dict) else {}
    net_delta = last_mass.get("net_delta") if isinstance(last_mass.get("net_delta"), dict) else {}
    grew = (
        int(net_delta.get("source_lines", 0)) > 0
        or int(net_delta.get("source_files", 0)) > 0
    )
    has_clutter = (
        int(last_mass.get("unreferenced_symbols_count", 0)) > 0
        or int(last_mass.get("duplicate_blocks_count", 0)) > 0
    )
    if grew and has_clutter:
        hints.append(
            "Next: Clean up unreferenced symbols or duplicate blocks before adding more files."
        )

    emitted = hints[: int(max_lines)]
    out_stream = sys.stdout if stream is None else stream
    for line in emitted:
        print(line, file=out_stream)
    return emitted
