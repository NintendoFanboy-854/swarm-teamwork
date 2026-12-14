#!/usr/bin/env python3
"""Verification, review, completion, Git checks, and locking tests for pm_track.py."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pm_track  # noqa: E402
from test_pm_track import PMTrackTestBase  # noqa: E402


class TestPMTrackVerify(PMTrackTestBase):
    """Tests for run-verify, record-review, complete-task, Git checks, reopen cascade, and locks."""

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
                "pm_track_lib.task_commands.file_lock",
                side_effect=TimeoutError("lock busy"),
            ):
                code, _, err = self.run_cli("add-milestone", "--id", "M1", "--title", "Blocked")
        self.assertEqual(code, 1)
        self.assertIn("lock busy", err)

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

        # 4. Schema v3 requires after_review_count strictly (no timestamp fallback)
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

        # Place schedule.json and logs INSIDE the git repo to test self-pollution exclusion
        in_repo_state = repo_dir / "schedule.json"
        in_repo_logs = repo_dir / "verify_logs"
        self.state_file = in_repo_state
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Unicode file",
            "--owner-worker", "impl-1", "--files", "src/café notes.py",
        )

        # Modify ONLY the owned file with non-ASCII + space name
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

        # Register two active inherit workers
        for w in ("impl-1", "impl-2"):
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
                "--owner-worker", "impl-2", "--files", "src/a.py",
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

        # Remove overlap on T-03 so concurrent workspace: inherit WARNING triggers with exit 0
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
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                    "--role", role, "--model", model, "--workspace", "share",
                )[0],
                0,
            )

        for tid, owner, fpath in (
            ("T-01", "impl-solo", "src/solo.py"),
            ("T-02", "impl-busy", "src/busy1.py"),
            ("T-03", "impl-busy", "src/busy2.py"),
        ):
            self.run_cli(
                "add-task", "--id", tid, "--milestone", "M1", "--title", f"Task {tid}",
                "--owner-worker", owner, "--files", fpath,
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
            "complete-task", "--id", "T-02", "--reviewer", "crit-1", "--kill-worker",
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
        c_fresh, _, err_fresh = self.run_cli("complete-task", "--id", "T-03", "--reviewer", "crit-1")
        self.assertNotEqual(c_fresh, 0)
        self.assertIn("latest verification run did not pass", err_fresh)
        self.assertEqual(self.state_file.read_text(encoding="utf-8"), before_fresh)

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
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Owns only new.txt",
            "--owner-worker", "impl-1", "--files", "new.txt",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Owns both old and new",
            "--owner-worker", "impl-2", "--files", "old.txt,new.txt",
        )

        ok_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'

        # 1. --base mode catches unauthorized rename source old.txt
        c_base, out_base, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", ok_cmd, "--log-dir", str(self.log_dir),
            "--repo-dir", str(repo_dir), "--check-files", "--base", base_sha, "--label", "base-rename",
        )
        self.assertEqual(c_base, 1)
        base_rec = json.loads(out_base)
        self.assertFalse(base_rec["file_check_passed"])
        self.assertIn(b"old.txt", Path(base_rec["log_path"]).read_bytes())

        # 2. --patch mode catches unauthorized rename source old.txt
        c_patch, out_patch, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", ok_cmd, "--log-dir", str(self.log_dir),
            "--repo-dir", str(repo_dir), "--check-files", "--patch", str(rename_patch),
            "--label", "patch-rename",
        )
        self.assertEqual(c_patch, 1)
        patch_rec = json.loads(out_patch)
        self.assertFalse(patch_rec["file_check_passed"])
        self.assertIn(b"old.txt", Path(patch_rec["log_path"]).read_bytes())

        # 3. Task owning both old.txt and new.txt passes in both --base and --patch modes
        c_base_ok, out_base_ok, err_base_ok = self.run_cli(
            "run-verify", "--task", "T-02", "--cmd", ok_cmd, "--log-dir", str(self.log_dir),
            "--repo-dir", str(repo_dir), "--check-files", "--base", base_sha,
            "--label", "base-rename-ok",
        )
        self.assertEqual(c_base_ok, 0, err_base_ok)
        self.assertTrue(json.loads(out_base_ok)["file_check_passed"])

        c_patch_ok, out_patch_ok, err_patch_ok = self.run_cli(
            "run-verify", "--task", "T-02", "--cmd", ok_cmd, "--log-dir", str(self.log_dir),
            "--repo-dir", str(repo_dir), "--check-files", "--patch", str(rename_patch),
            "--label", "patch-rename-ok",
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
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Owns only new unicode file",
            "--owner-worker", "impl-3", "--files", "new café.txt",
        )
        c_uni, out_uni, _ = self.run_cli(
            "run-verify", "--task", "T-03", "--cmd", ok_cmd, "--log-dir", str(self.log_dir),
            "--repo-dir", str(repo_dir), "--check-files", "--patch", str(uni_patch),
            "--label", "patch-unicode-rename",
        )
        self.assertEqual(c_uni, 1)
        uni_rec = json.loads(out_uni)
        self.assertFalse(uni_rec["file_check_passed"])
        self.assertIn("old café.txt".encode("utf-8"), Path(uni_rec["log_path"]).read_bytes())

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

        # Cannot mark T-01 done without BOTH fresh verification AND fresh review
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

    def test_remote_ssh_git_init_verify_and_gc(self) -> None:
        code, _, err = self.run_cli(
            "init", "--project", "RemoteProj", "--depth", "1",
            "--ssh-host", "gpu-node", "--repo-dir", "/srv/work/demo repo",
        )
        self.assertEqual(code, 0, err)
        state = self.load_state()
        self.assertEqual(state["ssh_host"], "gpu-node")
        self.assertEqual(state["repo_dir"], "/srv/work/demo repo")

        self.run_cli("add-milestone", "--id", "M1", "--title", "Remote", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Kernel",
            "--owner-worker", "impl-1", "--files", "kernels/*.cu",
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
                "run-verify", "--task", "T-01", "--check-files", "--base", "HEAD~1",
                "--log-dir", str(self.log_dir),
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


if __name__ == "__main__":
    unittest.main()
