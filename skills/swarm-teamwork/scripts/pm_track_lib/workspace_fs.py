"""Workspace filesystem/Git diff engine, code_roots metadata-first snapshots, and frozen_paths SHA-256 checks."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from .storage import (
    atomic_write_text,
    compute_file_sha256,
    is_glob_pattern,
    is_milestone_dropped,
    is_task_inactive,
    normalize_path,
    path_matches_scope,
    run_git_cmd,
    sanitize_filename_part,
    utc_now,
)

SNAPSHOT_SKIP_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".tox",
    ".nox",
    ".venv",
    "venv",
    "node_modules",
})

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
    re.compile(r"\bno\s+tests?\s+were\s+found\b", re.IGNORECASE),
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


def resolve_git_commit(repo_dir: str | Path, ref: str, ssh_host: str | None = None) -> str | None:
    """Resolve a git ref to a full commit SHA, or return None if unavailable."""
    proc = run_git_cmd(repo_dir, ["rev-parse", "--verify", f"{ref}^{{commit}}"], ssh_host=ssh_host)
    return (proc.stdout.decode("utf-8", errors="replace").strip() or None) if proc.returncode == 0 else None


def detect_vacuous_probe_output(log_text: str) -> str | None:
    if not log_text:
        return None
    matched = next((m.group(0) for pat in _VACUOUS_PROBE_PATTERNS if (m := pat.search(log_text)) is not None), None)
    if matched is None:
        if _SKIPPED_ONLY_PATTERN.search(log_text) and not any(p.search(log_text) for p in _POSITIVE_PROBE_PATTERNS):
            return "all-skipped test output with zero passing assertions"
        return None
    return None if any(p.search(log_text) for p in _POSITIVE_PROBE_PATTERNS) else matched


def _split_denied(denied_paths: list[str] | None) -> tuple[list[str], list[Path]]:
    rel_denied: list[str] = []
    abs_denied: list[Path] = []
    for raw in denied_paths or []:
        cleaned = str(raw or "").strip()
        if not cleaned:
            continue
        p = Path(cleaned)
        if p.is_absolute():
            try:
                abs_denied.append(p.resolve())
            except OSError:
                continue
        elif (norm := normalize_path(cleaned)):
            rel_denied.append(norm)
    return rel_denied, abs_denied


def _iter_scoped_files(
    repo_dir: Path,
    scopes: list[str] | None,
    *,
    artifact_dir: Path | None = None,
    denied_paths: list[str] | None = None,
) -> list[tuple[str, Path]]:
    """Yield sorted (rel_posix, file_path) matching scopes without walking unrelated huge directories."""
    root = repo_dir.resolve()
    art_root = artifact_dir.resolve() if artifact_dir is not None else None
    prune_art = art_root if art_root is not None and art_root != root and art_root.is_relative_to(root) else None
    rel_denied, abs_denied = _split_denied(denied_paths)

    clean_scopes = [norm for s in (scopes or []) if (norm := normalize_path(str(s)))]
    walk_roots: list[Path] = []
    explicit_files: list[tuple[str, Path]] = []
    glob_scopes: list[str] = []
    dir_scopes: list[str] = []

    if not clean_scopes:
        walk_roots = [root]
    else:
        for sc in clean_scopes:
            if is_glob_pattern(sc):
                glob_scopes.append(sc)
                segs = sc.split("/")
                static_prefix: list[str] = []
                for seg in segs:
                    if any(ch in seg for ch in ("*", "?", "[")):
                        break
                    static_prefix.append(seg)
                base_cand = root / "/".join(static_prefix) if static_prefix else root
                if base_cand.is_dir() and not base_cand.is_symlink():
                    walk_roots.append(base_cand)
            else:
                cand = root / sc
                if cand.is_symlink():
                    continue
                if cand.is_file():
                    explicit_files.append((sc, cand))
                elif cand.is_dir():
                    dir_scopes.append(sc)
                    walk_roots.append(cand)

    def _is_excluded(rel_posix: str, path_obj: Path) -> bool:
        if prune_art is not None:
            try:
                res = path_obj.resolve()
                if res == prune_art or res.is_relative_to(prune_art):
                    return True
            except OSError:
                return True
        if rel_denied and any(path_matches_scope(rel_posix, sc) for sc in rel_denied):
            return True
        if abs_denied:
            try:
                res = path_obj.resolve()
                if any(res == ad or res.is_relative_to(ad) for ad in abs_denied):
                    return True
            except OSError:
                return True
        return False

    collected: dict[str, Path] = {}
    for rel_posix, fpath in explicit_files:
        if fpath.suffix.lower() not in (".pyc", ".pyo") and not _is_excluded(rel_posix, fpath):
            collected[rel_posix] = fpath

    dedup_roots: list[Path] = []
    seen_roots: set[str] = set()
    for wr in walk_roots:
        try:
            key = wr.resolve().as_posix()
        except OSError:
            continue
        if key not in seen_roots:
            seen_roots.add(key)
            dedup_roots.append(wr)

    for wroot in dedup_roots:
        for dirpath, dirnames, filenames in os.walk(wroot, topdown=True, followlinks=False):
            cur = Path(dirpath)
            kept: list[str] = []
            for d in sorted(dirnames):
                if d in SNAPSHOT_SKIP_DIRS:
                    continue
                dpath = cur / d
                if dpath.is_symlink():
                    continue
                try:
                    rel_dir = normalize_path(dpath.relative_to(root).as_posix())
                except ValueError:
                    continue
                if rel_dir and _is_excluded(rel_dir, dpath):
                    continue
                kept.append(d)
            dirnames[:] = kept

            for fname in sorted(filenames):
                fpath = cur / fname
                if fpath.is_symlink() or fpath.suffix.lower() in (".pyc", ".pyo") or not fpath.is_file():
                    continue
                try:
                    rel_posix = normalize_path(fpath.relative_to(root).as_posix())
                except ValueError:
                    continue
                if not rel_posix or _is_excluded(rel_posix, fpath):
                    continue
                if clean_scopes and not (
                    any(path_matches_scope(rel_posix, sc) for sc in dir_scopes)
                    or any(path_matches_scope(rel_posix, sc) for sc in glob_scopes)
                ):
                    continue
                collected[rel_posix] = fpath

    return sorted(collected.items(), key=lambda item: item[0])


def capture_frozen_baseline(
    repo_dir: str | Path,
    frozen_paths: list[str],
    *,
    artifact_dir: Path | None = None,
    denied_paths: list[str] | None = None,
    ssh_host: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Capture SHA-256 baseline for all files matching frozen_paths (active across git, fs, and none)."""
    clean_frozen = [norm for fp in (frozen_paths or []) if (norm := normalize_path(str(fp)))]
    if not clean_frozen:
        return {}
    host = str(ssh_host or "").strip()
    if host:
        return _capture_remote_frozen_baseline(str(repo_dir), clean_frozen, host)
    root = Path(str(repo_dir))
    if not root.is_dir():
        return {}
    baseline: dict[str, dict[str, Any]] = {}
    for rel_posix, fpath in _iter_scoped_files(
        root, clean_frozen, artifact_dir=artifact_dir, denied_paths=denied_paths
    ):
        try:
            st = fpath.stat()
            baseline[rel_posix] = {"size": st.st_size, "sha256": compute_file_sha256(fpath)}
        except OSError:
            continue
    return baseline


