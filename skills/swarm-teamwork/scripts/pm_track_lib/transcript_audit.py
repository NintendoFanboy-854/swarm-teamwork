"""Host members.json discovery and chunked transcript tool-call boundary auditor (Ground Truth A)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Iterator

from .roles import (
    BLIND_GOVERNANCE_FILES,
    ROLE_SPECS,
    all_bundled_guide_paths,
    canonicalize_role,
)
from .storage import (
    normalize_path,
    path_matches_scope,
    sanitize_filename_part,
)

_SAFE_CONV_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_BRAIN_UUID_RE = re.compile(r"brain/([0-9a-f-]{36})", re.IGNORECASE)
_SUBAGENT_WORKER_ROLE_RE = re.compile(r"^Swarm Worker \(([^)]+)\)$")
_REPARSE_TAGS = frozenset(
    tag
    for tag in (
        getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0),
        getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0),
    )
    if tag
)
_READ_PATH_TOOLS = frozenset({
    "read_file", "view_file", "list_dir",
    "grep_search", "find_by_name", "view_file_outline", "view_code_item",
})
_WRITE_PATH_TOOLS = frozenset({
    "write_file", "edit_file", "write_to_file",
    "replace_file_content", "multi_replace_file_content",
})
_PATH_ARG_KEYS = (
    "Path", "AbsolutePath", "TargetFile", "FilePath", "SearchPath",
    "DirectoryPath", "SearchDirectory", "path", "target_file", "directory",
)
_PROTECTED_LEAD_WRITES = frozenset({"request.md", "schedule.json", "progress.md", "handoff.md"})


def is_safe_conv_id(conv_id: str) -> bool:
    cleaned = str(conv_id or "").strip()
    return bool(_SAFE_CONV_ID_RE.fullmatch(cleaned)) and ".." not in cleaned


def is_safe_path_under(base: Path, target: Path) -> bool:
    try:
        rel = target.relative_to(base)
    except ValueError:
        return False
    cur = base
    try:
        for step in (None, *rel.parts):
            if step is not None:
                cur = cur / step
            if cur.is_symlink():
                return False
            if _REPARSE_TAGS and getattr(os.lstat(cur), "st_reparse_tag", 0) in _REPARSE_TAGS:
                return False
        return target.resolve().is_relative_to(base.resolve())
    except OSError:
        return False


def resolve_transcript_files(
    conv_id: str,
    transcript_dir: Path | str | None = None,
    *,
    prefer_full: bool = True,
) -> list[Path]:
    """Resolve safe flat or chunked transcript JSONL files, preferring untruncated transcript_full."""
    cleaned = str(conv_id or "").strip()
    if not is_safe_conv_id(cleaned):
        return []
    if transcript_dir is not None and str(transcript_dir).strip():
        base = Path(str(transcript_dir).strip())
        flat_full = [
            base / cleaned / ".system_generated" / "logs" / "transcript_full.jsonl",
            base / cleaned / "transcript_full.jsonl",
            base / f"{cleaned}_full.jsonl",
        ]
        flat_compact = [
            base / f"{cleaned}.jsonl",
            base / cleaned / ".system_generated" / "logs" / "transcript.jsonl",
            base / cleaned / "transcript.jsonl",
        ]
    else:
        base = Path.home() / ".gemini" / "antigravity" / "brain"
        flat_full = [base / cleaned / ".system_generated" / "logs" / "transcript_full.jsonl"]
        flat_compact = [base / cleaned / ".system_generated" / "logs" / "transcript.jsonl"]

    chunk_full = base / cleaned / ".system_generated" / "logs" / "chunks" / "transcript_full"
    chunk_compact = base / cleaned / ".system_generated" / "logs" / "chunks" / "transcript"

    search_order = (
        [("flat", flat_full), ("chunks", [chunk_full]), ("flat", flat_compact), ("chunks", [chunk_compact])]
        if prefer_full
        else [("flat", flat_compact), ("chunks", [chunk_compact]), ("flat", flat_full), ("chunks", [chunk_full])]
    )
    for kind, cands in search_order:
        for cand in cands:
            try:
                if not is_safe_path_under(base, cand):
                    continue
                if kind == "flat" and cand.is_file():
                    return [cand]
                if kind == "chunks" and cand.is_dir():
                    chunks = sorted(
                        (p for p in cand.iterdir() if p.suffix.lower() == ".jsonl" and is_safe_path_under(base, p) and p.is_file()),
                        key=lambda p: p.name,
                    )
                    if chunks:
                        return chunks
            except OSError:
                continue
    return []


def iter_transcript_records(files: list[Path]) -> Iterator[dict[str, Any]]:
    """Stream JSON records across flat or byte-sliced chunked JSONL files."""
    if not files:
        return
    carry = b""
    try:
        for fpath in files:
            with fpath.open("rb") as handle:
                while chunk := handle.read(65536):
                    parts = (carry + chunk).split(b"\n")
                    carry = parts[-1]
                    for raw_line in parts[:-1]:
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(rec, dict):
                            yield rec
        if carry.strip():
            line = carry.decode("utf-8", errors="replace").strip()
            try:
                rec = json.loads(line)
                if isinstance(rec, dict):
                    yield rec
            except json.JSONDecodeError:
                pass
    except OSError:
        return


def _extract_brain_uuids(
    data: dict[str, Any],
    arch_workers: dict[str, dict[str, Any]],
    arch_tasks: dict[str, dict[str, Any]],
    state_path: Path | None,
    artifact_dir: Path | str | None,
) -> list[str]:
    raw_paths: list[str] = []
    if state_path is not None:
        raw_paths.append(str(state_path))
    if artifact_dir is not None and str(artifact_dir).strip():
        raw_paths.append(str(artifact_dir).strip())
    anchor = data.get("request_anchor")
    if isinstance(anchor, dict) and isinstance(anchor.get("request_file"), str):
        raw_paths.append(anchor["request_file"])
    for src_w in (data.get("workers"), arch_workers):
        if isinstance(src_w, dict):
            for wrec in src_w.values():
                if isinstance(wrec, dict) and isinstance(wrec.get("artifact_dir"), str):
                    raw_paths.append(wrec["artifact_dir"])
    for src_t in (data.get("tasks"), arch_tasks):
        if isinstance(src_t, dict):
            for trec in src_t.values():
                if not isinstance(trec, dict):
                    continue
                for v in trec.get("verifications") or []:
                    if isinstance(v, dict) and isinstance(v.get("log_path"), str):
                        raw_paths.append(v["log_path"])
                for r in trec.get("reviews") or []:
                    if isinstance(r, dict) and isinstance(r.get("review_file"), str):
                        raw_paths.append(r["review_file"])
    uuids: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        for match in _BRAIN_UUID_RE.finditer(raw.replace("\\", "/")):
            uid = match.group(1)
            if uid.lower() not in seen and is_safe_conv_id(uid):
                seen.add(uid.lower())
                uuids.append(uid)
    return uuids


def discover_swarm_members(
    data: dict[str, Any],
    arch_workers: dict[str, dict[str, Any]] | None = None,
    arch_tasks: dict[str, dict[str, Any]] | None = None,
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
    transcript_dir: Path | str | None = None,
) -> tuple[dict[str, dict[str, str]], Path | None]:
    """Discover member_name -> {conversation_id, model} from .system_generated/swarm/members.json and subagents/*.json."""
    sysgen_dirs: list[Path] = []
    seen_sysgen: set[str] = set()
    inferred_brain_root: Path | None = None

    def _register(cand_base: Path, sg: Path, broot: Path | None) -> None:
        nonlocal inferred_brain_root
        try:
            if not is_safe_path_under(cand_base, sg) or not sg.is_dir():
                return
            key = sg.resolve().as_posix()
        except OSError:
            return
        if key not in seen_sysgen:
            seen_sysgen.add(key)
            sysgen_dirs.append(sg)
            if inferred_brain_root is None and broot is not None:
                inferred_brain_root = broot

    starts: list[Path] = []
    if state_path is not None:
        starts.append(state_path.parent)
    if artifact_dir is not None and str(artifact_dir).strip():
        starts.append(Path(str(artifact_dir).strip()))

    for start in starts:
        try:
            cur = start.resolve()
        except OSError:
            continue
        for _ in range(8):
            sg = cur / ".system_generated"
            try:
                has_meta = (sg / "swarm" / "members.json").is_file() or (sg / "subagents").is_dir()
            except OSError:
                has_meta = False
            if has_meta:
                _register(cur, sg, cur.parent if cur.parent != cur else None)
                break
            if cur.parent == cur:
                break
            cur = cur.parent

    if not sysgen_dirs:
        brain_root = (
            Path(str(transcript_dir).strip())
            if transcript_dir is not None and str(transcript_dir).strip()
            else (Path.home() / ".gemini" / "antigravity" / "brain")
        )
        for uid in _extract_brain_uuids(data, arch_workers or {}, arch_tasks or {}, state_path, artifact_dir):
            sg = brain_root / uid / ".system_generated"
            try:
                if (sg / "swarm" / "members.json").is_file() or (sg / "subagents").is_dir():
                    _register(brain_root, sg, brain_root)
            except OSError:
                continue

    discovered: dict[str, dict[str, str]] = {}
    for sg in sysgen_dirs:
        mfile = sg / "swarm" / "members.json"
        try:
            if is_safe_path_under(sg, mfile) and mfile.is_file():
                payload = json.loads(mfile.read_text(encoding="utf-8", errors="replace"))
                members = payload.get("members") if isinstance(payload, dict) else None
                if isinstance(members, dict):
                    for mname, mrec in members.items():
                        if not isinstance(mrec, dict):
                            continue
                        clean_name = str(mname or "").strip()
                        cid = str(mrec.get("conversation_id") or "").strip()
                        mod = str(mrec.get("applied_model") or mrec.get("model") or "").strip()
                        if clean_name and is_safe_conv_id(cid):
                            prev = discovered.get(clean_name)
                            if prev is None:
                                discovered[clean_name] = {"conversation_id": cid, "model": mod}
                            elif not prev.get("model") and mod:
                                prev["model"] = mod
        except (OSError, json.JSONDecodeError):
            pass

        sdir = sg / "subagents"
        try:
            if is_safe_path_under(sg, sdir) and sdir.is_dir():
                for sf in sorted(sdir.iterdir(), key=lambda p: p.name):
                    if sf.suffix.lower() != ".json" or not is_safe_path_under(sg, sf) or not sf.is_file():
                        continue
                    try:
                        rec = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
                    except (OSError, json.JSONDecodeError):
                        continue
                    if not isinstance(rec, dict):
                        continue
                    desc = rec.get("subagentDescriptor")
                    role_str = str(desc.get("role") or "").strip() if isinstance(desc, dict) else ""
                    m = _SUBAGENT_WORKER_ROLE_RE.match(role_str)
                    cid = str(rec.get("conversationId") or rec.get("conversation_id") or "").strip()
                    if m and is_safe_conv_id(cid):
                        clean_name = m.group(1).strip()
                        if clean_name and clean_name not in discovered:
                            discovered[clean_name] = {"conversation_id": cid, "model": ""}
        except OSError:
            pass

    return discovered, inferred_brain_root


def _unwrap_arg_val(val: Any) -> Any:
    """Unwrap double-JSON-encoded string values found in compact chunks/transcript/*.jsonl."""
    if isinstance(val, str) and len(val) >= 2 and val[0] in ('"', "[", "{") and val[-1] in ('"', "]", "}"):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return val
    return val


def _extract_paths_from_args(args: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for key in _PATH_ARG_KEYS:
        if key not in args:
            continue
        raw = _unwrap_arg_val(args[key])
        if isinstance(raw, str) and raw.strip():
            found.append(raw.strip())
    raw_list = _unwrap_arg_val(args.get("Paths")) if "Paths" in args else None
    if isinstance(raw_list, list):
        for item in raw_list:
            unwrapped = _unwrap_arg_val(item)
            if isinstance(unwrapped, str) and unwrapped.strip():
                found.append(unwrapped.strip())
    return found


def _resolve_target(raw_path: str, repo_dir: Path | None) -> Path | None:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return None
    try:
        p = Path(cleaned)
        if not p.is_absolute() and repo_dir is not None:
            p = repo_dir / p
        return p.resolve()
    except OSError:
        return None


def _is_under_any(target: Path, roots: list[Path]) -> bool:
    return any(target == r or target.is_relative_to(r) for r in roots)


def _antigravity_app_data_dir() -> Path:
    env_dir = str(os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".gemini" / "antigravity").resolve()


def _allowed_skill_roots(canon_role: str, repo_dir: Path | None, art_dir: Path) -> list[Path]:
    """Return read-only global skill roots safe for restricted roles (never overlapping repo or artifacts)."""
    app_data = _antigravity_app_data_dir()
    cands: list[Path] = [
        (Path.home() / ".agents" / "skills").resolve(),
        (app_data / "skills").resolve(),
    ]
    if canon_role == "monitor":
        cands.append((app_data / "builtin" / "skills" / "swarm_monitor").resolve())
    safe: list[Path] = []
    for cand in cands:
        if cand == art_dir or cand.is_relative_to(art_dir) or art_dir.is_relative_to(cand):
            continue
        if repo_dir is not None and (cand == repo_dir or cand.is_relative_to(repo_dir) or repo_dir.is_relative_to(cand)):
            continue
        if cand not in safe:
            safe.append(cand)
    return safe


def _resolve_denied_targets(
    data: dict[str, Any], worker_rec: dict[str, Any], repo_dir: Path | None
) -> tuple[list[str], list[Path]]:
    rel_scopes: list[str] = []
    abs_paths: list[Path] = []
    raw_list = list(data.get("denied_paths") or []) + list(worker_rec.get("denied_read_paths") or [])
    for raw in raw_list:
        cleaned = str(raw or "").strip()
        if not cleaned:
            continue
        p = Path(cleaned)
        if p.is_absolute():
            try:
                abs_paths.append(p.resolve())
            except OSError:
                continue
        elif (norm := normalize_path(cleaned)):
            rel_scopes.append(norm)
            if repo_dir is not None:
                try:
                    abs_paths.append((repo_dir / norm).resolve())
                except OSError:
                    pass
    return rel_scopes, abs_paths


def audit_worker_transcript(
    worker_name: str,
    worker_rec: dict[str, Any],
    data: dict[str, Any],
    *,
    state_path: Path,
    transcript_dir: Path | str | None = None,
    discovered_members: dict[str, dict[str, str]] | None = None,
    brain_root: Path | None = None,
    require_transcript: bool = False,
) -> dict[str, Any]:
    """Audit a worker's recorded host transcript tool_calls against closed ROLE_SPECS."""
    raw_role = str(worker_rec.get("role") or "").strip()
    canon_role = canonicalize_role(raw_role, worker_name=worker_name)
    if canon_role is None:
        return {
            "worker": worker_name,
            "role": raw_role,
            "conversation_id": "",
            "status": "failed",
            "tool_calls_checked": 0,
            "violations": [f"Worker '{worker_name}' has unknown role '{raw_role}'."],
        }
    spec = ROLE_SPECS[canon_role]
    disc_map = discovered_members
    eff_brain = brain_root
    if disc_map is None:
        disc_map, eff_brain = discover_swarm_members(
            data, state_path=state_path, transcript_dir=transcript_dir
        )
    conv_id = str(worker_rec.get("conversation_id") or "").strip()
    if not conv_id and worker_name in disc_map:
        conv_id = str(disc_map[worker_name].get("conversation_id") or "").strip()

    eff_tdir = transcript_dir if (transcript_dir is not None and str(transcript_dir).strip()) else eff_brain
    files = resolve_transcript_files(conv_id, transcript_dir=eff_tdir, prefer_full=True) if conv_id else []
    if not files:
        if require_transcript or (conv_id and eff_tdir is not None):
            return {
                "worker": worker_name,
                "role": canon_role,
                "conversation_id": conv_id,
                "status": "failed",
                "tool_calls_checked": 0,
                "violations": [
                    f"Missing host transcript for worker '{worker_name}' (role '{canon_role}', conv_id='{conv_id or 'unresolved'}')."
                ],
            }
        return {
            "worker": worker_name,
            "role": canon_role,
            "conversation_id": conv_id,
            "status": "skipped_no_host_logs",
            "tool_calls_checked": 0,
            "violations": [],
        }

    art_dir = Path(str(worker_rec.get("artifact_dir") or state_path.resolve().parent)).resolve()
    repo_raw = str(data.get("repo_dir") or "").strip()
    repo_dir = Path(repo_raw).resolve() if repo_raw else None
    safe_worker = sanitize_filename_part(worker_name)
    archive_dir = (art_dir / "archive").resolve()
    isolated_root = (art_dir / "isolated").resolve()
    reviews_dir = (art_dir / "reviews").resolve()
    logs_dir = (art_dir / "logs").resolve()
    patches_dir = (art_dir / "patches").resolve()
    worker_tmp = (art_dir / "tmp" / safe_worker).resolve()
    rel_denied, abs_denied = _resolve_denied_targets(data, worker_rec, repo_dir)
    frozen_paths = [str(p) for p in (data.get("frozen_paths") or []) if isinstance(p, str) and p.strip()]

    owned_scopes: list[str] = []
    tasks_map = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    assigned_tids = set(str(t) for t in (worker_rec.get("assigned_tasks") or []) if str(t).strip())
    for tid, trec in tasks_map.items():
        if isinstance(trec, dict) and (trec.get("owner_worker") == worker_name or tid in assigned_tids):
            for fp in trec.get("files") or []:
                if (norm := normalize_path(str(fp))):
                    owned_scopes.append(norm)

    brief_override = str(worker_rec.get("brief_path") or "").strip()
    skill_roots = _allowed_skill_roots(canon_role, repo_dir, art_dir)

    iso_allowed_reads: list[Path] = []
    if canon_role == "isolated-reviewer":
        raw_ar = list(worker_rec.get("allowed_read_paths") or []) + all_bundled_guide_paths(
            "verifier-guide.md", "technical-writing-guide.md"
        )
        raw_ar.append((art_dir / "briefs" / f"{safe_worker}.md").resolve().as_posix())
        if brief_override:
            raw_ar.append(brief_override)
        for tid in assigned_tids:
            raw_ar.append((isolated_root / sanitize_filename_part(tid)).resolve().as_posix())
            raw_ar.append((art_dir / "briefs" / f"{sanitize_filename_part(tid)}-isolated-reviewer.md").resolve().as_posix())
        for item in raw_ar:
            if (rp := _resolve_target(str(item), repo_dir)) is not None:
                iso_allowed_reads.append(rp)
        iso_allowed_reads.extend(skill_roots)

    critic_allowed_reads: list[Path] = []
    if canon_role == "critic":
        raw_cr = [
            art_dir / "REQUEST.md",
            art_dir / "CODEBASE_MAP.md",
            art_dir / "briefs" / f"{safe_worker}.md",
            worker_tmp,
            *[Path(p) for p in all_bundled_guide_paths("verifier-guide.md", "technical-writing-guide.md")],
        ]
        if brief_override and (bp := _resolve_target(brief_override, repo_dir)) is not None:
            raw_cr.append(bp)
        critic_allowed_reads = [p.resolve() for p in raw_cr] + skill_roots

    mon_allowed_reads: list[Path] = []
    if canon_role == "monitor":
        raw_mr = [
            art_dir / "briefs" / f"{safe_worker}.md",
            *[Path(p) for p in all_bundled_guide_paths("monitor-guide.md")],
        ]
        if brief_override and (bp := _resolve_target(brief_override, repo_dir)) is not None:
            raw_mr.append(bp)
        mon_allowed_reads = [p.resolve() for p in raw_mr] + skill_roots

    violations: list[str] = []
    checked = 0

    for rec in iter_transcript_records(files):
        if rec.get("source") != "MODEL":
            continue
        tcs = rec.get("tool_calls")
        if not isinstance(tcs, list):
            continue
        step = rec.get("step_index", "?")
        for tc in tcs:
            if not isinstance(tc, dict):
                continue
            tname = str(tc.get("name") or "").strip()
            if not tname:
                continue
            checked += 1
            raw_args = tc.get("args")
            args = raw_args if isinstance(raw_args, dict) else {}

            if tname in spec.denied_tools:
                violations.append(f"step {step}: role '{canon_role}' called forbidden tool '{tname}'.")
                continue

            if tname == "swarm":
                action = str(_unwrap_arg_val(args.get("action")) or "").strip().lower()
                if action in spec.denied_swarm_actions:
                    violations.append(f"step {step}: role '{canon_role}' called forbidden swarm action '{action}'.")
                continue

            paths = _extract_paths_from_args(args)
            if tname in _READ_PATH_TOOLS:
                for raw_p in paths:
                    resolved = _resolve_target(raw_p, repo_dir)
                    if resolved is None:
                        continue
                    rel_repo = (
                        normalize_path(resolved.relative_to(repo_dir).as_posix())
                        if repo_dir is not None and resolved.is_relative_to(repo_dir)
                        else ""
                    )
                    if resolved == archive_dir or resolved.is_relative_to(archive_dir):
                        violations.append(f"step {step}: role '{canon_role}' read archived path '{raw_p}'.")
                        continue
                    if _is_under_any(resolved, abs_denied) or (
                        rel_repo and any(path_matches_scope(rel_repo, sc) for sc in rel_denied)
                    ):
                        violations.append(f"step {step}: role '{canon_role}' read denied path '{raw_p}'.")
                        continue
                    if spec.deny_blind_governance_reads and resolved.parent == art_dir and resolved.name.lower() in BLIND_GOVERNANCE_FILES:
                        violations.append(f"step {step}: role '{canon_role}' read blind governance file '{resolved.name}'.")
                        continue
                    if canon_role == "isolated-reviewer":
                        if not _is_under_any(resolved, iso_allowed_reads):
                            violations.append(f"step {step}: isolated-reviewer read outside staged allowlist: '{raw_p}'.")
                    elif canon_role == "critic":
                        if not _is_under_any(resolved, critic_allowed_reads):
                            violations.append(f"step {step}: critic read outside REQUEST/CODEBASE_MAP/guide allowlist: '{raw_p}'.")
                    elif canon_role == "monitor":
                        if not _is_under_any(resolved, mon_allowed_reads):
                            violations.append(f"step {step}: monitor read outside brief/guide/skill allowlist: '{raw_p}'.")
                    elif spec.is_author:
                        if resolved == isolated_root or resolved.is_relative_to(isolated_root):
                            violations.append(f"step {step}: author role '{canon_role}' read isolated review path '{raw_p}'.")

            if tname in _WRITE_PATH_TOOLS:
                for raw_p in paths:
                    resolved = _resolve_target(raw_p, repo_dir)
                    if resolved is None:
                        continue
                    rel_repo = (
                        normalize_path(resolved.relative_to(repo_dir).as_posix())
                        if repo_dir is not None and resolved.is_relative_to(repo_dir)
                        else ""
                    )
                    if spec.forbid_repo_writes and repo_dir is not None and resolved.is_relative_to(repo_dir) and not resolved.is_relative_to(art_dir):
                        violations.append(f"step {step}: role '{canon_role}' directly wrote repository path '{raw_p}'.")
                        continue
                    if canon_role == "lead" and resolved.parent == art_dir and resolved.name.lower() in _PROTECTED_LEAD_WRITES:
                        violations.append(f"step {step}: lead directly wrote protected file '{resolved.name}'.")
                        continue
                    if spec.is_author:
                        if rel_repo and any(path_matches_scope(rel_repo, fp) for fp in frozen_paths):
                            violations.append(f"step {step}: author wrote frozen path '{rel_repo}'.")
                            continue
                        if _is_under_any(resolved, abs_denied) or (
                            rel_repo and any(path_matches_scope(rel_repo, sc) for sc in rel_denied)
                        ):
                            violations.append(f"step {step}: author wrote denied path '{raw_p}'.")
                            continue
                        if resolved.is_relative_to(art_dir):
                            if not _is_under_any(resolved, [patches_dir, logs_dir, worker_tmp]):
                                violations.append(f"step {step}: author wrote forbidden artifact path '{raw_p}'.")
                        elif rel_repo and owned_scopes and not any(path_matches_scope(rel_repo, sc) for sc in owned_scopes):
                            violations.append(f"step {step}: author wrote out-of-scope repo file '{rel_repo}'.")
                    elif canon_role in ("verifier", "challenger", "sec-auditor", "final-auditor"):
                        if not _is_under_any(resolved, [reviews_dir, logs_dir, worker_tmp]):
                            violations.append(f"step {step}: reviewer role '{canon_role}' wrote outside reviews/logs/tmp: '{raw_p}'.")
                    elif canon_role in ("isolated-reviewer", "critic"):
                        if not _is_under_any(resolved, [reviews_dir, worker_tmp]):
                            violations.append(f"step {step}: role '{canon_role}' wrote outside reviews/tmp: '{raw_p}'.")
                    elif canon_role == "explorer":
                        if resolved != (art_dir / "tmp" / "env-summary.md").resolve() and not resolved.is_relative_to(worker_tmp):
                            violations.append(f"step {step}: explorer wrote outside env-summary.md/tmp: '{raw_p}'.")

    return {
        "worker": worker_name,
        "role": canon_role,
        "conversation_id": conv_id,
        "status": "passed" if not violations else "failed",
        "tool_calls_checked": checked,
        "violations": violations,
    }
