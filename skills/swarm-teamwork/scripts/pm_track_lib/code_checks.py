"""Static code structure checks: line limits, import layer order, and stray files."""

from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from typing import Any

from .storage import (
    file_lock,
    load_schedule,
    normalize_path,
    parse_csv_list,
    run_git_cmd,
    save_schedule,
)

DEFAULT_MAX_SOURCE_LINES = 1000
DEFAULT_MAX_TEST_LINES = 2000

_SKIP_DIRS = {
    ".git",
    "node_modules",
    "dist",
    "build",
    "target",
    ".venv",
    "venv",
    "archive",
}

_SOURCE_EXTS = {
    ".py",
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".h",
    ".hpp",
    ".rs",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".java",
    ".kt",
    ".cs",
    ".glsl",
    ".vert",
    ".frag",
    ".comp",
    ".cu",
    ".cuh",
}

_CPP_EXTS = {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".cu", ".cuh"}
_JS_TS_EXTS = {".js", ".jsx", ".ts", ".tsx"}

_FS_STRAY_EXTS = {".pyc", ".pyo", ".orig", ".rej", ".bak", ".tmp"}
_GIT_UNTRACKED_STRAY_EXTS = {
    ".log",
    ".patch",
    ".tmp",
    ".bak",
    ".orig",
    ".rej",
    ".pyc",
    ".pyo",
}

_CPP_INCLUDE_RE = re.compile(r'^\s*#\s*include\s*"([^"]+)"')
_JS_IMPORT_FROM_RE = re.compile(
    r"""(?:^|[\s;])(?:import|export)\b[^'"\n]*?\bfrom\s*['"]([^'"]+)['"]"""
)
_JS_IMPORT_SIDE_RE = re.compile(r"""^\s*import\s+['"]([^'"]+)['"]""")
_JS_REQUIRE_RE = re.compile(r"""\brequire\s*\(\s*['"]([^'"]+)['"]\s*\)""")
_RUST_USE_RE = re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?use\s+([^;]+);")
_RUST_MOD_RE = re.compile(
    r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*;"
)
_PY_IMPORT_FALLBACK_RE = re.compile(r"^\s*import\s+(.+)$")
_PY_FROM_FALLBACK_RE = re.compile(r"^\s*from\s+(\.*[A-Za-z0-9_.]*)\s+import\s+(.+)$")


def _is_test_file(rel_path: str) -> bool:
    """Return True if rel_path matches standard test directory or filename conventions."""
    parts = [p for p in rel_path.split("/") if p]
    if not parts:
        return False
    for parent in parts[:-1]:
        if parent.lower() in ("test", "tests"):
            return True
    fname = parts[-1].lower()
    stem = Path(fname).stem
    if fname.startswith("test_") and fname.endswith(".py"):
        return True
    if stem.endswith("_test"):
        return True
    if ".test." in fname or ".spec." in fname:
        return True
    return False


def _is_binary_file(path: Path) -> bool:
    """Return True if the file contains a NUL byte in its first 4096 bytes."""
    try:
        with path.open("rb") as handle:
            head = handle.read(4096)
        return b"\x00" in head
    except OSError:
        return True


def _resolve_file_layer(
    rel_path: str, layer_index: dict[str, int]
) -> tuple[str, int] | None:
    """Map a relative source file path to its (layer_name, index) via stem or directory."""
    if not layer_index:
        return None
    p = Path(rel_path)
    stem = p.stem
    if stem in layer_index:
        return stem, layer_index[stem]
    for seg in reversed(p.parts[:-1]):
        if seg in layer_index:
            return seg, layer_index[seg]
    return None


def _tokens_matching_layers(
    tokens: list[str], layer_index: dict[str, int]
) -> list[tuple[str, int]]:
    """Return (layer_name, index) pairs for tokens present in layer_index."""
    matched: list[tuple[str, int]] = []
    seen: set[str] = set()
    for raw_tok in tokens:
        tok = raw_tok.strip()
        if not tok:
            continue
        if tok in layer_index and tok not in seen:
            seen.add(tok)
            matched.append((tok, layer_index[tok]))
    return matched


