"""Transcript-based cost telemetry, rework attribution, and weighted critical path."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from .storage import is_task_inactive
from .validation import (
    detect_cycles_kahn,
    is_monitor_worker,
    is_safe_conv_id,
    is_safe_path_under,
    resolve_transcript_files,
)

_AUTHOR_ROLES = frozenset({"implementer", "fixer", "test-author"})
_REVIEWER_ROLES = frozenset({"verifier", "sec-auditor", "isolated-reviewer", "challenger"})
_LEAF_TASK_ROLES = _AUTHOR_ROLES | _REVIEWER_ROLES
_OWNER_UPDATE_RE = re.compile(r"owner_worker:\s*([^;\s]+)\s*->\s*([^;\s]+)")
_OWNER_ARROW_RE = re.compile(r"owner_worker\s*->\s*([^;\s]+)")
_BRAIN_UUID_RE = re.compile(r"brain/([0-9a-f-]{36})", re.IGNORECASE)
_SUBAGENT_WORKER_ROLE_RE = re.compile(r"^Swarm Worker \(([^)]+)\)$")
_BUCKET_INT_KEYS = ("input_tokens", "cache_read_tokens", "output_tokens", "turns", "tool_calls")


def _is_exact_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_num(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _parse_epoch(raw_ts: Any) -> float | None:
    """Parse an ISO-8601 timestamp string into a UTC epoch float."""
    if not isinstance(raw_ts, str):
        return None
    cleaned = raw_ts.strip()
    if not cleaned:
        return None
    if cleaned.endswith(("Z", "z")):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.timestamp()


def _empty_bucket() -> dict[str, int | float]:
    return {
        "input_tokens": 0,
        "cache_read_tokens": 0,
        "output_tokens": 0,
        "turns": 0,
        "tool_calls": 0,
        "verify_sec": 0.0,
    }


def _normalize_bucket(raw: Any) -> dict[str, int | float]:
    bucket = _empty_bucket()
    if not isinstance(raw, dict):
        return bucket
    for key in _BUCKET_INT_KEYS:
        val = raw.get(key)
        if _is_exact_int(val) and val > 0:
            bucket[key] = int(val)
    raw_vs = raw.get("verify_sec")
    if _is_num(raw_vs) and float(raw_vs) > 0:
        bucket["verify_sec"] = round(float(raw_vs), 3)
    return bucket


def _add_turn_to_bucket(bucket: dict[str, int | float], turn: dict[str, Any]) -> None:
    bucket["input_tokens"] = int(bucket["input_tokens"]) + int(turn.get("input_tokens", 0))
    bucket["cache_read_tokens"] = int(bucket["cache_read_tokens"]) + int(
        turn.get("cache_read_tokens", 0)
    )
    bucket["output_tokens"] = int(bucket["output_tokens"]) + int(turn.get("output_tokens", 0))
    bucket["turns"] = int(bucket["turns"]) + 1
    bucket["tool_calls"] = int(bucket["tool_calls"]) + int(turn.get("tool_calls", 0))


def _merge_bucket_into(dst: dict[str, int | float], src: dict[str, Any]) -> None:
    for key in _BUCKET_INT_KEYS:
        dst[key] = int(dst[key]) + int(src.get(key, 0))
    dst["verify_sec"] = round(float(dst["verify_sec"]) + float(src.get("verify_sec", 0.0)), 3)


def _bucket_has_activity(bucket: dict[str, int | float]) -> bool:
    return (
        int(bucket["input_tokens"]) > 0
        or int(bucket["cache_read_tokens"]) > 0
        or int(bucket["output_tokens"]) > 0
        or int(bucket["turns"]) > 0
        or float(bucket["verify_sec"]) > 0.0
    )


def _parse_transcript_line(raw_line: bytes) -> dict[str, Any] | None:
    """Parse one raw JSONL line into a normalized MODEL turn dict, or None."""
    line = raw_line.decode("utf-8", errors="replace").strip()
    if not line:
        return None
    try:
        rec = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(rec, dict) or rec.get("source") != "MODEL":
        return None
    has_tokens = any(
        _is_exact_int(rec.get(k))
        for k in ("input_tokens", "cache_read_tokens", "output_tokens")
    )
    if rec.get("type") != "PLANNER_RESPONSE" and not has_tokens:
        return None
    raw_ts = (
        rec.get("created_at")
        if isinstance(rec.get("created_at"), str)
        else (rec.get("timestamp") if isinstance(rec.get("timestamp"), str) else "")
    )
    ts_str = raw_ts.strip()
    raw_in = rec.get("input_tokens")
    raw_cache = rec.get("cache_read_tokens")
    raw_out = rec.get("output_tokens")
    raw_tc = rec.get("tool_calls")
    if isinstance(raw_tc, list):
        tc_cnt = len(raw_tc)
    elif _is_exact_int(raw_tc) and raw_tc > 0:
        tc_cnt = int(raw_tc)
    else:
        tc_cnt = 0
    return {
        "epoch": _parse_epoch(ts_str),
        "ts": ts_str,
        "model": str(rec.get("model") or "").strip(),
        "input_tokens": int(raw_in) if _is_exact_int(raw_in) and raw_in > 0 else 0,
        "cache_read_tokens": (
            int(raw_cache) if _is_exact_int(raw_cache) and raw_cache > 0 else 0
        ),
        "output_tokens": (
            int(raw_out) if _is_exact_int(raw_out) and raw_out > 0 else 0
        ),
        "tool_calls": tc_cnt,
    }


def parse_transcript_turns(
    conv_id: str, transcript_dir: Path | str | None = None
) -> list[dict[str, Any]]:
    """Stream MODEL turns with token and tool-call counts from flat or chunked transcripts."""
    files = resolve_transcript_files(conv_id, transcript_dir=transcript_dir)
    if not files:
        return []
    turns: list[dict[str, Any]] = []
    carry = b""
    try:
        for fpath in files:
            with fpath.open("rb") as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    buf = carry + chunk
                    lines = buf.split(b"\n")
                    carry = lines[-1]
                    for raw_line in lines[:-1]:
                        turn = _parse_transcript_line(raw_line)
                        if turn is not None:
                            turns.append(turn)
        if carry.strip():
            turn = _parse_transcript_line(carry)
            if turn is not None:
                turns.append(turn)
    except OSError:
        return []
    return turns


def _collect_archive_roots(
    state_path: Path | None = None, artifact_dir: Path | str | None = None
) -> list[Path]:
    raw_roots: list[Path] = []
    if artifact_dir is not None and str(artifact_dir).strip():
        raw_roots.append(Path(str(artifact_dir).strip()) / "archive")
    if state_path is not None:
        raw_roots.append(state_path.parent / "archive")
    roots: list[Path] = []
    seen: set[str] = set()
    for root in raw_roots:
        try:
            key = root.resolve().as_posix()
        except OSError:
            key = root.as_posix()
        if key not in seen:
            seen.add(key)
            roots.append(root)
    return roots


def _load_archived_records(
    state_path: Path | None = None, artifact_dir: Path | str | None = None
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Load archived workers, tasks, and replan_log entries from archive directories."""
    arch_workers: dict[str, dict[str, Any]] = {}
    arch_tasks: dict[str, dict[str, Any]] = {}
    arch_replan_log: list[dict[str, Any]] = []
    for root in _collect_archive_roots(state_path=state_path, artifact_dir=artifact_dir):
        try:
            if root.is_symlink() or not root.is_dir():
                continue
            replan_file = root / "replan_log.jsonl"
            if is_safe_path_under(root, replan_file) and replan_file.is_file():
                try:
                    with replan_file.open("r", encoding="utf-8", errors="replace") as handle:
                        for raw_line in handle:
                            line = raw_line.strip()
                            if not line:
                                continue
                            try:
                                rec = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            if isinstance(rec, dict):
                                arch_replan_log.append(rec)
                except OSError:
                    pass
            subdirs = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for sub in subdirs:
            try:
                if sub.is_symlink() or not sub.is_dir():
                    continue
            except OSError:
                continue
            for fname in ("state-archive.json", "schedule_slice.json"):
                arch_file = sub / fname
                try:
                    if not is_safe_path_under(root, arch_file) or not arch_file.is_file():
                        continue
                    payload = json.loads(arch_file.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                workers_obj = payload.get("workers")
                if isinstance(workers_obj, dict):
                    for wname, wrec in workers_obj.items():
                        if isinstance(wrec, dict) and wname not in arch_workers:
                            arch_workers[str(wname)] = wrec
                tasks_obj = payload.get("tasks")
                if isinstance(tasks_obj, dict):
                    for tid, trec in tasks_obj.items():
                        if not isinstance(trec, dict):
                            continue
                        tid_s = str(tid)
                        if tid_s not in arch_tasks:
                            arch_tasks[tid_s] = trec
                        else:
                            prev = arch_tasks[tid_s]
                            prev_v = len(prev.get("verifications") or []) if isinstance(prev.get("verifications"), list) else 0
                            cur_v = len(trec.get("verifications") or []) if isinstance(trec.get("verifications"), list) else 0
                            if (isinstance(trec.get("cost"), dict) and not isinstance(prev.get("cost"), dict)) or cur_v > prev_v:
                                arch_tasks[tid_s] = trec
    return arch_workers, arch_tasks, arch_replan_log


def _extract_explicit_brain_uuids(
    data: dict[str, Any],
    arch_workers: dict[str, dict[str, Any]],
    arch_tasks: dict[str, dict[str, Any]],
    state_path: Path | None,
    artifact_dir: Path | str | None,
) -> list[str]:
    """Extract explicit brain/<36-char-uuid> tokens from schedule metadata and paths."""
    raw_paths: list[str] = []
    if state_path is not None:
        raw_paths.append(str(state_path))
    if artifact_dir is not None and str(artifact_dir).strip():
        raw_paths.append(str(artifact_dir).strip())
    anchor = data.get("request_anchor")
    if isinstance(anchor, dict):
        rf = anchor.get("request_file")
        if isinstance(rf, str) and rf.strip():
            raw_paths.append(rf)
    for src_w in (data.get("workers"), arch_workers):
        if isinstance(src_w, dict):
            for wrec in src_w.values():
                if isinstance(wrec, dict):
                    ad = wrec.get("artifact_dir")
                    if isinstance(ad, str) and ad.strip():
                        raw_paths.append(ad)
    for src_t in (data.get("tasks"), arch_tasks):
        if isinstance(src_t, dict):
            for trec in src_t.values():
                if not isinstance(trec, dict):
                    continue
                for v in trec.get("verifications") or []:
                    if isinstance(v, dict):
                        lp = v.get("log_path")
                        if isinstance(lp, str) and lp.strip():
                            raw_paths.append(lp)
                for r in trec.get("reviews") or []:
                    if isinstance(r, dict):
                        rf = r.get("review_file")
                        if isinstance(rf, str) and rf.strip():
                            raw_paths.append(rf)
    uuids: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        for match in _BRAIN_UUID_RE.finditer(raw.replace("\\", "/")):
            uid = match.group(1)
            low = uid.lower()
            if low not in seen and is_safe_conv_id(uid):
                seen.add(low)
                uuids.append(uid)
    return uuids


def _discover_swarm_members(
    data: dict[str, Any],
    arch_workers: dict[str, dict[str, Any]],
    arch_tasks: dict[str, dict[str, Any]],
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
    transcript_dir: Path | str | None = None,
) -> tuple[dict[str, dict[str, str]], Path | None]:
    """Discover member_name -> {conversation_id, model} from .system_generated/swarm/members.json and subagents/*.json."""
    sysgen_dirs: list[Path] = []
    seen_sysgen: set[str] = set()
    inferred_brain_root: Path | None = None

    def _register_sysgen(cand_base: Path, sysgen: Path, brain_root: Path | None) -> None:
        nonlocal inferred_brain_root
        try:
            if not is_safe_path_under(cand_base, sysgen) or not sysgen.is_dir():
                return
            key = sysgen.resolve().as_posix()
        except OSError:
            return
        if key not in seen_sysgen:
            seen_sysgen.add(key)
            sysgen_dirs.append(sysgen)
            if inferred_brain_root is None and brain_root is not None:
                inferred_brain_root = brain_root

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
                parent_dir = cur.parent
                _register_sysgen(cur, sg, parent_dir if parent_dir != cur else None)
                break
            parent = cur.parent
            if parent == cur:
                break
            cur = parent

    if not sysgen_dirs:
        brain_root = (
            Path(str(transcript_dir).strip())
            if transcript_dir is not None and str(transcript_dir).strip()
            else (Path.home() / ".gemini" / "antigravity" / "brain")
        )
        for uid in _extract_explicit_brain_uuids(
            data, arch_workers, arch_tasks, state_path, artifact_dir
        ):
            sg = brain_root / uid / ".system_generated"
            try:
                has_meta = (sg / "swarm" / "members.json").is_file() or (sg / "subagents").is_dir()
            except OSError:
                has_meta = False
            if has_meta:
                _register_sysgen(brain_root, sg, brain_root)

    discovered: dict[str, dict[str, str]] = {}
    for sg in sysgen_dirs:
        members_file = sg / "swarm" / "members.json"
        try:
            if is_safe_path_under(sg, members_file) and members_file.is_file():
                payload = json.loads(members_file.read_text(encoding="utf-8", errors="replace"))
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

        subagents_dir = sg / "subagents"
        try:
            if is_safe_path_under(sg, subagents_dir) and subagents_dir.is_dir():
                for sf in sorted(subagents_dir.iterdir(), key=lambda p: p.name):
                    if sf.suffix.lower() != ".json":
                        continue
                    if not is_safe_path_under(sg, sf) or not sf.is_file():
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


def _merge_archived_and_live_task(
    arch_t: dict[str, Any], live_t: dict[str, Any]
) -> dict[str, Any]:
    """Combine archived full task record with live/tombstone task without double-counting."""
    merged = dict(arch_t)
    for key, val in live_t.items():
        if key in ("verifications", "reviews"):
            continue
        if val is not None and val != "" and val != []:
            merged[key] = val
        elif key not in merged:
            merged[key] = val

    def _verif_sig(item: dict[str, Any]) -> tuple[Any, ...]:
        return (
            str(item.get("timestamp") or ""),
            str(item.get("command") or ""),
            item.get("exit_code"),
            item.get("duration_sec"),
            str(item.get("log_path") or ""),
        )

    def _rev_sig(item: dict[str, Any]) -> tuple[Any, ...]:
        return (
            str(item.get("timestamp") or ""),
            str(item.get("reviewer") or ""),
            str(item.get("result") or ""),
            str(item.get("lens") or ""),
        )

    for list_key, sig_fn in (("verifications", _verif_sig), ("reviews", _rev_sig)):
        live_list = [x for x in (live_t.get(list_key) or []) if isinstance(x, dict)]
        arch_list = [x for x in (arch_t.get(list_key) or []) if isinstance(x, dict)]
        live_counts: dict[tuple[Any, ...], int] = {}
        for item in live_list:
            sig = sig_fn(item)
            live_counts[sig] = live_counts.get(sig, 0) + 1
        combined = list(live_list)
        for item in arch_list:
            sig = sig_fn(item)
            if live_counts.get(sig, 0) > 0:
                live_counts[sig] -= 1
            else:
                combined.append(item)
        merged[list_key] = combined
    return merged


def _is_orchestration_worker(wname: str, worker: dict[str, Any]) -> bool:
    if is_monitor_worker(wname, worker):
        return True
    role_low = str(worker.get("role") or "").strip().lower()
    return role_low not in _LEAF_TASK_ROLES


def _collect_replan_owner_links(
    replan_log: list[Any], task_ids: set[str]
) -> dict[str, set[str]]:
    """Map worker_name -> set of task_ids mentioned in replan_log owner_worker updates."""
    links: dict[str, set[str]] = {}
    for entry in replan_log:
        if not isinstance(entry, dict):
            continue
        target = str(entry.get("target") or "").strip()
        if not target or target not in task_ids:
            continue
        detail = str(entry.get("detail") or "")
        if "owner_worker" not in detail:
            continue
        matched = False
        for m in _OWNER_UPDATE_RE.finditer(detail):
            matched = True
            for grp in (m.group(1), m.group(2)):
                cleaned = grp.strip(" ,;[]'\"")
                if cleaned and cleaned.lower() != "none":
                    links.setdefault(cleaned, set()).add(target)
        if not matched:
            for m in _OWNER_ARROW_RE.finditer(detail):
                cleaned = m.group(1).strip(" ,;[]'\"")
                if cleaned and cleaned.lower() != "none":
                    links.setdefault(cleaned, set()).add(target)
    return links


def _task_activation_epoch(
    tid: str, task: dict[str, Any], replan_log: list[Any]
) -> float | None:
    """Return earliest in_progress replan_log timestamp on tid, falling back to created_at."""
    best: float | None = None
    for entry in replan_log:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("target") or "").strip() != tid:
            continue
        action_low = str(entry.get("action") or "").strip().lower()
        detail_low = str(entry.get("detail") or "").strip().lower()
        if "in_progress" in detail_low or "in_progress" in action_low:
            ep = _parse_epoch(entry.get("timestamp"))
            if ep is not None and (best is None or ep < best):
                best = ep
    if best is not None:
        return best
    started = _parse_epoch(task.get("started_at"))
    if started is not None:
        return started
    return _parse_epoch(task.get("created_at"))


