"""Task verification, adversarial probes, host resource locks, and AST code diagnostics ('verify')."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from typing import Any

from .code_scanner import scan_repository
from .storage import (
    VALID_PROBE_KINDS,
    append_replan_log,
    atomic_write_text,
    err_exit,
    file_lock,
    get_resource_lock_path,
    is_protected_output_path,
    is_valid_resource_lock_name,
    load_schedule,
    normalize_path,
    parse_csv_list,
    parse_iso_epoch,
    run_git_cmd,
    sanitize_filename_part,
    save_schedule,
    utc_now,
)
from .validation import evaluate_metrics, parse_metrics_input
from .workspace_fs import check_task_file_scope, detect_vacuous_probe_output, resolve_git_commit


def _run_remote_scanner(
    repo_dir: str,
    *,
    layers: list[str],
    ssh_host: str,
    diagnose: bool,
    skip_git: bool,
    ignore_scopes: list[str],
) -> dict[str, Any]:
    if shutil.which("ssh") is None:
        return {"passed": False, "report": "[check-code] FAILED: ssh not found on PATH.", "violations": ["ssh not found"], "measured_lines": {}, "repo_mass": {"source_files": 0, "source_lines": 0, "test_files": 0, "test_lines": 0, "estimated_tokens": 0}, "duplicate_blocks": [], "unreferenced_symbols": [], "diagnose": None}
    scanner_src = (Path(__file__).resolve().parent / "code_scanner.py").read_text(encoding="utf-8")
    cfg = json.dumps({"repo_dir": repo_dir.replace("\\", "/"), "layer_order": layers, "ignore_scopes": ignore_scopes, "diagnose": diagnose, "skip_git": skip_git})
    payload = f"{scanner_src}\n_REMOTE_CFG = {cfg!r}\n_cli_main(_REMOTE_CFG)\n".encode("utf-8")
    proc = subprocess.run(["ssh", "-o", "BatchMode=yes", ssh_host, "python3", "-B", "-"], input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip() or f"ssh exit {proc.returncode}"
        return {"passed": False, "report": f"[check-code] FAILED: remote scan failed: {err}", "violations": [err], "measured_lines": {}, "repo_mass": {"source_files": 0, "source_lines": 0, "test_files": 0, "test_lines": 0, "estimated_tokens": 0}, "duplicate_blocks": [], "unreferenced_symbols": [], "diagnose": None}
    try:
        parsed = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        return {"passed": False, "report": f"[check-code] FAILED: invalid remote JSON: {exc}", "violations": [str(exc)], "measured_lines": {}, "repo_mass": {"source_files": 0, "source_lines": 0, "test_files": 0, "test_lines": 0, "estimated_tokens": 0}, "duplicate_blocks": [], "unreferenced_symbols": [], "diagnose": None}
    if not isinstance(parsed, dict) or parsed.get("error"):
        msg = str(parsed.get("error") if isinstance(parsed, dict) else "unexpected remote payload")
        return {"passed": False, "report": f"[check-code] FAILED: {msg}", "violations": [msg], "measured_lines": {}, "repo_mass": {"source_files": 0, "source_lines": 0, "test_files": 0, "test_lines": 0, "estimated_tokens": 0}, "duplicate_blocks": [], "unreferenced_symbols": [], "diagnose": None}
    return parsed


def run_code_check(
    repo_dir: str | Path,
    *,
    layer_order: list[str] | None = None,
    ssh_host: str | None = None,
    ignore_paths: list[Path | str] | None = None,
    diagnose: bool = False,
    skip_git: bool = False,
) -> dict[str, Any]:
    layers = [str(x).strip() for x in (layer_order or []) if str(x).strip()]
    host = str(ssh_host or "").strip() or None
    ignore_scopes: list[str] = []
    resolved_ignores: list[Path] = []
    for raw in ignore_paths or []:
        if isinstance(raw, Path):
            resolved_ignores.append(raw.resolve())
        elif (s := str(raw).strip()):
            if Path(s).is_absolute():
                resolved_ignores.append(Path(s).resolve())
            elif (norm := normalize_path(s)):
                ignore_scopes.append(norm)
    if host:
        return _run_remote_scanner(str(repo_dir), layers=layers, ssh_host=host, diagnose=diagnose, skip_git=skip_git, ignore_scopes=ignore_scopes)
    return scan_repository(
        repo_dir,
        layer_order=layers,
        ignore_scopes=ignore_scopes,
        diagnose=diagnose,
        skip_git=skip_git,
        resolved_ignores=resolved_ignores,
        git_runner=run_git_cmd,
    )


def _run_shell_with_timeout(cmd: str, cwd: str | None, timeout_val: float) -> tuple[bytes, int, bool]:
    popen_kw: dict[str, Any] = {"shell": True, "cwd": cwd, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    if sys.platform == "win32":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kw["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kw)
    try:
        out, _ = proc.communicate(timeout=timeout_val if timeout_val > 0 else None)
        return out or b"", int(proc.returncode or 0), False
    except subprocess.TimeoutExpired as exc:
        partial = exc.output if isinstance(exc.output, bytes) else (exc.output.encode("utf-8", errors="replace") if isinstance(exc.output, str) else b"")
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            tail, _ = proc.communicate(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            tail = b""
        combined = tail if partial and (tail or b"").startswith(partial) else partial + (tail or b"")
        return combined + f"\n[pm_track] Command timed out after {timeout_val:.2f}s (exit 124).\n".encode("utf-8"), 124, True


def _allocate_log_file(log_dir: Path, task_id: str, label: str) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{sanitize_filename_part(task_id)}-{sanitize_filename_part(label)}"
    cand = log_dir / f"{stem}.log"
    idx = 2
    while cand.exists():
        cand = log_dir / f"{stem}-{idx}.log"
        idx += 1
    return cand


def _handle_standalone_code_check(args: argparse.Namespace, state_path: Path) -> int:
    data: dict[str, Any] | None = None
    if state_path.is_file():
        with file_lock(state_path):
            data = load_schedule(state_path)
    elif bool(getattr(args, "save_baseline", False)):
        return err_exit(f"State file not found: {state_path}. Cannot use --save-baseline without schedule.json.")

    out_raw = str(getattr(args, "out", None) or "").strip() or None
    if out_raw and is_protected_output_path(Path(out_raw)):
        return err_exit(f"Refusing to write --out to protected file '{Path(out_raw).name}'.")

    eff_ssh = (str(getattr(args, "ssh_host", None) or "").strip() or str((data or {}).get("ssh_host") or "").strip()) or None
    eff_repo = str(getattr(args, "repo_dir", None) or "").strip() or str((data or {}).get("repo_dir") or "").strip()
    if not eff_repo:
        if eff_ssh:
            return err_exit("--repo-dir (or schedule repo_dir) is required with --ssh-host.")
        eff_repo = str(Path.cwd())

    raw_layers = getattr(args, "layer_order", None)
    if raw_layers is not None:
        layers = parse_csv_list(raw_layers)
    else:
        layers = list(((data or {}).get("code_rules") or {}).get("layer_order") or [])

    vcs = str((data or {}).get("vcs") or ("git" if not data else "none")).strip().lower()
    skip_git = vcs != "git"
    ignores: list[Path | str] = list((data or {}).get("denied_paths") or [])
    if state_path.is_file():
        ignores.append(state_path.resolve().parent)

    res = run_code_check(
        eff_repo,
        layer_order=layers,
        ssh_host=eff_ssh,
        ignore_paths=ignores,
        diagnose=bool(getattr(args, "diagnose", False)),
        skip_git=skip_git,
    )
    if bool(getattr(args, "save_baseline", False)) and state_path.is_file():
        with file_lock(state_path):
            d = load_schedule(state_path)
            rules = d.setdefault("code_rules", {})
            rules["repo_baseline"] = dict(res["repo_mass"])
            if layers:
                rules["layer_order"] = layers
            save_schedule(state_path, d)
        res["baseline_saved"] = True

    if out_raw:
        atomic_write_text(Path(out_raw), json.dumps(res, indent=2) + "\n")
        res["output_file"] = Path(out_raw).as_posix()

    print(json.dumps({
        "passed": res["passed"],
        "violations": res["violations"],
        "repo_mass": res["repo_mass"],
        "duplicate_blocks_count": len(res.get("duplicate_blocks") or []),
        "unreferenced_symbols_count": len(res.get("unreferenced_symbols") or []),
        "duplicate_blocks": (res.get("duplicate_blocks") or [])[:10],
        "unreferenced_symbols": (res.get("unreferenced_symbols") or [])[:15],
        "diagnose": res.get("diagnose"),
        "output_file": res.get("output_file"),
    }, indent=2))
    return 0 if res["passed"] else 1


def build_verify_log_record(
    *,
    verify_log_raw: str,
    task: dict[str, Any],
    data: dict[str, Any],
    state_path: Path,
    label: str,
    cmd_override: str | None,
    check_files: bool,
    check_code: bool,
    metrics_raw: str | None,
    base_ref: str | None,
    patch_file: str | None,
    commit_sha: str | None,
    repo_dir_arg: str | None,
    ssh_host_arg: str | None,
    adversarial: bool,
    probe_kind: str | None,
    diagnose: bool = False,
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Validate an existing verification log file and build a verification record."""
    lp = Path(verify_log_raw)
    if not lp.is_file():
        return None, None, f"Verification log file not found: {verify_log_raw}"
    raw_bytes = lp.read_bytes()
    if not raw_bytes:
        return None, None, f"Verification log file is empty: {verify_log_raw}"
    mtime = lp.stat().st_mtime
    thresholds = [
        ep for r in (task.get("reviews") or [])
        if isinstance(r, dict) and r.get("result") == "fail" and (ep := parse_iso_epoch(r.get("timestamp"))) is not None
    ]
    if (rep := parse_iso_epoch(task.get("reopened_at"))) is not None:
        thresholds.append(rep)
    if thresholds and mtime < max(thresholds) - 1.0:
        return None, None, "Verification log file is stale relative to the latest failed review or reopen timestamp."

    exit_code = 0
    reports: list[str] = []
    vac_hit = detect_vacuous_probe_output(raw_bytes.decode("utf-8", errors="replace"))
    vac_rejected = False
    if vac_hit is not None:
        vac_rejected = True
        exit_code = 1
        reports.append(f"Verification cannot pass with zero executed cases (matched '{vac_hit}').")

    eff_repo = str(repo_dir_arg or "").strip() or str(data.get("repo_dir") or "").strip() or str(Path.cwd())
    eff_ssh = (str(ssh_host_arg or "").strip() or str(data.get("ssh_host") or "").strip()) or None
    file_passed: bool | None = None
    if check_files:
        allowed = [norm for f in (task.get("files") or []) if (norm := normalize_path(str(f)))]
        file_passed, frep = check_task_file_scope(
            data, task_id=str(task.get("id") or ""), allowed_scopes=allowed, repo_dir=eff_repo,
            state_path=state_path, base_ref=base_ref, patch_file=patch_file, commit_sha=commit_sha, ssh_host=eff_ssh,
        )
        reports.append(frep)
        if not file_passed:
            exit_code = 1

    code_passed: bool | None = None
    code_res: dict[str, Any] | None = None
    if check_code:
        layers = list(((data.get("code_rules") or {}).get("layer_order")) or [])
        code_res = run_code_check(
            eff_repo, layer_order=layers, ssh_host=eff_ssh,
            ignore_paths=[state_path.resolve().parent, *(data.get("denied_paths") or [])],
            diagnose=diagnose,
            skip_git=(str(data.get("vcs") or "git").lower() != "git"),
        )
        code_passed = bool(code_res["passed"])
        reports.append(str(code_res["report"]))
        if not code_passed:
            exit_code = 1

    metric_passed: bool | None = None
    parsed_metrics: dict[str, float] | None = None
    if metrics_raw:
        try:
            parsed_metrics = parse_metrics_input(metrics_raw)
        except ValueError as exc:
            return None, None, str(exc)
        metric_passed, _, mrep = evaluate_metrics(parsed_metrics, data.get("metrics") or {})
        reports.append(mrep)
        if not metric_passed:
            exit_code = 1

    owner = str(task.get("owner_worker") or "").strip()
    owner_model = str(((data.get("workers") or {}).get(owner) or {}).get("model") or "").strip()
    vcs = str(data.get("vcs") or "git").strip().lower()
    rec: dict[str, Any] = {
        "label": label,
        "cmd": cmd_override or f"[verify-log] {lp.name}",
        "exit_code": exit_code,
        "log_path": lp.resolve().as_posix(),
        "log_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "timestamp": utc_now(),
        "duration_sec": 0.0,
        "after_review_count": len(task.get("reviews") or []),
    }
    if owner_model:
        rec["owner_model"] = owner_model
    if vcs == "git" and (tb := resolve_git_commit(eff_repo, base_ref or "HEAD", eff_ssh)):
        rec["tested_base_commit"] = tb
    if file_passed is not None:
        rec["file_check_passed"] = file_passed
    if code_passed is not None:
        rec["code_check_passed"] = code_passed
        if isinstance(code_res, dict):
            rec["repo_mass"] = code_res.get("repo_mass")
            rec["duplicate_blocks_count"] = len(code_res.get("duplicate_blocks") or [])
            rec["unreferenced_symbols_count"] = len(code_res.get("unreferenced_symbols") or [])
            if diagnose:
                rec["diagnose"] = code_res.get("diagnose")
    if metric_passed is not None:
        rec["metric_check_passed"] = metric_passed
        rec["metrics"] = parsed_metrics
    if adversarial:
        rec["adversarial"] = True
    if probe_kind:
        rec["probe_kind"] = probe_kind
    if vac_rejected:
        rec["vacuous_probe_rejected"] = True
    return rec, ("\n".join(reports) if reports else None), None


