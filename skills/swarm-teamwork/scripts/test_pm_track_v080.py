#!/usr/bin/env python3
"""Unit tests for v0.8.0 (schema_version 3) features and concurrent lock stress."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest import mock

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pm_track  # noqa: E402
from test_pm_track import PMTrackTestBase  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial commit")
    return _git(repo, "rev-parse", "HEAD")


class TestPMTrackV080(PMTrackTestBase):
    """Tests for v0.8.0 check-code telemetry, challenges, adversarial proofs, hints, and locks."""

    def _run_guard(self, event: dict, env_overrides: dict[str, str | None] | None = None) -> dict:
        env = dict(os.environ)
        env.pop("SWARM_TEAMWORK_LOCALE", None)
        if env_overrides:
            for key, val in env_overrides.items():
                if val is None:
                    env.pop(key, None)
                else:
                    env[key] = val
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "swarm_guard.py")],
            input=json.dumps(event),
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        if "reason" in parsed:
            self.assertNotIn("\x21", parsed["reason"])
            self.assertNotIn("\u2014", parsed["reason"])
        return parsed

    def test_check_code_defaults_clones_dead_symbols_conflicts_diagnose_and_render(self) -> None:
        repo = self.root / "v80_repo"
        has_git = shutil.which("git") is not None
        if has_git:
            _init_git_repo(repo)
        else:
            repo.mkdir(parents=True)

        (repo / "src" / "pkg").mkdir(parents=True)
        (repo / "src" / "untested_mod").mkdir(parents=True)
        (repo / "web").mkdir(parents=True)
        (repo / "cpp").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)

        # 1. Large files (1100 lines) pass exit 0 without any per-file line-limit keys
        big_src = repo / "src" / "big.py"
        big_src.write_text("\n".join(f"VAL_{i} = {i}" for i in range(1100)) + "\n", encoding="utf-8")
        (repo / "tests" / "test_big.py").write_text("assert True\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("init", "--project", "MassApp", "--depth", "1", "--repo-dir", str(repo))[0],
            0,
        )
        rep_def = self.root / "rep_default.json"
        rc_def, out_def, err_def = self.run_cli(
            "check-code", "--repo-dir", str(repo), "--report-out", str(rep_def)
        )
        self.assertEqual(rc_def, 0, err_def)
        self.assertLessEqual(len(out_def.splitlines()), 25)
        def_json = json.loads(rep_def.read_text(encoding="utf-8"))
        self.assertTrue(def_json["passed"])
        self.assertNotIn("max_source_lines", def_json)
        self.assertNotIn("max_test_lines", def_json)

        # Removed flags are rejected with non-zero exit codes
        for bad_flags in (
            ("--max-source-lines", "1000"),
            ("--max-test-lines", "1000"),
            ("--save-rules",),
            ("--allow-duplicates",),
        ):
            rc_bad, _, _ = self.run_cli("check-code", "--repo-dir", str(repo), *bad_flags)
            self.assertNotEqual(rc_bad, 0, f"Expected non-zero exit for check-code {bad_flags}")

        # 2. Cross-file whole-function Python AST duplicates (>= 2 statements, renamed vars, different docstrings)
        #    plus a smaller 2-statement duplicate and a 1-statement stub that must be skipped
        dup_py_a = (
            "def compute_alpha(items, scale):\n"
            '    """First docstring."""\n'
            "    total = 0\n"
            "    count = 0\n"
            "    for item in items:\n"
            "        if item > 0:\n"
            "            scaled = item * scale\n"
            "            total += scaled\n"
            "            count += 1\n"
            "    if count == 0:\n"
            "        return 0\n"
            "    return total / count\n\n"
            "def pair_step_a(x):\n"
            "    doubled = x * 2\n"
            "    return doubled + 1\n\n"
            "def tiny_py_stub(x):\n"
            "    return x + 1\n"
        )
        dup_py_b = (
            "def compute_beta(values, factor):\n"
            '    """Completely different docstring."""\n'
            "    acc = 0\n"
            "    num = 0\n"
            "    for elem in values:\n"
            "        if elem > 0:\n"
            "            adj = elem * factor\n"
            "            acc += adj\n"
            "            num += 1\n"
            "    if num == 0:\n"
            "        return 0\n"
            "    return acc / num\n\n"
            "def pair_step_b(val):\n"
            "    scaled = val * 2\n"
            "    return scaled + 1\n\n"
            "def tiny_py_stub_copy(val):\n"
            "    return val + 1\n"
        )
        (repo / "src" / "pkg" / "dup_a.py").write_text(dup_py_a, encoding="utf-8")
        (repo / "src" / "pkg" / "dup_b.py").write_text(dup_py_b, encoding="utf-8")

        # Cross-file whole-function brace-delimited duplicates in TypeScript (>= 2 stmts) + 1-stmt stub
        ts_block = "\n".join(
            [
                "export function normalizeRows(rows: number[]): number[] {",
                "  const out: number[] = [];",
                "  let sum = 0;",
                "  for (const r of rows) {",
                "    sum += r;",
                "  }",
                "  const denom = sum === 0 ? 1 : sum;",
                "  for (const r of rows) {",
                "    out.push(r / denom);",
                "  }",
                "  return out;",
                "}",
                "",
                "export function tinyTsStub(x: number): number {",
                "  return x + 1;",
                "}",
            ]
        )
        (repo / "web" / "one.ts").write_text("// comment A\n" + ts_block + "\n", encoding="utf-8")
        (repo / "web" / "two.ts").write_text("// comment B\n" + ts_block + "\n", encoding="utf-8")

        # Cross-file whole-function brace-delimited duplicates in C++ (>= 2 stmts) + 1-stmt stub
        cpp_block = "\n".join(
            [
                "int accumulate_values(int a, int b) {",
                "  int total = a + b;",
                "  int adjusted = total * 2;",
                "  return adjusted - 1;",
                "}",
                "",
                "int tiny_cpp_stub(int x) {",
                "  return x + 1;",
                "}",
            ]
        )
        (repo / "cpp" / "alpha.cpp").write_text("// cpp A\n" + cpp_block + "\n", encoding="utf-8")
        (repo / "cpp" / "beta.cpp").write_text("// cpp B\n" + cpp_block + "\n", encoding="utf-8")

        # 3. Unreferenced top-level and private helpers vs referenced and __all__-exported helpers
        helpers_py = (
            '__all__ = ["exported_helper"]\n\n'
            "def dead_top_helper():\n"
            "    return 1\n\n"
            "def called_helper():\n"
            "    return 2\n\n"
            "def attr_helper():\n"
            "    return 3\n\n"
            "def exported_helper():\n"
            "    return 4\n\n"
            "class WorkerBox:\n"
            "    def _dead_private(self):\n"
            "        return 5\n"
        )
        (repo / "src" / "pkg" / "helpers.py").write_text(helpers_py, encoding="utf-8")
        consumer_py = (
            "from . import helpers\n"
            "from .helpers import called_helper\n"
            "from .dup_a import compute_alpha, pair_step_a, tiny_py_stub\n"
            "from .dup_b import compute_beta, pair_step_b, tiny_py_stub_copy\n\n"
            "def run_all():\n"
            "    return (\n"
            "        called_helper() + helpers.attr_helper()\n"
            "        + compute_alpha([1], 2) + compute_beta([1], 2)\n"
            "        + pair_step_a(1) + pair_step_b(1)\n"
            "        + tiny_py_stub(1) + tiny_py_stub_copy(1)\n"
            "    )\n"
        )
        (repo / "src" / "pkg" / "consumer.py").write_text(consumer_py, encoding="utf-8")
        (repo / "src" / "untested_mod" / "orphan.py").write_text(
            "def main():\n    return 0\n", encoding="utf-8"
        )

        if has_git:
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "add modules")
            (repo / "src" / "pkg" / "consumer.py").write_text(
                consumer_py + "\nVAL_RUN = run_all()\n", encoding="utf-8"
            )
            _git(repo, "add", "src/pkg/consumer.py")
            _git(repo, "commit", "-m", "wire consumer")

        # Duplicate blocks and large files are non-blocking diagnostics (exit 0)
        rep_dup = self.root / "rep_dup.json"
        rc_dup, out_dup, err_dup = self.run_cli(
            "check-code", "--repo-dir", str(repo), "--diagnose", "--report-out", str(rep_dup)
        )
        self.assertEqual(rc_dup, 0, err_dup)
        self.assertLessEqual(len(out_dup.splitlines()), 25)
        self.assertIn("Top largest files:", out_dup)
        self.assertIn("src/big.py (1100L)", out_dup)
        dup_data = json.loads(rep_dup.read_text(encoding="utf-8"))
        self.assertTrue(dup_data["passed"])
        self.assertEqual(dup_data["violations"], [])

        dup_clusters = dup_data["duplicate_blocks"]
        dup_kinds = {c["kind"] for c in dup_clusters}
        self.assertIn("python-ast", dup_kinds)
        self.assertIn("brace-function", dup_kinds)
        self.assertNotIn("text-window", dup_kinds)

        # Confirm >= 2-statement Python, TS, and C++ functions are reported while 1-statement stubs are skipped
        dup_symbols = {item["symbol"] for c in dup_clusters for item in c["files"]}
        self.assertIn("compute_alpha", dup_symbols)
        self.assertIn("compute_beta", dup_symbols)
        self.assertIn("pair_step_a", dup_symbols)
        self.assertIn("pair_step_b", dup_symbols)
        self.assertIn("normalizeRows", dup_symbols)
        self.assertIn("accumulate_values", dup_symbols)
        self.assertNotIn("tiny_py_stub", dup_symbols)
        self.assertNotIn("tiny_py_stub_copy", dup_symbols)
        self.assertNotIn("tinyTsStub", dup_symbols)
        self.assertNotIn("tiny_cpp_stub", dup_symbols)

        # Confirm duplicate clusters are sorted descending by (max_line_span, distinct_file_count, hash)
        sort_keys = [
            (
                max((int(item.get("line_span", 0)) for item in c["files"]), default=0),
                len({item["path"] for item in c["files"]}),
                c["hash"],
            )
            for c in dup_clusters
        ]
        self.assertEqual(sort_keys, sorted(sort_keys, reverse=True))
        self.assertGreater(sort_keys[0][0], sort_keys[-1][0])

        # Verify unreferenced symbol precision
        unref_names = {item["symbol"] for item in dup_data["unreferenced_symbols"]}
        self.assertIn("dead_top_helper", unref_names)
        self.assertIn("_dead_private", unref_names)
        self.assertNotIn("called_helper", unref_names)
        self.assertNotIn("attr_helper", unref_names)
        self.assertNotIn("exported_helper", unref_names)

        # Verify --diagnose sections including top_largest_files
        diag = dup_data["diagnose"]
        self.assertIsInstance(diag, dict)
        self.assertTrue(len(diag["top_largest_files"]) >= 1)
        self.assertEqual(diag["top_largest_files"][0]["path"], "src/big.py")
        self.assertEqual(diag["top_largest_files"][0]["lines"], 1100)
        self.assertFalse(diag["top_largest_files"][0]["is_test"])
        largest_counts = [row["lines"] for row in diag["top_largest_files"]]
        self.assertEqual(largest_counts, sorted(largest_counts, reverse=True))
        self.assertTrue(len(diag["top_import_coupling"]) >= 1)
        if has_git:
            self.assertTrue(len(diag["top_git_churn"]) >= 1)
        self.assertIn("src/untested_mod", diag["untested_source_dirs"])

        # --layer-order + --save-baseline saves layer_order and repo_baseline without max_*_lines
        rc_save, out_save, err_save = self.run_cli(
            "check-code", "--repo-dir", str(repo),
            "--layer-order", "pkg,untested_mod", "--save-baseline",
        )
        self.assertEqual(rc_save, 0, err_save)
        self.assertIn("Saved: baseline", out_save)
        state = self.load_state()
        self.assertEqual(state["code_rules"]["layer_order"], ["pkg", "untested_mod"])
        self.assertNotIn("max_source_lines", state["code_rules"])
        self.assertNotIn("max_test_lines", state["code_rules"])
        repo_base = state["code_rules"]["repo_baseline"]
        self.assertGreater(repo_base["source_lines"], 1100)
        self.assertNotIn("duplicate_hashes", repo_base)

        # Grow repo by 10 lines -> check-code passes and persists net delta for render and handoff
        (repo / "src" / "untested_mod" / "orphan.py").write_text(
            "def main():\n" + "\n".join(f"    v{i} = {i}" for i in range(10)) + "\n    return 0\n",
            encoding="utf-8",
        )
        rc_delta, out_delta, err_delta = self.run_cli("check-code", "--repo-dir", str(repo))
        self.assertEqual(rc_delta, 0, err_delta)
        self.assertIn("Repo files and lines:", out_delta)
        self.assertIn("Net delta:", out_delta)
        self.assertIn("source_lines=+10", out_delta)

        self.assertEqual(self.run_cli("render", "--out", str(self.progress_file))[0], 0)
        prog_md = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("| Repository Files and Lines |", prog_md)
        self.assertNotIn("| Repository Mass |", prog_md)
        self.assertIn("delta: src +10 lines", prog_md)
        self.assertNotIn("\x21", prog_md)
        self.assertNotIn("\u2014", prog_md)

        handoff_file = self.root / "HANDOFF.md"
        self.assertEqual(self.run_cli("handoff", "--out", str(handoff_file))[0], 0)
        ho_md = handoff_file.read_text(encoding="utf-8")
        self.assertIn("- Repository files and lines:", ho_md)
        self.assertIn("source lines +10", ho_md)
        self.assertNotIn("source_files=", ho_md)
        self.assertNotIn("- Repository mass:", ho_md)
        self.assertNotIn("\x21", ho_md)
        self.assertNotIn("\u2014", ho_md)

        # 4. Hard exit 1 violations: [layer], [conflict-marker], and [stray-file]
        (repo / "src" / "pkg" / "helpers.py").write_text(
            "from ..untested_mod import orphan\n" + helpers_py, encoding="utf-8"
        )
        conflict_file = repo / "src" / "conflict.py"
        marker_start = "<" * 7 + " HEAD\n"
        marker_end = ">" * 7 + " feature\n"
        conflict_file.write_text(
            "x = 1\n" + marker_start + "y = 2\n=======\ny = 3\n" + marker_end,
            encoding="utf-8",
        )
        pycache_dir = repo / "src" / "__pycache__"
        pycache_dir.mkdir()
        (pycache_dir / "conflict.cpython-312.pyc").write_bytes(b"\x00\x01")
        stray_pyc = repo / "stray.pyc"
        stray_pyc.write_bytes(b"\x00\x02")

        rep_conf = self.root / "rep_conflict.json"
        rc_conf, _, _ = self.run_cli(
            "check-code", "--repo-dir", str(repo), "--report-out", str(rep_conf)
        )
        self.assertEqual(rc_conf, 1)
        conf_viols = json.loads(rep_conf.read_text(encoding="utf-8"))["violations"]
        self.assertTrue(any("[layer] src/pkg/helpers.py:1:" in v for v in conf_viols))
        self.assertTrue(any("[conflict-marker] src/conflict.py:2:" in v for v in conf_viols))
        self.assertTrue(any("[conflict-marker] src/conflict.py:6:" in v for v in conf_viols))
        self.assertTrue(any("[stray-file] src/__pycache__:" in v for v in conf_viols))
        self.assertTrue(any("[stray-file] stray.pyc:" in v for v in conf_viols))

    def test_architecture_challenge_brake_three_triggers_and_resolve(self) -> None:
        self.init_default(depth=1, wip_author=4, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        for wname, role in (
            ("impl-1", "implementer"),
            ("ver-1", "verifier"),
            ("chal-1", "challenger"),
            ("chal-owner", "challenger"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                    "--role", role, "--model", "model-a", "--workspace", "share",
                )[0],
                0,
            )

        for tid, owner, fpath in (
            ("T-01", "impl-1", "src/a.py"),
            ("T-02", "impl-1", "src/b.py"),
            ("T-03", "impl-1", "src/c.py"),
            ("T-04", "impl-1", "src/solver.py"),
            ("T-05", "chal-owner", "src/e.py"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-task", "--id", tid, "--milestone", "M1", "--title", f"Task {tid}",
                    "--owner-worker", owner, "--files", fpath,
                )[0],
                0,
            )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'

        # Trigger 1: 2nd record-review --result fail sets needs_arch_challenge = True
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-01", "--reviewer", "ver-1", "--result", "fail")[0],
            0,
        )
        self.assertFalse(self.load_state()["tasks"]["T-01"]["needs_arch_challenge"])
        rc_r2, out_r2, _ = self.run_cli(
            "record-review", "--task", "T-01", "--reviewer", "ver-1", "--result", "fail"
        )
        self.assertEqual(rc_r2, 0)
        self.assertTrue(json.loads(out_r2)["needs_arch_challenge"])
        self.assertTrue(self.load_state()["tasks"]["T-01"]["needs_arch_challenge"])

        # Trigger 2a: failing run-verify after --reopen sets needs_arch_challenge = True
        self.complete_task("T-02", reviewer="ver-1")
        self.assertEqual(
            self.run_cli(
                "set-task-status", "--id", "T-02", "--status", "todo",
                "--reopen", "--reason", "regression",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-02", "--cmd", fail_cmd, "--log-dir", str(self.log_dir))[0],
            1,
        )
        self.assertTrue(self.load_state()["tasks"]["T-02"]["needs_arch_challenge"])

        # Trigger 2b: failing record-review after --reopen sets needs_arch_challenge = True
        self.complete_task("T-03", reviewer="ver-1")
        self.assertEqual(
            self.run_cli(
                "set-task-status", "--id", "T-03", "--status", "todo",
                "--reopen", "--reason", "regression",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-03", "--reviewer", "ver-1", "--result", "fail")[0],
            0,
        )
        self.assertTrue(self.load_state()["tasks"]["T-03"]["needs_arch_challenge"])

        # Trigger 3: 2nd open dead_end issue overlapping task files sets needs_arch_challenge = True
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "DE-01", "--kind", "dead_end",
                "--title", "First solver dead end", "--owner", "impl-1", "--scope", "src/solver.py",
            )[0],
            0,
        )
        self.assertFalse(self.load_state()["tasks"]["T-04"]["needs_arch_challenge"])
        rc_de2, _, err_de2 = self.run_cli(
            "add-issue", "--id", "DE-02", "--kind", "dead_end",
            "--title", "Second solver dead end", "--owner", "impl-1", "--scope", "src",
        )
        self.assertEqual(rc_de2, 0)
        self.assertIn("Architecture challenge triggered", err_de2)
        self.assertTrue(self.load_state()["tasks"]["T-04"]["needs_arch_challenge"])

        # Blocked set-task-status in_progress and complete-task while needs_arch_challenge is True
        rc_blk_st, _, err_blk_st = self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")
        self.assertEqual(rc_blk_st, 1)
        self.assertIn("resolve-challenge", err_blk_st)

        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        rc_blk_ct, _, err_blk_ct = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_blk_ct, 1)
        self.assertIn("resolve-challenge", err_blk_ct)

        # resolve-challenge rejects non-challenger role and same owner_worker
        rc_bad_role, _, err_bad_role = self.run_cli(
            "resolve-challenge", "--task", "T-01", "--challenger", "ver-1",
            "--decision", "continue", "--reason", "wrong role",
        )
        self.assertEqual(rc_bad_role, 1)
        self.assertIn("expected 'challenger'", err_bad_role)

        # Trigger challenge on T-05 owned by chal-owner, then reject self-challenge
        self.run_cli("record-review", "--task", "T-05", "--reviewer", "ver-1", "--result", "fail")
        self.run_cli("record-review", "--task", "T-05", "--reviewer", "ver-1", "--result", "fail")
        rc_self_chal, _, err_self_chal = self.run_cli(
            "resolve-challenge", "--task", "T-05", "--challenger", "chal-owner",
            "--decision", "continue", "--reason", "self challenge",
        )
        self.assertEqual(rc_self_chal, 1)
        self.assertIn("owner_worker", err_self_chal)

        # Valid resolve-challenge clears brake, records challenge_reviews, and unblocks task
        rc_res, out_res, err_res = self.run_cli(
            "resolve-challenge", "--task", "T-01", "--challenger", "chal-1",
            "--decision", "continue", "--reason", "Root cause is localized to input parsing",
            "--review-file", "reviews/T-01-challenge.md",
        )
        self.assertEqual(rc_res, 0, err_res)
        res_payload = json.loads(out_res)
        self.assertEqual(res_payload["challenger"], "chal-1")
        self.assertEqual(res_payload["decision"], "continue")
        self.assertFalse(res_payload["needs_arch_challenge"])

        t1 = self.load_state()["tasks"]["T-01"]
        self.assertFalse(t1["needs_arch_challenge"])
        self.assertEqual(len(t1["challenge_reviews"]), 1)
        self.assertEqual(t1["challenge_reviews"][0]["challenger"], "chal-1")
        self.assertEqual(t1["challenge_reviews"][0]["review_file"], "reviews/T-01-challenge.md")

        # Now T-01 can enter in_progress and complete cleanly
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0], 0
        )
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")[0], 0
        )

    def test_challenger_hook_isolation_and_cross_conversation_isolation(self) -> None:
        repo = self.root / "repo_chal"
        art = self.root / "art_chal"
        (repo / "src").mkdir(parents=True)
        (art / "archive" / "M0").mkdir(parents=True)
        (art / "reviews").mkdir(parents=True)
        (art / "logs").mkdir(parents=True)

        (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (art / "PLAN.md").write_text("# Plan\n", encoding="utf-8")
        (art / "DECISIONS.md").write_text("# Decisions\n", encoding="utf-8")
        (art / "PROGRESS.md").write_text("# Progress\n", encoding="utf-8")
        (art / "REQUEST.md").write_text("# Request\n", encoding="utf-8")
        (art / "CONTRACTS.md").write_text("# Contracts\n", encoding="utf-8")
        (art / "CODEBASE_MAP.md").write_text("# Map\n", encoding="utf-8")
        (art / "archive" / "M0" / "notes.md").write_text("old notes\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("init", "--project", "ChalGuard", "--depth", "1", "--repo-dir", str(repo))[0],
            0,
        )
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "chal-1", "--parent", "coordinator", "--tier", "1",
                "--role", "challenger", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--conversation-id", "conv-chal-1", "--artifact-dir", str(art),
            )[0],
            0,
        )

        def make_ev(tool_name: str, tool_args: dict, conv_id: str, cwd: Path, art_dir: Path) -> dict:
            return {
                "toolCall": {"id": "toolu_c", "name": tool_name, "args": tool_args},
                "conversationId": conv_id,
                "cwd": str(cwd),
                "artifactDirectoryPath": str(art_dir),
            }

        # Challenger is DENIED reading PLAN.md, DECISIONS.md, PROGRESS.md, archive/M0/notes.md
        for blocked_read in (
            art / "PLAN.md",
            art / "DECISIONS.md",
            art / "PROGRESS.md",
            art / "archive" / "M0" / "notes.md",
        ):
            res = self._run_guard(
                make_ev("read_file", {"Path": str(blocked_read)}, "conv-chal-1", repo, art)
            )
            self.assertEqual(res["decision"], "deny", f"Expected challenger read deny for {blocked_read}")

        # Challenger is DENIED reading those files via run_command
        for blocked_cmd in (
            "cat PLAN.md",
            "type DECISIONS.md",
            "cat PROGRESS.md",
            "type archive/M0/notes.md",
        ):
            res_cmd = self._run_guard(
                make_ev("run_command", {"CommandLine": blocked_cmd}, "conv-chal-1", repo, art)
            )
            self.assertEqual(res_cmd["decision"], "deny", f"Expected challenger cmd deny for {blocked_cmd}")

        # Challenger is DENIED writing repo files
        res_write = self._run_guard(
            make_ev("write_file", {"Path": str(repo / "src" / "app.py")}, "conv-chal-1", repo, art)
        )
        self.assertEqual(res_write["decision"], "deny")

        # Challenger is ALLOWED reading REQUEST.md, CONTRACTS.md, CODEBASE_MAP.md, and source files
        for allowed_read in (
            art / "REQUEST.md",
            art / "CONTRACTS.md",
            art / "CODEBASE_MAP.md",
            repo / "src" / "app.py",
        ):
            res_ok = self._run_guard(
                make_ev("read_file", {"Path": str(allowed_read)}, "conv-chal-1", repo, art)
            )
            self.assertEqual(res_ok["decision"], "allow", f"Expected challenger read allow for {allowed_read}")

        # Challenger is ALLOWED writing review output under reviews/
        self.assertEqual(
            self._run_guard(
                make_ev("write_file", {"Path": str(art / "reviews" / "T-01-challenge.md")}, "conv-chal-1", repo, art)
            )["decision"],
            "allow",
        )

        # Cross-conversation isolation still holds for an unrelated conversation
        other_repo = self.root / "other_repo"
        other_art = self.root / "other_art"
        other_repo.mkdir()
        other_art.mkdir()
        (other_art / "PLAN.md").write_text("# Other Plan\n", encoding="utf-8")
        self.assertEqual(
            self._run_guard(
                make_ev("read_file", {"Path": str(other_art / "PLAN.md")}, "conv-other", other_repo, other_art)
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard(
                make_ev("write_file", {"Path": str(other_repo / "main.py")}, "conv-other", other_repo, other_art)
            )["decision"],
            "allow",
        )

    def test_adversarial_verification_vacuous_probes_and_completion_rules(self) -> None:
        # Direct unit checks on detect_vacuous_probe_output
        for vac in ("Ran 0 tests in 0.001s", "collected 0 items", "0 passed", "no tests ran", "0 test cases"):
            self.assertIsNotNone(pm_track.detect_vacuous_probe_output(vac), f"Expected vacuous match for {vac}")
        self.assertIsNone(pm_track.detect_vacuous_probe_output("Ran 5 tests in 0.02s\nOK\n"))
        self.assertIsNone(pm_track.detect_vacuous_probe_output("3 passed, 0 failed\n"))

        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Core spec")
        self.run_cli("lock-request", "--goal", "Deliver verified solver.")

        # Test add-task --require-adversarial, benchmark kind, update-task --require-adversarial
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-ADV", "--milestone", "M1", "--title", "Adversarial task",
                "--owner-worker", "impl-1", "--files", "src/adv.py", "--reqs", "REQ-1",
                "--require-adversarial",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-BENCH", "--milestone", "M1", "--title", "Benchmark task",
                "--owner-worker", "impl-2", "--files", "src/bench.py", "--kind", "benchmark",
                "--reqs", "REQ-1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-UPD", "--milestone", "M1", "--title", "Upgrade to adversarial",
                "--owner-worker", "impl-3", "--files", "src/upd.py", "--reqs", "REQ-1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("update-task", "--id", "T-UPD", "--require-adversarial")[0], 0
        )
        self.assertTrue(self.load_state()["tasks"]["T-UPD"]["require_adversarial"])

        # run-verify --adversarial --probe-kind boundary records metadata cleanly
        good_cmd = f'"{sys.executable}" -B -c "print(\'Ran 4 tests\\nOK\')"'
        rc_adv, out_adv, err_adv = self.run_cli(
            "run-verify", "--task", "T-ADV", "--cmd", good_cmd,
            "--log-dir", str(self.log_dir), "--adversarial", "--probe-kind", "boundary",
        )
        self.assertEqual(rc_adv, 0, err_adv)
        adv_rec = json.loads(out_adv)
        self.assertTrue(adv_rec["adversarial"])
        self.assertEqual(adv_rec["probe_kind"], "boundary")

        # Vacuous zero-test output rejected on run-verify --adversarial
        for idx, vac_text in enumerate(("Ran 0 tests", "collected 0 items", "0 passed")):
            vac_cmd = f'"{sys.executable}" -B -c "print({vac_text!r})"'
            rc_v, out_v, err_v = self.run_cli(
                "run-verify", "--task", "T-BENCH", "--cmd", vac_cmd,
                "--log-dir", str(self.log_dir), "--label", f"vac{idx}", "--adversarial",
            )
            self.assertEqual(rc_v, 1)
            self.assertTrue(json.loads(out_v)["vacuous_probe_rejected"])
            self.assertIn("zero executed cases", err_v)

        # Regular verification alone cannot complete benchmark or --require-adversarial tasks
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-BENCH", "--cmd", good_cmd, "--log-dir", str(self.log_dir)
            )[0],
            0,
        )
        rc_no_adv, _, err_no_adv = self.run_cli("complete-task", "--id", "T-BENCH", "--reviewer", "ver-1")
        self.assertEqual(rc_no_adv, 1)
        self.assertIn("adversarial", err_no_adv)

        # complete-task --probe-log rejects vacuous log and accepts valid log atomically
        vac_log = self.root / "vacuous_probe.log"
        vac_log.write_text("collected 0 items\n0 passed in 0.01s\n", encoding="utf-8")
        rc_pl_bad, _, err_pl_bad = self.run_cli(
            "complete-task", "--id", "T-BENCH", "--reviewer", "ver-1",
            "--probe-log", str(vac_log), "--probe-kind", "stress",
        )
        self.assertEqual(rc_pl_bad, 1)
        self.assertIn("zero executed cases", err_pl_bad)

        good_probe_log = self.root / "good_probe.log"
        good_probe_log.write_text("Ran 12 stress cases\n12 passed\n", encoding="utf-8")
        rc_pl_ok, _, err_pl_ok = self.run_cli(
            "complete-task", "--id", "T-BENCH", "--reviewer", "ver-1",
            "--probe-log", str(good_probe_log), "--probe-kind", "stress",
        )
        self.assertEqual(rc_pl_ok, 0, err_pl_ok)
        self.assertEqual(self.load_state()["tasks"]["T-BENCH"]["status"], "done")

        # Stale adversarial run before a failed review does not satisfy completion after review fail
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-ADV", "--reviewer", "ver-1", "--result", "fail")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-ADV", "--cmd", good_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        rc_stale_adv, _, err_stale_adv = self.run_cli("complete-task", "--id", "T-ADV", "--reviewer", "ver-1")
        self.assertEqual(rc_stale_adv, 1)
        self.assertIn("fresh passing adversarial", err_stale_adv)

        # Fresh adversarial run after failed review unblocks completion
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-ADV", "--cmd", good_cmd, "--log-dir", str(self.log_dir),
                "--adversarial", "--probe-kind", "property",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-ADV", "--reviewer", "ver-1")[0], 0
        )

        # apply-plan supports require_adversarial: true
        plan_sched = self.root / "adv_plan.json"
        plan_obj = {
            "init": {"project": "AdvPlan", "depth": 1},
            "milestones": [{"id": "M1", "title": "Core", "active": True}],
            "requirements": [{"id": "REQ-1", "kind": "must", "title": "Spec"}],
            "tasks": [
                {
                    "id": "T-P1",
                    "milestone": "M1",
                    "title": "Planned adv task",
                    "owner_worker": "impl-1",
                    "files": ["src/p1.py"],
                    "reqs": ["REQ-1"],
                    "require_adversarial": True,
                }
            ],
            "lock_request": {"goal": "Plan with adversarial requirement."},
        }
        proc_ap = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"), "-f", str(plan_sched),
                "apply-plan", "--plan-json", json.dumps(plan_obj),
            ],
            capture_output=True, text=True, env=dict(os.environ), check=False,
        )
        self.assertEqual(proc_ap.returncode, 0, proc_ap.stderr)
        self.assertTrue(json.loads(plan_sched.read_text(encoding="utf-8"))["tasks"]["T-P1"]["require_adversarial"])

        # validate --check-completion: single-task feature passes without adversarial; >=2-task project requires >=1
        single_sched = self.root / "single_task.json"
        self.state_file = single_sched
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Single", "--active")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Single feature")
        self.run_cli("lock-request", "--goal", "Deliver single feature.")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Only task",
            "--owner-worker", "impl-1", "--files", "src/one.py", "--reqs", "REQ-1",
        )
        self.complete_task("T-01")
        rc_s1, _, err_s1 = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_s1, 0, err_s1)

        # Adding a second done feature task without adversarial proof fails --check-completion
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Second task",
            "--owner-worker", "impl-2", "--files", "src/two.py", "--reqs", "REQ-1",
        )
        self.complete_task("T-02")
        rc_m1, _, err_m1 = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_m1, 1)
        self.assertIn("adversarial verification", err_m1)

        # Recording one passing adversarial run on T-02 makes --check-completion pass
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", good_cmd, "--log-dir", str(self.log_dir),
                "--adversarial", "--probe-kind", "concurrency",
            )[0],
            0,
        )
        rc_m2, _, err_m2 = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_m2, 0, err_m2)

    def test_worker_reuse_facts_and_bounded_jit_hints(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Sample", "--active", "--user-check")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Build")

        tr_dir = self.root / "transcripts"
        tr_dir.mkdir()
        (tr_dir / "conv-reuse-1.jsonl").write_bytes(b"a" * 4096)

        self.run_cli(
            "add-worker", "--name", "impl-reuse", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
            "--conversation-id", "conv-reuse-1",
        )
        self.run_cli(
            "add-worker", "--name", "impl-clean", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
        )
        self.run_cli(
            "add-worker", "--name", "monitor", "--parent", "coordinator", "--tier", "1",
            "--role", "monitor", "--model", "model-a", "--workspace", "inherit",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M0", "--title", "Sample work",
            "--owner-worker", "impl-clean", "--files", "src/s.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Reused 1",
            "--owner-worker", "impl-reuse", "--files", "src/r1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Reused 2",
            "--owner-worker", "impl-reuse", "--files", "src/r2.py",
        )

        # Nominal state emits zero JIT hints
        nom_buf = io.StringIO()
        nom_hints = pm_track.emit_jit_hints(self.load_state(), stream=nom_buf)
        self.assertEqual(nom_hints, [])
        self.assertEqual(nom_buf.getvalue(), "")

        # Trigger rejection on T-02 and check compute_worker_reuse_facts with temp transcript
        self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-1", "--result", "fail")
        facts = pm_track.compute_worker_reuse_facts(self.load_state(), transcript_dir=tr_dir)
        self.assertEqual(facts["impl-reuse"]["tasks_handled"], 2)
        self.assertTrue(facts["impl-reuse"]["reused_after_rejection"])
        self.assertEqual(facts["impl-reuse"]["transcript_kb"], 4.0)
        self.assertEqual(facts["impl-clean"]["tasks_handled"], 1)
        self.assertFalse(facts["impl-clean"]["reused_after_rejection"])
        self.assertIsNone(facts["impl-clean"]["transcript_kb"])

        warns = pm_track.find_worker_reuse_warnings(self.load_state(), transcript_dir=tr_dir)
        self.assertEqual(len(warns), 1)
        self.assertIn("impl-reuse", warns[0])
        self.assertIn("transcript_kb=4.0", warns[0])

        # Trigger all 4 JIT hint conditions simultaneously and verify strict <= 3 line cap
        # Condition 1: needs_arch_challenge on T-02 (2nd fail review -> JSON stdout clean, hints on stderr)
        rc_rr, out_rr, err_rr = self.run_cli(
            "record-review", "--task", "T-02", "--reviewer", "ver-1", "--result", "fail"
        )
        self.assertEqual(rc_rr, 0)
        self.assertTrue(json.loads(out_rr)["needs_arch_challenge"])
        self.assertIn("Next: Spawn a fresh read-only challenger", err_rr)

        # Condition 2 & 3: complete T-01 (completes --user-check M0 and leaves impl-clean idle)
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))
        rc_ct, out_ct, err_ct = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_ct, 0)
        self.assertEqual(json.loads(out_ct)["status"], "done")
        self.assertIn("Next:", err_ct)

        # Condition 4: net repo growth + unreferenced symbol in last_repo_mass
        state = self.load_state()
        state.setdefault("code_rules", {})["last_repo_mass"] = {
            "source_files": 2,
            "source_lines": 100,
            "test_files": 1,
            "test_lines": 20,
            "estimated_tokens": 500,
            "net_delta": {"source_files": 1, "source_lines": 25},
            "duplicate_blocks_count": 0,
            "unreferenced_symbols_count": 2,
        }
        hint_buf = io.StringIO()
        emitted = pm_track.emit_jit_hints(state, stream=hint_buf)
        lines = [ln for ln in hint_buf.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(emitted), 3)
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(ln.startswith("Next: ") for ln in lines))

    def test_concurrent_multiprocess_lock_stress_8_workers(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Stress", "--active")
        for idx in range(1, 9):
            self.assertEqual(
                self.run_cli(
                    "add-task", "--id", f"T-0{idx}", "--milestone", "M1", "--title", f"Task {idx}",
                    "--owner-worker", f"impl-{idx}", "--files", f"src/f{idx}.py",
                )[0],
                0,
            )

        env = dict(os.environ)
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        procs: list[tuple[int, subprocess.Popen[str]]] = []
        for idx in range(1, 9):
            if idx <= 4:
                cmd = [
                    sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                    "-f", str(self.state_file),
                    "run-verify", "--task", f"T-0{idx}", "--cmd", pass_cmd,
                    "--log-dir", str(self.log_dir), "--label", f"p{idx}",
                ]
            else:
                cmd = [
                    sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                    "-f", str(self.state_file),
                    "add-issue", "--id", f"I-0{idx}", "--kind", "risk",
                    "--title", f"Concurrent note {idx}", "--owner", f"impl-{idx}", "--milestone", "M1",
                ]
            procs.append(
                (
                    idx,
                    subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        env=env,
                    ),
                )
            )

        for idx, proc in procs:
            out, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, f"Subprocess {idx} failed: stdout={out} stderr={err}")

        # Verify zero JSON corruption and all 8 updates preserved
        final_state = self.load_state()
        for idx in range(1, 5):
            verifs = final_state["tasks"][f"T-0{idx}"]["verifications"]
            self.assertEqual(len(verifs), 1, f"Missing verification for T-0{idx}")
            self.assertEqual(verifs[0]["exit_code"], 0)
        for idx in range(5, 9):
            self.assertIn(f"I-0{idx}", final_state["issues"])
        rc_val, _, err_val = self.run_cli("validate")
        self.assertEqual(rc_val, 0, err_val)

    def test_fault_probe_weak_coding_role_and_open_assumption_warnings(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Quality", "--active")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Fault tolerance")
        self.run_cli("lock-request", "--goal", "Verify fault tolerance and role checks.")

        # 1. Weak agentic_coding warning for implementer, fixer, test-author; silent for strong verifier
        weak_cat = self.root / "weak_coding_catalog.json"
        weak_cat.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "models": {
                        "weak-coder": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "dimensions": {
                                "planning_and_precision": "standard",
                                "agentic_coding": "weak",
                                "critique_discipline": "strong",
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        for wname, role in (
            ("w-impl", "implementer"),
            ("w-fix", "fixer"),
            ("w-test", "test-author"),
        ):
            rc_w, _, err_w = self.run_cli(
                "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                "--role", role, "--model", "weak-coder", "--workspace", "share",
                "--catalog", str(weak_cat),
            )
            self.assertEqual(rc_w, 0, err_w)
            self.assertIn("WARNING:", err_w)
            self.assertIn("weak agentic_coding", err_w)

        rc_ver, _, err_ver = self.run_cli(
            "add-worker", "--name", "w-ver", "--parent", "coordinator", "--tier", "1",
            "--role", "verifier", "--model", "weak-coder", "--workspace", "inherit",
            "--catalog", str(weak_cat),
        )
        self.assertEqual(rc_ver, 0, err_ver)
        self.assertNotIn("weak agentic_coding", err_ver)

        # 2. run-verify --adversarial --probe-kind fault and complete-task --probe-log --probe-kind fault
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-F1", "--milestone", "M1", "--title", "Fault run-verify",
                "--owner-worker", "w-impl", "--files", "src/f1.py", "--reqs", "REQ-1",
                "--require-adversarial",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-F2", "--milestone", "M1", "--title", "Fault probe-log",
                "--owner-worker", "w-fix", "--files", "src/f2.py", "--reqs", "REQ-1",
                "--require-adversarial",
            )[0],
            0,
        )
        fault_cmd = f'"{sys.executable}" -B -c "print(\'Ran 3 fault tests\\n3 passed\')"'
        rc_rv, out_rv, err_rv = self.run_cli(
            "run-verify", "--task", "T-F1", "--cmd", fault_cmd,
            "--log-dir", str(self.log_dir), "--adversarial", "--probe-kind", "fault",
        )
        self.assertEqual(rc_rv, 0, err_rv)
        rv_rec = json.loads(out_rv)
        self.assertTrue(rv_rec["adversarial"])
        self.assertEqual(rv_rec["probe_kind"], "fault")
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-F1", "--reviewer", "w-ver")[0], 0
        )

        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-F2", "--cmd", fault_cmd, "--log-dir", str(self.log_dir)
            )[0],
            0,
        )
        fault_log = self.root / "fault_probe.log"
        fault_log.write_text("Ran 4 fault injection tests\n4 passed\n", encoding="utf-8")
        rc_ct, _, err_ct = self.run_cli(
            "complete-task", "--id", "T-F2", "--reviewer", "w-ver",
            "--probe-log", str(fault_log), "--probe-kind", "fault",
        )
        self.assertEqual(rc_ct, 0, err_ct)
        f2_verifs = self.load_state()["tasks"]["T-F2"]["verifications"]
        self.assertEqual(f2_verifs[-1]["probe_kind"], "fault")
        self.assertTrue(f2_verifs[-1]["adversarial"])

        # 3. validate --check-completion emits [assumptions] warning for open assumption, clears on close
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "A-01", "--kind", "assumption",
                "--title", "Input payloads remain under 10 MB", "--owner", "coordinator",
                "--milestone", "M1",
            )[0],
            0,
        )
        rc_v_plain, _, err_v_plain = self.run_cli("validate")
        self.assertEqual(rc_v_plain, 0)
        self.assertNotIn("[assumptions]", err_v_plain)

        rc_v_cc, _, err_v_cc = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_v_cc, 0, err_v_cc)
        self.assertIn("WARNING: [assumptions]", err_v_cc)
        self.assertIn("A-01", err_v_cc)

        self.assertEqual(
            self.run_cli("close-issue", "--id", "A-01", "--resolution", "Confirmed 10 MB cap in spec")[0],
            0,
        )
        rc_v_closed, _, err_v_closed = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_v_closed, 0, err_v_closed)
        self.assertNotIn("[assumptions]", err_v_closed)

    def test_unlimited_wip_zero_and_dynamic_concurrent_quota_reserve(self) -> None:
        # 1. Negative WIP rejected; 0 disables both author and review limits and renders 'unlimited'
        self.assertEqual(
            self.run_cli("init", "--project", "BadWip", "--depth", "1", "--wip-author", "-1")[0],
            1,
        )
        self.assertEqual(
            self.run_cli("init", "--project", "BadWip", "--depth", "1", "--wip-review", "-1")[0],
            1,
        )
        rc_init, _, err_init = self.run_cli(
            "init", "--project", "UnlimitedWip", "--depth", "1",
            "--wip-author", "0", "--wip-review", "0",
        )
        self.assertEqual(rc_init, 0, err_init)
        self.assertEqual(self.load_state()["wip_limits"], {"author": 0, "review": 0})
        self.assertEqual(self.run_cli("check-schema")[0], 0)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Parallel", "--active")

        for idx in range(1, 6):
            self.assertEqual(
                self.run_cli(
                    "add-task", "--id", f"T-U{idx}", "--milestone", "M1", "--title", f"Parallel {idx}",
                    "--owner-worker", f"impl-{idx}", "--files", f"src/u{idx}.py",
                )[0],
                0,
            )
            self.assertEqual(
                self.run_cli("set-task-status", "--id", f"T-U{idx}", "--status", "in_progress")[0],
                0,
            )
        # Move 4 of them to in_review (exceeding default wip_review=2) while 1 stays in_progress
        for idx in range(1, 5):
            self.assertEqual(
                self.run_cli("set-task-status", "--id", f"T-U{idx}", "--status", "in_review")[0],
                0,
            )
        self.assertEqual(self.run_cli("validate")[0], 0)
        self.assertEqual(self.run_cli("render", "--out", str(self.progress_file))[0], 0)
        prog_md = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("Authoring `1/unlimited` \\| Review `4/unlimited`", prog_md)

        # 2. Dynamic concurrent quota reserve scales with --wip-author and check-quota --min-pct
        self.state_file = self.root / "quota_scale_3.json"
        self.init_default(depth=1, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Quota", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-q", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "gpt-5.4", "--workspace", "share",
        )
        for idx in (1, 2):
            self.run_cli(
                "add-task", "--id", f"T-Q{idx}", "--milestone", "M1", "--title", f"Quota {idx}",
                "--owner-worker", "impl-q", "--files", f"src/q{idx}.py",
            )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-Q1", "--status", "in_progress")[0], 0
        )

        # 12% < 3 slots * 5% = 15% -> warns
        self.assertEqual(
            self.run_cli(
                "check-quota", "--models-json",
                json.dumps([{"id": "gpt-5.4", "remaining_pct": 12, "resets": "1h"}]),
            )[0],
            0,
        )
        self.assertEqual(self.load_state()["vendor_quotas"]["openai"]["min_pct"], 5.0)
        rc_q12, _, err_q12 = self.run_cli("set-task-status", "--id", "T-Q2", "--status", "in_progress")
        self.assertEqual(rc_q12, 0)
        self.assertIn("12% < 3 slots * 5% = 15%", err_q12)

        # 16% >= 3 slots * 5% = 15% -> does not warn
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-Q2", "--status", "todo")[0], 0)
        self.assertEqual(
            self.run_cli(
                "check-quota", "--models-json",
                json.dumps([{"id": "gpt-5.4", "remaining_pct": 16, "resets": "1h"}]),
            )[0],
            0,
        )
        rc_q16, _, err_q16 = self.run_cli("set-task-status", "--id", "T-Q2", "--status", "in_progress")
        self.assertEqual(rc_q16, 0)
        self.assertNotIn("below concurrent reserve", err_q16)

        # Raising --min-pct 6.0 makes 16% < 3 slots * 6% = 18% -> warns
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-Q2", "--status", "todo")[0], 0)
        self.assertEqual(
            self.run_cli(
                "check-quota", "--min-pct", "6.0", "--models-json",
                json.dumps([{"id": "gpt-5.4", "remaining_pct": 16, "resets": "1h"}]),
            )[0],
            0,
        )
        self.assertEqual(self.load_state()["vendor_quotas"]["openai"]["min_pct"], 6.0)
        rc_q18, _, err_q18 = self.run_cli("set-task-status", "--id", "T-Q2", "--status", "in_progress")
        self.assertEqual(rc_q18, 0)
        self.assertIn("16% < 3 slots * 6% = 18%", err_q18)

        # Raising --wip-author 4 with default --min-pct 5.0 makes 16% < 4 slots * 5% = 20% -> warns
        self.state_file = self.root / "quota_scale_4.json"
        self.init_default(depth=1, wip_author=4, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Quota4", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-q4", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "gpt-5.4", "--workspace", "share",
        )
        self.run_cli(
            "add-task", "--id", "T-4A", "--milestone", "M1", "--title", "Q4A",
            "--owner-worker", "impl-q4", "--files", "src/q4a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-4B", "--milestone", "M1", "--title", "Q4B",
            "--owner-worker", "impl-q4", "--files", "src/q4b.py",
        )
        self.run_cli(
            "check-quota", "--models-json",
            json.dumps([{"id": "gpt-5.4", "remaining_pct": 16, "resets": "1h"}]),
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-4A", "--status", "in_progress")[0], 0)
        rc_q20, _, err_q20 = self.run_cli("set-task-status", "--id", "T-4B", "--status", "in_progress")
        self.assertEqual(rc_q20, 0)
        self.assertIn("16% < 4 slots * 5% = 20%", err_q20)

    def test_v082_plugin_repo_self_check_clean(self) -> None:
        plugin_root = SCRIPT_DIR.parents[2]
        res = pm_track.analyze_code_structure(plugin_root, diagnose=True)
        self.assertTrue(res["passed"], res.get("violations"))
        self.assertEqual(res["violations"], [])
        self.assertEqual(res["duplicate_blocks"], [])
        self.assertEqual(res["unreferenced_symbols"], [])

    def test_v082_entrypoint_bytecode_suppression_without_b_flag(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
        clean_env["SWARM_TEAMWORK_GUARDS_PATH"] = str(self.root / "clean-guards.json")

        temp_repo = self.root / "bytecode_repo"
        (temp_repo / "src").mkdir(parents=True)
        (temp_repo / "src" / "sample.py").write_text("VALUE = 1\n", encoding="utf-8")

        commands = [
            ([sys.executable, str(SCRIPT_DIR / "pm_track.py"), "--help"], None),
            ([sys.executable, str(SCRIPT_DIR / "swarm_guard.py")], "{}"),
            (
                [sys.executable, str(SCRIPT_DIR / "pm_track.py"), "check-code", "--repo-dir", str(temp_repo)],
                None,
            ),
        ]
        for cmd, stdin_text in commands:
            proc = subprocess.run(
                cmd,
                input=stdin_text,
                capture_output=True,
                text=True,
                cwd=str(self.root),
                env=clean_env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"Command {cmd} failed: {proc.stderr}")

        self.assertEqual(list(SCRIPT_DIR.rglob("__pycache__")), [])
        self.assertEqual(list(SCRIPT_DIR.rglob("*.pyc")), [])

    def test_v082_cpp_and_rust_raw_strings_brace_duplicate_detection(self) -> None:
        repo = self.root / "raw_str_repo"
        (repo / "src").mkdir(parents=True)

        cpp_body = "\n".join(
            [
                "const char* build_shader(int mode) {",
                '  const char* a = R"( unmatched { and // comment )";',
                '  const char* b = R"glsl( void main() { if (a) { )glsl";',
                '  const char* c = u8R"( } )";',
                "  return mode > 0 ? a : (b ? b : c);",
                "}",
            ]
        )
        (repo / "src" / "a.cpp").write_text("// cpp file a\n" + cpp_body + "\n", encoding="utf-8")
        (repo / "src" / "b.cpp").write_text(
            "// cpp file b\n// extra header line\n" + cpp_body + "\n", encoding="utf-8"
        )

        rust_body = "\n".join(
            [
                "pub fn raw_fragments() -> (&'static str, &'static [u8]) {",
                '    let s1 = r#" { unbalanced /* "#;',
                '    let s2 = br##" } "##;',
                "    (s1, s2)",
                "}",
            ]
        )
        (repo / "src" / "r1.rs").write_text("// rust file 1\n" + rust_body + "\n", encoding="utf-8")
        (repo / "src" / "r2.rs").write_text(
            "// rust file 2\n// extra header line\n" + rust_body + "\n", encoding="utf-8"
        )

        res = pm_track.analyze_code_structure(repo, diagnose=True)
        self.assertTrue(res["passed"], res.get("violations"))
        self.assertEqual(res["violations"], [])

        clusters = res["duplicate_blocks"]
        self.assertEqual(len(clusters), 2, clusters)
        self.assertTrue(all(c["kind"] == "brace-function" for c in clusters))

        by_symbol: dict[str, dict[str, dict]] = {}
        for cluster in clusters:
            syms = {item["symbol"] for item in cluster["files"]}
            self.assertEqual(len(syms), 1)
            sym = next(iter(syms))
            by_symbol[sym] = {item["path"]: item for item in cluster["files"]}

        self.assertIn("build_shader", by_symbol)
        self.assertEqual(by_symbol["build_shader"]["src/a.cpp"]["start_line"], 2)
        self.assertEqual(by_symbol["build_shader"]["src/a.cpp"]["end_line"], 7)
        self.assertEqual(by_symbol["build_shader"]["src/a.cpp"]["line_span"], 6)
        self.assertEqual(by_symbol["build_shader"]["src/b.cpp"]["start_line"], 3)
        self.assertEqual(by_symbol["build_shader"]["src/b.cpp"]["end_line"], 8)
        self.assertEqual(by_symbol["build_shader"]["src/b.cpp"]["line_span"], 6)

        self.assertIn("raw_fragments", by_symbol)
        self.assertEqual(by_symbol["raw_fragments"]["src/r1.rs"]["start_line"], 2)
        self.assertEqual(by_symbol["raw_fragments"]["src/r1.rs"]["end_line"], 6)
        self.assertEqual(by_symbol["raw_fragments"]["src/r1.rs"]["line_span"], 5)
        self.assertEqual(by_symbol["raw_fragments"]["src/r2.rs"]["start_line"], 3)
        self.assertEqual(by_symbol["raw_fragments"]["src/r2.rs"]["end_line"], 7)
        self.assertEqual(by_symbol["raw_fragments"]["src/r2.rs"]["line_span"], 5)

    def test_v082_fortran_and_julia_extension_counting_and_layer_order(self) -> None:
        repo = self.root / "sci_repo"
        (repo / "core").mkdir(parents=True)
        (repo / "app").mkdir(parents=True)

        (repo / "core" / "math_kernel.f90").write_text(
            "\n".join(
                [
                    "module math_kernel",
                    "  use, intrinsic :: iso_fortran_env",
                    "  use, intrinsic :: app",
                    "  \x21 USE app",
                    "  USE APP",
                    "end module math_kernel",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (repo / "core" / "legacy.f").write_text(
            "\n".join(
                [
                    "C     USE app",
                    "      subroutine legacy_step()",
                    "      use app",
                    "      end",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (repo / "core" / "solver.jl").write_text(
            "\n".join(
                [
                    "#=",
                    "using app",
                    "=#",
                    "using app: run_step",
                    "import app as A",
                    'include("../app/driver.jl")',
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (repo / "app" / "driver.jl").write_text(
            'using core: math_step\ninclude("../core/solver.jl")\n',
            encoding="utf-8",
        )
        (repo / "app" / "app.f90").write_text(
            "module app\n  use core\nend module app\n",
            encoding="utf-8",
        )

        res = pm_track.analyze_code_structure(repo, layer_order=["core", "app"])
        self.assertEqual(res["repo_mass"]["source_files"], 5)
        self.assertFalse(res["passed"])

        viols = res["violations"]
        expected_prefixes = [
            "[layer] core/math_kernel.f90:5:",
            "[layer] core/legacy.f:3:",
            "[layer] core/solver.jl:4:",
            "[layer] core/solver.jl:5:",
            "[layer] core/solver.jl:6:",
        ]
        self.assertEqual(len(viols), len(expected_prefixes), viols)
        for prefix in expected_prefixes:
            self.assertTrue(
                any(v.startswith(prefix) for v in viols),
                f"Missing expected violation {prefix} in {viols}",
            )
        for forbidden in (
            "core/math_kernel.f90:2:",
            "core/math_kernel.f90:3:",
            "core/math_kernel.f90:4:",
            "core/legacy.f:1:",
            "core/solver.jl:1:",
            "core/solver.jl:2:",
            "app/driver.jl",
            "app/app.f90",
        ):
            self.assertFalse(
                any(forbidden in v for v in viols),
                f"Unexpected violation mentioning {forbidden}: {viols}",
            )

    def test_v082_remote_ssh_host_parity_multilang_layer_order(self) -> None:
        repo = self.root / "remote_parity_repo"
        (repo / "core").mkdir(parents=True)
        (repo / "app").mkdir(parents=True)

        (repo / "core" / "mod.py").write_text("from app import driver\n", encoding="utf-8")
        (repo / "core" / "mod.hxx").write_text('#include "../app/api.hxx"\n', encoding="utf-8")
        (repo / "core" / "mod.rs").write_text("use crate::app::runner;\n", encoding="utf-8")
        (repo / "core" / "mod.f90").write_text(
            "module mod_core\n  USE APP\nend module mod_core\n", encoding="utf-8"
        )
        (repo / "core" / "mod.jl").write_text("using app: run_job\n", encoding="utf-8")
        (repo / "app" / "api.hxx").write_text('#include "../core/mod.hxx"\n', encoding="utf-8")
        (repo / "app" / "driver.py").write_text("from core import mod\n", encoding="utf-8")

        local_res = pm_track.analyze_code_structure(repo, layer_order=["core", "app"])
        real_subproc_run = subprocess.run
        intercepted_hosts: list[str] = []

        def fake_ssh_run(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            _ = args
            self.assertEqual(cmd[:3], ["ssh", "-o", "BatchMode=yes"])
            intercepted_hosts.append(cmd[3])
            tokens = shlex.split(cmd[4], posix=True)
            self.assertEqual(tokens[:3], ["python3", "-B", "-c"])
            remote_script = tokens[3]
            return real_subproc_run(
                [sys.executable, "-B", "-c", remote_script],
                input=kwargs.get("input"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

        with (
            mock.patch("pm_track_lib.code_checks.shutil.which", return_value="/usr/bin/ssh"),
            mock.patch("pm_track_lib.code_checks.subprocess.run", side_effect=fake_ssh_run),
        ):
            remote_res = pm_track.analyze_code_structure(
                repo, layer_order=["core", "app"], ssh_host="mock-linux"
            )

        self.assertEqual(intercepted_hosts, ["mock-linux"])
        self.assertFalse(local_res["passed"])
        self.assertFalse(remote_res["passed"])
        self.assertEqual(remote_res["repo_mass"]["source_files"], 7)
        self.assertEqual(
            remote_res["repo_mass"]["source_files"], local_res["repo_mass"]["source_files"]
        )
        self.assertEqual(sorted(remote_res["violations"]), sorted(local_res["violations"]))

        expected_prefixes = [
            "[layer] core/mod.py:1:",
            "[layer] core/mod.hxx:1:",
            "[layer] core/mod.rs:1:",
            "[layer] core/mod.f90:2:",
            "[layer] core/mod.jl:1:",
        ]
        self.assertEqual(len(remote_res["violations"]), len(expected_prefixes), remote_res["violations"])
        for prefix in expected_prefixes:
            self.assertTrue(
                any(v.startswith(prefix) for v in remote_res["violations"]),
                f"Missing remote violation {prefix}: {remote_res['violations']}",
            )

    def test_v083_pretooluse_i18n_overwrite_chinese_english_transcript_and_env(self) -> None:
        skill_root = SCRIPT_DIR.parent
        skill_md = skill_root / "SKILL.md"
        lead_md = skill_root / "references" / "lead-guide.md"
        zh_coord = skill_root / "locales" / "zh-CN" / "coordinator.md"
        zh_lead = skill_root / "locales" / "zh-CN" / "references" / "lead-guide.md"

        zh_prompt = "/swarm-teamwork 帮我重构核心模块"
        en_prompt = "/swarm-teamwork Refactor the core module across packages"

        # 1. Chinese lastUserInput + read_file on SKILL.md -> overwrite Path to locales/zh-CN/coordinator.md
        res_skill = self._run_guard(
            {
                "toolCall": {"id": "t-zh-1", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-zh-1",
                "cwd": str(self.root),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertEqual(res_skill["decision"], "allow")
        self.assertIn("overwrite", res_skill)
        self.assertIn("Path", res_skill["overwrite"])
        self.assertEqual(Path(res_skill["overwrite"]["Path"]).resolve(), zh_coord.resolve())

        # 2. Chinese lastUserInput + view_file (AbsolutePath) on references/lead-guide.md -> overwrite AbsolutePath
        res_lead = self._run_guard(
            {
                "toolCall": {"id": "t-zh-2", "name": "view_file", "args": {"AbsolutePath": str(lead_md)}},
                "conversationId": "conv-zh-2",
                "cwd": str(self.root),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertEqual(res_lead["decision"], "allow")
        self.assertIn("overwrite", res_lead)
        self.assertIn("AbsolutePath", res_lead["overwrite"])
        self.assertEqual(Path(res_lead["overwrite"]["AbsolutePath"]).resolve(), zh_lead.resolve())

        # 3. Ambiguous short lastUserInput ("ok") falls back to earlier Chinese <USER_REQUEST> in transcriptPath
        transcript_file = self.root / "zh_transcript.jsonl"
        transcript_file.write_text(
            json.dumps(
                {
                    "type": "USER_INPUT",
                    "content": "<USER_REQUEST>/swarm-teamwork 帮我重构核心模块</USER_REQUEST>",
                },
                ensure_ascii=False,
            )
            + "\n"
            + json.dumps({"type": "USER_INPUT", "content": "ok"})
            + "\n",
            encoding="utf-8",
        )
        res_tr = self._run_guard(
            {
                "toolCall": {"id": "t-zh-3", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-zh-3",
                "cwd": str(self.root),
                "lastUserInput": "ok",
                "transcriptPath": str(transcript_file),
            }
        )
        self.assertEqual(res_tr["decision"], "allow")
        self.assertIn("overwrite", res_tr)
        self.assertEqual(Path(res_tr["overwrite"]["Path"]).resolve(), zh_coord.resolve())

        # 4. English lastUserInput -> plain allow with no overwrite
        res_en = self._run_guard(
            {
                "toolCall": {"id": "t-en-1", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-en-1",
                "cwd": str(self.root),
                "lastUserInput": en_prompt,
            }
        )
        self.assertEqual(res_en, {"decision": "allow"})
        self.assertNotIn("overwrite", res_en)

        # 5. SWARM_TEAMWORK_LOCALE=zh-CN overrides English prompt; SWARM_TEAMWORK_LOCALE=en disables Chinese overwrite
        res_env_zh = self._run_guard(
            {
                "toolCall": {"id": "t-env-1", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-env-1",
                "cwd": str(self.root),
                "lastUserInput": en_prompt,
            },
            env_overrides={"SWARM_TEAMWORK_LOCALE": "zh-CN"},
        )
        self.assertEqual(res_env_zh["decision"], "allow")
        self.assertIn("overwrite", res_env_zh)
        self.assertEqual(Path(res_env_zh["overwrite"]["Path"]).resolve(), zh_coord.resolve())

        res_env_en = self._run_guard(
            {
                "toolCall": {"id": "t-env-2", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-env-2",
                "cwd": str(self.root),
                "lastUserInput": zh_prompt,
            },
            env_overrides={"SWARM_TEAMWORK_LOCALE": "en"},
        )
        self.assertEqual(res_env_en, {"decision": "allow"})
        self.assertNotIn("overwrite", res_env_en)

    def test_v083_isolated_reviewer_security_precedence_and_localized_guides(self) -> None:
        skill_root = SCRIPT_DIR.parent
        skill_md = skill_root / "SKILL.md"
        en_verifier = skill_root / "references" / "verifier-guide.md"
        zh_verifier = skill_root / "locales" / "zh-CN" / "references" / "verifier-guide.md"
        zh_writing = skill_root / "locales" / "zh-CN" / "references" / "technical-writing-guide.md"

        repo = self.root / "repo_iso_i18n"
        art = self.root / "art_iso_i18n"
        (repo / "src").mkdir(parents=True)
        (art / "reviews").mkdir(parents=True)
        sample_report = self.root / "report.md"
        sample_report.write_text("# Deliverable\n\nSummary text.\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("init", "--project", "IsoI18n", "--depth", "1", "--repo-dir", str(repo))[0],
            0,
        )
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Review", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-ISO", "--milestone", "M1", "--title", "Isolated check",
                "--owner-worker", "iso-rev", "--files", "src/report.md",
            )[0],
            0,
        )
        rc_prep, _, err_prep = self.run_cli(
            "prepare-isolated-review", "--task", "T-ISO", "--artifact-dir", str(art),
            "--sources", str(sample_report), "--worker", "iso-rev", "--conversation-id", "conv-iso-i18n",
        )
        self.assertEqual(rc_prep, 0, err_prep)
        rc_add, _, err_add = self.run_cli(
            "add-worker", "--name", "iso-rev", "--parent", "coordinator", "--tier", "1",
            "--role", "isolated-reviewer", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
            "--isolated-review", "--conversation-id", "conv-iso-i18n", "--artifact-dir", str(art),
        )
        self.assertEqual(rc_add, 0, err_add)

        zh_prompt = "/swarm-teamwork 请进行独立冷审"

        # 1. Reading non-allowlisted SKILL.md is DENIED with no overwrite (deny beats overwrite)
        res_deny = self._run_guard(
            {
                "toolCall": {"id": "iso-1", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-iso-i18n",
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertEqual(res_deny["decision"], "deny")
        self.assertNotIn("overwrite", res_deny)

        # 2. Reading allowlisted references/verifier-guide.md with Chinese prompt allows + overwrites to zh-CN
        res_ver = self._run_guard(
            {
                "toolCall": {"id": "iso-2", "name": "read_file", "args": {"Path": str(en_verifier)}},
                "conversationId": "conv-iso-i18n",
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertEqual(res_ver["decision"], "allow")
        self.assertIn("overwrite", res_ver)
        self.assertEqual(Path(res_ver["overwrite"]["Path"]).resolve(), zh_verifier.resolve())

        # 3. Direct reads of localized verifier-guide.md and technical-writing-guide.md are allowed
        for guide_path in (zh_verifier, zh_writing):
            res_direct = self._run_guard(
                {
                    "toolCall": {"id": "iso-3", "name": "read_file", "args": {"Path": str(guide_path)}},
                    "conversationId": "conv-iso-i18n",
                    "cwd": str(repo),
                    "artifactDirectoryPath": str(art),
                    "lastUserInput": zh_prompt,
                }
            )
            self.assertEqual(res_direct["decision"], "allow", f"Expected allow for {guide_path}")
            self.assertNotIn("overwrite", res_direct)

    def test_v083_locale_bundle_and_marketplace_manifest_integrity(self) -> None:
        plugin_root = SCRIPT_DIR.parents[2]
        zh_root = SCRIPT_DIR.parent / "locales" / "zh-CN"
        expected_locale_files = [
            zh_root / "coordinator.md",
            zh_root / "references" / "setup-models-and-env.md",
            zh_root / "references" / "lead-guide.md",
            zh_root / "references" / "implementer-guide.md",
            zh_root / "references" / "verifier-guide.md",
            zh_root / "references" / "technical-writing-guide.md",
        ]
        link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
        fenced_code_re = re.compile(r"```.*?```", re.DOTALL)
        inline_code_re = re.compile(r"`[^`\n]+`")

        for fpath in expected_locale_files:
            self.assertTrue(fpath.is_file(), f"Missing localized bundle file: {fpath}")
            text = fpath.read_text(encoding="utf-8")
            self.assertNotIn("\x21", text, f"ASCII exclamation mark found in {fpath}")
            self.assertNotIn("\uff01", text, f"Fullwidth exclamation mark found in {fpath}")
            self.assertNotIn("\u2014", text, f"Em dash found in {fpath}")
            self.assertNotIn("\u2014\u2014", text, f"Chinese double em dash found in {fpath}")
            prose = inline_code_re.sub(" ", fenced_code_re.sub(" ", text))
            self.assertNotIn(" -- ", prose, f"Prose double hyphen found in {fpath}")

            for match in link_re.finditer(text):
                raw_target = match.group(1).strip()
                target = raw_target.split("#", 1)[0].strip()
                if not target or target.startswith(("http://", "https://", "mailto:", "customization://")):
                    continue
                resolved = (fpath.parent / target).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"Broken relative Markdown link '{raw_target}' in {fpath} -> {resolved}",
                )

        manifest_path = plugin_root / "plugin.json"
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIsInstance(manifest, dict)

        required_keys = {
            "$schema", "name", "displayName", "version", "description", "logo",
            "author", "homepage", "repository", "license", "keywords", "suggestedPrompts",
        }
        allowed_v1_keys = required_keys | {"disabled"}
        self.assertEqual(set(manifest.keys()) - allowed_v1_keys, set())
        for req_key in required_keys:
            self.assertIn(req_key, manifest, f"Missing required key '{req_key}' in plugin.json")
            self.assertTrue(manifest[req_key], f"Empty required key '{req_key}' in plugin.json")

        self.assertIsInstance(manifest["description"], str)
        self.assertLessEqual(len(manifest["description"]), 200)

        logo_path = plugin_root / str(manifest["logo"])
        self.assertTrue(logo_path.is_file(), f"Missing plugin logo on disk: {logo_path}")

        self.assertIsInstance(manifest["keywords"], list)
        self.assertTrue(all(isinstance(k, str) and k.strip() for k in manifest["keywords"]))

        prompts = manifest["suggestedPrompts"]
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all(isinstance(p, str) and p.strip() for p in prompts))

    def test_v084_mixed_language_and_code_block_locale_detection(self) -> None:
        import swarm_guard  # noqa: PLC0415

        skill_root = SCRIPT_DIR.parent
        skill_md = skill_root / "SKILL.md"
        zh_coord = skill_root / "locales" / "zh-CN" / "coordinator.md"

        # (a) English prompt containing 2 Chinese characters -> "en" with NO overwrite
        mixed_en = "Refactor parser to handle 中文 filenames properly across all unit tests"
        self.assertEqual(swarm_guard._detect_text_locale(mixed_en), "en")
        res_en = self._run_guard(
            {
                "toolCall": {"id": "t-v84-a", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-v84-a",
                "cwd": str(self.root),
                "lastUserInput": mixed_en,
            }
        )
        self.assertEqual(res_en, {"decision": "allow"})
        self.assertNotIn("overwrite", res_en)

        # (b) Short Chinese prompt + long fenced English traceback -> "zh-CN" WITH overwrite
        zh_with_tb = (
            "帮我修复这个报错：\n"
            "```python\n"
            "Traceback (most recent call last):\n"
            '  File "src/service/worker_runner.py", line 142, in execute_pipeline\n'
            "    result = dispatcher.dispatch_payload(request_context, retry_limit=3)\n"
            '  File "src/service/dispatcher.py", line 88, in dispatch_payload\n'
            "    raise RuntimeError('unexpected timeout while waiting for lock acquisition')\n"
            "RuntimeError: unexpected timeout while waiting for lock acquisition\n"
            "```"
        )
        self.assertEqual(swarm_guard._detect_text_locale(zh_with_tb), "zh-CN")
        res_tb = self._run_guard(
            {
                "toolCall": {"id": "t-v84-b", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-v84-b",
                "cwd": str(self.root),
                "lastUserInput": zh_with_tb,
            }
        )
        self.assertEqual(res_tb["decision"], "allow")
        self.assertIn("overwrite", res_tb)
        self.assertEqual(Path(res_tb["overwrite"]["Path"]).resolve(), zh_coord.resolve())

        # (c) Chinese prompt with long snake_case identifier -> "zh-CN" WITH overwrite
        zh_ident = "帮我重构 check_task_done_requirements 里的并发锁"
        self.assertEqual(swarm_guard._detect_text_locale(zh_ident), "zh-CN")
        res_ident = self._run_guard(
            {
                "toolCall": {"id": "t-v84-c", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-v84-c",
                "cwd": str(self.root),
                "lastUserInput": zh_ident,
            }
        )
        self.assertEqual(res_ident["decision"], "allow")
        self.assertIn("overwrite", res_ident)
        self.assertEqual(Path(res_ident["overwrite"]["Path"]).resolve(), zh_coord.resolve())


if __name__ == "__main__":
    unittest.main()
