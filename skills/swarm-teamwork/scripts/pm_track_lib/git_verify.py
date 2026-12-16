"""Git diff/patch scope verification, code structure checks, reviews, and task completion."""

from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

from .code_checks import resolve_code_check_config, run_code_structure_check
from .cost_telemetry import refresh_schedule_cost_snapshots
from .snapshot_vcs import diff_task_snapshot, find_frozen_violations, get_task_snapshot_path
from .storage import (
    VALID_PROBE_KINDS, _remove_worker_isolated_sessions, append_replan_log, atomic_write_text,
    emit_jit_hints, err_exit as _err, file_lock, get_progress_renderer, get_resource_lock_path,
    is_milestone_dropped, is_task_inactive, is_valid_resource_lock_name,
    load_schedule, normalize_path, path_matches_scope, record_seq_snapshot, run_git_cmd,
    sanitize_filename_part, save_schedule, sync_runtime_guards, utc_now,
)
from .validation import (
    check_anchor_mirror, check_author_reuse_transition, check_task_done_requirements,
    evaluate_metrics, find_reviewer_other_lenses_on_task, find_reviewer_other_tasks,
    parse_metrics_input,
)

_HUNK_HEADER_RE = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_GIT_C_ESCAPES: dict[int, int] = {
    ord("a"): 0x07, ord("b"): 0x08, ord("t"): 0x09, ord("n"): 0x0A,
    ord("v"): 0x0B, ord("f"): 0x0C, ord("r"): 0x0D, ord('"'): 0x22, ord("\\"): 0x5C,
}
_VACUOUS_PROBE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bran\s+0\s+tests?\b", re.IGNORECASE),
    re.compile(r"\bcollected\s+0\s+items?\b", re.IGNORECASE),
    re.compile(r"\b0\s+passed\b", re.IGNORECASE),
    re.compile(r"\bno\s+tests?\s+ran\b", re.IGNORECASE),
    re.compile(r"\b0\s+test\s+cases?\b", re.IGNORECASE),
    re.compile(r"\brunning\s+0\s+tests\b", re.IGNORECASE),
    re.compile(r"\[no\s+test\s+files\]", re.IGNORECASE),
    re.compile(r"\bno\s+tests\s+were\s+found\b", re.IGNORECASE),
    re.compile(r"\btests:\s+0\s+total\b", re.IGNORECASE),
)
_SKIPPED_ONLY_PATTERN = re.compile(r"\b[1-9]\d*\s+skipped\b", re.IGNORECASE)
_POSITIVE_PROBE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bran\s+[1-9]\d*\s+tests?\b", re.IGNORECASE),
    re.compile(r"\b[1-9]\d*\s+passed\b", re.IGNORECASE),
    re.compile(r"\b[1-9]\d*\s+test\s+cases?\s+(?:passed|executed|ran)\b", re.IGNORECASE),
    re.compile(r"\bpassed\s*[:=]\s*[1-9]\d*\b", re.IGNORECASE),
    re.compile(r"\btest\s+result:\s+ok\.\s+[1-9]\d*\s+passed\b", re.IGNORECASE),
    re.compile(r"\b100%\s+tests\s+passed,\s+0\s+tests\s+failed\s+out\s+of\s+[1-9]\d*\b", re.IGNORECASE),
    re.compile(r"(?:^|\n)ok\s+\S+"),
)


def detect_vacuous_probe_output(log_text: str) -> str | None:
    """Return matched vacuous zero-test pattern if no positive executed test count overrides it."""
    if not log_text:
        return None
    cleaned = log_text
    matched_vacuous: str | None = None
    for pat in _VACUOUS_PROBE_PATTERNS:
        m = pat.search(cleaned)
        if m is not None:
            matched_vacuous = m.group(0)
            break
    if matched_vacuous is None:
        if _SKIPPED_ONLY_PATTERN.search(cleaned) is not None:
            if not any(pos_pat.search(cleaned) is not None for pos_pat in _POSITIVE_PROBE_PATTERNS):
                return "all-skipped test output with zero passing assertions"
        return None
    for pos_pat in _POSITIVE_PROBE_PATTERNS:
        if pos_pat.search(cleaned) is not None:
            return None
    return matched_vacuous


def _unquote_git_path(raw: bytes) -> str:
    """Decode a raw or Git C-quoted path token into a UTF-8 string."""
    if not (len(raw) >= 2 and raw.startswith(b'"') and raw.endswith(b'"')):
        return raw.decode("utf-8", errors="replace")
    inner, out, i, n = raw[1:-1], bytearray(), 0, len(raw) - 2
    while i < n:
        b = inner[i]
        if b == ord("\\") and i + 1 < n:
            nxt = inner[i + 1]
            if nxt in _GIT_C_ESCAPES:
                out.append(_GIT_C_ESCAPES[nxt])
                i += 2
            elif ord("0") <= nxt <= ord("7"):
                j = i + 1
                while j < min(i + 4, n) and ord("0") <= inner[j] <= ord("7"):
                    j += 1
                out.append(int(inner[i + 1 : j], 8) & 0xFF)
                i = j
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(b)
            i += 1
    return out.decode("utf-8", errors="replace")


def _extract_unified_header_path(raw: bytes, strip_prefix: str) -> str | None:
    """Extract and unquote the path from a unified diff '--- ' or '+++ ' header value."""
    if not raw:
        return None
    if raw.startswith(b'"'):
        i, end_idx = 1, len(raw)
        while i < len(raw):
            if raw[i] == ord("\\"):
                i += 2
                continue
            if raw[i] == ord('"'):
                end_idx = i + 1
                break
            i += 1
        token = raw[:end_idx]
    else:
        token = raw.split(b"\t", 1)[0]
    decoded = _unquote_git_path(token)
    if not decoded or decoded == "/dev/null":
        return None
    if decoded.startswith(strip_prefix):
        decoded = decoded[len(strip_prefix) :]
    return decoded or None


def _parse_patch_header_paths(raw: bytes) -> list[str]:
    """Extract rename/copy and unified diff header paths from a patch file."""
    paths: list[str] = []
    lines = [line.rstrip(b"\r") for line in raw.split(b"\n")]
    in_git_header, old_rem, new_rem, idx, total = False, 0, 0, 0, len(lines)
    while idx < total:
        line = lines[idx]
        if old_rem > 0 or new_rem > 0:
            if line.startswith(b" ") or line == b"":
                old_rem, new_rem = max(0, old_rem - 1), max(0, new_rem - 1)
                idx += 1
                continue
            if line.startswith(b"-"):
                old_rem = max(0, old_rem - 1)
                idx += 1
                continue
            if line.startswith(b"+"):
                new_rem = max(0, new_rem - 1)
                idx += 1
                continue
            if line.startswith(b"\\"):
                idx += 1
                continue
            old_rem = new_rem = 0

        hunk = _HUNK_HEADER_RE.match(line)
        if hunk:
            old_rem = int(hunk.group(2)) if hunk.group(2) is not None else 1
            new_rem = int(hunk.group(4)) if hunk.group(4) is not None else 1
            in_git_header = False
        elif line.startswith(b"diff --git "):
            in_git_header = True
        elif line == b"GIT binary patch":
            in_git_header = False
        elif in_git_header and any(
            line.startswith(p) for p in (b"rename from ", b"rename to ", b"copy from ", b"copy to ")
        ):
            for prefix in (b"rename from ", b"rename to ", b"copy from ", b"copy to "):
                if line.startswith(prefix):
                    extracted = _unquote_git_path(line[len(prefix) :])
                    if extracted:
                        paths.append(extracted)
                    break
        elif line.startswith(b"--- ") and idx + 1 < total and lines[idx + 1].startswith(b"+++ "):
            old_path = _extract_unified_header_path(line[4:], "a/")
            new_path = _extract_unified_header_path(lines[idx + 1][4:], "b/")
            if old_path:
                paths.append(old_path)
            if new_path:
                paths.append(new_path)
            idx += 2
            continue
        idx += 1
    return paths