def _handle_standalone_baseline(args: argparse.Namespace, state_path: Path) -> int:
    if not state_path.is_file():
        return err_exit(f"State file not found: {state_path}. Cannot run --baseline without schedule.json.")
    timeout_val = float(getattr(args, "timeout", 300.0))
    lock_timeout = float(getattr(args, "lock_timeout", 1800.0))
    if timeout_val < 0 or lock_timeout < 0:
        return err_exit("--timeout and --lock-timeout must be non-negative.")
    cli_lock = str(getattr(args, "resource_lock", None) or "").strip() or None
    if cli_lock is not None and not is_valid_resource_lock_name(cli_lock):
        return err_exit(f"Invalid --resource-lock '{cli_lock}'.")

    with file_lock(state_path):
        snap = load_schedule(state_path)
    bcmd = str(snap.get("baseline_cmd") or "").strip()
    if not bcmd:
        return err_exit("No baseline_cmd registered in schedule.json. Set baseline_cmd via 'pm_track.py plan'.")

    eff_cwd = str(getattr(args, "cwd", None) or "").strip() or str(snap.get("repo_dir") or "").strip() or None
    log_dir = Path(str(getattr(args, "log_dir", None) or (state_path.resolve().parent / "logs")))
    label = str(getattr(args, "label", None) or "baseline").strip() or "baseline"
    if label == "test":
        label = "baseline"

    lock_wait_sec: float | None = None
    with contextlib.ExitStack() as stack:
        if cli_lock:
            tw0 = time.monotonic()
            try:
                stack.enter_context(file_lock(get_resource_lock_path(cli_lock), timeout_sec=lock_timeout))
            except TimeoutError:
                return err_exit(f"Timed out after {lock_timeout:g}s waiting for resource lock '{cli_lock}'.")
            lock_wait_sec = round(max(0.0, time.monotonic() - tw0), 3)
        t0 = time.monotonic()
        raw_out, exit_code, timed_out = _run_shell_with_timeout(bcmd, eff_cwd, timeout_val)
        dur_sec = round(max(0.0, time.monotonic() - t0), 3)

    vac_rejected = False
    if exit_code == 0:
        if (vac_hit := detect_vacuous_probe_output(raw_out.decode("utf-8", errors="replace"))) is not None:
            vac_rejected = True
            exit_code = 1
            raw_out += f"\nVerification cannot pass with zero executed cases (matched '{vac_hit}').\n".encode("utf-8")

    log_file = _allocate_log_file(log_dir, "project", label)
    log_file.write_bytes(raw_out)
    out: dict[str, Any] = {
        "baseline": True,
        "label": label,
        "cmd": bcmd,
        "exit_code": int(exit_code),
        "log_path": log_file.resolve().as_posix(),
        "log_sha256": hashlib.sha256(raw_out).hexdigest(),
        "timestamp": utc_now(),
        "duration_sec": dur_sec,
    }
    if timed_out:
        out["timed_out"] = True
    if vac_rejected:
        out["vacuous_probe_rejected"] = True
    if cli_lock:
        out["resource_lock"] = cli_lock
        out["lock_wait_sec"] = lock_wait_sec
    print(json.dumps(out, indent=2))
    return int(exit_code)


