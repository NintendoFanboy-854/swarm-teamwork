"""Zero-side-effect environment, hook, schema v5, catalog, and quota 'probe' command."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import locale as _locale
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.error
import urllib.request

from .roles import ROLE_SPECS, normalize_locale, resolve_guide_path
from .storage import (
    SCHEMA_VERSION,
    atomic_write_text,
    err_exit,
    file_lock,
    get_guards_path,
    infer_model_vendor,
    is_cooldown_active,
    is_protected_output_path,
    load_local_catalog_models,
    load_schedule,
    parse_cooldown_expiry,
    run_git_cmd,
    save_schedule,
    sync_runtime_guards,
    utc_now,
)
from .telemetry import sync_models_catalog

_PROBED_TOOLS: tuple[str, ...] = (
    "git", "cmake", "ctest", "ninja", "pytest", "cargo", "go", "npm", "gfortran", "julia",
)
_DEFAULT_PYPI_URL = "https://pypi.org/simple/"
_KNOWN_VENDORS = frozenset({"anthropic", "google", "openai", "qwen", "deepseek"})
_REQUIRED_HOOK_TOOLS = ("swarm", "invoke_subagent", "write_file", "edit_file")
_CACHE_TTL_SEC = 24 * 3600


def _detect_system_locale() -> str:
    env_loc = os.environ.get("SWARM_TEAMWORK_LOCALE") or os.environ.get("SWARM_TEAMWORK_SYSTEM_LOCALE") or ""
    if env_loc.strip():
        return normalize_locale(env_loc)
    for k in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        val = os.environ.get(k, "").strip()
        if val and val.split(".")[0].upper() not in ("C", "POSIX"):
            return normalize_locale(val.split(":")[0])
    if sys.platform == "win32":
        try:
            import ctypes  # noqa: PLC0415

            win_tag = _locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
            if win_tag:
                return normalize_locale(win_tag)
        except Exception:
            pass
    try:
        loc_name = _locale.getlocale()[0] or ""
        if loc_name and loc_name.split(".")[0].upper() not in ("C", "POSIX"):
            return normalize_locale(loc_name)
    except Exception:
        pass
    return "en"


def _probe_pypi(url: str = _DEFAULT_PYPI_URL, timeout: float = 3.0) -> dict[str, Any]:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "swarm-teamwork/2.0.0"})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
        ms = round((time.monotonic() - t0) * 1000.0, 1)
        ok = 200 <= status < 400
        return {"url": url, "reachable": ok, "status": status, "latency_ms": ms, "recommend_mirror": (not ok) or ms >= 1500.0}
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        return {"url": url, "reachable": False, "latency_ms": round((time.monotonic() - t0) * 1000.0, 1), "recommend_mirror": True, "error": str(exc)}


def _check_schema_files(
    state_path: Path | None, catalog_path: Path | None, artifact_dir: Path | None
) -> dict[str, Any]:
    issues: list[str] = []
    checked: list[str] = []

    def _inspect_json(p: Path, label: str) -> None:
        if not p.is_file():
            return
        checked.append(p.as_posix())
        try:
            parsed = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            issues.append(f"{label} '{p.as_posix()}' is invalid JSON: {exc}")
            return
        if not isinstance(parsed, dict):
            issues.append(f"{label} '{p.as_posix()}' must be a JSON object.")
            return
        ver = parsed.get("schema_version")
        if isinstance(ver, bool) or ver != SCHEMA_VERSION:
            issues.append(f"{label} '{p.as_posix()}' has schema_version={ver!r} (expected {SCHEMA_VERSION}).")

    if state_path is not None:
        _inspect_json(state_path, "schedule")
    if artifact_dir is not None and artifact_dir.is_dir():
        sched_in_art = artifact_dir / "schedule.json"
        if state_path is None or sched_in_art.resolve() != state_path.resolve():
            _inspect_json(sched_in_art, "schedule")
    eff_cat = catalog_path if catalog_path is not None else (get_guards_path().parent / "model-catalog.json")
    _inspect_json(eff_cat, "model-catalog")
    _inspect_json(get_guards_path(), "runtime-guards")
    return {"schema_version": SCHEMA_VERSION, "passed": len(issues) == 0, "checked": checked, "issues": issues}


def _verify_hooks_isolated(plugin_dir: Path, use_cache: bool = False) -> dict[str, Any]:
    hooks_file = plugin_dir / "hooks.json"
    guard_script = plugin_dir / "skills" / "swarm-teamwork" / "scripts" / "swarm_guard.py"
    if not hooks_file.is_file() or not guard_script.is_file():
        return {"passed": False, "error": f"Missing hooks.json or swarm_guard.py under '{plugin_dir.as_posix()}'."}

    fp = hashlib.sha256(
        hooks_file.read_bytes() + guard_script.read_bytes() + sys.executable.encode("utf-8")
    ).hexdigest()
    cache_file = get_guards_path().parent / "verify-hooks-cache.json"
    if use_cache and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and cached.get("schema_version") == SCHEMA_VERSION
                and cached.get("fingerprint") == fp
                and (time.time() - float(cached.get("ts_epoch", 0))) < _CACHE_TTL_SEC
                and cached.get("passed") is True
            ):
                return {"passed": True, "cached": True, "checks": cached.get("checks", [])}
        except (OSError, json.JSONDecodeError, ValueError):
            pass

    try:
        hdata = json.loads(hooks_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"passed": False, "error": f"Invalid hooks.json: {exc}"}

    matcher = ""
    for entry in hdata.values():
        if isinstance(entry, dict) and isinstance(entry.get("PreToolUse"), list):
            for rule in entry["PreToolUse"]:
                if isinstance(rule, dict) and rule.get("matcher"):
                    matcher = str(rule["matcher"])
                    break
    matched_tools = set(matcher.split("|"))
    missing = [t for t in _REQUIRED_HOOK_TOOLS if t not in matched_tools]
    if missing:
        return {"passed": False, "error": f"hooks.json matcher missing required top-level gate tool(s): {', '.join(missing)}"}

    checks: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="st_probe_hooks_") as td:
        tmp = Path(td)
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["SWARM_TEAMWORK_GUARDS_PATH"] = str(tmp / "guards" / "runtime-guards.json")

        def _invoke(payload: dict[str, Any]) -> dict[str, Any]:
            proc = subprocess.run(
                [sys.executable, "-B", str(guard_script)],
                input=json.dumps(payload),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                check=False,
            )
            if proc.returncode != 0:
                return {"decision": "error", "reason": proc.stderr.strip()}
            return json.loads(proc.stdout.strip())

        repo_d = tmp / "repo"
        cases = [
            ("idle_allow", {"tool_name": "write_file", "tool_input": {"Path": str(repo_d / "x.py")}, "cwd": str(repo_d)}, "allow"),
            ("turn0_block_swarm_add", {"tool_name": "swarm", "tool_input": {"action": "add", "name": "w1"}, "cwd": str(repo_d), "lastUserInput": "/swarm-teamwork build"}, "deny"),
            ("turn0_block_repo_write", {"tool_name": "write_file", "tool_input": {"Path": str(repo_d / "src.py")}, "cwd": str(repo_d), "artifactDirectoryPath": str(tmp / "art"), "lastUserInput": "/swarm-teamwork build"}, "deny"),
        ]
        all_ok = True
        for label, payload, expected in cases:
            out = _invoke(payload)
            ok = out.get("decision") == expected
            if not ok:
                all_ok = False
            checks.append({"case": label, "expected": expected, "actual": out.get("decision"), "passed": ok})

    if all_ok:
        atomic_write_text(
            cache_file,
            json.dumps({"schema_version": SCHEMA_VERSION, "fingerprint": fp, "ts_epoch": time.time(), "passed": True, "checks": checks}, indent=2) + "\n",
        )
    return {"passed": all_ok, "cached": False, "matcher_tools": sorted(matched_tools), "checks": checks}


def _parse_pct(entry: dict[str, Any]) -> float | None:
    for key in ("quota_remaining_pct", "remaining_pct", "quota_pct", "pct", "remaining", "quota_remaining"):
        val = entry.get(key)
        if val is None or isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            return float(val)
        if isinstance(val, str) and (c := val.strip().rstrip("%").strip()):
            try:
                return float(c)
            except ValueError:
                continue
    for key in ("remaining_fraction", "quota_fraction"):
        val = entry.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val) * 100.0
    return None


def _parse_resets(entry: dict[str, Any]) -> str:
    for key in ("quota_resets", "resets", "reset_in", "resets_at", "reset_at", "until"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _run_quota_check(
    models_payload: Any,
    state_path: Path,
    *,
    catalog_path: Path | None,
    min_pct: float,
    clear_recovered: bool,
) -> dict[str, Any]:
    cat_models = load_local_catalog_models(catalog_path, strict=bool(catalog_path))
    grouped: dict[str, dict[str, Any]] = {}

    def _rec(name: str, entry: dict[str, Any]) -> None:
        v = str(entry.get("vendor") or "").strip().lower()
        if not v or v == "unknown":
            v = infer_model_vendor(name, cat_models) or (name.lower() if name.lower() in _KNOWN_VENDORS else "")
        if not v:
            return
        b = grouped.setdefault(v, {"max_pct": None, "resets": []})
        if (pct := _parse_pct(entry)) is not None:
            if b["max_pct"] is None or pct > b["max_pct"]:
                b["max_pct"] = pct
        if (rs := _parse_resets(entry)):
            b["resets"].append(rs)

    if isinstance(models_payload, list):
        for it in models_payload:
            if isinstance(it, dict):
                _rec(str(it.get("model") or it.get("id") or it.get("name") or ""), it)
    elif isinstance(models_payload, dict):
        qobj = models_payload.get("quotas")
        qmap: dict[str, dict[str, Any]] = {}
        if isinstance(qobj, dict):
            qmap = {str(k): v for k, v in qobj.items() if isinstance(v, dict)}
        elif isinstance(qobj, list):
            for it in qobj:
                if isinstance(it, dict) and (k := str(it.get("model") or it.get("id") or it.get("vendor") or "")):
                    qmap[k] = it
        mobj = models_payload.get("models")
        seen_q: set[str] = set()
        if isinstance(mobj, list):
            for it in mobj:
                if isinstance(it, str):
                    if it in qmap:
                        seen_q.add(it)
                        _rec(it, qmap[it])
                elif isinstance(it, dict):
                    mid = str(it.get("model") or it.get("id") or it.get("name") or "")
                    merged = dict(qmap.get(mid, {}))
                    merged.update(it)
                    if mid in qmap:
                        seen_q.add(mid)
                    _rec(mid, merged)
        elif isinstance(mobj, dict):
            for mid, it in mobj.items():
                merged = dict(qmap.get(str(mid), {}))
                if isinstance(it, dict):
                    merged.update(it)
                if str(mid) in qmap:
                    seen_q.add(str(mid))
                _rec(str(mid), merged)
        for qk, qv in qmap.items():
            if qk not in seen_q:
                _rec(qk, qv)

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    exhausted: list[str] = []
    cleared: list[str] = []
    summary: dict[str, Any] = {}
    paused_until: str | None = None
    sleep_sec: int | None = None

    with file_lock(state_path):
        data = load_schedule(state_path)
        cds = data.setdefault("vendor_cooldowns", {})
        if clear_recovered:
            for vk in list(cds.keys()):
                if not is_cooldown_active(cds[vk], now_iso):
                    cds.pop(vk, None)
                    cleared.append(vk)
        vquotas = data.setdefault("vendor_quotas", {})
        for v in sorted(grouped):
            info = grouped[v]
            mp, rlist = info["max_pct"], info["resets"]
            summary[v] = {"max_remaining_pct": mp, "resets": rlist}
            vquotas[v] = {"max_remaining_pct": mp, "min_pct": min_pct, "resets": rlist, "updated_at": now_iso}
            if mp is None or mp > min_pct:
                continue
            exhausted.append(v)
            best_u, best_e = "", None
            for rs in rlist:
                exp = parse_cooldown_expiry(rs, now_dt=now_dt)
                if exp is not None and (best_e is None or exp < best_e):
                    best_e, best_u = exp, rs
                elif not best_u:
                    best_u = rs
            if not best_u:
                best_u = "1h"
                best_e = parse_cooldown_expiry(best_u, now_dt=now_dt)
            entry = {"until": best_u, "reason": f"quota remaining {mp:g}% <= {min_pct:g}%", "updated_at": now_iso}
            if best_e:
                entry["expires_at"] = best_e
            cds[v] = entry

        disc_v = sorted(grouped.keys())
        active_cds = sorted(v for v, cd in cds.items() if is_cooldown_active(cd, now_iso))
        all_ex = bool(disc_v) and all(v in cds and is_cooldown_active(cds[v], now_iso) for v in disc_v)
        if all_ex:
            exps = [str(cds[v].get("expires_at") or parse_cooldown_expiry(str(cds[v].get("until") or ""), now_dt=now_dt) or "") for v in disc_v]
            exps = [e for e in exps if e]
            if exps:
                paused_until = min(exps)
                data["paused_until"] = paused_until
                sleep_sec = max(0, int((datetime.strptime(paused_until, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) - now_dt).total_seconds()))
        else:
            data.pop("paused_until", None)
        save_schedule(state_path, data)
        sync_runtime_guards(state_path, data)

    return {
        "vendors": summary,
        "exhausted_vendors": exhausted,
        "cleared_vendors": cleared,
        "active_cooldowns": active_cds,
        "all_vendors_exhausted": all_ex,
        "paused_until": paused_until,
        "sleep_seconds": sleep_sec,
    }


def _render_probe_md(report: dict[str, Any]) -> str:
    lines = [
        "# Environment Probe Summary",
        "",
        f"- Checked at: `{report['checked_at']}`",
        f"- Python: `{report['python_version']}` (`{report['python_executable']}`)",
        f"- Platform: `{report['platform']}` ({report['platform_detail']})",
        f"- Locale: `{report['locale']}` | VCS requested: `{report['vcs_mode']}`",
        f"- Security boundary: {report['security_boundary']}",
    ]
    if report.get("git_head"):
        lines.append(f"- Git HEAD: `{report['git_head']}`")
    lines.extend(["", "## Localized Guides", ""])
    for role_key, gpath in sorted((report.get("guides") or {}).items()):
        lines.append(f"- `{role_key}`: `{gpath}`")
    lines.extend(["", "## Available Tools", "", "| Tool | Path |", "| --- | --- |"])
    for tname in _PROBED_TOOLS:
        val = (report.get("available_tools") or {}).get(tname)
        lines.append(f"| `{tname}` | `{val}` |" if val else f"| `{tname}` | missing |")
    lines.append("")
    return "\n".join(lines)


def cmd_probe(args: argparse.Namespace, state_path: Path) -> int:
    """Zero-side-effect environment, hook, schema v5, catalog, and quota probe."""
    raw_out = getattr(args, "out", None)
    out_path = Path(str(raw_out).strip()) if raw_out and str(raw_out).strip() else None
    if out_path is not None and is_protected_output_path(out_path):
        return err_exit(f"Refusing to write probe --out to protected file '{out_path.name}'.")

    req_vcs = str(getattr(args, "vcs", "none") or "none").strip().lower()
    raw_loc = str(getattr(args, "locale", "auto") or "auto").strip()
    eff_locale = _detect_system_locale() if raw_loc.lower() == "auto" else normalize_locale(raw_loc)
    repo_dir = str(getattr(args, "repo_dir", None) or "").strip() or None
    ssh_host = str(getattr(args, "ssh_host", None) or "").strip() or None

    git_head: str | None = None
    if req_vcs == "git":
        target = repo_dir or (str(Path.cwd()) if not ssh_host else None)
        if target:
            proc = run_git_cmd(target, ["rev-parse", "HEAD"], ssh_host=ssh_host)
            if proc.returncode == 0:
                git_head = proc.stdout.decode("utf-8", errors="replace").strip() or None

    guide_names = sorted({s.guide for s in ROLE_SPECS.values()} | {"technical-writing-guide.md"})
    guides = {gn: resolve_guide_path(gn, locale=eff_locale) for gn in guide_names}

    report: dict[str, Any] = {
        "checked_at": utc_now(),
        "schema_version": SCHEMA_VERSION,
        "python_executable": sys.executable,
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "platform": sys.platform,
        "platform_detail": platform.platform(),
        "locale": eff_locale,
        "vcs_mode": req_vcs,
        "repo_dir": repo_dir,
        "ssh_host": ssh_host,
        "git_head": git_head,
        "available_tools": {t: shutil.which(t) for t in _PROBED_TOOLS},
        "guides": guides,
        "security_boundary": (
            "PreToolUse enforces top-level coordinator startup, Checkpoint 1 write lock, worker registration, "
            "and vendor cooldown gates. Worker read/write and blind-review isolation are enforced at gate and "
            "close-wave via host transcript tool_calls auditing and code_roots/frozen_paths verification."
        ),
    }

    if bool(getattr(args, "write_python_path", False)):
        py_file = get_guards_path().parent / "python-path.txt"
        atomic_write_text(py_file, f"{sys.executable}\n")
        report["python_path_file"] = py_file.as_posix()

    if bool(getattr(args, "check_pypi", False)):
        report["pypi"] = _probe_pypi()

    exit_code = 0
    if bool(getattr(args, "check_schema", False)):
        cat_arg = getattr(args, "catalog", None)
        art_arg = getattr(args, "artifact_dir", None)
        sch_res = _check_schema_files(
            state_path if state_path.is_file() else None,
            Path(str(cat_arg)) if cat_arg else None,
            Path(str(art_arg)) if art_arg else None,
        )
        report["schema_check"] = sch_res
        if not sch_res["passed"]:
            exit_code = 1

    if bool(getattr(args, "verify_hooks", False)):
        pdir_arg = getattr(args, "plugin_dir", None)
        pdir = Path(str(pdir_arg)).resolve() if pdir_arg else Path(__file__).resolve().parents[4]
        hook_res = _verify_hooks_isolated(pdir, use_cache=bool(getattr(args, "use_cache", False)))
        report["hooks_check"] = hook_res
        if not hook_res.get("passed"):
            exit_code = 1

    raw_models = getattr(args, "models_json", None)
    if raw_models and str(raw_models).strip():
        raw_text = str(raw_models).strip()
        cand = Path(raw_text)
        if "\n" not in raw_text and len(raw_text) < 1024 and cand.is_file():
            raw_text = cand.read_text(encoding="utf-8")
        try:
            models_payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            return err_exit(f"Invalid JSON in --models-json: {exc}")
        cat_arg = getattr(args, "catalog", None)
        cat_p = Path(str(cat_arg)) if cat_arg else None
        if bool(getattr(args, "sync_models", False)):
            report["model_sync"] = sync_models_catalog(
                models_payload,
                catalog_path=cat_p,
                fetch_openrouter=bool(getattr(args, "fetch_openrouter", False)),
                fetch_litellm=bool(getattr(args, "fetch_litellm", False)),
            )
        if bool(getattr(args, "check_quota", False)):
            if not state_path.is_file():
                return err_exit(f"--check-quota requires an existing schedule file at '{state_path.as_posix()}'.")
            min_pct = float(getattr(args, "min_pct", 5.0))
            if min_pct < 0.0:
                return err_exit("--min-pct must be non-negative.")
            report["quota_check"] = _run_quota_check(
                models_payload,
                state_path,
                catalog_path=cat_p,
                min_pct=min_pct,
                clear_recovered=bool(getattr(args, "clear_recovered", False)),
            )

    if out_path is not None:
        if out_path.suffix.lower() == ".md":
            atomic_write_text(out_path, _render_probe_md(report))
        else:
            atomic_write_text(out_path, json.dumps(report, indent=2) + "\n")
        report["output_file"] = out_path.as_posix()

    print(json.dumps(report, indent=2))
    return exit_code
