#!/usr/bin/env python3
"""Unit tests for scripts/pm_track.py using Python standard library unittest."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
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

    def tearDown(self) -> None:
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

        # Reject file overlap with active task T-01, but allow taking retired T-03's file
        code_ov, _, err_ov = self.run_cli(
            "update-task", "--id", "T-02", "--files", "./src/base.py"
        )
        self.assertNotEqual(code_ov, 0)
        self.assertIn("overlap", err_ov.lower())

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


if __name__ == "__main__":
    unittest.main()
