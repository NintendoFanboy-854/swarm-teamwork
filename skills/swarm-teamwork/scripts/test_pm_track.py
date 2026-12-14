#!/usr/bin/env python3
"""Shared test base and core tracker unit tests for scripts/pm_track.py."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pm_track  # noqa: E402


class PMTrackTestBase(unittest.TestCase):
    """Shared temporary workspace and CLI runner harness without test methods."""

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
            "init", "--project", "DemoApp",
            "--depth", str(depth), "--wip-author", str(wip_author),
            "--wip-review", str(wip_review), "--integrity-mode", integrity_mode,
        )
        self.assertEqual(code, 0, err)

    def complete_task(self, task_id: str, reviewer: str = "crit-1") -> None:
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", task_id, "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--label", "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", task_id, "--reviewer", reviewer, "--result", "pass",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", task_id, "--status", "done")[0],
            0,
        )


class TestPMTrackCore(PMTrackTestBase):
    """Core tests for init, milestones, DAG, ownership, WIP, replanning, issues, and workers."""

    def test_init_and_file_flag_positions(self) -> None:
        code, _, err = self.run_cli(
            "init", "--project", "Alpha", "--depth", "1",
            file_after=True,
        )
        self.assertEqual(code, 0, err)
        data = self.load_state()
        self.assertEqual(data["schema_version"], 3)
        self.assertEqual(data["project"], "Alpha")
        self.assertNotIn("profile", data)
        self.assertEqual(data["depth"], 1)
        self.assertEqual(data["wip_limits"], {"author": 3, "review": 2})
        self.assertEqual(data["integrity_mode"], "development")
        self.assertEqual(data["last_milestone_seq"], 0)
        self.assertEqual(data["milestones"], {})
        self.assertEqual(data["tasks"], {})
        self.assertEqual(data["workers"], {})
        self.assertEqual(data["issues"], {})
        self.assertEqual(data["metrics"], {})
        self.assertEqual(data["completion_history"], [])
        self.assertEqual(data["replan_log"], [])
        self.assertEqual(data["vendor_cooldowns"], {})

    def test_subprocess_cli_execution(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(SCRIPT_DIR / "pm_track.py"),
                "-f",
                str(self.state_file),
                "init", "--project", "SubprocTest", "--depth", "1",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.state_file.exists())

    def test_dag_blocking_and_depth_math(self) -> None:
        self.init_default(depth=2)
        self.assertEqual(
            self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Contracts",
                "--owner-worker", "impl-a", "--files", "src/contracts.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Engine",
                "--owner-worker", "impl-a", "--files", "src/engine.py", "--deps", "T-01",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Docs",
                "--owner-worker", "impl-b", "--files", "docs/guide.md", "--deps", "T-01",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-04", "--milestone", "M1", "--title", "Integration",
                "--owner-worker", "impl-b", "--files", "src/main.py", "--deps", "T-02,T-03",
            )[0],
            0,
        )

        data = self.load_state()
        task_ids = sorted(data["tasks"].keys())
        deps_map = {tid: data["tasks"][tid]["deps"] for tid in task_ids}
        blocking = pm_track.compute_dag_blocking(task_ids, deps_map)
        self.assertEqual(blocking["T-01"], (3, 2))
        self.assertEqual(blocking["T-02"], (1, 1))
        self.assertEqual(blocking["T-03"], (1, 1))
        self.assertEqual(blocking["T-04"], (0, 0))

    def test_cycle_detection_and_missing_deps(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "One",
            "--owner-worker", "impl-1", "--files", "a.py", "--deps", "T-02",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Two",
            "--owner-worker", "impl-2", "--files", "b.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Downstream",
            "--owner-worker", "impl-2", "--files", "c.py", "--deps", "T-02,T-99",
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
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "First",
            "--owner-worker", "impl-1", "--files", r"src\sub\..\api.py, src/other.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Second",
            "--owner-worker", "impl-2", "--files", "./src//api.py",
        )

        code, _, err = self.run_cli("validate")
        self.assertNotEqual(code, 0)
        self.assertIn("src/api.py", err)
        self.assertIn("T-01", err)
        self.assertIn("T-02", err)

        # Complete T-01 properly; sequential ownership on src/api.py becomes valid
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-1", "--result", "pass",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0)

        code_after, _, err_after = self.run_cli("validate")
        self.assertEqual(code_after, 0, err_after)

    def test_wip_cap_enforcement(self) -> None:
        self.init_default(depth=1, wip_author=2, wip_review=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        for idx in (1, 2, 3):
            self.run_cli(
                "add-task", "--id", f"T-0{idx}", "--milestone", "M1", "--title", f"Task {idx}",
                "--owner-worker", f"impl-{idx}", "--files", f"src/f{idx}.py",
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
        code, _, err = self.run_cli("set-task-status", "--id", "T-03", "--status", "in_progress")
        self.assertNotEqual(code, 0)
        self.assertIn("WIP limit", err)

        # Move T-01 to in_review: frees authoring slot, occupies review slot (1/1)
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "in_review")[0], 0)
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-03", "--status", "in_progress")[0],
            0,
        )
        # Moving T-02 to in_review breaches wip_review=1
        code_rev, _, err_rev = self.run_cli("set-task-status", "--id", "T-02", "--status", "in_review")
        self.assertNotEqual(code_rev, 0)
        self.assertIn("Review WIP limit", err_rev)

        # Tamper JSON to breach WIP and verify validate catches it
        data = self.load_state()
        data["tasks"]["T-02"]["status"] = "in_review"
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        v_code, _, v_err = self.run_cli("validate")
        self.assertNotEqual(v_code, 0)
        self.assertIn("[wip]", v_err)

    def test_worker_hierarchy_validation_and_orphan_kill_guard(self) -> None:
        self.init_default(depth=3)

        # Reject invalid names (>24 chars, uppercase, reserved)
        self.assertNotEqual(
            self.run_cli(
                "add-worker", "--name", "this-worker-name-is-way-too-long-25", "--parent", "coordinator",
                "--tier", "1", "--role", "lead", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "add-worker", "--name", "BadUpper", "--parent", "coordinator", "--tier", "1",
                "--role", "lead", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "add-worker", "--name", "coordinator", "--parent", "coordinator", "--tier", "1",
                "--role", "lead", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )

        # Reject tier 2 with parent coordinator
        self.assertNotEqual(
            self.run_cli(
                "add-worker", "--name", "lead-api", "--parent", "coordinator", "--tier", "2",
                "--role", "area-lead", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )

        # Build valid 3-tier tree: coordinator -> program-lead -> lead-api -> impl-auth
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "program-lead", "--parent", "coordinator", "--tier", "1",
                "--role", "program-lead", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "lead-api", "--parent", "program-lead", "--tier", "2",
                "--role", "area-lead", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-auth", "--parent", "lead-api", "--tier", "3",
                "--role", "implementer", "--model", "model-b", "--workspace", "share",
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

    def test_issues_and_closed_milestone_validation(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Release", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "NonBlocking", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M1",
        )
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "R-01", "--kind", "risk", "--blocking",
                "--title", "Unresolved race condition", "--owner", "coordinator", "--milestone", "M1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "R-02", "--kind", "assumption",
                "--title", "Minor doc wording", "--owner", "coordinator", "--milestone", "M1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "R-03", "--kind", "risk",
                "--title", "Non-blocking note", "--owner", "coordinator", "--milestone", "M2",
            )[0],
            0,
        )

        st_issues = self.load_state()["issues"]
        self.assertTrue(st_issues["R-01"]["blocking"])
        self.assertFalse(st_issues["R-02"]["blocking"])
        self.assertNotIn("severity", st_issues["R-01"])

        # Render shows Blocking column with yes / no
        self.assertEqual(self.run_cli("render", "--out", str(self.progress_file))[0], 0)
        md = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("| ID | Kind | Blocking | Milestone | Scope | Owner | Status | Title | Resolution |", md)
        self.assertIn("| `R-01` | `risk` | yes | `M1` |", md)
        self.assertIn("| `R-02` | `assumption` | no | `M1` |", md)

        # Default non-blocking issue R-03 does not block close-milestone M2
        c_nb, _, e_nb = self.run_cli("close-milestone", "--id", "M2", "--seq", "1")
        self.assertEqual(c_nb, 0, e_nb)

        # Closing M1 without --force must fail due to open blocking issue and active worker
        c_code, _, c_err = self.run_cli("close-milestone", "--id", "M1")
        self.assertNotEqual(c_code, 0)
        self.assertIn("open blocking issue", c_err)
        self.assertIn("R-01", c_err)
        self.assertNotIn("R-02", c_err)
        self.assertIn("impl-1", c_err)

        # Force close so validate catches both invariant violations
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--force")[0], 0)
        v_code, _, v_err = self.run_cli("validate")
        self.assertNotEqual(v_code, 0)
        self.assertIn("open blocking issue", v_err)
        self.assertIn("R-01", v_err)
        self.assertIn("impl-1", v_err)

        # Close blocking issue and kill worker -> validate passes (non-blocking issue R-02 allowed)
        self.assertEqual(
            self.run_cli("close-issue", "--id", "R-01", "--resolution", "Fixed lock order")[0],
            0,
        )
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-1")[0], 0)
        v_ok, _, v_ok_err = self.run_cli("validate")
        self.assertEqual(v_ok, 0, v_ok_err)

    def test_validate_catches_tampered_done_and_worker_invariants(self) -> None:
        self.init_default(depth=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Tampered",
            "--owner-worker", "impl-1", "--files", "src/t.py",
        )
        data = self.load_state()
        data["tasks"]["T-01"]["status"] = "done"
        data["tasks"]["T-01"]["verifications"] = [
            {"label": "fake", "cmd": "true", "exit_code": 0, "log_path": "x.log", "log_sha256": ""}
        ]
        data["tasks"]["T-01"]["reviews"] = [
            {"reviewer": "impl-1", "result": "pass", "round": 1}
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
        self.assertIn("independent review", err)
        self.assertIn("[worker]", err)
        self.assertIn("worker-name-exceeding-24-chars", err)

    def test_update_task_validation_and_replan_log(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Next")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Closed", "--status", "closed")
        self.run_cli("add-milestone", "--id", "M4", "--title", "Dropped", "--status", "dropped")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Base",
            "--owner-worker", "impl-1", "--files", "src/base.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Service",
            "--owner-worker", "impl-2", "--files", "src/service.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "CancelMe",
            "--owner-worker", "impl-3", "--files", "src/old.py",
        )
        self.assertEqual(
            self.run_cli(
                "cancel-task", "--id", "T-03", "--status", "cancelled", "--reason", "Not needed",
            )[0],
            0,
        )

        # Reject invalid milestone targets (missing, closed, dropped)
        self.assertNotEqual(self.run_cli("update-task", "--id", "T-02", "--milestone", "M99")[0], 0)
        self.assertNotEqual(self.run_cli("update-task", "--id", "T-02", "--milestone", "M3")[0], 0)
        self.assertNotEqual(self.run_cli("update-task", "--id", "T-02", "--milestone", "M4")[0], 0)

        # Reject missing dep, inactive dep, self-dep, and cycle introduction
        self.assertNotEqual(self.run_cli("update-task", "--id", "T-02", "--deps", "T-99")[0], 0)
        code_inact_dep, _, err_inact_dep = self.run_cli("update-task", "--id", "T-02", "--deps", "T-03")
        self.assertNotEqual(code_inact_dep, 0)
        self.assertIn("inactive", err_inact_dep.lower())
        self.assertNotEqual(self.run_cli("update-task", "--id", "T-02", "--deps", "T-02")[0], 0)
        code_cyc, _, err_cyc = self.run_cli("update-task", "--id", "T-01", "--deps", "T-02")
        self.assertNotEqual(code_cyc, 0)
        self.assertIn("cycle", err_cyc.lower())

        # DAG-ordered task T-02 (depends on T-01) may touch src/base.py sequentially,
        # while a concurrent task without a DAG link to T-01 must still be rejected.
        self.run_cli(
            "add-task", "--id", "T-04", "--milestone", "M1", "--title", "Concurrent",
            "--owner-worker", "impl-4", "--files", "src/concurrent.py",
        )
        code_ov, _, err_ov = self.run_cli("update-task", "--id", "T-04", "--files", "./src/base.py")
        self.assertNotEqual(code_ov, 0)
        self.assertIn("overlap", err_ov.lower())
        code_seq_ok, _, err_seq_ok = self.run_cli(
            "update-task", "--id", "T-02", "--files", "./src/base.py"
        )
        self.assertEqual(code_seq_ok, 0, err_seq_ok)
        # Removing the dependency from T-02 to T-01 while both share src/base.py must fail
        code_dep_rm, _, err_dep_rm = self.run_cli("update-task", "--id", "T-02", "--deps", "")
        self.assertNotEqual(code_dep_rm, 0)
        self.assertIn("overlap", err_dep_rm.lower())

        # Valid update across fields (including claiming cancelled T-03's src/old.py)
        code_ok, _, err_ok = self.run_cli(
            "update-task", "--id", "T-02", "--title", "Service v2", "--milestone", "M2",
            "--owner-worker", "impl-4", "--files", "src/service.py,src/old.py", "--deps", "T-01",
            "--kind", "refactor",
            "--reason", "Re-scoped for M2",
        )
        self.assertEqual(code_ok, 0, err_ok)
        data = self.load_state()
        t2 = data["tasks"]["T-02"]
        self.assertEqual(t2["title"], "Service v2")
        self.assertEqual(t2["milestone"], "M2")
        self.assertEqual(t2["owner_worker"], "impl-4")
        self.assertEqual(t2["files"], ["src/service.py", "src/old.py"])
        self.assertNotIn("complexity", t2)
        self.assertNotIn("wave", t2)
        self.assertEqual(t2["kind"], "refactor")

        # Check replan_log entry
        log_entry = data["replan_log"][-1]
        self.assertEqual(log_entry["action"], "update-task")
        self.assertEqual(log_entry["target"], "T-02")
        self.assertEqual(log_entry["reason"], "Re-scoped for M2")
        self.assertIn("title:", log_entry["detail"])
        self.assertTrue(log_entry["timestamp"])

        # Reject updating cancelled/replaced task and done task
        self.assertNotEqual(self.run_cli("update-task", "--id", "T-03", "--title", "Revived")[0], 0)
        self.complete_task("T-01")
        code_done, _, err_done = self.run_cli("update-task", "--id", "T-01", "--title", "MutateDone")
        self.assertNotEqual(code_done, 0)
        self.assertIn("done", err_done.lower())
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_cancel_task_rewire_detach_guards_and_file_lock_release(self) -> None:
        self.init_default(depth=1, wip_author=1, wip_review=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Legacy auth",
            "--owner-worker", "impl-1", "--files", "src/auth.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "OAuth auth",
            "--owner-worker", "impl-2", "--files", "src/oauth.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "API routes",
            "--owner-worker", "impl-3", "--files", "src/routes.py", "--deps", "T-01,T-02",
        )
        self.run_cli(
            "add-task", "--id", "T-04", "--milestone", "M1", "--title", "Cycle target",
            "--owner-worker", "impl-4", "--files", "src/cycle.py", "--deps", "T-03",
        )

        # Put T-01 in_progress to test WIP release upon replacing
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0],
            0,
        )

        # Reject invalid flag combos and bad --replaced-by
        self.assertNotEqual(
            self.run_cli("cancel-task", "--id", "T-01", "--reason", "bad", "--rewire-deps")[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "cancel-task", "--id", "T-01", "--reason", "bad", "--replaced-by", "T-02",
                "--rewire-deps",
                "--detach-deps",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "cancel-task", "--id", "T-01", "--reason", "bad", "--replaced-by", "T-99",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "cancel-task", "--id", "T-01", "--reason", "bad", "--replaced-by", "T-01",
            )[0],
            0,
        )

        # Must fail when downstream T-03 still depends on T-01 without rewire/detach
        c_dep, _, err_dep = self.run_cli(
            "cancel-task", "--id", "T-01", "--status", "replaced", "--replaced-by", "T-02",
            "--reason", "Switching to OAuth",
        )
        self.assertNotEqual(c_dep, 0)
        self.assertIn("T-03", err_dep)

        # Rewiring T-01 -> T-04 would create cycle T-03 -> T-04 -> T-03; must fail
        c_cyc, _, err_cyc = self.run_cli(
            "cancel-task", "--id", "T-01", "--status", "replaced", "--replaced-by", "T-04",
            "--rewire-deps", "--reason", "Cycle test",
        )
        self.assertNotEqual(c_cyc, 0)
        self.assertIn("cycle", err_cyc.lower())

        # Rewire T-01 -> T-02 cleanly; T-03 deps deduplicate from [T-01, T-02] to [T-02]
        c_ok, _, err_ok = self.run_cli(
            "cancel-task", "--id", "T-01", "--status", "replaced", "--replaced-by", "T-02",
            "--rewire-deps", "--reason", "Switching to OAuth",
        )
        self.assertEqual(c_ok, 0, err_ok)
        data = self.load_state()
        self.assertEqual(data["tasks"]["T-01"]["status"], "replaced")
        self.assertEqual(data["tasks"]["T-01"]["cancel_reason"], "Switching to OAuth")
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
                "add-task", "--id", "T-05", "--milestone", "M1", "--title", "New auth shim",
                "--owner-worker", "impl-5", "--files", "src/auth.py", "--deps", "T-04",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Test --detach-deps with --status cancelled on T-04 (T-05 depends on T-04)
        c_det, _, err_det = self.run_cli(
            "cancel-task", "--id", "T-04", "--status", "cancelled", "--detach-deps",
            "--reason", "Feature cut",
        )
        self.assertEqual(c_det, 0, err_det)
        data2 = self.load_state()
        self.assertEqual(data2["tasks"]["T-04"]["status"], "cancelled")
        self.assertIsNone(data2["tasks"]["T-04"]["replaced_by"])
        self.assertEqual(data2["tasks"]["T-05"]["deps"], [])

        # Reject cancelling a done task
        self.complete_task("T-02")
        c_done, _, err_done = self.run_cli("cancel-task", "--id", "T-02", "--reason", "Too late")
        self.assertNotEqual(c_done, 0)
        self.assertIn("done", err_done.lower())

        # Reject using an inactive task as --replaced-by
        c_inact_rep, _, err_inact_rep = self.run_cli(
            "cancel-task", "--id", "T-05", "--status", "replaced", "--replaced-by", "T-01",
            "--reason", "Invalid target",
        )
        self.assertNotEqual(c_inact_rep, 0)
        self.assertIn("inactive", err_inact_rep.lower())
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_validate_dangling_dep_and_milestone_close_inactive_exemption(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Done work",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Cancelled work",
            "--owner-worker", "impl-2", "--files", "src/b.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Active consumer",
            "--owner-worker", "impl-3", "--files", "src/c.py", "--deps", "T-02",
        )
        self.complete_task("T-01")

        # Tamper T-02 to replaced while T-03 still depends on it -> validate MUST fail
        data = self.load_state()
        data["tasks"]["T-02"]["status"] = "replaced"
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        v_code, _, v_err = self.run_cli("validate")
        self.assertNotEqual(v_code, 0)
        self.assertIn("[deps]", v_err)
        self.assertIn("T-03", v_err)
        self.assertIn("T-02", v_err)

        # Cancel T-03 too; now M1 has 1 done + 2 inactive tasks -> close-milestone & validate pass
        data["tasks"]["T-03"]["status"] = "cancelled"
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        c_ok, _, c_err = self.run_cli("close-milestone", "--id", "M1")
        self.assertEqual(c_ok, 0, c_err)
        v_ok, _, v_ok_err = self.run_cli("validate")
        self.assertEqual(v_ok, 0, v_ok_err)

        # If a closed milestone has an active incomplete task, validate catches it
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
        self.assertNotEqual(
            self.run_cli("add-milestone", "--id", "M4", "--title", "Completed", "--status", "completed")[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M5", "--title", "Dropped", "--status", "dropped")

        # Reject activating closed or dropped milestones
        for bad_ms in ("M3", "M5"):
            self.assertNotEqual(self.run_cli("activate-milestone", "--id", bad_ms)[0], 0)

        # Activate M2 with --deactivate-others
        code, _, err = self.run_cli(
            "activate-milestone", "--id", "M2", "--deactivate-others", "--reason", "Pivot to Phase 2",
        )
        self.assertEqual(code, 0, err)
        data = self.load_state()
        self.assertTrue(data["milestones"]["M2"]["active"])
        self.assertEqual(data["milestones"]["M2"]["status"], "active")
        self.assertFalse(data["milestones"]["M1"]["active"])
        self.assertNotIn(data["milestones"]["M1"]["status"], ("closed", "dropped"))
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
            "add-worker", "--name", "impl-opt", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M2",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M2", "--title", "Optional feature",
            "--owner-worker", "impl-opt", "--files", "src/opt.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Core integration",
            "--owner-worker", "impl-core", "--files", "src/core.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M4", "--title", "Completed task",
            "--owner-worker", "impl-core", "--files", "src/done.py",
        )
        self.complete_task("T-03")

        # Guard 1: cannot drop closed milestone
        self.assertNotEqual(self.run_cli("drop-milestone", "--id", "M3", "--reason", "test")[0], 0)

        # Guard 2: cannot drop milestone with a done task
        c_done, _, err_done = self.run_cli("drop-milestone", "--id", "M4", "--reason", "cut")
        self.assertNotEqual(c_done, 0)
        self.assertIn("T-03", err_done)

        # Guard 3: cannot drop milestone with active worker assigned
        c_wrk, _, err_wrk = self.run_cli("drop-milestone", "--id", "M2", "--reason", "cut optional")
        self.assertNotEqual(c_wrk, 0)
        self.assertIn("impl-opt", err_wrk)

        # Kill worker; now Guard 4 triggers because external T-02 depends on T-01
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-opt")[0], 0)
        c_ext, _, err_ext = self.run_cli("drop-milestone", "--id", "M2", "--reason", "cut optional")
        self.assertNotEqual(c_ext, 0)
        self.assertIn("T-02", err_ext)

        # Pass --detach-deps -> succeeds, cancels T-01, detaches T-02, drops M2
        c_ok, _, err_ok = self.run_cli(
            "drop-milestone", "--id", "M2", "--reason", "cut optional", "--detach-deps",
        )
        self.assertEqual(c_ok, 0, err_ok)
        data = self.load_state()
        self.assertEqual(data["milestones"]["M2"]["status"], "dropped")
        self.assertFalse(data["milestones"]["M2"]["active"])
        self.assertEqual(data["milestones"]["M2"]["dropped_reason"], "cut optional")
        self.assertEqual(data["tasks"]["T-01"]["status"], "cancelled")
        self.assertIn("cut optional", data["tasks"]["T-01"]["cancel_reason"])
        self.assertEqual(data["tasks"]["T-02"]["deps"], [])
        self.assertEqual(data["replan_log"][-1]["action"], "drop-milestone")
        self.assertEqual(data["replan_log"][-1]["target"], "M2")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_obsolete_subcommands_and_flags_rejected(self) -> None:
        self.init_default(depth=1)
        self.assertEqual(self.run_cli("validate")[0], 0)
        self.assertEqual(self.run_cli("render", "--out", str(self.progress_file))[0], 0)
        self.assertIn("## 8. Plan Change Log", self.progress_file.read_text(encoding="utf-8"))

        self.assertNotEqual(
            self.run_cli("set-profile", "--profile", "Focused", "--reason", "removed")[0], 0
        )
        self.assertNotEqual(self.run_cli("set-seq", "--seq", "10")[0], 0)
        self.assertNotEqual(
            self.run_cli("init", "--project", "Bad", "--profile", "Focused", "--depth", "1")[0], 0
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Open", "--active")
        self.assertNotEqual(
            self.run_cli(
                "add-task", "--id", "T-BADW", "--milestone", "M1", "--title", "WaveFlag",
                "--owner-worker", "impl-1", "--wave", "active",
            )[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli(
                "add-issue", "--id", "I-BADS", "--kind", "risk", "--severity", "high",
                "--title", "OldSeverity", "--owner", "coordinator",
            )[0],
            0,
        )

    def test_set_task_status_rejects_inactive_and_add_task_rejects_closed_or_dropped_milestone(
        self,
    ) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Open", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Closed", "--status", "closed")
        self.assertNotEqual(
            self.run_cli("add-milestone", "--id", "M3", "--title", "Completed", "--status", "completed")[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M4", "--title", "Dropped", "--status", "dropped")

        # add-task rejects closed and dropped milestones
        for bad_ms in ("M2", "M4"):
            code, _, err = self.run_cli(
                "add-task", "--id", f"T-{bad_ms}", "--milestone", bad_ms, "--title", "Disallowed",
                "--owner-worker", "impl-1", "--files", f"src/{bad_ms}.py",
            )
            self.assertNotEqual(code, 0)
            self.assertIn(bad_ms, err)

        # add-task succeeds on open milestone
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Allowed",
                "--owner-worker", "impl-1", "--files", "src/ok.py",
            )[0],
            0,
        )

        # set-task-status rejects replaced and cancelled, directing caller to cancel-task
        for inactive_status in ("replaced", "cancelled"):
            code, _, err = self.run_cli("set-task-status", "--id", "T-01", "--status", inactive_status)
            self.assertNotEqual(code, 0)
            self.assertIn("cancel-task", err)

        # Cancel via cancel-task, then verify set-task-status cannot mutate an inactive task
        self.assertEqual(
            self.run_cli(
                "cancel-task", "--id", "T-01", "--status", "cancelled", "--reason", "Removed",
            )[0],
            0,
        )
        code_revive, _, err_revive = self.run_cli("set-task-status", "--id", "T-01", "--status", "todo")
        self.assertNotEqual(code_revive, 0)
        self.assertIn("inactive", err_revive.lower())
        self.assertEqual(self.run_cli("validate")[0], 0)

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

        # Closing with --seq updates last_milestone_seq and completion_history without warning
        c2, _, err2 = self.run_cli("close-milestone", "--id", "M2", "--seq", "55")
        self.assertEqual(c2, 0)
        self.assertEqual(err2, "")
        state = self.load_state()
        self.assertEqual(state["last_milestone_seq"], 55)
        self.assertEqual(state["completion_history"][-1]["seq"], 55)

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
                "init", "--project", "CwdTest", "--depth", "1",
            ],
            cwd=str(other_cwd),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.state_file.exists())

    def test_close_milestone_allows_shared_worker_with_other_open_milestone_tasks(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Phase 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Phase 2", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-shared", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "M1 task",
            "--owner-worker", "impl-shared", "--files", "src/m1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "M2 task",
            "--owner-worker", "impl-shared", "--files", "src/m2.py",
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
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Vertex pass",
            "--owner-worker", "impl-1", "--files", "shaders/*.vert",
        )
        # Sequential dependent task owning same glob is valid
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Vertex optimize",
            "--owner-worker", "impl-2", "--files", "shaders/sky.vert", "--deps", "T-01",
        )
        # Disjoint sibling glob is valid concurrently
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Fragment pass",
            "--owner-worker", "impl-3", "--files", "shaders/*.frag",
        )
        c_val_ok, _, e_val_ok = self.run_cli("validate")
        self.assertEqual(c_val_ok, 0, e_val_ok)

        # Concurrent task owning directory "shaders" overlaps both T-01 and T-03
        self.run_cli(
            "add-task", "--id", "T-04", "--milestone", "M1", "--title", "All shaders",
            "--owner-worker", "impl-4", "--files", "shaders",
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
            "update-task", "--id", "T-04", "--files", many_files, "--reason", "expand module scope",
        )
        self.assertEqual(c_big, 0, e_big)
        detail = self.load_state()["replan_log"][-1]["detail"]
        self.assertIn("files: +10 / -1 path(s) (total 10; sample:", detail)

    def test_cli_help_strings_reflect_current_capabilities(self) -> None:
        parser = pm_track.build_parser()
        subparsers_action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        add_task_help = " ".join(subparsers_action.choices["add-task"].format_help().split())
        self.assertIn("directory prefixes", add_task_help)
        self.assertIn("glob patterns", add_task_help)

        update_task_help = " ".join(subparsers_action.choices["update-task"].format_help().split())
        self.assertIn("directory prefixes", update_task_help)
        self.assertIn("glob patterns", update_task_help)

        add_worker_help = " ".join(subparsers_action.choices["add-worker"].format_help().split())
        self.assertIn("active parent at tier - 1", add_worker_help)

        gc_help = " ".join(subparsers_action.choices["gc"].format_help().split())
        self.assertIn("log subdirectories", gc_help)
        self.assertIn("wave reviews and briefs", gc_help)
        self.assertIn("DECISIONS.md/CONTRACTS.md", gc_help)


if __name__ == "__main__":
    unittest.main()