def _path_spec_tokens(spec: str) -> list[str]:
    """Extract directory segments and filename stem from an include or import path."""
    cleaned = spec.strip().replace("\\", "/")
    tokens: list[str] = []
    for part in cleaned.split("/"):
        seg = part.strip()
        if not seg or seg in (".", ".."):
            continue
        tokens.append(seg)
        stem = Path(seg).stem
        if stem and stem != seg:
            tokens.append(stem)
    return tokens


def _extract_python_imports(
    text: str, layer_index: dict[str, int]
) -> list[tuple[int, str, int]]:
    """Extract (lineno, target_layer, target_idx) tuples from Python source text."""
    found: list[tuple[int, str, int]] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.split("#", 1)[0]
            m_imp = _PY_IMPORT_FALLBACK_RE.match(stripped)
            if m_imp:
                for item in m_imp.group(1).split(","):
                    mod_name = item.strip().split()[0] if item.strip() else ""
                    for lname, lidx in _tokens_matching_layers(
                        mod_name.split("."), layer_index
                    ):
                        found.append((lineno, lname, lidx))
                continue
            m_from = _PY_FROM_FALLBACK_RE.match(stripped)
            if m_from:
                mod_part = m_from.group(1).lstrip(".")
                mod_matches = _tokens_matching_layers(mod_part.split("."), layer_index)
                if mod_matches:
                    for lname, lidx in mod_matches:
                        found.append((lineno, lname, lidx))
                else:
                    names = [
                        n.strip().split()[0]
                        for n in m_from.group(2).strip("() ").split(",")
                        if n.strip()
                    ]
                    for lname, lidx in _tokens_matching_layers(names, layer_index):
                        found.append((lineno, lname, lidx))
        return found

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for lname, lidx in _tokens_matching_layers(
                    alias.name.split("."), layer_index
                ):
                    found.append((node.lineno, lname, lidx))
        elif isinstance(node, ast.ImportFrom):
            mod_tokens = node.module.split(".") if node.module else []
            mod_matches = _tokens_matching_layers(mod_tokens, layer_index)
            if mod_matches:
                for lname, lidx in mod_matches:
                    found.append((node.lineno, lname, lidx))
            else:
                alias_names = [a.name for a in node.names if a.name != "*"]
                for lname, lidx in _tokens_matching_layers(alias_names, layer_index):
                    found.append((node.lineno, lname, lidx))
    found.sort(key=lambda item: (item[0], item[2], item[1]))
    return found


def _strip_c_comments(line: str, in_block: bool) -> tuple[str, bool]:
    """Strip C/JS/Rust style // and /* ... */ comments from one line."""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        if in_block:
            end = line.find("*/", i)
            if end == -1:
                return "".join(out), True
            in_block = False
            i = end + 2
        else:
            if line[i : i + 2] == "//":
                break
            if line[i : i + 2] == "/*":
                in_block = True
                i += 2
                continue
            out.append(line[i])
            i += 1
    return "".join(out), in_block


def _extract_non_python_imports(
    ext: str, text: str, layer_index: dict[str, int]
) -> list[tuple[int, str, int]]:
    """Extract (lineno, target_layer, target_idx) from C/C++, JS/TS, or Rust source."""
    found: list[tuple[int, str, int]] = []
    in_block = False
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line, in_block = _strip_c_comments(raw_line, in_block)
        if not line.strip():
            continue
        specs: list[str] = []
        if ext in _CPP_EXTS:
            m = _CPP_INCLUDE_RE.match(line)
            if m:
                specs.append(m.group(1))
        elif ext in _JS_TS_EXTS:
            specs.extend(_JS_IMPORT_FROM_RE.findall(line))
            specs.extend(_JS_IMPORT_SIDE_RE.findall(line))
            specs.extend(_JS_REQUIRE_RE.findall(line))
        elif ext == ".rs":
            m_use = _RUST_USE_RE.match(line)
            if m_use:
                raw_tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", m_use.group(1))
                for lname, lidx in _tokens_matching_layers(raw_tokens, layer_index):
                    found.append((lineno, lname, lidx))
            m_mod = _RUST_MOD_RE.match(line)
            if m_mod:
                for lname, lidx in _tokens_matching_layers([m_mod.group(1)], layer_index):
                    found.append((lineno, lname, lidx))
            continue

        for spec in specs:
            for lname, lidx in _tokens_matching_layers(
                _path_spec_tokens(spec), layer_index
            ):
                found.append((lineno, lname, lidx))
    return found