def _capture_remote_frozen_baseline(
    repo_dir: str, frozen_paths: list[str], ssh_host: str
) -> dict[str, dict[str, Any]]:
    if shutil.which("ssh") is None:
        return {}
    payload = json.dumps({"repo_dir": repo_dir.replace("\\", "/"), "frozen_paths": frozen_paths})
    script = (
        "import fnmatch, hashlib, json, os, posixpath, sys\n"
        f"cfg = json.loads({payload!r})\n"
        "root = os.path.realpath(cfg['repo_dir'])\n"
        "fps = cfg['frozen_paths']\n"
        "out = {}\n"
        "if os.path.isdir(root):\n"
        "  for dp, dns, fns in os.walk(root, topdown=True, followlinks=False):\n"
        "    dns[:] = [d for d in sorted(dns) if d not in {'.git','__pycache__','.venv','venv','node_modules'}]\n"
        "    for fn in sorted(fns):\n"
        "      fp = os.path.join(dp, fn)\n"
        "      if os.path.islink(fp) or not os.path.isfile(fp): continue\n"
        "      rel = posixpath.normpath(os.path.relpath(fp, root).replace('\\\\', '/'))\n"
        "      if any(rel == s or rel.startswith(s + '/') or fnmatch.fnmatch(rel, s) for s in fps):\n"
        "        h = hashlib.sha256()\n"
        "        with open(fp, 'rb') as fh:\n"
        "          for ch in iter(lambda: fh.read(65536), b''): h.update(ch)\n"
        "        out[rel] = {'size': os.path.getsize(fp), 'sha256': h.hexdigest()}\n"
        "print(json.dumps(out))\n"
    ).encode("utf-8")
    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", ssh_host, "python3", "-B", "-"],
        input=script, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if proc.returncode != 0:
        return {}
    try:
        parsed = json.loads(proc.stdout.decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def verify_frozen_baseline(
    data: dict[str, Any],
    *,
    repo_dir: str | Path | None = None,
    artifact_dir: Path | None = None,
    ssh_host: str | None = None,
) -> list[str]:
    """Verify frozen_paths SHA-256 integrity across all VCS modes (including vcs=none)."""
    frozen_paths = [str(p).strip() for p in (data.get("frozen_paths") or []) if str(p).strip()]
    stored = data.get("frozen_baseline") if isinstance(data.get("frozen_baseline"), dict) else {}
    if not frozen_paths and not stored:
        return []
    eff_repo = str(repo_dir or "").strip() or str(data.get("repo_dir") or "").strip()
    if not eff_repo:
        return []
    eff_ssh = str(ssh_host or "").strip() or str(data.get("ssh_host") or "").strip() or None
    denied = [str(p) for p in (data.get("denied_paths") or []) if isinstance(p, str) and p.strip()]
    live = capture_frozen_baseline(
        eff_repo, frozen_paths, artifact_dir=artifact_dir, denied_paths=denied, ssh_host=eff_ssh
    )
    violations: list[str] = []
    for rel in sorted(set(stored.keys()) | set(live.keys())):
        if rel not in live:
            violations.append(f"Frozen path deleted: {rel}")
        elif rel not in stored:
            violations.append(f"Unexpected file added inside frozen scope: {rel}")
        else:
            old_sha = str((stored.get(rel) or {}).get("sha256") or "")
            new_sha = str((live.get(rel) or {}).get("sha256") or "")
            if old_sha != new_sha:
                violations.append(f"Frozen path modified: {rel} (sha256 {old_sha[:12]} -> {new_sha[:12]})")
    return violations


def find_frozen_violations(touched_paths: list[str], frozen_paths: list[str]) -> list[str]:
    frozen_clean = [norm for fp in (frozen_paths or []) if (norm := normalize_path(str(fp)))]
    if not frozen_clean:
        return []
    return sorted({
        norm_p
        for raw_p in (touched_paths or [])
        if (norm_p := normalize_path(str(raw_p))) and any(path_matches_scope(norm_p, fp) for fp in frozen_clean)
    })


def capture_code_roots_snapshot(
    repo_dir: Path,
    *,
    code_roots: list[str] | None = None,
    artifact_dir: Path | None = None,
    denied_paths: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Walk only code_roots (never unrelated multi-GiB data dirs) and index (size, mtime_ns, sha256)."""
    files: dict[str, dict[str, Any]] = {}
    for rel_posix, fpath in _iter_scoped_files(
        repo_dir, code_roots, artifact_dir=artifact_dir, denied_paths=denied_paths
    ):
        try:
            st = fpath.stat()
            files[rel_posix] = {
                "size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "sha256": compute_file_sha256(fpath),
            }
        except OSError:
            continue
    return files


def get_task_snapshot_path(state_path: Path, task_id: str) -> Path:
    return state_path.resolve().parent / "snapshots" / f"{sanitize_filename_part(task_id)}-pre.json"


def save_task_pre_snapshot(
    state_path: Path, data: dict[str, Any], task_id: str, *, overwrite: bool = False
) -> Path | None:
    vcs = str(data.get("vcs") or "git").strip().lower()
    raw_repo = str(data.get("repo_dir") or "").strip()
    if vcs != "fs" or not raw_repo:
        return None
    snap_path = get_task_snapshot_path(state_path, task_id)
    if not overwrite and snap_path.is_file():
        return snap_path
    repo_path = Path(raw_repo)
    if not repo_path.is_dir():
        raise OSError(f"Repository directory does not exist: {repo_path}")
    code_roots = [str(p) for p in (data.get("code_roots") or []) if isinstance(p, str) and p.strip()]
    denied = [str(p) for p in (data.get("denied_paths") or []) if isinstance(p, str) and p.strip()]
    files = capture_code_roots_snapshot(
        repo_path, code_roots=code_roots, artifact_dir=state_path.resolve().parent, denied_paths=denied
    )
    payload = {
        "task": task_id,
        "repo_dir": repo_path.resolve().as_posix(),
        "code_roots": code_roots,
        "captured_at": utc_now(),
        "files": files,
    }
    atomic_write_text(snap_path, json.dumps(payload, indent=2, sort_keys=False) + "\n")
    return snap_path


def diff_task_snapshot(
    pre_manifest_path: Path,
    repo_dir: Path,
    *,
    code_roots: list[str] | None = None,
    artifact_dir: Path | None = None,
    denied_paths: list[str] | None = None,
) -> list[str]:
    """Metadata-first diff over code_roots: reads 0 bytes when (size, mtime_ns) matches baseline."""
    payload = json.loads(pre_manifest_path.read_text(encoding="utf-8"))
    pre_files = payload.get("files") if isinstance(payload, dict) and isinstance(payload.get("files"), dict) else {}
    eff_roots = code_roots if code_roots is not None else (
        payload.get("code_roots") if isinstance(payload, dict) and isinstance(payload.get("code_roots"), list) else None
    )
    live_items = dict(
        _iter_scoped_files(repo_dir, eff_roots, artifact_dir=artifact_dir, denied_paths=denied_paths)
    )

    changed: list[str] = []
    for rel in sorted(set(pre_files.keys()) | set(live_items.keys())):
        if rel not in pre_files or rel not in live_items:
            changed.append(rel)
            continue
        pre_meta = pre_files.get(rel)
        fpath = live_items[rel]
        try:
            st = fpath.stat()
        except OSError:
            changed.append(rel)
            continue
        if (
            isinstance(pre_meta, dict)
            and pre_meta.get("size") == st.st_size
            and pre_meta.get("mtime_ns") == st.st_mtime_ns
        ):
            continue
        try:
            cur_sha = compute_file_sha256(fpath)
        except OSError:
            changed.append(rel)
            continue
        if not isinstance(pre_meta, dict) or pre_meta.get("sha256") != cur_sha:
            changed.append(rel)
    return changed


def _unquote_git_path(raw: bytes) -> str:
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
    return (decoded[len(strip_prefix) :] if decoded.startswith(strip_prefix) else decoded) or None


def parse_patch_header_paths(raw: bytes) -> list[str]:
    paths: list[str] = []
    lines = [line.rstrip(b"\r") for line in raw.split(b"\n")]
    in_hdr, old_rem, new_rem, idx, total = False, 0, 0, 0, len(lines)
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
            in_hdr = False
        elif line.startswith(b"diff --git "):
            in_hdr = True
        elif line == b"GIT binary patch":
            in_hdr = False
        elif in_hdr:
            for pref in (b"rename from ", b"rename to ", b"copy from ", b"copy to "):
                if line.startswith(pref):
                    if (ex := _unquote_git_path(line[len(pref) :])):
                        paths.append(ex)
                    break
        elif line.startswith(b"--- ") and idx + 1 < total and lines[idx + 1].startswith(b"+++ "):
            for cand in (
                _extract_unified_header_path(line[4:], "a/"),
                _extract_unified_header_path(lines[idx + 1][4:], "b/"),
            ):
                if cand:
                    paths.append(cand)
            idx += 2
            continue
        idx += 1
    return paths


def _parse_git_status_z(raw: bytes) -> list[str]:
    paths: list[str] = []
    tokens, idx = raw.split(b"\x00"), 0
    while idx < len(tokens):
        tok = tokens[idx]
        if len(tok) < 4:
            idx += 1
            continue
        xy = tok[:2].decode("ascii", errors="replace")
        p = tok[3:].decode("utf-8", errors="replace")
        if p:
            paths.append(p)
        if ("R" in xy or "C" in xy) and idx + 1 < len(tokens) and tokens[idx + 1]:
            paths.append(tokens[idx + 1].decode("utf-8", errors="replace"))
            idx += 2
        else:
            idx += 1
    return paths


def _validate_patch_has_diff_content(raw: bytes) -> str | None:
    lines = [line.rstrip(b"\r") for line in raw.split(b"\n")]
    has_header = False
    has_body = False
    for idx, line in enumerate(lines):
        if line.startswith(b"diff --git ") or (
            line.startswith(b"--- ") and idx + 1 < len(lines) and lines[idx + 1].startswith(b"+++ ")
        ):
            has_header = True
        if (
            _HUNK_HEADER_RE.match(line)
            or line == b"GIT binary patch"
            or line.startswith((b"Binary files ", b"rename to ", b"copy to ", b"new file mode ", b"deleted file mode "))
        ):
            has_body = True
    if has_header and not has_body:
        return "patch file contains file headers without diff hunks or binary/mode records (synthetic header-only patches are rejected)"
    return None


def _collect_concurrent_sibling_scopes(
    data: dict[str, Any], task_id: str, pre_captured_at: str
) -> list[str]:
    milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    dropped_ms = {mid for mid, m in milestones.items() if isinstance(m, dict) and is_milestone_dropped(m)}
    scopes: list[str] = []
    seen: set[str] = set()
    for other_id, other in sorted((data.get("tasks") or {}).items()):
        if other_id == task_id or not isinstance(other, dict) or is_task_inactive(other) or other.get("milestone") in dropped_ms:
            continue
        st = str(other.get("status") or "todo").strip().lower()
        started = (
            st in ("in_progress", "in_review", "blocked", "done")
            or bool(str(other.get("owner_worker") or "").strip())
            or bool(other.get("verifications"))
            or bool(other.get("reviews"))
        )
        if not started:
            continue
        if st == "done" and pre_captured_at:
            other_updated = str(other.get("updated_at") or "").strip()
            if other_updated and other_updated < pre_captured_at:
                continue
        for raw_f in other.get("files") or []:
            if (norm := normalize_path(str(raw_f))) and norm not in seen:
                seen.add(norm)
                scopes.append(norm)
    return scopes


def check_task_file_scope(
    data: dict[str, Any],
    *,
    task_id: str,
    allowed_scopes: list[str],
    repo_dir: str | Path,
    state_path: Path | None = None,
    base_ref: str | None = None,
    patch_file: str | None = None,
    commit_sha: str | None = None,
    ssh_host: str | None = None,
) -> tuple[bool, str]:
    """Check task file ownership scope and always-on frozen_paths SHA-256 baseline."""
    vcs_mode = str(data.get("vcs") or "git").strip().lower()
    art_dir = state_path.resolve().parent if state_path is not None else None
    frozen_paths = [str(p) for p in (data.get("frozen_paths") or []) if isinstance(p, str) and p.strip()]
    denied_paths = [str(p) for p in (data.get("denied_paths") or []) if isinstance(p, str) and p.strip()]
    code_roots = [str(p) for p in (data.get("code_roots") or []) if isinstance(p, str) and p.strip()]
    host = str(ssh_host or "").strip() or None

    baseline_viols = verify_frozen_baseline(data, repo_dir=repo_dir, artifact_dir=art_dir, ssh_host=host)
    if baseline_viols:
        return False, "[pm_track --check-files] FAILED (frozen_paths baseline):\n" + "\n".join(f"  - {v}" for v in baseline_viols)

    patch_touched: list[str] = []
    if patch_file is not None:
        pp = Path(patch_file)
        if not pp.is_file():
            return False, f"[pm_track --check-files] FAILED: patch file not found: {patch_file}"
        patch_bytes = pp.read_bytes()
        if (perr := _validate_patch_has_diff_content(patch_bytes)) is not None:
            return False, f"[pm_track --check-files] FAILED: {perr}."
        patch_touched = sorted({norm for p in parse_patch_header_paths(patch_bytes) if (norm := normalize_path(p))})
        patch_frozen = find_frozen_violations(patch_touched, frozen_paths)
        if patch_frozen:
            return False, "[pm_track --check-files] FAILED: modified frozen_paths: " + ", ".join(patch_frozen)
        if allowed_scopes:
            patch_oos = [p for p in patch_touched if not any(path_matches_scope(p, sc) for sc in allowed_scopes)]
            if patch_oos:
                return False, "[pm_track --check-files] FAILED: modified files outside task scope: " + ", ".join(patch_oos)
        if vcs_mode != "fs":
            return True, f"[pm_track --check-files] PASSED: {len(patch_touched)} touched file(s) within scope and frozen_paths intact."

    if vcs_mode == "none":
        return True, "[pm_track --check-files] PASSED: frozen_paths baseline intact (vcs=none)."

    if vcs_mode == "fs":
        if state_path is None or not task_id:
            return False, "[pm_track --check-files] FAILED: vcs=fs requires state_path and task_id."
        pre_path = get_task_snapshot_path(state_path, task_id)
        if not pre_path.is_file():
            return False, (
                f"[pm_track --check-files] FAILED: missing pre-task snapshot at '{pre_path.as_posix()}'. "
                "Spawn an author or transition the task to in_progress first."
            )
        try:
            pre_meta = json.loads(pre_path.read_text(encoding="utf-8"))
            pre_captured_at = str(pre_meta.get("captured_at") or "").strip() if isinstance(pre_meta, dict) else ""
            raw_disk = diff_task_snapshot(
                pre_path, Path(str(repo_dir)), code_roots=code_roots, artifact_dir=art_dir, denied_paths=denied_paths
            )
        except (OSError, ValueError) as exc:
            return False, f"[pm_track --check-files] FAILED: code_roots diff failed: {exc}"
        disk_touched = sorted({norm for p in raw_disk if (norm := normalize_path(p))})
        disk_frozen = find_frozen_violations(disk_touched, frozen_paths)
        if disk_frozen:
            return False, "[pm_track --check-files] FAILED: modified frozen_paths: " + ", ".join(disk_frozen)
        if allowed_scopes:
            sibling_scopes = _collect_concurrent_sibling_scopes(data, task_id, pre_captured_at)
            own_touched = [p for p in disk_touched if any(path_matches_scope(p, sc) for sc in allowed_scopes)]
            sibling_excluded = [
                p for p in disk_touched
                if p not in own_touched and any(path_matches_scope(p, sc) for sc in sibling_scopes)
            ]
            out_of_scope = [p for p in disk_touched if p not in own_touched and p not in sibling_excluded]
            if out_of_scope:
                return False, "[pm_track --check-files] FAILED: modified files outside task scope: " + ", ".join(out_of_scope)
            sib_note = f" ({len(sibling_excluded)} concurrent sibling file(s) excluded)" if sibling_excluded else ""
            return True, f"[pm_track --check-files] PASSED: {len(own_touched)} touched file(s) within scope{sib_note} and frozen_paths intact."
        return True, f"[pm_track --check-files] PASSED: {len(disk_touched)} touched file(s) within scope and frozen_paths intact."

    raw_paths: list[str] = []
    req_bin = "ssh" if host else "git"
    if shutil.which(req_bin) is None:
        return False, f"[pm_track --check-files] FAILED: {req_bin} executable not found on PATH."
    rev = run_git_cmd(repo_dir, ["rev-parse", "--show-toplevel"], ssh_host=host)
    if rev.returncode != 0:
        return False, f"[pm_track --check-files] FAILED: not a git repository: {repo_dir}"
    if commit_sha:
        diff_args = ["diff-tree", "--no-commit-id", "--name-only", "-r", "-z", commit_sha]
    elif base_ref:
        diff_args = ["diff", "--name-only", "-z", f"{base_ref}..HEAD"]
    else:
        diff_args = []
    if diff_args:
        dp = run_git_cmd(repo_dir, diff_args, ssh_host=host)
        if dp.returncode != 0:
            return False, f"[pm_track --check-files] FAILED: git diff failed: {dp.stderr.decode('utf-8', errors='replace').strip()}"
        raw_paths.extend(t.decode("utf-8", errors="replace") for t in (dp.stdout or b"").split(b"\x00") if t)
    if not commit_sha:
        st = run_git_cmd(repo_dir, ["status", "--porcelain=v1", "-z"], ssh_host=host)
        if st.returncode == 0:
            raw_paths.extend(_parse_git_status_z(st.stdout or b""))

    touched = sorted({norm for p in raw_paths if (norm := normalize_path(p))})
    frozen_hits = find_frozen_violations(touched, frozen_paths)
    if frozen_hits:
        return False, "[pm_track --check-files] FAILED: modified frozen_paths: " + ", ".join(frozen_hits)
    if allowed_scopes:
        out_of_scope = [p for p in touched if not any(path_matches_scope(p, sc) for sc in allowed_scopes)]
        if out_of_scope:
            return False, "[pm_track --check-files] FAILED: modified files outside task scope: " + ", ".join(out_of_scope)
    return True, f"[pm_track --check-files] PASSED: {len(touched)} touched file(s) within scope and frozen_paths intact."
