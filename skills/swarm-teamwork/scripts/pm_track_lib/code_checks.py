"""Static code structure checks, whole-repo diagnostics, and code structure metrics."""

from __future__ import annotations

import argparse
import ast
import copy
import hashlib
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
    atomic_write_text,
    file_lock,
    load_schedule,
    normalize_path,
    parse_csv_list,
    run_git_cmd,
    save_schedule,
    utc_now,
)

DEFAULT_MAX_SOURCE_LINES = 0
DEFAULT_MAX_TEST_LINES = 0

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
_WINDOW_DUP_EXTS = _CPP_EXTS | _JS_TS_EXTS | {".rs", ".go"}

_FS_STRAY_EXTS = {".pyc", ".pyo", ".orig", ".rej", ".swp", ".bak", ".tmp"}
_GIT_UNTRACKED_STRAY_EXTS = {
    ".log",
    ".patch",
    ".tmp",
    ".bak",
    ".orig",
    ".rej",
    ".swp",
    ".pyc",
    ".pyo",
}

_CONFLICT_MARKERS = ("<" * 7 + " ", ">" * 7 + " ")
_PY_DUP_MIN_STMTS = 8
_TEXT_DUP_WINDOW_LINES = 12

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
    text: str, layer_index: dict[str, int], tree: ast.AST | None = None
) -> list[tuple[int, str, int]]:
    """Extract (lineno, target_layer, target_idx) tuples from Python source text."""
    found: list[tuple[int, str, int]] = []
    parsed = tree
    if parsed is None:
        try:
            parsed = ast.parse(text)
        except SyntaxError:
            parsed = None
    if parsed is None:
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

    for node in ast.walk(parsed):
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
    """Strip C/JS/Rust/Go style // and /* ... */ comments from one line."""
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


def _find_conflict_marker_lines(text: str) -> list[int]:
    """Return 1-based line numbers containing Git merge conflict markers."""
    hits: list[int] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.startswith(_CONFLICT_MARKERS[0]) or line.startswith(_CONFLICT_MARKERS[1]):
            hits.append(lineno)
    return hits


def _strip_leading_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    """Drop a leading string docstring expression from a function body list."""
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[1:]
    return body


def _count_ast_statements(body: list[ast.stmt]) -> int:
    """Count total AST statement nodes inside a statement list."""
    total = 0
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.stmt):
                total += 1
    return total


