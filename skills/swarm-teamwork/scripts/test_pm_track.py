#!/usr/bin/env python3
"""Unit tests for scripts/pm_track.py using Python standard library unittest."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pm_track  # noqa: E402


class PmTrackTestCase(unittest.TestCase):
    """Comprehensive tests covering every pm_track.py subcommand and invariant."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state_file = self.root / "schedule.json"
        self.log_dir = self.root / "logs"
        self.progress_file = self.root / "PROGRESS.md"
        self._prev_guards_path = os.environ.get("SWARM_TEAMWORK_GUARDS_PATH")
        os.environ["SWARM_TEAMWORK_GUARDS_PATH"] = str(self.root / "runtime-guards.json")

    def tearDown(self) -> None:
        if self._prev_guards_path is None:
            os.environ.pop("SWARM_TEAMWORK_GUARDS_PATH", None)
        else:
            os.environ["SWARM_TEAMWORK_GUARDS_PATH"] = self._prev_guards_path
        self._tmp.cleanup()

    def run_cli(self, *args: str, file_after: bool = False) -> tuple[int, str, str]:
        """Run pm_track.main in-process and capture (exit_code, stdout, stderr)."""
        if file_after:
            argv = [*args, "--file", str(self.state_file)]
        else:
            argv = ["--file", str(self.state_file), *args]
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            try:
                code = pm_track.main(argv)
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return code, out_buf.getvalue(), err_buf.getvalue()

    def load_state(self) -> dict:
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def init_default(
        self,
        depth: int = 3,
        wip_author: int = 2,
        wip_review: int = 1,
        integrity_mode: str = "demo",
    ) -> None:
        code, _, err = self.run_cli(
            "init",
            "--project",
            "DemoApp",
            "--profile",
            "Contract-First V-Model",
            "--depth",
            str(depth),
            "--wip-author",
            str(wip_author),
            "--wip-review",
            str(wip_review),
            "--integrity-mode",
            integrity_mode,
        )
        self.assertEqual(code, 0, err)

    def test_init_and_file_flag_positions(self) -> None:
        code, _, err = self.run_cli(
            "init",
            "--project",
            "Alpha",
            "--profile",
            "Focused",
            "--depth",
            "1",
            file_after=True,
        )
        self.assertEqual(code, 0, err)
        data = self.load_state()
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["project"], "Alpha")
        self.assertEqual(data["profile"], "Focused")
        self.assertEqual(data["depth"], 1)
        self.assertEqual(data["wip_author"], 3)
        self.assertEqual(data["wip_review"], 2)
        self.assertEqual(data["integrity_mode"], "development")
        self.assertEqual(data["last_milestone_seq"], 0)
        self.assertEqual(data["milestones"], {})
        self.assertEqual(data["tasks"], {})
        self.assertEqual(data["workers"], {})
        self.assertEqual(data["raid"], {})
        self.assertEqual(data["burnup_history"], [])
        self.assertEqual(data["replan_log"], [])

    def test_subprocess_cli_execution(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPT_DIR / "pm_track.py"),
                "-f",
                str(self.state_file),
                "init",
                "--project",
                "SubprocTest",
                "--profile",
                "Focused",
                "--depth",
                "1",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.state_file.exists())

    def test_pert_and_cpm_math(self) -> None:
        self.init_default(depth=2)
        self.assertEqual(
            self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0],
            0,
        )
        # T-01: O=1, M=2, P=3 -> E=2.0, sigma=2/6
        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-01",
                "--milestone",
                "M1",
                "--title",
                "Contracts",
                "--owner-worker",
                "impl-a",
                "--files",
                "src/contracts.py",
                "--optimistic",
                "1",
                "--likely",
                "2",
                "--pessimistic",
                "3",
                "--wave",
                "active",
            )[0],
            0,
        )
        # T-02 (critical branch): O=2, M=4, P=6 -> E=4.0, sigma=4/6
        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-02",
                "--milestone",
                "M1",
                "--title",
                "Engine",
                "--owner-worker",
                "impl-a",
                "--files",
                "src/engine.py",
                "--deps",
                "T-01",
                "--optimistic",
                "2",
                "--likely",
                "4",
                "--pessimistic",
                "6",
                "--wave",
                "active",
            )[0],
            0,
        )
        # T-03 (non-critical branch): O=1, M=1, P=1 -> E=1.0, sigma=0.0, slack=3.0
        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-03",
                "--milestone",
                "M1",
                "--title",
                "Docs",
                "--owner-worker",
                "impl-b",
                "--files",
                "docs/guide.md",
                "--deps",
                "T-01",
                "--optimistic",
                "1",
                "--likely",
                "1",
                "--pessimistic",
                "1",
                "--wave",
                "active",
            )[0],
            0,
        )
        # T-04 (join): O=2, M=3, P=10 -> E=(2+12+10)/6=4.0, sigma=8/6
        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-04",
                "--milestone",
                "M1",
                "--title",
                "Integration",
                "--owner-worker",
                "impl-b",
                "--files",
                "src/main.py",
                "--deps",
                "T-02,T-03",
                "--optimistic",
                "2",
                "--likely",
                "3",
                "--pessimistic",
                "10",
                "--wave",
                "active",
            )[0],
            0,
        )

        data = self.load_state()
        metrics, duration, critical = pm_track.compute_cpm(
            data["tasks"], sorted(data["tasks"].keys())
        )
        self.assertAlmostEqual(duration, 10.0)
        self.assertEqual(critical, ["T-01", "T-02", "T-04"])

        self.assertAlmostEqual(metrics["T-01"]["expected"], 2.0)
        self.assertAlmostEqual(metrics["T-01"]["sigma"], 2.0 / 6.0)
        self.assertAlmostEqual(metrics["T-01"]["es"], 0.0)
        self.assertAlmostEqual(metrics["T-01"]["ef"], 2.0)
        self.assertAlmostEqual(metrics["T-01"]["slack"], 0.0)
        self.assertTrue(metrics["T-01"]["critical"])

        self.assertAlmostEqual(metrics["T-02"]["es"], 2.0)
        self.assertAlmostEqual(metrics["T-02"]["ef"], 6.0)
        self.assertAlmostEqual(metrics["T-02"]["slack"], 0.0)
        self.assertTrue(metrics["T-02"]["critical"])

        self.assertAlmostEqual(metrics["T-03"]["es"], 2.0)
        self.assertAlmostEqual(metrics["T-03"]["ef"], 3.0)
        self.assertAlmostEqual(metrics["T-03"]["ls"], 5.0)
        self.assertAlmostEqual(metrics["T-03"]["lf"], 6.0)
        self.assertAlmostEqual(metrics["T-03"]["slack"], 3.0)
        self.assertFalse(metrics["T-03"]["critical"])

        self.assertAlmostEqual(metrics["T-04"]["expected"], 4.0)
        self.assertAlmostEqual(metrics["T-04"]["sigma"], 8.0 / 6.0)
        self.assertAlmostEqual(metrics["T-04"]["es"], 6.0)
        self.assertAlmostEqual(metrics["T-04"]["ef"], 10.0)
        self.assertAlmostEqual(metrics["T-04"]["slack"], 0.0)
        self.assertTrue(metrics["T-04"]["critical"])

    def test_cycle_detection_and_missing_deps(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "One",
            "--owner-worker",
            "impl-1",
            "--files",
            "a.py",
            "--deps",
            "T-02",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Two",
            "--owner-worker",
            "impl-2",
            "--files",
            "b.py",
            "--deps",
            "T-01",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "Downstream",
            "--owner-worker",
            "impl-2",
            "--files",
            "c.py",
            "--deps",
            "T-02,T-99",
        )

        code, _, err = self.run_cli("validate")
        self.assertNotEqual(code, 0)
        self.assertIn("T-01", err)
        self.assertIn("T-02", err)
        self.assertIn("Cycle detected", err)
        self.assertIn("T-99", err)

        # Render must fail cleanly on cyclic graph
        rc_render, _, err_render = self.run_cli("render", "--out", str(self.progress_file))
        self.assertNotEqual(rc_render, 0)
        self.assertIn("cycle", err_render.lower())

    def test_file_overlap_normalization_and_done_exemption(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "First",
            "--owner-worker",
            "impl-1",
            "--files",
            r"src\sub\..\api.py, src/other.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Second",
            "--owner-worker",
            "impl-2",
            "--files",
            "./src//api.py",
        )

        code, _, err = self.run_cli("validate")
        self.assertNotEqual(code, 0)
        self.assertIn("src/api.py", err)
        self.assertIn("T-01", err)
        self.assertIn("T-02", err)

        # Complete T-01 properly; sequential ownership on src/api.py becomes valid
        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-1",
                "--verdict",
                "pass",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0
        )

        code_after, _, err_after = self.run_cli("validate")
        self.assertEqual(code_after, 0, err_after)

    def test_wip_cap_enforcement(self) -> None:
        self.init_default(depth=1, wip_author=2, wip_review=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        for idx in (1, 2, 3):
            self.run_cli(
                "add-task",
                "--id",
                f"T-0{idx}",
                "--milestone",
                "M1",
                "--title",
                f"Task {idx}",
                "--owner-worker",
                f"impl-{idx}",
                "--files",
                f"src/f{idx}.py",
            )

        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")[0],
            0,
        )
        # Third in_progress breaches wip_author=2
        code, _, err = self.run_cli(
            "set-task-status", "--id", "T-03", "--status", "in_progress"
        )
        self.assertNotEqual(code, 0)
        self.assertIn("WIP limit", err)

        # Move T-01 to in_review: frees authoring slot, occupies review slot (1/1)
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_review")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-03", "--status", "in_progress")[0],
            0,
        )
        # Moving T-02 to in_review breaches wip_review=1
        code_rev, _, err_rev = self.run_cli(
            "set-task-status", "--id", "T-02", "--status", "in_review"
        )
        self.assertNotEqual(code_rev, 0)
        self.assertIn("Review WIP limit", err_rev)

        # Tamper JSON to breach WIP and verify validate catches it
        data = self.load_state()
        data["tasks"]["T-02"]["status"] = "in_review"
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        v_code, _, v_err = self.run_cli("validate")
        self.assertNotEqual(v_code, 0)
        self.assertIn("[wip]", v_err)

    def test_binary_0_100_rule_and_dependency_enforcement(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Base",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/base.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Child",
            "--owner-worker",
            "impl-2",
            "--files",
            "src/child.py",
            "--deps",
            "T-01",
        )

        # Cannot mark T-01 done with no evidence or signoff
        code, _, err = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertNotEqual(code, 0)
        self.assertIn("verification", err.lower())
        self.assertIn("sign-off", err.lower())

        # Failing verification alone does not satisfy binary 0/100
        fail_cmd = f'"{sys.executable}" -c "import sys; print(\'bad\'); sys.exit(2)"'
        v_fail_code, _, _ = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            fail_cmd,
            "--log-dir",
            str(self.log_dir),
            "--label",
            "fail1",
        )
        self.assertEqual(v_fail_code, 2)
        self.assertNotEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0
        )

        # Add passing verification to T-02 and signoff, but T-01 is still not done
        pass_cmd = f'"{sys.executable}" -c "print(\'passed\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-02",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-02",
                "--verifier",
                "crit-2",
                "--verdict",
                "pass",
            )[0],
            0,
        )
        code_dep, _, err_dep = self.run_cli(
            "set-task-status", "--id", "T-02", "--status", "done"
        )
        self.assertNotEqual(code_dep, 0)
        self.assertIn("T-01", err_dep)

        # Complete T-01 with passing verify + independent signoff
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-1",
                "--verdict",
                "pass",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "set-task-status", "--id", "T-01", "--status", "done", "--commit", "abc1234"
            )[0],
            0,
        )

        # Now T-02 can transition to done
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "done")[0], 0
        )
        self.assertEqual(self.load_state()["tasks"]["T-01"]["commit"], "abc1234")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_self_signoff_rejection_and_three_round_loop_tracking(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Parser",
            "--owner-worker",
            "impl-parse",
            "--files",
            "src/parser.py",
        )

        # Self-signoff must fail
        code_self, _, err_self = self.run_cli(
            "record-signoff",
            "--task",
            "T-01",
            "--verifier",
            "impl-parse",
            "--verdict",
            "pass",
        )
        self.assertNotEqual(code_self, 0)
        self.assertIn("Self-signoff rejected", err_self)

        # Three consecutive failures trigger loop-breaker warning on round 3
        for r in (1, 2, 3):
            code, out, err = self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-parse",
                "--verdict",
                "fail",
                "--review-file",
                f"reviews/T-01-r{r}.md",
                "--round",
                str(r),
            )
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertEqual(payload["consecutive_rejection_rounds"], r)
            if r < 3:
                self.assertFalse(payload["loop_breaker_triggered"])
                self.assertEqual(err, "")
            else:
                self.assertTrue(payload["loop_breaker_triggered"])
                self.assertIn("3 consecutive rejection rounds", err)

        # Passing round 4 resets consecutive rejection counter to 0
        code4, out4, _ = self.run_cli(
            "record-signoff",
            "--task",
            "T-01",
            "--verifier",
            "crit-parse",
            "--verdict",
            "pass",
            "--round",
            "4",
        )
        self.assertEqual(code4, 0)
        self.assertEqual(json.loads(out4)["consecutive_rejection_rounds"], 0)

    def test_worker_hierarchy_validation_and_orphan_kill_guard(self) -> None:
        self.init_default(depth=3)

        # Reject invalid names (>24 chars, uppercase, reserved)
        self.assertNotEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "this-worker-name-is-way-too-long-25",
                "--parent",
                "coordinator",
                "--tier",
                "1",
                "--role",
                "lead",
                "--model",
                "model-a",
                "--workspace",
                "inherit",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "BadUpper",
                "--parent",
                "coordinator",
                "--tier",
                "1",
                "--role",
                "lead",
                "--model",
                "model-a",
                "--workspace",
                "inherit",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "coordinator",
                "--parent",
                "coordinator",
                "--tier",
                "1",
                "--role",
                "lead",
                "--model",
                "model-a",
                "--workspace",
                "inherit",
            )[0],
            0,
        )

        # Reject tier 2 with parent coordinator
        self.assertNotEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "lead-api",
                "--parent",
                "coordinator",
                "--tier",
                "2",
                "--role",
                "area-lead",
                "--model",
                "model-a",
                "--workspace",
                "inherit",
            )[0],
            0,
        )

        # Build valid 3-tier tree: coordinator -> program-lead -> lead-api -> impl-auth
        self.assertEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "program-lead",
                "--parent",
                "coordinator",
                "--tier",
                "1",
                "--role",
                "program-lead",
                "--model",
                "model-a",
                "--workspace",
                "inherit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "lead-api",
                "--parent",
                "program-lead",
                "--tier",
                "2",
                "--role",
                "area-lead",
                "--model",
                "model-a",
                "--workspace",
                "inherit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "impl-auth",
                "--parent",
                "lead-api",
                "--tier",
                "3",
                "--role",
                "implementer",
                "--model",
                "model-b",
                "--workspace",
                "share",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Orphan kill guard: cannot kill lead-api while impl-auth is active
        k_code, _, k_err = self.run_cli("kill-worker", "--name", "lead-api")
        self.assertNotEqual(k_code, 0)
        self.assertIn("impl-auth", k_err)

        # Force kill leaves active orphan which validate catches
        fk_code, fk_out, _ = self.run_cli("kill-worker", "--name", "lead-api", "--force")
        self.assertEqual(fk_code, 0)
        self.assertIn("impl-auth", fk_out)
        val_orphan, _, val_err = self.run_cli("validate")
        self.assertNotEqual(val_orphan, 0)
        self.assertIn("non-active parent", val_err)

        # Clean up orphan and parent cleanly bottom-up
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-auth")[0], 0)
        self.assertEqual(self.run_cli("kill-worker", "--name", "program-lead")[0], 0)
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_real_run_verify_log_capture_and_sha256(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Check",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/check.py",
        )

        sub_dir = self.root / "work"
        sub_dir.mkdir()
        (sub_dir / "marker.txt").write_text("hello-verify", encoding="utf-8")

        pass_cmd = f'"{sys.executable}" -c "print(open(\'marker.txt\').read())"'
        code, out, err = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            pass_cmd,
            "--log-dir",
            str(self.log_dir),
            "--cwd",
            str(sub_dir),
            "--label",
            "smoke",
        )
        self.assertEqual(code, 0, err)
        summary = json.loads(out)
        self.assertEqual(summary["exit_code"], 0)
        log_path = Path(summary["log_path"])
        self.assertTrue(log_path.exists())
        raw_bytes = log_path.read_bytes()
        self.assertIn(b"hello-verify", raw_bytes)
        expected_sha = hashlib.sha256(raw_bytes).hexdigest()
        self.assertEqual(summary["log_sha256"], expected_sha)

        # Failed run still records log and returns command's non-zero exit code
        fail_cmd = f'"{sys.executable}" -c "import sys; print(\'err-line\'); sys.exit(4)"'
        f_code, f_out, _ = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            fail_cmd,
            "--log-dir",
            str(self.log_dir),
            "--label",
            "broken",
        )
        self.assertEqual(f_code, 4)
        f_summary = json.loads(f_out)
        self.assertEqual(f_summary["exit_code"], 4)
        self.assertTrue(Path(f_summary["log_path"]).exists())
        self.assertEqual(len(self.load_state()["tasks"]["T-01"]["verifications"]), 2)

    def test_raid_and_closed_milestone_validation(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Release", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-1",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
            "--milestone",
            "M1",
        )
        self.run_cli(
            "add-raid",
            "--id",
            "R-01",
            "--kind",
            "risk",
            "--severity",
            "high",
            "--title",
            "Unresolved race condition",
            "--owner",
            "coordinator",
            "--milestone",
            "M1",
        )
        self.run_cli(
            "add-raid",
            "--id",
            "R-02",
            "--kind",
            "assumption",
            "--severity",
            "low",
            "--title",
            "Minor doc wording",
            "--owner",
            "coordinator",
            "--milestone",
            "M1",
        )

        # Closing without --force must fail due to open high RAID and active worker
        c_code, _, c_err = self.run_cli("close-milestone", "--id", "M1")
        self.assertNotEqual(c_code, 0)
        self.assertIn("R-01", c_err)
        self.assertIn("impl-1", c_err)

        # Force close so validate catches both invariant violations
        self.assertEqual(
            self.run_cli("close-milestone", "--id", "M1", "--force")[0], 0
        )
        v_code, _, v_err = self.run_cli("validate")
        self.assertNotEqual(v_code, 0)
        self.assertIn("R-01", v_err)
        self.assertIn("impl-1", v_err)

        # Close high RAID and kill worker -> validate passes (low RAID R-02 allowed)
        self.assertEqual(
            self.run_cli(
                "close-raid", "--id", "R-01", "--resolution", "Fixed lock order"
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-1")[0], 0)
        v_ok, _, v_ok_err = self.run_cli("validate")
        self.assertEqual(v_ok, 0, v_ok_err)

    def test_set_seq_and_render_progress_markdown(self) -> None:
        self.init_default(depth=2, wip_author=3, wip_review=2, integrity_mode="benchmark")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Foundation", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "orch-m1",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "orchestrator",
            "--model",
            "model-lead",
            "--workspace",
            "inherit",
        )
        self.run_cli(
            "add-worker",
            "--name",
            "impl-core",
            "--parent",
            "orch-m1",
            "--tier",
            "2",
            "--role",
            "implementer",
            "--model",
            "model-code",
            "--workspace",
            "share",
        )
        self.run_cli(
            "add-worker",
            "--name",
            "crit-core",
            "--parent",
            "orch-m1",
            "--tier",
            "2",
            "--role",
            "verifier",
            "--model",
            "model-audit",
            "--workspace",
            "inherit",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Build parser",
            "--owner-worker",
            "impl-core",
            "--files",
            "src/parser.py",
            "--optimistic",
            "1",
            "--likely",
            "2",
            "--pessimistic",
            "3",
            "--wave",
            "active",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Build CLI",
            "--owner-worker",
            "impl-core",
            "--files",
            "src/cli.py",
            "--deps",
            "T-01",
            "--optimistic",
            "2",
            "--likely",
            "3",
            "--pessimistic",
            "4",
            "--wave",
            "active",
        )
        self.run_cli(
            "add-raid",
            "--id",
            "R-01",
            "--kind",
            "dependency",
            "--severity",
            "medium",
            "--title",
            "Confirm CLI exit codes",
            "--owner",
            "orch-m1",
            "--milestone",
            "M1",
        )
        self.assertEqual(self.run_cli("set-seq", "--seq", "10")[0], 0)

        # Complete T-01
        pass_cmd = f'"{sys.executable}" -c "print(\'parser-ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-core",
                "--verdict",
                "pass",
                "--review-file",
                "reviews/T-01-r1.md",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0
        )
        self.assertEqual(self.run_cli("set-seq", "--seq", "24")[0], 0)
        self.assertEqual(self.run_cli("validate")[0], 0)

        r_code, _, r_err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(r_code, 0, r_err)
        md = self.progress_file.read_text(encoding="utf-8")

        # Check all 7 required sections and content
        self.assertIn("Contract-First V-Model", md)
        self.assertIn("2 tier(s)", md)
        self.assertIn("`benchmark`", md)
        self.assertIn("`24`", md)
        self.assertIn("WIP Status", md)
        self.assertIn("flowchart LR", md)
        self.assertIn("[CRIT]", md)
        self.assertNotIn("classDef", md)
        self.assertNotIn("style ", md)
        self.assertIn("xychart-beta", md)
        self.assertIn("100%", md)
        self.assertIn("0%", md)
        self.assertIn("2.00 +/- 0.33", md)
        self.assertIn("orch-m1", md)
        self.assertIn("impl-core", md)
        self.assertIn("R-01", md)
        self.assertIn("pass by crit-core", md)

        # Forbidden syntax and prose checks
        self.assertNotIn("gantt", md.lower())
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

    def test_validate_catches_tampered_done_and_worker_invariants(self) -> None:
        self.init_default(depth=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Tampered",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/t.py",
        )
        data = self.load_state()
        data["tasks"]["T-01"]["status"] = "done"
        data["tasks"]["T-01"]["verifications"] = [
            {"label": "fake", "cmd": "true", "exit_code": 0, "log_path": "x.log", "log_sha256": ""}
        ]
        data["tasks"]["T-01"]["signoffs"] = [
            {"verifier": "impl-1", "verdict": "pass", "round": 1}
        ]
        data["workers"]["worker-name-exceeding-24-chars"] = {
            "name": "worker-name-exceeding-24-chars",
            "parent": "coordinator",
            "tier": 1,
            "role": "lead",
            "model": "m",
            "workspace": "inherit",
            "status": "active",
        }
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

        code, _, err = self.run_cli("validate")
        self.assertNotEqual(code, 0)
        self.assertIn("[binary-100]", err)
        self.assertIn("log_sha256", err)
        self.assertIn("independent verifier", err)
        self.assertIn("[worker]", err)
        self.assertIn("worker-name-exceeding-24-chars", err)

    def complete_task(self, task_id: str, verifier: str = "crit-1") -> None:
        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                task_id,
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                task_id,
                "--verifier",
                verifier,
                "--verdict",
                "pass",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", task_id, "--status", "done")[0],
            0,
        )

    def test_update_task_validation_and_replan_log(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Next")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Closed", "--status", "closed")
        self.run_cli("add-milestone", "--id", "M4", "--title", "Dropped", "--status", "dropped")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Base",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/base.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Service",
            "--owner-worker",
            "impl-2",
            "--files",
            "src/service.py",
            "--deps",
            "T-01",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "RetireMe",
            "--owner-worker",
            "impl-3",
            "--files",
            "src/old.py",
        )
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-03",
                "--status",
                "cancelled",
                "--reason",
                "Not needed",
            )[0],
            0,
        )

        # Reject invalid milestone targets (missing, closed, dropped)
        self.assertNotEqual(
            self.run_cli("update-task", "--id", "T-02", "--milestone", "M99")[0], 0
        )
        self.assertNotEqual(
            self.run_cli("update-task", "--id", "T-02", "--milestone", "M3")[0], 0
        )
        self.assertNotEqual(
            self.run_cli("update-task", "--id", "T-02", "--milestone", "M4")[0], 0
        )

        # Reject missing dep, retired dep, self-dep, and cycle introduction
        self.assertNotEqual(
            self.run_cli("update-task", "--id", "T-02", "--deps", "T-99")[0], 0
        )
        code_ret_dep, _, err_ret_dep = self.run_cli(
            "update-task", "--id", "T-02", "--deps", "T-03"
        )
        self.assertNotEqual(code_ret_dep, 0)
        self.assertIn("retired", err_ret_dep.lower())
        self.assertNotEqual(
            self.run_cli("update-task", "--id", "T-02", "--deps", "T-02")[0], 0
        )
        code_cyc, _, err_cyc = self.run_cli(
            "update-task", "--id", "T-01", "--deps", "T-02"
        )
        self.assertNotEqual(code_cyc, 0)
        self.assertIn("cycle", err_cyc.lower())

        # DAG-ordered task T-02 (depends on T-01) may touch src/base.py sequentially,
        # while a concurrent task without a DAG link to T-01 must still be rejected.
        self.run_cli(
            "add-task",
            "--id",
            "T-04",
            "--milestone",
            "M1",
            "--title",
            "Concurrent",
            "--owner-worker",
            "impl-4",
            "--files",
            "src/concurrent.py",
        )
        code_ov, _, err_ov = self.run_cli(
            "update-task", "--id", "T-04", "--files", "./src/base.py"
        )
        self.assertNotEqual(code_ov, 0)
        self.assertIn("overlap", err_ov.lower())
        code_seq_ok, _, err_seq_ok = self.run_cli(
            "update-task", "--id", "T-02", "--files", "./src/base.py"
        )
        self.assertEqual(code_seq_ok, 0, err_seq_ok)
        # Removing the dependency from T-02 to T-01 while both share src/base.py must fail
        code_dep_rm, _, err_dep_rm = self.run_cli(
            "update-task", "--id", "T-02", "--deps", ""
        )
        self.assertNotEqual(code_dep_rm, 0)
        self.assertIn("overlap", err_dep_rm.lower())

        # Reject invalid PERT ordering
        self.assertNotEqual(
            self.run_cli("update-task", "--id", "T-02", "--optimistic", "5", "--likely", "2")[0],
            0,
        )

        # Valid update across fields (including claiming retired T-03's src/old.py)
        code_ok, _, err_ok = self.run_cli(
            "update-task",
            "--id",
            "T-02",
            "--title",
            "Service v2",
            "--milestone",
            "M2",
            "--owner-worker",
            "impl-4",
            "--files",
            "src/service.py,src/old.py",
            "--deps",
            "T-01",
            "--optimistic",
            "2",
            "--likely",
            "4",
            "--pessimistic",
            "8",
            "--wave",
            "future",
            "--reason",
            "Re-scoped for M2",
        )
        self.assertEqual(code_ok, 0, err_ok)
        data = self.load_state()
        t2 = data["tasks"]["T-02"]
        self.assertEqual(t2["title"], "Service v2")
        self.assertEqual(t2["milestone"], "M2")
        self.assertEqual(t2["owner_worker"], "impl-4")
        self.assertEqual(t2["files"], ["src/service.py", "src/old.py"])
        self.assertEqual(t2["optimistic"], 2.0)
        self.assertEqual(t2["likely"], 4.0)
        self.assertEqual(t2["pessimistic"], 8.0)
        self.assertEqual(t2["wave"], "future")

        # Check replan_log entry
        log_entry = data["replan_log"][-1]
        self.assertEqual(log_entry["action"], "update-task")
        self.assertEqual(log_entry["target"], "T-02")
        self.assertEqual(log_entry["reason"], "Re-scoped for M2")
        self.assertIn("title:", log_entry["detail"])
        self.assertTrue(log_entry["timestamp"])

        # Reject updating cancelled/superseded task and done task
        self.assertNotEqual(
            self.run_cli("update-task", "--id", "T-03", "--title", "Revived")[0], 0
        )
        self.complete_task("T-01")
        code_done, _, err_done = self.run_cli(
            "update-task", "--id", "T-01", "--title", "MutateDone"
        )
        self.assertNotEqual(code_done, 0)
        self.assertIn("done", err_done.lower())
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_supersede_task_rewire_detach_guards_and_file_lock_release(self) -> None:
        self.init_default(depth=1, wip_author=1, wip_review=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Legacy auth",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/auth.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "OAuth auth",
            "--owner-worker",
            "impl-2",
            "--files",
            "src/oauth.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "API routes",
            "--owner-worker",
            "impl-3",
            "--files",
            "src/routes.py",
            "--deps",
            "T-01,T-02",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-04",
            "--milestone",
            "M1",
            "--title",
            "Cycle target",
            "--owner-worker",
            "impl-4",
            "--files",
            "src/cycle.py",
            "--deps",
            "T-03",
        )

        # Put T-01 in_progress to test WIP release upon superseding
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0],
            0,
        )

        # Reject invalid flag combos and bad --replaced-by
        self.assertNotEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-01",
                "--reason",
                "bad",
                "--rewire-deps",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-01",
                "--reason",
                "bad",
                "--replaced-by",
                "T-02",
                "--rewire-deps",
                "--detach-deps",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-01",
                "--reason",
                "bad",
                "--replaced-by",
                "T-99",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-01",
                "--reason",
                "bad",
                "--replaced-by",
                "T-01",
            )[0],
            0,
        )

        # Must fail when downstream T-03 still depends on T-01 without rewire/detach
        c_dep, _, err_dep = self.run_cli(
            "supersede-task",
            "--id",
            "T-01",
            "--replaced-by",
            "T-02",
            "--reason",
            "Switching to OAuth",
        )
        self.assertNotEqual(c_dep, 0)
        self.assertIn("T-03", err_dep)

        # Rewiring T-01 -> T-04 would create cycle T-03 -> T-04 -> T-03; must fail
        c_cyc, _, err_cyc = self.run_cli(
            "supersede-task",
            "--id",
            "T-01",
            "--replaced-by",
            "T-04",
            "--rewire-deps",
            "--reason",
            "Cycle test",
        )
        self.assertNotEqual(c_cyc, 0)
        self.assertIn("cycle", err_cyc.lower())

        # Rewire T-01 -> T-02 cleanly; T-03 deps deduplicate from [T-01, T-02] to [T-02]
        c_ok, _, err_ok = self.run_cli(
            "supersede-task",
            "--id",
            "T-01",
            "--replaced-by",
            "T-02",
            "--rewire-deps",
            "--reason",
            "Switching to OAuth",
        )
        self.assertEqual(c_ok, 0, err_ok)
        data = self.load_state()
        self.assertEqual(data["tasks"]["T-01"]["status"], "superseded")
        self.assertEqual(data["tasks"]["T-01"]["retired_reason"], "Switching to OAuth")
        self.assertEqual(data["tasks"]["T-01"]["replaced_by"], "T-02")
        self.assertEqual(data["tasks"]["T-03"]["deps"], ["T-02"])

        # WIP slot freed (wip_author=1): T-02 can now enter in_progress
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")[0],
            0,
        )

        # File lock on src/auth.py released: a new task T-05 can own src/auth.py and validate passes
        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-05",
                "--milestone",
                "M1",
                "--title",
                "New auth shim",
                "--owner-worker",
                "impl-5",
                "--files",
                "src/auth.py",
                "--deps",
                "T-04",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Test --detach-deps with --status cancelled on T-04 (T-05 depends on T-04)
        c_det, _, err_det = self.run_cli(
            "supersede-task",
            "--id",
            "T-04",
            "--status",
            "cancelled",
            "--detach-deps",
            "--reason",
            "Feature cut",
        )
        self.assertEqual(c_det, 0, err_det)
        data2 = self.load_state()
        self.assertEqual(data2["tasks"]["T-04"]["status"], "cancelled")
        self.assertIsNone(data2["tasks"]["T-04"]["replaced_by"])
        self.assertEqual(data2["tasks"]["T-05"]["deps"], [])

        # Reject retiring a done task
        self.complete_task("T-02")
        c_done, _, err_done = self.run_cli(
            "supersede-task",
            "--id",
            "T-02",
            "--reason",
            "Too late",
        )
        self.assertNotEqual(c_done, 0)
        self.assertIn("done", err_done.lower())

        # Reject using a retired task as --replaced-by
        c_ret_rep, _, err_ret_rep = self.run_cli(
            "supersede-task",
            "--id",
            "T-05",
            "--replaced-by",
            "T-01",
            "--reason",
            "Invalid target",
        )
        self.assertNotEqual(c_ret_rep, 0)
        self.assertIn("retired", err_ret_rep.lower())
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_validate_dangling_dep_and_milestone_close_retired_exemption(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Done work",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/a.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Cancelled work",
            "--owner-worker",
            "impl-2",
            "--files",
            "src/b.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "Active consumer",
            "--owner-worker",
            "impl-3",
            "--files",
            "src/c.py",
            "--deps",
            "T-02",
        )
        self.complete_task("T-01")

        # Tamper T-02 to superseded while T-03 still depends on it -> validate MUST fail
        data = self.load_state()
        data["tasks"]["T-02"]["status"] = "superseded"
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        v_code, _, v_err = self.run_cli("validate")
        self.assertNotEqual(v_code, 0)
        self.assertIn("[deps]", v_err)
        self.assertIn("T-03", v_err)
        self.assertIn("T-02", v_err)

        # Retire T-03 too; now M1 has 1 done + 2 retired tasks -> close-milestone & validate pass
        data["tasks"]["T-03"]["status"] = "cancelled"
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        c_ok, _, c_err = self.run_cli("close-milestone", "--id", "M1")
        self.assertEqual(c_ok, 0, c_err)
        v_ok, _, v_ok_err = self.run_cli("validate")
        self.assertEqual(v_ok, 0, v_ok_err)

        # If a closed milestone has a non-retired incomplete task, validate catches it
        data = self.load_state()
        data["tasks"]["T-03"]["status"] = "todo"
        data["tasks"]["T-03"]["deps"] = []
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        v_inc, _, v_inc_err = self.run_cli("validate")
        self.assertNotEqual(v_inc, 0)
        self.assertIn("incomplete task", v_inc_err.lower())

    def test_activate_milestone_and_deactivate_others(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Phase 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Phase 2")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Closed", "--status", "closed")
        self.run_cli("add-milestone", "--id", "M4", "--title", "Completed", "--status", "completed")
        self.run_cli("add-milestone", "--id", "M5", "--title", "Dropped", "--status", "dropped")

        # Reject activating closed, completed, or dropped milestones
        for bad_ms in ("M3", "M4", "M5"):
            self.assertNotEqual(
                self.run_cli("activate-milestone", "--id", bad_ms)[0], 0
            )

        # Activate M2 with --deactivate-others
        code, _, err = self.run_cli(
            "activate-milestone",
            "--id",
            "M2",
            "--deactivate-others",
            "--reason",
            "Pivot to Phase 2",
        )
        self.assertEqual(code, 0, err)
        data = self.load_state()
        self.assertTrue(data["milestones"]["M2"]["active"])
        self.assertEqual(data["milestones"]["M2"]["status"], "active")
        self.assertFalse(data["milestones"]["M1"]["active"])
        self.assertNotIn(data["milestones"]["M1"]["status"], ("closed", "completed", "dropped"))
        self.assertEqual(data["replan_log"][-1]["action"], "activate-milestone")
        self.assertEqual(data["replan_log"][-1]["target"], "M2")
        self.assertEqual(data["replan_log"][-1]["reason"], "Pivot to Phase 2")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_drop_milestone_guards_and_detach_deps(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Optional", "--active")
        self.run_cli("add-milestone", "--id", "M3", "--title", "DoneMs", "--status", "closed")
        self.run_cli("add-milestone", "--id", "M4", "--title", "HasDone")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-opt",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
            "--milestone",
            "M2",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M2",
            "--title",
            "Optional feature",
            "--owner-worker",
            "impl-opt",
            "--files",
            "src/opt.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Core integration",
            "--owner-worker",
            "impl-core",
            "--files",
            "src/core.py",
            "--deps",
            "T-01",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M4",
            "--title",
            "Completed task",
            "--owner-worker",
            "impl-core",
            "--files",
            "src/done.py",
        )
        self.complete_task("T-03")

        # Guard 1: cannot drop closed milestone
        self.assertNotEqual(
            self.run_cli("drop-milestone", "--id", "M3", "--reason", "test")[0], 0
        )

        # Guard 2: cannot drop milestone with a done task
        c_done, _, err_done = self.run_cli(
            "drop-milestone", "--id", "M4", "--reason", "cut"
        )
        self.assertNotEqual(c_done, 0)
        self.assertIn("T-03", err_done)

        # Guard 3: cannot drop milestone with active worker assigned
        c_wrk, _, err_wrk = self.run_cli(
            "drop-milestone", "--id", "M2", "--reason", "cut optional"
        )
        self.assertNotEqual(c_wrk, 0)
        self.assertIn("impl-opt", err_wrk)

        # Kill worker; now Guard 4 triggers because external T-02 depends on T-01
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-opt")[0], 0)
        c_ext, _, err_ext = self.run_cli(
            "drop-milestone", "--id", "M2", "--reason", "cut optional"
        )
        self.assertNotEqual(c_ext, 0)
        self.assertIn("T-02", err_ext)

        # Pass --detach-deps -> succeeds, cancels T-01, detaches T-02, drops M2
        c_ok, _, err_ok = self.run_cli(
            "drop-milestone",
            "--id",
            "M2",
            "--reason",
            "cut optional",
            "--detach-deps",
        )
        self.assertEqual(c_ok, 0, err_ok)
        data = self.load_state()
        self.assertEqual(data["milestones"]["M2"]["status"], "dropped")
        self.assertFalse(data["milestones"]["M2"]["active"])
        self.assertEqual(data["milestones"]["M2"]["dropped_reason"], "cut optional")
        self.assertEqual(data["tasks"]["T-01"]["status"], "cancelled")
        self.assertIn("cut optional", data["tasks"]["T-01"]["retired_reason"])
        self.assertEqual(data["tasks"]["T-02"]["deps"], [])
        self.assertEqual(data["replan_log"][-1]["action"], "drop-milestone")
        self.assertEqual(data["replan_log"][-1]["target"], "M2")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_set_profile_and_legacy_file_without_replan_log(self) -> None:
        self.init_default(depth=1)
        # Simulate an older schedule.json missing replan_log
        raw = self.load_state()
        raw.pop("replan_log", None)
        self.state_file.write_text(json.dumps(raw, indent=2), encoding="utf-8")

        self.assertEqual(self.run_cli("validate")[0], 0)
        self.assertEqual(
            self.run_cli("render", "--out", str(self.progress_file))[0], 0
        )
        self.assertIn("## 8. Plan Evolution Log", self.progress_file.read_text(encoding="utf-8"))

        code, _, err = self.run_cli(
            "set-profile",
            "--profile",
            "Exploratory Prototype",
            "--reason",
            "Requirements changed mid-flight",
        )
        self.assertEqual(code, 0, err)
        data = self.load_state()
        self.assertEqual(data["profile"], "Exploratory Prototype")
        self.assertEqual(len(data["replan_log"]), 1)
        entry = data["replan_log"][0]
        self.assertEqual(entry["action"], "set-profile")
        self.assertEqual(entry["target"], "project")
        self.assertEqual(entry["detail"], "Contract-First V-Model -> Exploratory Prototype")
        self.assertEqual(entry["reason"], "Requirements changed mid-flight")

    def test_render_excludes_retired_tasks_and_includes_section_8(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Delivery", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Active core",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/core.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Superseded draft",
            "--owner-worker",
            "impl-2",
            "--files",
            "src/draft.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "Cancelled extra",
            "--owner-worker",
            "impl-3",
            "--files",
            "src/extra.py",
        )
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-02",
                "--status",
                "superseded",
                "--replaced-by",
                "T-01",
                "--reason",
                "Consolidated into T-01",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-03",
                "--status",
                "cancelled",
                "--reason",
                "Out of scope",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "set-profile",
                "--profile",
                "Lean Iterative",
                "--reason",
                "Reduced scope",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("set-seq", "--seq", "42")[0], 0)
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Verify burnup snapshot excludes retired tasks (1 active, 0 done)
        snap = self.load_state()["burnup_history"][-1]
        self.assertEqual(snap["total_tasks"], 1)
        self.assertEqual(snap["done_tasks"], 0)

        code, _, err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(code, 0, err)
        md = self.progress_file.read_text(encoding="utf-8")

        # Overview shows active completion (0/1) and retired count (2)
        self.assertIn("`0/1` tasks at 100%", md)
        self.assertIn("| Retired Tasks | `2`", md)

        # Active CPM graph (Section 2) and Schedule (Section 3) exclude T-02 and T-03
        sec2_start = md.index("## 2. Task Dependency Graph")
        sec4_start = md.index("## 4. Scope vs Completion Burnup")
        cpm_and_sched = md[sec2_start:sec4_start]
        self.assertIn("T-01", cpm_and_sched)
        self.assertNotIn("T-02", cpm_and_sched)
        self.assertNotIn("T-03", cpm_and_sched)

        # Section 8 renders Plan Evolution Log Markdown table
        sec8_start = md.index("## 8. Plan Evolution Log")
        sec8 = md[sec8_start:]
        self.assertIn("| Timestamp | Action | Target | Change | Reason |", sec8)
        self.assertIn("`supersede-task`", sec8)
        self.assertIn("`T-02`", sec8)
        self.assertIn("Consolidated into T-01", sec8)
        self.assertIn("`set-profile`", sec8)
        self.assertIn("Contract-First V-Model -> Lean Iterative", sec8)

        # Forbidden prose/syntax checks still hold
        self.assertNotIn("gantt", md.lower())
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

    def test_set_task_status_rejects_retired_and_add_task_rejects_closed_or_dropped_milestone(
        self,
    ) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Open", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Closed", "--status", "closed")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Completed", "--status", "completed")
        self.run_cli("add-milestone", "--id", "M4", "--title", "Dropped", "--status", "dropped")

        # add-task rejects closed, completed, and dropped milestones
        for bad_ms in ("M2", "M3", "M4"):
            code, _, err = self.run_cli(
                "add-task",
                "--id",
                f"T-{bad_ms}",
                "--milestone",
                bad_ms,
                "--title",
                "Disallowed",
                "--owner-worker",
                "impl-1",
                "--files",
                f"src/{bad_ms}.py",
            )
            self.assertNotEqual(code, 0)
            self.assertIn(bad_ms, err)

        # add-task succeeds on open milestone
        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-01",
                "--milestone",
                "M1",
                "--title",
                "Allowed",
                "--owner-worker",
                "impl-1",
                "--files",
                "src/ok.py",
            )[0],
            0,
        )

        # set-task-status rejects superseded and cancelled, directing caller to supersede-task
        for retired_status in ("superseded", "cancelled"):
            code, _, err = self.run_cli(
                "set-task-status",
                "--id",
                "T-01",
                "--status",
                retired_status,
            )
            self.assertNotEqual(code, 0)
            self.assertIn("supersede-task", err)

        # Retire via supersede-task, then verify set-task-status cannot mutate a retired task
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-01",
                "--status",
                "cancelled",
                "--reason",
                "Removed",
            )[0],
            0,
        )
        code_revive, _, err_revive = self.run_cli(
            "set-task-status",
            "--id",
            "T-01",
            "--status",
            "todo",
        )
        self.assertNotEqual(code_revive, 0)
        self.assertIn("retired", err_revive.lower())
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_gc_safety_guards(self) -> None:
        self.init_default(depth=1)

        # Non-existent directory must fail
        missing_dir = self.root / "does_not_exist"
        c_miss, _, err_miss = self.run_cli("gc", "--artifact-dir", str(missing_dir))
        self.assertNotEqual(c_miss, 0)
        self.assertIn("does not exist", err_miss.lower())

        # File path instead of directory must fail
        not_a_dir = self.root / "plain.txt"
        not_a_dir.write_text("hi", encoding="utf-8")
        c_file, _, err_file = self.run_cli("gc", "--artifact-dir", str(not_a_dir))
        self.assertNotEqual(c_file, 0)
        self.assertIn("not a directory", err_file.lower())

        # Filesystem or drive root must be refused
        drive_root = Path(self.root.resolve().anchor)
        c_root, _, err_root = self.run_cli("gc", "--artifact-dir", str(drive_root))
        self.assertNotEqual(c_root, 0)
        self.assertIn("root", err_root.lower())

    def test_gc_dry_run_real_deletion_and_archive_closed_milestones(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Phase 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Dropped Phase")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Phase 3", "--active")

        self.run_cli(
            "add-worker",
            "--name",
            "impl-done",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
            "--milestone",
            "M1",
        )
        self.run_cli(
            "add-worker",
            "--name",
            "impl-live",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
            "--milestone",
            "M3",
        )

        # M1 tasks: T-01 done, T-02 cancelled
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Done task",
            "--owner-worker",
            "impl-done",
            "--files",
            "src/t1.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Cancelled M1 task",
            "--owner-worker",
            "impl-done",
            "--files",
            "src/t2.py",
        )
        self.complete_task("T-01")
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-02",
                "--status",
                "cancelled",
                "--reason",
                "Obsolete",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-done")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1")[0], 0)

        # M2 task: T-03 cancelled when M2 is dropped
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M2",
            "--title",
            "Dropped task",
            "--owner-worker",
            "impl-live",
            "--files",
            "src/t3.py",
        )
        self.assertEqual(
            self.run_cli("drop-milestone", "--id", "M2", "--reason", "Cut scope")[0], 0
        )

        # M3 tasks: T-04 active in_progress, T-05 superseded
        self.run_cli(
            "add-task",
            "--id",
            "T-04",
            "--milestone",
            "M3",
            "--title",
            "Active task",
            "--owner-worker",
            "impl-live",
            "--files",
            "src/t4.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-05",
            "--milestone",
            "M3",
            "--title",
            "Superseded task",
            "--owner-worker",
            "impl-live",
            "--files",
            "src/t5.py",
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-04", "--status", "in_progress")[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-05",
                "--status",
                "superseded",
                "--replaced-by",
                "T-04",
                "--reason",
                "Merged into T-04",
            )[0],
            0,
        )

        # Populate artifact directory
        art = self.root / "artifacts"
        for sub in ("patches", "briefs", "reviews", "logs", "tmp/impl-done/nested", "tmp/impl-live", "custom"):
            (art / sub).mkdir(parents=True, exist_ok=True)

        for tid in ("T-01", "T-02", "T-03", "T-04", "T-05"):
            (art / "patches" / f"{tid}.patch").write_text("diff", encoding="utf-8")
            (art / "briefs" / f"{tid}.md").write_text("brief", encoding="utf-8")
            (art / "logs" / f"{tid}-unit.log").write_text(f"log-{tid}", encoding="utf-8")

        (art / "reviews" / "T-01-r1.md").write_text("r1", encoding="utf-8")
        (art / "reviews" / "T-01-r2.md").write_text("r2", encoding="utf-8")
        (art / "reviews" / "T-02-r1.md").write_text("r1", encoding="utf-8")
        (art / "reviews" / "T-04-r1.md").write_text("r1-active", encoding="utf-8")
        (art / "reviews" / "T-05-r1.md").write_text("r1-sup", encoding="utf-8")
        (art / "tmp" / "impl-done" / "nested" / "scratch.txt").write_text("tmp", encoding="utf-8")
        (art / "tmp" / "impl-live" / "keep.txt").write_text("live", encoding="utf-8")
        (art / "custom" / "keep.txt").write_text("untouched", encoding="utf-8")
        (art / "README.txt").write_text("root-keep", encoding="utf-8")

        replan_before = len(self.load_state()["replan_log"])

        # Dry run must report all targets without mutating disk or schedule.json
        c_dry, out_dry, err_dry = self.run_cli(
            "gc",
            "--artifact-dir",
            str(art),
            "--dry-run",
            "--archive-closed-milestones",
        )
        self.assertEqual(c_dry, 0, err_dry)
        dry_payload = json.loads(out_dry)
        self.assertTrue(dry_payload["dry_run"])

        # Check removable entries reported
        removed_joined = "\n".join(dry_payload["removed"])
        for expected in (
            "patches/T-01.patch",
            "briefs/T-01.md",
            "reviews/T-01-r1.md",
            "reviews/T-01-r2.md",
            "patches/T-02.patch",
            "briefs/T-02.md",
            "reviews/T-02-r1.md",
            "patches/T-03.patch",
            "briefs/T-03.md",
            "patches/T-05.patch",
            "briefs/T-05.md",
            "reviews/T-05-r1.md",
            "tmp/impl-done",
        ):
            self.assertIn(expected, removed_joined)
        self.assertNotIn("T-04", removed_joined)
        self.assertNotIn("impl-live", removed_joined)
        self.assertNotIn("custom", removed_joined)

        # Check archived entries reported (M1 closed + M2 dropped, NOT M3 active)
        archived_joined = "\n".join(dry_payload["archived"])
        self.assertIn("archive/M1/logs/T-01-unit.log", archived_joined)
        self.assertIn("archive/M1/logs/T-02-unit.log", archived_joined)
        self.assertIn("archive/M2/logs/T-03-unit.log", archived_joined)
        self.assertNotIn("T-04-unit.log", archived_joined)
        self.assertNotIn("T-05-unit.log", archived_joined)

        # Verify dry-run changed nothing on disk or in schedule.json
        self.assertTrue((art / "patches" / "T-01.patch").exists())
        self.assertTrue((art / "tmp" / "impl-done" / "nested" / "scratch.txt").exists())
        self.assertTrue((art / "logs" / "T-01-unit.log").exists())
        self.assertFalse((art / "archive").exists())
        self.assertEqual(len(self.load_state()["replan_log"]), replan_before)

        # Real run without --archive-closed-milestones deletes artifacts but leaves logs in place
        c_no_arch, out_no_arch, err_no_arch = self.run_cli(
            "gc", "--artifact-dir", str(art), file_after=True
        )
        self.assertEqual(c_no_arch, 0, err_no_arch)
        no_arch_payload = json.loads(out_no_arch)
        self.assertFalse(no_arch_payload["dry_run"])
        self.assertEqual(no_arch_payload["archived"], [])
        self.assertFalse((art / "patches" / "T-01.patch").exists())
        self.assertFalse((art / "briefs" / "T-02.md").exists())
        self.assertFalse((art / "reviews" / "T-01-r1.md").exists())
        self.assertFalse((art / "reviews" / "T-01-r2.md").exists())
        self.assertFalse((art / "reviews" / "T-05-r1.md").exists())
        self.assertFalse((art / "tmp" / "impl-done").exists())
        # Logs still in logs/ because --archive-closed-milestones was omitted
        self.assertTrue((art / "logs" / "T-01-unit.log").exists())

        # Now run with --archive-closed-milestones to move closed/dropped milestone logs
        c_arch, out_arch, err_arch = self.run_cli(
            "gc", "--artifact-dir", str(art), "--archive-closed-milestones"
        )
        self.assertEqual(c_arch, 0, err_arch)
        arch_payload = json.loads(out_arch)
        self.assertFalse(arch_payload["dry_run"])
        self.assertEqual(len(arch_payload["archived"]), 3)
        self.assertFalse((art / "logs" / "T-01-unit.log").exists())
        self.assertFalse((art / "logs" / "T-02-unit.log").exists())
        self.assertFalse((art / "logs" / "T-03-unit.log").exists())
        self.assertEqual(
            (art / "archive" / "M1" / "logs" / "T-01-unit.log").read_text(encoding="utf-8"),
            "log-T-01",
        )
        self.assertEqual(
            (art / "archive" / "M1" / "logs" / "T-02-unit.log").read_text(encoding="utf-8"),
            "log-T-02",
        )
        self.assertEqual(
            (art / "archive" / "M2" / "logs" / "T-03-unit.log").read_text(encoding="utf-8"),
            "log-T-03",
        )

        # Active task files, open milestone logs, live worker tmp, and unrelated files are preserved
        self.assertTrue((art / "patches" / "T-04.patch").exists())
        self.assertTrue((art / "briefs" / "T-04.md").exists())
        self.assertTrue((art / "reviews" / "T-04-r1.md").exists())
        self.assertTrue((art / "logs" / "T-04-unit.log").exists())
        self.assertTrue((art / "logs" / "T-05-unit.log").exists())
        self.assertTrue((art / "tmp" / "impl-live" / "keep.txt").exists())
        self.assertTrue((art / "custom" / "keep.txt").exists())
        self.assertTrue((art / "README.txt").exists())

        # Replan log recorded gc entries and schedule remains valid
        state = self.load_state()
        self.assertEqual(state["replan_log"][-1]["action"], "gc")
        self.assertIn("archived 3 log(s)", state["replan_log"][-1]["detail"])
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_render_compact_closed_and_dropped_milestones(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Foundation", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Optional Scope")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Delivery", "--active")

        # M1: T-01 done, T-02 cancelled -> close M1
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Historical Core",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/m1_a.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Historical Extra",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/m1_b.py",
        )
        self.complete_task("T-01")
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-02",
                "--status",
                "cancelled",
                "--reason",
                "Not needed",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1")[0], 0)

        # M2: T-03 -> drop M2
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M2",
            "--title",
            "Dropped Feature",
            "--owner-worker",
            "impl-2",
            "--files",
            "src/m2.py",
        )
        self.assertEqual(
            self.run_cli("drop-milestone", "--id", "M2", "--reason", "Cut")[0], 0
        )

        # M3 (active): T-04 with verification log, T-05 todo
        self.run_cli(
            "add-task",
            "--id",
            "T-04",
            "--milestone",
            "M3",
            "--title",
            "Active API",
            "--owner-worker",
            "impl-3",
            "--files",
            "src/m3_api.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-05",
            "--milestone",
            "M3",
            "--title",
            "Active CLI",
            "--owner-worker",
            "impl-3",
            "--files",
            "src/m3_cli.py",
            "--deps",
            "T-04",
        )
        pass_cmd = f'"{sys.executable}" -c "print(\'m3-ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-04",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "smoke",
            )[0],
            0,
        )

        r_code, _, r_err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(r_code, 0, r_err)
        md = self.progress_file.read_text(encoding="utf-8")

        # All 8 existing section headings remain intact
        for heading in (
            "## 1. Project Overview",
            "## 2. Task Dependency Graph (Active Milestone CPM)",
            "## 3. Active-Wave Schedule (PERT and CPM)",
            "## 4. Scope vs Completion Burnup",
            "## 5. Worker Hierarchy",
            "## 6. RAID Register",
            "## 7. Verification Evidence Ledger",
            "## 8. Plan Evolution Log",
        ):
            self.assertIn(heading, md)

        # Section 3 shows M3 active rows and compact Closed / Dropped Milestones Summary
        sec3 = md[
            md.index("## 3. Active-Wave Schedule") : md.index("## 4. Scope vs Completion Burnup")
        ]
        self.assertIn("`T-04`", sec3)
        self.assertIn("`T-05`", sec3)
        self.assertNotIn("`T-01`", sec3)
        self.assertNotIn("`T-02`", sec3)
        self.assertNotIn("`T-03`", sec3)
        self.assertIn("### Closed / Dropped Milestones Summary", sec3)
        self.assertIn("| Milestone ID | Title | Status | Done Tasks | Retired Tasks |", sec3)
        self.assertIn("| `M1` | Foundation | `closed` | 1 | 1 |", sec3)
        self.assertIn("| `M2` | Optional Scope | `dropped` | 0 | 1 |", sec3)

        # Section 7 shows only open-milestone tasks (T-04, T-05), not closed/dropped M1/M2 tasks
        sec7 = md[
            md.index("## 7. Verification Evidence Ledger") : md.index("## 8. Plan Evolution Log")
        ]
        self.assertIn("`T-04`", sec7)
        self.assertIn("`T-05`", sec7)
        self.assertNotIn("`T-01`", sec7)
        self.assertNotIn("`T-02`", sec7)
        self.assertNotIn("`T-03`", sec7)

        # Forbidden prose/syntax checks
        self.assertNotIn("gantt", md.lower())
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

    def test_model_stats_json_markdown_and_catalog_merge(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        workers_spec = [
            ("impl-a1", "implementer", "model-alpha"),
            ("impl-a2", "implementer", "model-alpha"),
            ("impl-b1", "implementer", "model-beta"),
            ("impl-u1", "implementer", "model-unlisted"),
            ("crit-1", "verifier", "model-verifier"),
        ]
        for wname, role, model in workers_spec:
            self.assertEqual(
                self.run_cli(
                    "add-worker",
                    "--name",
                    wname,
                    "--parent",
                    "coordinator",
                    "--tier",
                    "1",
                    "--role",
                    role,
                    "--model",
                    model,
                    "--workspace",
                    "share",
                )[0],
                0,
            )

        for tid, owner, fname in (
            ("T-01", "impl-a1", "src/f1.py"),
            ("T-02", "impl-a2", "src/f2.py"),
            ("T-03", "impl-a1", "src/f3.py"),
            ("T-04", "impl-b1", "src/f4.py"),
            ("T-05", "impl-u1", "src/f5.py"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-task",
                    "--id",
                    tid,
                    "--milestone",
                    "M1",
                    "--title",
                    f"Task {tid}",
                    "--owner-worker",
                    owner,
                    "--files",
                    fname,
                )[0],
                0,
            )

        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(1)"'

        # T-01 (model-alpha): first-pass done (1 pass verify, 0 fail signoffs)
        self.complete_task("T-01", verifier="crit-1")

        # T-02 (model-alpha): 1 fail verify + 1 pass verify, 1 fail signoff + 1 pass signoff -> done (not first-pass)
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-02",
                "--cmd",
                fail_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "v1",
            )[0],
            1,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-02",
                "--verifier",
                "crit-1",
                "--verdict",
                "fail",
                "--round",
                "1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-02",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "v2",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-02",
                "--verifier",
                "crit-1",
                "--verdict",
                "pass",
                "--round",
                "2",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "done")[0], 0
        )

        # T-03 (model-alpha): in_progress with 1 failed verification
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-03",
                "--cmd",
                fail_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "v1",
            )[0],
            1,
        )

        # T-04 (model-beta): 2 consecutive rejection rounds, not done
        for r in (1, 2):
            self.assertEqual(
                self.run_cli(
                    "record-signoff",
                    "--task",
                    "T-04",
                    "--verifier",
                    "crit-1",
                    "--verdict",
                    "fail",
                    "--round",
                    str(r),
                )[0],
                0,
            )

        # T-05 (model-unlisted): first-pass done
        self.complete_task("T-05", verifier="crit-1")

        # 1. JSON output without catalog
        c_json, out_json, err_json = self.run_cli("model-stats")
        self.assertEqual(c_json, 0, err_json)
        data = json.loads(out_json)
        models = data["models"]
        self.assertEqual(data["unassigned_todo_tasks"], 0)
        self.assertEqual(
            models["model-alpha"],
            {
                "tasks_total": 3,
                "tasks_done": 2,
                "first_pass_done": 1,
                "total_rejection_rounds": 1,
                "verify_runs": 4,
                "verify_failures": 2,
                "reviews_total": 0,
                "reviews_rejected": 0,
            },
        )
        self.assertEqual(
            models["model-beta"],
            {
                "tasks_total": 1,
                "tasks_done": 0,
                "first_pass_done": 0,
                "total_rejection_rounds": 2,
                "verify_runs": 0,
                "verify_failures": 0,
                "reviews_total": 0,
                "reviews_rejected": 0,
            },
        )
        self.assertEqual(
            models["model-unlisted"],
            {
                "tasks_total": 1,
                "tasks_done": 1,
                "first_pass_done": 1,
                "total_rejection_rounds": 0,
                "verify_runs": 1,
                "verify_failures": 0,
                "reviews_total": 0,
                "reviews_rejected": 0,
            },
        )
        self.assertEqual(
            models["model-verifier"],
            {
                "tasks_total": 0,
                "tasks_done": 0,
                "first_pass_done": 0,
                "total_rejection_rounds": 0,
                "verify_runs": 0,
                "verify_failures": 0,
                "reviews_total": 6,
                "reviews_rejected": 3,
            },
        )

        # 2. Markdown output
        c_md, out_md, err_md = self.run_cli("model-stats", "--format", "markdown")
        self.assertEqual(c_md, 0, err_md)
        self.assertIn("| Model | Tasks Total | Tasks Done | First-Pass Done |", out_md)
        self.assertIn("| `model-alpha` | 3 | 2 | 1 | 1 | 4 | 2 | 0 | 0 |", out_md)
        self.assertIn("| `model-beta` | 1 | 0 | 0 | 2 | 0 | 0 | 0 | 0 |", out_md)
        self.assertIn("| `model-verifier` | 0 | 0 | 0 | 0 | 0 | 0 | 6 | 3 |", out_md)
        self.assertNotIn("\x21", out_md)
        self.assertNotIn("\u2014", out_md)

        # 3. Safe catalog merge without clobbering existing fields or inventing fake entries
        catalog_path = self.root / "model-catalog.json"
        initial_catalog = {
            "schema_version": 1,
            "models": {
                "model-alpha": {
                    "display_name": "Alpha Coding",
                    "vendor": "other",
                    "strengths": ["Fast refactors"],
                },
                "model-beta": {
                    "display_name": "Beta Reasoning",
                    "vendor": "other",
                },
                "model-untouched": {
                    "display_name": "Unused Model",
                    "vendor": "other",
                },
            },
        }
        catalog_path.write_text(json.dumps(initial_catalog, indent=2), encoding="utf-8")

        c_cat, out_cat, err_cat = self.run_cli(
            "model-stats", "--catalog", str(catalog_path), file_after=True
        )
        self.assertEqual(c_cat, 0, err_cat)
        cat_payload = json.loads(out_cat)
        self.assertEqual(cat_payload["catalog_updated"], ["model-alpha", "model-beta"])
        self.assertEqual(cat_payload["unmatched_models"], ["model-unlisted", "model-verifier"])

        merged = json.loads(catalog_path.read_text(encoding="utf-8"))
        # Existing fields preserved
        self.assertEqual(merged["models"]["model-alpha"]["display_name"], "Alpha Coding")
        self.assertEqual(merged["models"]["model-alpha"]["strengths"], ["Fast refactors"])
        self.assertEqual(merged["models"]["model-alpha"]["variant_evidence"], "local_observed")
        self.assertNotIn("variant_evidence", merged["models"]["model-beta"])
        # local_stats attached accurately with by_project breakdown
        alpha_local = merged["models"]["model-alpha"]["local_stats"]
        self.assertEqual(alpha_local["tasks_total"], 3)
        self.assertEqual(alpha_local["tasks_done"], 2)
        self.assertEqual(alpha_local["first_pass_done"], 1)
        self.assertEqual(alpha_local["total_rejection_rounds"], 1)
        self.assertEqual(alpha_local["verify_runs"], 4)
        self.assertEqual(alpha_local["verify_failures"], 2)
        self.assertEqual(alpha_local["reviews_total"], 0)
        self.assertEqual(alpha_local["reviews_rejected"], 0)
        self.assertIn("DemoApp", alpha_local["by_project"])
        self.assertTrue(alpha_local["updated_at"])
        self.assertEqual(merged["models"]["model-beta"]["local_stats"]["total_rejection_rounds"], 2)
        # Unused catalog entry untouched and unlisted model not invented
        self.assertNotIn("local_stats", merged["models"]["model-untouched"])
        self.assertNotIn("model-unlisted", merged["models"])

        # Non-existent catalog path succeeds cleanly without creating a fake file
        missing_cat = self.root / "missing-catalog.json"
        c_no_cat, _, err_no_cat = self.run_cli("model-stats", "--catalog", str(missing_cat))
        self.assertEqual(c_no_cat, 0, err_no_cat)
        self.assertFalse(missing_cat.exists())

    def test_atomic_write_text_and_file_lock_safety(self) -> None:
        target = self.root / "atomic.json"
        pm_track.atomic_write_text(target, '{"ok": 1}\n')
        self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": 1}\n')
        self.assertEqual(list(self.root.glob("*.tmp")), [])

        # Failed os.replace must clean up temp file and leave original intact
        with mock.patch("pm_track_lib.storage.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                pm_track.atomic_write_text(target, '{"ok": 2}\n')
        self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": 1}\n')
        self.assertEqual(list(self.root.glob("*.tmp")), [])

        # Advisory lock prevents concurrent acquisition and times out cleanly
        lock_file = target.parent / f"{target.name}.lock"
        with pm_track.file_lock(target, timeout=1.0):
            self.assertTrue(lock_file.exists())
            with self.assertRaises(TimeoutError):
                with pm_track.file_lock(target, timeout=0.12):
                    pass

        # Thread contention: waiter acquires lock as soon as holder releases
        acquired_after_release = threading.Event()
        errors: list[BaseException] = []

        def waiter() -> None:
            try:
                with pm_track.file_lock(target, timeout=2.0):
                    acquired_after_release.set()
            except BaseException as exc:  # pragma: no cover
                errors.append(exc)

        with pm_track.file_lock(target, timeout=1.0):
            t = threading.Thread(target=waiter)
            t.start()
            time.sleep(0.1)
            self.assertFalse(acquired_after_release.is_set())
        t.join(timeout=3.0)
        self.assertEqual(errors, [])
        self.assertTrue(acquired_after_release.is_set())

        # CLI handles TimeoutError with exit code 1
        self.init_default(depth=1)
        with pm_track.file_lock(self.state_file, timeout=1.0):
            with mock.patch(
                "pm_track_lib.commands.file_lock",
                side_effect=TimeoutError("lock busy"),
            ):
                code, _, err = self.run_cli(
                    "add-milestone", "--id", "M1", "--title", "Blocked"
                )
        self.assertEqual(code, 1)
        self.assertIn("lock busy", err)

    def test_switch_model_command_and_guards(self) -> None:
        self.init_default(depth=1)
        self.assertEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "impl-a",
                "--parent",
                "coordinator",
                "--tier",
                "1",
                "--role",
                "implementer",
                "--model",
                "model-v1",
                "--workspace",
                "share",
            )[0],
            0,
        )

        # Reject missing worker, empty model, empty reason
        self.assertNotEqual(
            self.run_cli(
                "switch-model", "--name", "ghost", "--model", "model-v2", "--reason", "quota"
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "switch-model", "--name", "impl-a", "--model", "   ", "--reason", "quota"
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "switch-model", "--name", "impl-a", "--model", "model-v2", "--reason", "  "
            )[0],
            0,
        )

        # Switch twice and verify history + replan_log
        c1, _, e1 = self.run_cli(
            "switch-model",
            "--name",
            "impl-a",
            "--model",
            "model-v2",
            "--reason",
            "vendor quota exhaustion",
        )
        self.assertEqual(c1, 0, e1)
        c2, _, e2 = self.run_cli(
            "switch-model",
            "--name",
            "impl-a",
            "--model",
            "model-v3",
            "--reason",
            "faster turnaround",
            file_after=True,
        )
        self.assertEqual(c2, 0, e2)

        state = self.load_state()
        worker = state["workers"]["impl-a"]
        self.assertEqual(worker["model"], "model-v3")
        self.assertEqual(len(worker["model_history"]), 2)
        self.assertEqual(worker["model_history"][0]["from_model"], "model-v1")
        self.assertEqual(worker["model_history"][0]["to_model"], "model-v2")
        self.assertEqual(worker["model_history"][0]["reason"], "vendor quota exhaustion")
        self.assertTrue(worker["model_history"][0]["timestamp"])
        self.assertEqual(worker["model_history"][1]["from_model"], "model-v2")
        self.assertEqual(worker["model_history"][1]["to_model"], "model-v3")
        self.assertEqual(state["replan_log"][-1]["action"], "switch-model")
        self.assertEqual(state["replan_log"][-1]["target"], "impl-a")
        self.assertEqual(state["replan_log"][-1]["detail"], "model-v2 -> model-v3")

        # Reject switching a killed worker
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-a")[0], 0)
        ck, _, ek = self.run_cli(
            "switch-model",
            "--name",
            "impl-a",
            "--model",
            "model-v4",
            "--reason",
            "should fail",
        )
        self.assertNotEqual(ck, 0)
        self.assertIn("killed", ek.lower())
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_vendor_cooldown_set_clear_and_render(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        # Missing --until without --clear fails
        c_bad, _, err_bad = self.run_cli("vendor-cooldown", "--vendor", "Anthropic")
        self.assertNotEqual(c_bad, 0)
        self.assertIn("--until", err_bad)

        # Set cooldown with mixed-case vendor name (normalized lowercase)
        c1, _, e1 = self.run_cli(
            "vendor-cooldown",
            "--vendor",
            "Anthropic",
            "--until",
            "2026-12-12T06:00:00Z",
            "--reason",
            "rate limit hit",
        )
        self.assertEqual(c1, 0, e1)
        c2, _, e2 = self.run_cli(
            "vendor-cooldown",
            "--vendor",
            "OpenAI",
            "--until",
            "30m",
        )
        self.assertEqual(c2, 0, e2)

        state = self.load_state()
        self.assertIn("anthropic", state["vendor_cooldowns"])
        self.assertIn("openai", state["vendor_cooldowns"])
        self.assertEqual(
            state["vendor_cooldowns"]["anthropic"]["until"], "2026-12-12T06:00:00Z"
        )
        self.assertEqual(
            state["vendor_cooldowns"]["anthropic"]["reason"], "rate limit hit"
        )
        self.assertEqual(state["vendor_cooldowns"]["openai"]["reason"], "quota cooldown")
        self.assertTrue(state["vendor_cooldowns"]["anthropic"]["updated_at"])
        self.assertEqual(state["replan_log"][-1]["action"], "vendor-cooldown")
        self.assertEqual(state["replan_log"][-1]["target"], "openai")

        # Render includes Active Vendor Cooldowns in Section 1
        r1, _, r1_err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(r1, 0, r1_err)
        md = self.progress_file.read_text(encoding="utf-8")
        sec1 = md[md.index("## 1. Project Overview") : md.index("## 2. Task Dependency Graph")]
        self.assertIn("### Active Vendor Cooldowns", sec1)
        self.assertIn("`anthropic`", sec1)
        self.assertIn("`2026-12-12T06:00:00Z`", sec1)
        self.assertIn("rate limit hit", sec1)
        self.assertIn("`openai`", sec1)
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

        # Clear both cooldowns and verify Section 1 omits the table
        self.assertEqual(
            self.run_cli("vendor-cooldown", "--vendor", "ANTHROPIC", "--clear")[0], 0
        )
        self.assertEqual(
            self.run_cli("vendor-cooldown", "--vendor", "openai", "--clear")[0], 0
        )
        self.assertEqual(self.load_state()["vendor_cooldowns"], {})
        r2, _, r2_err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(r2, 0, r2_err)
        md_after = self.progress_file.read_text(encoding="utf-8")
        self.assertNotIn("### Active Vendor Cooldowns", md_after)

    def test_model_stats_multi_project_legacy_local_observed_verifiers_and_unassigned_todo(
        self,
    ) -> None:
        # Project A schedule
        sched_a = self.root / "project_a.json"
        self.state_file = sched_a
        self.assertEqual(
            self.run_cli(
                "init",
                "--project",
                "ProjectA",
                "--profile",
                "Focused",
                "--depth",
                "1",
            )[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        for wname, role, model in (
            ("impl-a", "implementer", "model-verified"),
            ("impl-b", "implementer", "model-unverified"),
            ("impl-idle", "implementer", "model-no-activity"),
            ("crit-a", "verifier", "model-inferred"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker",
                    "--name",
                    wname,
                    "--parent",
                    "coordinator",
                    "--tier",
                    "1",
                    "--role",
                    role,
                    "--model",
                    model,
                    "--workspace",
                    "share",
                )[0],
                0,
            )

        # Tasks: T-01 done (model-verified), T-02 done (model-unverified), T-03 todo with idle worker,
        # T-04 todo unassigned (owner not in workers), T-05 todo empty owner (tampered empty string)
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "One",
            "--owner-worker",
            "impl-a",
            "--files",
            "a.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Two",
            "--owner-worker",
            "impl-b",
            "--files",
            "b.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "Idle",
            "--owner-worker",
            "impl-idle",
            "--files",
            "c.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-04",
            "--milestone",
            "M1",
            "--title",
            "FutureUnassigned",
            "--owner-worker",
            "not-spawned-yet",
            "--files",
            "d.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-05",
            "--milestone",
            "M1",
            "--title",
            "FutureBlank",
            "--owner-worker",
            "",
            "--files",
            "e.py",
        )

        # Complete T-01 with 1 fail + 1 pass signoff by crit-a; complete T-02 first-pass by crit-a
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-a",
                "--verdict",
                "fail",
                "--round",
                "1",
            )[0],
            0,
        )
        self.complete_task("T-01", verifier="crit-a")
        self.complete_task("T-02", verifier="crit-a")

        # Catalog with legacy flat local_stats on model-verified + various variant_evidence states
        catalog_path = self.root / "catalog.json"
        catalog_data = {
            "schema_version": 1,
            "models": {
                "model-verified": {
                    "display_name": "Verified Model",
                    "variant_evidence": "variant_verified",
                    "local_stats": {
                        "tasks_total": 5,
                        "tasks_done": 4,
                        "first_pass_done": 3,
                        "total_rejection_rounds": 2,
                        "verify_runs": 6,
                        "verify_failures": 1,
                        "updated_at": "2026-01-01T00:00:00Z",
                    },
                },
                "model-unverified": {
                    "display_name": "Unverified Model",
                    "variant_evidence": "unverified",
                },
                "model-inferred": {
                    "display_name": "Inferred Verifier",
                    "variant_evidence": "inferred_from_family",
                },
                "model-no-activity": {
                    "display_name": "Idle Model",
                    "variant_evidence": "unverified",
                },
            },
        }
        catalog_path.write_text(json.dumps(catalog_data, indent=2), encoding="utf-8")

        # First merge for ProjectA
        c1, out1, err1 = self.run_cli("model-stats", "--catalog", str(catalog_path))
        self.assertEqual(c1, 0, err1)
        p1 = json.loads(out1)
        self.assertEqual(p1["unassigned_todo_tasks"], 2)
        self.assertNotIn("unknown", p1["models"])
        self.assertEqual(p1["models"]["model-inferred"]["reviews_total"], 3)
        self.assertEqual(p1["models"]["model-inferred"]["reviews_rejected"], 1)

        # Second merge for ProjectA must be idempotent (no double-counting!)
        c1b, _, err1b = self.run_cli("model-stats", "--catalog", str(catalog_path))
        self.assertEqual(c1b, 0, err1b)

        cat_after_a = json.loads(catalog_path.read_text(encoding="utf-8"))
        mv = cat_after_a["models"]["model-verified"]
        # variant_verified must NOT be downgraded
        self.assertEqual(mv["variant_evidence"], "variant_verified")
        # Legacy flat stats preserved under _legacy and summed with ProjectA
        self.assertIn("_legacy", mv["local_stats"]["by_project"])
        self.assertIn("ProjectA", mv["local_stats"]["by_project"])
        self.assertEqual(mv["local_stats"]["tasks_total"], 6)
        self.assertEqual(mv["local_stats"]["tasks_done"], 5)
        self.assertEqual(mv["local_stats"]["verify_runs"], 7)

        # unverified + inferred_from_family with observed activity upgrade to local_observed
        self.assertEqual(
            cat_after_a["models"]["model-unverified"]["variant_evidence"], "local_observed"
        )
        self.assertEqual(
            cat_after_a["models"]["model-inferred"]["variant_evidence"], "local_observed"
        )
        # model-no-activity has 0 tasks_done, 0 verify_runs, 0 reviews_total -> stays unverified
        self.assertEqual(
            cat_after_a["models"]["model-no-activity"]["variant_evidence"], "unverified"
        )

        # Project B schedule merges additively without overwriting ProjectA or _legacy
        sched_b = self.root / "project_b.json"
        self.state_file = sched_b
        self.assertEqual(
            self.run_cli(
                "init",
                "--project",
                "ProjectB",
                "--profile",
                "Focused",
                "--depth",
                "1",
            )[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-b2",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-verified",
            "--workspace",
            "share",
        )
        self.run_cli(
            "add-worker",
            "--name",
            "crit-b2",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "verifier",
            "--model",
            "model-inferred",
            "--workspace",
            "inherit",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "B task",
            "--owner-worker",
            "impl-b2",
            "--files",
            "b2.py",
        )
        self.complete_task("T-01", verifier="crit-b2")

        c2, _, err2 = self.run_cli("model-stats", "--catalog", str(catalog_path))
        self.assertEqual(c2, 0, err2)
        cat_after_b = json.loads(catalog_path.read_text(encoding="utf-8"))
        mv_b = cat_after_b["models"]["model-verified"]["local_stats"]
        self.assertEqual(set(mv_b["by_project"].keys()), {"_legacy", "ProjectA", "ProjectB"})
        # 5 (_legacy) + 1 (ProjectA) + 1 (ProjectB) = 7
        self.assertEqual(mv_b["tasks_total"], 7)
        self.assertEqual(mv_b["tasks_done"], 6)
        mi_b = cat_after_b["models"]["model-inferred"]["local_stats"]
        self.assertEqual(set(mi_b["by_project"].keys()), {"ProjectA", "ProjectB"})
        self.assertEqual(mi_b["reviews_total"], 4)
        self.assertEqual(mi_b["reviews_rejected"], 1)

    def test_gc_expanded_cleanups_archive_seq_and_repo_worktrees(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Audit", "--active")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-milestone", "--id", "M10", "--title", "Future")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-m0",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
            "--milestone",
            "M0",
        )
        self.run_cli(
            "add-worker",
            "--name",
            "impl-live",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
            "--milestone",
            "M1",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-06",
            "--milestone",
            "M0",
            "--title",
            "M0 task",
            "--owner-worker",
            "impl-m0",
            "--files",
            "src/m0.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-07",
            "--milestone",
            "M1",
            "--title",
            "Active task",
            "--owner-worker",
            "impl-live",
            "--files",
            "src/m1.py",
        )
        self.complete_task("T-06")
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-m0")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M0")[0], 0)

        art = self.root / "artifacts"
        for sub in (
            "briefs",
            "reviews",
            "logs",
            "snapshots/M0",
            "snapshots/M0-final",
            "snapshots/M01",
            "snapshots/M1",
        ):
            (art / sub).mkdir(parents=True, exist_ok=True)

        # Role-named briefs for killed vs live workers
        (art / "briefs" / "impl-m0.md").write_text("killed brief", encoding="utf-8")
        (art / "briefs" / "impl-live.md").write_text("live brief", encoding="utf-8")
        # Review variants for done task T-06 vs active T-07
        (art / "reviews" / "T-06-r1.md").write_text("r1", encoding="utf-8")
        (art / "reviews" / "T-06-cold.md").write_text("cold", encoding="utf-8")
        (art / "reviews" / "T-06-signoff.md").write_text("signoff", encoding="utf-8")
        (art / "reviews" / "T-07-cold.md").write_text("live-cold", encoding="utf-8")
        # Stage reports + excluded core/lock files + non-matching M01/M10 files
        (art / "AUDIT_M0_REPORT.md").write_text("audit m0", encoding="utf-8")
        (art / "m0_summary.md").write_text("summary m0", encoding="utf-8")
        (art / "M01_report.md").write_text("not m0", encoding="utf-8")
        (art / "M10_report.md").write_text("m10 open", encoding="utf-8")
        for core_name in (
            "REQUEST.md",
            "DECISIONS.md",
            "CONTRACTS.md",
            "PLAN.md",
            "PROGRESS.md",
            "schedule.json",
            "M0_extra.lock",
        ):
            (art / core_name).write_text("keep", encoding="utf-8")
        # Snapshot files
        (art / "snapshots" / "M0" / "s.txt").write_text("snap0", encoding="utf-8")
        (art / "snapshots" / "M0-final" / "s.txt").write_text("snap0f", encoding="utf-8")
        (art / "snapshots" / "M01" / "s.txt").write_text("snap01", encoding="utf-8")
        (art / "snapshots" / "M1" / "s.txt").write_text("snap1", encoding="utf-8")

        # Set up a real temporary git repo with one linked worktree if git is available
        repo_dir = self.root / "repo"
        linked_wt = self.root / "repo-wt-leftover"
        has_git = shutil.which("git") is not None
        if has_git:
            repo_dir.mkdir()
            for git_cmd in (
                ["git", "-C", str(repo_dir), "init"],
                ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
                ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
            ):
                subprocess.run(git_cmd, check=True, capture_output=True)
            (repo_dir / "README.md").write_text("init\n", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(repo_dir), "add", "README.md"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "-C", str(repo_dir), "commit", "-m", "initial"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_dir),
                    "worktree",
                    "add",
                    "-b",
                    "wt-leftover",
                    str(linked_wt),
                ],
                check=True,
                capture_output=True,
            )

        # Dry run without --seq emits staleness warning + worktree warning without modifying state
        gc_dry_args = [
            "gc",
            "--artifact-dir",
            str(art),
            "--dry-run",
            "--archive-closed-milestones",
        ]
        if has_git:
            gc_dry_args.extend(["--repo-dir", str(repo_dir)])
        c_dry, out_dry, err_dry = self.run_cli(*gc_dry_args)
        self.assertEqual(c_dry, 0)
        dry_data = json.loads(out_dry)
        self.assertTrue(any("last_milestone_seq" in w for w in dry_data["warnings"]))
        self.assertIn("last_milestone_seq", err_dry)
        if has_git:
            self.assertEqual(len(dry_data["linked_worktrees"]), 1)
            self.assertTrue(any("worktree" in w.lower() for w in dry_data["warnings"]))
            self.assertIn("worktree", err_dry.lower())

        # Dry run with --seq must NOT update last_milestone_seq
        c_dry_seq, _, _ = self.run_cli(
            "gc", "--artifact-dir", str(art), "--dry-run", "--seq", "30"
        )
        self.assertEqual(c_dry_seq, 0)
        self.assertEqual(self.load_state()["last_milestone_seq"], 0)

        # Real run with --archive-closed-milestones and --seq 42
        gc_real_args = [
            "gc",
            "--artifact-dir",
            str(art),
            "--archive-closed-milestones",
            "--seq",
            "42",
        ]
        if has_git:
            gc_real_args.extend(["--repo-dir", str(repo_dir)])
        c_real, out_real, _ = self.run_cli(*gc_real_args)
        self.assertEqual(c_real, 0)
        real_data = json.loads(out_real)
        # No staleness warning when --seq is provided
        self.assertFalse(any("last_milestone_seq" in w for w in real_data["warnings"]))

        # Verify removals
        self.assertFalse((art / "briefs" / "impl-m0.md").exists())
        self.assertTrue((art / "briefs" / "impl-live.md").exists())
        self.assertFalse((art / "reviews" / "T-06-r1.md").exists())
        self.assertFalse((art / "reviews" / "T-06-cold.md").exists())
        self.assertFalse((art / "reviews" / "T-06-signoff.md").exists())
        self.assertTrue((art / "reviews" / "T-07-cold.md").exists())

        # Verify stage reports archived and core/lock/non-matching files preserved
        self.assertFalse((art / "AUDIT_M0_REPORT.md").exists())
        self.assertFalse((art / "m0_summary.md").exists())
        self.assertTrue((art / "archive" / "M0" / "AUDIT_M0_REPORT.md").exists())
        self.assertTrue((art / "archive" / "M0" / "m0_summary.md").exists())
        self.assertTrue((art / "M01_report.md").exists())
        self.assertTrue((art / "M10_report.md").exists())
        for core_name in (
            "REQUEST.md",
            "DECISIONS.md",
            "CONTRACTS.md",
            "PLAN.md",
            "PROGRESS.md",
            "schedule.json",
            "M0_extra.lock",
        ):
            self.assertTrue((art / core_name).exists(), f"Core file {core_name} was moved")

        # Verify snapshots archived for M0 and M0-final only
        self.assertFalse((art / "snapshots" / "M0").exists())
        self.assertFalse((art / "snapshots" / "M0-final").exists())
        self.assertTrue((art / "archive" / "M0" / "snapshots" / "M0" / "s.txt").exists())
        self.assertTrue((art / "archive" / "M0" / "snapshots" / "M0-final" / "s.txt").exists())
        self.assertTrue((art / "snapshots" / "M01" / "s.txt").exists())
        self.assertTrue((art / "snapshots" / "M1" / "s.txt").exists())

        # Verify --seq updated state + burnup
        state = self.load_state()
        self.assertEqual(state["last_milestone_seq"], 42)
        self.assertEqual(state["burnup_history"][-1]["seq"], 42)

        # Clean up linked worktree and re-check --repo-dir reports clean
        if has_git:
            subprocess.run(
                ["git", "-C", str(repo_dir), "worktree", "remove", "--force", str(linked_wt)],
                check=True,
                capture_output=True,
            )
            c_clean, out_clean, _ = self.run_cli(
                "gc", "--artifact-dir", str(art), "--dry-run", "--repo-dir", str(repo_dir)
            )
            self.assertEqual(c_clean, 0)
            clean_data = json.loads(out_clean)
            self.assertEqual(clean_data["linked_worktrees"], [])
            self.assertEqual(clean_data["warnings"], [])

    def test_close_milestone_seq_and_staleness_warning(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "One", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Two", "--active")

        # Reject negative --seq
        c_neg, _, err_neg = self.run_cli("close-milestone", "--id", "M1", "--seq", "-1")
        self.assertNotEqual(c_neg, 0)
        self.assertIn("non-negative", err_neg)

        # Closing without --seq while last_milestone_seq == 0 emits non-blocking warning
        c1, _, err1 = self.run_cli("close-milestone", "--id", "M1")
        self.assertEqual(c1, 0)
        self.assertIn("last_milestone_seq", err1)
        self.assertEqual(self.load_state()["last_milestone_seq"], 0)

        # Closing with --seq updates last_milestone_seq and burnup_history without warning
        c2, _, err2 = self.run_cli("close-milestone", "--id", "M2", "--seq", "55")
        self.assertEqual(c2, 0)
        self.assertEqual(err2, "")
        state = self.load_state()
        self.assertEqual(state["last_milestone_seq"], 55)
        self.assertEqual(state["burnup_history"][-1]["seq"], 55)

    def test_render_plain_mermaid_without_css_or_html(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Core <b>Engine</b>",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/a.py",
            "--optimistic",
            "2",
            "--likely",
            "4",
            "--pessimistic",
            "6",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Side Docs",
            "--owner-worker",
            "impl-2",
            "--files",
            "docs/b.md",
            "--optimistic",
            "1",
            "--likely",
            "1",
            "--pessimistic",
            "1",
        )
        self.complete_task("T-01")
        rc, _, err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(rc, 0, err)
        md = self.progress_file.read_text(encoding="utf-8")

        mermaid_blocks = re.findall(r"```mermaid\n(.*?)```", md, flags=re.DOTALL)
        self.assertEqual(len(mermaid_blocks), 2)
        flow_block = mermaid_blocks[0]
        self.assertIn('T_01["T-01: Core Engine [CRIT] (100%, E=4.0)"]', flow_block)
        self.assertIn('T_02["T-02: Side Docs (0%, E=1.0)"]', flow_block)
        for block in mermaid_blocks:
            self.assertNotIn("classDef", block)
            self.assertNotIn("style ", block)
            self.assertNotRegex(block, r"#[0-9a-fA-F]{3,6}")
            self.assertNotRegex(block, r"<[^>]+>")

    def test_subprocess_cli_from_different_working_directory(self) -> None:
        other_cwd = self.root / "elsewhere"
        other_cwd.mkdir()
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPT_DIR / "pm_track.py"),
                "-f",
                str(self.state_file),
                "init",
                "--project",
                "CwdTest",
                "--profile",
                "Focused",
                "--depth",
                "1",
            ],
            cwd=str(other_cwd),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.state_file.exists())

    def test_verification_freshness_latest_fail_and_post_signoff_fail(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Freshness Check",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/a.py",
        )
        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(2)"'

        # 1. Passing verification followed by failing verification -> done must fail
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "v",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                fail_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "v",
            )[0],
            2,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-1",
                "--verdict",
                "pass",
            )[0],
            0,
        )
        c_stale_v, _, err_stale_v = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "done"
        )
        self.assertNotEqual(c_stale_v, 0)
        self.assertIn("latest verification run did not pass", err_stale_v)

        # 2. Pass verify -> fail signoff -> pass signoff (same second!) -> done must fail
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "v",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-1",
                "--verdict",
                "fail",
                "--round",
                "2",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-1",
                "--verdict",
                "pass",
                "--round",
                "3",
            )[0],
            0,
        )
        c_stale_s, _, err_stale_s = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "done"
        )
        self.assertNotEqual(c_stale_s, 0)
        self.assertIn("after failed sign-off round 2", err_stale_s)

        # 3. Re-verify pass after fail signoff -> done succeeds
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "v",
            )[0],
            0,
        )
        c_ok, _, err_ok = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "done"
        )
        self.assertEqual(c_ok, 0, err_ok)
        self.assertEqual(self.run_cli("validate")[0], 0)

        # 4. Legacy JSON without after_signoff_count falls back to timestamp comparison
        data = self.load_state()
        data["tasks"]["T-01"]["verifications"] = [
            {
                "label": "legacy",
                "cmd": "true",
                "exit_code": 0,
                "log_path": "logs/legacy.log",
                "log_sha256": "abc123",
                "timestamp": "2026-01-01T00:00:00Z",
            }
        ]
        data["tasks"]["T-01"]["signoffs"] = [
            {
                "verifier": "crit-1",
                "verdict": "fail",
                "round": 1,
                "timestamp": "2026-01-01T00:01:00Z",
            },
            {
                "verifier": "crit-1",
                "verdict": "pass",
                "round": 2,
                "timestamp": "2026-01-01T00:02:00Z",
            },
        ]
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        c_leg_fail, _, err_leg_fail = self.run_cli("validate")
        self.assertNotEqual(c_leg_fail, 0)
        self.assertIn("after failed sign-off round 1", err_leg_fail)

    def test_run_verify_log_rotation_devnull_timeout_and_check_files(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Verify Features",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/café notes.py",
        )

        # Negative timeout rejected
        c_neg, _, err_neg = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            f'"{sys.executable}" -c "print(1)"',
            "--timeout",
            "-1",
        )
        self.assertNotEqual(c_neg, 0)
        self.assertIn("non-negative", err_neg)

        # Non-overwriting -2.log / -3.log + stdin=DEVNULL non-hanging read
        stdin_cmd = f'"{sys.executable}" -c "import sys; print(repr(sys.stdin.read()))"'
        log_paths: list[str] = []
        for _ in range(3):
            c, out, err = self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                stdin_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "dup",
            )
            self.assertEqual(c, 0, err)
            rec = json.loads(out)
            log_paths.append(rec["log_path"])
            self.assertIn(b"''", Path(rec["log_path"]).read_bytes())
        self.assertEqual(Path(log_paths[0]).name, "T-01-dup.log")
        self.assertEqual(Path(log_paths[1]).name, "T-01-dup-2.log")
        self.assertEqual(Path(log_paths[2]).name, "T-01-dup-3.log")
        self.assertEqual(len(set(log_paths)), 3)

        # Timeout exit 124 (fast <1s)
        sleep_cmd = f'"{sys.executable}" -c "import time; print(\'start\', flush=True); time.sleep(5)"'
        t0 = time.monotonic()
        c_to, out_to, _ = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            sleep_cmd,
            "--log-dir",
            str(self.log_dir),
            "--label",
            "slow",
            "--timeout",
            "0.25",
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(c_to, 124)
        self.assertLess(elapsed, 4.0)
        to_rec = json.loads(out_to)
        self.assertTrue(to_rec.get("timed_out"))
        self.assertEqual(to_rec["exit_code"], 124)
        self.assertIn(b"Command timed out", Path(to_rec["log_path"]).read_bytes())

        # --check-files working-tree mode + self-exclusion + --patch mode
        if shutil.which("git") is None:
            return
        repo_dir = self.root / "verify_repo"
        repo_dir.mkdir()
        for git_cmd in (
            ["git", "-C", str(repo_dir), "init"],
            ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
            ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        ):
            subprocess.run(git_cmd, check=True, capture_output=True)
        (repo_dir / "README.md").write_text("init\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(repo_dir), "add", "README.md"], check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True
        )

        # Place schedule.json and logs INSIDE the git repo to test self-pollution exclusion
        in_repo_state = repo_dir / "schedule.json"
        in_repo_logs = repo_dir / "verify_logs"
        self.state_file = in_repo_state
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Unicode file",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/café notes.py",
        )

        # Modify ONLY the owned file with non-ASCII + space name
        (repo_dir / "src").mkdir()
        (repo_dir / "src" / "café notes.py").write_text("x = 1\n", encoding="utf-8")
        ok_cmd = f'"{sys.executable}" -c "print(\'verify-ok\')"'
        c_ok, out_ok, err_ok = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(in_repo_logs),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--label",
            "wt-ok",
        )
        self.assertEqual(c_ok, 0, err_ok)
        ok_rec = json.loads(out_ok)
        self.assertTrue(ok_rec["file_check_passed"])
        ok_log_bytes = Path(ok_rec["log_path"]).read_bytes()
        self.assertIn(b"[pm_track --check-files] PASSED", ok_log_bytes)
        self.assertEqual(ok_rec["log_sha256"], hashlib.sha256(ok_log_bytes).hexdigest())

        # Touch an unauthorized file -> forces exit 1 and file_check_passed=False
        (repo_dir / "src" / "other.py").write_text("bad = 2\n", encoding="utf-8")
        c_bad, out_bad, _ = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(in_repo_logs),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--label",
            "wt-bad",
        )
        self.assertEqual(c_bad, 1)
        bad_rec = json.loads(out_bad)
        self.assertFalse(bad_rec["file_check_passed"])
        self.assertIn(b"src/other.py", Path(bad_rec["log_path"]).read_bytes())

        # --patch mode: generate patch touching only owned file, then patch touching unauthorized file
        (repo_dir / "src" / "other.py").unlink()
        subprocess.run(
            ["git", "-C", str(repo_dir), "add", "src/café notes.py"],
            check=True,
            capture_output=True,
        )
        good_patch = self.root / "good.patch"
        diff_good = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "--cached"],
            check=True,
            capture_output=True,
        )
        good_patch.write_bytes(diff_good.stdout)

        c_pg, out_pg, err_pg = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(in_repo_logs),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--patch",
            str(good_patch),
            "--label",
            "patch-ok",
        )
        self.assertEqual(c_pg, 0, err_pg)
        self.assertTrue(json.loads(out_pg)["file_check_passed"])

        (repo_dir / "src" / "extra.py").write_text("z = 3\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(repo_dir), "add", "src/extra.py"],
            check=True,
            capture_output=True,
        )
        bad_patch = self.root / "bad.patch"
        diff_bad = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "--cached"],
            check=True,
            capture_output=True,
        )
        bad_patch.write_bytes(diff_bad.stdout)

        c_pb, out_pb, _ = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(in_repo_logs),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--patch",
            str(bad_patch),
            "--label",
            "patch-bad",
        )
        self.assertEqual(c_pb, 1)
        self.assertFalse(json.loads(out_pb)["file_check_passed"])

    def test_model_stats_switch_model_retired_filtering_and_project_disambiguation(self) -> None:
        sched_a = self.root / "dir_a" / "schedule.json"
        self.state_file = sched_a
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-1",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-v1",
            "--workspace",
            "share",
        )
        self.run_cli(
            "add-worker",
            "--name",
            "crit-1",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "verifier",
            "--model",
            "rev-v1",
            "--workspace",
            "inherit",
        )
        for tid, fpath in (
            ("T-01", "src/a.py"),
            ("T-02", "src/b.py"),
            ("T-03", "src/c.py"),
        ):
            self.run_cli(
                "add-task",
                "--id",
                tid,
                "--milestone",
                "M1",
                "--title",
                f"Task {tid}",
                "--owner-worker",
                "impl-1",
                "--files",
                fpath,
            )

        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(1)"'

        # T-01: verify fails on model-v1, review fails on rev-v1 -> switch both -> pass verify on model-v2, pass review on rev-v2 -> done
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                fail_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "r1",
            )[0],
            1,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-1",
                "--verdict",
                "fail",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "switch-model",
                "--name",
                "impl-1",
                "--model",
                "model-v2",
                "--reason",
                "quota",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "switch-model",
                "--name",
                "crit-1",
                "--model",
                "rev-v2",
                "--reason",
                "quota",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "r2",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-1",
                "--verdict",
                "pass",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0
        )

        # T-02: unworked retired task -> must be skipped
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-02",
                "--status",
                "cancelled",
                "--reason",
                "unused",
            )[0],
            0,
        )

        # T-03: worked retired task (has 1 failed verify on model-v2) -> must still be counted
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-03",
                "--cmd",
                fail_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "r1",
            )[0],
            1,
        )
        self.assertEqual(
            self.run_cli(
                "supersede-task",
                "--id",
                "T-03",
                "--status",
                "superseded",
                "--replaced-by",
                "T-01",
                "--reason",
                "merged",
            )[0],
            0,
        )

        c_ms, out_ms, err_ms = self.run_cli("model-stats")
        self.assertEqual(c_ms, 0, err_ms)
        models = json.loads(out_ms)["models"]
        # model-v1 gets the failed verify run before switch; model-v2 gets T-01 + worked retired T-03
        self.assertEqual(models["model-v1"]["verify_runs"], 1)
        self.assertEqual(models["model-v1"]["verify_failures"], 1)
        self.assertEqual(models["model-v1"]["tasks_total"], 0)
        self.assertEqual(models["model-v2"]["tasks_total"], 2)
        self.assertEqual(models["model-v2"]["tasks_done"], 1)
        self.assertEqual(models["model-v2"]["verify_runs"], 2)
        self.assertEqual(models["model-v2"]["verify_failures"], 1)
        # rev-v1 got the fail review, rev-v2 got the pass review
        self.assertEqual(models["rev-v1"]["reviews_total"], 1)
        self.assertEqual(models["rev-v1"]["reviews_rejected"], 1)
        self.assertEqual(models["rev-v2"]["reviews_total"], 1)
        self.assertEqual(models["rev-v2"]["reviews_rejected"], 0)

        # Legacy model_history fallback via resolve_worker_model
        legacy_worker = {
            "model": "m-new",
            "model_history": [
                {
                    "from_model": "m-old",
                    "to_model": "m-mid",
                    "timestamp": "2026-01-02T00:00:00Z",
                },
                {
                    "from_model": "m-mid",
                    "to_model": "m-new",
                    "timestamp": "2026-01-03T00:00:00Z",
                },
            ],
        }
        self.assertEqual(
            pm_track.resolve_worker_model(legacy_worker, "2026-01-01T12:00:00Z"), "m-old"
        )
        self.assertEqual(
            pm_track.resolve_worker_model(legacy_worker, "2026-01-02T12:00:00Z"), "m-mid"
        )
        self.assertEqual(
            pm_track.resolve_worker_model(legacy_worker, "2026-01-04T00:00:00Z"), "m-new"
        )

        # Catalog disambiguation for two different schedule.json paths with the same --project "DemoApp"
        catalog_path = self.root / "catalog.json"
        catalog_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "models": {
                        "model-v2": {"display_name": "V2", "variant_evidence": "unverified"},
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        self.assertEqual(
            self.run_cli("model-stats", "--catalog", str(catalog_path))[0], 0
        )

        # Second schedule in dir_b also named DemoApp
        sched_b = self.root / "dir_b" / "schedule.json"
        self.state_file = sched_b
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-b",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-v2",
            "--workspace",
            "share",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Second project task",
            "--owner-worker",
            "impl-b",
            "--files",
            "src/x.py",
        )
        self.complete_task("T-01")

        self.assertEqual(
            self.run_cli("model-stats", "--catalog", str(catalog_path))[0], 0
        )
        # Re-merge dir_b to verify idempotency
        self.assertEqual(
            self.run_cli("model-stats", "--catalog", str(catalog_path))[0], 0
        )

        cat_data = json.loads(catalog_path.read_text(encoding="utf-8"))
        local = cat_data["models"]["model-v2"]["local_stats"]
        by_proj = local["by_project"]
        self.assertIn("DemoApp", by_proj)
        expected_hash = hashlib.sha256(
            sched_b.resolve().as_posix().encode("utf-8")
        ).hexdigest()[:8]
        disambig_key = f"DemoApp#{expected_hash}"
        self.assertIn(disambig_key, by_proj)
        self.assertEqual(len(by_proj), 2)
        self.assertEqual(local["tasks_total"], 3)
        self.assertEqual(local["tasks_done"], 2)

    def test_close_milestone_allows_shared_worker_with_other_open_milestone_tasks(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Phase 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Phase 2", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-shared",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "M1 task",
            "--owner-worker",
            "impl-shared",
            "--files",
            "src/m1.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M2",
            "--title",
            "M2 task",
            "--owner-worker",
            "impl-shared",
            "--files",
            "src/m2.py",
        )
        self.complete_task("T-01")

        # Closing M1 must succeed because impl-shared (milestone=None) owns active T-02 in open M2
        c1, _, err1 = self.run_cli("close-milestone", "--id", "M1", "--seq", "10")
        self.assertEqual(c1, 0, err1)
        self.assertEqual(self.run_cli("validate")[0], 0)

        # After T-02 finishes, impl-shared has no remaining active tasks in open milestones -> close M2 blocks
        self.complete_task("T-02")
        c2, _, err2 = self.run_cli("close-milestone", "--id", "M2", "--seq", "20")
        self.assertNotEqual(c2, 0)
        self.assertIn("impl-shared", err2)

    def test_gc_longest_prefix_open_ms_protection_worktree_prune_and_partial_oserror(
        self,
    ) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Closed Ms", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Open Ms", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-done",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
            "--milestone",
            "M1",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-1",
            "--milestone",
            "M1",
            "--title",
            "Base task",
            "--owner-worker",
            "impl-done",
            "--files",
            "src/t1.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-1-fix",
            "--milestone",
            "M2",
            "--title",
            "Follow-up fix",
            "--owner-worker",
            "impl-live",
            "--files",
            "src/t1_fix.py",
        )
        self.complete_task("T-1")
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-done")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "5")[0], 0)

        art = self.root / "artifacts"
        for sub in ("reviews", "logs", "tmp/impl-done"):
            (art / sub).mkdir(parents=True, exist_ok=True)
        (art / "reviews" / "T-1-r1.md").write_text("done-rev", encoding="utf-8")
        (art / "reviews" / "T-1-fix-r1.md").write_text("active-rev", encoding="utf-8")
        (art / "logs" / "T-1-unit.log").write_text("done-log", encoding="utf-8")
        (art / "logs" / "T-1-fix-unit.log").write_text("active-log", encoding="utf-8")
        (art / "M1_to_M2_notes.md").write_text("cross-ms", encoding="utf-8")
        (art / "M1_report.md").write_text("m1-only", encoding="utf-8")

        # Create a real git repo with a linked worktree inside tmp/impl-done/check
        repo_dir = self.root / "gc_repo"
        has_git = shutil.which("git") is not None
        if has_git:
            repo_dir.mkdir()
            for git_cmd in (
                ["git", "-C", str(repo_dir), "init"],
                ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
                ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
            ):
                subprocess.run(git_cmd, check=True, capture_output=True)
            (repo_dir / "README.md").write_text("init\n", encoding="utf-8")
            subprocess.run(
                ["git", "-C", str(repo_dir), "add", "README.md"], check=True, capture_output=True
            )
            subprocess.run(
                ["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True
            )
            wt_path = art / "tmp" / "impl-done" / "check"
            subprocess.run(
                ["git", "-C", str(repo_dir), "worktree", "add", "-b", "wt-check", str(wt_path)],
                check=True,
                capture_output=True,
            )

        gc_args = [
            "gc",
            "--artifact-dir",
            str(art),
            "--archive-closed-milestones",
            "--seq",
            "12",
        ]
        if has_git:
            gc_args.extend(["--repo-dir", str(repo_dir)])
        c_gc, out_gc, err_gc = self.run_cli(*gc_args)
        self.assertEqual(c_gc, 0, err_gc)
        gc_payload = json.loads(out_gc)

        # Longest-prefix ownership preserved T-1-fix artifacts while cleaning T-1
        self.assertFalse((art / "reviews" / "T-1-r1.md").exists())
        self.assertTrue((art / "reviews" / "T-1-fix-r1.md").exists())
        self.assertFalse((art / "logs" / "T-1-unit.log").exists())
        self.assertTrue((art / "archive" / "M1" / "logs" / "T-1-unit.log").exists())
        self.assertTrue((art / "logs" / "T-1-fix-unit.log").exists())

        # Open milestone token M2 protected M1_to_M2_notes.md while M1_report.md archived
        self.assertTrue((art / "M1_to_M2_notes.md").exists())
        self.assertFalse((art / "M1_report.md").exists())
        self.assertTrue((art / "archive" / "M1" / "M1_report.md").exists())

        # Automatic git worktree prune cleared the deleted tmp/impl-done/check worktree
        if has_git:
            self.assertEqual(gc_payload["linked_worktrees"], [])
            self.assertEqual(gc_payload["warnings"], [])

        # Partial OSError handling: one unlink fails, another succeeds -> exit 1, succeeded recorded
        (art / "reviews" / "T-1-a.md").write_text("a", encoding="utf-8")
        (art / "reviews" / "T-1-b.md").write_text("b", encoding="utf-8")
        orig_unlink = Path.unlink

        def flaky_unlink(path_self: Path, *p_args: object, **p_kwargs: object) -> None:
            if path_self.name == "T-1-a.md":
                raise PermissionError("file locked")
            orig_unlink(path_self, *p_args, **p_kwargs)

        replan_before = len(self.load_state()["replan_log"])
        with mock.patch.object(Path, "unlink", autospec=True, side_effect=flaky_unlink):
            c_err, out_err, stderr_err = self.run_cli("gc", "--artifact-dir", str(art))
        self.assertEqual(c_err, 1)
        self.assertIn("T-1-a.md", stderr_err)
        err_payload = json.loads(out_err)
        self.assertEqual(len(err_payload["removed"]), 1)
        self.assertIn("T-1-b.md", err_payload["removed"][0])
        self.assertTrue((art / "reviews" / "T-1-a.md").exists())
        self.assertFalse((art / "reviews" / "T-1-b.md").exists())
        self.assertEqual(len(self.load_state()["replan_log"]), replan_before + 1)

    def test_set_task_status_guards_reopen_inherit_warning_and_path_safety(self) -> None:
        self.init_default(depth=1, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        # Path safety rejections in add-task
        for bad_path in ("../escape.py", "/etc/passwd", "C:\\Windows\\win.ini", "."):
            c_bad, _, err_bad = self.run_cli(
                "add-task",
                "--id",
                "T-BAD",
                "--milestone",
                "M1",
                "--title",
                "Bad",
                "--owner-worker",
                "impl-1",
                "--files",
                bad_path,
            )
            self.assertNotEqual(c_bad, 0, f"Expected rejection for {bad_path}")
            self.assertIn("Unsafe file path", err_bad)

        # Register two active inherit workers
        for w in ("impl-1", "impl-2"):
            self.assertEqual(
                self.run_cli(
                    "add-worker",
                    "--name",
                    w,
                    "--parent",
                    "coordinator",
                    "--tier",
                    "1",
                    "--role",
                    "implementer",
                    "--model",
                    "model-a",
                    "--workspace",
                    "inherit",
                )[0],
                0,
            )

        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-01",
                "--milestone",
                "M1",
                "--title",
                "Base",
                "--owner-worker",
                "impl-1",
                "--files",
                r"src\sub\..\a.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-02",
                "--milestone",
                "M1",
                "--title",
                "Dependent",
                "--owner-worker",
                "impl-2",
                "--files",
                "src/b.py",
                "--deps",
                "T-01",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task",
                "--id",
                "T-03",
                "--milestone",
                "M1",
                "--title",
                "Overlap",
                "--owner-worker",
                "impl-2",
                "--files",
                "src/a.py",
            )[0],
            0,
        )

        # Path safety rejection in update-task
        c_ubad, _, err_ubad = self.run_cli(
            "update-task", "--id", "T-02", "--files", "../../evil.py"
        )
        self.assertNotEqual(c_ubad, 0)
        self.assertIn("Unsafe file path", err_ubad)

        # Unmet dep blocks in_progress
        c_dep, _, err_dep = self.run_cli(
            "set-task-status", "--id", "T-02", "--status", "in_progress"
        )
        self.assertNotEqual(c_dep, 0)
        self.assertIn("T-01", err_dep)

        # Active file overlap blocks in_progress
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0],
            0,
        )
        c_ov, _, err_ov = self.run_cli(
            "set-task-status", "--id", "T-03", "--status", "in_progress"
        )
        self.assertNotEqual(c_ov, 0)
        self.assertIn("overlap", err_ov.lower())

        # Remove overlap on T-03 so concurrent workspace: inherit WARNING triggers with exit 0
        self.assertEqual(
            self.run_cli("update-task", "--id", "T-03", "--files", "src/c.py")[0], 0
        )
        c_warn, _, err_warn = self.run_cli(
            "set-task-status", "--id", "T-03", "--status", "in_progress"
        )
        self.assertEqual(c_warn, 0)
        self.assertIn("WARNING:", err_warn)
        self.assertIn("workspace: inherit", err_warn)
        # Validate still passes (non-blocking warning only)
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Complete T-01, test done regression guard and --reopen
        self.complete_task("T-01")
        self.assertEqual(self.load_state()["tasks"]["T-01"]["completed_model"], "model-a")

        # Unmarked regression blocked
        c_reg, _, err_reg = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "in_progress"
        )
        self.assertNotEqual(c_reg, 0)
        self.assertIn("--reopen", err_reg)

        # Start downstream T-02 -> reopen of T-01 must now be blocked
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")[0],
            0,
        )
        c_reopen_blk, _, err_reopen_blk = self.run_cli(
            "set-task-status",
            "--id",
            "T-01",
            "--status",
            "todo",
            "--reopen",
            "--reason",
            "needs fix",
        )
        self.assertNotEqual(c_reopen_blk, 0)
        self.assertIn("T-02", err_reopen_blk)

        # Move T-02 back to todo -> reopen of T-01 succeeds
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "todo")[0], 0
        )
        c_reopen_ok, _, err_reopen_ok = self.run_cli(
            "set-task-status",
            "--id",
            "T-01",
            "--status",
            "todo",
            "--reopen",
            "--reason",
            "found regression",
        )
        self.assertEqual(c_reopen_ok, 0, err_reopen_ok)
        state = self.load_state()
        self.assertEqual(state["tasks"]["T-01"]["status"], "todo")
        self.assertNotIn("completed_model", state["tasks"]["T-01"])
        self.assertEqual(state["replan_log"][-1]["action"], "reopen-task")
        self.assertEqual(state["replan_log"][-1]["detail"], "done -> todo")

        # Tampered unsafe path caught by validate
        state["tasks"]["T-02"]["files"] = ["../outside.py"]
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        c_val, _, err_val = self.run_cli("validate")
        self.assertNotEqual(c_val, 0)
        self.assertIn("unsafe file path", err_val)

    def test_windows_file_lock_non_lock_oserror_and_atomic_write_retry(self) -> None:
        target = self.root / "win_test.json"

        # 1. atomic_write_text retries transient PermissionError on win32 and succeeds on attempt 3
        real_replace = pm_track.storage.os.replace if hasattr(pm_track, "storage") else None
        from pm_track_lib import storage as storage_mod

        real_replace = storage_mod.os.replace
        calls = {"count": 0}

        def flaky_replace(src: Path, dst: Path) -> None:
            calls["count"] += 1
            if calls["count"] < 3:
                raise PermissionError("antivirus lock")
            real_replace(src, dst)

        with (
            mock.patch.object(storage_mod.sys, "platform", "win32"),
            mock.patch.object(storage_mod.os, "replace", side_effect=flaky_replace),
            mock.patch.object(storage_mod.time, "sleep") as sleep_mock,
        ):
            storage_mod.atomic_write_text(target, "hello\n")
        self.assertEqual(calls["count"], 3)
        self.assertEqual(sleep_mock.call_count, 2)
        self.assertEqual(target.read_text(encoding="utf-8"), "hello\n")

        # 2. file_lock on win32 immediately re-raises non-lock OSError without sleeping
        fake_msvcrt = mock.Mock(
            LK_NBLCK=2,
            LK_UNLCK=0,
            locking=mock.Mock(side_effect=OSError(9, "bad file descriptor")),
        )
        with (
            mock.patch.object(storage_mod.sys, "platform", "win32"),
            mock.patch.object(storage_mod, "msvcrt", fake_msvcrt, create=True),
            mock.patch.object(storage_mod.time, "sleep") as lock_sleep,
        ):
            with self.assertRaises(OSError):
                with storage_mod.file_lock(target, timeout=2.0):
                    pass
        self.assertEqual(fake_msvcrt.locking.call_count, 1)
        self.assertEqual(lock_sleep.call_count, 0)

    def test_format_md_code_and_parallel_critical_path_sigma_and_display(self) -> None:
        # format_md_code backtick escaping
        self.assertEqual(pm_track.format_md_code("plain"), "`plain`")
        self.assertEqual(pm_track.format_md_code("a`b"), "``a`b``")
        self.assertEqual(pm_track.format_md_code("`lead`"), "`` `lead` ``")
        self.assertEqual(pm_track.format_md_code("x``y"), "```x``y```")

        # Diamond DAG with two parallel critical branches of different sigma:
        # T-01: O=2, M=2, P=2 (E=2, sigma=0)
        # T-02: O=1, M=4, P=7 (E=4, sigma=1)
        # T-03: O=0, M=3, P=12 -> E=(0+12+12)/6=4, sigma=2
        # T-04: O=2, M=2, P=2 (E=2, sigma=0)
        # Total duration = 8.00; max branch sigma = 2.00 (NOT sqrt(1^2 + 2^2) = 2.24)
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Parallel", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Start",
            "--owner-worker",
            "impl-1",
            "--files",
            "a.py",
            "--optimistic",
            "2",
            "--likely",
            "2",
            "--pessimistic",
            "2",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Branch A",
            "--owner-worker",
            "impl-1",
            "--files",
            "b.py",
            "--deps",
            "T-01",
            "--optimistic",
            "1",
            "--likely",
            "4",
            "--pessimistic",
            "7",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "Branch B",
            "--owner-worker",
            "impl-2",
            "--files",
            "c.py",
            "--deps",
            "T-01",
            "--optimistic",
            "0",
            "--likely",
            "3",
            "--pessimistic",
            "12",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-04",
            "--milestone",
            "M1",
            "--title",
            "Join",
            "--owner-worker",
            "impl-2",
            "--files",
            "d.py",
            "--deps",
            "T-02,T-03",
            "--optimistic",
            "2",
            "--likely",
            "2",
            "--pessimistic",
            "2",
        )

        # Record a verification command containing backticks to test Section 7 formatting
        data = self.load_state()
        data["tasks"]["T-01"]["verifications"] = [
            {
                "label": "bt",
                "cmd": "echo `date`",
                "exit_code": 0,
                "log_path": "logs/T-01-bt.log",
                "log_sha256": "0123456789abcdef",
                "timestamp": "2026-01-01T00:00:00Z",
            }
        ]
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

        rc, _, err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(rc, 0, err)
        md = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("| Critical Path Duration (PERT) | `8.00 +/- 2.00` |", md)
        self.assertIn(
            "Critical path tasks: `T-01 -> T-02 -> T-04; T-01 -> T-03 -> T-04`.", md
        )
        self.assertIn("`` echo `date` ``", md)
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

    def test_complete_task_atomic_happy_path_skip_reason_and_rollback(self) -> None:
        self.init_default(depth=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        for wname, role, model in (
            ("impl-solo", "implementer", "model-code"),
            ("impl-busy", "implementer", "model-code"),
            ("crit-1", "verifier", "model-review"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker",
                    "--name",
                    wname,
                    "--parent",
                    "coordinator",
                    "--tier",
                    "1",
                    "--role",
                    role,
                    "--model",
                    model,
                    "--workspace",
                    "share",
                )[0],
                0,
            )

        for tid, owner, fpath in (
            ("T-01", "impl-solo", "src/solo.py"),
            ("T-02", "impl-busy", "src/busy1.py"),
            ("T-03", "impl-busy", "src/busy2.py"),
        ):
            self.run_cli(
                "add-task",
                "--id",
                tid,
                "--milestone",
                "M1",
                "--title",
                f"Task {tid}",
                "--owner-worker",
                owner,
                "--files",
                fpath,
            )

        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(1)"'

        # 1. Rollback on verification freshness failure (no passing verify yet)
        before_raw = self.state_file.read_text(encoding="utf-8")
        c_fail_v, _, err_fail_v = self.run_cli(
            "complete-task",
            "--id",
            "T-01",
            "--verifier",
            "crit-1",
            "--kill-worker",
            "--seq",
            "10",
            "--render-out",
            str(self.progress_file),
        )
        self.assertNotEqual(c_fail_v, 0)
        self.assertIn("verification", err_fail_v.lower())
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), before_raw)
        self.assertFalse(self.progress_file.exists())

        # Run passing verify on T-01, then test rollback on self-signoff
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "unit",
            )[0],
            0,
        )
        before_self = self.state_file.read_text(encoding="utf-8")
        c_self, _, err_self = self.run_cli(
            "complete-task",
            "--id",
            "T-01",
            "--verifier",
            "impl-solo",
            "--kill-worker",
        )
        self.assertNotEqual(c_self, 0)
        self.assertIn("Self-signoff rejected", err_self)
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), before_self)

        # 2. Happy path: --commit, --kill-worker, --seq, --render-out
        c_ok, out_ok, err_ok = self.run_cli(
            "complete-task",
            "--id",
            "T-01",
            "--verifier",
            "crit-1",
            "--review-file",
            "reviews/T-01-r1.md",
            "--commit",
            "deadbeef",
            "--kill-worker",
            "--seq",
            "15",
            "--render-out",
            str(self.progress_file),
        )
        self.assertEqual(c_ok, 0, err_ok)
        res_ok = json.loads(out_ok)
        self.assertEqual(res_ok["status"], "done")
        self.assertEqual(res_ok["commit"], "deadbeef")
        self.assertTrue(res_ok["worker_killed"])
        self.assertIsNone(res_ok["worker_kill_skipped_reason"])
        self.assertTrue(self.progress_file.exists())
        state = self.load_state()
        self.assertEqual(state["tasks"]["T-01"]["status"], "done")
        self.assertEqual(state["tasks"]["T-01"]["completed_model"], "model-code")
        self.assertEqual(state["tasks"]["T-01"]["signoffs"][-1]["verifier_model"], "model-review")
        self.assertEqual(state["workers"]["impl-solo"]["status"], "killed")
        self.assertEqual(state["last_milestone_seq"], 15)

        # 3. Worker still owns another active task -> worker_killed=False with clear reason
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-02",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "unit",
            )[0],
            0,
        )
        c_busy, out_busy, err_busy = self.run_cli(
            "complete-task",
            "--id",
            "T-02",
            "--verifier",
            "crit-1",
            "--kill-worker",
        )
        self.assertEqual(c_busy, 0, err_busy)
        res_busy = json.loads(out_busy)
        self.assertFalse(res_busy["worker_killed"])
        self.assertIn("T-03", res_busy["worker_kill_skipped_reason"])
        self.assertEqual(self.load_state()["workers"]["impl-busy"]["status"], "active")

        # 4. Rollback when latest verification failed
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-03",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "u1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-03",
                "--cmd",
                fail_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "u2",
            )[0],
            1,
        )
        before_fresh = self.state_file.read_text(encoding="utf-8")
        c_fresh, _, err_fresh = self.run_cli(
            "complete-task", "--id", "T-03", "--verifier", "crit-1"
        )
        self.assertNotEqual(c_fresh, 0)
        self.assertIn("latest verification run did not pass", err_fresh)
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), before_fresh)

    def test_gc_snapshot_longest_prefix_matching_and_repo_dir_help(self) -> None:
        # Verify gc --repo-dir help accurately documents worktree pruning and checks
        parser = pm_track.build_parser()
        gc_help_buf = io.StringIO()
        with contextlib.redirect_stdout(gc_help_buf):
            with self.assertRaises(SystemExit) as cm:
                parser.parse_args(["gc", "--help"])
            self.assertEqual(cm.exception.code, 0)
        gc_help = gc_help_buf.getvalue()
        self.assertIn("--repo-dir", gc_help)
        self.assertIn("prune", gc_help.lower())
        self.assertIn("--dry-run", gc_help)
        self.assertIn("leftover linked worktrees", gc_help)
        self.assertNotIn("!", gc_help)
        self.assertNotIn("\u2014", gc_help)

        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Initial", "--active")
        self.run_cli("add-milestone", "--id", "M1-fix", "--title", "Hotfix", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Core task",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/core.py",
        )
        self.complete_task("T-01")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "5")[0], 0)

        art = self.root / "snap_artifacts"
        for sub in (
            "snapshots/M1",
            "snapshots/M1-pre",
            "snapshots/M1-fix",
            "snapshots/M1-fix-v2",
        ):
            d = art / sub
            d.mkdir(parents=True, exist_ok=True)
            (d / "snap.txt").write_text(sub, encoding="utf-8")

        # Closing M1 while M1-fix is open must preserve snapshots/M1-fix/ and snapshots/M1-fix-v2/
        c1, _, err1 = self.run_cli(
            "gc",
            "--artifact-dir",
            str(art),
            "--archive-closed-milestones",
            "--seq",
            "6",
        )
        self.assertEqual(c1, 0, err1)
        self.assertFalse((art / "snapshots" / "M1").exists())
        self.assertFalse((art / "snapshots" / "M1-pre").exists())
        self.assertTrue((art / "archive" / "M1" / "snapshots" / "M1" / "snap.txt").exists())
        self.assertTrue((art / "archive" / "M1" / "snapshots" / "M1-pre" / "snap.txt").exists())
        self.assertTrue((art / "snapshots" / "M1-fix" / "snap.txt").exists())
        self.assertTrue((art / "snapshots" / "M1-fix-v2" / "snap.txt").exists())
        self.assertFalse((art / "archive" / "M1" / "snapshots" / "M1-fix").exists())
        self.assertFalse((art / "archive" / "M1" / "snapshots" / "M1-fix-v2").exists())

        # Closing M1-fix archives snapshots/M1-fix* under archive/M1-fix/snapshots/ (not archive/M1/)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1-fix", "--seq", "10")[0], 0)
        c2, _, err2 = self.run_cli(
            "gc",
            "--artifact-dir",
            str(art),
            "--archive-closed-milestones",
            "--seq",
            "11",
        )
        self.assertEqual(c2, 0, err2)
        self.assertFalse((art / "snapshots" / "M1-fix").exists())
        self.assertFalse((art / "snapshots" / "M1-fix-v2").exists())
        self.assertTrue(
            (art / "archive" / "M1-fix" / "snapshots" / "M1-fix" / "snap.txt").exists()
        )
        self.assertTrue(
            (art / "archive" / "M1-fix" / "snapshots" / "M1-fix-v2" / "snap.txt").exists()
        )
        self.assertFalse((art / "archive" / "M1" / "snapshots" / "M1-fix").exists())
        self.assertFalse((art / "archive" / "M1" / "snapshots" / "M1-fix-v2").exists())

    def test_run_verify_check_files_rename_source_base_and_patch(self) -> None:
        if shutil.which("git") is None:
            return
        repo_dir = self.root / "rename_repo"
        repo_dir.mkdir()
        for git_cmd in (
            ["git", "-C", str(repo_dir), "init"],
            ["git", "-C", str(repo_dir), "config", "user.email", "test@example.com"],
            ["git", "-C", str(repo_dir), "config", "user.name", "Test User"],
        ):
            subprocess.run(git_cmd, check=True, capture_output=True)

        (repo_dir / "old.txt").write_text("alpha\nbeta\ngamma\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo_dir), "add", "old.txt"], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-m", "initial"], check=True, capture_output=True
        )
        base_sha = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        subprocess.run(
            ["git", "-C", str(repo_dir), "mv", "old.txt", "new.txt"], check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-m", "rename old to new"],
            check=True,
            capture_output=True,
        )

        rename_patch = self.root / "rename.patch"
        diff_proc = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", base_sha, "HEAD"],
            check=True,
            capture_output=True,
        )
        rename_patch.write_bytes(diff_proc.stdout)

        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Owns only new.txt",
            "--owner-worker",
            "impl-1",
            "--files",
            "new.txt",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Owns both old and new",
            "--owner-worker",
            "impl-2",
            "--files",
            "old.txt,new.txt",
        )

        ok_cmd = f'"{sys.executable}" -c "print(\'ok\')"'

        # 1. --base mode catches unauthorized rename source old.txt
        c_base, out_base, _ = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(self.log_dir),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--base",
            base_sha,
            "--label",
            "base-rename",
        )
        self.assertEqual(c_base, 1)
        base_rec = json.loads(out_base)
        self.assertFalse(base_rec["file_check_passed"])
        self.assertIn(b"old.txt", Path(base_rec["log_path"]).read_bytes())

        # 2. --patch mode catches unauthorized rename source old.txt
        c_patch, out_patch, _ = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(self.log_dir),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--patch",
            str(rename_patch),
            "--label",
            "patch-rename",
        )
        self.assertEqual(c_patch, 1)
        patch_rec = json.loads(out_patch)
        self.assertFalse(patch_rec["file_check_passed"])
        self.assertIn(b"old.txt", Path(patch_rec["log_path"]).read_bytes())

        # 3. Task owning both old.txt and new.txt passes in both --base and --patch modes
        c_base_ok, out_base_ok, err_base_ok = self.run_cli(
            "run-verify",
            "--task",
            "T-02",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(self.log_dir),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--base",
            base_sha,
            "--label",
            "base-rename-ok",
        )
        self.assertEqual(c_base_ok, 0, err_base_ok)
        self.assertTrue(json.loads(out_base_ok)["file_check_passed"])

        c_patch_ok, out_patch_ok, err_patch_ok = self.run_cli(
            "run-verify",
            "--task",
            "T-02",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(self.log_dir),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--patch",
            str(rename_patch),
            "--label",
            "patch-rename-ok",
        )
        self.assertEqual(c_patch_ok, 0, err_patch_ok)
        self.assertTrue(json.loads(out_patch_ok)["file_check_passed"])

        # 4. C-quoted non-ASCII + space rename patch also catches unauthorized source
        (repo_dir / "old café.txt").write_text("unicode\ncontent\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(repo_dir), "add", "old café.txt"], check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-m", "add unicode file"],
            check=True,
            capture_output=True,
        )
        uni_base = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        subprocess.run(
            ["git", "-C", str(repo_dir), "mv", "old café.txt", "new café.txt"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-m", "rename unicode file"],
            check=True,
            capture_output=True,
        )
        uni_patch = self.root / "unicode_rename.patch"
        uni_diff = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", uni_base, "HEAD"],
            check=True,
            capture_output=True,
        )
        uni_patch.write_bytes(uni_diff.stdout)

        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "Owns only new unicode file",
            "--owner-worker",
            "impl-3",
            "--files",
            "new café.txt",
        )
        c_uni, out_uni, _ = self.run_cli(
            "run-verify",
            "--task",
            "T-03",
            "--cmd",
            ok_cmd,
            "--log-dir",
            str(self.log_dir),
            "--repo-dir",
            str(repo_dir),
            "--check-files",
            "--patch",
            str(uni_patch),
            "--label",
            "patch-unicode-rename",
        )
        self.assertEqual(c_uni, 1)
        uni_rec = json.loads(out_uni)
        self.assertFalse(uni_rec["file_check_passed"])
        self.assertIn("old café.txt".encode("utf-8"), Path(uni_rec["log_path"]).read_bytes())

    def test_dag_aware_overlap_directory_and_glob_scopes(self) -> None:
        # Unit checks on scope matching and overlap helpers
        self.assertFalse(pm_track.is_glob_pattern("shaders/sky.vert"))
        self.assertTrue(pm_track.is_glob_pattern("shaders/*.frag"))
        self.assertTrue(pm_track.path_matches_scope("shaders/sub/sky.frag", "shaders"))
        self.assertTrue(pm_track.path_matches_scope("assets/models/tree/oak.obj", "assets/models/"))
        self.assertFalse(pm_track.path_matches_scope("shaders_extra/sky.frag", "shaders"))
        self.assertTrue(pm_track.path_matches_scope("a/b.py", "a/**/b.py"))
        self.assertTrue(pm_track.path_matches_scope("a/x/y/b.py", "a/**/b.py"))
        self.assertTrue(pm_track.path_matches_scope("assets/models/sub/mesh.obj", "assets/models/**"))
        self.assertTrue(pm_track.path_matches_scope("shaders/sky.frag", "shaders/*.frag"))
        self.assertFalse(pm_track.path_matches_scope("shaders/sub/sky.frag", "shaders/*.frag"))
        self.assertTrue(pm_track.path_matches_scope("shaders/s1.frag", "shaders/s?.frag"))
        self.assertTrue(pm_track.path_matches_scope("shaders/s2.frag", "shaders/s[12].frag"))
        self.assertFalse(pm_track.path_matches_scope("shaders/s3.frag", "shaders/s[12].frag"))

        self.assertFalse(pm_track.scopes_overlap("shaders/sky.vert", "shaders/*.frag"))
        self.assertTrue(pm_track.scopes_overlap("shaders", "shaders/*.frag"))
        self.assertFalse(pm_track.scopes_overlap("shaders/*.vert", "shaders/*.frag"))
        self.assertTrue(pm_track.scopes_overlap("shaders/*.vert", "shaders/sky*.vert"))
        self.assertTrue(pm_track.scopes_overlap("assets/**", "assets/models/*.obj"))
        self.assertFalse(pm_track.scopes_overlap("assets/*.obj", "shaders/*.obj"))
        self.assertTrue(pm_track.scopes_overlap("assets/models", "assets/models/hero.glb"))

        # DAG ancestors
        anc = pm_track.compute_dag_ancestors(
            ["T-01", "T-02", "T-03", "T-04"],
            {"T-01": [], "T-02": ["T-01"], "T-03": ["T-02"], "T-04": []},
        )
        self.assertEqual(anc["T-01"], set())
        self.assertEqual(anc["T-02"], {"T-01"})
        self.assertEqual(anc["T-03"], {"T-01", "T-02"})
        self.assertEqual(anc["T-04"], set())

        # Schedule-level DAG-aware concurrent ownership checks
        self.init_default(depth=1, wip_author=4, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Shaders", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Vertex pass",
            "--owner-worker",
            "impl-1",
            "--files",
            "shaders/*.vert",
        )
        # Sequential dependent task owning same glob is valid
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Vertex optimize",
            "--owner-worker",
            "impl-2",
            "--files",
            "shaders/sky.vert",
            "--deps",
            "T-01",
        )
        # Disjoint sibling glob is valid concurrently
        self.run_cli(
            "add-task",
            "--id",
            "T-03",
            "--milestone",
            "M1",
            "--title",
            "Fragment pass",
            "--owner-worker",
            "impl-3",
            "--files",
            "shaders/*.frag",
        )
        c_val_ok, _, e_val_ok = self.run_cli("validate")
        self.assertEqual(c_val_ok, 0, e_val_ok)

        # Concurrent task owning directory "shaders" overlaps both T-01 and T-03
        self.run_cli(
            "add-task",
            "--id",
            "T-04",
            "--milestone",
            "M1",
            "--title",
            "All shaders",
            "--owner-worker",
            "impl-4",
            "--files",
            "shaders",
        )
        c_val_bad, _, e_val_bad = self.run_cli("validate")
        self.assertNotEqual(c_val_bad, 0)
        self.assertIn("[ownership]", e_val_bad)
        self.assertIn("T-04", e_val_bad)

        # Active in_progress overlap check blocks T-04 while T-03 is in_progress
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-03", "--status", "in_progress")[0], 0
        )
        c_act_ov, _, e_act_ov = self.run_cli(
            "set-task-status", "--id", "T-04", "--status", "in_progress"
        )
        self.assertNotEqual(c_act_ov, 0)
        self.assertIn("overlap", e_act_ov.lower())

        # Large files update (>8 paths combined) records compact summary in replan_log
        many_files = ",".join(f"src/mod_{i:02d}.py" for i in range(10))
        c_big, _, e_big = self.run_cli(
            "update-task",
            "--id",
            "T-04",
            "--files",
            many_files,
            "--reason",
            "expand module scope",
        )
        self.assertEqual(c_big, 0, e_big)
        detail = self.load_state()["replan_log"][-1]["detail"]
        self.assertIn("files: +10 / -1 path(s) (total 10; sample:", detail)

    def test_reopen_cascade_and_post_reopen_freshness(self) -> None:
        self.init_default(depth=1, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "impl-1",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
        )
        for tid, dep in (("T-01", ""), ("T-02", "T-01"), ("T-03", "T-02")):
            args = [
                "add-task",
                "--id",
                tid,
                "--milestone",
                "M1",
                "--title",
                f"Task {tid}",
                "--owner-worker",
                "impl-1",
                "--files",
                f"src/{tid.lower()}.py",
            ]
            if dep:
                args.extend(["--deps", dep])
            self.assertEqual(self.run_cli(*args)[0], 0)
            self.complete_task(tid)

        # Reopening T-01 without --cascade fails and suggests --cascade
        c_no_cas, _, e_no_cas = self.run_cli(
            "set-task-status",
            "--id",
            "T-01",
            "--status",
            "todo",
            "--reopen",
            "--reason",
            "bug found",
        )
        self.assertNotEqual(c_no_cas, 0)
        self.assertIn("--cascade", e_no_cas)
        self.assertIn("T-02", e_no_cas)
        self.assertIn("T-03", e_no_cas)

        # Reopening T-01 with --cascade resets T-02 and T-03 to todo and sets freshness counts
        c_cas, _, e_cas = self.run_cli(
            "set-task-status",
            "--id",
            "T-01",
            "--status",
            "in_progress",
            "--reopen",
            "--cascade",
            "--reason",
            "contract fix",
        )
        self.assertEqual(c_cas, 0, e_cas)
        state = self.load_state()
        self.assertEqual(state["tasks"]["T-01"]["status"], "in_progress")
        self.assertEqual(state["tasks"]["T-02"]["status"], "todo")
        self.assertEqual(state["tasks"]["T-03"]["status"], "todo")
        for tid in ("T-01", "T-02", "T-03"):
            self.assertNotIn("completed_model", state["tasks"][tid])
            self.assertEqual(state["tasks"][tid]["reopened_at_verify_count"], 1)
            self.assertEqual(state["tasks"][tid]["reopened_at_signoff_count"], 1)
            self.assertTrue(state["tasks"][tid]["reopened_at"])
        self.assertEqual(state["replan_log"][-1]["action"], "reopen-cascade")

        # Cannot mark T-01 done without BOTH fresh verification AND fresh sign-off
        c_stale, _, e_stale = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertNotEqual(c_stale, 0)
        self.assertIn("fresh passing verification run after reopen", e_stale)
        self.assertIn("fresh passing independent sign-off after reopen", e_stale)

        # Add fresh verification only -> still blocked on fresh sign-off
        pass_cmd = f'"{sys.executable}" -c "print(\'fresh-ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--cmd",
                pass_cmd,
                "--log-dir",
                str(self.log_dir),
                "--label",
                "fresh",
            )[0],
            0,
        )
        c_nosign, _, e_nosign = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertNotEqual(c_nosign, 0)
        self.assertIn("fresh passing independent sign-off after reopen", e_nosign)

        # Add fresh independent sign-off -> T-01 completes cleanly
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-fresh",
                "--verdict",
                "pass",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0
        )

        # Transitive active downstream task blocks reopen even with --cascade
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")[0], 0
        )
        c_blk, _, e_blk = self.run_cli(
            "set-task-status",
            "--id",
            "T-01",
            "--status",
            "todo",
            "--reopen",
            "--cascade",
            "--reason",
            "blocked by active child",
        )
        self.assertNotEqual(c_blk, 0)
        self.assertIn("T-02", e_blk)

    def test_verify_log_standalone_check_files_and_complete_task_verify_log(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Verify", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Shader work",
            "--owner-worker",
            "impl-1",
            "--files",
            "shaders/*.frag",
        )

        # Reject run-verify with none of --cmd, --verify-log, or --check-files
        c_none, _, e_none = self.run_cli("run-verify", "--task", "T-01")
        self.assertNotEqual(c_none, 0)
        self.assertIn("--verify-log", e_none)

        # Missing and empty --verify-log rejected
        c_miss, _, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--verify-log", str(self.root / "missing.log")
        )
        self.assertNotEqual(c_miss, 0)
        empty_log = self.root / "empty.log"
        empty_log.write_bytes(b"")
        c_emp, _, e_emp = self.run_cli(
            "run-verify", "--task", "T-01", "--verify-log", str(empty_log)
        )
        self.assertNotEqual(c_emp, 0)
        self.assertIn("empty", e_emp.lower())

        # Record a failed sign-off, then verify stale --verify-log is rejected
        self.assertEqual(
            self.run_cli(
                "record-signoff",
                "--task",
                "T-01",
                "--verifier",
                "crit-1",
                "--verdict",
                "fail",
            )[0],
            0,
        )
        stale_log = self.root / "stale.log"
        stale_log.write_text("old remote output\n", encoding="utf-8")
        old_epoch = time.time() - 3600.0
        os.utime(stale_log, (old_epoch, old_epoch))
        c_stale, _, e_stale = self.run_cli(
            "run-verify", "--task", "T-01", "--verify-log", str(stale_log)
        )
        self.assertNotEqual(c_stale, 0)
        self.assertIn("stale", e_stale.lower())

        # Fresh --verify-log succeeds and records real SHA-256
        fresh_log = self.root / "remote_gpu.log"
        fresh_bytes = b"ALL 42 GPU TESTS PASSED\n"
        fresh_log.write_bytes(fresh_bytes)
        c_ok, out_ok, e_ok = self.run_cli(
            "run-verify",
            "--task",
            "T-01",
            "--verify-log",
            str(fresh_log),
            "--cmd",
            "pytest tests/gpu",
        )
        self.assertEqual(c_ok, 0, e_ok)
        rec = json.loads(out_ok)
        self.assertEqual(rec["cmd"], "pytest tests/gpu")
        self.assertEqual(rec["log_sha256"], hashlib.sha256(fresh_bytes).hexdigest())
        self.assertEqual(rec["exit_code"], 0)

        # Standalone --check-files and complete-task --verify-log with git repo
        if shutil.which("git") is not None:
            repo = self.root / "repo"
            repo.mkdir()
            for gcmd in (
                ["git", "-C", str(repo), "init"],
                ["git", "-C", str(repo), "config", "user.email", "t@example.com"],
                ["git", "-C", str(repo), "config", "user.name", "Tester"],
            ):
                subprocess.run(gcmd, check=True, capture_output=True)
            (repo / "shaders").mkdir()
            (repo / "shaders" / "sky.frag").write_text("v1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
            subprocess.run(
                ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
            )
            (repo / "shaders" / "sky.frag").write_text("v2\n", encoding="utf-8")

            c_cf, out_cf, e_cf = self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--check-files",
                "--repo-dir",
                str(repo),
                "--log-dir",
                str(self.log_dir),
                "--label",
                "scope",
            )
            self.assertEqual(c_cf, 0, e_cf)
            cf_rec = json.loads(out_cf)
            self.assertEqual(cf_rec["cmd"], "[pm_track --check-files]")
            self.assertTrue(cf_rec["file_check_passed"])

            # Add unauthorized file and verify complete-task --verify-log --check-files rolls back
            (repo / "shaders" / "bad.vert").write_text("oops\n", encoding="utf-8")
            state_before = self.state_file.read_text(encoding="utf-8")
            c_fail_comp, _, e_fail_comp = self.run_cli(
                "complete-task",
                "--id",
                "T-01",
                "--verifier",
                "crit-1",
                "--verify-log",
                str(fresh_log),
                "--verify-cmd",
                "ssh gpu pytest",
                "--check-files",
                "--repo-dir",
                str(repo),
            )
            self.assertNotEqual(c_fail_comp, 0)
            self.assertIn("bad.vert", e_fail_comp)
            self.assertEqual(self.state_file.read_text(encoding="utf-8"), state_before)

            # Remove unauthorized file -> complete-task --verify-log --check-files succeeds atomically
            (repo / "shaders" / "bad.vert").unlink()
            c_good_comp, out_good_comp, e_good_comp = self.run_cli(
                "complete-task",
                "--id",
                "T-01",
                "--verifier",
                "crit-1",
                "--verify-log",
                str(fresh_log),
                "--verify-cmd",
                "ssh gpu pytest",
                "--check-files",
                "--repo-dir",
                str(repo),
            )
            self.assertEqual(c_good_comp, 0, e_good_comp)
            self.assertEqual(json.loads(out_good_comp)["status"], "done")
            self.assertEqual(self.run_cli("validate")[0], 0)

    def test_remote_ssh_git_init_verify_and_gc(self) -> None:
        code, _, err = self.run_cli(
            "init",
            "--project",
            "RemoteProj",
            "--profile",
            "Focused",
            "--depth",
            "1",
            "--ssh-host",
            "gpu-node",
            "--repo-dir",
            "/srv/work/demo repo",
        )
        self.assertEqual(code, 0, err)
        state = self.load_state()
        self.assertEqual(state["ssh_host"], "gpu-node")
        self.assertEqual(state["repo_dir"], "/srv/work/demo repo")

        self.run_cli("add-milestone", "--id", "M1", "--title", "Remote", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Kernel",
            "--owner-worker",
            "impl-1",
            "--files",
            "kernels/*.cu",
        )

        captured_cmds: list[list[str]] = []

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            captured_cmds.append(list(cmd))
            remote_str = cmd[-1]
            if "rev-parse" in remote_str:
                return subprocess.CompletedProcess(cmd, 0, b"/srv/work/demo repo\n", b"")
            if "status" in remote_str:
                return subprocess.CompletedProcess(cmd, 0, b" M kernels/step.cu\x00", b"")
            if "diff" in remote_str:
                return subprocess.CompletedProcess(cmd, 0, b"kernels/step.cu\x00", b"")
            if "worktree prune" in remote_str:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if "worktree list" in remote_str:
                out = (
                    b"worktree /srv/work/demo repo\n"
                    b"HEAD 1111111\n\n"
                    b"worktree /srv/work/wt-impl-1\n"
                    b"HEAD 2222222\n"
                )
                return subprocess.CompletedProcess(cmd, 0, out, b"")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with mock.patch("shutil.which", return_value="/usr/bin/ssh"), mock.patch(
            "subprocess.run", side_effect=fake_run
        ):
            c_v, out_v, e_v = self.run_cli(
                "run-verify",
                "--task",
                "T-01",
                "--check-files",
                "--base",
                "HEAD~1",
                "--log-dir",
                str(self.log_dir),
            )
            self.assertEqual(c_v, 0, e_v)
            self.assertTrue(json.loads(out_v)["file_check_passed"])

            art = self.root / "art"
            art.mkdir()
            c_gc, out_gc, _ = self.run_cli("gc", "--artifact-dir", str(art))
            self.assertEqual(c_gc, 0)
            gc_payload = json.loads(out_gc)
            self.assertEqual(gc_payload["linked_worktrees"], ["/srv/work/wt-impl-1"])

        self.assertGreaterEqual(len(captured_cmds), 5)
        for cmd in captured_cmds:
            self.assertEqual(cmd[:4], ["ssh", "-o", "BatchMode=yes", "gpu-node"])
            self.assertIn("'/srv/work/demo repo'", cmd[4])
            self.assertNotIn("\\", cmd[4])

    def test_vendor_cooldown_guards_switch_noop_and_check_quota(self) -> None:
        # Unit checks on vendor inference and expiry parsing
        self.assertEqual(pm_track.infer_model_vendor("claude-sonnet-4-6"), "anthropic")
        self.assertEqual(pm_track.infer_model_vendor("gemini-3.1-pro-high"), "google")
        self.assertEqual(pm_track.infer_model_vendor("gpt-5.4"), "openai")
        self.assertEqual(pm_track.infer_model_vendor("o3-mini"), "openai")
        self.assertEqual(
            pm_track.infer_model_vendor("custom-model", {"custom-model": {"vendor": "custom"}}),
            "custom",
        )
        from datetime import datetime, timezone

        base_dt = datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            pm_track.parse_cooldown_expiry("2h30m", now_dt=base_dt),
            "2026-12-14T02:30:00Z",
        )
        self.assertEqual(
            pm_track.parse_cooldown_expiry("152h43m6s", now_dt=base_dt),
            "2026-12-20T08:43:06Z",
        )
        self.assertEqual(
            pm_track.parse_cooldown_expiry("2099-01-01T00:00:00Z"),
            "2099-01-01T00:00:00Z",
        )
        self.assertTrue(
            pm_track.is_cooldown_active(
                {"until": "2099-01-01T00:00:00Z"}, now_iso="2026-12-14T00:00:00Z"
            )
        )
        self.assertFalse(
            pm_track.is_cooldown_active(
                {"until": "2020-01-01T00:00:00Z"}, now_iso="2026-12-14T00:00:00Z"
            )
        )

        self.init_default(depth=1)
        self.assertEqual(
            self.run_cli(
                "vendor-cooldown",
                "--vendor",
                "anthropic",
                "--until",
                "2099-01-01T00:00:00Z",
                "--reason",
                "quota depleted",
            )[0],
            0,
        )
        guards_file = Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"])
        self.assertTrue(guards_file.exists())

        # add-worker blocked for anthropic model unless --force
        c_blk, _, e_blk = self.run_cli(
            "add-worker",
            "--name",
            "impl-c",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "claude-sonnet-4-6",
            "--workspace",
            "share",
        )
        self.assertNotEqual(c_blk, 0)
        self.assertIn("cooldown", e_blk.lower())

        # Adding non-cooled-down vendor works
        self.assertEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "impl-g",
                "--parent",
                "coordinator",
                "--tier",
                "1",
                "--role",
                "implementer",
                "--model",
                "gemini-3.1-pro-high",
                "--workspace",
                "share",
            )[0],
            0,
        )

        # switch-model rejects no-op and rejects cooled-down vendor unless --force
        c_noop, _, e_noop = self.run_cli(
            "switch-model",
            "--name",
            "impl-g",
            "--model",
            "gemini-3.1-pro-high",
            "--reason",
            "same",
        )
        self.assertNotEqual(c_noop, 0)
        self.assertIn("already using", e_noop.lower())

        c_sw_blk, _, _ = self.run_cli(
            "switch-model",
            "--name",
            "impl-g",
            "--model",
            "claude-opus-4-6",
            "--reason",
            "try blocked",
        )
        self.assertNotEqual(c_sw_blk, 0)
        self.assertEqual(
            self.run_cli(
                "switch-model",
                "--name",
                "impl-g",
                "--model",
                "claude-opus-4-6",
                "--reason",
                "forced override",
                "--force",
            )[0],
            0,
        )

        # check-quota: does not shorten existing anthropic 2099 cooldown, adds google + openai -> all exhausted
        models_payload = {
            "models": [
                {"model": "claude-sonnet-4-6", "quota_remaining_pct": 0, "quota_resets": "1h"},
                {"model": "gemini-3.1-pro-high", "quota_remaining_pct": 2, "quota_resets": "30m"},
                {"model": "gpt-5.4", "quota_remaining_pct": 5, "quota_resets": "45m"},
            ]
        }
        c_q1, out_q1, e_q1 = self.run_cli(
            "check-quota", "--models-json", json.dumps(models_payload)
        )
        self.assertEqual(c_q1, 0, e_q1)
        q1 = json.loads(out_q1)
        self.assertTrue(q1["all_vendors_exhausted"])
        self.assertIsNotNone(q1["paused_until"])
        self.assertIsNotNone(q1["sleep_seconds"])
        state = self.load_state()
        # Anthropic kept its later 2099 expiry (never shortened!)
        self.assertEqual(state["vendor_cooldowns"]["anthropic"]["expires_at"], "2099-01-01T00:00:00Z")
        self.assertIn("google", state["vendor_cooldowns"])
        self.assertIn("openai", state["vendor_cooldowns"])
        self.assertEqual(state["paused_until"], q1["paused_until"])

        # Add an expired cooldown and verify --clear-recovered clears only expired entries
        state["vendor_cooldowns"]["legacy"] = {
            "until": "2020-01-01T00:00:00Z",
            "expires_at": "2020-01-01T00:00:00Z",
            "reason": "old",
            "updated_at": "2020-01-01T00:00:00Z",
        }
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

        models_file = self.root / "models.json"
        models_file.write_text(
            json.dumps(
                {
                    "models": ["claude-sonnet-4-6", "gemini-3.1-pro-high"],
                    "quotas": {
                        "claude-sonnet-4-6": {"remaining_pct": 0, "quota_resets": "2h"},
                        "gemini-3.1-pro-high": {"remaining_pct": 80},
                    },
                }
            ),
            encoding="utf-8",
        )
        # Clear google first so google is open
        self.assertEqual(
            self.run_cli("vendor-cooldown", "--vendor", "google", "--clear")[0], 0
        )
        c_q2, out_q2, e_q2 = self.run_cli(
            "check-quota", "--models-json", str(models_file), "--clear-recovered"
        )
        self.assertEqual(c_q2, 0, e_q2)
        q2 = json.loads(out_q2)
        self.assertFalse(q2["all_vendors_exhausted"])
        self.assertIn("legacy", q2["cleared_vendors"])
        self.assertNotIn("anthropic", q2["cleared_vendors"])
        self.assertIsNone(q2["paused_until"])
        self.assertNotIn("paused_until", self.load_state())

    def test_monotonic_seq_burnup_dedup_and_progress_compaction(self) -> None:
        self.init_default(depth=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "ClosedWave", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "OpenWave", "--active")
        self.run_cli(
            "add-worker",
            "--name",
            "lead-old",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "lead",
            "--model",
            "model-a",
            "--workspace",
            "inherit",
            "--milestone",
            "M1",
        )
        self.run_cli(
            "add-worker",
            "--name",
            "impl-old",
            "--parent",
            "lead-old",
            "--tier",
            "2",
            "--role",
            "implementer",
            "--model",
            "model-a",
            "--workspace",
            "share",
            "--milestone",
            "M1",
        )
        self.run_cli(
            "add-worker",
            "--name",
            "impl-live",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "implementer",
            "--model",
            "model-b",
            "--workspace",
            "share",
            "--milestone",
            "M2",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Old task",
            "--owner-worker",
            "impl-old",
            "--files",
            "src/old.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M2",
            "--title",
            "Live task",
            "--owner-worker",
            "impl-live",
            "--files",
            "src/live.py",
        )
        self.complete_task("T-01")
        self.run_cli("kill-worker", "--name", "impl-old")
        self.run_cli("kill-worker", "--name", "lead-old")

        # Set seq=10, then verify decreasing seq is rejected across set-seq, close-milestone, complete-task, gc
        self.assertEqual(self.run_cli("set-seq", "--seq", "10")[0], 0)
        self.assertEqual(self.run_cli("set-seq", "--seq", "10")[0], 0)
        self.assertEqual(len(self.load_state()["burnup_history"]), 1)

        self.assertNotEqual(self.run_cli("set-seq", "--seq", "9")[0], 0)
        self.assertNotEqual(
            self.run_cli("close-milestone", "--id", "M1", "--seq", "5")[0], 0
        )
        art = self.root / "art"
        art.mkdir()
        self.assertNotEqual(
            self.run_cli("gc", "--artifact-dir", str(art), "--seq", "8")[0], 0
        )
        self.assertEqual(
            self.run_cli("close-milestone", "--id", "M1", "--seq", "12")[0], 0
        )

        # Inject legacy out-of-order + flat burnup points and 25 non-gc + 3 gc replan_log rows
        state = self.load_state()
        state["burnup_history"] = [
            {"seq": 1, "timestamp": "2026-01-01T00:00:00Z", "total_tasks": 5, "done_tasks": 0},
            {"seq": 2, "timestamp": "2026-01-01T00:01:00Z", "total_tasks": 5, "done_tasks": 1},
            {"seq": 2, "timestamp": "2026-01-01T00:02:00Z", "total_tasks": 5, "done_tasks": 1},
            {"seq": 1, "timestamp": "2026-01-01T00:03:00Z", "total_tasks": 5, "done_tasks": 0},
            {"seq": 3, "timestamp": "2026-01-01T00:04:00Z", "total_tasks": 5, "done_tasks": 1},
            {"seq": 4, "timestamp": "2026-01-01T00:05:00Z", "total_tasks": 5, "done_tasks": 1},
            {"seq": 5, "timestamp": "2026-01-01T00:06:00Z", "total_tasks": 5, "done_tasks": 2},
        ]
        state["replan_log"] = [
            {
                "timestamp": f"2026-01-01T00:{i:02d}:00Z",
                "action": "gc" if i in (1, 5, 10) else "update-task",
                "target": f"T-{i:02d}",
                "detail": ("x" * 300) if i == 25 else f"change {i}",
                "reason": ("r" * 280) if i == 25 else f"reason {i}",
            }
            for i in range(1, 29)
        ]
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

        c_ren, _, e_ren = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(c_ren, 0, e_ren)
        md = self.progress_file.read_text(encoding="utf-8")

        # Section 4: seq-1, seq-2, seq-4, seq-5 (dup seq-2 collapsed, out-of-order seq-1 dropped, interior flat seq-3 dropped)
        sec4 = md[md.index("## 4. Scope vs Completion Burnup") : md.index("## 5. Worker Hierarchy")]
        self.assertIn('x-axis ["seq-1", "seq-2", "seq-4", "seq-5"]', sec4)

        # Section 5: killed M1 workers omitted, impl-live kept
        sec5 = md[md.index("## 5. Worker Hierarchy") : md.index("## 6. RAID Register")]
        self.assertIn("impl-live", sec5)
        self.assertNotIn("impl-old", sec5)
        self.assertNotIn("lead-old", sec5)
        self.assertIn(
            "Historical killed workers from closed or dropped milestones omitted: 2.", sec5
        )

        # Section 8: 3 gc rows omitted, 25 non-gc rows -> latest 20 shown + 5 older omitted + 240-char cap
        sec8 = md[md.index("## 8. Plan Evolution Log") :]
        self.assertIn("Omitted 3 routine gc log entries.", sec8)
        self.assertIn(
            "Omitted 5 older evolution entries recorded in schedule.json.", sec8
        )
        self.assertNotIn("| `gc` |", sec8)
        self.assertNotIn("x" * 250, sec8)
        self.assertIn("...", sec8)
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

    def test_gc_expanded_wave_reviews_recursive_logs_and_doc_archiving(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "WaveOne", "--active")
        self.run_cli("add-milestone", "--id", "M10", "--title", "WaveTen", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Closed task",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/m1.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M10",
            "--title",
            "Open task",
            "--owner-worker",
            "impl-2",
            "--files",
            "src/m10.py",
        )
        self.complete_task("T-01")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "10")[0], 0)

        art = self.root / "artifacts"
        for sub in ("reviews", "briefs", "logs/m1_captures", "logs/m10_captures"):
            (art / sub).mkdir(parents=True, exist_ok=True)

        # Non-task milestone-prefixed reviews & briefs
        (art / "reviews" / "M1-wave-review.md").write_text("m1 rev", encoding="utf-8")
        (art / "reviews" / "M10-wave-review.md").write_text("m10 rev", encoding="utf-8")
        (art / "briefs" / "m1_handoff.md").write_text("m1 handoff", encoding="utf-8")
        (art / "briefs" / "M10_handoff.md").write_text("m10 handoff", encoding="utf-8")

        # Multi-extension logs and log subdirectories
        (art / "logs" / "T-01-frame.png").write_bytes(b"PNGDATA")
        (art / "logs" / "M1_metrics.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        (art / "logs" / "m1_captures" / "shot.png").write_bytes(b"SHOT")
        (art / "logs" / "m10_captures" / "live.png").write_bytes(b"LIVE")

        # Tagged sections in DECISIONS.md and CONTRACTS.md
        decisions_text = (
            "# Decisions\n\n"
            "## General Policy\n"
            "Keep untagged section.\n\n"
            "## [M1] Initial Renderer\n"
            "Closed M1 decision body.\n\n"
            "## Wave M1 Extra\n"
            "Closed wave M1 body.\n\n"
            "## M10: Active Plan\n"
            "Keep open M10 body.\n\n"
            "<!-- wave: M1 -->\n"
            "Closed HTML block for M1.\n"
            "<!-- /wave: M1 -->\n"
        )
        contracts_text = (
            "# Contracts\n\n"
            "## M1: Legacy API\n"
            "Old M1 contract.\n\n"
            "## Shared Invariants\n"
            "Keep untagged contract.\n"
        )
        (art / "DECISIONS.md").write_text(decisions_text, encoding="utf-8")
        (art / "CONTRACTS.md").write_text(contracts_text, encoding="utf-8")

        # First run archives everything closed
        c1, out1, e1 = self.run_cli(
            "gc", "--artifact-dir", str(art), "--archive-closed-milestones", "--seq", "12"
        )
        self.assertEqual(c1, 0, e1)
        p1 = json.loads(out1)
        self.assertTrue((art / "archive" / "M1" / "reviews" / "M1-wave-review.md").exists())
        self.assertTrue((art / "reviews" / "M10-wave-review.md").exists())
        self.assertTrue((art / "archive" / "M1" / "briefs" / "m1_handoff.md").exists())
        self.assertTrue((art / "briefs" / "M10_handoff.md").exists())
        self.assertTrue((art / "archive" / "M1" / "logs" / "T-01-frame.png").exists())
        self.assertTrue((art / "archive" / "M1" / "logs" / "M1_metrics.csv").exists())
        self.assertTrue((art / "archive" / "M1" / "logs" / "m1_captures" / "shot.png").exists())
        self.assertTrue((art / "logs" / "m10_captures" / "live.png").exists())

        # Verify DECISIONS.md and CONTRACTS.md compacted and archived
        self.assertEqual(len(p1["docs_compacted"]), 2)
        new_dec = (art / "DECISIONS.md").read_text(encoding="utf-8")
        self.assertIn("Keep untagged section.", new_dec)
        self.assertIn("Keep open M10 body.", new_dec)
        self.assertIn("> Archived M1 section to archive/M1/DECISIONS.md.", new_dec)
        self.assertNotIn("Closed M1 decision body.", new_dec)
        self.assertNotIn("Closed HTML block for M1.", new_dec)
        arch_dec = (art / "archive" / "M1" / "DECISIONS.md").read_text(encoding="utf-8")
        self.assertIn("Closed M1 decision body.", arch_dec)
        self.assertIn("Closed wave M1 body.", arch_dec)
        self.assertIn("Closed HTML block for M1.", arch_dec)

        new_con = (art / "CONTRACTS.md").read_text(encoding="utf-8")
        self.assertIn("Keep untagged contract.", new_con)
        self.assertIn("> Archived M1 section to archive/M1/CONTRACTS.md.", new_con)
        self.assertNotIn("Old M1 contract.", new_con)

        # Second run is idempotent AND skips appending a no-op gc entry to replan_log
        replan_len_before = len(self.load_state()["replan_log"])
        c2, out2, e2 = self.run_cli(
            "gc", "--artifact-dir", str(art), "--archive-closed-milestones"
        )
        self.assertEqual(c2, 0, e2)
        p2 = json.loads(out2)
        self.assertEqual(p2["removed"], [])
        self.assertEqual(p2["archived"], [])
        self.assertEqual(p2["docs_compacted"], [])
        self.assertEqual(len(self.load_state()["replan_log"]), replan_len_before)

    def test_prepare_isolated_review_and_swarm_guard_hook(self) -> None:
        # Validate hooks.json exists, parses cleanly, and matches IDE write tools and run_workflow
        plugin_root = SCRIPT_DIR.parent.parent.parent
        hooks_path = plugin_root / "hooks.json"
        self.assertTrue(hooks_path.exists())
        hooks_data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIn("swarm-teamwork-guard", hooks_data)
        hook_entries = hooks_data["swarm-teamwork-guard"]["PreToolUse"]
        matcher = hook_entries[0]["matcher"]
        for expected_tool in (
            "write_to_file",
            "replace_file_content",
            "multi_replace_file_content",
            "run_workflow",
        ):
            self.assertIn(expected_tool, matcher.split("|"))
        hook_command = hook_entries[0]["hooks"][0]["command"]

        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Review", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Visual render",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/render.py",
        )
        art = self.root / "artifacts"
        (art / "briefs").mkdir(parents=True, exist_ok=True)
        (art / "reviews").mkdir(parents=True, exist_ok=True)
        (art / "briefs" / "T-01.md").write_text("Review rubric", encoding="utf-8")

        deliverables = self.root / "deliverables"
        deliverables.mkdir()
        img_file = deliverables / "secret_project_render_v2.png"
        csv_file = deliverables / "secret_metrics.csv"
        py_file = deliverables / "engine.py"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nFAKEIMG")
        csv_file.write_text("fps,ms\n60,16.6\n", encoding="utf-8")
        py_file.write_text("print('code')\n", encoding="utf-8")

        # Disallowed source/control files rejected
        c_dis, _, e_dis = self.run_cli(
            "prepare-isolated-review",
            "--task",
            "T-01",
            "--artifact-dir",
            str(art),
            "--sources",
            str(py_file),
        )
        self.assertNotEqual(c_dis, 0)
        self.assertIn("Disallowed", e_dis)

        # Valid prepare-isolated-review anonymizes files, includes verifier-playbook.md, and registers session
        c_iso, out_iso, e_iso = self.run_cli(
            "prepare-isolated-review",
            "--task",
            "T-01",
            "--artifact-dir",
            str(art),
            "--sources",
            f"{img_file},{csv_file}",
            "--worker",
            "crit-blind",
            "--conversation-id",
            "conv-blind-1",
        )
        self.assertEqual(c_iso, 0, e_iso)
        iso_res = json.loads(out_iso)
        self.assertEqual(iso_res["item_count"], 2)
        self.assertTrue(iso_res["registered_session"])
        manifest_text = Path(iso_res["manifest_path"]).read_text(encoding="utf-8")
        self.assertNotIn("secret_project_render_v2", manifest_text)
        self.assertNotIn("secret_metrics", manifest_text)
        self.assertIn("item_01.png", manifest_text)
        self.assertIn("item_02.csv", manifest_text)

        verifier_pb = (
            SCRIPT_DIR.parent / "references" / "verifier-playbook.md"
        ).resolve()
        self.assertTrue(verifier_pb.exists())
        state_after_iso = self.load_state()
        self.assertIn("T-01", state_after_iso.get("isolated_reviews", {}))
        self.assertIn(
            verifier_pb.as_posix(),
            state_after_iso["isolated_sessions"]["conv-blind-1"]["allowed_read_paths"],
        )

        # Also add vendor cooldown + paused_until for hook Rule 2 and Rule 3 tests
        self.assertEqual(
            self.run_cli(
                "vendor-cooldown",
                "--vendor",
                "anthropic",
                "--until",
                "2099-01-01T00:00:00Z",
            )[0],
            0,
        )
        state = self.load_state()
        state["paused_until"] = "2099-01-01T00:00:00Z"
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        pm_track.sync_runtime_guards(self.state_file, state)

        def make_pre_tool_event(
            tool_name: str,
            tool_args: dict,
            conversation_id: str,
            step_idx: int = 5,
        ) -> dict:
            return {
                "toolCall": {
                    "id": f"toolu_{step_idx:02d}",
                    "name": tool_name,
                    "args": tool_args,
                },
                "stepIdx": step_idx,
                "conversationId": conversation_id,
                "hookEventName": "PreToolUse",
                "cwd": str(self.root),
                "artifactDirectoryPath": str(art),
                "modelName": "gemini-3.1-pro-high",
            }

        def run_guard(event: dict | str) -> dict:
            raw_in = event if isinstance(event, str) else json.dumps(event)
            env = dict(os.environ)
            proc = subprocess.run(
                [sys.executable, "-B", str(SCRIPT_DIR / "swarm_guard.py")],
                input=raw_in,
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

        # End-to-end subprocess test running exact hooks.json command from plugin root
        shell_cmd = (
            ["cmd", "/c", hook_command]
            if sys.platform == "win32"
            else ["sh", "-c", hook_command]
        )
        hook_proc = subprocess.run(
            shell_cmd,
            cwd=str(plugin_root),
            input=json.dumps(
                make_pre_tool_event(
                    "swarm",
                    {"action": "add", "name": "w1", "model": "claude-sonnet-4-6"},
                    "conv-coord",
                )
            ),
            capture_output=True,
            text=True,
            env=dict(os.environ),
            check=False,
        )
        self.assertEqual(hook_proc.returncode, 0, hook_proc.stderr)
        self.assertEqual(json.loads(hook_proc.stdout)["decision"], "deny")

        # Fail open on malformed input
        self.assertEqual(run_guard("not-json")["decision"], "allow")
        self.assertEqual(run_guard("")["decision"], "allow")

        # Non-isolated conversation fast-path allows run_command, run_workflow, and IDE write tools
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "run_command", {"CommandLine": "echo hi"}, "conv-normal"
                )
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "run_workflow", {"Script": "print(1)"}, "conv-normal"
                )
            )["decision"],
            "allow",
        )
        for ide_write_tool in (
            "write_to_file",
            "replace_file_content",
            "multi_replace_file_content",
        ):
            self.assertEqual(
                run_guard(
                    make_pre_tool_event(
                        ide_write_tool, {"TargetFile": str(py_file)}, "conv-normal"
                    )
                )["decision"],
                "allow",
            )

        # Rule 1: Isolated review session enforcement
        for denied_tool in (
            "read_board",
            "run_command",
            "run_workflow",
            "grep_search",
            "find_by_name",
            "search_web",
            "view_code_item",
            "view_file_outline",
        ):
            res = run_guard(make_pre_tool_event(denied_tool, {}, "conv-blind-1"))
            self.assertEqual(res["decision"], "deny", f"Expected deny for {denied_tool}")

        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "swarm",
                    {"action": "add", "name": "helper", "model": "gemini-3.1-pro-high"},
                    "conv-blind-1",
                )
            )["decision"],
            "deny",
        )
        # Allowed read inside isolated dir, task brief, and verifier-playbook.md; denied outside
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "read_file",
                    {"Path": str(art / "isolated" / "T-01" / "item_01.png")},
                    "conv-blind-1",
                )
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "view_file",
                    {"AbsolutePath": str(art / "briefs" / "T-01.md")},
                    "conv-blind-1",
                )
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "list_dir",
                    {"DirectoryPath": str(art / "isolated" / "T-01")},
                    "conv-blind-1",
                )
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "read_file",
                    {"Path": str(verifier_pb)},
                    "conv-blind-1",
                )
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "read_file",
                    {"Path": str(self.state_file)},
                    "conv-blind-1",
                )
            )["decision"],
            "deny",
        )
        # Allowed write inside reviews/; denied outside (including IDE write tools via TargetFile)
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "write_file",
                    {"Path": str(art / "reviews" / "T-01-r1.md")},
                    "conv-blind-1",
                )
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "write_file",
                    {"Path": str(py_file)},
                    "conv-blind-1",
                )
            )["decision"],
            "deny",
        )
        for ide_write_tool in (
            "write_to_file",
            "replace_file_content",
            "multi_replace_file_content",
        ):
            self.assertEqual(
                run_guard(
                    make_pre_tool_event(
                        ide_write_tool,
                        {"TargetFile": str(art / "reviews" / "T-01-r1.md")},
                        "conv-blind-1",
                    )
                )["decision"],
                "allow",
            )
            self.assertEqual(
                run_guard(
                    make_pre_tool_event(
                        ide_write_tool,
                        {"TargetFile": str(py_file)},
                        "conv-blind-1",
                    )
                )["decision"],
                "deny",
            )

        # Rule 2: Vendor cooldown deny on swarm add / model; allow other vendor
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "swarm",
                    {"action": "add", "name": "w1", "model": "claude-sonnet-4-6"},
                    "conv-coord",
                )
            )["decision"],
            "deny",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "swarm",
                    {"action": "model", "name": "w1", "model": "claude-opus-4-6"},
                    "conv-coord",
                )
            )["decision"],
            "deny",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "swarm",
                    {"action": "add", "name": "w2", "model": "gemini-3.1-pro-high"},
                    "conv-coord",
                )
            )["decision"],
            "allow",
        )

        # Rule 3: [stall] post denied while paused_until > utc_now(); non-stall allowed
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "post_message",
                    {"text": "@coordinator [stall] no posts for 20m"},
                    "conv-mon",
                )
            )["decision"],
            "deny",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "post_message",
                    {"text": "@coordinator [done] task finished"},
                    "conv-mon",
                )
            )["decision"],
            "allow",
        )

        # add-worker --isolated-review requires --conversation-id, registers session, kill-worker cleans it
        c_no_cid, _, _ = self.run_cli(
            "add-worker",
            "--name",
            "crit-iso2",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "critic",
            "--model",
            "gemini-3.1-pro-high",
            "--workspace",
            "inherit",
            "--isolated-review",
        )
        self.assertNotEqual(c_no_cid, 0)
        self.assertEqual(
            self.run_cli(
                "add-worker",
                "--name",
                "crit-iso2",
                "--parent",
                "coordinator",
                "--tier",
                "1",
                "--role",
                "critic",
                "--model",
                "gemini-3.1-pro-high",
                "--workspace",
                "inherit",
                "--isolated-review",
                "--conversation-id",
                "conv-iso2",
                "--allow-read",
                str(art / "isolated" / "T-01"),
                "--allow-write",
                str(art / "reviews"),
            )[0],
            0,
        )
        self.assertIn("conv-iso2", self.load_state()["isolated_sessions"])
        self.assertIn(
            verifier_pb.as_posix(),
            self.load_state()["isolated_sessions"]["conv-iso2"]["allowed_read_paths"],
        )
        self.assertEqual(self.run_cli("kill-worker", "--name", "crit-iso2")[0], 0)
        self.assertNotIn("conv-iso2", self.load_state().get("isolated_sessions", {}))

    def test_isolated_review_staging_merge_and_empty_allowlist_rejection(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Review", "--active")
        self.run_cli(
            "add-task",
            "--id",
            "T-01",
            "--milestone",
            "M1",
            "--title",
            "Output check",
            "--owner-worker",
            "impl-1",
            "--files",
            "src/out.py",
        )
        self.run_cli(
            "add-task",
            "--id",
            "T-02",
            "--milestone",
            "M1",
            "--title",
            "Owned review task",
            "--owner-worker",
            "crit-owned",
            "--files",
            "docs/review.md",
        )

        # 1. Bare add-worker --isolated-review without staging or --allow-read must fail
        c_empty, _, e_empty = self.run_cli(
            "add-worker",
            "--name",
            "crit-empty",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "isolated-reviewer",
            "--model",
            "gemini-3.1-pro-high",
            "--workspace",
            "inherit",
            "--isolated-review",
            "--conversation-id",
            "conv-empty",
        )
        self.assertNotEqual(c_empty, 0)
        self.assertIn("prepare-isolated-review", e_empty)
        self.assertNotIn("conv-empty", self.load_state().get("isolated_sessions", {}))

        art = self.root / "artifacts"
        (art / "briefs").mkdir(parents=True, exist_ok=True)
        (art / "reviews").mkdir(parents=True, exist_ok=True)
        (art / "briefs" / "T-01.md").write_text("Rubric 1", encoding="utf-8")
        (art / "briefs" / "T-02.md").write_text("Rubric 2", encoding="utf-8")
        extra_rubric = art / "rubric_extra.md"
        extra_rubric.write_text("Extra criteria", encoding="utf-8")
        img_file = self.root / "render.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nDATA")
        verifier_pb = (
            SCRIPT_DIR.parent / "references" / "verifier-playbook.md"
        ).resolve()

        # 2. prepare-isolated-review WITHOUT --conversation-id persists isolated_reviews[T-01]
        c_stage1, out_stage1, e_stage1 = self.run_cli(
            "prepare-isolated-review",
            "--task",
            "T-01",
            "--artifact-dir",
            str(art),
            "--sources",
            str(img_file),
            "--worker",
            "crit-staged",
        )
        self.assertEqual(c_stage1, 0, e_stage1)
        self.assertFalse(json.loads(out_stage1)["registered_session"])
        staged_map = self.load_state().get("isolated_reviews", {})
        self.assertIn("T-01", staged_map)
        self.assertIn(verifier_pb.as_posix(), staged_map["T-01"]["allowed_read_paths"])

        # Documented sequence: add-worker --isolated-review binds staged T-01 automatically
        c_add1, _, e_add1 = self.run_cli(
            "add-worker",
            "--name",
            "crit-staged",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "isolated-reviewer",
            "--model",
            "gemini-3.1-pro-high",
            "--workspace",
            "inherit",
            "--isolated-review",
            "--conversation-id",
            "conv-staged-1",
        )
        self.assertEqual(c_add1, 0, e_add1)
        sess1 = self.load_state()["isolated_sessions"]["conv-staged-1"]
        self.assertIn(
            (art / "isolated" / "T-01").resolve().as_posix(), sess1["allowed_read_paths"]
        )
        self.assertIn(verifier_pb.as_posix(), sess1["allowed_read_paths"])
        self.assertIn(
            (art / "reviews").resolve().as_posix(), sess1["allowed_write_paths"]
        )
        self.assertIn(
            (art / "tmp" / "crit-staged").resolve().as_posix(),
            sess1["allowed_write_paths"],
        )

        # 3. Staged review without --worker binds to task owner_worker (T-02 -> crit-owned)
        c_stage2, _, e_stage2 = self.run_cli(
            "prepare-isolated-review",
            "--task",
            "T-02",
            "--artifact-dir",
            str(art),
            "--sources",
            str(img_file),
        )
        self.assertEqual(c_stage2, 0, e_stage2)
        c_add2, _, e_add2 = self.run_cli(
            "add-worker",
            "--name",
            "crit-owned",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "isolated-reviewer",
            "--model",
            "gemini-3.1-pro-high",
            "--workspace",
            "inherit",
            "--isolated-review",
            "--conversation-id",
            "conv-owned-2",
        )
        self.assertEqual(c_add2, 0, e_add2)
        sess2 = self.load_state()["isolated_sessions"]["conv-owned-2"]
        self.assertIn(
            (art / "isolated" / "T-02").resolve().as_posix(), sess2["allowed_read_paths"]
        )
        self.assertIn(verifier_pb.as_posix(), sess2["allowed_read_paths"])

        # 4. Existing isolated_sessions[conv_id] preserved and merged instead of overwritten with []
        c_pre, _, e_pre = self.run_cli(
            "prepare-isolated-review",
            "--task",
            "T-01",
            "--artifact-dir",
            str(art),
            "--sources",
            str(img_file),
            "--worker",
            "crit-merge",
            "--conversation-id",
            "conv-merge-3",
        )
        self.assertEqual(c_pre, 0, e_pre)
        c_add3, _, e_add3 = self.run_cli(
            "add-worker",
            "--name",
            "crit-merge",
            "--parent",
            "coordinator",
            "--tier",
            "1",
            "--role",
            "isolated-reviewer",
            "--model",
            "gemini-3.1-pro-high",
            "--workspace",
            "inherit",
            "--isolated-review",
            "--conversation-id",
            "conv-merge-3",
            "--allow-read",
            str(extra_rubric),
        )
        self.assertEqual(c_add3, 0, e_add3)
        sess3 = self.load_state()["isolated_sessions"]["conv-merge-3"]
        self.assertIn(
            (art / "isolated" / "T-01").resolve().as_posix(), sess3["allowed_read_paths"]
        )
        self.assertIn(extra_rubric.resolve().as_posix(), sess3["allowed_read_paths"])
        self.assertIn(verifier_pb.as_posix(), sess3["allowed_read_paths"])
        self.assertIn(
            (art / "reviews").resolve().as_posix(), sess3["allowed_write_paths"]
        )

    def test_cli_help_strings_reflect_current_capabilities(self) -> None:
        parser = pm_track.build_parser()
        subparsers_action = next(
            a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
        )
        add_task_help = " ".join(subparsers_action.choices["add-task"].format_help().split())
        self.assertIn("directory prefixes", add_task_help)
        self.assertIn("glob patterns", add_task_help)

        update_task_help = " ".join(
            subparsers_action.choices["update-task"].format_help().split()
        )
        self.assertIn("directory prefixes", update_task_help)
        self.assertIn("glob patterns", update_task_help)

        add_worker_help = " ".join(
            subparsers_action.choices["add-worker"].format_help().split()
        )
        self.assertIn("active parent at tier - 1", add_worker_help)

        gc_help = " ".join(subparsers_action.choices["gc"].format_help().split())
        self.assertIn("log subdirectories", gc_help)
        self.assertIn("wave reviews and briefs", gc_help)
        self.assertIn("DECISIONS.md/CONTRACTS.md", gc_help)


if __name__ == "__main__":
    unittest.main()