def _collect_task_reviewer_names(
    live_task: dict[str, Any], arch_task: dict[str, Any] | None
) -> set[str]:
    names: set[str] = set()
    for src in (live_task, arch_task):
        if not isinstance(src, dict):
            continue
        for r in src.get("reviews") or []:
            if isinstance(r, dict):
                rev = str(r.get("reviewer") or "").strip()
                if rev:
                    names.add(rev)
        for raw in src.get("archived_reviewers") or []:
            rev = str(raw or "").strip()
            if rev:
                names.add(rev)
        for ch_key in ("challenge_reviews", "arch_challenges"):
            for cr in src.get(ch_key) or []:
                if isinstance(cr, dict):
                    ch = str(cr.get("challenger") or "").strip()
                    if ch:
                        names.add(ch)
    return names


def _collect_first_rework_epoch(
    tid: str,
    live_task: dict[str, Any],
    arch_task: dict[str, Any] | None,
    replan_log: list[Any],
) -> float | None:
    epochs: list[float] = []
    for src in (live_task, arch_task):
        if not isinstance(src, dict):
            continue
        for r in src.get("reviews") or []:
            if isinstance(r, dict) and r.get("result") == "fail":
                ep = _parse_epoch(r.get("timestamp"))
                if ep is not None:
                    epochs.append(ep)
        for ch_key in ("challenge_reviews", "arch_challenges"):
            for cr in src.get(ch_key) or []:
                if isinstance(cr, dict):
                    ep = _parse_epoch(cr.get("timestamp"))
                    if ep is not None:
                        epochs.append(ep)
    for entry in replan_log:
        if not isinstance(entry, dict):
            continue
        if (
            str(entry.get("target") or "").strip() == tid
            and str(entry.get("action") or "").strip() == "arch-challenge-triggered"
        ):
            ep = _parse_epoch(entry.get("timestamp"))
            if ep is not None:
                epochs.append(ep)
    return min(epochs) if epochs else None