def _collect_local_names(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Collect parameter and locally bound variable names inside a Python function."""
    locals_set: set[str] = set()
    args = func_node.args
    for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
        locals_set.add(arg.arg)
    if args.vararg is not None:
        locals_set.add(args.vararg.arg)
    if args.kwarg is not None:
        locals_set.add(args.kwarg.arg)

    for node in ast.walk(func_node):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            locals_set.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and isinstance(node.name, str):
            locals_set.add(node.name)
    return locals_set


class _LocalNameNormalizer(ast.NodeTransformer):
    """Normalize local variable names to a fixed placeholder for AST duplicate detection."""

    def __init__(self, local_names: set[str]) -> None:
        self._locals = local_names

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if node.id in self._locals:
            return ast.copy_location(ast.Name(id="_v", ctx=node.ctx), node)
        return node

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.AST:
        self.generic_visit(node)
        if isinstance(node.name, str) and node.name in self._locals:
            node.name = "_v"
        return node


def _hash_python_function(func_node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """Return a 16-hex normalized AST hash for functions with at least 8 statements."""
    stripped = _strip_leading_docstring(list(func_node.body))
    if _count_ast_statements(stripped) < _PY_DUP_MIN_STMTS:
        return None
    local_names = _collect_local_names(func_node)
    body_copy = copy.deepcopy(stripped)
    norm_mod = ast.Module(body=body_copy, type_ignores=[])
    norm_mod = _LocalNameNormalizer(local_names).visit(norm_mod)
    dumped = ast.dump(norm_mod, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:16]


def _detect_python_duplicates(
    py_source_trees: dict[str, ast.Module],
) -> list[dict[str, Any]]:
    """Cluster normalized Python functions appearing across two or more distinct source files."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for rel_file in sorted(py_source_trees):
        tree = py_source_trees[rel_file]
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                digest = _hash_python_function(node)
                if digest is not None:
                    buckets.setdefault(digest, []).append(
                        {
                            "path": rel_file,
                            "start_line": int(node.lineno),
                            "end_line": int(getattr(node, "end_lineno", node.lineno) or node.lineno),
                            "symbol": node.name,
                        }
                    )
            elif isinstance(node, ast.ClassDef):
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        digest = _hash_python_function(member)
                        if digest is not None:
                            buckets.setdefault(digest, []).append(
                                {
                                    "path": rel_file,
                                    "start_line": int(member.lineno),
                                    "end_line": int(
                                        getattr(member, "end_lineno", member.lineno) or member.lineno
                                    ),
                                    "symbol": f"{node.name}.{member.name}",
                                }
                            )

    clusters: list[dict[str, Any]] = []
    for digest in sorted(buckets):
        entries = buckets[digest]
        distinct_files = {item["path"] for item in entries}
        if len(distinct_files) >= 2:
            clusters.append({"hash": digest, "kind": "python-ast", "files": entries})
    return clusters


def _detect_text_window_duplicates(
    non_py_sources: dict[str, str],
) -> list[dict[str, Any]]:
    """Detect exact 12-line normalized sliding-window matches across non-test non-Python files."""
    window_buckets: dict[str, list[dict[str, Any]]] = {}
    for rel_file in sorted(non_py_sources):
        text = non_py_sources[rel_file]
        cleaned: list[tuple[int, str]] = []
        in_block = False
        for lineno, raw_line in enumerate(text.splitlines(), start=1):
            code_part, in_block = _strip_c_comments(raw_line, in_block)
            norm = " ".join(code_part.split())
            if norm:
                cleaned.append((lineno, norm))
        if len(cleaned) < _TEXT_DUP_WINDOW_LINES:
            continue
        for idx in range(len(cleaned) - _TEXT_DUP_WINDOW_LINES + 1):
            chunk = cleaned[idx : idx + _TEXT_DUP_WINDOW_LINES]
            joined = "\n".join(line_text for _, line_text in chunk)
            digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]
            window_buckets.setdefault(digest, []).append(
                {
                    "path": rel_file,
                    "start_line": chunk[0][0],
                    "end_line": chunk[-1][0],
                    "symbol": f"lines {chunk[0][0]}-{chunk[-1][0]}",
                }
            )

    clusters: list[dict[str, Any]] = []
    seen_file_spans: set[tuple[tuple[str, int], ...]] = set()
    for digest in sorted(window_buckets):
        entries = window_buckets[digest]
        by_file: dict[str, dict[str, Any]] = {}
        for item in entries:
            by_file.setdefault(item["path"], item)
        if len(by_file) < 2:
            continue
        ordered = [by_file[p] for p in sorted(by_file)]
        span_key = tuple((item["path"], item["start_line"] // _TEXT_DUP_WINDOW_LINES) for item in ordered)
        if span_key in seen_file_spans:
            continue
        seen_file_spans.add(span_key)
        clusters.append({"hash": digest, "kind": "text-window", "files": ordered})
    return clusters


def _collect_all_exports(tree: ast.Module) -> set[str]:
    """Return string names listed in __all__ assignments in a Python module."""
    exported: set[str] = set()
    for node in tree.body:
        val: ast.AST | None = None
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets):
                val = node.value
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "__all__":
                val = node.value
        if isinstance(val, (ast.List, ast.Tuple, ast.Set)):
            for elt in val.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    exported.add(elt.value)
    return exported


def _detect_unreferenced_python_symbols(
    all_py_trees: dict[str, ast.Module],
    non_test_py_paths: set[str],
) -> list[dict[str, Any]]:
    """Find top-level Python functions and private helpers with no external reference."""
    defs: list[tuple[str, int, str, int]] = []
    for rel_file in sorted(non_test_py_paths):
        tree = all_py_trees.get(rel_file)
        if tree is None:
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = node.name
                if (
                    name == "main"
                    or name.startswith("cmd_")
                    or name.startswith("test_")
                    or (name.startswith("__") and name.endswith("__"))
                ):
                    continue
                defs.append((rel_file, int(node.lineno), name, id(node)))
            elif isinstance(node, ast.ClassDef):
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        name = member.name
                        if (
                            name.startswith("_")
                            and not (name.startswith("__") and name.endswith("__"))
                            and not name.startswith("test_")
                        ):
                            defs.append((rel_file, int(member.lineno), name, id(member)))

    global_refs: set[str] = set()
    ref_counts_per_name: dict[str, int] = {}
    self_body_refs: dict[tuple[str, int], int] = {}

    for rel_file, tree in all_py_trees.items():
        global_refs.update(_collect_all_exports(tree))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                ref_counts_per_name[node.id] = ref_counts_per_name.get(node.id, 0) + 1
            elif isinstance(node, ast.Attribute):
                ref_counts_per_name[node.attr] = ref_counts_per_name.get(node.attr, 0) + 1
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name != "*":
                        global_refs.add(alias.name)
                        if alias.asname:
                            global_refs.add(alias.asname)

        if rel_file in non_test_py_paths:
            for node in tree.body:
                targets: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    targets.append(node)
                elif isinstance(node, ast.ClassDef):
                    for member in node.body:
                        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            targets.append(member)
                for fn in targets:
                    own_cnt = 0
                    for sub in ast.walk(fn):
                        if isinstance(sub, ast.Name) and sub.id == fn.name:
                            own_cnt += 1
                        elif isinstance(sub, ast.Attribute) and sub.attr == fn.name:
                            own_cnt += 1
                    self_body_refs[(fn.name, id(fn))] = own_cnt

    unreferenced: list[dict[str, Any]] = []
    for rel_file, lineno, name, node_id in defs:
        if name in global_refs:
            continue
        total_refs = ref_counts_per_name.get(name, 0)
        own_refs = self_body_refs.get((name, node_id), 0)
        if total_refs - own_refs <= 0:
            unreferenced.append({"path": rel_file, "line": lineno, "symbol": name})
    return unreferenced


def _compute_diagnose_report(
    root_resolved: Path,
    source_texts: dict[str, str],
    py_source_trees: dict[str, ast.Module],
    test_files: list[str],
    git_root: Path | None,
) -> dict[str, Any]:
    """Compute top import coupling, recent Git commit churn, and untested source directories."""
    stem_to_files: dict[str, list[str]] = {}
    for rel_file in sorted(source_texts):
        stem = Path(rel_file).stem
        if stem and stem != "__init__":
            stem_to_files.setdefault(stem, []).append(rel_file)

    stem_index = {stem: idx for idx, stem in enumerate(sorted(stem_to_files))}
    outbound: dict[str, set[str]] = {rel_file: set() for rel_file in source_texts}
    inbound: dict[str, set[str]] = {rel_file: set() for rel_file in source_texts}

    for rel_file, text in source_texts.items():
        ext = Path(rel_file).suffix.lower()
        if ext == ".py":
            imports = _extract_python_imports(text, stem_index, tree=py_source_trees.get(rel_file))
        elif ext in _CPP_EXTS or ext in _JS_TS_EXTS or ext == ".rs":
            imports = _extract_non_python_imports(ext, text, stem_index)
        else:
            imports = []
        for _, tgt_stem, _ in imports:
            for tgt_file in stem_to_files.get(tgt_stem, []):
                if tgt_file != rel_file:
                    outbound[rel_file].add(tgt_file)
                    inbound[tgt_file].add(rel_file)

    coupling_rows = [
        {
            "path": rel_file,
            "inbound_imports": len(inbound[rel_file]),
            "outbound_imports": len(outbound[rel_file]),
            "total_imports": len(inbound[rel_file]) + len(outbound[rel_file]),
        }
        for rel_file in source_texts
        if (len(inbound[rel_file]) + len(outbound[rel_file])) > 0
    ]
    coupling_rows.sort(
        key=lambda row: (
            -row["total_imports"],
            -row["inbound_imports"],
            -row["outbound_imports"],
            row["path"],
        )
    )
    top_import_coupling = coupling_rows[:5]

    top_git_churn: list[dict[str, Any]] = []
    if git_root is not None:
        log_proc = run_git_cmd(
            root_resolved,
            ["log", "-n", "50", "--name-only", "--pretty=format:"],
        )
        if log_proc.returncode == 0:
            counts: dict[str, int] = {}
            for raw_line in log_proc.stdout.decode("utf-8", errors="replace").splitlines():
                norm = normalize_path(raw_line)
                if norm:
                    counts[norm] = counts.get(norm, 0) + 1
            churn_rows = [
                {"path": path_str, "commits": cnt}
                for path_str, cnt in counts.items()
            ]
            churn_rows.sort(key=lambda row: (-row["commits"], row["path"]))
            top_git_churn = churn_rows[:5]

    dir_stems: dict[str, set[str]] = {}
    for rel_file in source_texts:
        p = Path(rel_file)
        parent_str = p.parent.as_posix() if p.parent.as_posix() != "." else "."
        dir_stems.setdefault(parent_str, set()).add(p.stem.lower())

    test_parents = {
        (Path(tf).parent.as_posix() if Path(tf).parent.as_posix() != "." else ".")
        for tf in test_files
    }
    test_names_lower = [Path(tf).name.lower() for tf in test_files]

    untested_source_dirs: list[str] = []
    for src_dir in sorted(dir_stems):
        parent_dir = Path(src_dir).parent.as_posix() if src_dir != "." else "."
        dir_leaf = Path(src_dir).name.lower() if src_dir != "." else ""
        has_local_test = (
            src_dir in test_parents
            or (f"{src_dir}/tests" in test_parents if src_dir != "." else "tests" in test_parents)
            or (f"{src_dir}/test" in test_parents if src_dir != "." else "test" in test_parents)
            or (parent_dir in test_parents and src_dir != ".")
        )
        if has_local_test:
            continue
        stems = dir_stems[src_dir]
        matched_by_name = any(
            (dir_leaf and dir_leaf in tname)
            or any(st != "__init__" and st in tname for st in stems)
            for tname in test_names_lower
        )
        if not matched_by_name:
            untested_source_dirs.append(src_dir)

    return {
        "top_import_coupling": top_import_coupling,
        "top_git_churn": top_git_churn,
        "untested_source_dirs": untested_source_dirs,
    }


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


def _run_remote_code_structure_check(
    repo_dir: str,
    *,
    max_source_lines: int,
    max_test_lines: int,
    layers: list[str],
    baseline_map: dict[str, int],
    ssh_host: str,
) -> dict[str, Any]:
    """Run code structure checks over non-interactive SSH."""
    empty_mass = {
        "source_files": 0,
        "source_lines": 0,
        "test_files": 0,
        "test_lines": 0,
        "estimated_tokens": 0,
    }
    if shutil.which("ssh") is None:
        msg = "ssh executable not found on PATH."
        return {
            "passed": False,
            "report": f"[pm_track check-code] FAILED: {msg}",
            "violations": [msg],
            "measured_lines": {},
            "repo_mass": empty_mass,
            "duplicate_blocks": [],
            "unreferenced_symbols": [],
            "diagnose": None,
        }

    remote_script = (
        "import ast,json,os,pathlib,subprocess,sys\n"
        "cfg=json.loads(sys.stdin.read())\n"
        "root=pathlib.Path(cfg['repo_dir'])\n"
        "if not root.exists() or not root.is_dir():\n"
        " print(json.dumps({'error':f'Repository directory not found: {root}'}));sys.exit(0)\n"
        "skip={'.git','node_modules','dist','build','target','.venv','venv','archive'}\n"
        "exts={'.py','.c','.cc','.cpp','.cxx','.h','.hpp','.rs','.js','.jsx','.ts','.tsx','.go','.java','.kt','.cs','.glsl','.vert','.frag','.comp','.cu','.cuh'}\n"
        "fstray={'.pyc','.pyo','.orig','.rej','.swp','.bak','.tmp'}\n"
        "gstray={'.log','.patch','.tmp','.bak','.orig','.rej','.swp','.pyc','.pyo'}\n"
        "cm1='<'*7+' ';cm2='>'*7+' '\n"
        "layers=cfg['layers'];lidx={n:i for i,n in enumerate(layers)}\n"
        "msrc=int(cfg['max_source_lines']);mtst=int(cfg['max_test_lines'])\n"
        "base=cfg['baseline'];viols=[];mlines={};seen_stray=set()\n"
        "sf=sl_tot=tf=tl_tot=chars=0\n"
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
        "  txt=raw.decode('utf-8',errors='replace');cnt=len(txt.splitlines());mlines[rel]=cnt;chars+=len(txt)\n"
        "  for ln,line in enumerate(txt.splitlines(),1):\n"
        "   if line.startswith(cm1) or line.startswith(cm2):\n"
        "    viols.append(f'[conflict-marker] {rel}:{ln}: Git merge conflict marker found. Resolve it.')\n"
        "  tst=is_tst(rel)\n"
        "  if tst: tf+=1;tl_tot+=cnt\n"
        "  else: sf+=1;sl_tot+=cnt\n"
        "  lim=mtst if tst else msrc\n"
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
        "mass={'source_files':sf,'source_lines':sl_tot,'test_files':tf,'test_lines':tl_tot,'estimated_tokens':chars//4}\n"
        "print(json.dumps({'passed':len(viols)==0,'violations':viols,'measured_lines':mlines,'repo_mass':mass}))\n"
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
        return {
            "passed": False,
            "report": f"[pm_track check-code] FAILED: remote code structure check on '{ssh_host}' failed: {err}",
            "violations": [err],
            "measured_lines": {},
            "repo_mass": empty_mass,
            "duplicate_blocks": [],
            "unreferenced_symbols": [],
            "diagnose": None,
        }
    try:
        parsed = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        err = f"Invalid JSON from remote code structure check on '{ssh_host}': {exc}"
        return {
            "passed": False,
            "report": f"[pm_track check-code] FAILED: {err}",
            "violations": [err],
            "measured_lines": {},
            "repo_mass": empty_mass,
            "duplicate_blocks": [],
            "unreferenced_symbols": [],
            "diagnose": None,
        }
    if isinstance(parsed, dict) and parsed.get("error"):
        err = str(parsed["error"])
        return {
            "passed": False,
            "report": f"[pm_track check-code] FAILED: {err}",
            "violations": [err],
            "measured_lines": {},
            "repo_mass": empty_mass,
            "duplicate_blocks": [],
            "unreferenced_symbols": [],
            "diagnose": None,
        }

    violations = [str(v) for v in parsed.get("violations", [])]
    measured = {
        str(k): int(v) for k, v in (parsed.get("measured_lines") or {}).items()
    }
    repo_mass = parsed.get("repo_mass") if isinstance(parsed.get("repo_mass"), dict) else empty_mass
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
        "duplicate_blocks": [],
        "unreferenced_symbols": [],
        "diagnose": None,
    }


def analyze_code_structure(
    repo_dir: str | Path,
    *,
    max_source_lines: int = DEFAULT_MAX_SOURCE_LINES,
    max_test_lines: int = DEFAULT_MAX_TEST_LINES,
    layer_order: list[str] | tuple[str, ...] | None = None,
    baseline: dict[str, Any] | None = None,
    ssh_host: str | None = None,
    ignore_paths: list[Path] | None = None,
    allow_duplicates: bool = False,
    known_duplicate_hashes: set[str] | list[str] | None = None,
    diagnose: bool = False,
) -> dict[str, Any]:
    """Run full static structure checks, duplicate detection, and whole-repo diagnostics."""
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

    empty_mass = {
        "source_files": 0,
        "source_lines": 0,
        "test_files": 0,
        "test_lines": 0,
        "estimated_tokens": 0,
    }
    root = Path(str(repo_dir))
    if not root.exists() or not root.is_dir():
        msg = f"Repository directory does not exist or is not a directory: {root}"
        return {
            "passed": False,
            "report": f"[pm_track check-code] FAILED: {msg}",
            "violations": [msg],
            "measured_lines": {},
            "repo_mass": empty_mass,
            "duplicate_blocks": [],
            "unreferenced_symbols": [],
            "diagnose": None,
        }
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
    source_texts: dict[str, str] = {}
    non_py_window_sources: dict[str, str] = {}
    all_py_trees: dict[str, ast.Module] = {}
    py_source_trees: dict[str, ast.Module] = {}
    test_files: list[str] = []
    source_files_count = 0
    source_lines_total = 0
    test_files_count = 0
    test_lines_total = 0
    total_chars = 0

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
            total_chars += len(text)

            for conflict_line in _find_conflict_marker_lines(text):
                violations.append(
                    f"[conflict-marker] {rel_file}:{conflict_line}: "
                    "Git merge conflict marker found. Resolve it."
                )

            is_test = _is_test_file(rel_file)
            if is_test:
                test_files_count += 1
                test_lines_total += line_count
                test_files.append(rel_file)
            else:
                source_files_count += 1
                source_lines_total += line_count
                source_texts[rel_file] = text
                if ext in _WINDOW_DUP_EXTS:
                    non_py_window_sources[rel_file] = text

            parsed_py: ast.Module | None = None
            if ext == ".py":
                try:
                    parsed_py = ast.parse(text)
                except SyntaxError:
                    parsed_py = None
                if parsed_py is not None:
                    all_py_trees[rel_file] = parsed_py
                    if not is_test:
                        py_source_trees[rel_file] = parsed_py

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
                        imports = _extract_python_imports(text, layer_index, tree=parsed_py)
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

    duplicate_blocks = _detect_python_duplicates(py_source_trees)
    duplicate_blocks.extend(_detect_text_window_duplicates(non_py_window_sources))
    known_hashes = {str(h).strip() for h in (known_duplicate_hashes or []) if str(h).strip()}
    if not allow_duplicates:
        for cluster in duplicate_blocks:
            if cluster["hash"] in known_hashes:
                continue
            locs = ", ".join(
                f"{item['path']}:{item['start_line']} ({item['symbol']})"
                for item in cluster["files"]
            )
            violations.append(
                f"[duplicate-block] hash={cluster['hash']} ({cluster['kind']}): "
                f"duplicate logic across {locs}. Extract a shared helper."
            )

    unreferenced_symbols = _detect_unreferenced_python_symbols(
        all_py_trees, set(py_source_trees.keys())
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

    repo_mass = {
        "source_files": source_files_count,
        "source_lines": source_lines_total,
        "test_files": test_files_count,
        "test_lines": test_lines_total,
        "estimated_tokens": total_chars // 4,
    }
    diagnose_report = (
        _compute_diagnose_report(
            root_resolved, source_texts, py_source_trees, test_files, git_root
        )
        if diagnose
        else None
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
    return {
        "passed": passed,
        "report": report,
        "violations": violations,
        "measured_lines": measured_lines,
        "repo_mass": repo_mass,
        "duplicate_blocks": duplicate_blocks,
        "unreferenced_symbols": unreferenced_symbols,
        "diagnose": diagnose_report,
    }


def run_code_structure_check(
    repo_dir: str | Path,
    *,
    max_source_lines: int = DEFAULT_MAX_SOURCE_LINES,
    max_test_lines: int = DEFAULT_MAX_TEST_LINES,
    layer_order: list[str] | tuple[str, ...] | None = None,
    baseline: dict[str, Any] | None = None,
    ssh_host: str | None = None,
    ignore_paths: list[Path] | None = None,
    allow_duplicates: bool = False,
    known_duplicate_hashes: set[str] | list[str] | None = None,
) -> tuple[bool, str, list[str], dict[str, int]]:
    """Run static structure checks on repo_dir and return (passed, report, violations, measured_lines)."""
    res = analyze_code_structure(
        repo_dir,
        max_source_lines=max_source_lines,
        max_test_lines=max_test_lines,
        layer_order=layer_order,
        baseline=baseline,
        ssh_host=ssh_host,
        ignore_paths=ignore_paths,
        allow_duplicates=allow_duplicates,
        known_duplicate_hashes=known_duplicate_hashes,
        diagnose=False,
    )
    return res["passed"], res["report"], res["violations"], res["measured_lines"]


def resolve_code_check_config(
    args: argparse.Namespace, data: dict[str, Any] | None
) -> tuple[int, int, list[str], dict[str, int]]:
    """Resolve effective code check limits, layer order, and line baseline from CLI args and state."""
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
    rules_saved: bool,
) -> str:
    """Build a concise check-code stdout summary strictly bounded to at most 25 lines."""
    status = "PASSED" if passed else "FAILED"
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
    lines.append(
        f"Diagnostics: duplicate_blocks={len(duplicate_blocks)}, "
        f"unreferenced_symbols={len(unreferenced_symbols)}"
    )
    saved_items = [name for name, flag in (("baseline", baseline_saved), ("rules", rules_saved)) if flag]
    if saved_items:
        lines.append(f"Saved: {', '.join(saved_items)}")

    if violations:
        lines.append(f"Top violations ({min(5, len(violations))}/{len(violations)}):")
        for viol in violations[:5]:
            lines.append(f"  - {viol}")

    if duplicate_blocks and len(lines) < 20:
        lines.append(f"Top duplicate blocks ({min(5, len(duplicate_blocks))}/{len(duplicate_blocks)}):")
        for cluster in duplicate_blocks[:5]:
            if len(lines) >= 22:
                break
            paths = ", ".join(f"{f['path']}:{f['start_line']}" for f in cluster["files"][:3])
            lines.append(f"  - {cluster['hash']} ({cluster['kind']}): {paths}")

    if unreferenced_symbols and len(lines) < 21:
        lines.append(
            f"Top unreferenced symbols ({min(5, len(unreferenced_symbols))}/{len(unreferenced_symbols)}):"
        )
        for sym in unreferenced_symbols[:5]:
            if len(lines) >= 23:
                break
            lines.append(f"  - {sym['path']}:{sym['line']} {sym['symbol']}")

    if isinstance(diagnose_report, dict) and len(lines) < 23:
        coupling = diagnose_report.get("top_import_coupling", [])
        churn = diagnose_report.get("top_git_churn", [])
        untested = diagnose_report.get("untested_source_dirs", [])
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
    save_rules = bool(getattr(args, "save_rules", False))
    allow_duplicates = bool(getattr(args, "allow_duplicates", False))
    diagnose = bool(getattr(args, "diagnose", False))
    report_out_raw = getattr(args, "report_out", None)
    report_out = str(report_out_raw).strip() if report_out_raw and str(report_out_raw).strip() else None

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
    known_dup_hashes: list[str] = []
    if isinstance(repo_baseline, dict) and isinstance(repo_baseline.get("duplicate_hashes"), list):
        known_dup_hashes = [str(h) for h in repo_baseline["duplicate_hashes"] if str(h).strip()]

    result = analyze_code_structure(
        eff_repo,
        max_source_lines=max_source_lines,
        max_test_lines=max_test_lines,
        layer_order=layer_order,
        baseline=baseline,
        ssh_host=eff_ssh,
        allow_duplicates=allow_duplicates,
        known_duplicate_hashes=known_dup_hashes,
        diagnose=diagnose,
    )

    baseline_saved = False
    rules_saved = False
    if state_path.exists():
        new_line_baseline: dict[str, int] | None = None
        new_dup_hashes = sorted({c["hash"] for c in result["duplicate_blocks"]})
        if save_baseline:
            new_line_baseline = {}
            for rel_path, count in sorted(result["measured_lines"].items()):
                limit = max_test_lines if _is_test_file(rel_path) else max_source_lines
                if limit > 0 and count > limit:
                    new_line_baseline[rel_path] = int(count)

        with file_lock(state_path):
            state = load_schedule(state_path)
            state_rules = state.setdefault("code_rules", {})
            if not isinstance(state_rules, dict):
                state_rules = {}
                state["code_rules"] = state_rules
            if save_rules:
                state_rules["max_source_lines"] = max_source_lines
                state_rules["max_test_lines"] = max_test_lines
                state_rules["layer_order"] = list(layer_order)
                rules_saved = True
            if save_baseline and new_line_baseline is not None:
                state["code_baseline"] = new_line_baseline
                repo_baseline = {
                    **result["repo_mass"],
                    "duplicate_hashes": new_dup_hashes,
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
                "measured_at": utc_now(),
            }
            save_schedule(state_path, state)

        if save_baseline and new_line_baseline is not None:
            result = analyze_code_structure(
                eff_repo,
                max_source_lines=max_source_lines,
                max_test_lines=max_test_lines,
                layer_order=layer_order,
                baseline=new_line_baseline,
                ssh_host=eff_ssh,
                allow_duplicates=allow_duplicates,
                known_duplicate_hashes=new_dup_hashes,
                diagnose=diagnose,
            )

    net_delta = _compute_net_delta(result["repo_mass"], repo_baseline)
    repo_display = eff_repo.replace("\\", "/") if eff_ssh else Path(eff_repo).as_posix()

    full_report: dict[str, Any] = {
        "passed": result["passed"],
        "repo_dir": repo_display,
        "max_source_lines": max_source_lines,
        "max_test_lines": max_test_lines,
        "layer_order": layer_order,
        "files_checked": len(result["measured_lines"]),
        "repo_mass": result["repo_mass"],
        "net_delta": net_delta,
        "violations": result["violations"],
        "duplicate_blocks": result["duplicate_blocks"],
        "unreferenced_symbols": result["unreferenced_symbols"],
        "diagnose": result["diagnose"],
        "baseline_saved": baseline_saved,
        "rules_saved": rules_saved,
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
            rules_saved=rules_saved,
        )
    )
    return 0 if result["passed"] else 1