def _is_ignored_path(candidate: Path, resolved_ignores: list[Path]) -> bool:
    """Return True if candidate equals or lies inside any ignored path."""
    if not resolved_ignores:
        return False
    try:
        res = candidate.resolve()
    except OSError:
        return False
    for ign in resolved_ignores:
        if res == ign or res.is_relative_to(ign):
            return True
    return False


def _is_git_untracked_stray(rel_path: str) -> bool:
    """Return True if an untracked git path looks like a stray temporary or cache file."""
    parts = [p for p in rel_path.split("/") if p]
    if not parts:
        return False
    if any(part == "__pycache__" for part in parts):
        return True
    fname = parts[-1].lower()
    ext = Path(fname).suffix.lower()
    if ext in _GIT_UNTRACKED_STRAY_EXTS:
        return True
    if len(parts) == 1 and (fname.startswith("tmp_") or fname.startswith("debug_")):
        return True
    return False


def _run_remote_code_structure_check(
    repo_dir: str,
    *,
    max_source_lines: int,
    max_test_lines: int,
    layers: list[str],
    baseline_map: dict[str, int],
    ssh_host: str,
) -> tuple[bool, str, list[str], dict[str, int]]:
    """Run code structure checks over non-interactive SSH."""
    if shutil.which("ssh") is None:
        msg = "ssh executable not found on PATH."
        return False, f"[pm_track check-code] FAILED: {msg}", [msg], {}

    remote_script = (
        "import ast,json,os,pathlib,re,subprocess,sys\n"
        "cfg=json.loads(sys.stdin.read())\n"
        "root=pathlib.Path(cfg['repo_dir'])\n"
        "if not root.exists() or not root.is_dir():\n"
        " print(json.dumps({'error':f'Repository directory not found: {root}'}));sys.exit(0)\n"
        "skip={'.git','node_modules','dist','build','target','.venv','venv','archive'}\n"
        "exts={'.py','.c','.cc','.cpp','.cxx','.h','.hpp','.rs','.js','.jsx','.ts','.tsx','.go','.java','.kt','.cs','.glsl','.vert','.frag','.comp','.cu','.cuh'}\n"
        "fstray={'.pyc','.pyo','.orig','.rej','.bak','.tmp'}\n"
        "gstray={'.log','.patch','.tmp','.bak','.orig','.rej','.pyc','.pyo'}\n"
        "layers=cfg['layers'];lidx={n:i for i,n in enumerate(layers)}\n"
        "msrc=int(cfg['max_source_lines']);mtst=int(cfg['max_test_lines'])\n"
        "base=cfg['baseline'];viols=[];mlines={};seen_stray=set()\n"
        "def is_tst(rp):\n"
        " ps=rp.split('/');fn=ps[-1].lower();st=pathlib.Path(fn).stem\n"
        " return any(p.lower() in ('test','tests') for p in ps[:-1]) or (fn.startswith('test_') and fn.endswith('.py')) or st.endswith('_test') or '.test.' in fn or '.spec.' in fn\n"
        "for cur,dirs,files in os.walk(root):\n"
        " cp=pathlib.Path(cur);nd=[]\n"
        " for d in sorted(dirs):\n"
        "  dp=cp/d\n"
        "  if dp.is_symlink(): continue\n"
        "  rel=dp.relative_to(root).as_posix()\n"
        "  if d=='__pycache__':\n"
        "   seen_stray.add(rel);viols.append(f'[stray-file] {rel}: __pycache__ directory found. Remove it and run Python with -B.');continue\n"
        "  if d not in skip: nd.append(d)\n"
        " dirs[:]=nd\n"
        " for f in sorted(files):\n"
        "  fp=cp/f\n"
        "  if fp.is_symlink(): continue\n"
        "  rel=fp.relative_to(root).as_posix();ext=fp.suffix.lower()\n"
        "  if ext in fstray:\n"
        "   seen_stray.add(rel);viols.append(f'[stray-file] {rel}: stray temporary or cache file found. Remove it.');continue\n"
        "  if ext not in exts: continue\n"
        "  try:\n"
        "   raw=fp.read_bytes()\n"
        "  except OSError: continue\n"
        "  if b'\\x00' in raw[:4096]: continue\n"
        "  txt=raw.decode('utf-8',errors='replace');cnt=len(txt.splitlines());mlines[rel]=cnt\n"
        "  tst=is_tst(rel);lim=mtst if tst else msrc\n"
        "  if lim>0:\n"
        "   eff=max(lim,int(base.get(rel,0)))\n"
        "   if cnt>eff: viols.append(f'[line-limit] {rel}: {cnt} lines exceeds {(\"test\" if tst else \"source\")} limit {eff}. Split cohesive units into smaller modules.')\n"
        "  if lidx and not tst and ext=='.py':\n"
        "   sp=pathlib.Path(rel);sl=sp.stem if sp.stem in lidx else next((s for s in reversed(sp.parts[:-1]) if s in lidx),None)\n"
        "   if sl is not None:\n"
        "    si=lidx[sl];sv=set()\n"
        "    try: tr=ast.parse(txt)\n"
        "    except SyntaxError: tr=None\n"
        "    if tr is not None:\n"
        "     for nd in ast.walk(tr):\n"
        "      cands=[]\n"
        "      if isinstance(nd,ast.Import): cands=[t for a in nd.names for t in a.name.split('.')]\n"
        "      elif isinstance(nd,ast.ImportFrom):\n"
        "       mt=[t for t in (nd.module.split('.') if nd.module else []) if t in lidx]\n"
        "       cands=mt if mt else [a.name for a in nd.names if a.name!='*']\n"
        "      for t in cands:\n"
        "       if t in lidx and lidx[t]>si and (nd.lineno,t) not in sv:\n"
        "        sv.add((nd.lineno,t));viols.append(f\"[layer] {rel}:{nd.lineno}: layer '{sl}' (index {si}) imports higher layer '{t}' (index {lidx[t]}). Move shared helpers to a lower layer or invert the dependency.\")\n"
        "gp=subprocess.run(['git','-C',str(root),'rev-parse','--is-inside-work-tree'],stdout=subprocess.PIPE,stderr=subprocess.PIPE)\n"
        "if gp.returncode==0:\n"
        " sp=subprocess.run(['git','-C',str(root),'status','--porcelain=v1','-z','--untracked-files=all'],stdout=subprocess.PIPE,stderr=subprocess.PIPE)\n"
        " if sp.returncode==0:\n"
        "  for tok in sp.stdout.split(b'\\x00'):\n"
        "   if len(tok)>=4 and tok[:2]==b'??':\n"
        "    rp=tok[3:].decode('utf-8',errors='replace').replace('\\\\','/')\n"
        "    ps=[x for x in rp.split('/') if x];fn=ps[-1].lower() if ps else ''\n"
        "    if rp not in seen_stray and (any(x=='__pycache__' for x in ps) or pathlib.Path(fn).suffix.lower() in gstray or (len(ps)==1 and (fn.startswith('tmp_') or fn.startswith('debug_')))):\n"
        "     viols.append(f'[stray-file] {rp}: untracked stray temporary or cache file in git working tree. Remove or move it outside the repository.')\n"
        "print(json.dumps({'passed':len(viols)==0,'violations':viols,'measured_lines':mlines}))\n"
    )
    payload = json.dumps(
        {
            "repo_dir": repo_dir.replace("\\", "/"),
            "max_source_lines": max_source_lines,
            "max_test_lines": max_test_lines,
            "layers": layers,
            "baseline": baseline_map,
        }
    ).encode("utf-8")
    remote_cmd = f"python3 -B -c {shlex.quote(remote_script)}"
    proc = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", ssh_host, remote_cmd],
        input=payload,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip() or f"ssh exit {proc.returncode}"
        return (
            False,
            f"[pm_track check-code] FAILED: remote code structure check on '{ssh_host}' failed: {err}",
            [err],
            {},
        )
    try:
        parsed = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        err = f"Invalid JSON from remote code structure check on '{ssh_host}': {exc}"
        return False, f"[pm_track check-code] FAILED: {err}", [err], {}
    if isinstance(parsed, dict) and parsed.get("error"):
        err = str(parsed["error"])
        return False, f"[pm_track check-code] FAILED: {err}", [err], {}

    violations = [str(v) for v in parsed.get("violations", [])]
    measured = {
        str(k): int(v) for k, v in (parsed.get("measured_lines") or {}).items()
    }
    passed = len(violations) == 0
    if passed:
        report = f"[pm_track check-code] PASSED: {len(measured)} file(s) checked with 0 violations."
    else:
        report = (
            f"[pm_track check-code] FAILED: {len(violations)} violation(s) found.\n"
            + "\n".join(f"  - {v}" for v in violations)
        )
    return passed, report, violations, measured