def _fallback_initial_author_model(
    live_task: dict[str, Any],
    arch_task: dict[str, Any] | None,
    workers: dict[str, dict[str, Any]],
) -> str:
    verif_cands: list[tuple[float, int, str]] = []
    rev_cands: list[tuple[float, int, str]] = []
    order = 0
    for src in (live_task, arch_task):
        if not isinstance(src, dict):
            continue
        for v in src.get("verifications") or []:
            if isinstance(v, dict):
                m = str(v.get("owner_model") or "").strip()
                if m:
                    ep = _parse_epoch(v.get("timestamp"))
                    verif_cands.append((ep if ep is not None else float("inf"), order, m))
                    order += 1
        for r in src.get("reviews") or []:
            if isinstance(r, dict):
                m = str(r.get("author_model") or "").strip()
                if m:
                    ep = _parse_epoch(r.get("timestamp"))
                    rev_cands.append((ep if ep is not None else float("inf"), order, m))
                    order += 1
    if verif_cands:
        verif_cands.sort(key=lambda item: (item[0], item[1]))
        return verif_cands[0][2]
    if rev_cands:
        rev_cands.sort(key=lambda item: (item[0], item[1]))
        return rev_cands[0][2]
    comp = str(live_task.get("completed_model") or "").strip()
    if comp:
        return comp
    owner = str(live_task.get("owner_worker") or "").strip()
    owner_w = workers.get(owner) if owner else None
    if isinstance(owner_w, dict):
        w_model = str(owner_w.get("model") or "").strip()
        if w_model:
            return w_model
    return str(live_task.get("last_completed_model") or "").strip()


