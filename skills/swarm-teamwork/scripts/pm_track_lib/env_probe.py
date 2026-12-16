"""Deterministic environment probe for Python, VCS, build tools, and PyPI reachability."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import platform
import shutil
import sys
import time
from typing import Any
import urllib.error
import urllib.request

from .storage import (
    atomic_write_text,
    err_exit,
    get_guards_path,
    is_protected_output_path,
    run_git_cmd,
    utc_now,
)

_PROBED_TOOLS: tuple[str, ...] = (
    "git",
    "cmake",
    "ctest",
    "ninja",
    "pytest",
    "cargo",
    "go",
    "npm",
    "gfortran",
    "julia",
)
_DEFAULT_PYPI_URL = "https://pypi.org/simple/"
_DEFAULT_PYPI_TIMEOUT_SEC = 3.0
_PYPI_SLOW_THRESHOLD_MS = 1500.0


def _detect_vcs_and_head(
    repo_dir: str | Path | None,
    ssh_host: str | None = None,
) -> tuple[str, str | None]:
    """Detect whether repo_dir is a git worktree and return (vcs_detected, git_head)."""
    host = str(ssh_host or "").strip() or None
    if repo_dir is None:
        if host:
            return "snapshot", None
        target: str | Path = Path.cwd()
    else:
        raw = str(repo_dir).strip()
        if not raw:
            if host:
                return "snapshot", None
            target = Path.cwd()
        else:
            target = raw if host else Path(raw)

    if not host and not Path(target).exists():
        return "snapshot", None

    try:
        wt_proc = run_git_cmd(target, ["rev-parse", "--is-inside-work-tree"], ssh_host=host)
    except OSError:
        return "snapshot", None
    if wt_proc.returncode != 0 or wt_proc.stdout.decode("utf-8", errors="replace").strip().lower() != "true":
        return "snapshot", None

    try:
        head_proc = run_git_cmd(target, ["rev-parse", "HEAD"], ssh_host=host)
    except OSError:
        return "git", None
    if head_proc.returncode != 0:
        return "git", None
    head = head_proc.stdout.decode("utf-8", errors="replace").strip() or None
    return "git", head


def _probe_pypi(url: str = _DEFAULT_PYPI_URL, timeout: float = _DEFAULT_PYPI_TIMEOUT_SEC) -> dict[str, Any]:
    """Run a bounded HTTP probe against PyPI to report reachability, latency, and mirror advice."""
    req = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": "swarm-teamwork/1.1.0"},
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            status = int(getattr(resp, "status", 200))
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        reachable = 200 <= status < 400
        return {
            "url": url,
            "reachable": reachable,
            "status": status,
            "latency_ms": latency_ms,
            "recommend_mirror": (not reachable) or (latency_ms >= _PYPI_SLOW_THRESHOLD_MS),
        }
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return {
            "url": url,
            "reachable": False,
            "latency_ms": latency_ms,
            "recommend_mirror": True,
            "error": str(exc),
        }


def _render_env_markdown(report: dict[str, Any]) -> str:
    """Render environment probe results as concise Markdown."""
    lines: list[str] = [
        "# Environment Summary",
        "",
        f"- Checked at: `{report['checked_at']}`",
        f"- Python executable: `{report['python_executable']}`",
        f"- Python version: `{report['python_version']}`",
        f"- Platform: `{report['platform']}` (`{report['platform_detail']}`)",
        f"- VCS detected: `{report['vcs_detected']}`",
    ]
    if report.get("repo_dir"):
        lines.append(f"- Repository directory: `{report['repo_dir']}`")
    if report.get("ssh_host"):
        lines.append(f"- SSH host: `{report['ssh_host']}`")
    if report.get("git_head"):
        lines.append(f"- Git HEAD: `{report['git_head']}`")
    if report.get("python_path_file"):
        lines.append(f"- Cached Python path file: `{report['python_path_file']}`")

    lines.extend(["", "## Available Tools", "", "| Tool | Path |", "| --- | --- |"])
    tools = report.get("available_tools")
    if isinstance(tools, dict):
        for name in _PROBED_TOOLS:
            found = tools.get(name)
            lines.append(f"| `{name}` | `{found}` |" if found else f"| `{name}` | missing |")

    pypi = report.get("pypi")
    if isinstance(pypi, dict):
        lines.extend(
            [
                "",
                "## PyPI Reachability",
                "",
                f"- URL: `{pypi.get('url', _DEFAULT_PYPI_URL)}`",
                f"- Reachable: `{pypi.get('reachable')}`",
                f"- Latency (ms): `{pypi.get('latency_ms')}`",
                f"- Recommend mirror: `{pypi.get('recommend_mirror')}`",
            ]
        )
        if pypi.get("error"):
            lines.append(f"- Error: `{pypi['error']}`")

    lines.append("")
    return "\n".join(lines)


def probe_environment(
    repo_dir: str | Path | None = None,
    ssh_host: str | None = None,
    write_python_path: bool = False,
    check_pypi: bool = False,
    pypi_url: str = _DEFAULT_PYPI_URL,
    pypi_timeout: float = _DEFAULT_PYPI_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Collect deterministic Python, VCS, tool, and optional PyPI facts."""
    host = str(ssh_host or "").strip() or None
    repo_str = str(repo_dir).strip() if repo_dir is not None else ""
    vcs_detected, git_head = _detect_vcs_and_head(repo_str or None, ssh_host=host)
    available_tools: dict[str, str | None] = {
        tool: shutil.which(tool) for tool in _PROBED_TOOLS
    }

    report: dict[str, Any] = {
        "checked_at": utc_now(),
        "python_executable": sys.executable,
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "platform": sys.platform,
        "platform_detail": platform.platform(),
        "repo_dir": repo_str or None,
        "ssh_host": host,
        "vcs_detected": vcs_detected,
        "git_head": git_head,
        "available_tools": available_tools,
    }

    if write_python_path:
        py_path_file = get_guards_path().parent / "python-path.txt"
        atomic_write_text(py_path_file, f"{sys.executable}\n")
        report["python_path_file"] = py_path_file.as_posix()

    if check_pypi:
        report["pypi"] = _probe_pypi(url=pypi_url, timeout=pypi_timeout)

    return report


def cmd_env_probe(args: argparse.Namespace, state_path: Path | None = None) -> int:
    """CLI handler for pm_track.py env-probe."""
    del state_path
    raw_out = getattr(args, "out", None)
    out_path = Path(str(raw_out).strip()) if raw_out and str(raw_out).strip() else None
    if out_path is not None and is_protected_output_path(out_path):
        return err_exit(
            f"Refusing to write env-probe --out to protected file '{out_path.name}'."
        )
    report = probe_environment(
        repo_dir=getattr(args, "repo_dir", None),
        ssh_host=getattr(args, "ssh_host", None),
        write_python_path=bool(getattr(args, "write_python_path", False)),
        check_pypi=bool(getattr(args, "check_pypi", False)),
    )
    if out_path is not None:
        if out_path.suffix.lower() == ".md":
            atomic_write_text(out_path, _render_env_markdown(report))
        else:
            atomic_write_text(out_path, json.dumps(report, indent=2) + "\n")
        report["output_file"] = out_path.as_posix()
    print(json.dumps(report, indent=2))
    return 0