def run_code_structure_check(
    repo_dir: str | Path,
    *,
    max_source_lines: int = DEFAULT_MAX_SOURCE_LINES,
    max_test_lines: int = DEFAULT_MAX_TEST_LINES,
    layer_order: list[str] | tuple[str, ...] | None = None,
    baseline: dict[str, Any] | None = None,
    ssh_host: str | None = None,
    ignore_paths: list[Path] | None = None,
) -> tuple[bool, str, list[str], dict[str, int]]:
    """Run static line-limit, layer-order, and stray temporary or cache file checks on repo_dir."""
    layers = [str(item).strip() for item in (layer_order or []) if str(item).strip()]
    layer_index = {name: idx for idx, name in enumerate(layers)}

    baseline_map: dict[str, int] = {}
    if isinstance(baseline, dict):
        for raw_k, raw_v in baseline.items():
            norm_k = normalize_path(str(raw_k))
            if not norm_k:
                continue
            try:
                baseline_map[norm_k] = int(raw_v)
            except (TypeError, ValueError):
                continue

    host = str(ssh_host).strip() if ssh_host else ""
    if host:
        return _run_remote_code_structure_check(
            str(repo_dir),
            max_source_lines=int(max_source_lines),
            max_test_lines=int(max_test_lines),
            layers=layers,
            baseline_map=baseline_map,
            ssh_host=host,
        )

    root = Path(str(repo_dir))
    if not root.exists() or not root.is_dir():
        msg = f"Repository directory does not exist or is not a directory: {root}"
        return False, f"[pm_track check-code] FAILED: {msg}", [msg], {}
    root_resolved = root.resolve()

    resolved_ignores: list[Path] = []
    for raw_ign in ignore_paths or []:
        try:
            resolved_ignores.append(Path(raw_ign).resolve())
        except OSError:
            continue

    violations: list[str] = []
    measured_lines: dict[str, int] = {}
    flagged_stray_paths: set[str] = set()

    for current_dir, dirnames, filenames in os.walk(root_resolved):
        cur_path = Path(current_dir)
        kept_dirs: list[str] = []
        for dname in sorted(dirnames):
            dpath = cur_path / dname
            if dpath.is_symlink():
                continue
            if _is_ignored_path(dpath, resolved_ignores):
                continue
            rel_dir = normalize_path(dpath.relative_to(root_resolved).as_posix())
            if dname == "__pycache__":
                flagged_stray_paths.add(rel_dir)
                violations.append(
                    f"[stray-file] {rel_dir}: __pycache__ directory found. "
                    "Remove it and run Python with -B."
                )
                continue
            if dname in _SKIP_DIRS:
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            fpath = cur_path / fname
            if fpath.is_symlink():
                continue
            if _is_ignored_path(fpath, resolved_ignores):
                continue
            rel_file = normalize_path(fpath.relative_to(root_resolved).as_posix())
            ext = fpath.suffix.lower()
            if ext in _FS_STRAY_EXTS:
                flagged_stray_paths.add(rel_file)
                violations.append(
                    f"[stray-file] {rel_file}: stray temporary or cache file found. Remove it."
                )
                continue
            if ext not in _SOURCE_EXTS:
                continue
            if _is_binary_file(fpath):
                continue
            try:
                text = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            line_count = len(text.splitlines())
            measured_lines[rel_file] = line_count

            is_test = _is_test_file(rel_file)
            base_limit = int(max_test_lines) if is_test else int(max_source_lines)
            if base_limit > 0:
                eff_limit = max(base_limit, baseline_map.get(rel_file, 0))
                if line_count > eff_limit:
                    kind_label = "test" if is_test else "source"
                    violations.append(
                        f"[line-limit] {rel_file}: {line_count} lines exceeds {kind_label} "
                        f"limit {eff_limit}. Split cohesive units into smaller modules."
                    )

            if layer_index and not is_test:
                resolved_layer = _resolve_file_layer(rel_file, layer_index)
                if resolved_layer is not None:
                    src_layer, src_idx = resolved_layer
                    if ext == ".py":
                        imports = _extract_python_imports(text, layer_index)
                    elif ext in _CPP_EXTS or ext in _JS_TS_EXTS or ext == ".rs":
                        imports = _extract_non_python_imports(ext, text, layer_index)
                    else:
                        imports = []
                    seen_layer_viols: set[tuple[int, str]] = set()
                    for lineno, tgt_layer, tgt_idx in imports:
                        if tgt_idx > src_idx and (lineno, tgt_layer) not in seen_layer_viols:
                            seen_layer_viols.add((lineno, tgt_layer))
                            violations.append(
                                f"[layer] {rel_file}:{lineno}: layer '{src_layer}' (index {src_idx}) "
                                f"imports higher layer '{tgt_layer}' (index {tgt_idx}). "
                                "Move shared helpers to a lower layer or invert the dependency."
                            )

    git_root: Path | None = None
    if shutil.which("git") is not None:
        rev = run_git_cmd(root_resolved, ["rev-parse", "--show-toplevel"])
        if rev.returncode == 0:
            raw_top = rev.stdout.decode("utf-8", errors="replace").strip()
            if raw_top:
                try:
                    git_root = Path(raw_top).resolve()
                except OSError:
                    git_root = root_resolved
    if git_root is not None:
        st_proc = run_git_cmd(
            root_resolved,
            ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--", "."],
        )
        if st_proc.returncode == 0:
            for tok in (st_proc.stdout or b"").split(b"\x00"):
                if len(tok) < 4 or tok[:2] != b"??":
                    continue
                untracked_git_rel = normalize_path(
                    tok[3:].decode("utf-8", errors="replace")
                )
                if not untracked_git_rel:
                    continue
                abs_untracked = git_root / untracked_git_rel
                if _is_ignored_path(abs_untracked, resolved_ignores):
                    continue
                try:
                    untracked_rel = normalize_path(
                        abs_untracked.resolve().relative_to(root_resolved).as_posix()
                    )
                except (ValueError, OSError):
                    untracked_rel = untracked_git_rel
                if not untracked_rel or untracked_rel in flagged_stray_paths:
                    continue
                if any(
                    untracked_rel == fl or untracked_rel.startswith(f"{fl}/")
                    for fl in flagged_stray_paths
                ):
                    continue
                if _is_git_untracked_stray(untracked_rel):
                    flagged_stray_paths.add(untracked_rel)
                    violations.append(
                        f"[stray-file] {untracked_rel}: untracked stray temporary or cache file "
                        "in git working tree. Remove or move it outside the repository."
                    )

    passed = len(violations) == 0
    if passed:
        report = (
            f"[pm_track check-code] PASSED: {len(measured_lines)} file(s) "
            "checked with 0 violations."
        )
    else:
        report = (
            f"[pm_track check-code] FAILED: {len(violations)} violation(s) found.\n"
            + "\n".join(f"  - {v}" for v in violations)
        )
    return passed, report, violations, measured_lines