def _normalize_persisted_task_cost(
    raw_cost: Any, fallback_author_model: str
) -> dict[str, Any] | None:
    if not isinstance(raw_cost, dict):
        return None
    pass0 = _normalize_bucket(raw_cost.get("pass0"))
    local_rw = _normalize_bucket(raw_cost.get("local_rework"))
    escaped_rw = _normalize_bucket(raw_cost.get("escaped_rework"))
    if isinstance(raw_cost.get("total"), dict):
        total = _normalize_bucket(raw_cost.get("total"))
    else:
        total = _empty_bucket()
        _merge_bucket_into(total, pass0)
        _merge_bucket_into(total, local_rw)
        _merge_bucket_into(total, escaped_rw)
    if not _bucket_has_activity(total):
        total = _empty_bucket()
        _merge_bucket_into(total, pass0)
        _merge_bucket_into(total, local_rw)
        _merge_bucket_into(total, escaped_rw)
    active_rework = (
        int(local_rw["input_tokens"])
        + int(local_rw["output_tokens"])
        + int(escaped_rw["input_tokens"])
        + int(escaped_rw["output_tokens"])
    )
    active_total = int(total["input_tokens"]) + int(total["output_tokens"])
    raw_ratio = raw_cost.get("rework_token_ratio")
    if _is_num(raw_ratio) and active_total == 0:
        ratio = round(float(raw_ratio), 4)
    else:
        ratio = round(active_rework / active_total, 4) if active_total > 0 else 0.0
    raw_span = raw_cost.get("wall_span_sec")
    wall_span = round(float(raw_span), 3) if _is_num(raw_span) and float(raw_span) > 0 else 0.0
    init_model = str(raw_cost.get("initial_author_model") or "").strip() or fallback_author_model
    rev_by_model: dict[str, dict[str, int]] = {}
    raw_rbm = raw_cost.get("review_by_model")
    if isinstance(raw_rbm, dict):
        for m_id, m_vals in raw_rbm.items():
            m_clean = str(m_id or "").strip()
            if not m_clean or not isinstance(m_vals, dict):
                continue
            rev_by_model[m_clean] = {
                "input_tokens": (
                    int(m_vals["input_tokens"])
                    if _is_exact_int(m_vals.get("input_tokens")) and m_vals["input_tokens"] > 0
                    else 0
                ),
                "cache_read_tokens": (
                    int(m_vals["cache_read_tokens"])
                    if _is_exact_int(m_vals.get("cache_read_tokens"))
                    and m_vals["cache_read_tokens"] > 0
                    else 0
                ),
                "output_tokens": (
                    int(m_vals["output_tokens"])
                    if _is_exact_int(m_vals.get("output_tokens")) and m_vals["output_tokens"] > 0
                    else 0
                ),
            }
    return {
        "pass0": pass0,
        "local_rework": local_rw,
        "escaped_rework": escaped_rw,
        "total": total,
        "rework_token_ratio": ratio,
        "wall_span_sec": wall_span,
        "initial_author_model": init_model,
        "review_by_model": rev_by_model,
    }


