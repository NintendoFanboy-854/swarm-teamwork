#!/usr/bin/env python3
"""Unit tests for scripts/pm_track.py using Python standard library unittest."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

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

    def test_subprocess_cli_execution(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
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
        self.assertIn("classDef critical", md)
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


if __name__ == "__main__":
    unittest.main()