def resolve_code_check_config(
    args: argparse.Namespace, data: dict[str, Any] | None
) -> tuple[int, int, list[str], dict[str, int]]:
    """Resolve effective code check limits, layer order, and baseline from CLI args and state."""
    rules = (
        data.get("code_rules")
        if isinstance(data, dict) and isinstance(data.get("code_rules"), dict)
        else {}
    )
    raw_max_src = getattr(args, "max_source_lines", None)
    if raw_max_src is None:
        raw_max_src = rules.get("max_source_lines", DEFAULT_MAX_SOURCE_LINES)
    max_source_lines = int(raw_max_src)

    raw_max_tst = getattr(args, "max_test_lines", None)
    if raw_max_tst is None:
        raw_max_tst = rules.get("max_test_lines", DEFAULT_MAX_TEST_LINES)
    max_test_lines = int(raw_max_tst)

    raw_layer_arg = getattr(args, "layer_order", None)
    if raw_layer_arg is not None:
        layer_order = parse_csv_list(str(raw_layer_arg), normalize_paths=False)
    else:
        saved_layers = rules.get("layer_order")
        layer_order = (
            [str(x).strip() for x in saved_layers if str(x).strip()]
            if isinstance(saved_layers, list)
            else []
        )

    raw_base = (
        data.get("code_baseline")
        if isinstance(data, dict) and isinstance(data.get("code_baseline"), dict)
        else {}
    )
    baseline: dict[str, int] = {}
    for k, v in raw_base.items():
        norm_k = normalize_path(str(k))
        if not norm_k:
            continue
        try:
            baseline[norm_k] = int(v)
        except (TypeError, ValueError):
            continue
    return max_source_lines, max_test_lines, layer_order, baseline


