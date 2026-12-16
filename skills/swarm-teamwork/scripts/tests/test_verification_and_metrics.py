#!/usr/bin/env python3
"""Unit tests for verification runs, reviews, multi-lens checks, metrics, and adversarial probes."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pm_track  # noqa: E402
from tests.helpers import PMTrackTestBase  # noqa: E402


class TestVerificationAndMetrics(PMTrackTestBase):
    """Tests for run-verify, record-review, complete-task, metrics, lenses, and vacuous checks."""

    def test_binary_0_100_rule_and_dependency_enforcement(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Base",
            "--owner-worker", "impl-1", "--files", "src/base.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Child",
            "--owner-worker", "impl-2", "--files", "src/child.py", "--deps", "T-01",
        )

        # Cannot mark T-01 done with no evidence or review
        code, _, err = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertNotEqual(code, 0)
        self.assertIn("verification", err.lower())
        self.assertIn("independent review", err.lower())

        # Failing verification alone does not satisfy binary 0/100
        fail_cmd = f'"{sys.executable}" -B -c "import sys; print(\'bad\'); sys.exit(2)"'
        v_fail_code, _, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", fail_cmd, "--log-dir", str(self.log_dir),
            "--label", "fail1",
        )
        self.assertEqual(v_fail_code, 2)
        self.assertNotEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0)

        # Add passing verification to T-02 and review, but T-01 is still not done
        pass_cmd = f'"{sys.executable}" -B -c "print(\'passed\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-02", "--reviewer", "crit-2", "--result", "pass",
            )[0],
            0,
        )
        code_dep, _, err_dep = self.run_cli("set-task-status", "--id", "T-02", "--status", "done")
        self.assertNotEqual(code_dep, 0)
        self.assertIn("T-01", err_dep)

        # Complete T-01 with passing verify + independent review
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
        self.assertEqual(
            self.run_cli(
                "set-task-status", "--id", "T-01", "--status", "done", "--commit", "abc1234"
            )[0],
            0,
        )

        # Now T-02 can transition to done
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-02", "--status", "done")[0], 0)
        self.assertEqual(self.load_state()["tasks"]["T-01"]["commit"], "abc1234")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_self_review_rejection_and_three_round_loop_tracking(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Parser",
            "--owner-worker", "impl-parse", "--files", "src/parser.py",
        )

        # Self-review must fail
        code_self, _, err_self = self.run_cli(
            "record-review", "--task", "T-01", "--reviewer", "impl-parse", "--result", "pass",
        )
        self.assertNotEqual(code_self, 0)
        self.assertIn("Self-review rejected", err_self)

        # Three consecutive failures trigger loop-breaker warning on round 3
        for r in (1, 2, 3):
            code, out, err = self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-parse", "--result", "fail",
                "--review-file", f"reviews/T-01-r{r}.md", "--round", str(r),
            )
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertEqual(payload["consecutive_rejection_rounds"], r)
            if r == 1:
                self.assertFalse(payload["loop_breaker_triggered"])
                self.assertFalse(payload["needs_arch_challenge"])
                self.assertEqual(err, "")
            elif r == 2:
                self.assertFalse(payload["loop_breaker_triggered"])
                self.assertTrue(payload["needs_arch_challenge"])
                self.assertIn("Next:", err)
            else:
                self.assertTrue(payload["loop_breaker_triggered"])
                self.assertTrue(payload["needs_arch_challenge"])
                self.assertIn("3 consecutive rejection rounds", err)

        # Passing round 4 resets consecutive rejection counter to 0
        code4, out4, _ = self.run_cli(
            "record-review", "--task", "T-01", "--reviewer", "crit-parse", "--result", "pass",
            "--round", "4",
        )
        self.assertEqual(code4, 0)
        self.assertEqual(json.loads(out4)["consecutive_rejection_rounds"], 0)

    def test_real_run_verify_log_capture_and_sha256(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Check",
            "--owner-worker", "impl-1", "--files", "src/check.py",
        )

        sub_dir = self.root / "work"
        sub_dir.mkdir()
        (sub_dir / "marker.txt").write_text("hello-verify", encoding="utf-8")

        pass_cmd = f'"{sys.executable}" -B -c "print(open(\'marker.txt\').read())"'
        code, out, err = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
            "--cwd", str(sub_dir), "--label", "smoke",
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
        fail_cmd = f'"{sys.executable}" -B -c "import sys; print(\'err-line\'); sys.exit(4)"'
        f_code, f_out, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", fail_cmd, "--log-dir", str(self.log_dir),
            "--label", "broken",
        )
        self.assertEqual(f_code, 4)
        f_summary = json.loads(f_out)
        self.assertEqual(f_summary["exit_code"], 4)
        self.assertTrue(Path(f_summary["log_path"]).exists())
        self.assertEqual(len(self.load_state()["tasks"]["T-01"]["verifications"]), 2)

    def test_verification_freshness_latest_fail_and_post_review_fail(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Freshness Check",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -B -c "import sys; sys.exit(2)"'

        # 1. Passing verification followed by failing verification -> done must fail
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "v",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", fail_cmd, "--log-dir", str(self.log_dir),
                "--label", "v",
            )[0],
            2,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-1", "--result", "pass",
            )[0],
            0,
        )
        c_stale_v, _, err_stale_v = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertNotEqual(c_stale_v, 0)
        self.assertIn("latest verification run did not pass", err_stale_v)

        # 2. Pass verify -> fail review -> pass review (same second) -> done must fail
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "v",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-1", "--result", "fail",
                "--round", "2",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-1", "--result", "pass",
                "--round", "3",
            )[0],
            0,
        )
        c_stale_s, _, err_stale_s = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertNotEqual(c_stale_s, 0)
        self.assertIn("after failed review round 2", err_stale_s)

        # 3. Re-verify pass after fail review -> done succeeds
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "v",
            )[0],
            0,
        )
        c_ok, _, err_ok = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertEqual(c_ok, 0, err_ok)
        self.assertEqual(self.run_cli("validate")[0], 0)

        # 4. Schema v4 requires after_review_count strictly (no timestamp fallback)
        data = self.load_state()
        data["tasks"]["T-01"]["verifications"] = [
            {
                "label": "no-counter",
                "cmd": "true",
                "exit_code": 0,
                "log_path": "logs/no_counter.log",
                "log_sha256": "abc123",
                "timestamp": "2026-01-01T00:05:00Z",
            }
        ]
        data["tasks"]["T-01"]["reviews"] = [
            {
                "reviewer": "crit-1",
                "result": "fail",
                "round": 1,
                "timestamp": "2026-01-01T00:01:00Z",
            },
            {
                "reviewer": "crit-1",
                "result": "pass",
                "round": 2,
                "timestamp": "2026-01-01T00:02:00Z",
            },
        ]
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        c_no_cnt, _, err_no_cnt = self.run_cli("validate")
        self.assertNotEqual(c_no_cnt, 0)
        self.assertIn("after failed review round 1", err_no_cnt)

    def test_run_verify_log_rotation_devnull_timeout_and_check_files(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Verify Features",
            "--owner-worker", "impl-1", "--files", "src/café notes.py",
        )

        # Negative timeout rejected
        c_neg, _, err_neg = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", f'"{sys.executable}" -B -c "print(1)"',
            "--timeout", "-1",
        )
        self.assertNotEqual(c_neg, 0)
        self.assertIn("non-negative", err_neg)

        # Non-overwriting -2.log / -3.log + stdin=DEVNULL non-hanging read
        stdin_cmd = f'"{sys.executable}" -B -c "import sys; print(repr(sys.stdin.read()))"'
        log_paths: list[str] = []
        for _ in range(3):
            c, out, err = self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", stdin_cmd, "--log-dir", str(self.log_dir),
                "--label", "dup",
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
        sleep_cmd = f'"{sys.executable}" -B -c "import time; print(\'start\', flush=True); time.sleep(5)"'
        t0 = time.monotonic()
        c_to, out_to, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", sleep_cmd, "--log-dir", str(self.log_dir),
            "--label", "slow", "--timeout", "0.25",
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
        subprocess.run(["git", "-C", str(repo_dir), "add", "README.md"], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(repo_dir), "commit", "-m", "init"], check=True, capture_output=True
        )

        # Place schedule.json and logs inside the git repo to test self-pollution exclusion
        in_repo_state = repo_dir / "schedule.json"
        in_repo_logs = repo_dir / "verify_logs"
        self.state_file = in_repo_state
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Unicode file",
            "--owner-worker", "impl-1", "--files", "src/café notes.py",
        )

        # Modify only the owned file with non-ASCII + space name
        (repo_dir / "src").mkdir()
        (repo_dir / "src" / "café notes.py").write_text("x = 1\n", encoding="utf-8")
        ok_cmd = f'"{sys.executable}" -B -c "print(\'verify-ok\')"'
        c_ok, out_ok, err_ok = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", ok_cmd, "--log-dir", str(in_repo_logs),
            "--repo-dir", str(repo_dir), "--check-files", "--label", "wt-ok",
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
            "run-verify", "--task", "T-01", "--cmd", ok_cmd, "--log-dir", str(in_repo_logs),
            "--repo-dir", str(repo_dir), "--check-files", "--label", "wt-bad",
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
            "run-verify", "--task", "T-01", "--cmd", ok_cmd, "--log-dir", str(in_repo_logs),
            "--repo-dir", str(repo_dir), "--check-files", "--patch", str(good_patch),
            "--label", "patch-ok",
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
            "run-verify", "--task", "T-01", "--cmd", ok_cmd, "--log-dir", str(in_repo_logs),
            "--repo-dir", str(repo_dir), "--check-files", "--patch", str(bad_patch),
            "--label", "patch-bad",
        )
        self.assertEqual(c_pb, 1)
        self.assertFalse(json.loads(out_pb)["file_check_passed"])

    def test_set_task_status_guards_reopen_inherit_warning_and_path_safety(self) -> None:
        self.init_default(depth=1, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        # Path safety rejections in add-task
        for bad_path in ("../escape.py", "/etc/passwd", "C:\\Windows\\win.ini", "."):
            c_bad, _, err_bad = self.run_cli(
                "add-task", "--id", "T-BAD", "--milestone", "M1", "--title", "Bad",
                "--owner-worker", "impl-1", "--files", bad_path,
            )
            self.assertNotEqual(c_bad, 0, f"Expected rejection for {bad_path}")
            self.assertIn("Unsafe file path", err_bad)

        # Register distinct active inherit workers for concurrent tasks
        for w in ("impl-1", "impl-2", "impl-3"):
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", w, "--parent", "coordinator", "--tier", "1",
                    "--role", "implementer", "--model", "model-a", "--workspace", "inherit",
                )[0],
                0,
            )

        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Base",
                "--owner-worker", "impl-1", "--files", r"src\sub\..\a.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Dependent",
                "--owner-worker", "impl-2", "--files", "src/b.py", "--deps", "T-01",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Overlap",
                "--owner-worker", "impl-3", "--files", "src/a.py",
            )[0],
            0,
        )

        # Path safety rejection in update-task
        c_ubad, _, err_ubad = self.run_cli("update-task", "--id", "T-02", "--files", "../../evil.py")
        self.assertNotEqual(c_ubad, 0)
        self.assertIn("Unsafe file path", err_ubad)

        # Unmet dep blocks in_progress
        c_dep, _, err_dep = self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")
        self.assertNotEqual(c_dep, 0)
        self.assertIn("T-01", err_dep)

        # Active file overlap blocks in_progress
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0],
            0,
        )
        c_ov, _, err_ov = self.run_cli("set-task-status", "--id", "T-03", "--status", "in_progress")
        self.assertNotEqual(c_ov, 0)
        self.assertIn("overlap", err_ov.lower())

        # Remove overlap on T-03 so concurrent workspace: inherit warning triggers with exit 0
        self.assertEqual(self.run_cli("update-task", "--id", "T-03", "--files", "src/c.py")[0], 0)
        c_warn, _, err_warn = self.run_cli("set-task-status", "--id", "T-03", "--status", "in_progress")
        self.assertEqual(c_warn, 0)
        self.assertIn("WARNING:", err_warn)
        self.assertIn("workspace: inherit", err_warn)
        # Validate still passes (non-blocking warning only)
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Complete T-01, test done regression guard and --reopen
        self.complete_task("T-01")
        self.assertEqual(self.load_state()["tasks"]["T-01"]["completed_model"], "model-a")

        # Unmarked regression blocked
        c_reg, _, err_reg = self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")
        self.assertNotEqual(c_reg, 0)
        self.assertIn("--reopen", err_reg)

        # Start downstream T-02 -> reopen of T-01 must now be blocked
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")[0],
            0,
        )
        c_reopen_blk, _, err_reopen_blk = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "todo", "--reopen", "--reason", "needs fix",
        )
        self.assertNotEqual(c_reopen_blk, 0)
        self.assertIn("T-02", err_reopen_blk)

        # Move T-02 back to todo -> reopen of T-01 succeeds
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-02", "--status", "todo")[0], 0)
        c_reopen_ok, _, err_reopen_ok = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "todo", "--reopen",
            "--reason", "found regression",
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

    def test_complete_task_atomic_happy_path_skip_reason_and_rollback(self) -> None:
        self.init_default(depth=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        for wname, role, model in (
            ("impl-solo", "implementer", "model-code"),
            ("impl-busy", "implementer", "model-code"),
            ("crit-1", "verifier", "model-review"),
            ("crit-2", "verifier", "model-review"),
            ("crit-3", "verifier", "model-review"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                    "--role", role, "--model", model, "--workspace", "share",
                )[0],
                0,
            )

        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Task T-01",
            "--owner-worker", "impl-solo", "--files", "src/solo.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Task T-02",
            "--owner-worker", "impl-busy", "--files", "src/busy1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Task T-03",
            "--owner-worker", "impl-busy", "--files", "src/busy2.py", "--deps", "T-02",
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'

        # 1. Rollback on verification freshness failure (no passing verify yet)
        before_raw = self.state_file.read_text(encoding="utf-8")
        c_fail_v, _, err_fail_v = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "crit-1", "--kill-worker", "--seq", "10",
            "--render-out", str(self.progress_file),
        )
        self.assertNotEqual(c_fail_v, 0)
        self.assertIn("verification", err_fail_v.lower())
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), before_raw)
        self.assertFalse(self.progress_file.exists())

        # Run passing verify on T-01, then test rollback on self-review
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "unit",
            )[0],
            0,
        )
        before_self = self.state_file.read_text(encoding="utf-8")
        c_self, _, err_self = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "impl-solo", "--kill-worker",
        )
        self.assertNotEqual(c_self, 0)
        self.assertIn("Self-review rejected", err_self)
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), before_self)

        # 2. Happy path: --commit, --kill-worker, --seq, --render-out
        c_ok, out_ok, err_ok = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "crit-1",
            "--review-file", "reviews/T-01-r1.md", "--commit", "deadbeef", "--kill-worker",
            "--seq", "15", "--render-out", str(self.progress_file),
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
        self.assertEqual(state["tasks"]["T-01"]["reviews"][-1]["reviewer_model"], "model-review")
        self.assertEqual(state["workers"]["impl-solo"]["status"], "killed")
        self.assertEqual(state["last_milestone_seq"], 15)

        # 3. Worker still owns another active task -> worker_killed=False with clear reason
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "unit",
            )[0],
            0,
        )
        c_busy, out_busy, err_busy = self.run_cli(
            "complete-task", "--id", "T-02", "--reviewer", "crit-2", "--kill-worker",
        )
        self.assertEqual(c_busy, 0, err_busy)
        res_busy = json.loads(out_busy)
        self.assertFalse(res_busy["worker_killed"])
        self.assertIn("T-03", res_busy["worker_kill_skipped_reason"])
        self.assertEqual(self.load_state()["workers"]["impl-busy"]["status"], "active")

        # 4. Rollback when latest verification failed
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-03", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "u1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-03", "--cmd", fail_cmd, "--log-dir", str(self.log_dir),
                "--label", "u2",
            )[0],
            1,
        )
        before_fresh = self.state_file.read_text(encoding="utf-8")
        c_fresh, _, err_fresh = self.run_cli("complete-task", "--id", "T-03", "--reviewer", "crit-3")
        self.assertNotEqual(c_fresh, 0)
        self.assertIn("latest verification run did not pass", err_fresh)
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), before_fresh)

    def test_reopen_cascade_and_post_reopen_freshness(self) -> None:
        self.init_default(depth=1, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
        )
        for tid, dep in (("T-01", ""), ("T-02", "T-01"), ("T-03", "T-02")):
            args = [
                "add-task", "--id", tid, "--milestone", "M1", "--title", f"Task {tid}",
                "--owner-worker", "impl-1", "--files", f"src/{tid.lower()}.py",
            ]
            if dep:
                args.extend(["--deps", dep])
            self.assertEqual(self.run_cli(*args)[0], 0)
            self.complete_task(tid)

        # Reopening T-01 without --cascade fails and suggests --cascade
        c_no_cas, _, e_no_cas = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "todo", "--reopen", "--reason", "bug found",
        )
        self.assertNotEqual(c_no_cas, 0)
        self.assertIn("--cascade", e_no_cas)
        self.assertIn("T-02", e_no_cas)
        self.assertIn("T-03", e_no_cas)

        # Reopening T-01 with --cascade resets T-02 and T-03 to todo and sets freshness counts
        c_cas, _, e_cas = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "in_progress", "--reopen", "--cascade",
            "--reason", "contract fix",
        )
        self.assertEqual(c_cas, 0, e_cas)
        state = self.load_state()
        self.assertEqual(state["tasks"]["T-01"]["status"], "in_progress")
        self.assertEqual(state["tasks"]["T-02"]["status"], "todo")
        self.assertEqual(state["tasks"]["T-03"]["status"], "todo")
        for tid in ("T-01", "T-02", "T-03"):
            self.assertNotIn("completed_model", state["tasks"][tid])
            self.assertEqual(state["tasks"][tid]["reopened_at_verify_count"], 1)
            self.assertEqual(state["tasks"][tid]["reopened_at_review_count"], 1)
            self.assertTrue(state["tasks"][tid]["reopened_at"])
        self.assertEqual(state["replan_log"][-1]["action"], "reopen-cascade")

        # Cannot mark T-01 done without both fresh verification and fresh review
        c_stale, _, e_stale = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertNotEqual(c_stale, 0)
        self.assertIn("fresh passing verification run after reopen", e_stale)
        self.assertIn("fresh passing independent review after reopen", e_stale)

        # Add fresh verification only -> still blocked on fresh review
        pass_cmd = f'"{sys.executable}" -B -c "print(\'fresh-ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "fresh",
            )[0],
            0,
        )
        c_nosign, _, e_nosign = self.run_cli("set-task-status", "--id", "T-01", "--status", "done")
        self.assertNotEqual(c_nosign, 0)
        self.assertIn("fresh passing independent review after reopen", e_nosign)

        # Add fresh independent review -> T-01 completes cleanly
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-fresh", "--result", "pass",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0)

        # Transitive active downstream task blocks reopen even with --cascade
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")[0], 0
        )
        c_blk, _, e_blk = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "todo", "--reopen", "--cascade",
            "--reason", "blocked by active child",
        )
        self.assertNotEqual(c_blk, 0)
        self.assertIn("T-02", e_blk)

    def test_verify_log_standalone_check_files_and_complete_task_verify_log(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Verify", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Shader work",
            "--owner-worker", "impl-1", "--files", "shaders/*.frag",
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
        c_emp, _, e_emp = self.run_cli("run-verify", "--task", "T-01", "--verify-log", str(empty_log))
        self.assertNotEqual(c_emp, 0)
        self.assertIn("empty", e_emp.lower())

        # Record a failed review, then verify stale --verify-log is rejected
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-1", "--result", "fail",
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
            "run-verify", "--task", "T-01", "--verify-log", str(fresh_log), "--cmd", "pytest tests/gpu",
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
                "run-verify", "--task", "T-01", "--check-files", "--repo-dir", str(repo),
                "--log-dir", str(self.log_dir), "--label", "scope",
            )
            self.assertEqual(c_cf, 0, e_cf)
            cf_rec = json.loads(out_cf)
            self.assertEqual(cf_rec["cmd"], "[pm_track --check-files]")
            self.assertTrue(cf_rec["file_check_passed"])

            # Add unauthorized file and verify complete-task --verify-log --check-files rolls back
            (repo / "shaders" / "bad.vert").write_text("oops\n", encoding="utf-8")
            state_before = self.state_file.read_text(encoding="utf-8")
            c_fail_comp, _, e_fail_comp = self.run_cli(
                "complete-task", "--id", "T-01", "--reviewer", "crit-1", "--verify-log", str(fresh_log),
                "--verify-cmd", "ssh gpu pytest", "--check-files", "--repo-dir", str(repo),
            )
            self.assertNotEqual(c_fail_comp, 0)
            self.assertIn("bad.vert", e_fail_comp)
            self.assertEqual(self.state_file.read_text(encoding="utf-8"), state_before)

            # Remove unauthorized file -> complete-task --verify-log --check-files succeeds atomically
            (repo / "shaders" / "bad.vert").unlink()
            c_good_comp, out_good_comp, e_good_comp = self.run_cli(
                "complete-task", "--id", "T-01", "--reviewer", "crit-1", "--verify-log", str(fresh_log),
                "--verify-cmd", "ssh gpu pytest", "--check-files", "--repo-dir", str(repo),
            )
            self.assertEqual(c_good_comp, 0, e_good_comp)
            self.assertEqual(json.loads(out_good_comp)["status"], "done")
            self.assertEqual(self.run_cli("validate")[0], 0)

    def test_metric_baselines_and_bugfix_repro_checks(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Perf and Fixes", "--active")
        self.assertEqual(
            self.run_cli("set-metric", "--name", "fps", "--min", "60", "--unit", "fps")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-metric", "--name", "mem_mb", "--max", "512", "--unit", "MB")[0],
            0,
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Fix crash",
            "--owner-worker", "impl-1", "--files", "src/crash.py", "--kind", "bugfix",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Fix typo bug",
            "--owner-worker", "impl-2", "--files", "src/typo.py", "--kind", "bugfix",
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -B -c "import sys; print(\'repro fail\'); sys.exit(1)"'

        # Metric regression forces exit 1 even when shell command exits 0
        rc_reg, out_reg, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--metrics", "fps=55,mem_mb=400",
        )
        self.assertEqual(rc_reg, 1)
        reg_rec = json.loads(out_reg)
        self.assertFalse(reg_rec["metric_check_passed"])
        log_text = Path(reg_rec["log_path"]).read_text(encoding="utf-8")
        self.assertIn("[pm_track --metrics] FAILED", log_text)

        # Bugfix T-01 without --repro-fail cannot be completed even after passing verification
        rc_ok, out_ok, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--metrics", '{"fps": 62.5, "mem_mb": 480}',
        )
        self.assertEqual(rc_ok, 0)
        self.assertTrue(json.loads(out_ok)["metric_check_passed"])
        rc_blk, _, err_blk = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertNotEqual(rc_blk, 0)
        self.assertIn("--repro-fail", err_blk)

        # Record failing reproduction run, then passing adversarial run -> completion succeeds
        rc_rep, out_rep, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", fail_cmd,
            "--log-dir", str(self.log_dir), "--repro-fail",
        )
        self.assertEqual(rc_rep, 1)
        self.assertTrue(json.loads(out_rep)["repro_fail"])
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--metrics", "fps=65,mem_mb=450",
                "--adversarial", "--probe-kind", "boundary",
            )[0],
            0,
        )
        # complete-task --metrics rejects regression
        self.assertNotEqual(
            self.run_cli(
                "complete-task", "--id", "T-01", "--reviewer", "ver-1", "--metrics", "fps=50"
            )[0],
            0,
        )
        rc_done, _, err_done = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "ver-1", "--metrics", "fps=65"
        )
        self.assertEqual(rc_done, 0, err_done)

        # T-02 uses --repro-checked together with adversarial proof and a distinct verifier
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--adversarial", "--probe-kind", "boundary",
            )[0],
            0,
        )
        rc_t2, _, err_t2 = self.run_cli(
            "complete-task", "--id", "T-02", "--reviewer", "ver-2", "--repro-checked"
        )
        self.assertEqual(rc_t2, 0, err_t2)

        # Clear metric removes it from schedule.json
        self.assertEqual(self.run_cli("set-metric", "--name", "mem_mb", "--clear")[0], 0)
        self.assertNotIn("mem_mb", self.load_state()["metrics"])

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
        rc_no_adv, _, err_no_adv = self.run_cli("complete-task", "--id", "T-BENCH", "--reviewer", "ver-bench")
        self.assertEqual(rc_no_adv, 1)
        self.assertIn("adversarial", err_no_adv)

        # complete-task --probe-log rejects vacuous log and accepts valid log atomically
        vac_log = self.root / "vacuous_probe.log"
        vac_log.write_text("collected 0 items\n0 passed in 0.01s\n", encoding="utf-8")
        rc_pl_bad, _, err_pl_bad = self.run_cli(
            "complete-task", "--id", "T-BENCH", "--reviewer", "ver-bench",
            "--probe-log", str(vac_log), "--probe-kind", "stress",
        )
        self.assertEqual(rc_pl_bad, 1)
        self.assertIn("zero executed cases", err_pl_bad)

        good_probe_log = self.root / "good_probe.log"
        good_probe_log.write_text("Ran 12 stress cases\n12 passed\n", encoding="utf-8")
        rc_pl_ok, _, err_pl_ok = self.run_cli(
            "complete-task", "--id", "T-BENCH", "--reviewer", "ver-bench",
            "--probe-log", str(good_probe_log), "--probe-kind", "stress",
        )
        self.assertEqual(rc_pl_ok, 0, err_pl_ok)
        self.assertEqual(self.load_state()["tasks"]["T-BENCH"]["status"], "done")

        # Stale adversarial run before a failed review does not satisfy completion after review fail
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-ADV", "--reviewer", "ver-adv", "--result", "fail")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-ADV", "--cmd", good_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        rc_stale_adv, _, err_stale_adv = self.run_cli("complete-task", "--id", "T-ADV", "--reviewer", "ver-adv")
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
            self.run_cli("complete-task", "--id", "T-ADV", "--reviewer", "ver-adv")[0], 0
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
                sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"), "-f", str(plan_sched),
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
                    "schema_version": 4,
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

        for vname in ("w-ver", "w-ver-2"):
            rc_ver, _, err_ver = self.run_cli(
                "add-worker", "--name", vname, "--parent", "coordinator", "--tier", "1",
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
            "complete-task", "--id", "T-F2", "--reviewer", "w-ver-2",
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

    def test_multilens_reviews_distinct_reviewers_and_post_fail_invalidation(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "MultiLens", "--active")
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-ML", "--milestone", "M1", "--title", "Thermal solver plots",
                "--owner-worker", "impl-1", "--files", "src/thermal.py",
                "--review-lenses", "code,physics,visual",
            )[0],
            0,
        )
        self.assertEqual(
            self.load_state()["tasks"]["T-ML"]["review_lenses"],
            ["code", "physics", "visual"],
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'Ran 5 tests\\nOK\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-ML", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
            )[0],
            0,
        )

        # Single reviewer cannot cover two different lenses on the same task
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-ML", "--reviewer", "rev-code",
                "--result", "pass", "--lens", "code",
            )[0],
            0,
        )
        rc_dup_lens, _, err_dup_lens = self.run_cli(
            "record-review", "--task", "T-ML", "--reviewer", "rev-code",
            "--result", "pass", "--lens", "physics",
        )
        self.assertEqual(rc_dup_lens, 1)
        self.assertIn("distinct reviewer per lens", err_dup_lens)

        # complete-task with only code (or code+physics) fails until all 3 lenses pass
        rc_miss1, _, err_miss1 = self.run_cli(
            "complete-task", "--id", "T-ML", "--reviewer", "rev-code", "--lens", "code",
        )
        self.assertEqual(rc_miss1, 1)
        self.assertIn("physics", err_miss1)
        self.assertIn("visual", err_miss1)

        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-ML", "--reviewer", "rev-phys",
                "--result", "pass", "--lens", "physics",
            )[0],
            0,
        )

        # A failing review on visual invalidates earlier code and physics lens passes
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-ML", "--reviewer", "rev-vis",
                "--result", "fail", "--lens", "visual",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-ML", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
            )[0],
            0,
        )
        rc_inval, _, err_inval = self.run_cli(
            "complete-task", "--id", "T-ML", "--reviewer", "rev-vis", "--lens", "visual",
        )
        self.assertEqual(rc_inval, 1)
        self.assertIn("code", err_inval)
        self.assertIn("physics", err_inval)

        # Re-approve code and physics after the fail, then complete-task on visual succeeds
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-ML", "--reviewer", "rev-code",
                "--result", "pass", "--lens", "code",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-ML", "--reviewer", "rev-phys",
                "--result", "pass", "--lens", "physics",
            )[0],
            0,
        )
        rc_ok, out_ok, err_ok = self.run_cli(
            "complete-task", "--id", "T-ML", "--reviewer", "rev-vis", "--lens", "visual",
        )
        self.assertEqual(rc_ok, 0, err_ok)
        self.assertEqual(json.loads(out_ok)["lens"], "visual")
        self.assertEqual(self.load_state()["tasks"]["T-ML"]["status"], "done")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_range_metrics_required_metrics_and_benchmark_completion_check(self) -> None:
        self.init_default(depth=1, integrity_mode="benchmark")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Bench", "--active")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Conserve flux")
        self.run_cli("lock-request", "--goal", "Verify flux conservation range.")

        # Reject invalid metric bound combinations and obsolete flags
        self.assertEqual(
            self.run_cli("set-metric", "--name", "bad", "--min", "2.0", "--max", "1.0")[0],
            1,
        )
        self.assertEqual(
            self.run_cli("set-metric", "--name", "bad")[0],
            1,
        )
        for bad_args in (
            ("set-metric", "--name", "bad", "--op", "min", "--target", "0.5"),
            ("set-metric", "--name", "bad", "--min-target", "0.5"),
            ("set-metric", "--name", "bad", "--max-target", "1.5"),
        ):
            self.assertNotEqual(self.run_cli(*bad_args)[0], 0)

        # Register canonical range metric q_min in [0.99, 1.01]
        rc_sm, _, err_sm = self.run_cli(
            "set-metric", "--name", "q_min", "--min", "0.99", "--max", "1.01",
        )
        self.assertEqual(rc_sm, 0, err_sm)
        q_metric = self.load_state()["metrics"]["q_min"]
        self.assertEqual(set(q_metric.keys()), {"name", "min", "max", "unit", "updated_at"})
        self.assertAlmostEqual(q_metric["min"], 0.99)
        self.assertAlmostEqual(q_metric["max"], 1.01)
        self.assertEqual(q_metric["unit"], "")

        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Flux check",
                "--owner-worker", "impl-1", "--files", "src/flux.py",
                "--reqs", "REQ-1", "--required-metrics", "q_min",
            )[0],
            0,
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'Ran 2 tests\\nOK\')"'

        # Unmeasured required metric blocks task completion
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        rc_unm, _, err_unm = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_unm, 1)
        self.assertIn("q_min", err_unm)

        # Out-of-range measurements fail run-verify and block completion
        for bad_val in ("0.98", "1.02"):
            rc_oob, out_oob, _ = self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--metrics", f"q_min={bad_val}",
            )
            self.assertEqual(rc_oob, 1)
            self.assertFalse(json.loads(out_oob)["metric_check_passed"])

        # Inside [0.99, 1.01] passes run-verify and allows task completion
        rc_in, out_in, err_in = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--metrics", "q_min=1.0",
        )
        self.assertEqual(rc_in, 0, err_in)
        self.assertTrue(json.loads(out_in)["metric_check_passed"])
        rc_ct, _, err_ct = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_ct, 0, err_ct)

        # Benchmark mode validate --check-completion fails on unmeasured registered baseline
        self.assertEqual(
            self.run_cli("set-metric", "--name", "l2_err", "--max", "0.001")[0], 0
        )
        rc_cc_fail, _, err_cc_fail = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_cc_fail, 1)
        self.assertIn("l2_err", err_cc_fail)
        self.assertIn("benchmark mode", err_cc_fail)

        # Measuring l2_err within bound clears validate --check-completion
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--metrics", "q_min=1.0,l2_err=0.0005",
            )[0],
            0,
        )
        rc_cc_ok, _, err_cc_ok = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_cc_ok, 0, err_cc_ok)

    def test_all_run_vacuous_and_all_skipped_detection_across_runners(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Vacuous", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Runner check",
            "--owner-worker", "impl-1", "--files", "src/runner.py",
        )

        # Standard (non-adversarial) run-verify rejects vacuous and all-skipped summaries across runners
        vacuous_outputs = (
            "No tests were found",
            "running 0 tests",
            "?   github.com/org/pkg [no test files]",
            "Tests: 0 total",
            "4 skipped in 0.03s",
        )
        for idx, sample_out in enumerate(vacuous_outputs):
            cmd = f'"{sys.executable}" -B -c "print({sample_out!r})"'
            rc, out, err = self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", cmd,
                "--log-dir", str(self.log_dir), "--label", f"vac-{idx}",
            )
            self.assertEqual(rc, 1, f"Expected vacuous rejection for: {sample_out}")
            rec = json.loads(out)
            self.assertTrue(rec.get("vacuous_probe_rejected"), f"Missing flag for: {sample_out}")
            self.assertIn("zero executed cases", err)

        # Standard run-verify accepts non-runner print('ok') and real passing summaries
        passing_outputs = (
            "ok",
            "Ran 3 tests in 0.01s\nOK",
            "2 passed, 1 skipped in 0.04s",
            "test result: ok. 5 passed; 0 failed",
            "100% tests passed, 0 tests failed out of 4",
        )
        for idx, sample_out in enumerate(passing_outputs):
            cmd = f'"{sys.executable}" -B -c "print({sample_out!r})"'
            rc, out, err = self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", cmd,
                "--log-dir", str(self.log_dir), "--label", f"pass-{idx}",
            )
            self.assertEqual(rc, 0, f"Unexpected failure for {sample_out!r}: {err}")
            rec = json.loads(out)
            self.assertFalse(rec.get("vacuous_probe_rejected", False))

    def test_canonical_metrics_min_max_schema_and_apply_plan_validation(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Metrics", "--active")

        # Valid canonical one-sided and two-sided metrics pass check-schema
        self.assertEqual(
            self.run_cli("set-metric", "--name", "min_only", "--min", "10", "--unit", "ops/s")[0], 0
        )
        self.assertEqual(
            self.run_cli("set-metric", "--name", "max_only", "--max", "250", "--unit", "ms")[0], 0
        )
        self.assertEqual(
            self.run_cli("set-metric", "--name", "band", "--min", "0.5", "--max", "0.5", "--unit", "ratio")[0], 0
        )
        metrics_map = self.load_state()["metrics"]
        self.assertEqual(
            set(metrics_map["min_only"].keys()), {"name", "min", "max", "unit", "updated_at"}
        )
        self.assertEqual(metrics_map["min_only"]["min"], 10.0)
        self.assertIsNone(metrics_map["min_only"]["max"])
        self.assertIsNone(metrics_map["max_only"]["min"])
        self.assertEqual(metrics_map["max_only"]["max"], 250.0)
        self.assertEqual(metrics_map["band"]["min"], 0.5)
        self.assertEqual(metrics_map["band"]["max"], 0.5)
        self.assertEqual(self.run_cli("check-schema")[0], 0)

        # check-schema rejects obsolete op/target/min_target/max_target, empty bounds, and min > max
        good_raw = self.state_file.read_text(encoding="utf-8")
        bad_sched = json.loads(good_raw)
        bad_sched["metrics"]["legacy_op"] = {
            "name": "legacy_op",
            "op": "min",
            "target": 60,
            "min": 60,
            "max": None,
            "unit": "fps",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        bad_sched["metrics"]["legacy_range"] = {
            "name": "legacy_range",
            "min_target": 1.0,
            "max_target": 2.0,
            "min": 1.0,
            "max": 2.0,
            "unit": "",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        bad_sched["metrics"]["unbound"] = {
            "name": "unbound",
            "min": None,
            "max": None,
            "unit": "",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        bad_sched["metrics"]["inverted"] = {
            "name": "inverted",
            "min": 5.0,
            "max": 2.0,
            "unit": "",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        self.state_file.write_text(json.dumps(bad_sched, indent=2), encoding="utf-8")
        rc_sch, _, err_sch = self.run_cli("check-schema")
        self.assertEqual(rc_sch, 1)
        for tok in (
            "metrics.legacy_op.op: obsolete key",
            "metrics.legacy_op.target: obsolete key",
            "metrics.legacy_range.min_target: obsolete key",
            "metrics.legacy_range.max_target: obsolete key",
            "metrics.unbound must specify at least one non-null 'min' or 'max' bound",
            "metrics.inverted.min (5.0) must be <= max (2.0)",
        ):
            self.assertIn(tok, err_sch)
        self.state_file.write_text(good_raw, encoding="utf-8")

        # apply-plan rejects obsolete keys, missing bounds, and min > max; accepts canonical bounds
        for bad_metric, expected_tok in (
            ({"name": "m1", "op": "min", "target": 10}, "obsolete key(s): op, target"),
            ({"name": "m2", "min_target": 1, "max_target": 2}, "obsolete key(s): min_target, max_target"),
            ({"name": "m3", "unit": "ms"}, "at least one of 'min' or 'max'"),
            ({"name": "m4", "min": 10, "max": 5}, "'min' cannot exceed 'max'"),
        ):
            rc_bp, _, err_bp = self.run_cli(
                "apply-plan", "--plan-json", json.dumps({"metrics": [bad_metric]})
            )
            self.assertEqual(rc_bp, 1)
            self.assertIn(expected_tok, err_bp)

        rc_ap, _, err_ap = self.run_cli(
            "apply-plan",
            "--plan-json",
            json.dumps({"metrics": [{"name": "throughput", "min": 100, "max": 500, "unit": "ops/s"}]}),
        )
        self.assertEqual(rc_ap, 0, err_ap)
        tp = self.load_state()["metrics"]["throughput"]
        self.assertEqual(set(tp.keys()), {"name", "min", "max", "unit", "updated_at"})
        self.assertEqual(tp["min"], 100.0)
        self.assertEqual(tp["max"], 500.0)
        self.assertEqual(self.run_cli("check-schema")[0], 0)

    def test_require_cold_review_lifecycle_and_post_gc_persistence(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Paper Delivery", "--active")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Publish cold-reviewed guide")
        self.run_cli("lock-request", "--goal", "Deliver cold-reviewed standalone document.")

        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "ver-plain", "--parent", "coordinator", "--tier", "1",
                "--role", "verifier", "--model", "model-b", "--workspace", "inherit", "--milestone", "M1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Standalone technical report",
                "--owner-worker", "impl-1", "--files", "docs/report.md", "--reqs", "REQ-1",
                "--require-cold-review",
            )[0],
            0,
        )
        self.assertTrue(self.load_state()["tasks"]["T-01"]["require_cold_review"])

        # Passing verification alone + plain non-isolated verifier PASS review is rejected
        pass_cmd = f'"{sys.executable}" -B -c "print(\'Ran 2 tests\\nOK\')"'
        art_dir = self.root / "cold_art"
        (art_dir / "logs").mkdir(parents=True)
        (art_dir / "reviews").mkdir(parents=True)
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(art_dir / "logs"), "--label", "doccheck",
            )[0],
            0,
        )
        rc_ct_plain, _, err_ct_plain = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "ver-plain"
        )
        self.assertEqual(rc_ct_plain, 1)
        self.assertIn("prepare-isolated-review", err_ct_plain)
        self.assertIn("reviewer_isolated", err_ct_plain)

        # Even if a plain verifier PASS review is recorded directly, done is still rejected
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "ver-plain", "--result", "pass",
                "--review-file", "reviews/T-01-plain.md",
            )[0],
            0,
        )
        (art_dir / "reviews" / "T-01-plain.md").write_text("Plain review.\n", encoding="utf-8")
        self.assertNotIn("reviewer_isolated", self.load_state()["tasks"]["T-01"]["reviews"][-1])
        rc_done_plain, _, err_done_plain = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "done"
        )
        self.assertEqual(rc_done_plain, 1)
        self.assertIn("reviewer_isolated", err_done_plain)

        # Stage isolated deliverables and register isolated-reviewer worker
        deliverable = self.root / "report.md"
        deliverable.write_text("# Standalone Report\nSelf-contained content.\n", encoding="utf-8")
        rc_prep, _, err_prep = self.run_cli(
            "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art_dir),
            "--sources", str(deliverable), "--worker", "iso-rev",
        )
        self.assertEqual(rc_prep, 0, err_prep)
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "iso-rev", "--parent", "coordinator", "--tier", "1",
                "--role", "isolated-reviewer", "--model", "model-c", "--workspace", "inherit",
                "--milestone", "M1", "--isolated-review",
            )[0],
            0,
        )

        # Complete task with isolated-reviewer PASS -> records reviewer_isolated=True and succeeds
        (art_dir / "reviews" / "T-01-cold.md").write_text("Cold review PASS.\n", encoding="utf-8")
        rc_ct_iso, out_ct_iso, err_ct_iso = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "iso-rev",
            "--review-file", "reviews/T-01-cold.md", "--seq", "10",
        )
        self.assertEqual(rc_ct_iso, 0, err_ct_iso)
        self.assertEqual(json.loads(out_ct_iso)["status"], "done")
        t1_reviews = self.load_state()["tasks"]["T-01"]["reviews"]
        self.assertTrue(t1_reviews[-1].get("reviewer_isolated") is True)

        # Close milestone and run gc --archive-closed-milestones; validate --check-completion stays valid
        for wn in ("impl-1", "ver-plain", "iso-rev"):
            self.assertEqual(self.run_cli("kill-worker", "--name", wn)[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "12")[0], 0)
        rc_gc, out_gc, err_gc = self.run_cli(
            "gc", "--artifact-dir", str(art_dir), "--archive-closed-milestones", "--seq", "14"
        )
        self.assertEqual(rc_gc, 0, err_gc)
        self.assertTrue(json.loads(out_gc)["state_compacted"])
        post_gc_reviews = self.load_state()["tasks"]["T-01"]["reviews"]
        self.assertTrue(any(r.get("reviewer_isolated") is True for r in post_gc_reviews))
        rc_cc, _, err_cc = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_cc, 0, err_cc)

    def test_v110_resource_lock_mutual_exclusion_timeout_inheritance_and_validation(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Compute", "--active")

        # Invalid lock names rejected across add-task, update-task, run-verify, and helpers
        for bad_lock in ("bad lock", "-leading", "_under", "bad/slash", "bad!char", "a" * 33):
            self.assertFalse(pm_track.is_valid_resource_lock_name(bad_lock))
            with self.assertRaises(ValueError):
                pm_track.get_resource_lock_path(bad_lock)
            rc_at, _, err_at = self.run_cli(
                "add-task", "--id", "T-BAD", "--milestone", "M1", "--title", "Bad lock",
                "--owner-worker", "impl-bad", "--files", "src/bad.py", f"--resource-lock={bad_lock}",
            )
            self.assertEqual(rc_at, 1)
            self.assertIn("--resource-lock", err_at)

        with self.assertRaises(ValueError):
            with pm_track.file_lock(self.root / "neg.lock", timeout_sec=-0.1):
                pass

        # Create tasks: T-01 with default resource_lock=compute, T-02 without, T-03 for update/clear
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Sim A",
                "--owner-worker", "impl-1", "--files", "src/a.py", "--resource-lock", "compute",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Sim B",
                "--owner-worker", "impl-2", "--files", "src/b.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Sim C",
                "--owner-worker", "impl-3", "--files", "src/c.py",
            )[0],
            0,
        )
        self.assertEqual(self.load_state()["tasks"]["T-01"]["resource_lock"], "compute")
        self.assertIsNone(self.load_state()["tasks"]["T-02"]["resource_lock"])

        # update-task sets and clears resource_lock, rejecting invalid names
        self.assertEqual(
            self.run_cli("update-task", "--id", "T-03", "--resource-lock", "gpu_0-node")[0], 0
        )
        self.assertEqual(self.load_state()["tasks"]["T-03"]["resource_lock"], "gpu_0-node")
        self.assertEqual(
            self.run_cli("update-task", "--id", "T-03", "--resource-lock", "bad name")[0], 1
        )
        self.assertEqual(
            self.run_cli("update-task", "--id", "T-03", "--resource-lock", "")[0], 0
        )
        self.assertIsNone(self.load_state()["tasks"]["T-03"]["resource_lock"])

        # Negative --lock-timeout and invalid CLI --resource-lock rejected on run-verify
        fast_cmd = f'"{sys.executable}" -B -c "print(\'Ran 1 test\\nOK\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", fast_cmd,
                "--log-dir", str(self.log_dir), "--lock-timeout", "-1",
            )[0],
            1,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", fast_cmd,
                "--log-dir", str(self.log_dir), "--resource-lock", "bad lock!",
            )[0],
            1,
        )

        # Task-level default resource_lock inheritance on T-01 (no CLI --resource-lock)
        rc_inh, out_inh, err_inh = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", fast_cmd,
            "--log-dir", str(self.log_dir), "--label", "inherit",
        )
        self.assertEqual(rc_inh, 0, err_inh)
        inh_rec = json.loads(out_inh)
        self.assertEqual(inh_rec["resource_lock"], "compute")
        self.assertGreaterEqual(inh_rec["lock_wait_sec"], 0.0)

        # Concurrent mutual exclusion via two worker threads invoking run-verify --resource-lock compute
        timeline_file = self.root / "lock_timeline.txt"
        t1_started_marker = self.root / "t1_started.flag"
        cmd_t1 = (
            f'"{sys.executable}" -B -c '
            f'"import pathlib, time; '
            f'pathlib.Path({str(timeline_file)!r}).open(\'a\', encoding=\'utf-8\').write(\'T1-start\\n\'); '
            f'pathlib.Path({str(t1_started_marker)!r}).write_text(\'1\', encoding=\'utf-8\'); '
            f'time.sleep(1.5); '
            f'pathlib.Path({str(timeline_file)!r}).open(\'a\', encoding=\'utf-8\').write(\'T1-end\\n\'); '
            f'print(\'Ran 1 test\\nOK\')"'
        )
        cmd_t2 = (
            f'"{sys.executable}" -B -c '
            f'"import pathlib; '
            f'pathlib.Path({str(timeline_file)!r}).open(\'a\', encoding=\'utf-8\').write(\'T2-start\\n\'); '
            f'pathlib.Path({str(timeline_file)!r}).open(\'a\', encoding=\'utf-8\').write(\'T2-end\\n\'); '
            f'print(\'Ran 1 test\\nOK\')"'
        )
        results: dict[str, subprocess.CompletedProcess[str]] = {}
        env = dict(os.environ)

        def run_worker(key: str, task_id: str, cmd_str: str, extra_args: list[str]) -> None:
            results[key] = subprocess.run(
                [
                    sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
                    "-f", str(self.state_file),
                    "run-verify", "--task", task_id, "--cmd", cmd_str,
                    "--log-dir", str(self.log_dir), "--label", key, *extra_args,
                ],
                capture_output=True, text=True, env=env, check=False,
            )

        th1 = threading.Thread(target=run_worker, args=("w1", "T-01", cmd_t1, ["--resource-lock", "compute"]))
        th2 = threading.Thread(target=run_worker, args=("w2", "T-02", cmd_t2, ["--resource-lock", "compute"]))
        th1.start()
        deadline = time.monotonic() + 5.0
        while not t1_started_marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(t1_started_marker.exists(), "Worker 1 did not start holding lock in time")
        th2.start()
        th1.join(timeout=15.0)
        th2.join(timeout=15.0)

        self.assertEqual(results["w1"].returncode, 0, results["w1"].stderr)
        self.assertEqual(results["w2"].returncode, 0, results["w2"].stderr)
        rec1 = json.loads(results["w1"].stdout)
        rec2 = json.loads(results["w2"].stdout)
        self.assertEqual(rec1["resource_lock"], "compute")
        self.assertEqual(rec2["resource_lock"], "compute")
        self.assertGreater(rec2["lock_wait_sec"], 0.0)
        events = [ln.strip() for ln in timeline_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertEqual(events, ["T1-start", "T1-end", "T2-start", "T2-end"])

        # Lock is cleanly released after both workers finish and immediately re-acquirable
        lock_path = pm_track.get_resource_lock_path("compute")
        with pm_track.file_lock(lock_path, timeout_sec=0.1):
            # While lock is held, --lock-timeout 0.2 fails cleanly with exit 1
            proc_to = subprocess.run(
                [
                    sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
                    "-f", str(self.state_file),
                    "run-verify", "--task", "T-02", "--cmd", fast_cmd,
                    "--log-dir", str(self.log_dir), "--label", "timeout-test",
                    "--resource-lock", "compute", "--lock-timeout", "0.2",
                ],
                capture_output=True, text=True, env=env, check=False,
            )
        self.assertEqual(proc_to.returncode, 1)
        self.assertIn("Timed out after 0.2s waiting for resource lock 'compute'", proc_to.stderr)

    def test_v110_strict_required_metrics_bounds_enforcement(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Metrics Strict", "--active")
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Measure latency",
                "--owner-worker", "impl-1", "--files", "src/perf.py",
                "--required-metrics", "latency_ms",
            )[0],
            0,
        )

        # Non-done task with unregistered required_metrics passes validate with a warning (not error)
        rc_val_w, _, err_val_w = self.run_cli("validate")
        self.assertEqual(rc_val_w, 0, err_val_w)
        self.assertIn("WARNING:", err_val_w)
        self.assertIn("latency_ms", err_val_w)

        # Passing run-verify with --metrics latency_ms=120 succeeds (no baseline),
        # but complete-task rejects because latency_ms has no registered set-metric bound
        pass_cmd = f'"{sys.executable}" -B -c "print(\'Ran 2 tests\\nOK\')"'
        rc_rv1, out_rv1, err_rv1 = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--metrics", "latency_ms=120",
        )
        self.assertEqual(rc_rv1, 0, err_rv1)
        self.assertTrue(json.loads(out_rv1)["metric_check_passed"])

        rc_ct_unb, _, err_ct_unb = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_ct_unb, 1)
        self.assertIn("lack registered min/max bounds", err_ct_unb)
        self.assertIn("latency_ms", err_ct_unb)

        # Register bound <= 150, then tighten to <= 100 after the earlier 120 measurement
        self.assertEqual(
            self.run_cli("set-metric", "--name", "latency_ms", "--max", "150", "--unit", "ms")[0], 0
        )
        rc_val_clean, _, err_val_clean = self.run_cli("validate")
        self.assertEqual(rc_val_clean, 0, err_val_clean)
        self.assertNotIn("latency_ms", err_val_clean)

        self.assertEqual(
            self.run_cli("set-metric", "--name", "latency_ms", "--max", "100", "--unit", "ms")[0], 0
        )
        rc_ct_tight, _, err_ct_tight = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_ct_tight, 1)
        self.assertIn("failed registered bounds", err_ct_tight)
        self.assertIn("latency_ms", err_ct_tight)

        # Fresh verification meeting tightened bound (85 <= 100) allows completion
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--metrics", "latency_ms=85",
            )[0],
            0,
        )
        rc_ct_ok, _, err_ct_ok = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_ct_ok, 0, err_ct_ok)
        self.assertEqual(self.run_cli("validate")[0], 0)


if __name__ == "__main__":
    unittest.main()