def _parse_git_numstat_z(raw: bytes) -> list[str]:
    """Parse NUL-delimited output of 'git apply --numstat -z' into file paths."""
    paths: list[str] = []
    tokens, idx = raw.split(b"\x00"), 0
    while idx < len(tokens):
        tok = tokens[idx]
        parts = tok.split(b"\t", 2) if tok else []
        if len(parts) < 3:
            idx += 1
            continue
        if parts[2] == b"":
            for offset in (1, 2):
                if idx + offset < len(tokens) and tokens[idx + offset]:
                    paths.append(tokens[idx + offset].decode("utf-8", errors="replace"))
            idx += 3
        else:
            paths.append(parts[2].decode("utf-8", errors="replace"))
            idx += 1
    return paths


def _parse_git_status_z(raw: bytes) -> list[str]:
    """Parse NUL-delimited output of 'git status --porcelain=v1 -z' into file paths."""
    paths: list[str] = []
    tokens, idx = raw.split(b"\x00"), 0
    while idx < len(tokens):
        tok = tokens[idx]
        if len(tok) < 4:
            idx += 1
            continue
        xy = tok[:2].decode("ascii", errors="replace")
        path_str = tok[3:].decode("utf-8", errors="replace")
        if path_str:
            paths.append(path_str)
        if "R" in xy or "C" in xy:
            if idx + 1 < len(tokens) and tokens[idx + 1]:
                paths.append(tokens[idx + 1].decode("utf-8", errors="replace"))
            idx += 2
        else:
            idx += 1
    return paths


def _parse_iso_epoch(raw_ts: Any) -> float | None:
    """Parse an ISO-8601 timestamp string into a UTC epoch float."""
    if not isinstance(raw_ts, str) or not (cleaned := raw_ts.strip()):
        return None
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    return (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)).timestamp()


def _check_verify_log_freshness(task: dict[str, Any], mtime: float) -> str | None:
    """Return an error string if mtime is older than the latest fail review or reopen."""
    thresholds = [
        ep for r in task.get("reviews", [])
        if isinstance(r, dict) and r.get("result") == "fail" and (ep := _parse_iso_epoch(r.get("timestamp"))) is not None
    ]
    if (reopen_ep := _parse_iso_epoch(task.get("reopened_at"))) is not None:
        thresholds.append(reopen_ep)
    if thresholds and mtime < max(thresholds) - 1.0:
        return "Verification log file is stale relative to the latest failed review or reopen timestamp."
    return None


def _resolve_git_commit(repo_dir: str | Path, ref: str, ssh_host: str | None = None) -> str | None:
    """Resolve a git ref to a full commit SHA, or return None if unavailable."""
    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        if shutil.which("ssh") is None:
            return None
    else:
        repo_path = Path(str(repo_dir))
        if not repo_path.exists() or not repo_path.is_dir() or shutil.which("git") is None:
            return None
    proc = run_git_cmd(repo_dir, ["rev-parse", "--verify", f"{ref}^{{commit}}"], ssh_host=host or None)
    return (proc.stdout.decode("utf-8", errors="replace").strip() or None) if proc.returncode == 0 else None


def _detect_tested_base(args: argparse.Namespace, data: dict[str, Any], cwd: str | None = None) -> str | None:
    """Resolve tested_base_commit from --base or HEAD when repo_dir is a valid git repo."""
    eff_repo = str(getattr(args, "repo_dir", None) or "").strip() or str(data.get("repo_dir") or "").strip() or (str(cwd).strip() if cwd else "")
    if not eff_repo:
        return None
    eff_ssh = (str(getattr(args, "ssh_host", None) or "").strip() or str(data.get("ssh_host") or "").strip()) or None
    return _resolve_git_commit(eff_repo, str(getattr(args, "base", None) or "").strip() or "HEAD", eff_ssh)


def _check_merge_queue_base(
    args: argparse.Namespace, data: dict[str, Any], task: dict[str, Any]
) -> tuple[str | None, tuple[str, str, str] | None]:
    """Verify HEAD has not advanced past latest passing verification's tested_base_commit."""
    eff_repo = str(getattr(args, "repo_dir", None) or "").strip() or str(data.get("repo_dir") or "").strip()
    if not eff_repo:
        return None, None
    latest_pass = next(
        (v for v in reversed(task.get("verifications", []))
         if isinstance(v, dict) and v.get("exit_code") == 0 and str(v.get("log_sha256") or "").strip()),
        None,
    )
    tested_base = str(latest_pass.get("tested_base_commit") or "").strip() if isinstance(latest_pass, dict) else ""
    if not tested_base:
        return None, None
    eff_ssh = (str(getattr(args, "ssh_host", None) or "").strip() or str(data.get("ssh_host") or "").strip()) or None
    head_sha = _resolve_git_commit(eff_repo, "HEAD", eff_ssh)
    if not head_sha or head_sha == tested_base:
        return None, None
    commit_arg = str(getattr(args, "commit", None) or "").strip()
    if commit_arg:
        resolved_commit = _resolve_git_commit(eff_repo, commit_arg, eff_ssh)
        if (resolved_commit == head_sha or head_sha.startswith(commit_arg)) and _resolve_git_commit(eff_repo, "HEAD^", eff_ssh) == tested_base:
            return None, None
    if bool(getattr(args, "allow_stale_base", False)):
        reason = str(getattr(args, "reason", None) or "").strip()
        return (None, (tested_base, head_sha, reason)) if reason else ("--allow-stale-base requires a non-empty --reason.", None)
    return (
        f"Repository HEAD ({head_sha[:12]}) advanced past tested_base_commit ({tested_base[:12]}). "
        "Re-verify on current HEAD or pass --allow-stale-base --reason <text>.",
        None,
    )


def _apply_optional_verify_fields(
    record: dict[str, Any], *, tested_base: str | None = None, timed_out: bool = False,
    file_passed: bool | None = None, code_check_passed: bool | None = None,
    metric_passed: bool | None = None, parsed_metrics: dict[str, float] | None = None,
    repro_fail: bool = False, adversarial: bool = False, probe_kind: str | None = None,
    vacuous_probe_rejected: bool = False,
    resource_lock: str | None = None, lock_wait_sec: float | None = None,
) -> None:
    """Attach optional check flags, adversarial metadata, and git base to a verification record."""
    if tested_base:
        record["tested_base_commit"] = tested_base
    if timed_out:
        record["timed_out"] = True
    if file_passed is not None:
        record["file_check_passed"] = file_passed
    if code_check_passed is not None:
        record["code_check_passed"] = code_check_passed
    if metric_passed is not None:
        record["metric_check_passed"] = metric_passed
        record["metrics"] = parsed_metrics
    if repro_fail:
        record["repro_fail"] = True
    if adversarial:
        record["adversarial"] = True
    if probe_kind:
        record["probe_kind"] = probe_kind
    if vacuous_probe_rejected:
        record["vacuous_probe_rejected"] = True
    if resource_lock:
        record["resource_lock"] = resource_lock
    if lock_wait_sec is not None:
        record["lock_wait_sec"] = lock_wait_sec


