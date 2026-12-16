#!/usr/bin/env python3
"""Storage, atomic write, cross-platform file lock, and bytecode suppression tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pm_track  # noqa: E402
from pm_track_lib import storage as storage_mod  # noqa: E402
from tests.helpers import PMTrackTestBase  # noqa: E402


class TestStorageAndLocks(PMTrackTestBase):
    """Tests for atomic writes, advisory file locks, multiprocess contention, and bytecode suppression."""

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

    def test_windows_file_lock_non_lock_oserror_and_atomic_write_retry(self) -> None:
        target = self.root / "win_test.json"

        # 1. atomic_write_text retries transient PermissionError on win32 and succeeds on attempt 3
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
                    sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
                    "-f", str(self.state_file),
                    "run-verify", "--task", f"T-0{idx}", "--cmd", pass_cmd,
                    "--log-dir", str(self.log_dir), "--label", f"p{idx}",
                ]
            else:
                cmd = [
                    sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"),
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

    def test_v082_entrypoint_bytecode_suppression_without_b_flag(self) -> None:
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONDONTWRITEBYTECODE"}
        clean_env["SWARM_TEAMWORK_GUARDS_PATH"] = str(self.root / "clean-guards.json")

        temp_repo = self.root / "bytecode_repo"
        (temp_repo / "src").mkdir(parents=True)
        (temp_repo / "src" / "sample.py").write_text("VALUE = 1\n", encoding="utf-8")

        commands = [
            ([sys.executable, str(SCRIPTS_DIR / "pm_track.py"), "--help"], None),
            ([sys.executable, str(SCRIPTS_DIR / "swarm_guard.py")], "{}"),
            (
                [sys.executable, str(SCRIPTS_DIR / "pm_track.py"), "check-code", "--repo-dir", str(temp_repo)],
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

        self.assertEqual(list(SCRIPTS_DIR.rglob("__pycache__")), [])
        self.assertEqual(list(SCRIPTS_DIR.rglob("*.pyc")), [])

    def test_v100_sync_runtime_guards_v4_retention_fields_and_legacy_reset(self) -> None:
        guards_path = Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"])
        # Write a legacy schema_version 3 guards file to verify sync_runtime_guards resets it cleanly
        legacy_sched = self.root / "legacy_schedule.json"
        legacy_sched.write_text(json.dumps({"schema_version": 3}), encoding="utf-8")
        guards_path.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "schedules": {
                        legacy_sched.resolve().as_posix(): {"updated_at": "2099-01-01T00:00:00Z"}
                    },
                }
            ),
            encoding="utf-8",
        )

        # Fresh init retains an empty v4 schedule entry with initialized=True and request_locked=False
        self.init_default(depth=2)
        state_key = self.state_file.resolve().as_posix()
        g1 = json.loads(guards_path.read_text(encoding="utf-8"))
        self.assertEqual(g1["schema_version"], 4)
        self.assertNotIn(legacy_sched.resolve().as_posix(), g1["schedules"])
        self.assertIn(state_key, g1["schedules"])
        e1 = g1["schedules"][state_key]
        self.assertTrue(e1["initialized"])
        self.assertFalse(e1["request_locked"])
        self.assertEqual(e1["task_owners"], {})
        self.assertEqual(e1["in_progress_owners"], [])
        self.assertEqual(e1["worker_guards"], {})

        # lock-request updates request_locked to True immediately
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Core guard sync")[0],
            0,
        )
        rc_lk, _, err_lk = self.run_cli("lock-request", "--goal", "Ship v1.0.0 cleanly")
        self.assertEqual(rc_lk, 0, err_lk)
        g2 = json.loads(guards_path.read_text(encoding="utf-8"))
        self.assertTrue(g2["schedules"][state_key]["request_locked"])

        # Adding workers and an in_progress task populates task_owners, in_progress_owners, parent, and model
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "lead-1", "--parent", "coordinator", "--tier", "1",
                "--role", "wave-lead", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-1", "--parent", "lead-1", "--tier", "2",
                "--role", "implementer", "--model", "gpt-5.4", "--workspace", "share",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Build core",
                "--owner-worker", "impl-1", "--files", "src/core.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0],
            0,
        )
        g3 = json.loads(guards_path.read_text(encoding="utf-8"))
        e3 = g3["schedules"][state_key]
        self.assertEqual(e3["task_owners"], {"T-01": "impl-1"})
        self.assertEqual(e3["in_progress_owners"], ["impl-1"])
        self.assertEqual(e3["worker_guards"]["impl-1"]["parent"], "lead-1")
        self.assertEqual(e3["worker_guards"]["impl-1"]["model"], "gpt-5.4")
        self.assertEqual(e3["worker_guards"]["impl-1"]["assigned_tasks"], ["T-01"])

        # Removed SWARM_TEAMWORK_GUARDS_FILE env var is ignored by get_guards_path()
        with mock.patch.dict(
            os.environ,
            {
                "SWARM_TEAMWORK_GUARDS_PATH": str(guards_path),
                "SWARM_TEAMWORK_GUARDS_FILE": str(self.root / "ignored-legacy.json"),
            },
        ):
            self.assertEqual(storage_mod.get_guards_path(), guards_path)

        # Completing task, killing workers, and closing milestone pops the schedule entry
        self.complete_task("T-01", reviewer="ver-1")
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-1")[0], 0)
        self.assertEqual(self.run_cli("kill-worker", "--name", "lead-1")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1")[0], 0)
        g4 = json.loads(guards_path.read_text(encoding="utf-8"))
        self.assertNotIn(state_key, g4["schedules"])


if __name__ == "__main__":
    unittest.main()
