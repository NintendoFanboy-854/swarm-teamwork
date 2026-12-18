"""Storage, advisory locking, schema_version 5 constants, and path helpers for pm_track."""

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


SCHEMA_VERSION = 5
WORKER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
RESOURCE_LOCK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_ISO_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_DURATION_RE = re.compile(r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$", re.IGNORECASE)
RESERVED_WORKER_NAMES = frozenset({"all", "coordinator"})
VALID_LOCALES = ("en", "zh-CN")
VALID_TASK_STATUSES = (
    "todo",
    "in_progress",
    "in_review",
    "done",
    "blocked",
    "replaced",
    "cancelled",
)
INACTIVE_TASK_STATUSES = frozenset({"replaced", "cancelled"})
VALID_WORKSPACES = ("inherit", "share", "branch")
VALID_VCS_MODES = ("git", "fs", "none")
VALID_INTEGRITY_MODES = ("development", "demo", "benchmark")
VALID_ISSUE_KINDS = ("risk", "assumption", "issue", "dependency", "dead_end")
VALID_REQ_KINDS = ("must", "optional", "wont")
VALID_REQ_STATUSES = ("active", "dropped")
VALID_SOURCE_TIERS = (1, 2, 3)
VALID_TASK_KINDS = ("feature", "bugfix", "refactor", "spike", "test", "benchmark")
VALID_PROBE_KINDS = ("stress", "boundary", "property", "concurrency", "numerical", "fault")
VALID_DIMENSION_TIERS = ("strong", "standard", "weak", "unknown")
VALID_MILESTONE_STATUSES = ("planned", "active", "closed", "dropped")
CLOSED_MILESTONE_STATUSES = frozenset({"closed"})
DROPPED_MILESTONE_STATUSES = frozenset({"dropped"})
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
GC_CORE_FILES = frozenset({
    "request.md",
    "decisions.md",
    "contracts.md",
    "codebase_map.md",
    "handoff.md",
    "plan.md",
    "progress.md",
    "schedule.json",
})
PROTECTED_OUTPUT_FILENAMES = GC_CORE_FILES | frozenset({
    "runtime-guards.json",
    "runtime-guards.json.lock",
    "hook-errors.log",
    "python-path.txt",
    "verify-hooks-cache.json",
})
UPGRADEABLE_VARIANT_EVIDENCE = frozenset({"inferred_from_family", "unverified"})


def is_exact_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_epoch(raw_ts: Any) -> float | None:
    if not isinstance(raw_ts, str) or not (cleaned := raw_ts.strip()):
        return None
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)).timestamp()


def err_exit(msg: str) -> int:
    clean = str(msg).replace("\x21", ".").replace("\u2014", "-")
    print(f"Error: {clean}", file=sys.stderr)
    return 1


def is_protected_output_path(out_path: Path) -> bool:
    if out_path.name.rstrip(". ").lower() in PROTECTED_OUTPUT_FILENAMES:
        return True
    try:
        return out_path.resolve().name.rstrip(". ").lower() in PROTECTED_OUTPUT_FILENAMES
    except OSError:
        return False


def normalize_path(raw_path: str) -> str:
    cleaned = str(raw_path or "").strip().replace("\\", "/")
    if not cleaned:
        return ""
    normalized = posixpath.normpath(cleaned)
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return "" if normalized == "." else normalized


def is_safe_repo_relpath(path_str: str) -> bool:
    norm = normalize_path(path_str)
    if not norm or norm.startswith("/") or _WINDOWS_DRIVE_RE.match(norm):
        return False
    return norm != ".." and not norm.startswith("../")


def is_glob_pattern(scope: str) -> bool:
    norm = normalize_path(scope)
    return any(ch in norm for ch in ("*", "?", "["))


def _segment_has_wildcard(seg: str) -> bool:
    return any(ch in seg for ch in ("*", "?", "["))