def cmd_check_code(args: argparse.Namespace, state_path: Path) -> int:
    """CLI handler for check-code with optional baseline and rule persistence."""
    save_baseline = bool(getattr(args, "save_baseline", False))
    save_rules = bool(getattr(args, "save_rules", False))

    data: dict[str, Any] | None = None
    if state_path.exists():
        with file_lock(state_path):
            data = load_schedule(state_path)
    elif save_baseline or save_rules:
        print(
            f"Error: State file not found: {state_path}. "
            "Cannot use --save-baseline or --save-rules without schedule.json.",
            file=sys.stderr,
        )
        return 1

    max_source_lines, max_test_lines, layer_order, baseline = resolve_code_check_config(
        args, data
    )
    if max_source_lines < 0 or max_test_lines < 0:
        print(
            "Error: --max-source-lines and --max-test-lines must be non-negative.",
            file=sys.stderr,
        )
        return 1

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

    passed, _, violations, measured_lines = run_code_structure_check(
        eff_repo,
        max_source_lines=max_source_lines,
        max_test_lines=max_test_lines,
        layer_order=layer_order,
        baseline=baseline,
        ssh_host=eff_ssh,
    )

    baseline_saved = False
    rules_saved = False
    if (save_baseline or save_rules) and state_path.exists():
        new_baseline: dict[str, int] | None = None
        if save_baseline:
            new_baseline = {}
            for rel_path, count in sorted(measured_lines.items()):
                limit = max_test_lines if _is_test_file(rel_path) else max_source_lines
                if limit > 0 and count > limit:
                    new_baseline[rel_path] = int(count)
        with file_lock(state_path):
            state = load_schedule(state_path)
            if save_rules:
                state["code_rules"] = {
                    "max_source_lines": max_source_lines,
                    "max_test_lines": max_test_lines,
                    "layer_order": list(layer_order),
                }
                rules_saved = True
            if save_baseline and new_baseline is not None:
                state["code_baseline"] = new_baseline
                baseline_saved = True
            save_schedule(state_path, state)
        if save_baseline and new_baseline is not None:
            passed, _, violations, measured_lines = run_code_structure_check(
                eff_repo,
                max_source_lines=max_source_lines,
                max_test_lines=max_test_lines,
                layer_order=layer_order,
                baseline=new_baseline,
                ssh_host=eff_ssh,
            )

    for viol in violations:
        print(f"Violation: {viol}", file=sys.stderr)

    summary = {
        "passed": passed,
        "repo_dir": eff_repo.replace("\\", "/") if eff_ssh else Path(eff_repo).as_posix(),
        "max_source_lines": max_source_lines,
        "max_test_lines": max_test_lines,
        "layer_order": layer_order,
        "files_checked": len(measured_lines),
        "violations": violations,
        "baseline_saved": baseline_saved,
        "rules_saved": rules_saved,
    }
    print(json.dumps(summary, indent=2))
    return 0 if passed else 1
