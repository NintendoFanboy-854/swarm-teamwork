#!/usr/bin/env python3
"""Unit tests for code structure checks, diagnostics, and multi-language layer rules."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest import mock

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import pm_track  # noqa: E402
from tests.helpers import PMTrackTestBase, SCRIPT_DIR, init_git_repo, run_git  # noqa: E402


class TestCodeChecks(PMTrackTestBase):
    """Tests for check-code rules, diagnostics, multi-language scanning, and snapshot VCS."""

    def test_init_default_code_rules_and_rejects_removed_flags(self) -> None:
        # init persists layer_order in code_rules without removed line-limit fields or profile
        code, _, err = self.run_cli(
            "init", "--project", "RulesApp", "--depth", "1",
            "--layer-order", "storage,service,cli",
        )
        self.assertEqual(code, 0, err)
        state = self.load_state()
        self.assertEqual(state["schema_version"], 4)
        self.assertNotIn("profile", state)
        self.assertNotIn("code_baseline", state)
        self.assertEqual(
            state["code_rules"],
            {
                "layer_order": ["storage", "service", "cli"],
            },
        )

        # Obsolete --profile and removed line-limit flags are rejected on init
        for bad_init_args in (
            ("init", "--project", "CustomApp", "--depth", "1", "--profile", "Interface Stubs First"),
            ("init", "--project", "CustomApp", "--depth", "1", "--max-source-lines", "800"),
            ("init", "--project", "CustomApp", "--depth", "1", "--max-test-lines", "1600"),
        ):
            code_bad, _, _ = self.run_cli(*bad_init_args)
            self.assertNotEqual(code_bad, 0, f"Expected rejection for {bad_init_args}")

        # Removed flags are rejected on run-verify and check-code
        for bad_cmd_args in (
            ("run-verify", "--task", "T-01", "--max-source-lines", "800"),
            ("run-verify", "--task", "T-01", "--max-test-lines", "1600"),
            ("check-code", "--max-source-lines", "800"),
            ("check-code", "--max-test-lines", "1600"),
            ("check-code", "--save-rules"),
            ("check-code", "--allow-duplicates"),
        ):
            code_bad, _, _ = self.run_cli(*bad_cmd_args)
            self.assertNotEqual(code_bad, 0, f"Expected rejection for {bad_cmd_args}")

        # apply-plan rejects obsolete init.max_source_lines and init.max_test_lines
        for bad_key in ("max_source_lines", "max_test_lines"):
            plan_sched = self.root / f"plan_{bad_key}.json"
            plan_obj = {
                "init": {"project": "ObsPlan", "depth": 1, bad_key: 800},
            }
            proc = subprocess.run(
                [
                    sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                    "-f", str(plan_sched), "apply-plan", "--plan-json", json.dumps(plan_obj),
                ],
                capture_output=True, text=True, env=dict(os.environ), check=False,
            )
            self.assertNotEqual(proc.returncode, 0, f"Expected apply-plan rejection for init.{bad_key}")
            self.assertIn(f"init.{bad_key}", proc.stderr)

    def test_check_code_baseline_and_layer_order_persistence(self) -> None:
        code_init, _, err_init = self.run_cli("init", "--project", "BaselineApp", "--depth", "1")
        self.assertEqual(code_init, 0, err_init)

        repo = self.root / "repo_baseline"
        (repo / "src").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        lower_src = repo / "src" / "lower.py"
        upper_src = repo / "src" / "upper.py"
        test_file = repo / "tests" / "test_app.py"
        lower_src.write_text("\n".join(f"x_{i} = {i}" for i in range(25)) + "\n", encoding="utf-8")
        upper_src.write_text("from . import lower\nVAL = lower.x_0\n", encoding="utf-8")
        test_file.write_text("\n".join(f"t_{i} = {i}" for i in range(35)) + "\n", encoding="utf-8")

        rep1 = self.root / "rep_save.json"
        # --layer-order + --save-baseline persists code_rules.layer_order and repo_baseline cleanly
        code_save, out_save, err_save = self.run_cli(
            "check-code", "--repo-dir", str(repo),
            "--layer-order", "lower,upper", "--save-baseline",
            "--report-out", str(rep1),
        )
        self.assertEqual(code_save, 0, err_save)
        self.assertLessEqual(len(out_save.splitlines()), 25)
        self.assertIn("[check-code] PASSED", out_save)
        self.assertIn("Saved: baseline", out_save)
        res_save = json.loads(rep1.read_text(encoding="utf-8"))
        self.assertTrue(res_save["passed"])
        self.assertTrue(res_save["baseline_saved"])
        self.assertEqual(res_save["layer_order"], ["lower", "upper"])
        self.assertNotIn("max_source_lines", res_save)
        self.assertNotIn("max_test_lines", res_save)
        self.assertNotIn("rules_saved", res_save)

        state = self.load_state()
        self.assertNotIn("code_baseline", state)
        self.assertEqual(state["code_rules"]["layer_order"], ["lower", "upper"])
        self.assertNotIn("max_source_lines", state["code_rules"])
        self.assertNotIn("max_test_lines", state["code_rules"])
        repo_base = state["code_rules"]["repo_baseline"]
        self.assertEqual(repo_base["source_files"], 2)
        self.assertEqual(repo_base["source_lines"], 27)
        self.assertEqual(repo_base["test_files"], 1)
        self.assertEqual(repo_base["test_lines"], 35)
        self.assertIn("saved_at", repo_base)

        # Persisted layer_order is reused on subsequent check-code calls and flags upward imports
        lower_src.write_text(
            "from . import upper\n" + "\n".join(f"x_{i} = {i}" for i in range(25)) + "\n",
            encoding="utf-8",
        )
        rep2 = self.root / "rep_layer_fail.json"
        code_layer_fail, out_layer_fail, _ = self.run_cli(
            "check-code", "--repo-dir", str(repo), "--report-out", str(rep2)
        )
        self.assertEqual(code_layer_fail, 1)
        self.assertLessEqual(len(out_layer_fail.splitlines()), 25)
        res_layer_fail = json.loads(rep2.read_text(encoding="utf-8"))
        self.assertFalse(res_layer_fail["passed"])
        self.assertTrue(any("[layer] src/lower.py:1:" in v for v in res_layer_fail["violations"]))

        # Removing upward import and growing file lines passes exit 0 with net delta metrics
        lower_src.write_text("\n".join(f"x_{i} = {i}" for i in range(30)) + "\n", encoding="utf-8")
        rep3 = self.root / "rep_grow_ok.json"
        code_grow, out_grow, err_grow = self.run_cli(
            "check-code", "--repo-dir", str(repo), "--report-out", str(rep3)
        )
        self.assertEqual(code_grow, 0, err_grow)
        self.assertLessEqual(len(out_grow.splitlines()), 25)
        self.assertIn("[check-code] PASSED", out_grow)
        self.assertIn("source_lines=+5", out_grow)
        res_grow = json.loads(rep3.read_text(encoding="utf-8"))
        self.assertTrue(res_grow["passed"])
        self.assertEqual(res_grow["net_delta"]["source_lines"], 5)

    def test_check_code_layer_order_multi_language(self) -> None:
        repo = self.root / "repo_layers"
        (repo / "py_pkg").mkdir(parents=True)
        (repo / "cpp" / "lower").mkdir(parents=True)
        (repo / "cpp" / "upper").mkdir(parents=True)
        (repo / "web" / "lower").mkdir(parents=True)
        (repo / "web" / "upper").mkdir(parents=True)
        (repo / "rust" / "lower").mkdir(parents=True)
        (repo / "rust" / "upper").mkdir(parents=True)

        # Upward imports (upper -> lower) and commented lines must pass in all four languages
        (repo / "py_pkg" / "lower.py").write_text("def base_fn():\n    return 1\n", encoding="utf-8")
        (repo / "py_pkg" / "upper.py").write_text("from .lower import base_fn\n", encoding="utf-8")
        (repo / "cpp" / "lower" / "l.h").write_text(
            '// #include "upper/x.h"\nint low_fn(void);\n', encoding="utf-8"
        )
        (repo / "cpp" / "upper" / "u.cpp").write_text('#include "../lower/l.h"\n', encoding="utf-8")
        (repo / "web" / "lower" / "l.ts").write_text(
            "/* import { z } from '../upper/x'; */\nexport const v = 1;\n", encoding="utf-8"
        )
        (repo / "web" / "upper" / "u.ts").write_text("import { v } from '../lower/l';\n", encoding="utf-8")
        (repo / "rust" / "lower" / "mod.rs").write_text("pub fn low() {}\n", encoding="utf-8")
        (repo / "rust" / "upper" / "mod.rs").write_text("use crate::lower::low;\n", encoding="utf-8")

        rep_ok = self.root / "layers_ok.json"
        code_ok, out_ok, err_ok = self.run_cli(
            "check-code", "--repo-dir", str(repo), "--layer-order", "lower,upper",
            "--report-out", str(rep_ok),
        )
        self.assertEqual(code_ok, 0, err_ok)
        self.assertLessEqual(len(out_ok.splitlines()), 25)
        res_ok = json.loads(rep_ok.read_text(encoding="utf-8"))
        self.assertTrue(res_ok["passed"])
        self.assertEqual(res_ok["violations"], [])

        # Inject reverse imports (lower -> upper) in Python, C/C++, JS/TS, and Rust
        (repo / "py_pkg" / "lower.py").write_text("from .upper import top_fn\n", encoding="utf-8")
        (repo / "cpp" / "lower" / "l.cpp").write_text('#include "upper/x.h"\n', encoding="utf-8")
        (repo / "web" / "lower" / "l.ts").write_text("import { y } from '../upper/x';\n", encoding="utf-8")
        (repo / "rust" / "lower" / "mod.rs").write_text("use crate::upper::x;\n", encoding="utf-8")

        rep_bad = self.root / "layers_bad.json"
        code_bad, out_bad, _ = self.run_cli(
            "check-code", "--repo-dir", str(repo), "--layer-order", "lower,upper",
            "--report-out", str(rep_bad),
        )
        self.assertEqual(code_bad, 1)
        self.assertLessEqual(len(out_bad.splitlines()), 25)
        res_bad = json.loads(rep_bad.read_text(encoding="utf-8"))
        self.assertFalse(res_bad["passed"])
        viols = res_bad["violations"]
        for expected_file in (
            "py_pkg/lower.py",
            "cpp/lower/l.cpp",
            "web/lower/l.ts",
            "rust/lower/mod.rs",
        ):
            matching = [v for v in viols if f"[layer] {expected_file}:" in v]
            self.assertTrue(matching, f"Missing layer violation for {expected_file}: {viols}")
            self.assertIn("Move shared helpers to a lower layer or invert the dependency.", matching[0])

    def test_check_code_stray_files_and_run_verify_integration(self) -> None:
        if shutil.which("git") is None:
            self.skipTest("git executable not found")

        repo = self.root / "repo_git"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "app.py").write_text("def run():\n    return 0\n", encoding="utf-8")
        for git_args in (
            ["init"],
            ["config", "user.name", "Test User"],
            ["config", "user.email", "test@example.com"],
            ["add", "src/app.py"],
            ["commit", "-m", "init"],
        ):
            proc = subprocess.run(
                ["git", "-C", str(repo), *git_args],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

        art_dir = self.root / "worker_artifacts"
        art_dir.mkdir()
        self.assertEqual(
            self.run_cli(
                "init", "--project", "CodeCheckInt", "--depth", "1", "--repo-dir", str(repo),
                "--layer-order", "core,app",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Build", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "gemini-3.1-pro-high",
                "--workspace", "share", "--artifact-dir", str(art_dir),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "App logic",
                "--owner-worker", "impl-1", "--files", "src/app.py",
            )[0],
            0,
        )
        pm_track.sync_runtime_guards(self.state_file, self.load_state())

        # Verify runtime-guards.json uses schema_version 4 and syncs worker_guards cleanly
        guards_file = Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"])
        self.assertEqual(guards_file.resolve().parent, self.root.resolve())
        self.assertTrue(guards_file.exists())
        guards_payload = json.loads(guards_file.read_text(encoding="utf-8"))
        self.assertEqual(guards_payload["schema_version"], 4)
        state_key = self.state_file.resolve().as_posix()
        self.assertIn(state_key, guards_payload["schedules"])
        sched_entry = guards_payload["schedules"][state_key]
        self.assertTrue(sched_entry["initialized"])
        self.assertFalse(sched_entry["request_locked"])
        self.assertEqual(sched_entry["task_owners"], {"T-01": "impl-1"})
        self.assertEqual(sched_entry["in_progress_owners"], [])
        wg = sched_entry["worker_guards"]
        self.assertIn("impl-1", wg)
        self.assertEqual(wg["impl-1"]["worker_name"], "impl-1")
        self.assertEqual(wg["impl-1"]["role"], "implementer")
        self.assertEqual(wg["impl-1"]["tier"], 1)
        self.assertEqual(wg["impl-1"]["parent"], "coordinator")
        self.assertEqual(wg["impl-1"]["model"], "gemini-3.1-pro-high")
        self.assertEqual(wg["impl-1"]["workspace"], "share")
        self.assertEqual(wg["impl-1"]["artifact_dir"], art_dir.resolve().as_posix())
        self.assertEqual(wg["impl-1"]["allowed_write_scopes"], ["src/app.py"])
        self.assertFalse(wg["impl-1"]["isolated_review"])

        # Add filesystem and git-untracked stray files inside the repo
        pycache_dir = repo / "src" / "__pycache__"
        pycache_dir.mkdir()
        (pycache_dir / "app.cpython-312.pyc").write_bytes(b"\x00\x01")
        stray_files = [
            repo / "orphan.pyc",
            repo / "merge.orig",
            repo / "merge.rej",
            repo / "scratch.tmp",
            repo / "debug_dump.py",
            repo / "untracked.log",
        ]
        for spath in stray_files:
            spath.write_text("temp\n", encoding="utf-8")

        # Standalone check-code detects all stray file classes
        rep_stray = self.root / "stray_report.json"
        c_stray, out_stray, _ = self.run_cli(
            "check-code", "--repo-dir", str(repo), "--report-out", str(rep_stray)
        )
        self.assertEqual(c_stray, 1)
        self.assertLessEqual(len(out_stray.splitlines()), 25)
        viols = json.loads(rep_stray.read_text(encoding="utf-8"))["violations"]
        for expected_stray in (
            "src/__pycache__",
            "orphan.pyc",
            "merge.orig",
            "merge.rej",
            "scratch.tmp",
            "debug_dump.py",
            "untracked.log",
        ):
            self.assertTrue(
                any("[stray-file]" in v and expected_stray in v for v in viols),
                f"Expected stray-file violation for {expected_stray}: {viols}",
            )

        # run-verify --check-code fails when stray files exist even if command exits 0
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        c_vfail, out_vfail, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--label", "code-fail",
            "--check-code", "--repo-dir", str(repo),
        )
        self.assertEqual(c_vfail, 1)
        vfail_res = json.loads(out_vfail)
        self.assertFalse(vfail_res["code_check_passed"])
        self.assertIn("[pm_track check-code] FAILED", Path(vfail_res["log_path"]).read_text(encoding="utf-8"))

        # Clean up all stray files and confirm run-verify --check-code passes
        shutil.rmtree(pycache_dir)
        for spath in stray_files:
            spath.unlink()

        c_vok, out_vok, err_vok = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--label", "code-pass",
            "--check-code", "--repo-dir", str(repo),
        )
        self.assertEqual(c_vok, 0, err_vok)
        vok_res = json.loads(out_vok)
        self.assertTrue(vok_res["code_check_passed"])
        self.assertIn("[pm_track check-code] PASSED", Path(vok_res["log_path"]).read_text(encoding="utf-8"))

        # Killing worker removes it from worker_guards while retaining active-milestone schedule entry
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-1")[0], 0)
        guards_after = json.loads(guards_file.read_text(encoding="utf-8"))
        self.assertIn(state_key, guards_after["schedules"])
        self.assertEqual(guards_after["schedules"][state_key]["worker_guards"], {})

        # Completing T-01 and closing M1 pops the terminal empty schedule entry
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1", "--skip-file-check", "--reason", "clean")[0],
            0,
        )
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1")[0], 0)
        guards_closed = json.loads(guards_file.read_text(encoding="utf-8"))
        self.assertNotIn(state_key, guards_closed["schedules"])

    def test_check_code_defaults_clones_dead_symbols_conflicts_diagnose_and_render(self) -> None:
        repo = self.root / "v80_repo"
        has_git = shutil.which("git") is not None
        if has_git:
            init_git_repo(repo)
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
            run_git(repo, "add", ".")
            run_git(repo, "commit", "-m", "add modules")
            (repo / "src" / "pkg" / "consumer.py").write_text(
                consumer_py + "\nVAL_RUN = run_all()\n", encoding="utf-8"
            )
            run_git(repo, "add", "src/pkg/consumer.py")
            run_git(repo, "commit", "-m", "wire consumer")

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
        self.assertNotIn("| Repository " + "Mass |", prog_md)
        self.assertIn("delta: src +10 lines", prog_md)
        self.assertNotIn("\x21", prog_md)
        self.assertNotIn("\u2014", prog_md)

        handoff_file = self.root / "HANDOFF.md"
        self.assertEqual(self.run_cli("handoff", "--out", str(handoff_file))[0], 0)
        ho_md = handoff_file.read_text(encoding="utf-8")
        self.assertIn("- Repository files and lines:", ho_md)
        self.assertIn("source lines +10", ho_md)
        self.assertNotIn("source_files=", ho_md)
        self.assertNotIn("- Repository " + "mass:", ho_md)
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

    def test_v082_plugin_repo_self_check_clean(self) -> None:
        plugin_root = SCRIPT_DIR.parents[2]
        res = pm_track.analyze_code_structure(plugin_root, diagnose=True)
        self.assertTrue(res["passed"], res.get("violations"))
        self.assertEqual(res["violations"], [])
        self.assertEqual(res["duplicate_blocks"], [])
        self.assertEqual(res["unreferenced_symbols"], [])

        rep_cli = self.root / "plugin_diag.json"
        rc_cli, out_cli, err_cli = self.run_cli(
            "check-code", "--repo-dir", str(plugin_root), "--diagnose", "--report-out", str(rep_cli)
        )
        self.assertEqual(rc_cli, 0, err_cli)
        self.assertIn("violations=0", out_cli)
        self.assertIn("duplicate_blocks=0, unreferenced_symbols=0", out_cli)
        cli_data = json.loads(rep_cli.read_text(encoding="utf-8"))
        self.assertEqual(cli_data["violations"], [])
        self.assertEqual(cli_data["duplicate_blocks"], [])
        self.assertEqual(cli_data["unreferenced_symbols"], [])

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
            self.assertEqual(cmd[4:], ["python3", "-B", "-"])
            return real_subproc_run(
                [sys.executable, "-B", "-"],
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

    def test_check_code_snapshot_vcs_zero_git_and_denied_paths_pruning(self) -> None:
        repo = self.root / "snapshot_repo"
        (repo / "scripts" / "pm_track_lib").mkdir(parents=True)
        (repo / "scripts" / "tests").mkdir(parents=True)
        (repo / "Archive" / "__pycache__").mkdir(parents=True)

        (repo / "scripts" / "pm_track_lib" / "__init__.py").write_text("", encoding="utf-8")
        (repo / "scripts" / "pm_track_lib" / "core.py").write_text(
            "def compute_total(val: int) -> int:\n    return val + 1\n", encoding="utf-8"
        )
        (repo / "scripts" / "tests" / "__init__.py").write_text("", encoding="utf-8")
        (repo / "scripts" / "tests" / "test_suite.py").write_text(
            "from pm_track_lib.core import compute_total\n"
            "assert compute_total(1) == 2\n",
            encoding="utf-8",
        )
        # Put stray cache and conflict markers inside Archive/ to prove denied_paths prunes it
        (repo / "Archive" / "__pycache__" / "stale.pyc").write_bytes(b"\x00\x01")
        (repo / "Archive" / "old_broken.py").write_text(
            "<" * 7 + " HEAD\nx = 1\n=======\nx = 2\n" + ">" * 7 + " branch\n",
            encoding="utf-8",
        )

        rc_init, _, err_init = self.run_cli(
            "init", "--project", "SnapApp", "--depth", "1",
            "--repo-dir", str(repo), "--vcs", "snapshot",
            "--denied-paths", "Archive",
        )
        self.assertEqual(rc_init, 0, err_init)

        rep_snap = self.root / "snap_report.json"
        with mock.patch(
            "pm_track_lib.code_checks.run_git_cmd",
            side_effect=AssertionError("git must not be called for --vcs snapshot"),
        ) as mock_git:
            rc_chk, out_chk, err_chk = self.run_cli(
                "check-code", "--repo-dir", str(repo), "--diagnose", "--report-out", str(rep_snap)
            )
        self.assertEqual(rc_chk, 0, err_chk)
        self.assertEqual(mock_git.call_count, 0)
        self.assertIn("[check-code] PASSED", out_chk)

        report = json.loads(rep_snap.read_text(encoding="utf-8"))
        self.assertTrue(report["passed"])
        self.assertEqual(report["violations"], [])
        self.assertEqual(report["repo_mass"]["source_files"], 2)
        self.assertEqual(report["repo_mass"]["test_files"], 2)
        self.assertEqual(report["diagnose"]["top_git_churn"], [])
        self.assertEqual(report["diagnose"]["untested_source_dirs"], [])
        self.assertIs(report["remote_mode"], False)
        self.assertIs(report["remote_diagnose_skipped"], False)

    def test_v110_remote_ssh_host_full_diagnose_stdin_and_nondict_guard(self) -> None:
        repo = self.root / "remote_diag_repo"
        (repo / "src" / "pkg").mkdir(parents=True)
        (repo / "src" / "orphan_mod").mkdir(parents=True)
        (repo / "cpp").mkdir(parents=True)

        (repo / "src" / "pkg" / "dup_a.py").write_text(
            "def calc_a(vals, k):\n"
            "    acc = 0\n"
            "    for v in vals:\n"
            "        acc += v * k\n"
            "    return acc\n\n"
            "def unused_remote_helper():\n"
            "    return 99\n",
            encoding="utf-8",
        )
        (repo / "src" / "pkg" / "dup_b.py").write_text(
            "def calc_b(items, factor):\n"
            "    total = 0\n"
            "    for it in items:\n"
            "        total += it * factor\n"
            "    return total\n",
            encoding="utf-8",
        )
        cpp_fn = (
            "int combine(int x, int y) {\n"
            "  int s = x + y;\n"
            "  return s * 2;\n"
            "}\n"
        )
        (repo / "cpp" / "c1.cpp").write_text(cpp_fn, encoding="utf-8")
        (repo / "cpp" / "c2.cpp").write_text(cpp_fn, encoding="utf-8")
        (repo / "src" / "orphan_mod" / "runner.py").write_text(
            "def main():\n    return 0\n", encoding="utf-8"
        )

        self.assertEqual(
            self.run_cli(
                "init", "--project", "RemoteApp", "--depth", "1",
                "--repo-dir", str(repo), "--ssh-host", "gpu-box",
            )[0],
            0,
        )

        real_subproc_run = subprocess.run

        def fake_ssh_stream(
            cmd: list[str], *args: object, **kwargs: object
        ) -> subprocess.CompletedProcess[bytes]:
            _ = args
            self.assertEqual(cmd[:3], ["ssh", "-o", "BatchMode=yes"])
            self.assertEqual(cmd[3], "gpu-box")
            self.assertEqual(cmd[4:], ["python3", "-B", "-"])
            return real_subproc_run(
                [sys.executable, "-B", "-"],
                input=kwargs.get("input"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
            )

        rep_diag = self.root / "remote_diag.json"
        with (
            mock.patch("pm_track_lib.code_checks.shutil.which", return_value="/usr/bin/ssh"),
            mock.patch("pm_track_lib.code_checks.subprocess.run", side_effect=fake_ssh_stream),
        ):
            rc_diag, out_diag, err_diag = self.run_cli(
                "check-code", "--ssh-host", "gpu-box", "--repo-dir", str(repo),
                "--diagnose", "--report-out", str(rep_diag),
            )

        self.assertEqual(rc_diag, 0, err_diag)
        self.assertIn("Diagnostics: duplicate_blocks=2, unreferenced_symbols=", out_diag)
        self.assertIn("Top largest files:", out_diag)
        self.assertNotIn("skipped over --ssh-host", out_diag)

        r_diag = json.loads(rep_diag.read_text(encoding="utf-8"))
        self.assertTrue(r_diag["passed"])
        self.assertIs(r_diag["remote_mode"], True)
        self.assertIs(r_diag["remote_diagnose_skipped"], False)
        self.assertEqual(len(r_diag["duplicate_blocks"]), 2)
        self.assertIn("unused_remote_helper", {u["symbol"] for u in r_diag["unreferenced_symbols"]})
        self.assertIsInstance(r_diag["diagnose"], dict)
        self.assertIn("src/orphan_mod", r_diag["diagnose"]["untested_source_dirs"])

        st = self.load_state()
        last_mass = st["code_rules"]["last_repo_mass"]
        self.assertIs(last_mass["remote_mode"], True)
        self.assertIs(last_mass["remote_diagnose_skipped"], False)
        self.assertEqual(last_mass["duplicate_blocks_count"], 2)
        self.assertGreaterEqual(last_mass["unreferenced_symbols_count"], 1)
        self.assertEqual(self.run_cli("check-schema")[0], 0)

        # Direct real subprocess execution of code_scanner.py via stdin with argv JSON config
        scanner_src = (SCRIPT_DIR / "pm_track_lib" / "code_scanner.py").read_bytes()
        cfg_arg = json.dumps({"repo_dir": str(repo), "diagnose": True, "skip_git": True})
        proc_direct = subprocess.run(
            [sys.executable, "-B", "-", cfg_arg],
            input=scanner_src,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(proc_direct.returncode, 0, proc_direct.stderr.decode("utf-8", errors="replace"))
        direct_res = json.loads(proc_direct.stdout.decode("utf-8"))
        self.assertTrue(direct_res["passed"])
        self.assertEqual(len(direct_res["duplicate_blocks"]), 2)
        self.assertIn("unused_remote_helper", {u["symbol"] for u in direct_res["unreferenced_symbols"]})
        self.assertIsInstance(direct_res["diagnose"], dict)

        # Non-dict remote JSON payloads fail cleanly without raising AttributeError
        for bad_stdout in (b"[]", b"42", b'"hello"'):
            def fake_ssh_nondict(
                *args: object, _out: bytes = bad_stdout, **kwargs: object
            ) -> subprocess.CompletedProcess[bytes]:
                _ = (args, kwargs)
                return subprocess.CompletedProcess(
                    args=["ssh"], returncode=0, stdout=_out, stderr=b""
                )

            with (
                mock.patch("pm_track_lib.code_checks.shutil.which", return_value="/usr/bin/ssh"),
                mock.patch("pm_track_lib.code_checks.subprocess.run", side_effect=fake_ssh_nondict),
            ):
                res_bad = pm_track.analyze_code_structure(
                    "/srv/remote_repo", ssh_host="gpu-box", diagnose=True
                )
            self.assertFalse(res_bad["passed"])
            self.assertTrue(res_bad["violations"])
            self.assertIn("expected object", res_bad["violations"][0])
            self.assertIs(res_bad["remote_mode"], True)
            self.assertIs(res_bad["remote_diagnose_skipped"], False)


if __name__ == "__main__":
    unittest.main()
