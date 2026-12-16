"""Static code structure checks, whole-repo diagnostics, and code structure metrics."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Any

from .code_scanner import scan_repository
from .storage import (
    atomic_write_text,
    err_exit,
    file_lock,
    is_protected_output_path,
    load_schedule,
    normalize_path,
    parse_csv_list,
    run_git_cmd,
    save_schedule,
    utc_now,
)


def _compute_net_delta(
    repo_mass: dict[str, int], repo_baseline: dict[str, Any] | None
) -> dict[str, int] | None:
    """Compute net delta between current repo_mass and saved repo_baseline."""
    if not isinstance(repo_baseline, dict) or not repo_baseline:
        return None
    keys = ("source_files", "source_lines", "test_files", "test_lines", "estimated_tokens")
    if not any(k in repo_baseline for k in keys):
        return None
    return {k: int(repo_mass.get(k, 0)) - int(repo_baseline.get(k, 0)) for k in keys}


def _empty_repo_mass() -> dict[str, int]:
    return {
        "source_files": 0,
        "source_lines": 0,
        "test_files": 0,
        "test_lines": 0,
        "estimated_tokens": 0,
    }


def _remote_error_result(msg: str) -> dict[str, Any]:
    return {
        "passed": False,
        "report": f"[pm_track check-code] FAILED: {msg}",
        "violations": [msg],
        "measured_lines": {},
        "repo_mass": _empty_repo_mass(),
        "duplicate_blocks": [],
        "unreferenced_symbols": [],
        "diagnose": None,
        "remote_mode": True,
        "remote_diagnose_skipped": False,
    }


def _run_remote_code_structure_check(
    repo_dir: str,
    *,
    layers: list[str],
    ssh_host: str,
    diagnose: bool = False,
    skip_git: bool = False,
    ignore_scopes: list[str] | None = None,
) -> dict[str, Any]:
    """Stream code_scanner.py over non-interactive SSH for full remote checks and diagnostics."""
    if shutil.which("ssh") is None:
        return _remote_error_result("ssh executable not found on PATH.")

    scanner_path = Path(__file__).resolve().parent / "code_scanner.py"
    try:
        scanner_src = scanner_path.read_text(encoding="utf-8")
    except OSError as exc:
        return _remote_error_result(f"Failed to read code_scanner.py: {exc}")

    cfg_json = json.dumps(
        {
            "repo_dir": repo_dir.replace("\\", "/"),
            "layer_order": layers,
            "ignore_scopes": list(ignore_scopes or []),
            "diagnose": bool(diagnose),
            "skip_git": bool(skip_git),
        }
    )
    streamed_payload = (
        f"{scanner_src}\n"
        f"_REMOTE_CFG = {cfg_json!r}\n"
        "_cli_main(_REMOTE_CFG)\n"
    ).encode("utf-8")

    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", ssh_host, "python3", "-B", "-"],
        input=streamed_payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip() or f"ssh exit {proc.returncode}"
        return _remote_error_result(
            f"remote code structure check on '{ssh_host}' failed: {err}"
        )
    try:
        parsed = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        return _remote_error_result(
            f"Invalid JSON from remote code structure check on '{ssh_host}': {exc}"
        )
    if not isinstance(parsed, dict):
        return _remote_error_result(
            f"Invalid JSON payload type from remote code structure check on '{ssh_host}': "
            f"expected object, got {type(parsed).__name__}."
        )
    if parsed.get("error"):
        return _remote_error_result(str(parsed["error"]))

    raw_viols = parsed.get("violations")
    violations = [str(v) for v in raw_viols] if isinstance(raw_viols, list) else []
    raw_measured = parsed.get("measured_lines")
    measured = (
        {str(k): int(v) for k, v in raw_measured.items()}
        if isinstance(raw_measured, dict)
        else {}
    )
    raw_mass = parsed.get("repo_mass")
    repo_mass = raw_mass if isinstance(raw_mass, dict) else _empty_repo_mass()
    raw_dups = parsed.get("duplicate_blocks")
    duplicate_blocks = raw_dups if isinstance(raw_dups, list) else []
    raw_unref = parsed.get("unreferenced_symbols")
    unreferenced_symbols = raw_unref if isinstance(raw_unref, list) else []
    raw_diag = parsed.get("diagnose")
    diagnose_report = raw_diag if isinstance(raw_diag, dict) else None

    passed = len(violations) == 0
    if passed:
        report = f"[pm_track check-code] PASSED: {len(measured)} file(s) checked with 0 violations."
    else:
        report = (
            f"[pm_track check-code] FAILED: {len(violations)} violation(s) found.\n"
            + "\n".join(f"  - {v}" for v in violations)
        )
    return {
        "passed": passed,
        "report": report,
        "violations": violations,
        "measured_lines": measured,
        "repo_mass": repo_mass,
        "duplicate_blocks": duplicate_blocks,
        "unreferenced_symbols": unreferenced_symbols,
        "diagnose": diagnose_report,
        "remote_mode": True,
        "remote_diagnose_skipped": False,
    }


def analyze_code_structure(
    repo_dir: str | Path,
    *,
    layer_order: list[str] | tuple[str, ...] | None = None,
    ssh_host: str | None = None,
    ignore_paths: list[Path | str] | None = None,
    diagnose: bool = False,
    skip_git: bool = False,
) -> dict[str, Any]:
    """Run deterministic code checks (layer order, stray files, conflicts) and diagnostics."""
    layers = [str(item).strip() for item in (layer_order or []) if str(item).strip()]

    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        remote_scopes: list[str] = []
        for raw_ign in ignore_paths or []:
            if isinstance(raw_ign, str) and not Path(raw_ign).is_absolute():
                norm_sc = normalize_path(raw_ign)
                if norm_sc and norm_sc not in remote_scopes:
                    remote_scopes.append(norm_sc)
        return _run_remote_code_structure_check(
            str(repo_dir),
            layers=layers,
            ssh_host=host,
            diagnose=diagnose,
            skip_git=skip_git,
            ignore_scopes=remote_scopes,
        )

    root = Path(str(repo_dir))
    resolved_ignores: list[Path] = []
    ignore_scopes: list[str] = []
    if root.exists() and root.is_dir():
        root_resolved = root.resolve()
        for raw_ign in ignore_paths or []:
            if isinstance(raw_ign, Path):
                try:
                    res_ign = raw_ign.resolve()
                    resolved_ignores.append(res_ign)
                    if res_ign.is_relative_to(root_resolved):
                        rel_ign = normalize_path(res_ign.relative_to(root_resolved).as_posix())
                        if rel_ign and rel_ign not in ignore_scopes:
                            ignore_scopes.append(rel_ign)
                except OSError:
                    continue
            else:
                raw_str = str(raw_ign or "").strip()
                if not raw_str:
                    continue
                cand_p = Path(raw_str)
                if cand_p.is_absolute():
                    try:
                        res_ign = cand_p.resolve()
                        resolved_ignores.append(res_ign)
                        if res_ign.is_relative_to(root_resolved):
                            rel_ign = normalize_path(res_ign.relative_to(root_resolved).as_posix())
                            if rel_ign and rel_ign not in ignore_scopes:
                                ignore_scopes.append(rel_ign)
                    except OSError:
                        continue
                else:
                    norm_sc = normalize_path(raw_str)
                    if norm_sc and norm_sc not in ignore_scopes:
                        ignore_scopes.append(norm_sc)

    scan_res = scan_repository(
        repo_dir,
        layer_order=layers,
        ignore_scopes=ignore_scopes,
        diagnose=diagnose,
        skip_git=skip_git,
        resolved_ignores=resolved_ignores,
        git_runner=run_git_cmd,
    )
    return {
        **scan_res,
        "remote_mode": False,
        "remote_diagnose_skipped": False,
    }


def run_code_structure_check(
    repo_dir: str | Path,
    *,
    layer_order: list[str] | tuple[str, ...] | None = None,
    ssh_host: str | None = None,
    ignore_paths: list[Path | str] | None = None,
    skip_git: bool = False,
) -> tuple[bool, str, list[str], dict[str, int]]:
    """Run deterministic code checks on repo_dir and return (passed, report, violations, measured_lines)."""
    res = analyze_code_structure(
        repo_dir,
        layer_order=layer_order,
        ssh_host=ssh_host,
        ignore_paths=ignore_paths,
        diagnose=False,
        skip_git=skip_git,
    )
    return res["passed"], res["report"], res["violations"], res["measured_lines"]


def resolve_code_check_config(
    args: argparse.Namespace, data: dict[str, Any] | None
) -> list[str]:
    """Resolve effective layer order from CLI args and schedule state."""
    rules = (
        data.get("code_rules")
        if isinstance(data, dict) and isinstance(data.get("code_rules"), dict)
        else {}
    )
    raw_layer_arg = getattr(args, "layer_order", None)
    if raw_layer_arg is not None:
        return parse_csv_list(str(raw_layer_arg), normalize_paths=False)
    saved_layers = rules.get("layer_order")
    return (
        [str(x).strip() for x in saved_layers if str(x).strip()]
        if isinstance(saved_layers, list)
        else []
    )


def _format_delta_str(delta: dict[str, int]) -> str:
    """Format a net delta dict with explicit +/- signs."""
    return (
        f"source_files={delta['source_files']:+d}, "
        f"source_lines={delta['source_lines']:+d}, "
        f"test_files={delta['test_files']:+d}, "
        f"test_lines={delta['test_lines']:+d}, "
        f"estimated_tokens={delta['estimated_tokens']:+d}"
    )


def _format_concise_summary(
    *,
    passed: bool,
    repo_display: str,
    repo_mass: dict[str, int],
    net_delta: dict[str, int] | None,
    violations: list[str],
    duplicate_blocks: list[dict[str, Any]],
    unreferenced_symbols: list[dict[str, Any]],
    diagnose_report: dict[str, Any] | None,
    report_out: str | None,
    baseline_saved: bool,
    remote_diagnose_skipped: bool = False,
) -> str:
    """Build a concise check-code stdout summary strictly bounded to at most 25 lines."""
    status = "PASSED" if passed else "FAILED"
    has_diag = isinstance(diagnose_report, dict)
    dup_cap = 18 if has_diag else 22
    unref_cap = 20 if has_diag else 23
    lines: list[str] = [
        f"[check-code] {status}: repo={repo_display}, violations={len(violations)}",
        (
            f"Repo files and lines: source_files={repo_mass['source_files']}, "
            f"source_lines={repo_mass['source_lines']}, "
            f"test_files={repo_mass['test_files']}, "
            f"test_lines={repo_mass['test_lines']}, "
            f"estimated_tokens={repo_mass['estimated_tokens']}"
        ),
    ]
    if net_delta is not None:
        lines.append(f"Net delta: {_format_delta_str(net_delta)}")
    if remote_diagnose_skipped:
        lines.append(
            "Diagnostics: skipped over --ssh-host "
            "(remote check covers lines, layers, conflict markers, and stray files only)"
        )
    else:
        lines.append(
            f"Diagnostics: duplicate_blocks={len(duplicate_blocks)}, "
            f"unreferenced_symbols={len(unreferenced_symbols)}"
        )
    if baseline_saved:
        lines.append("Saved: baseline")

    if violations:
        lines.append(f"Top violations ({min(5, len(violations))}/{len(violations)}):")
        for viol in violations[:5]:
            lines.append(f"  - {viol}")

    if duplicate_blocks and len(lines) < dup_cap - 1:
        lines.append(f"Top duplicate blocks ({min(5, len(duplicate_blocks))}/{len(duplicate_blocks)}):")
        for cluster in duplicate_blocks[:5]:
            if len(lines) >= dup_cap:
                break
            max_span = max((int(f.get("line_span", 0)) for f in cluster["files"]), default=0)
            paths = ", ".join(
                f"{f['path']}:{f['start_line']} ({f['symbol']})" for f in cluster["files"][:3]
            )
            lines.append(f"  - {cluster['hash']} ({cluster['kind']}, {max_span}L): {paths}")

    if unreferenced_symbols and len(lines) < unref_cap - 1:
        lines.append(
            f"Top unreferenced symbols ({min(5, len(unreferenced_symbols))}/{len(unreferenced_symbols)}):"
        )
        for sym in unreferenced_symbols[:5]:
            if len(lines) >= unref_cap:
                break
            lines.append(f"  - {sym['path']}:{sym['line']} {sym['symbol']}")

    if has_diag and len(lines) < 24:
        largest = diagnose_report.get("top_largest_files", [])
        coupling = diagnose_report.get("top_import_coupling", [])
        churn = diagnose_report.get("top_git_churn", [])
        untested = diagnose_report.get("untested_source_dirs", [])
        if largest and len(lines) < 24:
            top_l = ", ".join(
                f"{r['path']} ({r['lines']}L{' test' if r.get('is_test') else ''})"
                for r in largest[:5]
            )
            lines.append(f"Top largest files: {top_l}")
        if coupling and len(lines) < 24:
            top_c = ", ".join(
                f"{r['path']} (in={r['inbound_imports']}, out={r['outbound_imports']})"
                for r in coupling[:5]
            )
            lines.append(f"Top import coupling: {top_c}")
        if churn and len(lines) < 24:
            top_g = ", ".join(f"{r['path']} ({r['commits']})" for r in churn[:5])
            lines.append(f"Top git churn: {top_g}")
        if untested and len(lines) < 24:
            lines.append(f"Untested source dirs ({len(untested)}): {', '.join(untested[:5])}")

    if report_out:
        if len(lines) >= 25:
            lines = lines[:24]
        lines.append(f"Report written: {report_out}")

    return "\n".join(lines[:25])


def cmd_check_code(args: argparse.Namespace, state_path: Path) -> int:
    """CLI handler for check-code with whole-repo diagnostics, baseline, and static metrics."""
    save_baseline = bool(getattr(args, "save_baseline", False))
    diagnose = bool(getattr(args, "diagnose", False))
    report_out_raw = getattr(args, "report_out", None)
    report_out = str(report_out_raw).strip() if report_out_raw and str(report_out_raw).strip() else None
    if report_out and is_protected_output_path(Path(report_out)):
        return err_exit(
            f"Refusing to write check-code --report-out to protected file '{Path(report_out).name}'."
        )

    data: dict[str, Any] | None = None
    if state_path.exists():
        with file_lock(state_path):
            data = load_schedule(state_path)
    elif save_baseline:
        print(
            f"Error: State file not found: {state_path}. "
            "Cannot use --save-baseline without schedule.json.",
            file=sys.stderr,
        )
        return 1

    layer_order = resolve_code_check_config(args, data)

    raw_ssh = getattr(args, "ssh_host", None)
    eff_ssh = (
        str(raw_ssh).strip()
        if raw_ssh and str(raw_ssh).strip()
        else (str(data.get("ssh_host") or "").strip() if isinstance(data, dict) else "")
    ) or None

    raw_repo = getattr(args, "repo_dir", None)
    eff_repo = (
        str(raw_repo).strip()
        if raw_repo and str(raw_repo).strip()
        else (str(data.get("repo_dir") or "").strip() if isinstance(data, dict) else "")
    )
    if not eff_repo:
        if eff_ssh:
            print(
                "Error: --repo-dir (or schedule repo_dir) is required when using --ssh-host.",
                file=sys.stderr,
            )
            return 1
        eff_repo = str(Path.cwd())

    existing_rules = (
        data.get("code_rules")
        if isinstance(data, dict) and isinstance(data.get("code_rules"), dict)
        else {}
    )
    repo_baseline = (
        existing_rules.get("repo_baseline")
        if isinstance(existing_rules.get("repo_baseline"), dict)
        else None
    )

    vcs = str(data.get("vcs") or "git").strip().lower() if isinstance(data, dict) else "git"
    skip_git = vcs != "git"
    eff_ignore: list[Path | str] = []
    if state_path.exists():
        eff_ignore.append(state_path)
        eff_ignore.append(state_path.parent / f"{state_path.name}.lock")
    if isinstance(data, dict):
        raw_denied = data.get("denied_paths")
        if isinstance(raw_denied, list):
            for dp in raw_denied:
                norm_dp = normalize_path(str(dp))
                if norm_dp and norm_dp not in eff_ignore:
                    eff_ignore.append(norm_dp)

    result = analyze_code_structure(
        eff_repo,
        layer_order=layer_order,
        ssh_host=eff_ssh,
        ignore_paths=eff_ignore,
        diagnose=diagnose,
        skip_git=skip_git,
    )

    remote_mode = bool(result.get("remote_mode", False))
    remote_diagnose_skipped = bool(result.get("remote_diagnose_skipped", False))

    baseline_saved = False
    if state_path.exists():
        with file_lock(state_path):
            state = load_schedule(state_path)
            state_rules = state.setdefault("code_rules", {})
            if not isinstance(state_rules, dict):
                state_rules = {}
                state["code_rules"] = state_rules
            if save_baseline:
                if getattr(args, "layer_order", None) is not None:
                    state_rules["layer_order"] = list(layer_order)
                repo_baseline = {
                    **result["repo_mass"],
                    "saved_at": utc_now(),
                }
                state_rules["repo_baseline"] = repo_baseline
                baseline_saved = True
            eff_net_delta = _compute_net_delta(result["repo_mass"], repo_baseline)
            state_rules["last_repo_mass"] = {
                **result["repo_mass"],
                "net_delta": eff_net_delta,
                "duplicate_blocks_count": len(result["duplicate_blocks"]),
                "unreferenced_symbols_count": len(result["unreferenced_symbols"]),
                "remote_mode": remote_mode,
                "remote_diagnose_skipped": remote_diagnose_skipped,
                "measured_at": utc_now(),
            }
            save_schedule(state_path, state)

    net_delta = _compute_net_delta(result["repo_mass"], repo_baseline)
    repo_display = eff_repo.replace("\\", "/") if eff_ssh else Path(eff_repo).as_posix()

    full_report: dict[str, Any] = {
        "passed": result["passed"],
        "repo_dir": repo_display,
        "layer_order": layer_order,
        "files_checked": len(result["measured_lines"]),
        "repo_mass": result["repo_mass"],
        "net_delta": net_delta,
        "violations": result["violations"],
        "duplicate_blocks": result["duplicate_blocks"],
        "unreferenced_symbols": result["unreferenced_symbols"],
        "diagnose": result["diagnose"],
        "remote_mode": remote_mode,
        "remote_diagnose_skipped": remote_diagnose_skipped,
        "baseline_saved": baseline_saved,
    }

    report_out_posix: str | None = None
    if report_out:
        out_path = Path(report_out)
        atomic_write_text(out_path, json.dumps(full_report, indent=2) + "\n")
        report_out_posix = out_path.as_posix()

    for viol in result["violations"]:
        print(f"Violation: {viol}", file=sys.stderr)

    print(
        _format_concise_summary(
            passed=result["passed"],
            repo_display=repo_display,
            repo_mass=result["repo_mass"],
            net_delta=net_delta,
            violations=result["violations"],
            duplicate_blocks=result["duplicate_blocks"],
            unreferenced_symbols=result["unreferenced_symbols"],
            diagnose_report=result["diagnose"],
            report_out=report_out_posix,
            baseline_saved=baseline_saved,
            remote_diagnose_skipped=remote_diagnose_skipped,
        )
    )
    return 0 if result["passed"] else 1