def _glob_segment_to_regex(seg: str) -> re.Pattern[str]:
    out: list[str] = ["^"]
    i, n = 0, len(seg)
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
            if j < n and seg[j] in ("\x21", "^"):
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
                if inner.startswith("\x21"):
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
    p = normalize_path(file_path)
    s = normalize_path(scope)
    if not p or not s:
        return False
    if not is_glob_pattern(s):
        return p == s or p.startswith(f"{s}/")
    p_segs = p.split("/")
    s_segs = s.split("/")
    p_len = len(p_segs)
    dp = [False] * (p_len + 1)
    dp[0] = True
    for s_seg in s_segs:
        next_dp = [False] * (p_len + 1)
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


def _plain_overlaps_glob(plain: str, glob_scope: str) -> bool:
    if path_matches_scope(plain, glob_scope):
        return True
    p_segs, g_segs = plain.split("/"), glob_scope.split("/")
    if "**" in g_segs:
        dd_idx = g_segs.index("**")
        return all(_glob_segment_to_regex(g_segs[i]).match(p_segs[i]) for i in range(min(len(p_segs), dd_idx)))
    if len(g_segs) <= len(p_segs):
        return False
    return all(_glob_segment_to_regex(g_segs[i]).match(p_seg) for i, p_seg in enumerate(p_segs))


def scopes_overlap(scope_a: str, scope_b: str) -> bool:
    a, b = normalize_path(scope_a), normalize_path(scope_b)
    if not a or not b:
        return False
    a_glob, b_glob = is_glob_pattern(a), is_glob_pattern(b)
    if not a_glob and not b_glob:
        return a == b or a.startswith(f"{b}/") or b.startswith(f"{a}/")
    if not a_glob and b_glob:
        return _plain_overlaps_glob(a, b)
    if a_glob and not b_glob:
        return _plain_overlaps_glob(b, a)
    segs_a, segs_b = a.split("/"), b.split("/")
    p1 = "/".join(seg for seg in segs_a[: next((i for i, s in enumerate(segs_a) if _segment_has_wildcard(s)), len(segs_a))])
    p2 = "/".join(seg for seg in segs_b[: next((i for i, s in enumerate(segs_b) if _segment_has_wildcard(s)), len(segs_b))])
    if p1 and p2 and p1 != p2 and not p1.startswith(f"{p2}/") and not p2.startswith(f"{p1}/"):
        return False
    if "**" not in segs_a and "**" not in segs_b and len(segs_a) != len(segs_b):
        return False
    return True


def infer_model_vendor(model_id: str, catalog_models: dict[str, Any] | None = None) -> str:
    mid = str(model_id or "").strip()
    if not mid:
        return ""
    if isinstance(catalog_models, dict):
        entry = catalog_models.get(mid)
        if isinstance(entry, dict):
            vendor = str(entry.get("vendor") or "").strip().lower()
            if vendor and vendor != "unknown":
                return vendor
    low = mid.lower()
    if low.startswith("claude"):
        return "anthropic"
    if low.startswith("gemini"):
        return "google"
    if low.startswith(("gpt-", "gpt4", "gpt5", "o1", "o3", "o4", "codex")):
        return "openai"
    if low.startswith("qwen"):
        return "qwen"
    if low.startswith("deepseek"):
        return "deepseek"
    return ""


def resolve_model_dimensions(model_id: str, catalog_models: dict[str, Any] | None = None) -> dict[str, Any]:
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
    if isinstance(entry.get("supports_vision"), bool):
        result["supports_vision"] = entry["supports_vision"]
    dims = entry.get("dimensions")
    if isinstance(dims, dict):
        for key in ("planning_and_precision", "agentic_coding", "critique_discipline"):
            val = str(dims.get(key) or "").strip().lower()
            if val in VALID_DIMENSION_TIERS:
                result[key] = val
    return result


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            h.update(chunk)
    return h.hexdigest()