def _select_lossless_bucket(
    live_bucket: dict[str, int | float], persisted_raw: Any
) -> dict[str, int | float]:
    persisted = _normalize_bucket(persisted_raw)
    if not _bucket_has_activity(persisted):
        return live_bucket
    max_verify = round(max(float(persisted["verify_sec"]), float(live_bucket["verify_sec"])), 3)
    if int(persisted["turns"]) > int(live_bucket["turns"]):
        selected = dict(persisted)
        selected["verify_sec"] = max_verify
        return selected
    live_tokens = int(live_bucket["input_tokens"]) + int(live_bucket["output_tokens"])
    pers_tokens = int(persisted["input_tokens"]) + int(persisted["output_tokens"])
    if int(live_bucket["turns"]) == 0 and live_tokens == 0:
        if int(persisted["turns"]) > 0 or pers_tokens > 0 or float(persisted["verify_sec"]) >= float(
            live_bucket["verify_sec"]
        ):
            selected = dict(persisted)
            selected["verify_sec"] = max_verify
            return selected
    selected = dict(live_bucket)
    selected["verify_sec"] = max_verify
    return selected


def compute_project_cost_telemetry(
    data: dict[str, Any],
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
    transcript_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Compute zero-double-counting per-task, milestone, and project cost telemetry."""
    raw_tasks = data.get("tasks") if isinstance(data.get("tasks"), dict) else {}
    raw_workers = data.get("workers") if isinstance(data.get("workers"), dict) else {}
    raw_milestones = data.get("milestones") if isinstance(data.get("milestones"), dict) else {}
    live_replan_log = data.get("replan_log") if isinstance(data.get("replan_log"), list) else []

    arch_workers, arch_tasks, arch_replan_log = _load_archived_records(
        state_path=state_path, artifact_dir=artifact_dir
    )
    replan_log: list[dict[str, Any]] = []
    seen_replan_keys: set[tuple[str, str, str, str, str]] = set()
    for entry in (*arch_replan_log, *live_replan_log):
        if not isinstance(entry, dict):
            continue
        rkey = (
            str(entry.get("timestamp") or ""),
            str(entry.get("action") or ""),
            str(entry.get("target") or ""),
            str(entry.get("detail") or ""),
            str(entry.get("reason") or ""),
        )
        if rkey not in seen_replan_keys:
            seen_replan_keys.add(rkey)
            replan_log.append(entry)

    discovered_members, inferred_brain_root = _discover_swarm_members(
        data,
        arch_workers,
        arch_tasks,
        state_path=state_path,
        artifact_dir=artifact_dir,
        transcript_dir=transcript_dir,
    )

    all_tasks: dict[str, dict[str, Any]] = {}
    for tid, trec in arch_tasks.items():
        if isinstance(trec, dict):
            all_tasks[tid] = dict(trec)
    for tid, trec in raw_tasks.items():
        if not isinstance(trec, dict):
            continue
        tid_s = str(tid)
        if tid_s in arch_tasks and isinstance(arch_tasks[tid_s], dict):
            all_tasks[tid_s] = _merge_archived_and_live_task(arch_tasks[tid_s], trec)
        else:
            all_tasks[tid_s] = trec

    task_id_set = set(all_tasks.keys())
    replan_owner_links = _collect_replan_owner_links(replan_log, task_id_set)

    worker_linked_tasks: dict[str, set[str]] = {}
    task_reviewer_names_map: dict[str, set[str]] = {}
    task_owner_names: set[str] = set()
    all_reviewer_names: set[str] = set()
    for tid, task in all_tasks.items():
        arch_t = arch_tasks.get(tid)
        owner = str(task.get("owner_worker") or "").strip()
        if owner:
            worker_linked_tasks.setdefault(owner, set()).add(tid)
            task_owner_names.add(owner)
        rev_names = _collect_task_reviewer_names(task, arch_t)
        task_reviewer_names_map[tid] = rev_names
        all_reviewer_names.update(rev_names)
        for rev in rev_names:
            worker_linked_tasks.setdefault(rev, set()).add(tid)
        for src in (task, arch_t):
            if not isinstance(src, dict):
                continue
            for ch_key in ("challenge_reviews", "arch_challenges"):
                for cr in src.get(ch_key) or []:
                    if isinstance(cr, dict):
                        co = str(cr.get("challenged_owner") or "").strip()
                        if co:
                            worker_linked_tasks.setdefault(co, set()).add(tid)
                            task_owner_names.add(co)
    for wname, tids in replan_owner_links.items():
        worker_linked_tasks.setdefault(wname, set()).update(tids)
        task_owner_names.add(wname)

    merged_workers: dict[str, dict[str, Any]] = {}
    for wname, wrec in arch_workers.items():
        if isinstance(wrec, dict):
            merged_workers[wname] = dict(wrec)
    for wname, wrec in raw_workers.items():
        if not isinstance(wrec, dict):
            continue
        w_s = str(wname)
        prev = merged_workers.get(w_s)
        merged_w = dict(prev) if isinstance(prev, dict) else {}
        for k, v in wrec.items():
            if v is not None and v != "":
                merged_w[k] = v
            elif k not in merged_w:
                merged_w[k] = v
        merged_workers[w_s] = merged_w

    archived_worker_names = {
        str(x).strip()
        for x in (data.get("archived_workers") or [])
        if isinstance(x, str) and str(x).strip()
    }
    for cand_w in sorted(archived_worker_names | set(worker_linked_tasks.keys())):
        if cand_w not in merged_workers and cand_w in discovered_members:
            if is_monitor_worker(cand_w, None):
                inferred_role = "monitor"
            elif cand_w in task_owner_names:
                inferred_role = "implementer"
            elif cand_w in all_reviewer_names:
                inferred_role = "verifier"
            else:
                inferred_role = "orchestrator"
            merged_workers[cand_w] = {
                "role": inferred_role,
                "model": discovered_members[cand_w].get("model", ""),
                "conversation_id": discovered_members[cand_w]["conversation_id"],
            }

    discovered_worker_cids: dict[str, str] = {}
    for wname, wrec in merged_workers.items():
        disc = discovered_members.get(wname)
        if disc is None:
            continue
        if not str(wrec.get("conversation_id") or "").strip():
            wrec["conversation_id"] = disc["conversation_id"]
            raw_w = raw_workers.get(wname)
            if isinstance(raw_w, dict) and not str(raw_w.get("conversation_id") or "").strip():
                discovered_worker_cids[wname] = disc["conversation_id"]
        if not str(wrec.get("model") or "").strip() and disc.get("model"):
            wrec["model"] = disc["model"]

    for wname, wrec in merged_workers.items():
        raw_assigned = wrec.get("assigned_tasks")
        if isinstance(raw_assigned, list):
            for raw_tid in raw_assigned:
                tid_s = str(raw_tid or "").strip()
                if tid_s and tid_s in task_id_set:
                    worker_linked_tasks.setdefault(wname, set()).add(tid_s)

    task_assigned_turns: dict[str, list[tuple[str, str, str, dict[str, Any]]]] = {
        tid: [] for tid in all_tasks
    }
    ms_overhead_live: dict[str, dict[str, int | float]] = {}
    project_overhead_live = _empty_bucket()

    parsed_cache: dict[str, list[dict[str, Any]]] = {}
    seen_conv_ids: set[str] = set()

    for wname in sorted(merged_workers):
        worker = merged_workers[wname]
        conv_id = str(worker.get("conversation_id") or "").strip()
        if not conv_id or conv_id in seen_conv_ids:
            continue
        seen_conv_ids.add(conv_id)
        if conv_id not in parsed_cache:
            if transcript_dir is not None and str(transcript_dir).strip():
                parsed_cache[conv_id] = parse_transcript_turns(conv_id, transcript_dir=transcript_dir)
            else:
                found_turns = (
                    parse_transcript_turns(conv_id, transcript_dir=inferred_brain_root)
                    if inferred_brain_root is not None
                    else []
                )
                if not found_turns:
                    found_turns = parse_transcript_turns(conv_id, transcript_dir=None)
                parsed_cache[conv_id] = found_turns
        turns = parsed_cache[conv_id]
        if not turns:
            continue

        if _is_orchestration_worker(wname, worker):
            ms_id = str(worker.get("milestone") or "").strip()
            target_bucket = (
                ms_overhead_live.setdefault(ms_id, _empty_bucket())
                if ms_id
                else project_overhead_live
            )
            for turn in turns:
                _add_turn_to_bucket(target_bucket, turn)
            continue

        linked = sorted(worker_linked_tasks.get(wname, set()))
        if not linked:
            continue

        w_role_low = str(worker.get("role") or "").strip().lower()
        w_model = str(worker.get("model") or "").strip()
        if len(linked) == 1:
            target_tid = linked[0]
            for turn in turns:
                task_assigned_turns[target_tid].append((wname, w_role_low, w_model, turn))
            continue

        activation_pairs = [
            (
                _task_activation_epoch(tid, all_tasks[tid], replan_log),
                str(all_tasks[tid].get("created_at") or ""),
                tid,
            )
            for tid in linked
        ]
        activation_pairs.sort(
            key=lambda item: (item[0] if item[0] is not None else float("inf"), item[1], item[2])
        )
        ordered_tids = [item[2] for item in activation_pairs]
        ordered_starts = [item[0] for item in activation_pairs]

        for turn in turns:
            ep = turn.get("epoch")
            chosen_idx = 0
            if ep is not None:
                for idx in range(1, len(ordered_tids)):
                    boundary = ordered_starts[idx]
                    if boundary is not None and float(ep) >= boundary:
                        chosen_idx = idx
            task_assigned_turns[ordered_tids[chosen_idx]].append(
                (wname, w_role_low, w_model, turn)
            )

    task_costs: dict[str, dict[str, Any]] = {}
    tasks_total_bucket = _empty_bucket()

    for tid in sorted(all_tasks):
        task = all_tasks[tid]
        arch_t = arch_tasks.get(tid)
        t_reopen = _parse_epoch(task.get("reopened_at"))
        t_first_rework = _collect_first_rework_epoch(tid, task, arch_t, replan_log)

        buckets = {
            "pass0": _empty_bucket(),
            "local_rework": _empty_bucket(),
            "escaped_rework": _empty_bucket(),
        }
        author_pass0_cands: list[tuple[float, int, str]] = []
        review_by_model: dict[str, dict[str, int]] = {}
        turn_epochs: list[float] = []
        rev_names = task_reviewer_names_map.get(tid, set())

        for seq_idx, (wname, w_role_low, w_model, turn) in enumerate(task_assigned_turns[tid]):
            ep = turn.get("epoch")
            if ep is not None:
                turn_epochs.append(float(ep))
            if t_reopen is not None and ep is not None and float(ep) >= t_reopen:
                bkey = "escaped_rework"
            elif w_role_low == "challenger" or (
                t_first_rework is not None and ep is not None and float(ep) > t_first_rework
            ):
                bkey = "local_rework"
            else:
                bkey = "pass0"
            _add_turn_to_bucket(buckets[bkey], turn)

            turn_model = str(turn.get("model") or "").strip() or w_model
            if bkey == "pass0" and w_role_low in _AUTHOR_ROLES and turn_model:
                author_pass0_cands.append(
                    (float(ep) if ep is not None else float("inf"), seq_idx, turn_model)
                )
            if w_role_low in _REVIEWER_ROLES or wname in rev_names:
                if turn_model:
                    rb = review_by_model.setdefault(
                        turn_model,
                        {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0},
                    )
                    rb["input_tokens"] += int(turn.get("input_tokens", 0))
                    rb["cache_read_tokens"] += int(turn.get("cache_read_tokens", 0))
                    rb["output_tokens"] += int(turn.get("output_tokens", 0))

        verifs_src = task.get("verifications")
        if isinstance(verifs_src, list):
            for v in verifs_src:
                if not isinstance(v, dict):
                    continue
                raw_dur = v.get("duration_sec")
                if not _is_num(raw_dur) or float(raw_dur) <= 0.0:
                    continue
                v_ep = _parse_epoch(v.get("timestamp"))
                if t_reopen is not None and v_ep is not None and v_ep >= t_reopen:
                    vbkey = "escaped_rework"
                elif t_first_rework is not None and v_ep is not None and v_ep > t_first_rework:
                    vbkey = "local_rework"
                else:
                    vbkey = "pass0"
                buckets[vbkey]["verify_sec"] = round(
                    float(buckets[vbkey]["verify_sec"]) + float(raw_dur), 3
                )

        total_b = _empty_bucket()
        for bkey in ("pass0", "local_rework", "escaped_rework"):
            _merge_bucket_into(total_b, buckets[bkey])

        active_rework = (
            int(buckets["local_rework"]["input_tokens"])
            + int(buckets["local_rework"]["output_tokens"])
            + int(buckets["escaped_rework"]["input_tokens"])
            + int(buckets["escaped_rework"]["output_tokens"])
        )
        active_total = int(total_b["input_tokens"]) + int(total_b["output_tokens"])
        rework_ratio = round(active_rework / active_total, 4) if active_total > 0 else 0.0
        wall_span_sec = (
            round(max(turn_epochs) - min(turn_epochs), 3) if len(turn_epochs) >= 2 else 0.0
        )

        fallback_model = _fallback_initial_author_model(task, arch_t, merged_workers)
        if author_pass0_cands:
            author_pass0_cands.sort(key=lambda item: (item[0], item[1]))
            initial_author_model = author_pass0_cands[0][2]
        else:
            initial_author_model = fallback_model

        live_cost: dict[str, Any] = {
            "pass0": buckets["pass0"],
            "local_rework": buckets["local_rework"],
            "escaped_rework": buckets["escaped_rework"],
            "total": total_b,
            "rework_token_ratio": rework_ratio,
            "wall_span_sec": wall_span_sec,
            "initial_author_model": initial_author_model,
            "review_by_model": {k: review_by_model[k] for k in sorted(review_by_model)},
        }

        persisted_raw = task.get("cost")
        if not isinstance(persisted_raw, dict) and isinstance(arch_t, dict):
            persisted_raw = arch_t.get("cost")
        persisted = _normalize_persisted_task_cost(persisted_raw, fallback_model)

        final_cost = live_cost
        if persisted is not None and _bucket_has_activity(persisted["total"]):
            merged_buckets: dict[str, dict[str, int | float]] = {}
            for bkey in ("pass0", "local_rework", "escaped_rework"):
                merged_buckets[bkey] = _select_lossless_bucket(live_cost[bkey], persisted[bkey])
            merged_total = _empty_bucket()
            for bkey in ("pass0", "local_rework", "escaped_rework"):
                _merge_bucket_into(merged_total, merged_buckets[bkey])
            m_active_rework = (
                int(merged_buckets["local_rework"]["input_tokens"])
                + int(merged_buckets["local_rework"]["output_tokens"])
                + int(merged_buckets["escaped_rework"]["input_tokens"])
                + int(merged_buckets["escaped_rework"]["output_tokens"])
            )
            m_active_total = int(merged_total["input_tokens"]) + int(merged_total["output_tokens"])
            m_ratio = round(m_active_rework / m_active_total, 4) if m_active_total > 0 else 0.0
            m_wall_span = round(
                max(float(live_cost["wall_span_sec"]), float(persisted["wall_span_sec"])), 3
            )
            m_init_model = (
                live_cost["initial_author_model"]
                if author_pass0_cands
                else (persisted["initial_author_model"] or live_cost["initial_author_model"])
            )
            live_rbm = live_cost["review_by_model"]
            pers_rbm = persisted["review_by_model"]
            merged_rbm: dict[str, dict[str, int]] = {}
            for m_id in sorted(set(live_rbm.keys()) | set(pers_rbm.keys())):
                lv = live_rbm.get(m_id)
                pv = pers_rbm.get(m_id)
                if lv is None and pv is not None:
                    merged_rbm[m_id] = dict(pv)
                elif pv is None and lv is not None:
                    merged_rbm[m_id] = dict(lv)
                elif lv is not None and pv is not None:
                    lv_score = (
                        int(lv["input_tokens"]) + int(lv["output_tokens"]),
                        int(lv["input_tokens"])
                        + int(lv["output_tokens"])
                        + int(lv["cache_read_tokens"]),
                    )
                    pv_score = (
                        int(pv["input_tokens"]) + int(pv["output_tokens"]),
                        int(pv["input_tokens"])
                        + int(pv["output_tokens"])
                        + int(pv["cache_read_tokens"]),
                    )
                    merged_rbm[m_id] = dict(pv if pv_score > lv_score else lv)
            final_cost = {
                "pass0": merged_buckets["pass0"],
                "local_rework": merged_buckets["local_rework"],
                "escaped_rework": merged_buckets["escaped_rework"],
                "total": merged_total,
                "rework_token_ratio": m_ratio,
                "wall_span_sec": m_wall_span,
                "initial_author_model": m_init_model,
                "review_by_model": merged_rbm,
            }

        task_costs[tid] = final_cost
        _merge_bucket_into(tasks_total_bucket, final_cost["total"])

    all_ms_ids = sorted(set(raw_milestones.keys()) | set(ms_overhead_live.keys()))
    milestones_overhead: dict[str, dict[str, int | float]] = {}
    orch_total = _empty_bucket()
    for mid in all_ms_ids:
        ms_rec = raw_milestones.get(mid)
        pers_ms = ms_rec.get("orchestration_overhead") if isinstance(ms_rec, dict) else None
        selected = _select_lossless_bucket(
            ms_overhead_live.get(mid, _empty_bucket()), pers_ms
        )
        if _bucket_has_activity(selected):
            milestones_overhead[mid] = selected
            _merge_bucket_into(orch_total, selected)

    project_overhead = _select_lossless_bucket(
        project_overhead_live, data.get("project_overhead")
    )
    if _bucket_has_activity(project_overhead):
        _merge_bucket_into(orch_total, project_overhead)

    grand_total = _empty_bucket()
    _merge_bucket_into(grand_total, tasks_total_bucket)
    _merge_bucket_into(grand_total, orch_total)

    cache_denom = int(grand_total["input_tokens"]) + int(grand_total["cache_read_tokens"])
    cache_read_pct = (
        round(100.0 * int(grand_total["cache_read_tokens"]) / cache_denom, 1)
        if cache_denom > 0
        else 0.0
    )
    orch_active = int(orch_total["input_tokens"]) + int(orch_total["output_tokens"])
    grand_active = int(grand_total["input_tokens"]) + int(grand_total["output_tokens"])
    overhead_token_share_pct = (
        round(100.0 * orch_active / grand_active, 1) if grand_active > 0 else 0.0
    )

    return {
        "tasks": task_costs,
        "milestones": milestones_overhead,
        "project_overhead": project_overhead,
        "orchestration_overhead": orch_total,
        "tasks_total": tasks_total_bucket,
        "total": grand_total,
        "cache_read_pct": cache_read_pct,
        "overhead_token_share_pct": overhead_token_share_pct,
        "has_cost_data": _bucket_has_activity(grand_total),
        "discovered_worker_cids": discovered_worker_cids,
    }


def refresh_schedule_cost_snapshots(
    data: dict[str, Any],
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
    transcript_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Compute telemetry and persist non-zero task/milestone/project cost snapshots onto data."""
    telemetry = compute_project_cost_telemetry(
        data,
        state_path=state_path,
        artifact_dir=artifact_dir,
        transcript_dir=transcript_dir,
    )
    workers = data.get("workers")
    if isinstance(workers, dict):
        for wname, cid in (telemetry.get("discovered_worker_cids") or {}).items():
            w_rec = workers.get(wname)
            if isinstance(w_rec, dict) and not str(w_rec.get("conversation_id") or "").strip():
                w_rec["conversation_id"] = cid
    tasks = data.get("tasks")
    if isinstance(tasks, dict):
        for tid, t_cost in telemetry["tasks"].items():
            t_rec = tasks.get(tid)
            if not isinstance(t_rec, dict):
                continue
            if _bucket_has_activity(t_cost["total"]) or "cost" in t_rec:
                t_rec["cost"] = t_cost
    milestones = data.get("milestones")
    if isinstance(milestones, dict):
        for mid, ov in telemetry["milestones"].items():
            ms_rec = milestones.get(mid)
            if isinstance(ms_rec, dict) and _bucket_has_activity(ov):
                ms_rec["orchestration_overhead"] = ov
    if _bucket_has_activity(telemetry["project_overhead"]):
        data["project_overhead"] = telemetry["project_overhead"]
    return telemetry


def compute_sunk_cost_for_tasks(
    data: dict[str, Any],
    task_ids: list[str] | set[str],
    *,
    state_path: Path | None = None,
    artifact_dir: Path | str | None = None,
    transcript_dir: Path | str | None = None,
) -> dict[str, int | float]:
    """Sum deduplicated total cost across task_ids without diamond double-counting."""
    unique_ids = sorted({str(tid).strip() for tid in task_ids if str(tid).strip()})
    if not unique_ids:
        return _empty_bucket()
    telemetry = compute_project_cost_telemetry(
        data,
        state_path=state_path,
        artifact_dir=artifact_dir,
        transcript_dir=transcript_dir,
    )
    sunk = _empty_bucket()
    task_costs = telemetry["tasks"]
    for tid in unique_ids:
        t_cost = task_costs.get(tid)
        if isinstance(t_cost, dict) and isinstance(t_cost.get("total"), dict):
            _merge_bucket_into(sunk, t_cost["total"])
    return sunk


def compute_weighted_critical_path(data: dict[str, Any]) -> tuple[float, list[str]]:
    """Compute max-plus critical path over active tasks weighted by max(wall_span_sec, verify_sec)."""
    tasks = data.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        return 0.0, []
    active_ids = sorted(
        tid for tid, t in tasks.items() if isinstance(t, dict) and not is_task_inactive(t)
    )
    if not active_ids:
        return 0.0, []
    active_set = set(active_ids)
    deps_map = {
        tid: [d for d in (tasks[tid].get("deps") or []) if d in active_set] for tid in active_ids
    }
    topo_order, _, _ = detect_cycles_kahn(active_ids, deps_map)
    if not topo_order:
        return 0.0, []

    weights: dict[str, float] = {}
    for tid in topo_order:
        t = tasks[tid]
        wall_span = 0.0
        cost_vsec = 0.0
        cost = t.get("cost")
        if isinstance(cost, dict):
            raw_ws = cost.get("wall_span_sec")
            if _is_num(raw_ws) and float(raw_ws) > 0.0:
                wall_span = float(raw_ws)
            tot = cost.get("total")
            if isinstance(tot, dict):
                raw_cv = tot.get("verify_sec")
                if _is_num(raw_cv) and float(raw_cv) > 0.0:
                    cost_vsec = float(raw_cv)
        raw_vsum = 0.0
        for v in t.get("verifications") or []:
            if isinstance(v, dict):
                raw_d = v.get("duration_sec")
                if _is_num(raw_d) and float(raw_d) > 0.0:
                    raw_vsum += float(raw_d)
        weights[tid] = max(wall_span, cost_vsec, raw_vsum, 0.0)

    dp: dict[str, float] = {}
    pred: dict[str, str | None] = {}
    for tid in topo_order:
        best_prev_val: float | None = None
        best_prev_dep: str | None = None
        for dep in deps_map[tid]:
            if dep not in dp:
                continue
            cand = dp[dep]
            if best_prev_val is None or cand > best_prev_val or (
                cand == best_prev_val and (best_prev_dep is None or dep < best_prev_dep)
            ):
                best_prev_val = cand
                best_prev_dep = dep
        dp[tid] = (best_prev_val if best_prev_val is not None else 0.0) + weights[tid]
        pred[tid] = best_prev_dep

    best_end = topo_order[0]
    for tid in topo_order[1:]:
        if dp[tid] > dp[best_end] or (dp[tid] == dp[best_end] and tid < best_end):
            best_end = tid
    best_sec = round(dp[best_end], 3)
    if best_sec <= 0.0:
        return 0.0, []

    path: list[str] = []
    curr: str | None = best_end
    while curr is not None:
        path.append(curr)
        curr = pred.get(curr)
    path.reverse()
    return best_sec, path