def cmd_verify(args: argparse.Namespace, state_path: Path) -> int:
    """Run or log task verifications/probes with resource locks, or run standalone baseline/AST checks."""
    use_baseline = bool(getattr(args, "baseline", False))
    cmd_arg = getattr(args, "cmd", None)
    vlog_arg = getattr(args, "verify_log", None)
    if use_baseline and (cmd_arg or vlog_arg):
        return err_exit("--baseline cannot be combined with --cmd or --verify-log.")

    tid = str(getattr(args, "task", None) or "").strip()
    if not tid:
        if use_baseline:
            return _handle_standalone_baseline(args, state_path)
        if bool(getattr(args, "check_code", False)) or bool(getattr(args, "diagnose", False)):
            return _handle_standalone_code_check(args, state_path)
        return err_exit("Specify --task <tid> for task verification, --baseline, or --check-code [--diagnose] for repository checks.")

    timeout_val = float(getattr(args, "timeout", 300.0))
    lock_timeout = float(getattr(args, "lock_timeout", 1800.0))
    if timeout_val < 0 or lock_timeout < 0:
        return err_exit("--timeout and --lock-timeout must be non-negative.")

    raw_pk = str(getattr(args, "probe_kind", None) or "").strip().lower() or None
    if raw_pk is not None and raw_pk not in VALID_PROBE_KINDS:
        return err_exit(f"Invalid --probe-kind '{raw_pk}'.")
    adversarial = bool(getattr(args, "adversarial", False)) or (raw_pk is not None)
    repro_fail = bool(getattr(args, "repro_fail", False))
    check_files = bool(getattr(args, "check_files", False))
    diagnose_flag = bool(getattr(args, "diagnose", False))
    check_code = bool(getattr(args, "check_code", False)) or diagnose_flag
    save_baseline = bool(getattr(args, "save_baseline", False))
    metrics_arg = getattr(args, "metrics", None)
    if not any((cmd_arg, use_baseline, vlog_arg, check_files, check_code, metrics_arg)):
        return err_exit("verify --task requires at least one of --cmd, --baseline, --verify-log, --check-files, --check-code, or --metrics.")

    cli_lock = str(getattr(args, "resource_lock", None) or "").strip() or None
    if cli_lock is not None and not is_valid_resource_lock_name(cli_lock):
        return err_exit(f"Invalid --resource-lock '{cli_lock}'.")

    with file_lock(state_path):
        snap = load_schedule(state_path)
        if tid not in (snap.get("tasks") or {}):
            return err_exit(f"Task '{tid}' not found.")
        task_snap = snap["tasks"][tid]
        allowed_scopes = [norm for f in (task_snap.get("files") or []) if (norm := normalize_path(str(f)))]
        task_lock = str(task_snap.get("resource_lock") or "").strip() or None

    if use_baseline:
        cmd_arg = str(snap.get("baseline_cmd") or "").strip()
        if not cmd_arg:
            return err_exit("No baseline_cmd registered in schedule.json. Set baseline_cmd via 'pm_track.py plan'.")

    eff_lock = cli_lock or task_lock
    eff_cwd = str(getattr(args, "cwd", None) or "").strip() or (str(snap.get("repo_dir") or "").strip() or None if use_baseline else None)
    log_dir = Path(str(getattr(args, "log_dir", None) or (state_path.resolve().parent / "logs")))
    label = str(getattr(args, "label", None) or "test").strip() or "test"
    if use_baseline and label == "test":
        label = "baseline"

    if vlog_arg:
        with file_lock(state_path):
            data = load_schedule(state_path)
            task = data["tasks"][tid]
            rec, crep, emsg = build_verify_log_record(
                verify_log_raw=str(vlog_arg), task=task, data=data, state_path=state_path, label=label,
                cmd_override=cmd_arg, check_files=check_files, check_code=check_code, metrics_raw=metrics_arg,
                base_ref=getattr(args, "base", None), patch_file=getattr(args, "patch_file", None),
                commit_sha=getattr(args, "commit", None), repo_dir_arg=getattr(args, "repo_dir", None),
                ssh_host_arg=getattr(args, "ssh_host", None), adversarial=adversarial, probe_kind=raw_pk,
                diagnose=diagnose_flag,
            )
            if emsg or rec is None:
                return err_exit(emsg or "Verification log check failed.")
            if save_baseline and isinstance(rec.get("repo_mass"), dict):
                data.setdefault("code_rules", {})["repo_baseline"] = dict(rec["repo_mass"])
                rec["baseline_saved"] = True
            task.setdefault("verifications", []).append(rec)
            task["updated_at"] = rec["timestamp"]
            if int(rec["exit_code"]) != 0 and not repro_fail and int(task.get("reopen_count", 0)) >= 1:
                task["needs_arch_challenge"] = True
                append_replan_log(data, "arch-challenge-triggered", tid, f"verify_exit={rec['exit_code']}", "reopened task failed verification")
            save_schedule(state_path, data)
        if crep and rec["exit_code"] != 0:
            print(crep, file=sys.stderr)
        print(json.dumps({"task": tid, **rec}, indent=2))
        return int(rec["exit_code"])

    parsed_metrics: dict[str, float] | None = None
    if metrics_arg:
        try:
            parsed_metrics = parse_metrics_input(str(metrics_arg))
        except ValueError as exc:
            return err_exit(str(exc))

    raw_out, exit_code, timed_out, dur_sec = b"", 0, False, 0.0
    lock_wait_sec: float | None = None
    reports: list[str] = []
    file_passed: bool | None = None
    code_passed: bool | None = None
    code_res: dict[str, Any] | None = None
    eff_repo = str(getattr(args, "repo_dir", None) or "").strip() or str(snap.get("repo_dir") or "").strip() or eff_cwd or str(Path.cwd())
    eff_ssh = (str(getattr(args, "ssh_host", None) or "").strip() or str(snap.get("ssh_host") or "").strip()) or None

    with contextlib.ExitStack() as stack:
        if eff_lock:
            tw0 = time.monotonic()
            try:
                stack.enter_context(file_lock(get_resource_lock_path(eff_lock), timeout_sec=lock_timeout))
            except TimeoutError:
                return err_exit(f"Timed out after {lock_timeout:g}s waiting for resource lock '{eff_lock}'.")
            lock_wait_sec = round(max(0.0, time.monotonic() - tw0), 3)

        if cmd_arg:
            t0 = time.monotonic()
            raw_out, exit_code, timed_out = _run_shell_with_timeout(str(cmd_arg), eff_cwd, timeout_val)
            dur_sec = round(max(0.0, time.monotonic() - t0), 3)

        if check_files:
            file_passed, frep = check_task_file_scope(
                snap, task_id=tid, allowed_scopes=allowed_scopes, repo_dir=eff_repo, state_path=state_path,
                base_ref=getattr(args, "base", None), patch_file=getattr(args, "patch_file", None),
                commit_sha=getattr(args, "commit", None), ssh_host=eff_ssh,
            )
            reports.append(frep)

        if check_code:
            layers = list(((snap.get("code_rules") or {}).get("layer_order")) or [])
            code_res = run_code_check(
                eff_repo, layer_order=layers, ssh_host=eff_ssh,
                ignore_paths=[state_path.resolve().parent, *(snap.get("denied_paths") or [])],
                diagnose=diagnose_flag,
                skip_git=(str(snap.get("vcs") or "git").lower() != "git"),
            )
            code_passed = bool(code_res["passed"])
            reports.append(str(code_res["report"]))

    metric_passed: bool | None = None
    if parsed_metrics is not None:
        metric_passed, _, mrep = evaluate_metrics(parsed_metrics, snap.get("metrics") or {})
        reports.append(mrep)

    vac_rejected = False
    if exit_code == 0 and not repro_fail and cmd_arg:
        if (vac_hit := detect_vacuous_probe_output(raw_out.decode("utf-8", errors="replace"))) is not None:
            vac_rejected = True
            reports.append(f"Verification cannot pass with zero executed cases (matched '{vac_hit}').")

    if (file_passed is False or code_passed is False or metric_passed is False or vac_rejected) and exit_code == 0:
        exit_code = 1
    if reports:
        raw_out += (("\n" if cmd_arg else "") + "\n".join(reports) + "\n").encode("utf-8")

    log_file = _allocate_log_file(log_dir, tid, label)
    log_file.write_bytes(raw_out)
    now = utc_now()
    rec = {
        "label": label,
        "cmd": str(cmd_arg) if cmd_arg else "[pm_track verify checks]",
        "exit_code": int(exit_code),
        "log_path": log_file.resolve().as_posix(),
        "log_sha256": hashlib.sha256(raw_out).hexdigest(),
        "timestamp": now,
        "duration_sec": dur_sec,
    }
    if timed_out:
        rec["timed_out"] = True
    if file_passed is not None:
        rec["file_check_passed"] = file_passed
    if code_passed is not None:
        rec["code_check_passed"] = code_passed
        if isinstance(code_res, dict):
            rec["repo_mass"] = code_res.get("repo_mass")
            rec["duplicate_blocks_count"] = len(code_res.get("duplicate_blocks") or [])
            rec["unreferenced_symbols_count"] = len(code_res.get("unreferenced_symbols") or [])
            if diagnose_flag:
                rec["diagnose"] = code_res.get("diagnose")
    if metric_passed is not None:
        rec["metric_check_passed"] = metric_passed
        rec["metrics"] = parsed_metrics
    if repro_fail:
        rec["repro_fail"] = True
    if adversarial:
        rec["adversarial"] = True
    if raw_pk:
        rec["probe_kind"] = raw_pk
    if vac_rejected:
        rec["vacuous_probe_rejected"] = True
    if eff_lock:
        rec["resource_lock"] = eff_lock
        rec["lock_wait_sec"] = lock_wait_sec
    if str(snap.get("vcs") or "git").lower() == "git" and (tb := resolve_git_commit(eff_repo, getattr(args, "base", None) or "HEAD", eff_ssh)):
        rec["tested_base_commit"] = tb

    with file_lock(state_path):
        data = load_schedule(state_path)
        task = data["tasks"][tid]
        owner = str(task.get("owner_worker") or "").strip()
        if (om := str(((data.get("workers") or {}).get(owner) or {}).get("model") or "").strip()):
            rec["owner_model"] = om
        rec["after_review_count"] = len(task.get("reviews") or [])
        if save_baseline and isinstance(rec.get("repo_mass"), dict):
            data.setdefault("code_rules", {})["repo_baseline"] = dict(rec["repo_mass"])
            rec["baseline_saved"] = True
        task.setdefault("verifications", []).append(rec)
        task["updated_at"] = now
        if int(exit_code) != 0 and not repro_fail and int(task.get("reopen_count", 0)) >= 1:
            task["needs_arch_challenge"] = True
            append_replan_log(data, "arch-challenge-triggered", tid, f"verify_exit={exit_code}", "reopened task failed verification")
        save_schedule(state_path, data)

    print(json.dumps({"task": tid, **rec}, indent=2))
    return int(exit_code)