def extract_url_host(locator: str) -> str:
    cleaned = str(locator or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    return (parsed.hostname or "").strip().lower().rstrip(".")


def host_matches_blocked(host: str, blocked_domains: list[str]) -> str | None:
    clean_host = str(host or "").strip().lower().rstrip(".")
    if not clean_host or not isinstance(blocked_domains, list):
        return None
    for raw_dom in blocked_domains:
        dom = str(raw_dom or "").strip().lower().lstrip(".").rstrip(".")
        if dom and (clean_host == dom or clean_host.endswith("." + dom)):
            return dom
    return None


def parse_blocked_domains(raw: str | list[str] | None) -> list[str]:
    if not raw:
        return []
    items = raw if isinstance(raw, list) else str(raw).split(",")
    out: list[str] = []
    seen: set[str] = set()
    for part in items:
        dom = str(part).strip().lower().lstrip(".").rstrip(".")
        if dom and dom not in seen:
            seen.add(dom)
            out.append(dom)
    return out


def parse_cooldown_expiry(until_str: str, now_dt: datetime | None = None) -> str | None:
    raw = str(until_str or "").strip()
    if not raw:
        return None
    if _ISO_UTC_RE.match(raw):
        try:
            parsed = datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return None
    dur_match = _DURATION_RE.match(raw)
    if dur_match and any(dur_match.groups()):
        days, hours, minutes, seconds = (int(g or 0) for g in dur_match.groups())
        base = now_dt if now_dt is not None else datetime.now(timezone.utc)
        base = base.replace(tzinfo=timezone.utc) if base.tzinfo is None else base.astimezone(timezone.utc)
        target = base + timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        return target.strftime("%Y-%m-%dT%H:%M:%SZ")
    iso_candidate = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed_iso = datetime.fromisoformat(iso_candidate)
    except ValueError:
        return None
    parsed_iso = parsed_iso.replace(tzinfo=timezone.utc) if parsed_iso.tzinfo is None else parsed_iso.astimezone(timezone.utc)
    return parsed_iso.strftime("%Y-%m-%dT%H:%M:%SZ")


def is_cooldown_active(cd_entry: dict[str, Any], now_iso: str | None = None) -> bool:
    if not isinstance(cd_entry, dict):
        return False
    now_val = now_iso or utc_now()
    for key in ("expires_at", "until"):
        val = str(cd_entry.get(key) or "").strip()
        if _ISO_UTC_RE.match(val):
            return val > now_val
    return bool(str(cd_entry.get("until") or "").strip())


def parse_csv_list(raw: str | list[str] | None, normalize_paths: bool = False) -> list[str]:
    if not raw:
        return []
    parts = raw if isinstance(raw, list) else str(raw).split(",")
    result: list[str] = []
    seen: set[str] = set()
    for part in parts:
        item = normalize_path(str(part)) if normalize_paths else str(part).strip()
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def parse_path_list(raw: str | list[str] | None, *, base_dir: Path | None = None) -> list[str]:
    """Parse repeatable, JSON-array, or comma-separated paths while preserving existing filenames with commas."""
    if not raw:
        return []
    chunks: list[str] = []
    raw_items = raw if isinstance(raw, list) else [str(raw)]
    for item in raw_items:
        s = str(item or "").strip()
        if not s:
            continue
        if s.startswith("[") and s.endswith("]"):
            try:
                arr = json.loads(s)
                if isinstance(arr, list):
                    chunks.extend(str(x).strip() for x in arr if str(x).strip())
                    continue
            except json.JSONDecodeError:
                pass
        chunks.append(s)

    def _exists(cand_str: str) -> bool:
        p = Path(cand_str)
        if not p.is_absolute() and base_dir is not None:
            p = base_dir / p
        try:
            return p.exists()
        except OSError:
            return False

    result: list[str] = []
    seen: set[str] = set()
    for chunk in chunks:
        if "," not in chunk or _exists(chunk):
            if chunk not in seen:
                seen.add(chunk)
                result.append(chunk)
            continue
        segs = chunk.split(",")
        idx, n = 0, len(segs)
        while idx < n:
            matched_end: int | None = None
            for end in range(n, idx + 1, -1):
                joined = ",".join(segs[idx:end]).strip()
                if joined and _exists(joined):
                    matched_end = end
                    break
            if matched_end is not None:
                chosen = ",".join(segs[idx:matched_end]).strip()
                idx = matched_end
            else:
                chosen = segs[idx].strip()
                idx += 1
            if chosen and chosen not in seen:
                seen.add(chosen)
                result.append(chosen)
    return result


def is_valid_worker_name(name: str) -> bool:
    if not isinstance(name, str):
        return False
    if name in RESERVED_WORKER_NAMES or name.startswith("coordinator-"):
        return False
    return bool(WORKER_NAME_RE.match(name))


def is_valid_resource_lock_name(name: str) -> bool:
    return isinstance(name, str) and bool(RESOURCE_LOCK_NAME_RE.match(name))


def sanitize_filename_part(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip())
    return cleaned or "item"


def is_milestone_closed(milestone: dict[str, Any]) -> bool:
    status = str(milestone.get("status", "")).lower()
    return status in CLOSED_MILESTONE_STATUSES or bool(milestone.get("closed"))


def is_milestone_dropped(milestone: dict[str, Any]) -> bool:
    return str(milestone.get("status", "")).lower() in DROPPED_MILESTONE_STATUSES


def is_milestone_active(milestone: dict[str, Any]) -> bool:
    """Only 'active' milestones are executable; 'planned' milestones are not yet started."""
    return str(milestone.get("status", "")).lower() == "active" and not is_milestone_closed(milestone)


def is_task_inactive(task: dict[str, Any]) -> bool:
    return task.get("status") in INACTIVE_TASK_STATUSES


def is_unsafe_root_dir(path: Path) -> bool:
    resolved = path.resolve()
    return resolved == resolved.parent or len(resolved.parts) <= 1


def is_strictly_within(candidate: Path, parent_dir: Path) -> bool:
    try:
        rp, rc = parent_dir.resolve(), candidate.resolve()
    except OSError:
        return False
    return rc != rp and rc.is_relative_to(rp)


def format_md_code(text: str) -> str:
    escaped = str(text).replace("|", "\\|").replace("\n", " ").replace("\r", " ").strip()
    if "`" not in escaped:
        return f"`{escaped}`"
    max_run = max(len(m.group(0)) for m in re.finditer(r"`+", escaped))
    fence = "`" * (max_run + 1)
    pad = " " if (escaped.startswith("`") or escaped.endswith("`")) else ""
    return f"{fence}{pad}{escaped}{pad}{fence}"


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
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
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def file_lock(
    target_path: Path, timeout_sec: float = 60.0, *, timeout: float | None = None
) -> Iterator[None]:
    eff_timeout = float(timeout_sec if timeout is None else timeout)
    if eff_timeout < 0.0:
        raise ValueError("timeout_sec must be non-negative.")
    lock_path = target_path if target_path.name.endswith(".lock") else target_path.parent / f"{target_path.name}.lock"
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
                    retryable = exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK) or getattr(exc, "winerror", None) in (32, 33, 36, 167)
                else:
                    retryable = exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK)
                if not retryable:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Timed out waiting for lock on {target_path} after {eff_timeout:.2f}s.") from exc
                time.sleep(min(0.05, max(0.005, remaining)))
        yield
    finally:
        try:
            if acquired:
                with contextlib.suppress(OSError):
                    if sys.platform == "win32":
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def get_guards_path() -> Path:
    override = os.environ.get("SWARM_TEAMWORK_GUARDS_PATH", "").strip()
    return Path(override) if override else (Path.home() / ".gemini" / "config" / "swarm-teamwork" / "runtime-guards.json")


