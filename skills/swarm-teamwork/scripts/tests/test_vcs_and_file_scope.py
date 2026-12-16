#!/usr/bin/env python3
"""Unit tests for Git, snapshot, none VCS modes, merge-queue checks, and frozen file scopes."""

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

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pm_track  # noqa: E402
from tests.helpers import PMTrackTestBase, init_git_repo, run_git  # noqa: E402


class TestVcsAndFileScope(PMTrackTestBase):
    """Tests for Git/snapshot/none file-scope verification, frozen paths, SSH Git, and base checks."""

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
            _ = kwargs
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

    @unittest.skipIf(shutil.which("git") is None, "git executable required")
    def test_bound_repo_dir_auto_file_scope_check_and_skip_override(self) -> None:
        repo = self.root / "bound_repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
        (repo / "src" / "b.py").write_text("b = 1\n", encoding="utf-8")
        for gargs in (
            ["init"],
            ["config", "user.name", "Tester"],
            ["config", "user.email", "t@example.com"],
            ["add", "."],
            ["commit", "-m", "initial"],
        ):
            proc = subprocess.run(["git", "-C", str(repo), *gargs], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)

        self.assertEqual(
            self.run_cli("init", "--project", "BoundRepo", "--depth", "1", "--repo-dir", str(repo))[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Scope", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Edit a",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Edit b",
            "--owner-worker", "impl-2", "--files", "src/b.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Edit c",
            "--owner-worker", "impl-3", "--files", "src/c.py",
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )

        # Out-of-scope file modified via Python/shell -> automatic check in complete-task catches it
        (repo / "src" / "out_of_scope.py").write_text("bad = True\n", encoding="utf-8")
        rc_bad_wt, _, err_bad_wt = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_bad_wt, 1)
        self.assertIn("out_of_scope.py", err_bad_wt)

        # Even if committed, passing --commit checks git diff-tree and still catches out_of_scope.py
        subprocess.run(["git", "-C", str(repo), "add", "src/out_of_scope.py"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "bad scope"], check=True, capture_output=True)
        bad_sha = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        rc_bad_c, _, err_bad_c = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "ver-1", "--commit", bad_sha
        )
        self.assertEqual(rc_bad_c, 1)
        self.assertIn("out_of_scope.py", err_bad_c)

        # Reset back to clean commit and edit only allowed src/a.py -> complete-task auto-check passes
        subprocess.run(["git", "-C", str(repo), "reset", "--hard", "HEAD~1"], check=True, capture_output=True)
        (repo / "src" / "a.py").write_text("a = 2\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "src/a.py"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "good scope"], check=True, capture_output=True)
        good_sha = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        rc_ok, _, err_ok = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "ver-1", "--commit", good_sha
        )
        self.assertEqual(rc_ok, 0, err_ok)
        self.assertTrue(self.load_state()["tasks"]["T-01"]["verifications"][-1]["file_check_passed"])
        self.assertEqual(self.run_cli("validate")[0], 0)

        # set-task-status --status done on bound repo_dir requires file_check_passed or --skip-file-check --reason
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-2", "--result", "pass")[0],
            0,
        )
        rc_no_fc, _, err_no_fc = self.run_cli("set-task-status", "--id", "T-02", "--status", "done")
        self.assertEqual(rc_no_fc, 1)
        self.assertIn("file_check_passed", err_no_fc)
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-02", "--status", "done", "--skip-file-check")[0],
            1,
        )
        rc_skip_st, _, err_skip_st = self.run_cli(
            "set-task-status", "--id", "T-02", "--status", "done",
            "--skip-file-check", "--reason", "verified via external report",
        )
        self.assertEqual(rc_skip_st, 0, err_skip_st)
        self.assertEqual(self.load_state()["tasks"]["T-02"]["file_check_skipped_reason"], "verified via external report")
        self.assertEqual(self.run_cli("validate")[0], 0)

        # complete-task --skip-file-check --reason succeeds and logs replan_log entry
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-03", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        (repo / "src" / "unrelated.tmp").write_text("temp\n", encoding="utf-8")
        rc_skip_ct, _, err_skip_ct = self.run_cli(
            "complete-task", "--id", "T-03", "--reviewer", "ver-3",
            "--skip-file-check", "--reason", "non-git deliverable",
        )
        self.assertEqual(rc_skip_ct, 0, err_skip_ct)
        self.assertEqual(self.load_state()["replan_log"][-1]["action"], "skip-file-check")
        self.assertEqual(self.run_cli("validate")[0], 0)

    @unittest.skipIf(shutil.which("git") is None, "git executable required")
    def test_merge_queue_base_commit_check(self) -> None:
        repo = self.root / "repo"
        sha0 = init_git_repo(repo)
        self.assertEqual(
            self.run_cli(
                "init", "--project", "MergeQ", "--depth", "1", "--repo-dir", str(repo)
            )[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Same HEAD",
            "--owner-worker", "impl-1", "--files", "a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "One Commit",
            "--owner-worker", "impl-2", "--files", "b.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Stale Trunk",
            "--owner-worker", "impl-3", "--files", "c.py",
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        # T-01: verified on sha0, completed on sha0 -> passes
        rc, out, err = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir)
        )
        self.assertEqual(rc, 0, err)
        rec = json.loads(out)
        self.assertEqual(rec["tested_base_commit"], sha0)
        self.assertIsInstance(rec["duration_sec"], float)
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")[0], 0
        )

        # T-02: verified on sha0, then task commits sha1, completed with --commit sha1 -> HEAD^ == sha0 passes
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir)
            )[0],
            0,
        )
        (repo / "b.py").write_text("x = 1\n", encoding="utf-8")
        run_git(repo, "add", "b.py")
        run_git(repo, "commit", "-m", "task T-02")
        sha1 = run_git(repo, "rev-parse", "HEAD")
        rc2, _, err2 = self.run_cli(
            "complete-task", "--id", "T-02", "--reviewer", "ver-2", "--commit", sha1
        )
        self.assertEqual(rc2, 0, err2)

        # T-03: verified on sha1, then an intervening commit advances trunk to sha2 -> rejected
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-03", "--cmd", pass_cmd, "--log-dir", str(self.log_dir)
            )[0],
            0,
        )
        (repo / "other.txt").write_text("trunk move\n", encoding="utf-8")
        run_git(repo, "add", "other.txt")
        run_git(repo, "commit", "-m", "intervening trunk commit")
        (repo / "c.py").write_text("y = 2\n", encoding="utf-8")
        run_git(repo, "add", "c.py")
        run_git(repo, "commit", "-m", "task T-03")
        sha3 = run_git(repo, "rev-parse", "HEAD")

        rc_stale, _, err_stale = self.run_cli(
            "complete-task", "--id", "T-03", "--reviewer", "ver-3", "--commit", sha3
        )
        self.assertNotEqual(rc_stale, 0)
        self.assertIn("tested_base_commit", err_stale)

        # --allow-stale-base requires non-empty --reason
        self.assertNotEqual(
            self.run_cli(
                "complete-task", "--id", "T-03", "--reviewer", "ver-3",
                "--commit", sha3, "--allow-stale-base",
            )[0],
            0,
        )
        rc_ovr, _, err_ovr = self.run_cli(
            "complete-task", "--id", "T-03", "--reviewer", "ver-3", "--commit", sha3,
            "--allow-stale-base", "--reason", "unrelated doc commit on trunk",
        )
        self.assertEqual(rc_ovr, 0, err_ovr)
        self.assertEqual(self.load_state()["replan_log"][-1]["action"], "stale-base-override")

    def test_snapshot_vcs_and_none_vcs_zero_git_spawns_end_to_end(self) -> None:
        repo = self.root / "non_git_repo"
        (repo / "src").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        (repo / "Archive").mkdir(parents=True)
        (repo / "src" / "solver.cpp").write_text("int step() { return 1; }\n", encoding="utf-8")
        orig_cat0 = "int test_cat0() { return 0; }\n"
        (repo / "tests" / "cat0.cpp").write_text(orig_cat0, encoding="utf-8")
        (repo / "Archive" / "old.txt").write_text("legacy archive\n", encoding="utf-8")

        def fail_on_git(*args: object, **kwargs: object) -> object:
            raise AssertionError(f"git command must not be spawned in snapshot/none mode: {args} {kwargs}")

        art_dir = self.root / "snap_art"
        art_dir.mkdir()
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'

        with (
            mock.patch("pm_track_lib.storage.run_git_cmd", side_effect=fail_on_git),
            mock.patch("pm_track_lib.git_verify.run_git_cmd", side_effect=fail_on_git),
            mock.patch("pm_track_lib.gc_archive.run_git_cmd", side_effect=fail_on_git),
        ):
            # 1. Snapshot VCS mode end-to-end
            rc_init, _, err_init = self.run_cli(
                "init", "--project", "SnapProj", "--depth", "1",
                "--repo-dir", str(repo), "--vcs", "snapshot",
                "--frozen-paths", "tests/cat0.cpp",
                "--denied-paths", "Archive",
            )
            self.assertEqual(rc_init, 0, err_init)
            st0 = self.load_state()
            self.assertEqual(st0["vcs"], "snapshot")
            self.assertEqual(st0["frozen_paths"], ["tests/cat0.cpp"])
            self.assertEqual(st0["denied_paths"], ["Archive"])

            self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Update solver",
                "--owner-worker", "impl-1", "--files", "src/solver.cpp,tests",
            )

            # Transition to in_progress captures pre-task snapshot excluding denied Archive
            rc_ip, _, err_ip = self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")
            self.assertEqual(rc_ip, 0, err_ip)
            snap_path = pm_track.get_task_snapshot_path(self.state_file, "T-01")
            self.assertTrue(snap_path.is_file())
            snap_files = json.loads(snap_path.read_text(encoding="utf-8"))["files"]
            self.assertIn("src/solver.cpp", snap_files)
            self.assertIn("tests/cat0.cpp", snap_files)
            self.assertNotIn("Archive/old.txt", snap_files)

            # Allowed edit (plus modification inside denied Archive, ignored by snapshot walk) passes
            (repo / "src" / "solver.cpp").write_text("int step() { return 2; }\n", encoding="utf-8")
            (repo / "Archive" / "old.txt").write_text("ignored archive change\n", encoding="utf-8")
            rc_v_ok, out_v_ok, err_v_ok = self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--check-files", "--check-code",
            )
            self.assertEqual(rc_v_ok, 0, err_v_ok)
            rec_ok = json.loads(out_v_ok)
            self.assertTrue(rec_ok["file_check_passed"])
            self.assertTrue(rec_ok["code_check_passed"])

            # Out-of-scope edit fails snapshot file check
            stray_file = repo / "src" / "unowned.cpp"
            stray_file.write_text("int stray = 1;\n", encoding="utf-8")
            rc_oos, out_oos, _ = self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--check-files", "--label", "oos",
            )
            self.assertEqual(rc_oos, 1)
            rec_oos = json.loads(out_oos)
            self.assertFalse(rec_oos["file_check_passed"])
            self.assertIn(b"src/unowned.cpp", Path(rec_oos["log_path"]).read_bytes())
            stray_file.unlink()

            # Modifying frozen tests/cat0.cpp fails even though tests directory is in task --files
            (repo / "tests" / "cat0.cpp").write_text("int test_cat0() { return 99; }\n", encoding="utf-8")
            rc_frz, out_frz, _ = self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--check-files", "--label", "frz",
            )
            self.assertEqual(rc_frz, 1)
            rec_frz = json.loads(out_frz)
            self.assertFalse(rec_frz["file_check_passed"])
            self.assertIn(b"frozen path(s) modified: tests/cat0.cpp", Path(rec_frz["log_path"]).read_bytes())
            (repo / "tests" / "cat0.cpp").write_text(orig_cat0, encoding="utf-8")

            # Re-verify cleanly, complete task, run gc, and generate handoff with zero git spawns
            rc_v2, out_v2, err_v2 = self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--check-files", "--check-code", "--label", "clean",
            )
            self.assertEqual(rc_v2, 0, err_v2)
            self.assertTrue(json.loads(out_v2)["file_check_passed"])
            rc_ct, _, err_ct = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
            self.assertEqual(rc_ct, 0, err_ct)
            self.assertEqual(self.run_cli("validate")[0], 0)

            rc_gc, out_gc, err_gc = self.run_cli("gc", "--artifact-dir", str(art_dir))
            self.assertEqual(rc_gc, 0, err_gc)
            self.assertEqual(json.loads(out_gc)["linked_worktrees"], [])

            handoff_snap = self.root / "HANDOFF_SNAP.md"
            rc_ho, _, err_ho = self.run_cli("handoff", "--out", str(handoff_snap))
            self.assertEqual(rc_ho, 0, err_ho)
            self.assertTrue(handoff_snap.is_file())

            # 2. --vcs none mode also spawns zero git commands end-to-end
            self.state_file = self.root / "none_schedule.json"
            rc_ni, _, err_ni = self.run_cli(
                "init", "--project", "NoneProj", "--depth", "1",
                "--repo-dir", str(repo), "--vcs", "none",
            )
            self.assertEqual(rc_ni, 0, err_ni)
            self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
            self.run_cli(
                "add-task", "--id", "T-N1", "--milestone", "M1", "--title", "No VCS task",
                "--owner-worker", "impl-n1", "--files", "src/solver.cpp",
            )
            rc_nv, out_nv, err_nv = self.run_cli(
                "run-verify", "--task", "T-N1", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--check-files", "--label", "none-chk",
            )
            self.assertEqual(rc_nv, 0, err_nv)
            nv_rec = json.loads(out_nv)
            self.assertTrue(nv_rec["file_check_passed"])
            self.assertIn(b"SKIPPED: vcs=none", Path(nv_rec["log_path"]).read_bytes())
            rc_nct, _, err_nct = self.run_cli("complete-task", "--id", "T-N1", "--reviewer", "ver-n1")
            self.assertEqual(rc_nct, 0, err_nct)
            self.assertEqual(self.run_cli("validate")[0], 0)
            self.assertEqual(self.run_cli("gc", "--artifact-dir", str(art_dir))[0], 0)
            self.assertEqual(self.run_cli("handoff", "--out", str(self.root / "HANDOFF_NONE.md"))[0], 0)

    @unittest.skipIf(shutil.which("git") is None, "git executable required")
    def test_frozen_paths_enforced_in_git_mode_file_check(self) -> None:
        repo = self.root / "frozen_git_repo"
        init_git_repo(repo)
        (repo / "tests").mkdir(parents=True)
        orig_cat0 = "int test_cat0() { return 0; }\n"
        (repo / "tests" / "cat0.cpp").write_text(orig_cat0, encoding="utf-8")
        run_git(repo, "add", "tests/cat0.cpp")
        run_git(repo, "commit", "-m", "add frozen baseline test")

        rc_init, _, err_init = self.run_cli(
            "init", "--project", "FrozenGit", "--depth", "1",
            "--repo-dir", str(repo), "--frozen-paths", "tests/cat0.cpp",
        )
        self.assertEqual(rc_init, 0, err_init)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Tests", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Add new test",
            "--owner-worker", "impl-1", "--files", "tests",
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'

        # Adding a new non-frozen file inside tests/ passes --check-files
        (repo / "tests" / "new_test.cpp").write_text("int test_new() { return 0; }\n", encoding="utf-8")
        rc_ok, out_ok, err_ok = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--check-files", "--label", "new-only",
        )
        self.assertEqual(rc_ok, 0, err_ok)
        self.assertTrue(json.loads(out_ok)["file_check_passed"])

        # Modifying frozen tests/cat0.cpp fails --check-files even though tests/ is owned
        (repo / "tests" / "cat0.cpp").write_text("int test_cat0() { return 42; }\n", encoding="utf-8")
        rc_bad, out_bad, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--check-files", "--label", "frozen-edit",
        )
        self.assertEqual(rc_bad, 1)
        bad_rec = json.loads(out_bad)
        self.assertFalse(bad_rec["file_check_passed"])
        self.assertIn(b"frozen path(s) modified: tests/cat0.cpp", Path(bad_rec["log_path"]).read_bytes())

        # Restoring tests/cat0.cpp unblocks verification and completion
        (repo / "tests" / "cat0.cpp").write_text(orig_cat0, encoding="utf-8")
        rc_ok2, out_ok2, err_ok2 = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--check-files", "--label", "restored",
        )
        self.assertEqual(rc_ok2, 0, err_ok2)
        self.assertTrue(json.loads(out_ok2)["file_check_passed"])
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")[0], 0
        )
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_v100_add_worker_task_scoping_keeps_owned_only_write_scopes(self) -> None:
        repo = self.root / "scope_v4_repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "a.py").write_text("a = 1\n", encoding="utf-8")
        (repo / "src" / "b.py").write_text("b = 2\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("init", "--project", "ScopeV4", "--depth", "1", "--repo-dir", str(repo), "--vcs", "none")[0],
            0,
        )
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Task A",
                "--owner-worker", "impl-1", "--files", "src/a.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Task B",
                "--owner-worker", "impl-2", "--files", "src/b.py",
            )[0],
            0,
        )

        # Invalid --task ID is rejected cleanly
        rc_bad, _, err_bad = self.run_cli(
            "add-worker", "--name", "ver-bad", "--parent", "coordinator", "--tier", "1",
            "--role", "verifier", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
            "--task", "T-999",
        )
        self.assertNotEqual(rc_bad, 0)
        self.assertIn("T-999", err_bad)

        # Verifier scoped via --task T-01 receives assigned_tasks=['T-01'] but empty allowed_write_scopes
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "gpt-5.4", "--workspace", "share",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "ver-1", "--parent", "coordinator", "--tier", "1",
                "--role", "verifier", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--task", "T-01",
            )[0],
            0,
        )
        guards_data = json.loads(Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"]).read_text(encoding="utf-8"))
        sched_entry = guards_data["schedules"][self.state_file.resolve().as_posix()]
        wg = sched_entry["worker_guards"]
        self.assertEqual(wg["impl-1"]["assigned_tasks"], ["T-01"])
        self.assertEqual(wg["impl-1"]["allowed_write_scopes"], ["src/a.py"])
        self.assertEqual(wg["ver-1"]["assigned_tasks"], ["T-01"])
        self.assertEqual(wg["ver-1"]["allowed_write_scopes"], [])


if __name__ == "__main__":
    unittest.main()
