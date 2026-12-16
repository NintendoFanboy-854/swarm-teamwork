#!/usr/bin/env python3
"""Core tracker tests for DAG math, tasks, milestones, WIP, workers, schema, and CLI."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pm_track  # noqa: E402
import pm_track_lib  # noqa: E402
from tests.helpers import PMTrackTestBase, init_git_repo  # noqa: E402


class TestCoreDagAndTasks(PMTrackTestBase):
    """Core tests for init, milestones, DAG, ownership, WIP, replanning, issues, workers, and schema."""

    def test_init_and_file_flag_positions(self) -> None:
        code, _, err = self.run_cli(
            "init", "--project", "Alpha", "--depth", "1",
            file_after=True,
        )
        self.assertEqual(code, 0, err)
        data = self.load_state()
        self.assertEqual(data["schema_version"], 4)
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
                str(SCRIPTS_DIR / "pm_track.py"),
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

        # Tamper T-02 to replaced while T-03 still depends on it -> validate must fail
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
            "--owner-worker", "impl-done", "--files", "src/done.py",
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
                str(SCRIPTS_DIR / "pm_track.py"),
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
            "add-worker", "--name", "impl-m2", "--parent", "coordinator", "--tier", "1",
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

        # Closing M1 succeeds because impl-shared (milestone=None) owns open T-02 in open M2
        c1, _, err1 = self.run_cli("close-milestone", "--id", "M1", "--seq", "10")
        self.assertEqual(c1, 0, err1)
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Closing M2 while impl-shared has no open tasks in any other open milestone blocks on impl-shared
        c2_open, _, err2_open = self.run_cli("close-milestone", "--id", "M2", "--seq", "20")
        self.assertNotEqual(c2_open, 0)
        self.assertIn("impl-shared", err2_open)

        # Reassign T-02 to fresh wave worker impl-m2; impl-shared no longer has open M2 work so validate flags M1
        self.assertEqual(
            self.run_cli(
                "update-task", "--id", "T-02", "--owner-worker", "impl-m2", "--reason", "fresh wave author",
            )[0],
            0,
        )
        rc_val_m1, _, err_val_m1 = self.run_cli("validate")
        self.assertNotEqual(rc_val_m1, 0)
        self.assertIn("impl-shared", err_val_m1)
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-shared")[0], 0)

        # After T-02 finishes, impl-m2 (milestone=None) has no other open milestone tasks -> close M2 blocks
        self.complete_task("T-02")
        c2, _, err2 = self.run_cli("close-milestone", "--id", "M2", "--seq", "20")
        self.assertNotEqual(c2, 0)
        self.assertIn("impl-m2", err2)
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-m2")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M2", "--seq", "20")[0], 0)
        self.assertEqual(self.run_cli("validate")[0], 0)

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

    def test_cross_wave_milestone_reopen_and_activate_reopen(self) -> None:
        self.init_default(depth=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Dropped Wave")

        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Base API",
            "--owner-worker", "impl-1", "--files", "src/api.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "Consumer",
            "--owner-worker", "impl-2", "--files", "src/consumer.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M3", "--title", "Dropped Task",
            "--owner-worker", "impl-3", "--files", "src/drop.py",
        )

        self.complete_task("T-01")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "5")[0], 0)
        self.complete_task("T-02")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M2", "--seq", "10")[0], 0)
        self.assertEqual(
            self.run_cli("drop-milestone", "--id", "M3", "--reason", "out of scope")[0], 0
        )

        # Plain activate-milestone without --reopen still rejects closed and dropped milestones
        self.assertNotEqual(self.run_cli("activate-milestone", "--id", "M1")[0], 0)
        self.assertNotEqual(self.run_cli("activate-milestone", "--id", "M3")[0], 0)

        # Reopening T-01 with --cascade auto-reopens both closed M1 and M2
        rc, _, err = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "in_progress",
            "--reopen", "--cascade", "--reason", "fix schema bug",
        )
        self.assertEqual(rc, 0, err)
        state = self.load_state()
        for mid in ("M1", "M2"):
            self.assertEqual(state["milestones"][mid]["status"], "active")
            self.assertTrue(state["milestones"][mid]["active"])
            self.assertEqual(state["milestones"][mid]["reopened_reason"], "fix schema bug")
            self.assertTrue(state["milestones"][mid]["reopened_at"])
        self.assertIn("reopened milestone(s): M1, M2", state["replan_log"][-1]["detail"])

        # Reopen rejection on task inside a dropped milestone (simulate done task in dropped M3)
        state["tasks"]["T-03"]["status"] = "done"
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        rc_drop, _, err_drop = self.run_cli(
            "set-task-status", "--id", "T-03", "--status", "todo",
            "--reopen", "--reason", "revive",
        )
        self.assertNotEqual(rc_drop, 0)
        self.assertIn("activate-milestone --id M3 --reopen --reason", err_drop)

        # Restore cancelled status on T-03 and verify activate-milestone --reopen rules
        state["tasks"]["T-03"]["status"] = "cancelled"
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

        # --reopen requires explicit --reason and rejects already-open milestones
        self.assertNotEqual(self.run_cli("activate-milestone", "--id", "M3", "--reopen")[0], 0)
        self.assertNotEqual(
            self.run_cli("activate-milestone", "--id", "M1", "--reopen", "--reason", "noop")[0], 0
        )

        rc_rm, _, err_rm = self.run_cli(
            "activate-milestone", "--id", "M3", "--reopen", "--reason", "restored by user"
        )
        self.assertEqual(rc_rm, 0, err_rm)
        state2 = self.load_state()
        m3 = state2["milestones"]["M3"]
        self.assertEqual(m3["status"], "active")
        self.assertTrue(m3["active"])
        self.assertNotIn("dropped_reason", m3)
        self.assertEqual(m3["reopened_reason"], "restored by user")
        self.assertEqual(state2["tasks"]["T-03"]["status"], "cancelled")
        self.assertEqual(state2["replan_log"][-1]["action"], "reopen-milestone")

    def test_competitive_spike_groups_and_single_winner(self) -> None:
        self.init_default(depth=1, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Spike", "--active")
        self.run_cli(
            "add-worker", "--name", "spike-a", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "inherit",
        )
        self.run_cli(
            "add-worker", "--name", "spike-b", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-b", "--workspace", "inherit",
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Approach A",
                "--owner-worker", "spike-a", "--files", "src/solver.py",
                "--kind", "spike", "--competitive-group", "grp-solver",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Approach B",
                "--owner-worker", "spike-b", "--files", "src/solver.py",
                "--kind", "spike", "--competitive-group", "grp-solver",
            )[0],
            0,
        )

        # Shared ownership inside one competitive group passes validate and update-task
        self.assertEqual(self.run_cli("validate")[0], 0)
        self.assertEqual(
            self.run_cli(
                "update-task", "--id", "T-02", "--files", "src/solver.py,src/helper.py",
                "--kind", "spike", "--competitive-group", "grp-solver",
            )[0],
            0,
        )

        # Moving both to in_progress is allowed, but warns because both use workspace: inherit
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0], 0
        )
        rc_b, _, err_b = self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")
        self.assertEqual(rc_b, 0)
        self.assertIn("WARNING:", err_b)
        self.assertIn("grp-solver", err_b)

        # T-01 wins; T-02 is blocked from becoming done via complete-task or set-task-status
        self.complete_task("T-01", reviewer="ver-1")
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        rc_c2, _, err_c2 = self.run_cli("complete-task", "--id", "T-02", "--reviewer", "ver-2")
        self.assertNotEqual(rc_c2, 0)
        self.assertIn("grp-solver", err_c2)

        self.assertEqual(
            self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-2", "--result", "pass")[0],
            0,
        )
        rc_s2, _, err_s2 = self.run_cli("set-task-status", "--id", "T-02", "--status", "done")
        self.assertNotEqual(rc_s2, 0)
        self.assertIn("grp-solver", err_s2)

        # Tampered schedule with two done tasks in one competitive group fails validate
        tampered = self.load_state()
        tampered["tasks"]["T-02"]["status"] = "done"
        self.state_file.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
        rc_v, _, err_v = self.run_cli("validate")
        self.assertNotEqual(rc_v, 0)
        self.assertIn("[competitive]", err_v)

    def test_public_exports_and_40_cli_subcommands(self) -> None:
        required_v4 = {
            "SCHEMA_VERSION",
            "VALID_TASK_KINDS",
            "VALID_PROBE_KINDS",
            "VALID_REQ_KINDS",
            "VALID_REQ_STATUSES",
            "VALID_SOURCE_TIERS",
            "VALID_DIMENSION_TIERS",
            "VALID_VCS_MODES",
            "resolve_model_dimensions",
            "compute_worker_reuse_facts",
            "find_worker_reuse_warnings",
            "is_monitor_worker",
            "find_reviewer_other_tasks",
            "check_author_reuse_transition",
            "compute_dag_blocking",
            "compute_file_sha256",
            "compute_req_impact",
            "detect_vacuous_probe_output",
            "emit_jit_hints",
            "extract_url_host",
            "host_matches_blocked",
            "get_anchor_mirror_path",
            "write_anchor_mirror",
            "analyze_code_structure",
            "run_code_structure_check",
            "cmd_check_code",
            "cmd_check_schema",
            "cmd_verify_hooks",
            "check_schedule_schema",
            "check_catalog_schema",
            "check_artifact_dir_schema",
            "cmd_env_probe",
            "probe_environment",
            "cmd_write_brief",
            "render_brief_markdown",
            "write_task_or_worker_brief",
            "cmd_close_wave",
            "cmd_lock_request",
            "cmd_add_req",
            "cmd_update_req",
            "cmd_confirm_intent",
            "cmd_add_source",
            "cmd_apply_plan",
            "cmd_cancel_task",
            "cmd_record_review",
            "cmd_resolve_challenge",
            "cmd_add_issue",
            "cmd_close_issue",
            "cmd_set_metric",
            "cmd_handoff",
            "cmd_sync_models",
            "cmd_view",
        }
        exported = set(pm_track_lib.__all__)
        self.assertEqual(pm_track_lib.SCHEMA_VERSION, 4)
        self.assertEqual(pm_track_lib.VALID_REQ_KINDS, ("must", "optional", "wont"))
        self.assertEqual(pm_track_lib.VALID_MILESTONE_STATUSES, ("planned", "active", "closed", "dropped"))
        self.assertIn("fault", pm_track_lib.VALID_PROBE_KINDS)
        self.assertTrue(required_v4.issubset(exported), f"Missing exports: {required_v4 - exported}")
        for removed_name in (
            "compute_pert",
            "compute_cpm",
            "run_codebase_hygiene_check",
            "cmd_check_hygiene",
            "cmd_record_signoff",
            "cmd_supersede_task",
            "cmd_add_raid",
            "cmd_close_raid",
            "resolve_worker_model",
            "commands",
            "VALID_COMPLEXITIES",
            "VALID_COST_TIERS",
            "VALID_ISSUE_SEVERITIES",
            "VALID_METRIC_OPS",
            "VALID_WAVES",
            "VALID_RECALL_TIERS",
            "RECALL_ROTATION_BUDGETS",
            "COMPLEXITY_LOAD_WEIGHTS",
            "compute_worker_staleness",
            "compute_req_change_cost",
            "cmd_set_profile",
            "cmd_set_seq",
            "DEFAULT_MAX_SOURCE_LINES",
            "DEFAULT_MAX_TEST_LINES",
        ):
            self.assertNotIn(removed_name, exported)
            self.assertFalse(hasattr(pm_track_lib, removed_name))

        parser = pm_track.build_parser()
        subparsers_actions = [
            act for act in parser._actions if act.dest == "command" and hasattr(act, "choices")
        ]
        self.assertEqual(len(subparsers_actions), 1)
        subcommands = set(subparsers_actions[0].choices.keys())
        expected_40 = {
            "init", "apply-plan", "check-schema", "verify-hooks", "env-probe", "write-brief",
            "lock-request", "add-req",
            "update-req", "confirm-intent", "add-source", "add-milestone",
            "activate-milestone", "close-milestone", "drop-milestone",
            "add-task", "update-task", "cancel-task",
            "set-task-status", "run-verify", "record-review", "resolve-challenge", "complete-task",
            "add-worker", "switch-model", "kill-worker", "vendor-cooldown",
            "check-quota", "prepare-isolated-review", "add-issue",
            "close-issue", "set-metric", "check-code", "validate",
            "render", "handoff", "gc", "model-stats", "sync-models", "view",
        }
        self.assertEqual(len(subcommands), 40)
        self.assertEqual(subcommands, expected_40)

    def test_check_schema_v4_valid_and_v1_v2_v3_conflict_detection(self) -> None:
        # 1. Valid schema_version 4 schedule, catalog, and clean artifact dir pass with exit 0
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Build",
            "--owner-worker", "impl-1", "--files", "src/app.py",
        )
        v4_catalog = self.root / "v4-catalog.json"
        v4_catalog.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "models": {
                        "model-a": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "dimensions": {
                                "planning_and_precision": "strong",
                                "agentic_coding": "strong",
                                "critique_discipline": "standard",
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        clean_art = self.root / "clean_art"
        (clean_art / "briefs").mkdir(parents=True)
        (clean_art / "briefs" / "T-01.md").write_text(
            "Follow implementer-guide.md for edits.\n", encoding="utf-8"
        )
        self.assertEqual(
            self.run_cli("render", "--out", str(clean_art / "PROGRESS.md"))[0], 0
        )

        rc_ok, out_ok, err_ok = self.run_cli(
            "check-schema", "--catalog", str(v4_catalog), "--artifact-dir", str(clean_art)
        )
        self.assertEqual(rc_ok, 0, err_ok)
        self.assertIn("schema_version 4 check passed", out_ok)

        # 2. check-schema --catalog <v4-catalog.json> works cleanly when no schedule.json exists in cwd
        empty_cwd = self.root / "no_sched_cwd"
        empty_cwd.mkdir()
        proc_cat_only = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
                "check-schema", "--catalog", str(v4_catalog),
            ],
            cwd=str(empty_cwd),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_cat_only.returncode, 0, proc_cat_only.stderr)
        self.assertIn("schema_version 4 check passed", proc_cat_only.stdout)

        # 3. Conflicting v1 schedule.json reports every obsolete key
        v1_sched = self.root / "v1_schedule.json"
        v1_sched.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "project": "OldApp",
                    "profile": "Focused",
                    "depth": 1,
                    "wip_author": 3,
                    "wip_review": 2,
                    "integrity_mode": "development",
                    "last_milestone_seq": 0,
                    "milestones": {},
                    "raid": {},
                    "burnup_history": [],
                    "hygiene_rules": {},
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "tasks": {
                        "T-01": {
                            "id": "T-01",
                            "status": "superseded",
                            "optimistic": 1,
                            "verifications": [{"after_signoff_count": 0}],
                            "signoffs": [{"verifier": "v1", "verdict": "pass"}],
                        }
                    },
                    "workers": {
                        "impl-1": {
                            "name": "impl-1",
                            "context_tier": "shallow_recall",
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        proc_s1 = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
                "check-schema", "-f", str(v1_sched),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_s1.returncode, 1)
        for token in (
            "schema_version is 1",
            "'profile'",
            "'raid'",
            "'burnup_history'",
            "'hygiene_rules'",
            "tasks.T-01.optimistic",
            "tasks.T-01.signoffs",
            "after_signoff_count",
            "workers.impl-1.context_tier",
            "Target schema_version 4 structure:",
        ):
            self.assertIn(token, proc_s1.stderr)

        # 4. Conflicting v2 schedule.json reports obsolete v2 keys cleanly
        v2_sched = self.root / "v2_schedule.json"
        v2_sched.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "project": "V2App",
                    "profile": "adaptive",
                    "depth": 1,
                    "wip_limits": {"author": 3, "review": 2},
                    "integrity_mode": "development",
                    "last_milestone_seq": 0,
                    "milestones": {},
                    "issues": {},
                    "metrics": {},
                    "completion_history": [],
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "request_anchor": {
                        "locked": False,
                        "cumulative_rework_load": 2,
                        "peak_done_load": 6,
                    },
                    "requirements": {},
                    "sources": {},
                    "tasks": {
                        "T-01": {
                            "id": "T-01",
                            "complexity": "hard",
                        }
                    },
                    "workers": {
                        "impl-1": {
                            "name": "impl-1",
                            "recall_tier": "deep",
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        proc_s2 = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
                "check-schema", "-f", str(v2_sched),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_s2.returncode, 1)
        for token in (
            "schema_version is 2",
            "'profile'",
            "request_anchor.cumulative_rework_load",
            "request_anchor.peak_done_load",
            "tasks.T-01.complexity",
            "workers.impl-1.recall_tier",
        ):
            self.assertIn(token, proc_s2.stderr)

        # 5. Conflicting v1 and v2 model-catalog.json report legacy fields cleanly
        v1_cat = self.root / "v1_catalog.json"
        v1_cat.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "models": {
                        "old-model": {
                            "vendor": "openai",
                            "capability_tier": "flagship",
                            "best_roles": ["orchestrator"],
                            "avoid_roles": ["monitor"],
                            "context_durability": "deep_recall",
                            "local_stats": {"by_project": {"_legacy": {"tasks_total": 1}}},
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        rc_c1, _, err_c1 = self.run_cli("check-schema", "--no-schedule", "--catalog", str(v1_cat))
        self.assertEqual(rc_c1, 1)
        for token in (
            "schema_version is 1",
            "capability_tier",
            "best_roles",
            "avoid_roles",
            "context_durability",
            "_legacy",
        ):
            self.assertIn(token, err_c1)

        v2_cat = self.root / "v2_catalog.json"
        v2_cat.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "models": {
                        "v2-model": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "recall_tier": "deep",
                            "dimensions": {
                                "planning_and_precision": "strong",
                                "agentic_coding": "strong",
                                "critique_discipline": "standard",
                                "context_durability": "deep",
                            },
                            "local_stats": {
                                "by_complexity": {"hard": {"tasks_total": 1}},
                                "by_project": {
                                    "ProjA": {"by_complexity": {"hard": {"tasks_total": 1}}}
                                },
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        rc_c2, _, err_c2 = self.run_cli("check-schema", "--no-schedule", "--catalog", str(v2_cat))
        self.assertEqual(rc_c2, 1)
        for token in (
            "schema_version is 2",
            "recall_tier",
            "dimensions.context_durability",
            "local_stats.by_complexity",
            "by_project.ProjA.by_complexity",
        ):
            self.assertIn(token, err_c2)

        # 5b. Conflicting v3 schedule and v3 catalog are rejected cleanly under schema_version 4
        v3_sched = self.root / "v3_schedule.json"
        v3_sched.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "project": "V3App",
                    "depth": 1,
                    "wip_limits": {"author": 3, "review": 2},
                    "integrity_mode": "development",
                    "vcs": "git",
                    "frozen_paths": [],
                    "denied_paths": [],
                    "last_milestone_seq": 0,
                    "milestones": {},
                    "tasks": {},
                    "workers": {},
                    "issues": {},
                    "metrics": {
                        "fps": {"name": "fps", "op": "min", "target": 60, "unit": "fps", "updated_at": "2026-01-01T00:00:00Z"}
                    },
                    "completion_history": [],
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "request_anchor": {
                        "locked": True,
                        "provisional": False,
                        "core_goal": "Legacy v3",
                        "baseline_must": {"REQ-1": "Legacy dict"},
                        "goal_history": [],
                    },
                    "requirements": {},
                    "sources": {},
                    "blocked_domains": [],
                    "archived_workers": [],
                    "archived_reviewers": [],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        v3_cat = self.root / "v3_catalog.json"
        v3_cat.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "models": {
                        "v3-model": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "dimensions": {
                                "planning_and_precision": "strong",
                                "agentic_coding": "strong",
                                "critique_discipline": "standard",
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        proc_s3 = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
                "check-schema", "-f", str(v3_sched), "--catalog", str(v3_cat),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_s3.returncode, 1)
        for token in (
            "schema_version is 3, expected 4",
            "request_anchor.baseline_must must be a list of strings",
            "metrics.fps.op: obsolete key",
            "metrics.fps.target: obsolete key",
        ):
            self.assertIn(token, proc_s3.stderr)

        # 6. Stale artifact-dir reports *-playbook.md refs and old PROGRESS.md headings
        stale_art = self.root / "stale_art"
        (stale_art / "briefs").mkdir(parents=True)
        (stale_art / "briefs" / "T-01.md").write_text(
            "Read implementer-playbook.md and verifier-playbook.md first.\n",
            encoding="utf-8",
        )
        (stale_art / "PROGRESS.md").write_text(
            "## 3. Active-Wave Schedule\n## 4. Scope vs Completion Burnup\n## 6. RAID Register\n",
            encoding="utf-8",
        )
        rc_a1, _, err_a1 = self.run_cli(
            "check-schema", "--no-schedule", "--artifact-dir", str(stale_art)
        )
        self.assertEqual(rc_a1, 1)
        for token in (
            "implementer-playbook.md",
            "verifier-playbook.md",
            "## 3. Active-Wave Schedule",
            "## 4. Scope vs Completion Burnup",
            "## 6. RAID Register",
        ):
            self.assertIn(token, err_a1)

        # 7. Obsolete v0.8.0 enum and field names flagged by check-schema and strict catalog load
        obsolete_sched = self.root / "obsolete_enums_schedule.json"
        obsolete_sched.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "project": "ObsEnum",
                    "depth": 1,
                    "wip_limits": {"author": 3, "review": 2},
                    "integrity_mode": "development",
                    "last_milestone_seq": 0,
                    "milestones": {
                        "M1": {"id": "M1", "title": "Old", "active": False, "status": "completed"}
                    },
                    "tasks": {
                        "T-01": {"id": "T-01", "milestone": "M1", "wave": "active"}
                    },
                    "workers": {},
                    "issues": {
                        "I-01": {"id": "I-01", "kind": "risk", "severity": "high", "title": "Legacy"}
                    },
                    "metrics": {},
                    "completion_history": [],
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "request_anchor": {"locked": False},
                    "requirements": {
                        "REQ-1": {"id": "REQ-1", "kind": "should", "title": "Old should", "status": "active"},
                        "REQ-2": {"id": "REQ-2", "kind": "could", "title": "Old could", "status": "active"},
                    },
                    "sources": {},
                    "code_baseline": {"src/big.py": 1100},
                    "code_rules": {
                        "max_source_lines": 800,
                        "max_test_lines": 1600,
                        "layer_order": ["storage"],
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        obsolete_cat = self.root / "obsolete_cost_tier_catalog.json"
        obsolete_cat.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "models": {
                        "m-cost": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "cost_tier": "standard",
                            "dimensions": {
                                "planning_and_precision": "standard",
                                "agentic_coding": "standard",
                                "critique_discipline": "standard",
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        proc_obs = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
                "check-schema", "-f", str(obsolete_sched), "--catalog", str(obsolete_cat),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_obs.returncode, 1)
        for token in (
            "milestones.M1.status is 'completed'",
            "tasks.T-01.wave",
            "issues.I-01.severity",
            "requirements.REQ-1.kind is 'should'",
            "requirements.REQ-2.kind is 'could'",
            "models.m-cost.cost_tier",
            "obsolete top-level key 'code_baseline'",
            "code_rules.max_source_lines",
            "code_rules.max_test_lines",
        ):
            self.assertIn(token, proc_obs.stderr)
        with self.assertRaises(ValueError):
            pm_track_lib.load_local_catalog_models(obsolete_cat, strict=True)
        with self.assertRaises(ValueError):
            pm_track.load_schedule(obsolete_sched)

        # Schedule with only code_rules.max_source_lines / max_test_lines is also rejected on load
        obsolete_rules_sched = self.root / "obsolete_code_rules_schedule.json"
        obsolete_rules_sched.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "project": "ObsRules",
                    "depth": 1,
                    "wip_limits": {"author": 3, "review": 2},
                    "integrity_mode": "development",
                    "last_milestone_seq": 0,
                    "milestones": {},
                    "tasks": {},
                    "workers": {},
                    "issues": {},
                    "metrics": {},
                    "completion_history": [],
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "request_anchor": {"locked": False},
                    "requirements": {},
                    "sources": {},
                    "code_rules": {
                        "max_source_lines": 800,
                        "max_test_lines": 1600,
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            pm_track.load_schedule(obsolete_rules_sched)

    def test_strict_schema_v4_rejection_on_v1_v2_v3_schedule_and_catalog(self) -> None:
        # Reject v1, v2, and v3 schedule.json on load_schedule, validate, render, and add-task
        for bad_ver in (1, 2, 3):
            self.state_file.write_text(
                json.dumps({"schema_version": bad_ver, "project": "Legacy", "milestones": {}, "tasks": {}}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                pm_track.load_schedule(self.state_file)
            for argv in (
                ("validate",),
                ("render", "--out", str(self.progress_file)),
                (
                    "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Blocked",
                    "--owner-worker", "impl-1", "--files", "a.py",
                ),
            ):
                rc, _, err = self.run_cli(*argv)
                self.assertEqual(rc, 1, f"Expected exit 1 for v{bad_ver} {argv}")
                self.assertIn("check-schema", err)

        # Reject v1, v2, and v3 model-catalog.json on sync-models and model-stats --catalog
        self.init_default(depth=1)
        for bad_ver in (1, 2, 3):
            bad_cat = self.root / f"v{bad_ver}_reject_catalog.json"
            bad_cat.write_text(
                json.dumps(
                    {
                        "schema_version": bad_ver,
                        "models": {
                            "old-model": {
                                "vendor": "openai",
                                "supports_vision": True,
                                "dimensions": {
                                    "planning_and_precision": "standard",
                                    "agentic_coding": "standard",
                                    "critique_discipline": "standard",
                                },
                            }
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            rc_sm, _, err_sm = self.run_cli(
                "sync-models", "--models-json", json.dumps(["gpt-5"]),
                "--catalog", str(bad_cat), "--offline",
            )
            self.assertEqual(rc_sm, 1)
            self.assertIn("check-schema", err_sm)

            rc_ms, _, err_ms = self.run_cli("model-stats", "--catalog", str(bad_cat))
            self.assertEqual(rc_ms, 1)
            self.assertIn("check-schema", err_ms)

    def test_confirm_before_activate_milestone_blocks_until_confirm_intent(self) -> None:
        self.init_default(depth=1)

        # Combining --active or --status active with --confirm-before-activate is rejected
        rc_act, _, err_act = self.run_cli(
            "add-milestone", "--id", "M4", "--title", "Plots", "--active", "--confirm-before-activate",
        )
        self.assertNotEqual(rc_act, 0)
        self.assertIn("confirm-before-activate", err_act)
        self.assertNotEqual(
            self.run_cli(
                "add-milestone", "--id", "M4", "--title", "Plots",
                "--status", "active", "--confirm-before-activate",
            )[0],
            0,
        )

        # Planned milestone with --confirm-before-activate registers cleanly
        rc_add, _, err_add = self.run_cli(
            "add-milestone", "--id", "M4", "--title", "Plots", "--confirm-before-activate",
        )
        self.assertEqual(rc_add, 0, err_add)
        m4 = self.load_state()["milestones"]["M4"]
        self.assertEqual(m4["status"], "planned")
        self.assertFalse(m4["active"])
        self.assertTrue(m4["confirm_before_activate"])
        self.assertFalse(m4["intent_confirmed"])

        # activate-milestone AND set-task-status in_progress are blocked until confirm-intent runs
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-M4", "--milestone", "M4", "--title", "Plot figures",
                "--owner-worker", "impl-plots", "--files", "src/plots.py",
            )[0],
            0,
        )
        rc_blk, _, err_blk = self.run_cli("activate-milestone", "--id", "M4")
        self.assertNotEqual(rc_blk, 0)
        self.assertIn("confirm-intent", err_blk)

        rc_task_blk, _, err_task_blk = self.run_cli(
            "set-task-status", "--id", "T-M4", "--status", "in_progress"
        )
        self.assertNotEqual(rc_task_blk, 0)
        self.assertIn("confirm-intent", err_task_blk)
        self.assertEqual(self.load_state()["tasks"]["T-M4"]["status"], "todo")

        # confirm-intent unlocks both activate-milestone and set-task-status in_progress
        rc_ci, _, err_ci = self.run_cli(
            "confirm-intent", "--milestone", "M4", "--note", "approved",
        )
        self.assertEqual(rc_ci, 0, err_ci)
        self.assertTrue(self.load_state()["milestones"]["M4"]["intent_confirmed"])

        rc_go, _, err_go = self.run_cli("activate-milestone", "--id", "M4")
        self.assertEqual(rc_go, 0, err_go)
        m4_after = self.load_state()["milestones"]["M4"]
        self.assertEqual(m4_after["status"], "active")
        self.assertTrue(m4_after["active"])
        rc_task_go, _, err_task_go = self.run_cli(
            "set-task-status", "--id", "T-M4", "--status", "in_progress"
        )
        self.assertEqual(rc_task_go, 0, err_task_go)
        self.assertEqual(self.load_state()["tasks"]["T-M4"]["status"], "in_progress")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_env_probe_repo_python_path_and_outputs(self) -> None:
        # 1. Non-git directory reports snapshot mode and writes JSON output cleanly
        non_git = self.root / "plain_dir"
        non_git.mkdir()
        out_json = self.root / "env-summary.json"
        rc_ng, stdout_ng, err_ng = self.run_cli(
            "env-probe", "--repo-dir", str(non_git), "--out", str(out_json)
        )
        self.assertEqual(rc_ng, 0, err_ng)
        rep_ng = json.loads(stdout_ng)
        self.assertEqual(rep_ng["vcs_detected"], "snapshot")
        self.assertIsNone(rep_ng["git_head"])
        self.assertEqual(rep_ng["python_executable"], sys.executable)
        self.assertIsInstance(rep_ng["available_tools"], dict)
        self.assertIn("git", rep_ng["available_tools"])
        self.assertTrue(out_json.is_file())
        written_json = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertEqual(written_json["vcs_detected"], "snapshot")
        self.assertEqual(written_json["python_executable"], sys.executable)

        # 2. Git repo + --write-python-path into isolated SWARM_TEAMWORK_GUARDS_PATH parent + .md output
        if shutil.which("git") is None:
            return
        repo_dir = self.root / "probe_repo"
        head_sha = init_git_repo(repo_dir)
        out_md = self.root / "env-summary.md"
        rc_git, stdout_git, err_git = self.run_cli(
            "env-probe", "--repo-dir", str(repo_dir), "--write-python-path", "--out", str(out_md)
        )
        self.assertEqual(rc_git, 0, err_git)
        rep_git = json.loads(stdout_git)
        self.assertEqual(rep_git["vcs_detected"], "git")
        self.assertEqual(rep_git["git_head"], head_sha)

        expected_py_file = Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"]).parent / "python-path.txt"
        self.assertTrue(expected_py_file.is_file())
        self.assertEqual(expected_py_file.read_text(encoding="utf-8").strip(), sys.executable)
        self.assertEqual(rep_git["python_path_file"], expected_py_file.as_posix())

        self.assertTrue(out_md.is_file())
        md_text = out_md.read_text(encoding="utf-8")
        self.assertIn("# Environment Summary", md_text)
        self.assertIn(head_sha, md_text)
        self.assertIn("`git`", md_text)
        self.assertIn("## Available Tools", md_text)
        self.assertIn(expected_py_file.as_posix(), md_text)

    def test_write_brief_roles_scrubbing_and_apply_plan_write_briefs(self) -> None:
        repo_dir = self.root / "brief_repo"
        head_sha = init_git_repo(repo_dir) if shutil.which("git") is not None else None
        init_args = [
            "init", "--project", "BriefApp", "--depth", "1",
            "--frozen-paths", "src/frozen.py", "--denied-paths", "secrets/",
        ]
        if head_sha:
            init_args.extend(["--repo-dir", str(repo_dir)])
        self.assertEqual(self.run_cli(*init_args)[0], 0)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-source", "--id", "SRC-1", "--tier", "1", "--locator", "DOI:10.1000/spec", "--title", "Spec")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Core output", "--sources", "SRC-1")
        self.run_cli("add-req", "--id", "REQ-W1", "--kind", "wont", "--title", "No legacy plugin")
        self.run_cli("set-metric", "--name", "fps", "--min", "60", "--unit", "fps")
        self.run_cli("lock-request", "--goal", "Ship verified BriefApp.")

        self.run_cli(
            "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
        )
        self.run_cli(
            "add-worker", "--name", "exp-1", "--parent", "coordinator", "--tier", "1",
            "--role", "explorer", "--model", "model-a", "--workspace", "inherit",
        )
        self.run_cli(
            "add-worker", "--name", "crit-1", "--parent", "coordinator", "--tier", "1",
            "--role", "critic", "--model", "model-b", "--workspace", "inherit",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Implement engine",
            "--owner-worker", "impl-1", "--files", "src/engine.py",
            "--reqs", "REQ-1", "--sources", "SRC-1", "--required-metrics", "fps",
            "--review-lenses", "code", "--require-cold-review",
        )

        # 1. Implementer brief includes base-ref, files, frozen_paths, reqs, wont, sources, metrics, guide, pointer
        rc_impl, out_impl, err_impl = self.run_cli(
            "write-brief", "--task", "T-01", "--notes", "Keep hot loop allocation-free."
        )
        self.assertEqual(rc_impl, 0, err_impl)
        impl_res = json.loads(out_impl)
        impl_brief_path = Path(impl_res["brief_path"])
        self.assertTrue(impl_brief_path.is_file())
        self.assertTrue(impl_res["role_guide"].endswith("/references/implementer-guide.md"))
        ptr = impl_res["board_pointer"]
        self.assertLess(len(ptr), 500)
        self.assertNotIn("\n", ptr)
        self.assertNotIn("```", ptr)
        self.assertNotIn("~~~", ptr)
        self.assertNotIn("!", ptr)
        self.assertNotIn("\u2014", ptr)

        impl_md = impl_brief_path.read_text(encoding="utf-8")
        if head_sha:
            self.assertIn(head_sha, impl_md)
        for token in (
            "`src/engine.py`",
            "`src/frozen.py`",
            "`secrets/`",
            "`REQ-1`",
            "`REQ-W1`",
            "`SRC-1`",
            "`fps`: >= 60 fps",
            impl_res["role_guide"],
            "technical-writing-guide.md",
            "Keep hot loop allocation-free.",
            "CODEBASE_MAP.md",
            "CONTRACTS.md",
            "contracts/",
        ):
            self.assertIn(token, impl_md)
        self.assertNotIn("REQUEST.md", impl_md)
        self.assertNotIn("DECISIONS.md", impl_md)

        # 2. isolated-reviewer brief lists staged deliverable and scrubs repository code paths
        deliverable = self.root / "guide.md"
        deliverable.write_text("# User Guide\nStandalone content.\n", encoding="utf-8")
        self.assertEqual(
            self.run_cli(
                "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(self.root),
                "--sources", str(deliverable), "--worker", "iso-1",
            )[0],
            0,
        )
        rc_iso, out_iso, err_iso = self.run_cli(
            "write-brief", "--task", "T-01", "--worker", "iso-1", "--role", "isolated-reviewer"
        )
        self.assertEqual(rc_iso, 0, err_iso)
        iso_res = json.loads(out_iso)
        self.assertTrue(iso_res["role_guide"].endswith("/references/verifier-guide.md"))
        self.assertLess(len(iso_res["board_pointer"]), 500)
        self.assertNotIn("```", iso_res["board_pointer"])
        iso_md = Path(iso_res["brief_path"]).read_text(encoding="utf-8")
        self.assertIn("## Staged Deliverables", iso_md)
        self.assertIn("isolated/T-01", iso_md)
        for scrubbed in (
            "src/engine.py",
            "src/frozen.py",
            "secrets/",
            "Repository Directory:",
            "Base Ref:",
            "REQ-1",
            "SRC-1",
        ):
            self.assertNotIn(scrubbed, iso_md)

        # 3. Non-task explorer and critic briefs succeed without --task; implementer without --task fails
        rc_exp, out_exp, err_exp = self.run_cli("write-brief", "--worker", "exp-1", "--role", "explorer")
        self.assertEqual(rc_exp, 0, err_exp)
        exp_res = json.loads(out_exp)
        self.assertTrue(exp_res["role_guide"].endswith("/references/setup-models-and-env.md"))
        self.assertTrue(Path(exp_res["brief_path"]).is_file())
        self.assertLess(len(exp_res["board_pointer"]), 500)
        exp_md = Path(exp_res["brief_path"]).read_text(encoding="utf-8")
        self.assertIn("tmp/env-summary.md", exp_md)
        self.assertIn("tmp/exp-1/", exp_md)

        rc_crit, out_crit, err_crit = self.run_cli("write-brief", "--worker", "crit-1", "--role", "critic")
        self.assertEqual(rc_crit, 0, err_crit)
        crit_res = json.loads(out_crit)
        self.assertTrue(crit_res["role_guide"].endswith("/references/verifier-guide.md"))
        self.assertTrue(Path(crit_res["brief_path"]).is_file())
        self.assertLess(len(crit_res["board_pointer"]), 500)

        self.assertEqual(
            self.run_cli("write-brief", "--worker", "impl-1", "--role", "implementer")[0], 1
        )

        # 4. apply-plan --write-briefs generates briefs honoring brief_notes and external_deliverable
        ap_dir = self.root / "ap_briefs"
        ap_dir.mkdir()
        ap_sched = ap_dir / "schedule.json"
        plan_obj = {
            "init": {"project": "PlanBriefs", "depth": 1},
            "milestones": [{"id": "M1", "title": "Docs", "active": True}],
            "requirements": [{"id": "REQ-1", "kind": "must", "title": "Write external paper"}],
            "tasks": [
                {
                    "id": "T-DOC",
                    "milestone": "M1",
                    "title": "Author paper",
                    "owner_worker": "impl-doc",
                    "files": ["paper/main.md"],
                    "reqs": ["REQ-1"],
                    "brief_notes": "Keep all equations on display lines.",
                    "external_deliverable": True,
                }
            ],
            "lock_request": {"goal": "Publish standalone paper."},
        }
        proc_ap = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"), "-f", str(ap_sched),
                "apply-plan", "--plan-json", json.dumps(plan_obj), "--write-briefs",
            ],
            capture_output=True, text=True, env=dict(os.environ), check=False,
        )
        self.assertEqual(proc_ap.returncode, 0, proc_ap.stderr)
        ap_payload = json.loads(proc_ap.stdout)
        self.assertEqual(len(ap_payload["written_briefs"]), 1)
        wb = ap_payload["written_briefs"][0]
        self.assertLess(len(wb["board_pointer"]), 500)
        self.assertNotIn("```", wb["board_pointer"])
        wb_md = Path(wb["brief_path"]).read_text(encoding="utf-8")
        self.assertIn("Keep all equations on display lines.", wb_md)
        self.assertIn("technical-writing-guide.md", wb_md)
        self.assertIn("`paper/main.md`", wb_md)

    def test_v101_schema_awaiting_user_decision_and_apply_plan_amend_unlock(self) -> None:
        req_file = self.root / "REQUEST.md"
        req_file.write_text("# Request\nInitial goal.\n", encoding="utf-8")
        init_plan = {
            "init": {"project": "V101Schema", "depth": 1},
            "milestones": [{"id": "M1", "title": "Core", "active": True}],
            "requirements": [{"id": "REQ-1", "kind": "must", "title": "Core schema"}],
            "workers": [
                {
                    "name": "chal-1",
                    "parent": "coordinator",
                    "tier": 1,
                    "role": "challenger",
                    "model": "model-a",
                    "workspace": "inherit",
                }
            ],
            "tasks": [
                {
                    "id": "T-01",
                    "milestone": "M1",
                    "title": "Build core",
                    "owner_worker": "impl-1",
                    "files": ["src/core.py"],
                    "reqs": ["REQ-1"],
                }
            ],
            "lock_request": {"goal": "Initial v101 goal.", "request_file": str(req_file)},
        }
        rc_ap1, _, err_ap1 = self.run_cli("apply-plan", "--plan-json", json.dumps(init_plan))
        self.assertEqual(rc_ap1, 0, err_ap1)
        st = self.load_state()
        self.assertIs(st["tasks"]["T-01"]["awaiting_user_decision"], False)

        # check-schema accepts bool awaiting_user_decision and rejects non-bool values
        rc_cs_ok, _, err_cs_ok = self.run_cli("check-schema")
        self.assertEqual(rc_cs_ok, 0, err_cs_ok)
        for bad_val in ("yes", 1):
            bad_state = self.load_state()
            bad_state["tasks"]["T-01"]["awaiting_user_decision"] = bad_val
            bad_path = self.root / f"bad_await_{bad_val}.json"
            bad_path.write_text(json.dumps(bad_state, indent=2), encoding="utf-8")
            proc_bad = subprocess.run(
                [sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"), "-f", str(bad_path), "check-schema"],
                capture_output=True, text=True, env=dict(os.environ), check=False,
            )
            self.assertEqual(proc_bad.returncode, 1)
            self.assertIn("awaiting_user_decision must be a boolean", proc_bad.stdout + proc_bad.stderr)

        # Escalate T-01, then verify apply-plan lock_request amend_goal auto-clears awaiting_user_decision
        rev_file = self.state_file.parent / "reviews" / "T-01-chal.md"
        rev_file.parent.mkdir(parents=True, exist_ok=True)
        rev_file.write_text("# Challenge\nVerified conflict.\n", encoding="utf-8")
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "blocked")[0], 0)
        self.assertEqual(
            self.run_cli(
                "resolve-challenge", "--task", "T-01", "--challenger", "chal-1",
                "--decision", "escalate-user", "--reason", "Hardware constraint",
                "--review-file", "reviews/T-01-chal.md",
            )[0],
            0,
        )
        self.assertIs(self.load_state()["tasks"]["T-01"]["awaiting_user_decision"], True)

        req_file.write_text("# Request\nAmended goal.\n", encoding="utf-8")
        amend_plan = {
            "lock_request": {
                "goal": "Amended v101 goal.",
                "amend_goal": True,
                "reason": "User approved goal change",
                "user_seq": 19,
                "request_file": str(req_file),
            }
        }
        rc_ap2, _, err_ap2 = self.run_cli("apply-plan", "--plan-json", json.dumps(amend_plan))
        self.assertEqual(rc_ap2, 0, err_ap2)
        st_after = self.load_state()
        self.assertIs(st_after["tasks"]["T-01"]["awaiting_user_decision"], False)
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_v102_apply_plan_rejects_archived_worker_reuse_and_intra_batch_dup(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-m1", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M1",
            )[0],
            0,
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Wave 1 task",
            "--owner-worker", "impl-m1", "--files", "src/w1.py",
        )
        self.complete_task("T-01", reviewer="ver-m1")
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-m1")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "5")[0], 0)

        art = self.root / "gc_arch_art"
        art.mkdir()
        rc_gc, _, err_gc = self.run_cli(
            "gc", "--artifact-dir", str(art), "--archive-closed-milestones", "--seq", "6"
        )
        self.assertEqual(rc_gc, 0, err_gc)
        st_archived = self.load_state()
        self.assertNotIn("impl-m1", st_archived["workers"])
        self.assertIn("impl-m1", st_archived["archived_workers"])

        # Negative 1: apply-plan rejects reusing archived worker name atomically
        raw_before = self.state_file.read_bytes()
        reuse_plan = {
            "workers": [
                {
                    "name": "impl-m1",
                    "parent": "coordinator",
                    "tier": 1,
                    "role": "implementer",
                    "model": "model-a",
                    "workspace": "share",
                    "milestone": "M2",
                }
            ]
        }
        rc_reuse, _, err_reuse = self.run_cli("apply-plan", "--plan-json", json.dumps(reuse_plan))
        self.assertEqual(rc_reuse, 1)
        self.assertIn("was already used and archived in an earlier milestone", err_reuse)
        self.assertEqual(self.state_file.read_bytes(), raw_before)

        # Negative 2: intra-batch duplicate worker name fails cleanly
        dup_plan = {
            "workers": [
                {
                    "name": "impl-m2",
                    "parent": "coordinator",
                    "tier": 1,
                    "role": "implementer",
                    "model": "model-a",
                    "workspace": "share",
                    "milestone": "M2",
                },
                {
                    "name": "impl-m2",
                    "parent": "coordinator",
                    "tier": 1,
                    "role": "implementer",
                    "model": "model-b",
                    "workspace": "share",
                    "milestone": "M2",
                },
            ]
        }
        rc_dup, _, err_dup = self.run_cli("apply-plan", "--plan-json", json.dumps(dup_plan))
        self.assertEqual(rc_dup, 1)
        self.assertIn("already exists", err_dup)
        self.assertEqual(self.state_file.read_bytes(), raw_before)

        # Positive: fresh worker name succeeds
        fresh_plan = {
            "workers": [
                {
                    "name": "impl-m2",
                    "parent": "coordinator",
                    "tier": 1,
                    "role": "implementer",
                    "model": "model-a",
                    "workspace": "share",
                    "milestone": "M2",
                }
            ]
        }
        rc_fresh, _, err_fresh = self.run_cli("apply-plan", "--plan-json", json.dumps(fresh_plan))
        self.assertEqual(rc_fresh, 0, err_fresh)
        self.assertIn("impl-m2", self.load_state()["workers"])
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_v110_r1_update_task_blocked_while_awaiting_user_decision(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "chal-r1", "--parent", "coordinator", "--tier", "1",
                "--role", "challenger", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T1", "--milestone", "M1", "--title", "Core task",
                "--owner-worker", "impl-1", "--files", "src/t1.py",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T1", "--status", "blocked")[0], 0)
        rev_file = self.state_file.parent / "reviews" / "T1-chal.md"
        rev_file.parent.mkdir(parents=True, exist_ok=True)
        rev_file.write_text("# Evidence\nConflict verified.\n", encoding="utf-8")
        self.assertEqual(
            self.run_cli(
                "resolve-challenge", "--task", "T1", "--challenger", "chal-r1",
                "--decision", "escalate-user", "--reason", "Spec conflict",
                "--review-file", "reviews/T1-chal.md",
            )[0],
            0,
        )
        self.assertIs(self.load_state()["tasks"]["T1"]["awaiting_user_decision"], True)

        # R1: update-task without --clear-user-decision fails while awaiting_user_decision is True
        rc_move, _, err_move = self.run_cli("update-task", "--id", "T1", "--milestone", "M2")
        self.assertEqual(rc_move, 1)
        self.assertIn("Cannot modify or move task 'T1' while awaiting_user_decision is True", err_move)
        self.assertEqual(self.load_state()["tasks"]["T1"]["milestone"], "M1")

        # Unlock via --clear-user-decision succeeds and allows subsequent updates
        rc_unlock, _, err_unlock = self.run_cli(
            "update-task", "--id", "T1", "--clear-user-decision",
            "--user-seq", "7", "--reason", "User approved moving T1 to M2",
            "--milestone", "M2",
        )
        self.assertEqual(rc_unlock, 0, err_unlock)
        st_after = self.load_state()
        self.assertIs(st_after["tasks"]["T1"]["awaiting_user_decision"], False)
        self.assertEqual(st_after["tasks"]["T1"]["milestone"], "M2")

        rc_edit, _, err_edit = self.run_cli("update-task", "--id", "T1", "--title", "Moved task")
        self.assertEqual(rc_edit, 0, err_edit)
        self.assertEqual(self.load_state()["tasks"]["T1"]["title"], "Moved task")

    def test_v110_r4_provisional_apply_plan_amend_goal_and_resource_lock(self) -> None:
        self.init_default(depth=1)
        req_file = self.root / "REQUEST_R4.md"
        req_file.write_text("# Request\nProvisional goal.\n", encoding="utf-8")
        self.assertEqual(
            self.run_cli("add-milestone", "--id", "M0", "--title", "Sample", "--active", "--user-check")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Provisional core")[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-BASE", "--milestone", "M0", "--title", "Baseline slice",
                "--owner-worker", "impl-0", "--files", "src/base.py", "--reqs", "REQ-1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("lock-request", "--goal", "Provisional goal v1", "--request-file", str(req_file))[0],
            0,
        )
        self.assertTrue(self.load_state()["request_anchor"]["provisional"])

        # R4: provisional apply-plan lock_request with amend_goal=True and unchanged goal fails cleanly
        raw_before = self.state_file.read_bytes()
        noop_amend_plan = {
            "lock_request": {
                "goal": "Provisional goal v1",
                "amend_goal": True,
                "reason": "Same goal should fail",
                "request_file": str(req_file),
            }
        }
        rc_r4, _, err_r4 = self.run_cli("apply-plan", "--plan-json", json.dumps(noop_amend_plan))
        self.assertEqual(rc_r4, 1)
        self.assertIn(
            "lock_request.amend_goal requires a new goal that differs from the current core goal.",
            err_r4,
        )
        self.assertEqual(self.state_file.read_bytes(), raw_before)

        # Valid different goal succeeds
        good_amend_plan = {
            "lock_request": {
                "goal": "Provisional goal v2",
                "amend_goal": True,
                "reason": "User updated provisional goal",
                "request_file": str(req_file),
            }
        }
        rc_r4_ok, _, err_r4_ok = self.run_cli("apply-plan", "--plan-json", json.dumps(good_amend_plan))
        self.assertEqual(rc_r4_ok, 0, err_r4_ok)
        self.assertEqual(self.load_state()["request_anchor"]["core_goal"], "Provisional goal v2")

        # apply-plan task resource_lock validation: invalid rejected atomically, valid persisted
        raw_before_rl = self.state_file.read_bytes()
        for bad_lock in ("bad lock", "-dash", "x" * 33, 123):
            bad_rl_plan = {
                "tasks": [
                    {
                        "id": "T-BADRL",
                        "milestone": "M0",
                        "title": "Bad lock",
                        "owner_worker": "impl-1",
                        "files": ["src/bad.py"],
                        "resource_lock": bad_lock,
                    }
                ]
            }
            rc_brl, _, err_brl = self.run_cli("apply-plan", "--plan-json", json.dumps(bad_rl_plan))
            self.assertEqual(rc_brl, 1, f"Expected rejection for {bad_lock!r}")
            self.assertIn("invalid resource_lock", err_brl)
            self.assertEqual(self.state_file.read_bytes(), raw_before_rl)

        good_rl_plan = {
            "tasks": [
                {
                    "id": "T-RL1",
                    "milestone": "M0",
                    "title": "Compute task",
                    "owner_worker": "impl-1",
                    "files": ["src/compute.py"],
                    "reqs": ["REQ-1"],
                    "resource_lock": "gpu_0-compute",
                }
            ]
        }
        rc_grl, _, err_grl = self.run_cli("apply-plan", "--plan-json", json.dumps(good_rl_plan))
        self.assertEqual(rc_grl, 0, err_grl)
        self.assertEqual(self.load_state()["tasks"]["T-RL1"]["resource_lock"], "gpu_0-compute")
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Tampered invalid resource_lock on disk is caught by validate
        tampered = self.load_state()
        tampered["tasks"]["T-RL1"]["resource_lock"] = "bad lock!"
        self.state_file.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
        rc_val_bad, _, err_val_bad = self.run_cli("validate")
        self.assertEqual(rc_val_bad, 1)
        self.assertIn("[resource-lock]", err_val_bad)


if __name__ == "__main__":
    unittest.main()