def _resolve_repo_and_ssh(
    *, repo_dir_arg: str | None, ssh_host_arg: str | None, data: dict[str, Any],
    cwd: str | None = None, require_repo_for_ssh: bool = True,
) -> tuple[str | None, str | None, str | None]:
    """Resolve effective repo_dir and ssh_host from CLI overrides and schedule defaults."""
    eff_ssh = (str(ssh_host_arg or "").strip() or str(data.get("ssh_host") or "").strip()) or None
    eff_repo = str(repo_dir_arg or "").strip() or str(data.get("repo_dir") or "").strip()
    if not eff_repo:
        if eff_ssh and require_repo_for_ssh:
            return None, eff_ssh, "--repo-dir (or schedule repo_dir) is required when using --ssh-host."
        eff_repo = cwd if cwd else str(Path.cwd())
    return eff_repo, eff_ssh, None


def _run_verify_file_check(
    *, allowed_scopes: list[str] | set[str], repo_dir: str | Path, base_ref: str | None,
    patch_file: str | None, state_path: Path | None = None, log_dir: Path | None = None,
    ssh_host: str | None = None, commit_sha: str | None = None,
    vcs: str = "git", frozen_paths: list[str] | None = None,
    task_id: str = "", denied_paths: list[str] | None = None,
) -> tuple[bool, str]:
    """Check modified files against frozen paths and task ownership, returning (passed, report)."""
    vcs_mode = str(vcs or "git").strip().lower()
    host = str(ssh_host).strip() if ssh_host else ""
    raw_paths: list[str] = []

    if vcs_mode == "none":
        if patch_file is None:
            return True, "[pm_track --check-files] SKIPPED: vcs=none."
        patch_path = Path(patch_file)
        if not patch_path.exists() or not patch_path.is_file():
            return False, f"[pm_track --check-files] FAILED: patch file not found: {patch_file}"
        try:
            patch_text = patch_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return False, f"[pm_track --check-files] FAILED: could not read patch file '{patch_file}': {exc}"
        raw_paths = _parse_patch_header_paths(patch_text.encode("utf-8"))
    elif vcs_mode == "snapshot":
        if patch_file is not None:
            patch_path = Path(patch_file)
            if not patch_path.exists() or not patch_path.is_file():
                return False, f"[pm_track --check-files] FAILED: patch file not found: {patch_file}"
            try:
                patch_text = patch_path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                return False, f"[pm_track --check-files] FAILED: could not read patch file '{patch_file}': {exc}"
            raw_paths = _parse_patch_header_paths(patch_text.encode("utf-8"))
        else:
            clean_tid = str(task_id or "").strip()
            if state_path is None or not clean_tid:
                return False, "[pm_track --check-files] FAILED: snapshot mode requires state_path and task_id."
            pre_path = get_task_snapshot_path(state_path, clean_tid)
            if not pre_path.is_file():
                return (
                    False,
                    f"[pm_track --check-files] FAILED: missing pre-task snapshot for task '{clean_tid}' "
                    f"at '{pre_path.as_posix()}'. Transition task to in_progress first.",
                )
            try:
                raw_paths = diff_task_snapshot(
                    pre_path,
                    Path(str(repo_dir)),
                    artifact_dir=state_path.resolve().parent,
                    denied_paths=denied_paths,
                )
            except (OSError, ValueError) as exc:
                return False, f"[pm_track --check-files] FAILED: snapshot diff failed: {exc}"
    elif patch_file is not None:
        if shutil.which("git") is None:
            return False, "[pm_track --check-files] FAILED: git executable not found on PATH."
        patch_path = Path(patch_file)
        if not patch_path.exists() or not patch_path.is_file():
            return False, f"[pm_track --check-files] FAILED: patch file not found: {patch_file}"
        cmd = ["git"]
        repo_local = Path(str(repo_dir)) if not host else None
        if repo_local is not None and repo_local.exists() and repo_local.is_dir():
            cmd.extend(["-C", str(repo_local)])
        cmd.extend(["apply", "--numstat", "-z", str(patch_path.resolve())])
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
        )
        if proc.returncode != 0:
            err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
            return False, f"[pm_track --check-files] FAILED: git apply --numstat failed: {err_msg}"
        raw_paths = _parse_git_numstat_z(proc.stdout or b"")
        try:
            raw_paths.extend(_parse_patch_header_paths(patch_path.read_bytes()))
        except OSError as exc:
            return False, f"[pm_track --check-files] FAILED: could not read patch file '{patch_file}': {exc}"
    else:
        required_bin = "ssh" if host else "git"
        if shutil.which(required_bin) is None:
            return False, f"[pm_track --check-files] FAILED: {required_bin} executable not found on PATH."
        repo_display = str(repo_dir).replace("\\", "/") if host else Path(str(repo_dir)).as_posix()

        rev_proc = run_git_cmd(repo_dir, ["rev-parse", "--show-toplevel"], ssh_host=host or None)
        if rev_proc.returncode != 0:
            err_msg = rev_proc.stderr.decode("utf-8", errors="replace").strip()
            return False, f"[pm_track --check-files] FAILED: git rev-parse failed in '{repo_display}': {err_msg}"
        git_root_raw = rev_proc.stdout.decode("utf-8", errors="replace").strip()
        git_root_arg: str | Path = git_root_raw if host else Path(git_root_raw).resolve()

        st_proc = run_git_cmd(
            git_root_arg, ["status", "--porcelain=v1", "-z", "--untracked-files=all"], ssh_host=host or None
        )
        if st_proc.returncode != 0:
            err_msg = st_proc.stderr.decode("utf-8", errors="replace").strip()
            return False, f"[pm_track --check-files] FAILED: git status failed: {err_msg}"
        candidate_paths = _parse_git_status_z(st_proc.stdout or b"")

        if base_ref:
            diff_proc = run_git_cmd(
                git_root_arg, ["diff", "--name-only", "--no-renames", "-z", base_ref], ssh_host=host or None
            )
            if diff_proc.returncode != 0:
                err_msg = diff_proc.stderr.decode("utf-8", errors="replace").strip()
                return False, f"[pm_track --check-files] FAILED: git diff against '{base_ref}' failed: {err_msg}"
            candidate_paths.extend(
                tok.decode("utf-8", errors="replace") for tok in (diff_proc.stdout or b"").split(b"\x00") if tok
            )
        elif commit_sha and str(commit_sha).strip():
            dt_proc = run_git_cmd(
                git_root_arg,
                ["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "-z", str(commit_sha).strip()],
                ssh_host=host or None,
            )
            if dt_proc.returncode != 0:
                err_msg = dt_proc.stderr.decode("utf-8", errors="replace").strip()
                return False, f"[pm_track --check-files] FAILED: git diff-tree for '{commit_sha}' failed: {err_msg}"
            candidate_paths.extend(
                tok.decode("utf-8", errors="replace") for tok in (dt_proc.stdout or b"").split(b"\x00") if tok
            )

        if host:
            raw_paths = candidate_paths
        else:
            git_root_local = Path(git_root_raw).resolve()
            resolved_state = state_path.resolve() if state_path is not None else None
            resolved_lock = (
                (state_path.parent / f"{state_path.name}.lock").resolve()
                if state_path is not None
                else None
            )
            resolved_log_dir = log_dir.resolve() if log_dir is not None else None
            raw_paths = []
            for rel_p in candidate_paths:
                try:
                    abs_p = (git_root_local / rel_p).resolve()
                except OSError:
                    abs_p = None
                if abs_p is not None and (
                    (resolved_state is not None and abs_p in (resolved_state, resolved_lock))
                    or (resolved_log_dir is not None and (abs_p == resolved_log_dir or abs_p.is_relative_to(resolved_log_dir)))
                ):
                    continue
                raw_paths.append(rel_p)

    normalized_scopes = [norm for s in allowed_scopes if (norm := normalize_path(str(s)))]
    touched_norm = sorted({norm for p in raw_paths if (norm := normalize_path(p))})
    frozen_hits = find_frozen_violations(touched_norm, frozen_paths or [])
    if frozen_hits:
        return (
            False,
            "[pm_track --check-files] FAILED: frozen path(s) modified: " + ", ".join(frozen_hits),
        )
    unauthorized = [p for p in touched_norm if not any(path_matches_scope(p, scope) for scope in normalized_scopes)]
    if unauthorized:
        return False, "[pm_track --check-files] FAILED: unauthorized file(s) outside task ownership: " + ", ".join(unauthorized)
    return True, f"[pm_track --check-files] PASSED: {len(touched_norm)} touched file(s) within task ownership."


def _allocate_verify_log_file(log_dir: Path, task_id: str, label: str) -> Path:
    """Allocate a unique log file path under log_dir using exclusive creation."""
    log_dir.mkdir(parents=True, exist_ok=True)
    safe_task, safe_label, attempt = sanitize_filename_part(task_id), sanitize_filename_part(label), 1
    while True:
        suffix = "" if attempt == 1 else f"-{attempt}"
        candidate = log_dir / f"{safe_task}-{safe_label}{suffix}.log"
        try:
            with candidate.open("xb"):
                pass
            return candidate
        except FileExistsError:
            attempt += 1


def _attach_verify_metadata(
    record: dict[str, Any], data: dict[str, Any], task: dict[str, Any]
) -> None:
    """Attach after_review_count and owner_model snapshot to a verification record."""
    record["after_review_count"] = len(task.get("reviews", []))
    owner_name = str(task.get("owner_worker", "")).strip()
    owner_w = data.get("workers", {}).get(owner_name) if owner_name else None
    if isinstance(owner_w, dict) and owner_w.get("model") and str(owner_w["model"]).strip():
        record["owner_model"] = str(owner_w["model"]).strip()


def _build_review_entry(
    *, workers: dict[str, Any], owner_name: str, reviewer: str,
    result: str, review_file: str | None, round_num: int, now: str,
    lens: str = "general",
) -> dict[str, Any]:
    """Build a review entry with lens and author/reviewer model snapshots."""
    clean_lens = str(lens or "general").strip() or "general"
    entry: dict[str, Any] = {
        "reviewer": reviewer, "result": result, "lens": clean_lens,
        "review_file": normalize_path(review_file) if review_file else None,
        "round": int(round_num), "timestamp": now,
    }
    for key, wname in (("reviewer_model", reviewer), ("author_model", owner_name)):
        w = workers.get(wname) if wname else None
        if isinstance(w, dict) and w.get("model") and str(w["model"]).strip():
            entry[key] = str(w["model"]).strip()
    rev_w = workers.get(reviewer) if reviewer else None
    if isinstance(rev_w, dict) and (
        rev_w.get("isolated_review") is True
        or str(rev_w.get("role") or "").strip().lower() == "isolated-reviewer"
    ):
        entry["reviewer_isolated"] = True
    return entry


def _run_optional_checks(
    *, args: argparse.Namespace, data: dict[str, Any], allowed_scopes: list[str],
    state_path: Path, check_files: bool, check_code: bool, cwd: str | None, log_dir: Path | None,
    task_id: str = "",
) -> tuple[bool | None, bool | None, list[str], str | None]:
    """Run optional --check-files and --check-code checks."""
    file_passed: bool | None = None
    code_check_passed: bool | None = None
    reports: list[str] = []
    vcs = str(data.get("vcs") or "git").strip().lower()
    frozen_paths = list(data.get("frozen_paths") or [])
    denied_paths = list(data.get("denied_paths") or [])

    if check_files:
        patch_file = getattr(args, "patch", None)
        eff_repo, eff_ssh, err = _resolve_repo_and_ssh(
            repo_dir_arg=getattr(args, "repo_dir", None), ssh_host_arg=getattr(args, "ssh_host", None),
            data=data, cwd=cwd, require_repo_for_ssh=(patch_file is None and vcs != "none"),
        )
        if err is not None or eff_repo is None:
            return None, None, reports, err or "Could not resolve repository directory."
        file_passed, f_report = _run_verify_file_check(
            allowed_scopes=allowed_scopes, repo_dir=eff_repo, base_ref=getattr(args, "base", None),
            patch_file=patch_file, state_path=state_path, log_dir=log_dir, ssh_host=eff_ssh,
            commit_sha=getattr(args, "commit", None), vcs=vcs, frozen_paths=frozen_paths,
            task_id=task_id, denied_paths=denied_paths,
        )
        reports.append(f_report)

    if check_code:
        eff_repo, eff_ssh, err = _resolve_repo_and_ssh(
            repo_dir_arg=getattr(args, "repo_dir", None), ssh_host_arg=getattr(args, "ssh_host", None),
            data=data, cwd=cwd, require_repo_for_ssh=True,
        )
        if err is not None or eff_repo is None:
            return file_passed, None, reports, err or "Could not resolve repository directory."
        layer_order = resolve_code_check_config(args, data)
        ignore_paths: list[Path | str] = [state_path, state_path.parent / f"{state_path.name}.lock"]
        if log_dir is not None:
            ignore_paths.append(log_dir)
        for dp in denied_paths:
            norm_dp = normalize_path(str(dp))
            if norm_dp and norm_dp not in ignore_paths:
                ignore_paths.append(norm_dp)
        code_check_passed, c_report, _, _ = run_code_structure_check(
            eff_repo,
            layer_order=layer_order,
            ssh_host=eff_ssh,
            ignore_paths=ignore_paths,
            skip_git=(vcs != "git"),
        )
        reports.append(c_report)

    return file_passed, code_check_passed, reports, None


def _build_verify_log_record(
    *, verify_log_raw: str, task: dict[str, Any], data: dict[str, Any], state_path: Path,
    label: str, cmd_override: str | None, check_files: bool, check_code: bool,
    args: argparse.Namespace, cwd: str | None, log_dir: Path | None,
    adversarial: bool = False, probe_kind: str | None = None,
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Validate an existing verification log file and build a verification record."""
    verify_log_path = Path(verify_log_raw)
    if not verify_log_path.exists() or not verify_log_path.is_file():
        return None, None, f"Verification log file not found: {verify_log_raw}"
    try:
        st = verify_log_path.stat()
    except OSError as exc:
        return None, None, f"Could not inspect verification log '{verify_log_raw}': {exc}"
    if st.st_size <= 0:
        return None, None, f"Verification log file is empty: {verify_log_raw}"

    stale_err = _check_verify_log_freshness(task, st.st_mtime)
    if stale_err is not None:
        return None, None, stale_err
    try:
        raw_bytes = verify_log_path.read_bytes()
    except OSError as exc:
        return None, None, f"Could not read verification log '{verify_log_raw}': {exc}"

    allowed_scopes = [norm for raw in task.get("files", []) if (norm := normalize_path(str(raw)))]
    file_passed, code_check_passed, reports, chk_err = _run_optional_checks(
        args=args, data=data, allowed_scopes=allowed_scopes, state_path=state_path,
        check_files=check_files, check_code=check_code, cwd=cwd, log_dir=log_dir,
        task_id=str(task.get("id") or ""),
    )
    if chk_err is not None:
        return None, None, chk_err

    metric_passed: bool | None = None
    parsed_metrics: dict[str, float] | None = None
    metrics_raw = getattr(args, "metrics", None)
    if metrics_raw:
        try:
            parsed_metrics = parse_metrics_input(str(metrics_raw))
        except ValueError as exc:
            return None, None, str(exc)
        metric_passed, _, m_report = evaluate_metrics(parsed_metrics, data.get("metrics", {}))
        reports.append(m_report)

    repro_fail_flag = bool(getattr(args, "repro_fail", False))
    vacuous_rejected = False
    if not repro_fail_flag:
        vac_match = detect_vacuous_probe_output(raw_bytes.decode("utf-8", errors="replace"))
        if vac_match is not None:
            vacuous_rejected = True
            prefix = "Adversarial probe" if adversarial else "Verification"
            reports.append(
                f"{prefix} cannot pass with zero executed cases (matched '{vac_match}')."
            )

    exit_code = (
        1
        if (file_passed is False or code_check_passed is False or metric_passed is False or vacuous_rejected)
        else 0
    )
    cmd_text = (
        str(cmd_override).strip()
        if cmd_override and str(cmd_override).strip()
        else f"[verified-log] {verify_log_path.name}"
    )
    record: dict[str, Any] = {
        "label": label, "cmd": cmd_text, "exit_code": int(exit_code),
        "log_path": verify_log_path.as_posix(), "log_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "timestamp": utc_now(), "duration_sec": 0.0,
    }
    vcs = str(data.get("vcs") or "git").strip().lower()
    _apply_optional_verify_fields(
        record, tested_base=(_detect_tested_base(args, data, cwd=cwd) if vcs == "git" else None),
        file_passed=file_passed, code_check_passed=code_check_passed,
        metric_passed=metric_passed, parsed_metrics=parsed_metrics,
        repro_fail=repro_fail_flag,
        adversarial=adversarial, probe_kind=probe_kind,
        vacuous_probe_rejected=vacuous_rejected,
    )
    _attach_verify_metadata(record, data, task)
    return record, ("\n".join(r for r in reports if r) or None), None


def _run_shell_with_timeout(cmd_arg: str, cwd: str | None, timeout_val: float) -> tuple[bytes, int, bool]:
    """Run a shell verification command with cross-platform process-tree timeout kill."""
    popen_kwargs: dict[str, Any] = {
        "shell": True, "cwd": cwd, "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd_arg, **popen_kwargs)
    try:
        stdout_bytes, _ = proc.communicate(timeout=None if timeout_val == 0 else timeout_val)
        return (stdout_bytes or b""), int(proc.returncode), False
    except subprocess.TimeoutExpired as exc:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                proc.kill()
        partial = exc.output or b""
        if isinstance(partial, str):
            partial = partial.encode("utf-8", errors="replace")
        try:
            tail, _ = proc.communicate(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            tail = b""
        tail = tail or b""
        combined = tail if partial and tail.startswith(partial) else partial + tail
        note = f"\n[pm_track] Command timed out after {timeout_val:.2f}s (exit 124).\n"
        return combined + note.encode("utf-8"), 124, True


def _trigger_reopen_challenge_if_needed(
    data: dict[str, Any], task: dict[str, Any], task_id: str, detail: str, reason: str
) -> bool:
    """Set needs_arch_challenge when a previously reopened task fails verification or review."""
    if int(task.get("reopen_count", 0)) < 1:
        return False
    task["needs_arch_challenge"] = True
    append_replan_log(data, "arch-challenge-triggered", task_id, detail, reason)
    return True


def cmd_run_verify(args: argparse.Namespace, state_path: Path) -> int:
    timeout_val = float(getattr(args, "timeout", 300.0))
    if timeout_val < 0:
        return _err("--timeout must be non-negative.")
    lock_timeout = float(getattr(args, "lock_timeout", 1800.0))
    if lock_timeout < 0:
        return _err("--lock-timeout must be non-negative.")

    raw_cli_lock = getattr(args, "resource_lock", None)
    if raw_cli_lock is not None and str(raw_cli_lock) != "":
        cli_lock: str | None = str(raw_cli_lock)
        if not is_valid_resource_lock_name(cli_lock):
            return _err(
                f"Invalid --resource-lock '{cli_lock}': "
                "must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$."
            )
    else:
        cli_lock = None

    cmd_arg = getattr(args, "cmd", None)
    verify_log_arg = getattr(args, "verify_log", None)
    check_files_flag = bool(getattr(args, "check_files", False))
    check_code_flag = bool(getattr(args, "check_code", False))
    metrics_arg = getattr(args, "metrics", None)
    repro_fail_flag = bool(getattr(args, "repro_fail", False))
    raw_probe_kind = getattr(args, "probe_kind", None)
    probe_kind = str(raw_probe_kind).strip().lower() if raw_probe_kind and str(raw_probe_kind).strip() else None
    if probe_kind is not None and probe_kind not in VALID_PROBE_KINDS:
        return _err(f"Invalid --probe-kind '{probe_kind}'.")
    adversarial_flag = bool(getattr(args, "adversarial", False)) or (probe_kind is not None)

    if not cmd_arg and not verify_log_arg and not check_files_flag and not check_code_flag and not metrics_arg:
        return _err("run-verify requires at least one of --cmd, --verify-log, --check-files, --check-code, or --metrics.")

    parsed_metrics: dict[str, float] | None = None
    if metrics_arg and not verify_log_arg:
        try:
            parsed_metrics = parse_metrics_input(str(metrics_arg))
        except ValueError as exc:
            return _err(str(exc))

    with file_lock(state_path):
        data_snapshot = load_schedule(state_path)
        tasks_check = data_snapshot.get("tasks", {})
        if args.task not in tasks_check:
            return _err(f"Task '{args.task}' not found.")
        allowed_scopes = [norm for raw in tasks_check[args.task].get("files", []) if (norm := normalize_path(str(raw)))]
        raw_task_lock = tasks_check[args.task].get("resource_lock")
        task_lock = str(raw_task_lock) if isinstance(raw_task_lock, str) and raw_task_lock else None

    eff_lock = cli_lock if cli_lock else task_lock
    if eff_lock is not None and not is_valid_resource_lock_name(eff_lock):
        return _err(
            f"Invalid resource lock name '{eff_lock}': "
            "must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$."
        )

    cwd, log_dir = (args.cwd if args.cwd else None), Path(args.log_dir)

    if verify_log_arg:
        with file_lock(state_path):
            data = load_schedule(state_path)
            if args.task not in data.get("tasks", {}):
                return _err(f"Task '{args.task}' not found.")
            task = data["tasks"][args.task]
            record, check_report, err_msg = _build_verify_log_record(
                verify_log_raw=str(verify_log_arg), task=task, data=data, state_path=state_path,
                label=args.label, cmd_override=cmd_arg, check_files=check_files_flag,
                check_code=check_code_flag, args=args, cwd=cwd, log_dir=log_dir,
                adversarial=adversarial_flag, probe_kind=probe_kind,
            )
            if err_msg is not None or record is None:
                return _err(err_msg or "Verification log check failed.")
            task.setdefault("verifications", []).append(record)
            task["updated_at"] = record["timestamp"]
            if int(record.get("exit_code", 0)) != 0 and not repro_fail_flag:
                _trigger_reopen_challenge_if_needed(
                    data,
                    task,
                    args.task,
                    f"reopen_count={task.get('reopen_count', 0)}; verify_exit={record['exit_code']}",
                    "reopened task failed verification",
                )
            save_schedule(state_path, data)
        if check_report and record.get("exit_code", 0) != 0:
            print(check_report, file=sys.stderr)
        print(json.dumps({"task": args.task, **record}, indent=2))
        return int(record["exit_code"])

    raw_output, exit_code, timed_out, duration_sec = b"", 0, False, 0.0
    log_file: Path | None = None
    lock_wait_sec: float | None = None
    with contextlib.ExitStack() as lock_stack:
        if eff_lock is not None:
            t_wait_start = time.monotonic()
            try:
                lock_stack.enter_context(
                    file_lock(get_resource_lock_path(eff_lock), timeout_sec=lock_timeout)
                )
            except TimeoutError:
                return _err(
                    f"Timed out after {lock_timeout:g}s waiting for resource lock '{eff_lock}'."
                )
            t_acquired = time.monotonic()
            lock_wait_sec = round(max(0.0, t_acquired - t_wait_start), 3)

        if cmd_arg:
            log_file = _allocate_verify_log_file(log_dir, args.task, args.label)
            t0 = time.monotonic()
            raw_output, exit_code, timed_out = _run_shell_with_timeout(cmd_arg, cwd, timeout_val)
            duration_sec = round(max(0.0, time.monotonic() - t0), 3)

        file_passed, code_check_passed, reports, chk_err = _run_optional_checks(
            args=args, data=data_snapshot, allowed_scopes=allowed_scopes, state_path=state_path,
            check_files=check_files_flag, check_code=check_code_flag, cwd=cwd, log_dir=log_dir,
            task_id=args.task,
        )
    if chk_err is not None:
        return _err(chk_err)
    metric_passed: bool | None = None
    if parsed_metrics is not None:
        metric_passed, _, m_report = evaluate_metrics(parsed_metrics, data_snapshot.get("metrics", {}))
        reports.append(m_report)

    vacuous_rejected = False
    vacuous_msg: str | None = None
    if exit_code == 0 and not repro_fail_flag:
        vac_match = detect_vacuous_probe_output(raw_output.decode("utf-8", errors="replace"))
        if vac_match is not None:
            vacuous_rejected = True
            prefix = "Adversarial probe" if adversarial_flag else "Verification"
            vacuous_msg = (
                f"{prefix} cannot pass with zero executed cases (matched '{vac_match}')."
            )
            reports.append(vacuous_msg)

    if (
        file_passed is False
        or code_check_passed is False
        or metric_passed is False
        or vacuous_rejected
    ) and exit_code == 0:
        exit_code = 1
    if reports:
        raw_output += (("\n" if cmd_arg else "") + "\n".join(reports) + "\n").encode("utf-8")

    if log_file is None:
        log_file = _allocate_verify_log_file(log_dir, args.task, args.label)
    log_file.write_bytes(raw_output)

    tags = [
        t
        for t, f in (
            ("--check-files", check_files_flag),
            ("--check-code", check_code_flag),
            ("--metrics", parsed_metrics is not None),
        )
        if f
    ]
    now = utc_now()
    record = {
        "label": args.label, "cmd": cmd_arg if cmd_arg else f"[pm_track {' '.join(tags)}]",
        "exit_code": int(exit_code), "log_path": log_file.as_posix(),
        "log_sha256": hashlib.sha256(raw_output).hexdigest(), "timestamp": now,
        "duration_sec": duration_sec,
    }
    vcs = str(data_snapshot.get("vcs") or "git").strip().lower()
    _apply_optional_verify_fields(
        record, tested_base=(_detect_tested_base(args, data_snapshot, cwd=cwd) if vcs == "git" else None),
        timed_out=timed_out, file_passed=file_passed, code_check_passed=code_check_passed,
        metric_passed=metric_passed, parsed_metrics=parsed_metrics, repro_fail=repro_fail_flag,
        adversarial=adversarial_flag, probe_kind=probe_kind,
        vacuous_probe_rejected=vacuous_rejected,
        resource_lock=eff_lock, lock_wait_sec=lock_wait_sec,
    )

    with file_lock(state_path):
        data = load_schedule(state_path)
        if args.task not in data.get("tasks", {}):
            return _err(f"Task '{args.task}' not found.")
        task = data["tasks"][args.task]
        _attach_verify_metadata(record, data, task)
        task.setdefault("verifications", []).append(record)
        task["updated_at"] = now
        if int(exit_code) != 0 and not repro_fail_flag:
            _trigger_reopen_challenge_if_needed(
                data,
                task,
                args.task,
                f"reopen_count={task.get('reopen_count', 0)}; verify_exit={exit_code}",
                "reopened task failed verification",
            )
        save_schedule(state_path, data)

    if vacuous_msg:
        print(f"Error: {vacuous_msg}", file=sys.stderr)
    print(json.dumps({"task": args.task, **record}, indent=2))
    return int(exit_code)


def _check_reviewer_reuse(
    data: dict[str, Any], task: dict[str, Any], task_id: str, reviewer: str, lens: str
) -> str | None:
    """Return an error string if reviewer is reused across tasks or lenses."""
    other_tids = find_reviewer_other_tasks(data, reviewer, task_id)
    if other_tids:
        return (
            f"Reviewer '{reviewer}' already reviewed other task(s) ({', '.join(other_tids)}). "
            "Spawn a fresh verifier per task."
        )
    other_lenses = find_reviewer_other_lenses_on_task(task, reviewer, lens)
    if other_lenses:
        return (
            f"Reviewer '{reviewer}' already reviewed lens(es) {', '.join(other_lenses)} on task '{task_id}'. "
            "Assign a distinct reviewer per lens."
        )
    return None


def cmd_record_review(args: argparse.Namespace, state_path: Path) -> int:
    reviewer = args.reviewer.strip()
    if not reviewer:
        return _err("--reviewer must be non-empty.")

    with file_lock(state_path):
        data = load_schedule(state_path)
        tasks, workers = data.get("tasks", {}), data.get("workers", {})
        if args.task not in tasks:
            return _err(f"Task '{args.task}' not found.")

        task = tasks[args.task]
        owner_name = str(task.get("owner_worker", "")).strip()
        if reviewer == owner_name:
            return _err(f"Self-review rejected for task '{args.task}'. Reviewer '{reviewer}' matches owner_worker.")

        lens = str(getattr(args, "lens", None) or "general").strip() or "general"
        rev_reuse_err = _check_reviewer_reuse(data, task, args.task, reviewer, lens)
        if rev_reuse_err is not None:
            return _err(rev_reuse_err)

        reviews = task.setdefault("reviews", [])
        round_num = args.round if args.round is not None else len(reviews) + 1
        now = utc_now()
        reviews.append(
            _build_review_entry(
                workers=workers, owner_name=owner_name, reviewer=reviewer,
                result=args.result, review_file=args.review_file, round_num=round_num, now=now,
                lens=lens,
            )
        )
        task["rejection_rounds"] = int(task.get("rejection_rounds", 0)) + 1 if args.result == "fail" else 0
        task["updated_at"] = now
        rej = int(task["rejection_rounds"])
        if args.result == "fail":
            if rej >= 2:
                task["needs_arch_challenge"] = True
                append_replan_log(
                    data,
                    "arch-challenge-triggered",
                    args.task,
                    f"rejection_rounds={rej}",
                    "consecutive review rejections reached 2",
                )
            else:
                _trigger_reopen_challenge_if_needed(
                    data,
                    task,
                    args.task,
                    f"reopen_count={task.get('reopen_count', 0)}; review_round={round_num}",
                    "reopened task failed review",
                )
        needs_challenge = bool(task.get("needs_arch_challenge", False))
        save_schedule(state_path, data)

    loop_breaker = rej >= 3
    print(json.dumps({
        "task": args.task, "reviewer": reviewer, "result": args.result, "lens": lens,
        "round": int(round_num),
        "consecutive_rejection_rounds": rej, "loop_breaker_triggered": loop_breaker,
        "needs_arch_challenge": needs_challenge,
    }, indent=2))
    if loop_breaker:
        print(
            f"WARNING: Task '{args.task}' reached {rej} consecutive rejection rounds. "
            "Stop the author-reviewer loop and diagnose root cause before retrying.",
            file=sys.stderr,
        )
    emit_jit_hints(data, context="record-review", stream=sys.stderr)
    return 0


def _try_kill_owner_on_complete(
    data: dict[str, Any], task_id: str, owner_name: str, now: str
) -> tuple[bool, str | None, str | None]:
    """Attempt to kill owner_name on task completion. Returns (killed, skip_reason, fatal_err)."""
    workers = data.get("workers", {})
    owner_w = workers.get(owner_name) if owner_name else None
    if not isinstance(owner_w, dict):
        reason = f"Worker '{owner_name}' is not registered in workers." if owner_name else "Task has no registered owner_worker."
        return False, reason, None
    if owner_w.get("status") != "active":
        return False, f"Worker '{owner_name}' is already '{owner_w.get('status')}'.", None
    active_children = sorted(
        wname for wname, w in workers.items() if w.get("status") == "active" and w.get("parent") == owner_name
    )
    if active_children:
        return (
            False, None,
            f"Cannot kill worker '{owner_name}' while active child workers exist: "
            f"{', '.join(active_children)}. Aborting complete-task without saving.",
        )
    dropped_ms = {mid for mid, m in data.get("milestones", {}).items() if is_milestone_dropped(m)}
    other_owned = sorted(
        tid for tid, t in data.get("tasks", {}).items()
        if tid != task_id and t.get("owner_worker") == owner_name and t.get("status") != "done"
        and not is_task_inactive(t) and t.get("milestone") not in dropped_ms
    )
    if other_owned:
        return False, f"Worker '{owner_name}' still owns active task(s): {', '.join(other_owned)}.", None
    owner_w["status"], owner_w["killed_at"] = "killed", now
    _remove_worker_isolated_sessions(data, owner_name, owner_w)
    return True, None, None


def _has_relevant_file_check_pass(task: dict[str, Any]) -> bool:
    """Return True if a relevant passing verification already has file_check_passed=True."""
    verifs = task.get("verifications", [])
    min_v = task.get("reopened_at_verify_count")
    base_v = verifs[min_v:] if isinstance(min_v, int) and not isinstance(min_v, bool) else verifs
    last_fail_idx = max(
        (i for i, r in enumerate(task.get("reviews", [])) if isinstance(r, dict) and r.get("result") == "fail"),
        default=None,
    )
    req_cnt = (last_fail_idx + 1) if last_fail_idx is not None else 0
    return any(
        isinstance(v, dict) and v.get("exit_code") == 0 and bool(str(v.get("log_sha256") or "").strip())
        and v.get("file_check_passed") is True
        and (req_cnt == 0 or (isinstance(v.get("after_review_count"), int)
             and not isinstance(v.get("after_review_count"), bool) and v["after_review_count"] >= req_cnt))
        for v in base_v
    )


def cmd_complete_task(args: argparse.Namespace, state_path: Path) -> int:
    reviewer = args.reviewer.strip()
    if not reviewer:
        return _err("--reviewer must be non-empty.")
    if args.result != "pass":
        return _err("complete-task requires --result pass. Use 'record-review' for failing reviews.")
    if args.seq is not None and args.seq < 0:
        return _err("--seq must be non-negative.")
    skip_file_check = bool(getattr(args, "skip_file_check", False))
    skip_reason = str(getattr(args, "reason", None) or "").strip()
    if skip_file_check and not skip_reason:
        return _err("--skip-file-check requires a non-empty --reason.")

    probe_log_arg = getattr(args, "probe_log", None)
    raw_probe_kind = getattr(args, "probe_kind", None)
    probe_kind = str(raw_probe_kind).strip().lower() if raw_probe_kind and str(raw_probe_kind).strip() else None
    if probe_kind is not None and not probe_log_arg:
        return _err("--probe-kind requires --probe-log on complete-task.")
    if probe_kind is not None and probe_kind not in VALID_PROBE_KINDS:
        return _err(f"Invalid --probe-kind '{probe_kind}'.")

    worker_killed, worker_kill_skipped_reason = False, None

    with file_lock(state_path):
        data = load_schedule(state_path)
        mirror_errs = check_anchor_mirror(data, state_path)
        if mirror_errs:
            return _err(mirror_errs[0])
        current_seq = int(data.get("last_milestone_seq", 0))
        if args.seq is not None and args.seq < current_seq:
            return _err(f"--seq {args.seq} cannot be less than current last_milestone_seq ({current_seq}).")
        tasks, workers = data.get("tasks", {}), data.get("workers", {})
        if args.id not in tasks:
            return _err(f"Task '{args.id}' not found.")

        task = tasks[args.id]
        if is_task_inactive(task):
            return _err(f"Cannot complete inactive task '{args.id}' (status '{task.get('status')}').")

        if task.get("needs_arch_challenge") is True:
            return _err(
                f"Task '{args.id}' requires an architecture challenge review before completion. "
                f"Spawn a fresh read-only challenger and run 'pm_track.py resolve-challenge --task {args.id} "
                "--challenger <worker> --decision <replan|continue|escalate-user> --reason <text>'."
            )

        if task.get("awaiting_user_decision") is True:
            return _err(
                f"Task '{args.id}' has a challenger-verified requirement-vs-reality conflict "
                "(awaiting_user_decision is True) and cannot be completed. Present the evidence "
                "to the user; only coordinator may unlock it after user decision via 'update-req', "
                "'lock-request --amend-goal', 'cancel-task', or "
                f"'update-task --id {args.id} --clear-user-decision --user-seq <int> --reason <text>'."
            )

        owner_name = str(task.get("owner_worker", "")).strip()
        if reviewer == owner_name:
            return _err(f"Self-review rejected for task '{args.id}'. Reviewer '{reviewer}' matches owner_worker.")

        lens = str(getattr(args, "lens", None) or "general").strip() or "general"
        rev_reuse_err = _check_reviewer_reuse(data, task, args.id, reviewer, lens)
        if rev_reuse_err is not None:
            return _err(rev_reuse_err)
        reuse_err = check_author_reuse_transition(data, task, target_status="done")
        if reuse_err is not None:
            return _err(reuse_err)

        if skip_file_check:
            task["file_check_skipped_reason"] = skip_reason

        verify_log_arg = getattr(args, "verify_log", None)
        check_files_flag = bool(getattr(args, "check_files", False))
        check_code_flag = bool(getattr(args, "check_code", False))
        vcs = str(data.get("vcs") or "git").strip().lower()
        bound_repo = bool(str(data.get("repo_dir") or "").strip())
        auto_check_files = (
            not check_files_flag
            and bound_repo
            and any(str(f).strip() for f in task.get("files", []))
            and vcs in ("git", "snapshot")
            and not skip_file_check
            and not str(task.get("file_check_skipped_reason") or "").strip()
            and not _has_relevant_file_check_pass(task)
        )
        eff_check_files = check_files_flag or auto_check_files

        if probe_log_arg:
            p_record, p_report, p_err = _build_verify_log_record(
                verify_log_raw=str(probe_log_arg), task=task, data=data, state_path=state_path,
                label="adversarial-probe", cmd_override=f"[probe-log] {Path(str(probe_log_arg)).name}",
                check_files=False, check_code=False, args=args, cwd=None, log_dir=None,
                adversarial=True, probe_kind=probe_kind,
            )
            if p_err is not None or p_record is None:
                return _err(p_err or "Adversarial probe log check failed.")
            if p_record.get("exit_code", 0) != 0:
                return _err(p_report or "Adversarial probe cannot pass with zero executed cases.")
            task.setdefault("verifications", []).append(p_record)

        if verify_log_arg:
            v_record, check_report, err_msg = _build_verify_log_record(
                verify_log_raw=str(verify_log_arg), task=task, data=data, state_path=state_path,
                label="complete", cmd_override=getattr(args, "verify_cmd", None),
                check_files=eff_check_files, check_code=check_code_flag, args=args, cwd=None, log_dir=None,
            )
            if err_msg is not None or v_record is None:
                return _err(err_msg or "Verification log check failed.")
            if v_record.get("exit_code", 0) != 0:
                return _err(f"Verification failed for task '{args.id}': {check_report or 'check failed'}")
            task.setdefault("verifications", []).append(v_record)
        elif eff_check_files or check_code_flag:
            allowed_scopes = [norm for raw in task.get("files", []) if (norm := normalize_path(str(raw)))]
            f_pass, c_pass, reports, chk_err = _run_optional_checks(
                args=args, data=data, allowed_scopes=allowed_scopes, state_path=state_path,
                check_files=eff_check_files, check_code=check_code_flag, cwd=None, log_dir=None,
                task_id=args.id,
            )
            if chk_err is not None:
                return _err(chk_err)
            if f_pass is False or c_pass is False:
                return _err("\n".join(r for r in reports if r))
            latest_pass = next(
                (v for v in reversed(task.get("verifications", []))
                 if isinstance(v, dict) and v.get("exit_code") == 0 and str(v.get("log_sha256") or "").strip()),
                None,
            )
            if isinstance(latest_pass, dict):
                if f_pass is True:
                    latest_pass["file_check_passed"] = True
                if c_pass is True:
                    latest_pass["code_check_passed"] = True

        metrics_arg = getattr(args, "metrics", None)
        if metrics_arg and not verify_log_arg and not probe_log_arg:
            try:
                parsed_metrics = parse_metrics_input(str(metrics_arg))
            except ValueError as exc:
                return _err(str(exc))
            m_passed, _, m_report = evaluate_metrics(parsed_metrics, data.get("metrics", {}))
            if not m_passed:
                return _err(m_report)
            latest_v = task.get("verifications", [])[-1] if task.get("verifications") else None
            if isinstance(latest_v, dict):
                latest_v["metrics"] = parsed_metrics
                latest_v["metric_check_passed"] = True

        if bool(getattr(args, "repro_checked", False)):
            task["repro_checked"] = True

        stale_err: str | None = None
        stale_override: tuple[str, str, str] | None = None
        if vcs == "git":
            stale_err, stale_override = _check_merge_queue_base(args, data, task)
            if stale_err is not None:
                return _err(stale_err)

        reviews = task.setdefault("reviews", [])
        round_num = args.round if args.round is not None else len(reviews) + 1
        now = utc_now()
        reviews.append(
            _build_review_entry(
                workers=workers, owner_name=owner_name, reviewer=reviewer,
                result="pass", review_file=args.review_file, round_num=round_num, now=now,
                lens=lens,
            )
        )
        task["rejection_rounds"] = 0

        done_errors = check_task_done_requirements(data, task)
        if done_errors:
            print(f"Error: Cannot complete task '{args.id}':", file=sys.stderr)
            for err in done_errors:
                print(f"  - {err}", file=sys.stderr)
            return 1

        if stale_override is not None:
            tb_sha, hd_sha, override_reason = stale_override
            append_replan_log(
                data, "stale-base-override", args.id,
                f"tested_base={tb_sha[:12]} head={hd_sha[:12]}", override_reason,
            )
        if skip_file_check:
            append_replan_log(data, "skip-file-check", args.id, "file-scope check skipped", skip_reason)

        owner_w = workers.get(owner_name) if owner_name else None
        task["status"], task["updated_at"] = "done", now
        if args.commit is not None:
            task["commit"] = args.commit
        if isinstance(owner_w, dict) and owner_w.get("model") and str(owner_w["model"]).strip():
            task["completed_model"] = str(owner_w["model"]).strip()

        if args.kill_worker:
            worker_killed, worker_kill_skipped_reason, fatal_err = _try_kill_owner_on_complete(data, args.id, owner_name, now)
            if fatal_err is not None:
                return _err(fatal_err)
        if args.seq is not None:
            record_seq_snapshot(data, args.seq)
        refresh_schedule_cost_snapshots(data, state_path=state_path)
        markdown: str | None = None
        if args.render_out:
            try:
                markdown = get_progress_renderer()(data)
            except ValueError as exc:
                return _err(str(exc))
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)
        if args.render_out and markdown is not None:
            atomic_write_text(Path(args.render_out), markdown)

    print(json.dumps({
        "task": args.id, "status": "done", "reviewer": reviewer, "result": "pass", "lens": lens,
        "round": int(round_num), "commit": task.get("commit"), "owner_worker": owner_name,
        "worker_killed": worker_killed, "worker_kill_skipped_reason": worker_kill_skipped_reason,
        "seq": args.seq, "rendered_to": Path(args.render_out).as_posix() if args.render_out else None,
    }, indent=2))
    emit_jit_hints(data, context="complete-task", stream=sys.stderr)
    return 0
