"""Self-contained stdlib-only repository code structure scanner (local & remote SSH)."""

from __future__ import annotations

import ast
import bisect
import copy
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import sys
from typing import Any, Callable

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

_CPP_EXTS = {
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".h",
    ".hpp",
    ".hxx",
    ".ipp",
    ".inl",
    ".cu",
    ".cuh",
}
_FORTRAN_EXTS = {".f", ".for", ".f90", ".f95", ".f03", ".f08"}
_JULIA_EXTS = {".jl"}
_JS_TS_EXTS = {".js", ".jsx", ".ts", ".tsx"}
_SOURCE_EXTS = (
    {
        ".py",
        ".rs",
        ".go",
        ".java",
        ".kt",
        ".cs",
        ".glsl",
        ".vert",
        ".frag",
        ".comp",
    }
    | _CPP_EXTS
    | _JS_TS_EXTS
    | _FORTRAN_EXTS
    | _JULIA_EXTS
)
_NON_PYTHON_IMPORT_EXTS = _CPP_EXTS | _JS_TS_EXTS | _FORTRAN_EXTS | _JULIA_EXTS | {".rs"}
_BRACE_DUP_EXTS = _CPP_EXTS | _JS_TS_EXTS | {".rs", ".go"}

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
_BRACE_EXCLUDED_HEADERS = frozenset(
    {
        "if",
        "else",
        "for",
        "while",
        "switch",
        "catch",
        "match",
        "loop",
        "struct",
        "enum",
        "class",
        "interface",
        "namespace",
        "mod",
        "type",
        "impl",
        "try",
        "finally",
        "do",
    }
)
_BRACE_LEADING_QUALIFIERS = frozenset(
    {
        "pub",
        "export",
        "default",
        "abstract",
        "declare",
        "unsafe",
        "async",
        "static",
        "extern",
        "inline",
        "virtual",
        "constexpr",
        "const",
        "friend",
        "explicit",
        "public",
        "private",
        "protected",
        "override",
        "final",
        "typedef",
        "typename",
        "template",
    }
)
_BRACE_GO_FN_RE = re.compile(
    r"\bfunc\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*\("
)
_BRACE_RUST_FN_RE = re.compile(
    r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>]*>)?\s*\("
)
_BRACE_JS_FN_RE = re.compile(
    r"\bfunction\s*\*?\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>)?\s*\("
)
_BRACE_ARROW_NAME_RE = re.compile(
    r"([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\(|[A-Za-z_$])"
)
_BRACE_GEN_FN_RE = re.compile(
    r"([A-Za-z_~$][A-Za-z0-9_$]*(?:::[~A-Za-z_][A-Za-z0-9_]*)?)\s*(?:<[^<>]*>)?\s*$"
)
_RUST_CHAR_LIT_RE = re.compile(
    r"^'(?:[^'\\\n]|\\(?:.|x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}))'"
)
_STR_START_CHARS = ('"', "'", "`", "R", "u", "U", "L", "r", "b", "c")
_CPP_RAW_STR_OPEN_RE = re.compile(r'(?:u8|u|U|L)?R"([^ ()\\\t\v\f\r\n]{0,16})\(')
_RUST_RAW_STR_OPEN_RE = re.compile(r'(?:b|c)?r(#*)"')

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
_FORTRAN_USE_RE = re.compile(
    r"^\s*use\b(?!\s*,\s*intrinsic\b)(?:\s*,\s*non_intrinsic\b)?(?:\s*::)?\s*([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)
_JULIA_IMPORT_RE = re.compile(r"^\s*(?:using|import)\s+([^:;#\n]+)")
_JULIA_INCLUDE_RE = re.compile(r'\binclude\s*\(\s*"([^"]+)"\s*\)')
_PY_IMPORT_FALLBACK_RE = re.compile(r"^\s*import\s+(.+)$")
_PY_FROM_FALLBACK_RE = re.compile(r"^\s*from\s+(\.*[A-Za-z0-9_.]*)\s+import\s+(.+)$")


def _norm_rel_path(raw: str) -> str:
    """Normalize a path string to POSIX relative form without leading './'."""
    text = raw.strip().replace("\\", "/")
    if not text:
        return ""
    norm = posixpath.normpath(text)
    if norm == ".":
        return ""
    return norm[2:] if norm.startswith("./") else norm


def _matches_ignore_scope(rel_path: str, scope: str) -> bool:
    """Return True if rel_path matches a plain prefix, directory, or glob ignore scope."""
    p = _norm_rel_path(rel_path)
    s = _norm_rel_path(scope)
    if not p or not s:
        return False
    if not any(ch in s for ch in ("*", "?", "[")):
        return p == s or p.startswith(f"{s}/")
    if s.endswith("/**"):
        pref = s[:-3]
        if pref and (p == pref or p.startswith(f"{pref}/")):
            return True
    p_parts = p.split("/")
    s_parts = s.split("/")
    memo: dict[tuple[int, int], bool] = {}

    def _rec(pi: int, si: int) -> bool:
        key = (pi, si)
        if key in memo:
            return memo[key]
        if si == len(s_parts):
            res = pi == len(p_parts)
        elif s_parts[si] == "**":
            res = _rec(pi, si + 1) or (pi < len(p_parts) and _rec(pi + 1, si))
        elif pi < len(p_parts) and fnmatch.fnmatchcase(p_parts[pi], s_parts[si]):
            res = _rec(pi + 1, si + 1)
        else:
            res = False
        memo[key] = res
        return res

    return _rec(0, 0)


def _run_git_local(repo_dir: Path, git_args: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Run a local git command inside repo_dir with stdin closed."""
    return subprocess.run(
        ["git", "-C", str(repo_dir), *git_args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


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


def _strip_fortran_comment(line: str, ext: str) -> str:
    """Strip Fortran fixed-form full-line comments and inline comments outside quotes."""
    if ext in (".f", ".for") and line and line[0] in ("c", "C", "*", "\x21"):
        return ""
    in_quote = ""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_quote:
            if ch == in_quote:
                if i + 1 < n and line[i + 1] == in_quote:
                    i += 2
                    continue
                in_quote = ""
        else:
            if ch in ("'", '"'):
                in_quote = ch
            elif ch == "\x21":
                return line[:i]
        i += 1
    return line


def _strip_julia_comments(line: str, block_depth: int) -> tuple[str, int]:
    """Strip Julia #= ... =# block comments and # line comments outside double-quoted strings."""
    out: list[str] = []
    i = 0
    n = len(line)
    in_str = False
    while i < n:
        if block_depth > 0:
            if line[i : i + 2] == "#=":
                block_depth += 1
                i += 2
            elif line[i : i + 2] == "=#":
                block_depth -= 1
                i += 2
            else:
                i += 1
        elif in_str:
            ch = line[i]
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(line[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
        else:
            if line[i : i + 2] == "#=":
                block_depth += 1
                i += 2
                continue
            if line[i] == "#":
                break
            if line[i] == '"':
                in_str = True
            out.append(line[i])
            i += 1
    return "".join(out), block_depth


def _extract_non_python_imports(
    ext: str, text: str, layer_index: dict[str, int]
) -> list[tuple[int, str, int]]:
    """Extract (lineno, target_layer, target_idx) from C/C++, JS/TS, Rust, Fortran, or Julia source."""
    found: list[tuple[int, str, int]] = []
    if ext in _FORTRAN_EXTS:
        for lineno, raw_line in enumerate(text.splitlines(), start=1):
            line = _strip_fortran_comment(raw_line, ext)
            if not line.strip():
                continue
            m_use = _FORTRAN_USE_RE.match(line)
            if m_use:
                mod_name = m_use.group(1)
                for lname, lidx in _tokens_matching_layers(
                    [mod_name, mod_name.lower()], layer_index
                ):
                    found.append((lineno, lname, lidx))
            m_inc = _CPP_INCLUDE_RE.match(line)
            if m_inc:
                for lname, lidx in _tokens_matching_layers(
                    _path_spec_tokens(m_inc.group(1)), layer_index
                ):
                    found.append((lineno, lname, lidx))
        return found

    if ext in _JULIA_EXTS:
        block_depth = 0
        for lineno, raw_line in enumerate(text.splitlines(), start=1):
            line, block_depth = _strip_julia_comments(raw_line, block_depth)
            if not line.strip():
                continue
            m_imp = _JULIA_IMPORT_RE.match(line)
            if m_imp:
                for part in m_imp.group(1).split(","):
                    cleaned = part.strip().lstrip(".").strip()
                    if not cleaned:
                        continue
                    first_tok = cleaned.split()[0]
                    for lname, lidx in _tokens_matching_layers(
                        first_tok.split("."), layer_index
                    ):
                        found.append((lineno, lname, lidx))
            for spec in _JULIA_INCLUDE_RE.findall(line):
                for lname, lidx in _tokens_matching_layers(
                    _path_spec_tokens(spec), layer_index
                ):
                    found.append((lineno, lname, lidx))
        return found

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


def _hash_python_function(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[str, int] | None:
    """Return (16-hex AST hash, statement_count) for functions with at least 2 statements."""
    stripped = _strip_leading_docstring(list(func_node.body))
    stmt_count = _count_ast_statements(stripped)
    if stmt_count < 2:
        return None
    local_names = _collect_local_names(func_node)
    body_copy = copy.deepcopy(stripped)
    norm_mod = ast.Module(body=body_copy, type_ignores=[])
    norm_mod = _LocalNameNormalizer(local_names).visit(norm_mod)
    dumped = ast.dump(norm_mod, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:16], stmt_count


def _detect_python_duplicates(
    py_source_trees: dict[str, ast.Module],
) -> list[dict[str, Any]]:
    """Cluster normalized Python functions appearing across two or more distinct source files."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for rel_file in sorted(py_source_trees):
        tree = py_source_trees[rel_file]
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                hashed = _hash_python_function(node)
                if hashed is not None:
                    digest, stmt_count = hashed
                    start_line = int(node.lineno)
                    end_line = int(getattr(node, "end_lineno", start_line) or start_line)
                    buckets.setdefault(digest, []).append(
                        {
                            "path": rel_file,
                            "start_line": start_line,
                            "end_line": end_line,
                            "line_span": max(1, end_line - start_line + 1),
                            "statement_count": stmt_count,
                            "symbol": node.name,
                        }
                    )
            elif isinstance(node, ast.ClassDef):
                for member in node.body:
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        hashed = _hash_python_function(member)
                        if hashed is not None:
                            digest, stmt_count = hashed
                            start_line = int(member.lineno)
                            end_line = int(getattr(member, "end_lineno", start_line) or start_line)
                            buckets.setdefault(digest, []).append(
                                {
                                    "path": rel_file,
                                    "start_line": start_line,
                                    "end_line": end_line,
                                    "line_span": max(1, end_line - start_line + 1),
                                    "statement_count": stmt_count,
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


def _skip_string_literal(text: str, idx: int, ext: str) -> int:
    """If text[idx] starts a string or char literal, return index after closing quote else idx."""
    n = len(text)
    ch = text[idx]
    if (
        ext in _CPP_EXTS
        and ch in ("R", "u", "U", "L")
        and (idx == 0 or not (text[idx - 1].isalnum() or text[idx - 1] == "_"))
    ):
        m = _CPP_RAW_STR_OPEN_RE.match(text, idx)
        if m:
            closing = f"){m.group(1)}\""
            end_pos = text.find(closing, m.end())
            return end_pos + len(closing) if end_pos != -1 else n
    if (
        ext == ".rs"
        and ch in ("r", "b", "c")
        and (idx == 0 or not (text[idx - 1].isalnum() or text[idx - 1] in ("_", "'")))
    ):
        m = _RUST_RAW_STR_OPEN_RE.match(text, idx)
        if m:
            closing = f'"{m.group(1)}'
            end_pos = text.find(closing, m.end())
            return end_pos + len(closing) if end_pos != -1 else n
    if ch == '"':
        j = idx + 1
        while j < n:
            if text[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if text[j] == '"':
                return j + 1
            if text[j] == "\n":
                return j
            j += 1
        return n
    if ch == "`" and (ext in _JS_TS_EXTS or ext == ".go"):
        j = idx + 1
        while j < n:
            if ext in _JS_TS_EXTS and text[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if text[j] == "`":
                return j + 1
            j += 1
        return n
    if ch == "'":
        if ext == ".rs":
            m = _RUST_CHAR_LIT_RE.match(text[idx : idx + 16])
            return idx + m.end() if m else idx
        if ext in _CPP_EXTS and idx > 0 and text[idx - 1].isalnum():
            return idx
        j = idx + 1
        while j < n:
            if text[j] == "\\" and j + 1 < n:
                j += 2
                continue
            if text[j] == "'":
                return j + 1
            if text[j] == "\n":
                return idx
            j += 1
        return idx
    return idx


def _strip_c_comments_preserve_lines(text: str, ext: str) -> str:
    """Replace // and /* ... */ comments with spaces while preserving newlines and string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in _STR_START_CHARS:
            nxt = _skip_string_literal(text, i, ext)
            if nxt > i:
                out.append(text[i:nxt])
                i = nxt
                continue
        if ch == "/" and i + 1 < n:
            nxt_ch = text[i + 1]
            if nxt_ch == "/":
                i += 2
                while i < n and text[i] != "\n":
                    out.append(" ")
                    i += 1
                continue
            if nxt_ch == "*":
                out.append("  ")
                i += 2
                while i < n:
                    if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                        out.append("  ")
                        i += 2
                        break
                    out.append("\n" if text[i] == "\n" else " ")
                    i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _find_matching_brace(clean: str, open_idx: int, ext: str) -> int:
    """Return index of '}' matching clean[open_idx] == '{', or -1 if unmatched."""
    depth = 0
    i = open_idx
    n = len(clean)
    while i < n:
        ch = clean[i]
        if ch in _STR_START_CHARS:
            nxt = _skip_string_literal(clean, i, ext)
            if nxt > i:
                i = nxt
                continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _has_top_level_assignment(header: str) -> bool:
    """Return True if header contains an assignment '=' outside parens/angles (excluding ==, !=, <=, >=, =>, operator=)."""
    depth_p = 0
    depth_a = 0
    i = 0
    n = len(header)
    while i < n:
        ch = header[i]
        if ch == "(":
            depth_p += 1
        elif ch == ")":
            depth_p = max(0, depth_p - 1)
        elif ch == "<":
            depth_a += 1
        elif ch == ">":
            depth_a = max(0, depth_a - 1)
        elif ch == "=" and depth_p == 0 and depth_a == 0:
            prev_ch = header[i - 1] if i > 0 else ""
            next_ch = header[i + 1] if i + 1 < n else ""
            if next_ch in ("=", ">") or prev_ch in ("=", "!", "<", ">"):
                i += 2 if next_ch in ("=", ">") else 1
                continue
            prefix = header[:i].rstrip()
            if not prefix.endswith("operator"):
                return True
        i += 1
    return False


def _parse_brace_function_header(raw_header: str, ext: str) -> tuple[str | None, int]:
    """Classify header before '{'. Returns (symbol_or_empty, header_offset_in_raw) or (None, 0)."""
    lines = raw_header.splitlines(keepends=True)
    offset = 0
    start_idx = 0
    while start_idx < len(lines):
        s = lines[start_idx].strip()
        if (
            not s
            or s.startswith("#")
            or s.startswith("@")
            or s.startswith("package ")
            or s.startswith("import ")
            or s.startswith("using ")
            or re.match(r"^(?:public|private|protected)\s*:$", s)
        ):
            offset += len(lines[start_idx])
            start_idx += 1
            continue
        break
    trimmed_block = "".join(lines[start_idx:])
    lead_ws = len(trimmed_block) - len(trimmed_block.lstrip())
    header = trimmed_block.strip()
    header_offset = offset + lead_ws
    if not header:
        return None, 0

    if ext == ".go":
        fn_matches = list(re.finditer(r"\bfunc\b", header))
        if not fn_matches:
            return None, 0
        last_fn = fn_matches[-1]
        header = header[last_fn.start() :]
        header_offset += last_fn.start()
        m_go = _BRACE_GO_FN_RE.match(header)
        return (m_go.group(1) if m_go else ""), header_offset

    if ext == ".rs":
        fn_matches = list(re.finditer(r"\bfn\b", header))
        if not fn_matches:
            return None, 0
        last_fn = fn_matches[-1]
        line_start = header.rfind("\n", 0, last_fn.start()) + 1
        sub_header = header[line_start:]
        sub_ws = len(sub_header) - len(sub_header.lstrip())
        header = sub_header.strip()
        header_offset += line_start + sub_ws
        m_rs = _BRACE_RUST_FN_RE.search(header)
        return (m_rs.group(1) if m_rs else ""), header_offset

    if "(" not in header and "=>" not in header:
        return None, 0

    norm_head = re.sub(r"\bpub\s*\([^)]*\)", "pub", header)
    norm_head = re.sub(r"\btemplate\s*<[^>]*>", "", norm_head).strip()
    norm_head = re.sub(r"^(?:public|private|protected)\s*:\s*", "", norm_head).strip()

    first_paren = norm_head.find("(")
    before_paren = norm_head[:first_paren] if first_paren != -1 else norm_head
    lead_tokens = re.findall(r"[A-Za-z_$][A-Za-z0-9_$]*", before_paren)
    if not lead_tokens:
        if "=>" not in header:
            return None, 0
    else:
        first_non_qual = next(
            (tok for tok in lead_tokens if tok not in _BRACE_LEADING_QUALIFIERS),
            lead_tokens[0],
        )
        if first_non_qual in _BRACE_EXCLUDED_HEADERS:
            if not (first_non_qual == "struct" and first_paren != -1 and len(lead_tokens) >= 3):
                return None, 0
        if first_non_qual == "return":
            return None, 0
        if lead_tokens[-1] in _BRACE_EXCLUDED_HEADERS:
            return None, 0

    if "=>" in header:
        m_arr = _BRACE_ARROW_NAME_RE.search(header)
        return (m_arr.group(1) if m_arr else ""), header_offset

    if _has_top_level_assignment(header) and not re.search(r"\bfunction\b", header):
        return None, 0

    if ext in _JS_TS_EXTS:
        m_js = _BRACE_JS_FN_RE.search(header)
        if m_js:
            return m_js.group(1), header_offset

    m_gen = _BRACE_GEN_FN_RE.search(before_paren)
    if m_gen:
        sym = m_gen.group(1)
        if sym in _BRACE_EXCLUDED_HEADERS:
            return None, 0
        return sym, header_offset
    return "", header_offset


def _detect_brace_function_duplicates(
    brace_sources: dict[str, str],
) -> list[dict[str, Any]]:
    """Cluster exact normalized whole-function bodies across non-test brace-delimited files."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for rel_file in sorted(brace_sources):
        text = brace_sources[rel_file]
        ext = Path(rel_file).suffix.lower()
        clean = _strip_c_comments_preserve_lines(text, ext)
        line_starts = [0]
        for idx, ch in enumerate(clean):
            if ch == "\n":
                line_starts.append(idx + 1)

        n = len(clean)
        i = 0
        stmt_start = 0
        paren_depth = 0
        while i < n:
            ch = clean[i]
            if ch in _STR_START_CHARS:
                nxt = _skip_string_literal(clean, i, ext)
                if nxt > i:
                    i = nxt
                    continue
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            elif ch in (";", "}") and paren_depth == 0:
                stmt_start = i + 1
            elif ch == "{" and paren_depth == 0:
                close_idx = _find_matching_brace(clean, i, ext)
                if close_idx == -1:
                    break
                raw_header = clean[stmt_start:i]
                sym, rel_offset = _parse_brace_function_header(raw_header, ext)
                if sym is not None:
                    start_line = bisect.bisect_right(line_starts, stmt_start + rel_offset)
                    end_line = bisect.bisect_right(line_starts, close_idx)
                    inner = clean[i + 1 : close_idx]
                    norm_lines = [
                        norm for raw_ln in inner.splitlines() if (norm := " ".join(raw_ln.split()))
                    ]
                    code_lines = [ln for ln in norm_lines if ln not in ("{", "}", "};")]
                    semi_stmts = [
                        part.strip()
                        for ln in code_lines
                        for part in ln.split(";")
                        if part.strip() and part.strip() not in ("{", "}")
                    ]
                    if len(code_lines) >= 2 or len(semi_stmts) >= 2:
                        digest = hashlib.sha256("\n".join(norm_lines).encode("utf-8")).hexdigest()[:16]
                        buckets.setdefault(digest, []).append(
                            {
                                "path": rel_file,
                                "start_line": start_line,
                                "end_line": end_line,
                                "line_span": max(1, end_line - start_line + 1),
                                "symbol": sym or f"lines {start_line}-{end_line}",
                            }
                        )
                    i = close_idx + 1
                    stmt_start = i
                    continue
                stmt_start = i + 1
            i += 1

    clusters: list[dict[str, Any]] = []
    for digest in sorted(buckets):
        entries = buckets[digest]
        distinct_files = {item["path"] for item in entries}
        if len(distinct_files) >= 2:
            clusters.append({"hash": digest, "kind": "brace-function", "files": entries})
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
    measured_lines: dict[str, int],
    git_root: Path | None,
    git_runner: Callable[[Path, list[str]], subprocess.CompletedProcess[bytes]],
) -> dict[str, Any]:
    """Compute largest files, import coupling, recent Git commit churn, and untested source dirs."""
    largest_rows = [
        {"path": rel_file, "lines": int(cnt), "is_test": _is_test_file(rel_file)}
        for rel_file, cnt in measured_lines.items()
    ]
    largest_rows.sort(key=lambda row: (row["lines"], row["path"]), reverse=True)
    top_largest_files = largest_rows[:5]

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
        elif ext in _NON_PYTHON_IMPORT_EXTS:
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
        log_proc = git_runner(
            root_resolved,
            ["log", "-n", "50", "--name-only", "--pretty=format:"],
        )
        if log_proc.returncode == 0:
            counts: dict[str, int] = {}
            for raw_line in log_proc.stdout.decode("utf-8", errors="replace").splitlines():
                norm = _norm_rel_path(raw_line)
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
            or (f"{parent_dir}/tests" in test_parents and parent_dir != ".")
            or (f"{parent_dir}/test" in test_parents and parent_dir != ".")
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
        "top_largest_files": top_largest_files,
        "top_import_coupling": top_import_coupling,
        "top_git_churn": top_git_churn,
        "untested_source_dirs": untested_source_dirs,
    }


def scan_repository(
    repo_dir: str | Path,
    *,
    layer_order: list[str] | tuple[str, ...] | None = None,
    ignore_scopes: list[str] | None = None,
    diagnose: bool = False,
    skip_git: bool = False,
    resolved_ignores: list[Path] | None = None,
    git_runner: Callable[[Path, list[str]], subprocess.CompletedProcess[bytes]] | None = None,
) -> dict[str, Any]:
    """Scan a repository for layer violations, conflict markers, stray files, clones, and diagnostics."""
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
    layers = [str(item).strip() for item in (layer_order or []) if str(item).strip()]
    layer_index = {name: idx for idx, name in enumerate(layers)}
    eff_resolved_ignores = list(resolved_ignores or [])
    eff_scopes = [norm for raw in (ignore_scopes or []) if (norm := _norm_rel_path(str(raw)))]
    run_git = _run_git_local if git_runner is None else git_runner

    violations: list[str] = []
    measured_lines: dict[str, int] = {}
    flagged_stray_paths: set[str] = set()
    source_texts: dict[str, str] = {}
    brace_sources: dict[str, str] = {}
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
            if _is_ignored_path(dpath, eff_resolved_ignores):
                continue
            rel_dir = _norm_rel_path(dpath.relative_to(root_resolved).as_posix())
            if eff_scopes and any(_matches_ignore_scope(rel_dir, sc) for sc in eff_scopes):
                continue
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
            if _is_ignored_path(fpath, eff_resolved_ignores):
                continue
            rel_file = _norm_rel_path(fpath.relative_to(root_resolved).as_posix())
            if eff_scopes and any(_matches_ignore_scope(rel_file, sc) for sc in eff_scopes):
                continue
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
                if ext in _BRACE_DUP_EXTS:
                    brace_sources[rel_file] = text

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

            if layer_index and not is_test:
                resolved_layer = _resolve_file_layer(rel_file, layer_index)
                if resolved_layer is not None:
                    src_layer, src_idx = resolved_layer
                    if ext == ".py":
                        imports = _extract_python_imports(text, layer_index, tree=parsed_py)
                    elif ext in _NON_PYTHON_IMPORT_EXTS:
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
    duplicate_blocks.extend(_detect_brace_function_duplicates(brace_sources))
    duplicate_blocks.sort(
        key=lambda cluster: (
            max((int(item.get("line_span", 0)) for item in cluster["files"]), default=0),
            len({item["path"] for item in cluster["files"]}),
            cluster["hash"],
        ),
        reverse=True,
    )

    unreferenced_symbols = _detect_unreferenced_python_symbols(
        all_py_trees, set(py_source_trees.keys())
    )

    git_root: Path | None = None
    if not skip_git and shutil.which("git") is not None:
        rev = run_git(root_resolved, ["rev-parse", "--show-toplevel"])
        if rev.returncode == 0:
            raw_top = rev.stdout.decode("utf-8", errors="replace").strip()
            if raw_top:
                try:
                    git_root = Path(raw_top).resolve()
                except OSError:
                    git_root = root_resolved
    if git_root is not None:
        st_proc = run_git(
            root_resolved,
            ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--", "."],
        )
        if st_proc.returncode == 0:
            for tok in (st_proc.stdout or b"").split(b"\x00"):
                if len(tok) < 4 or tok[:2] != b"??":
                    continue
                untracked_git_rel = _norm_rel_path(
                    tok[3:].decode("utf-8", errors="replace")
                )
                if not untracked_git_rel:
                    continue
                abs_untracked = git_root / untracked_git_rel
                if _is_ignored_path(abs_untracked, eff_resolved_ignores):
                    continue
                try:
                    untracked_rel = _norm_rel_path(
                        abs_untracked.resolve().relative_to(root_resolved).as_posix()
                    )
                except (ValueError, OSError):
                    untracked_rel = untracked_git_rel
                if not untracked_rel or untracked_rel in flagged_stray_paths:
                    continue
                if eff_scopes and any(_matches_ignore_scope(untracked_rel, sc) for sc in eff_scopes):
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
            root_resolved,
            source_texts,
            py_source_trees,
            test_files,
            measured_lines,
            git_root,
            run_git,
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


def _cli_main(cfg_raw: str) -> int:
    """Parse JSON config payload, run scan_repository, and write JSON result to stdout."""
    try:
        cfg = json.loads(cfg_raw)
    except json.JSONDecodeError as exc:
        print(json.dumps({"error": f"Invalid scanner config JSON: {exc}"}))
        return 0
    if not isinstance(cfg, dict):
        print(json.dumps({"error": "Invalid scanner config payload; expected JSON object."}))
        return 0
    res = scan_repository(
        cfg.get("repo_dir", ""),
        layer_order=cfg.get("layer_order") or cfg.get("layers") or [],
        ignore_scopes=cfg.get("ignore_scopes") or [],
        diagnose=bool(cfg.get("diagnose", False)),
        skip_git=bool(cfg.get("skip_git", False)),
    )
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1].strip():
        sys.exit(_cli_main(sys.argv[1]))
    _env_cfg = os.environ.get("SWARM_CODE_SCANNER_CONFIG", "").strip()
    if _env_cfg:
        sys.exit(_cli_main(_env_cfg))