def get_resource_lock_path(lock_name: str) -> Path:
    if not is_valid_resource_lock_name(lock_name):
        raise ValueError(f"Invalid resource lock name '{lock_name}': must match ^[A-Za-z0-9][A-Za-z0-9_-]{{0,31}}$.")
    return get_guards_path().parent / "resource-locks" / f"{lock_name}.lock"


def load_local_catalog_models(catalog_path: Path | None = None, strict: bool = False) -> dict[str, Any]:
    target = catalog_path if catalog_path is not None else (get_guards_path().parent / "model-catalog.json")
    try:
        if not target.is_file():
            return {}
        parsed = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        if strict:
            raise ValueError(f"Invalid catalog file '{target}': {exc}") from exc
        return {}
    if not isinstance(parsed, dict) or not isinstance(parsed.get("models"), dict):
        if strict:
            raise ValueError(f"Catalog '{target}' must contain a JSON object with a 'models' object.")
        return {}
    ver = parsed.get("schema_version")
    if isinstance(ver, bool) or ver != SCHEMA_VERSION:
        if strict:
            raise ValueError(f"Catalog '{target}' has unsupported schema_version '{ver}' (expected {SCHEMA_VERSION}).")
        return {}
    return parsed["models"]


def default_request_anchor() -> dict[str, Any]:
    return {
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


def load_schedule(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"State file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"State file must contain a JSON object: {path}")
    ver = data.get("schema_version")
    if isinstance(ver, bool) or ver != SCHEMA_VERSION:
        raise ValueError(
            f"Schedule '{path}' has unsupported schema_version '{ver}' (expected {SCHEMA_VERSION}). "
            f"Initialize a clean schema_version {SCHEMA_VERSION} schedule via 'pm_track.py plan'."
        )
    data.setdefault("locale", "en")
    data.setdefault("code_roots", [])
    data.setdefault("frozen_paths", [])
    data.setdefault("frozen_baseline", {})
    data.setdefault("denied_paths", [])
    data.setdefault("replan_log", [])
    data.setdefault("vendor_cooldowns", {})
    data.setdefault("metrics", {})
    data.setdefault("requirements", {})
    data.setdefault("sources", {})
    data.setdefault("blocked_domains", [])
    anchor = data.setdefault("request_anchor", default_request_anchor())
    if isinstance(anchor, dict):
        for k, v in default_request_anchor().items():
            anchor.setdefault(k, v)
    return data


def save_schedule(path: Path, data: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=False) + "\n")


def sync_runtime_guards(state_path: Path, data: dict[str, Any]) -> None:
    """Persist only active schedule.json path pointers in runtime-guards.json (zero shadow worker copies)."""
    guards_path = get_guards_path()
    state_key = state_path.resolve().as_posix()
    with file_lock(guards_path):
        schedules: dict[str, Any] = {}
        if guards_path.is_file():
            try:
                loaded = json.loads(guards_path.read_text(encoding="utf-8"))
                if (
                    isinstance(loaded, dict)
                    and not isinstance(loaded.get("schema_version"), bool)
                    and loaded.get("schema_version") == SCHEMA_VERSION
                    and isinstance(loaded.get("schedules"), dict)
                ):
                    schedules = dict(loaded["schedules"])
            except (OSError, json.JSONDecodeError):
                schedules = {}

        for existing_key in list(schedules.keys()):
            if existing_key != state_key and not Path(existing_key).is_file():
                schedules.pop(existing_key, None)

        milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
        workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
        cooldowns = data.get("vendor_cooldowns") if isinstance(data.get("vendor_cooldowns"), dict) else {}
        now_iso = utc_now()
        has_active_worker = any(isinstance(w, dict) and w.get("status") == "active" for w in workers.values())
        has_active_cd = any(isinstance(cd, dict) and is_cooldown_active(cd, now_iso) for cd in cooldowns.values())
        all_ms_terminal = bool(milestones) and all(
            isinstance(ms, dict) and (is_milestone_closed(ms) or is_milestone_dropped(ms))
            for ms in milestones.values()
        )

        if not state_path.is_file() or (all_ms_terminal and not has_active_worker and not has_active_cd):
            schedules.pop(state_key, None)
        else:
            schedules[state_key] = {
                "repo_dir": str(data.get("repo_dir") or "").strip(),
                "artifact_dir": state_path.resolve().parent.as_posix(),
                "updated_at": now_iso,
            }

        atomic_write_text(
            guards_path,
            json.dumps({"schema_version": SCHEMA_VERSION, "schedules": schedules}, indent=2) + "\n",
        )


def append_replan_log(
    data: dict[str, Any], action: str, target: str, detail: str, reason: str
) -> dict[str, Any]:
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
    seq_int = int(seq)
    data["last_milestone_seq"] = max(int(data.get("last_milestone_seq", 0)), seq_int)
    tasks = data.get("tasks", {})
    active_tasks = [t for t in tasks.values() if isinstance(t, dict) and not is_task_inactive(t)]
    snapshot = {
        "seq": seq_int,
        "timestamp": utc_now(),
        "total_tasks": len(active_tasks),
        "done_tasks": sum(1 for t in active_tasks if t.get("status") == "done"),
    }
    history = data.setdefault("completion_history", [])
    if history and isinstance(history[-1], dict) and int(history[-1].get("seq", -1)) == seq_int:
        history[-1].update(snapshot)
        return history[-1]
    history.append(snapshot)
    return snapshot


def run_git_cmd(
    repo_dir: str | Path, git_args: list[str], ssh_host: str | None = None
) -> subprocess.CompletedProcess[bytes]:
    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        tokens = ["git", "-C", str(repo_dir).replace("\\", "/"), *git_args]
        cmd = ["ssh", "-o", "BatchMode=yes", host, " ".join(shlex.quote(t) for t in tokens)]
    else:
        cmd = ["git", "-C", str(repo_dir), *git_args]
    return subprocess.run(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
    )


_PROGRESS_RENDERER: Callable[..., str] | None = None


def register_progress_renderer(fn: Callable[..., str]) -> None:
    global _PROGRESS_RENDERER
    _PROGRESS_RENDERER = fn


def get_progress_renderer() -> Callable[..., str]:
    if _PROGRESS_RENDERER is None:
        raise RuntimeError("Progress renderer is not registered.")
    return _PROGRESS_RENDERER


def emit_jit_hints(
    data: dict[str, Any],
    context: str | None = None,
    max_lines: int = 4,
    stream: Any = None,
) -> list[str]:
    if not isinstance(data, dict) or max_lines <= 0:
        return []
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    dropped_ms = {mid for mid, ms in milestones.items() if isinstance(ms, dict) and is_milestone_dropped(ms)}
    hints: list[str] = []

    esc_tids = sorted(
        tid for tid, t in tasks.items()
        if isinstance(t, dict) and not is_task_inactive(t) and t.get("milestone") not in dropped_ms and t.get("awaiting_user_decision") is True
    )
    if esc_tids:
        hints.append(
            f"Next: Task(s) {', '.join(esc_tids)} hit a challenger-verified requirement-vs-reality conflict; "
            "stop workarounds and present reproduced evidence and options to the user."
        )
    esc_set = set(esc_tids)

    chal_tids = sorted(
        tid for tid, t in tasks.items()
        if isinstance(t, dict) and tid not in esc_set and not is_task_inactive(t) and t.get("milestone") not in dropped_ms and t.get("needs_arch_challenge") is True
    )
    if chal_tids:
        hints.append(
            f"Next: Spawn a fresh read-only challenger for {', '.join(chal_tids)} and run 'pm_track.py gate --challenger <w> --decision ...'."
        )
    chal_set = set(chal_tids)

    blocked_tids = sorted(
        tid for tid, t in tasks.items()
        if isinstance(t, dict) and tid not in esc_set and tid not in chal_set and not is_task_inactive(t) and t.get("milestone") not in dropped_ms and t.get("status") == "blocked"
    )
    if blocked_tids:
        hints.append(
            f"Next: Task(s) {', '.join(blocked_tids)} hit a blocker; revise hypotheses via 'pm_track.py plan' or spawn a challenger."
        )

    ready_uc = [
        mid for mid in sorted(milestones)
        if isinstance(ms := milestones[mid], dict)
        and not is_milestone_closed(ms)
        and not is_milestone_dropped(ms)
        and ms.get("needs_user_check") is True
        and not ms.get("intent_confirmed")
        and (ms_t := [t for t in tasks.values() if isinstance(t, dict) and t.get("milestone") == mid and not is_task_inactive(t)])
        and all(t.get("status") == "done" for t in ms_t)
    ]
    if ready_uc:
        hints.append(
            f"Next: Pause for user confirmation on {', '.join(ready_uc)} and record confirm_intent via 'pm_track.py plan'."
        )

    if context == "close-wave":
        open_mids = sorted(
            mid for mid, ms in milestones.items()
            if isinstance(ms, dict) and not is_milestone_closed(ms) and not is_milestone_dropped(ms)
        )
        if open_mids:
            hints.append(
                f"Next: Re-evaluate open milestone(s) {', '.join(open_mids)} against wave findings via 'pm_track.py plan' before activating the next wave."
            )

    if context in ("plan", "gate"):
        active_ms = {mid for mid, ms in milestones.items() if isinstance(ms, dict) and is_milestone_active(ms)}
        wip = data.get("wip_limits") if isinstance(data.get("wip_limits"), dict) else {}
        wip_a = int(wip.get("author", 3))
        in_prog = sum(
            1 for t in tasks.values()
            if isinstance(t, dict) and not is_task_inactive(t) and t.get("milestone") not in dropped_ms and t.get("status") == "in_progress"
        )
        slots = (wip_a - in_prog) if wip_a > 0 else 999
        if slots >= 2:
            ready_tids = sorted(
                tid for tid, t in tasks.items()
                if isinstance(t, dict)
                and t.get("milestone") in active_ms
                and t.get("status") == "todo"
                and all(
                    isinstance(tasks.get(d), dict) and (is_task_inactive(tasks[d]) or tasks[d].get("status") == "done")
                    for d in (t.get("deps") or [])
                )
            )
            if len(ready_tids) >= 2:
                batch = ready_tids[:slots]
                hints.append(
                    f"Next: {len(ready_tids)} independent task(s) are ready to swarm in parallel now ({', '.join(batch)}); "
                    "launch them in one batch within wip_limits."
                )

    done_owners = {str(t.get("owner_worker") or "").strip() for t in tasks.values() if isinstance(t, dict) and t.get("status") == "done" and str(t.get("owner_worker") or "").strip()}
    busy_owners = {
        str(t.get("owner_worker") or "").strip()
        for t in tasks.values()
        if isinstance(t, dict) and t.get("status") != "done" and not is_task_inactive(t) and t.get("milestone") not in dropped_ms and str(t.get("owner_worker") or "").strip()
    }
    idle_workers = sorted(
        w for w in done_owners
        if w not in busy_owners and not w.lower().startswith("monitor") and isinstance(workers.get(w), dict) and workers[w].get("status") == "active"
    )
    if idle_workers:
        hints.append(f"Next: Retire idle worker(s) {', '.join(idle_workers)} via 'pm_track.py spawn --worker ... --kill'.")

    emitted = hints[: int(max_lines)]
    out_stream = sys.stdout if stream is None else stream
    for line in emitted:
        print(line, file=out_stream)
    return emitted
