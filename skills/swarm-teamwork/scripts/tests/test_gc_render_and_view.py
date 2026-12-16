#!/usr/bin/env python3
"""Unit tests for garbage collection, archiving, progress rendering, handoff, and view CLI."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import re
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
import pm_track_lib  # noqa: E402
from tests.helpers import PMTrackTestBase, init_git_repo, v3_catalog_entry  # noqa: E402


class TestGCRenderAndView(PMTrackTestBase):
    """Tests for gc, lossless state compaction, render, handoff, and view subcommands."""

    def test_seq_history_and_render_progress_markdown(self) -> None:
        self.init_default(depth=2, wip_author=3, wip_review=2, integrity_mode="benchmark")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Foundation", "--active")
        self.run_cli(
            "add-worker", "--name", "orch-m1", "--parent", "coordinator", "--tier", "1",
            "--role", "orchestrator", "--model", "model-lead", "--workspace", "inherit",
        )
        self.run_cli(
            "add-worker", "--name", "impl-core", "--parent", "orch-m1", "--tier", "2", "--role", "implementer",
            "--model", "model-code", "--workspace", "share",
        )
        self.run_cli(
            "add-worker", "--name", "crit-core", "--parent", "orch-m1", "--tier", "2", "--role", "verifier",
            "--model", "model-audit", "--workspace", "inherit",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Build parser",
            "--owner-worker", "impl-core", "--files", "src/parser.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Build CLI",
            "--owner-worker", "impl-core", "--files", "src/cli.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-issue", "--id", "R-01", "--kind", "dependency",
            "--title", "Confirm CLI exit codes", "--owner", "orch-m1", "--milestone", "M1",
        )
        art_seq = self.root / "seq_art"
        art_seq.mkdir()
        self.assertEqual(self.run_cli("gc", "--artifact-dir", str(art_seq), "--seq", "10")[0], 0)

        # Complete T-01 atomically with --seq 24
        pass_cmd = f'"{sys.executable}" -B -c "print(\'parser-ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "complete-task", "--id", "T-01", "--reviewer", "crit-core",
                "--review-file", "reviews/T-01-r1.md", "--seq", "24",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("validate")[0], 0)

        r_code, _, r_err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(r_code, 0, r_err)
        md = self.progress_file.read_text(encoding="utf-8")

        # Check all required sections and content
        self.assertIn("2 tier(s)", md)
        self.assertIn("`benchmark`", md)
        self.assertIn("`24`", md)
        self.assertIn("WIP Status", md)
        self.assertIn("flowchart LR", md)
        self.assertIn("Highest-blocking bottleneck tasks:", md)
        self.assertNotIn("classDef", md)
        self.assertNotIn("style ", md)
        self.assertIn("xychart-beta", md)
        self.assertIn("100%", md)
        self.assertIn("0%", md)
        self.assertIn("| Task | Milestone | Kind | Status | Owner | Blocks | Depth | Last Verify (s) | Rejections | Dependencies |", md)
        self.assertIn("orch-m1", md)
        self.assertIn("impl-core", md)
        self.assertIn("R-01", md)
        self.assertIn("| `R-01` | `dependency` | no |", md)
        self.assertIn("pass by crit-core", md)

        # Forbidden syntax and prose checks
        self.assertNotIn("gantt", md.lower())
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

    def test_render_excludes_inactive_tasks_and_includes_section_8(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Delivery", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Active core",
            "--owner-worker", "impl-1", "--files", "src/core.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Replaced draft",
            "--owner-worker", "impl-2", "--files", "src/draft.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Cancelled extra",
            "--owner-worker", "impl-3", "--files", "src/extra.py",
        )
        self.assertEqual(
            self.run_cli(
                "cancel-task", "--id", "T-02", "--status", "replaced", "--replaced-by", "T-01",
                "--reason", "Consolidated into T-01",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "cancel-task", "--id", "T-03", "--status", "cancelled", "--reason", "Out of scope",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "update-task", "--id", "T-01", "--title", "Active core v2", "--reason", "Clarified scope"
            )[0],
            0,
        )
        art_seq = self.root / "seq_art2"
        art_seq.mkdir()
        self.assertEqual(self.run_cli("gc", "--artifact-dir", str(art_seq), "--seq", "42")[0], 0)
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Verify completion snapshot excludes inactive tasks (1 active, 0 done)
        snap = self.load_state()["completion_history"][-1]
        self.assertEqual(snap["total_tasks"], 1)
        self.assertEqual(snap["done_tasks"], 0)

        code, _, err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(code, 0, err)
        md = self.progress_file.read_text(encoding="utf-8")

        # Overview shows active completion (0/1) and replaced/cancelled count (2)
        self.assertIn("`0/1` tasks at 100%", md)
        self.assertIn("| Replaced or Cancelled Tasks | `2`", md)

        # Active graph (Section 2) and tasks (Section 3) exclude T-02 and T-03
        sec2_start = md.index("## 2. Task Dependency Graph")
        sec4_start = md.index("## 4. Task Completion Over Time")
        dag_and_tasks = md[sec2_start:sec4_start]
        self.assertIn("T-01", dag_and_tasks)
        self.assertNotIn("T-02", dag_and_tasks)
        self.assertNotIn("T-03", dag_and_tasks)

        # Section 8 renders Plan Change Log Markdown table
        sec8_start = md.index("## 8. Plan Change Log")
        sec8 = md[sec8_start:]
        self.assertIn("| Timestamp | Action | Target | Change | Reason |", sec8)
        self.assertIn("`cancel-task`", sec8)
        self.assertIn("`T-02`", sec8)
        self.assertIn("Consolidated into T-01", sec8)
        self.assertIn("`update-task`", sec8)
        self.assertIn("Active core -> Active core v2", sec8)

        # Forbidden prose/syntax checks still hold
        self.assertNotIn("gantt", md.lower())
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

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
            "add-worker", "--name", "impl-done", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M1",
        )
        self.run_cli(
            "add-worker", "--name", "impl-live", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M3",
        )

        # M1 tasks: T-01 done, T-02 cancelled
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Done task",
            "--owner-worker", "impl-done", "--files", "src/t1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Cancelled M1 task",
            "--owner-worker", "impl-done", "--files", "src/t2.py",
        )
        self.complete_task("T-01")
        self.assertEqual(
            self.run_cli("cancel-task", "--id", "T-02", "--status", "cancelled", "--reason", "Obsolete")[0],
            0,
        )
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-done")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1")[0], 0)

        # M2 task: T-03 cancelled when M2 is dropped
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M2", "--title", "Dropped task",
            "--owner-worker", "impl-live", "--files", "src/t3.py",
        )
        self.assertEqual(self.run_cli("drop-milestone", "--id", "M2", "--reason", "Cut scope")[0], 0)

        # M3 tasks: T-04 active in_progress, T-05 replaced
        self.run_cli(
            "add-task", "--id", "T-04", "--milestone", "M3", "--title", "Active task",
            "--owner-worker", "impl-live", "--files", "src/t4.py",
        )
        self.run_cli(
            "add-task", "--id", "T-05", "--milestone", "M3", "--title", "Replaced task",
            "--owner-worker", "impl-live", "--files", "src/t5.py",
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-04", "--status", "in_progress")[0], 0)
        self.assertEqual(
            self.run_cli(
                "cancel-task", "--id", "T-05", "--status", "replaced", "--replaced-by", "T-04",
                "--reason", "Merged into T-04",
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
        (art / "reviews" / "T-05-r1.md").write_text("r1-rep", encoding="utf-8")
        (art / "tmp" / "impl-done" / "nested" / "scratch.txt").write_text("tmp", encoding="utf-8")
        (art / "tmp" / "impl-live" / "keep.txt").write_text("live", encoding="utf-8")
        (art / "custom" / "keep.txt").write_text("untouched", encoding="utf-8")
        (art / "README.txt").write_text("root-keep", encoding="utf-8")

        replan_before = len(self.load_state()["replan_log"])

        # Dry run must report all targets without mutating disk or schedule.json
        c_dry, out_dry, err_dry = self.run_cli(
            "gc", "--artifact-dir", str(art), "--dry-run", "--archive-closed-milestones",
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
        c_no_arch, out_no_arch, err_no_arch = self.run_cli("gc", "--artifact-dir", str(art), file_after=True)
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
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Historical Core",
            "--owner-worker", "impl-1", "--files", "src/m1_a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Historical Extra",
            "--owner-worker", "impl-1", "--files", "src/m1_b.py",
        )
        self.complete_task("T-01")
        self.assertEqual(
            self.run_cli(
                "cancel-task", "--id", "T-02", "--status", "cancelled", "--reason", "Not needed",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1")[0], 0)

        # M2: T-03 -> drop M2
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M2", "--title", "Dropped Feature",
            "--owner-worker", "impl-2", "--files", "src/m2.py",
        )
        self.assertEqual(self.run_cli("drop-milestone", "--id", "M2", "--reason", "Cut")[0], 0)

        # M3 (active): T-04 with verification log, T-05 todo
        self.run_cli(
            "add-task", "--id", "T-04", "--milestone", "M3", "--title", "Active API",
            "--owner-worker", "impl-3", "--files", "src/m3_api.py",
        )
        self.run_cli(
            "add-task", "--id", "T-05", "--milestone", "M3", "--title", "Active CLI",
            "--owner-worker", "impl-3", "--files", "src/m3_cli.py", "--deps", "T-04",
        )
        pass_cmd = f'"{sys.executable}" -B -c "print(\'m3-ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-04", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "smoke",
            )[0],
            0,
        )

        r_code, _, r_err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(r_code, 0, r_err)
        md = self.progress_file.read_text(encoding="utf-8")

        # All 8 section headings present
        for heading in (
            "## 1. Project Overview",
            "## 2. Task Dependency Graph",
            "## 3. Active Wave Tasks",
            "## 4. Task Completion Over Time",
            "## 5. Worker Hierarchy",
            "## 6. Risks, Issues, and Dead Ends",
            "## 7. Verification and Review Log",
            "## 8. Plan Change Log",
        ):
            self.assertIn(heading, md)

        # Section 3 shows M3 active rows and compact Closed / Dropped Milestones Summary
        sec3 = md[
            md.index("## 3. Active Wave Tasks") : md.index("## 4. Task Completion Over Time")
        ]
        self.assertIn("`T-04`", sec3)
        self.assertIn("`T-05`", sec3)
        self.assertNotIn("`T-01`", sec3)
        self.assertNotIn("`T-02`", sec3)
        self.assertNotIn("`T-03`", sec3)
        self.assertIn("### Closed / Dropped Milestones Summary", sec3)
        self.assertIn("| Milestone ID | Title | Status | Done Tasks | Replaced or Cancelled Tasks |", sec3)
        self.assertIn("| `M1` | Foundation | `closed` | 1 | 1 |", sec3)
        self.assertIn("| `M2` | Optional Scope | `dropped` | 0 | 1 |", sec3)

        # Section 7 shows only open-milestone tasks (T-04, T-05), not closed/dropped M1/M2 tasks
        sec7 = md[
            md.index("## 7. Verification and Review Log") : md.index("## 8. Plan Change Log")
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

    def test_gc_expanded_cleanups_archive_seq_and_repo_worktrees(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Audit", "--active")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-milestone", "--id", "M10", "--title", "Future")
        self.run_cli(
            "add-worker", "--name", "impl-m0", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M0",
        )
        self.run_cli(
            "add-worker", "--name", "impl-live", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M1",
        )
        self.run_cli(
            "add-task", "--id", "T-06", "--milestone", "M0", "--title", "M0 task", "--owner-worker", "impl-m0",
            "--files", "src/m0.py",
        )
        self.run_cli(
            "add-task", "--id", "T-07", "--milestone", "M1", "--title", "Active task",
            "--owner-worker", "impl-live", "--files", "src/m1.py",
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
        (art / "reviews" / "T-06-final.md").write_text("final", encoding="utf-8")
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
            init_git_repo(repo_dir)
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
        gc_dry_args = ["gc", "--artifact-dir", str(art), "--dry-run", "--archive-closed-milestones"]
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
        c_dry_seq, _, _ = self.run_cli("gc", "--artifact-dir", str(art), "--dry-run", "--seq", "30")
        self.assertEqual(c_dry_seq, 0)
        self.assertEqual(self.load_state()["last_milestone_seq"], 0)

        # Real run with --archive-closed-milestones and --seq 42
        gc_real_args = ["gc", "--artifact-dir", str(art), "--archive-closed-milestones", "--seq", "42"]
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
        self.assertFalse((art / "reviews" / "T-06-final.md").exists())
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

        # Verify --seq updated state + completion_history
        state = self.load_state()
        self.assertEqual(state["last_milestone_seq"], 42)
        self.assertEqual(state["completion_history"][-1]["seq"], 42)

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

    def test_render_plain_mermaid_without_css_or_html(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Core <b>Engine</b>",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Side Docs", "--owner-worker", "impl-2",
            "--files", "docs/b.md",
        )
        self.complete_task("T-01")
        rc, _, err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(rc, 0, err)
        md = self.progress_file.read_text(encoding="utf-8")

        mermaid_blocks = re.findall(r"```mermaid\n(.*?)```", md, flags=re.DOTALL)
        self.assertEqual(len(mermaid_blocks), 2)
        flow_block = mermaid_blocks[0]
        self.assertIn('T_01["T-01: Core Engine (100%, blocks 0)"]', flow_block)
        self.assertIn('T_02["T-02: Side Docs (0%, blocks 0)"]', flow_block)
        for block in mermaid_blocks:
            self.assertNotIn("classDef", block)
            self.assertNotIn("style ", block)
            self.assertNotRegex(block, r"#[0-9a-fA-F]{3,6}")
            self.assertNotRegex(block, r"<[^>]+>")

    def test_gc_longest_prefix_open_ms_protection_worktree_prune_and_partial_oserror(
        self,
    ) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Closed Ms", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Open Ms", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-done", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M1",
        )
        self.run_cli(
            "add-task", "--id", "T-1", "--milestone", "M1", "--title", "Base task",
            "--owner-worker", "impl-done", "--files", "src/t1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-1-fix", "--milestone", "M2", "--title", "Follow-up fix",
            "--owner-worker", "impl-live", "--files", "src/t1_fix.py",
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
            init_git_repo(repo_dir)
            wt_path = art / "tmp" / "impl-done" / "check"
            subprocess.run(
                ["git", "-C", str(repo_dir), "worktree", "add", "-b", "wt-check", str(wt_path)],
                check=True,
                capture_output=True,
            )

        gc_args = ["gc", "--artifact-dir", str(art), "--archive-closed-milestones", "--seq", "12"]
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

    def test_format_md_code_and_blocking_display(self) -> None:
        # format_md_code backtick escaping
        self.assertEqual(pm_track.format_md_code("plain"), "`plain`")
        self.assertEqual(pm_track.format_md_code("a`b"), "``a`b``")
        self.assertEqual(pm_track.format_md_code("`lead`"), "`` `lead` ``")
        self.assertEqual(pm_track.format_md_code("x``y"), "```x``y```")

        # Diamond DAG with two parallel branches to verify blocking counts and chain depth
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Parallel", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Start", "--owner-worker", "impl-1",
            "--files", "a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Branch A", "--owner-worker", "impl-1",
            "--files", "b.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Branch B", "--owner-worker", "impl-2",
            "--files", "c.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-04", "--milestone", "M1", "--title", "Join", "--owner-worker", "impl-2",
            "--files", "d.py", "--deps", "T-02,T-03",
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
        self.assertIn("| Highest-Blocking Bottleneck | T-01 (blocks 3, depth 2), T-02 (blocks 1, depth 1), T-03 (blocks 1, depth 1) |", md)
        self.assertIn(
            "Highest-blocking bottleneck tasks: `T-01 (blocks 3, depth 2); T-02 (blocks 1, depth 1); T-03 (blocks 1, depth 1)`.",
            md,
        )
        self.assertIn("`` echo `date` ``", md)
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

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
        self.assertNotIn("\x21", gc_help)
        self.assertNotIn("\u2014", gc_help)

        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Initial", "--active")
        self.run_cli("add-milestone", "--id", "M1-fix", "--title", "Hotfix", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Core task", "--owner-worker", "impl-1",
            "--files", "src/core.py",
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
            "gc", "--artifact-dir", str(art), "--archive-closed-milestones", "--seq", "6",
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
            "gc", "--artifact-dir", str(art), "--archive-closed-milestones", "--seq", "11",
        )
        self.assertEqual(c2, 0, err2)
        self.assertFalse((art / "snapshots" / "M1-fix").exists())
        self.assertFalse((art / "snapshots" / "M1-fix-v2").exists())
        self.assertTrue((art / "archive" / "M1-fix" / "snapshots" / "M1-fix" / "snap.txt").exists())
        self.assertTrue((art / "archive" / "M1-fix" / "snapshots" / "M1-fix-v2" / "snap.txt").exists())
        self.assertFalse((art / "archive" / "M1" / "snapshots" / "M1-fix").exists())
        self.assertFalse((art / "archive" / "M1" / "snapshots" / "M1-fix-v2").exists())

    def test_monotonic_seq_completion_dedup_and_progress_compaction(self) -> None:
        self.init_default(depth=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "ClosedWave", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "OpenWave", "--active")
        self.run_cli(
            "add-worker", "--name", "lead-old", "--parent", "coordinator", "--tier", "1", "--role", "lead",
            "--model", "model-a", "--workspace", "inherit", "--milestone", "M1",
        )
        self.run_cli(
            "add-worker", "--name", "impl-old", "--parent", "lead-old", "--tier", "2", "--role", "implementer",
            "--model", "model-a", "--workspace", "share", "--milestone", "M1",
        )
        self.run_cli(
            "add-worker", "--name", "impl-live", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-b", "--workspace", "share", "--milestone", "M2",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Old task",
            "--owner-worker", "impl-old", "--files", "src/old.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "Live task",
            "--owner-worker", "impl-live", "--files", "src/live.py",
        )
        self.complete_task("T-01")
        self.run_cli("kill-worker", "--name", "impl-old")
        self.run_cli("kill-worker", "--name", "lead-old")

        # Set seq=10 via gc, then verify decreasing seq is rejected across close-milestone and gc
        art = self.root / "art"
        art.mkdir()
        self.assertEqual(self.run_cli("gc", "--artifact-dir", str(art), "--seq", "10")[0], 0)
        self.assertEqual(self.run_cli("gc", "--artifact-dir", str(art), "--seq", "10")[0], 0)
        self.assertEqual(len(self.load_state()["completion_history"]), 1)

        self.assertNotEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "5")[0], 0)
        self.assertNotEqual(self.run_cli("gc", "--artifact-dir", str(art), "--seq", "8")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "12")[0], 0)

        # Inject out-of-order + flat completion points and 25 non-gc + 3 gc replan_log rows
        state = self.load_state()
        state["completion_history"] = [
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
        sec4 = md[md.index("## 4. Task Completion Over Time") : md.index("## 5. Worker Hierarchy")]
        self.assertIn('x-axis ["seq-1", "seq-2", "seq-4", "seq-5"]', sec4)

        # Section 5: killed M1 workers omitted, impl-live kept
        sec5 = md[md.index("## 5. Worker Hierarchy") : md.index("## 6. Risks, Issues, and Dead Ends")]
        self.assertIn("impl-live", sec5)
        self.assertNotIn("impl-old", sec5)
        self.assertNotIn("lead-old", sec5)
        self.assertIn("Historical killed workers from closed or dropped milestones omitted: 2.", sec5)

        # Section 8: 3 gc rows omitted, 25 non-gc rows -> latest 20 shown + 5 older omitted + 240-char cap
        sec8 = md[md.index("## 8. Plan Change Log") :]
        self.assertIn("Omitted 3 routine gc log entries.", sec8)
        self.assertIn("Omitted 5 older change entries recorded in schedule.json.", sec8)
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
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Closed task",
            "--owner-worker", "impl-1", "--files", "src/m1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M10", "--title", "Open task",
            "--owner-worker", "impl-2", "--files", "src/m10.py",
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
            "<\x21-- wave: M1 -->\n"
            "Closed HTML block for M1.\n"
            "<\x21-- /wave: M1 -->\n"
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
        c2, out2, e2 = self.run_cli("gc", "--artifact-dir", str(art), "--archive-closed-milestones")
        self.assertEqual(c2, 0, e2)
        p2 = json.loads(out2)
        self.assertEqual(p2["removed"], [])
        self.assertEqual(p2["archived"], [])
        self.assertEqual(p2["docs_compacted"], [])
        self.assertEqual(len(self.load_state()["replan_log"]), replan_len_before)

    def test_dead_end_handoff_and_gc_core_files(self) -> None:
        repo = self.root / "handoff_repo"
        head_sha = init_git_repo(repo) if shutil.which("git") else None
        init_args = ["init", "--project", "HandoffApp", "--depth", "1"]
        if head_sha:
            init_args.extend(["--repo-dir", str(repo)])
        self.assertEqual(self.run_cli(*init_args)[0], 0)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Active Wave", "--active")
        self.run_cli("add-milestone", "--id", "M0", "--title", "Old Wave")
        self.run_cli(
            "add-worker", "--name", "impl-s", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "small-fast", "--workspace", "share",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Root blocker",
            "--owner-worker", "impl-s", "--files", "a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Leaf 1",
            "--owner-worker", "impl-s", "--files", "b.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Leaf 2",
            "--owner-worker", "impl-s", "--files", "c.py", "--deps", "T-02",
        )
        self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "DE-01", "--kind", "dead_end",
                "--title", "Do not use naive O(n^2) sweep", "--owner", "impl-s", "--scope", "solver",
            )[0],
            0,
        )
        self.run_cli("vendor-cooldown", "--vendor", "anthropic", "--until", "2h", "--reason", "limit")
        self.run_cli(
            "check-quota", "--models-json",
            json.dumps([{"id": "gpt-5", "remaining_pct": 15, "resets": "1h"}]),
        )

        handoff_path = self.root / "HANDOFF.md"
        rc_h, _, err_h = self.run_cli("handoff", "--out", str(handoff_path))
        self.assertEqual(rc_h, 0, err_h)
        h_text = handoff_path.read_text(encoding="utf-8")
        if head_sha:
            self.assertIn(head_sha, h_text)
        self.assertIn("`T-01`", h_text)
        self.assertIn("### Scope: solver", h_text)
        self.assertIn("Do not use naive O(n^2) sweep", h_text)
        self.assertIn("`anthropic`", h_text)
        self.assertIn("15%", h_text)
        self.assertIn("`impl-s`", h_text)
        self.assertIn("validate", h_text)
        self.assertNotIn("\x21", h_text)
        self.assertNotIn("\u2014", h_text)

        # Verify GC_CORE_FILES protects CODEBASE_MAP.md and HANDOFF.md
        self.assertIn("codebase_map.md", pm_track_lib.GC_CORE_FILES)
        self.assertIn("handoff.md", pm_track_lib.GC_CORE_FILES)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M0", "--seq", "2")[0], 0)
        art_dir = self.root / "art"
        art_dir.mkdir()
        (art_dir / "CODEBASE_MAP.md").write_text("# M0 map\n", encoding="utf-8")
        (art_dir / "HANDOFF.md").write_text("# M0 handoff\n", encoding="utf-8")
        (art_dir / "M0-report.md").write_text("# M0 report\n", encoding="utf-8")
        rc_gc, _, err_gc = self.run_cli(
            "gc", "--artifact-dir", str(art_dir), "--archive-closed-milestones"
        )
        self.assertEqual(rc_gc, 0, err_gc)
        self.assertTrue((art_dir / "CODEBASE_MAP.md").exists())
        self.assertTrue((art_dir / "HANDOFF.md").exists())
        self.assertFalse((art_dir / "M0-report.md").exists())

    def test_lossless_gc_compaction_recorded_reviews_replan_flush_and_model_stats_parity(
        self,
    ) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.assertEqual(
            self.run_cli("set-metric", "--name", "fps", "--min", "60", "--unit", "fps")[0],
            0,
        )

        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "monitor", "--parent", "coordinator", "--tier", "1",
                "--role", "monitor", "--model", "model-mon", "--workspace", "inherit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-m1", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "model-author-a", "--workspace", "share",
                "--milestone", "M1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "ver-m1-r1", "--parent", "coordinator", "--tier", "1",
                "--role", "verifier", "--model", "model-ver-a", "--workspace", "inherit",
                "--milestone", "M1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "ver-m1-r2", "--parent", "coordinator", "--tier", "1",
                "--role", "verifier", "--model", "model-ver-b", "--workspace", "inherit",
                "--milestone", "M1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-m2", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "model-author-b", "--workspace", "share",
                "--milestone", "M2",
            )[0],
            0,
        )

        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Core kernel",
                "--owner-worker", "impl-m1", "--files", "src/kernel.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M2", "--title", "UI layer",
                "--owner-worker", "impl-m2", "--files", "src/ui.py",
            )[0],
            0,
        )

        art = self.root / "art_compact"
        (art / "reviews").mkdir(parents=True)
        (art / "logs").mkdir(parents=True)
        rev_r1 = art / "reviews" / "T-01-r1.md"
        rev_r2 = art / "reviews" / "T-01-r2.md"
        rev_scratch = art / "reviews" / "T-01-scratch.md"
        rev_r1.write_text("Round 1 findings\n", encoding="utf-8")
        rev_r2.write_text("Round 2 pass\n", encoding="utf-8")
        rev_scratch.write_text("Unreferenced scratch\n", encoding="utf-8")

        fail_cmd = f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", fail_cmd,
                "--log-dir", str(art / "logs"), "--label", "v1-fail",
            )[0],
            1,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(art / "logs"), "--label", "v2-pass",
                "--metrics", json.dumps({"fps": 65}),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "ver-m1-r1",
                "--result", "fail", "--review-file", "reviews/T-01-r1.md",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(art / "logs"), "--label", "v3-pass",
                "--metrics", json.dumps({"fps": 72}),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "complete-task", "--id", "T-01", "--reviewer", "ver-m1-r2",
                "--review-file", "reviews/T-01-r2.md", "--seq", "5",
            )[0],
            0,
        )
        for wn in ("impl-m1", "ver-m1-r1", "ver-m1-r2"):
            self.assertEqual(self.run_cli("kill-worker", "--name", wn)[0], 0)

        # Mid-wave gc (while M1 is still open) keeps recorded review files and deletes unreferenced scratch
        c_mid, _, err_mid = self.run_cli("gc", "--artifact-dir", str(art))
        self.assertEqual(c_mid, 0, err_mid)
        self.assertTrue(rev_r1.exists())
        self.assertTrue(rev_r2.exists())
        self.assertFalse(rev_scratch.exists())

        # Close M1: active monitor blocks normal close; --force leaves monitor spanning closed M1
        rc_close_blk, _, err_close_blk = self.run_cli("close-milestone", "--id", "M1", "--seq", "10")
        self.assertNotEqual(rc_close_blk, 0)
        self.assertIn("monitor", err_close_blk)
        rc_close_ok, _, err_close_ok = self.run_cli("close-milestone", "--id", "M1", "--seq", "10", "--force")
        self.assertEqual(rc_close_ok, 0, err_close_ok)
        rc_val1, _, err_val1 = self.run_cli("validate")
        self.assertEqual(rc_val1, 0, err_val1)
        self.assertIn("[worker-reuse]", err_val1)
        self.assertIn("monitor", err_val1)
        self.assertIn("M1", err_val1)

        # Inject >25 replan_log entries before compaction
        state_pre = self.load_state()
        for idx in range(1, 28):
            state_pre["replan_log"].append(
                {
                    "timestamp": f"2026-01-01T00:{idx:02d}:00Z",
                    "action": "update-task",
                    "target": "T-02",
                    "detail": f"detail-{idx}",
                    "reason": f"reason-{idx}",
                }
            )
        self.state_file.write_text(json.dumps(state_pre, indent=2), encoding="utf-8")
        size_before = self.state_file.stat().st_size

        rc_ms_before, out_ms_before, err_ms_before = self.run_cli("model-stats", "--format", "json")
        self.assertEqual(rc_ms_before, 0, err_ms_before)
        stats_before = json.loads(out_ms_before)

        # Run closed-milestone gc compaction
        c_arch, out_arch, err_arch = self.run_cli(
            "gc", "--artifact-dir", str(art), "--archive-closed-milestones", "--seq", "12"
        )
        self.assertEqual(c_arch, 0, err_arch)
        arch_res = json.loads(out_arch)
        self.assertTrue(arch_res.get("state_compacted"))

        # Recorded closed-wave reviews moved to archive/M1/reviews/
        self.assertFalse(rev_r1.exists())
        self.assertFalse(rev_r2.exists())
        self.assertTrue((art / "archive" / "M1" / "reviews" / "T-01-r1.md").is_file())
        self.assertTrue((art / "archive" / "M1" / "reviews" / "T-01-r2.md").is_file())

        # state-archive.json and replan_log.jsonl written; schedule.json shrank cleanly
        state_archive_path = art / "archive" / "M1" / "state-archive.json"
        replan_archive_path = art / "archive" / "replan_log.jsonl"
        self.assertTrue(state_archive_path.is_file())
        self.assertTrue(replan_archive_path.is_file())
        state_arch_data = json.loads(state_archive_path.read_text(encoding="utf-8"))
        self.assertIn("T-01", state_arch_data["tasks"])
        self.assertIn("impl-m1", state_arch_data["workers"])
        flushed_lines = [ln for ln in replan_archive_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertGreaterEqual(len(flushed_lines), 8)

        size_after = self.state_file.stat().st_size
        self.assertLess(size_after, size_before)
        state_after = self.load_state()
        self.assertNotIn("impl-m1", state_after["workers"])
        self.assertIn("impl-m1", state_after.get("archived_workers", []))
        self.assertIn("impl-m2", state_after["workers"])
        self.assertIn("monitor", state_after["workers"])
        self.assertLessEqual(len(state_after["replan_log"]), 21)

        # Schedule remains valid and model-stats output is 100% identical before and after compaction
        self.assertEqual(self.run_cli("validate")[0], 0)
        rc_ms_after, out_ms_after, err_ms_after = self.run_cli("model-stats", "--format", "json")
        self.assertEqual(rc_ms_after, 0, err_ms_after)
        stats_after = json.loads(out_ms_after)
        self.assertEqual(stats_before, stats_after)

    def test_view_cli_active_milestone_task_and_json_modes(self) -> None:
        self.init_default(depth=1)
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Compact view output")[0],
            0,
        )
        self.assertEqual(self.run_cli("lock-request", "--goal", "Ship reliable CLI")[0], 0)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Foundation", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Active Wave", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share", "--milestone", "M1",
        )
        self.run_cli(
            "add-worker", "--name", "impl-2", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-b", "--workspace", "share", "--milestone", "M2",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Bootstrap",
            "--owner-worker", "impl-1", "--files", "src/boot.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "View CLI",
            "--owner-worker", "impl-2", "--files", "src/view.py", "--deps", "T-01", "--reqs", "REQ-1",
        )
        self.run_cli(
            "add-issue", "--id", "I-01", "--kind", "risk", "--title", "Watch output width",
            "--owner", "impl-2", "--milestone", "M2", "--scope", "T-02",
        )
        self.complete_task("T-01")
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-1")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "4")[0], 0)

        # Default view shows active milestone M2 and task T-02, excluding closed M1/T-01
        rc_def, out_def, err_def = self.run_cli("view")
        self.assertEqual(rc_def, 0, err_def)
        self.assertIn("Project: DemoApp", out_def)
        self.assertIn("Ship reliable CLI", out_def)
        self.assertIn("M2 [active]", out_def)
        self.assertIn("T-02 (M2)", out_def)
        self.assertNotIn("M1 [closed]", out_def)
        self.assertIn("impl-2", out_def)
        self.assertIn("I-01", out_def)

        # view --milestone M2 and view --milestone M1
        rc_m2, out_m2, err_m2 = self.run_cli("view", "--milestone", "M2")
        self.assertEqual(rc_m2, 0, err_m2)
        self.assertIn("M2 [active]", out_m2)
        self.assertIn("T-02", out_m2)

        rc_m1_json, out_m1_json, err_m1_json = self.run_cli("view", "--milestone", "M1", "--json")
        self.assertEqual(rc_m1_json, 0, err_m1_json)
        m1_data = json.loads(out_m1_json)
        self.assertEqual([m["id"] for m in m1_data["milestones"]], ["M1"])
        self.assertEqual([t["id"] for t in m1_data["tasks"]], ["T-01"])

        # view --task T-02 (text and JSON)
        rc_t2, out_t2, err_t2 = self.run_cli("view", "--task", "T-02")
        self.assertEqual(rc_t2, 0, err_t2)
        self.assertIn("Task: T-02 [todo]", out_t2)
        self.assertIn("REQ-1 (Compact view output)", out_t2)
        self.assertIn("I-01", out_t2)

        rc_t2j, out_t2j, err_t2j = self.run_cli("view", "--task", "T-02", "--json")
        self.assertEqual(rc_t2j, 0, err_t2j)
        t2_data = json.loads(out_t2j)
        self.assertEqual(t2_data["id"], "T-02")
        self.assertEqual(t2_data["deps"], ["T-01"])
        self.assertEqual(t2_data["reqs"][0]["id"], "REQ-1")
        self.assertEqual([iss["id"] for iss in t2_data["open_issues"]], ["I-01"])

        # view --json (default active scope)
        rc_j, out_j, err_j = self.run_cli("view", "--json")
        self.assertEqual(rc_j, 0, err_j)
        scope_data = json.loads(out_j)
        self.assertEqual([m["id"] for m in scope_data["milestones"]], ["M2"])
        self.assertEqual([t["id"] for t in scope_data["tasks"]], ["T-02"])

        # Invalid task and milestone return non-zero with clear error
        rc_bad_t, _, err_bad_t = self.run_cli("view", "--task", "T-999")
        self.assertNotEqual(rc_bad_t, 0)
        self.assertIn("not found", err_bad_t.lower())

        rc_bad_m, _, err_bad_m = self.run_cli("view", "--milestone", "M-999")
        self.assertNotEqual(rc_bad_m, 0)
        self.assertIn("not found", err_bad_m.lower())

    def test_render_verified_column_requires_all_linked_tasks_done_and_range_metrics(self) -> None:
        self.init_default(depth=1)
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Dual-task feature")[0],
            0,
        )
        self.assertEqual(self.run_cli("lock-request", "--goal", "Verify all linked tasks")[0], 0)
        self.assertEqual(
            self.run_cli(
                "set-metric", "--name", "latency_band", "--min", "10", "--max", "20", "--unit", "ms"
            )[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Part A",
            "--owner-worker", "impl-1", "--files", "src/a.py", "--reqs", "REQ-1",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Part B",
            "--owner-worker", "impl-2", "--files", "src/b.py", "--reqs", "REQ-1",
        )

        # Complete only 1 of 2 linked tasks, recording a passing range metric value
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--label", "unit",
                "--metrics", json.dumps({"latency_band": 15}),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "complete-task", "--id", "T-01", "--reviewer", "ver-t1", "--seq", "2",
            )[0],
            0,
        )

        rc1, _, err1 = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(rc1, 0, err1)
        md1 = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("| `REQ-1` | `must` | `active` | `T-01, T-02` | no | Dual-task feature |", md1)
        self.assertIn("| `latency_band` | `[10, 20]` | ms | 15 | `PASS` |", md1)
        self.assertNotIn("\x21", md1)
        self.assertNotIn("\u2014", md1)

        # Complete the second linked task -> Verified column flips from no to yes
        self.complete_task("T-02", reviewer="ver-t2")
        rc2, _, err2 = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(rc2, 0, err2)
        md2 = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("| `REQ-1` | `must` | `active` | `T-01, T-02` | yes | Dual-task feature |", md2)
        self.assertIn("| MUST Requirements Verified | `1/1` |", md2)

    def test_close_milestone_close_wave_rollback_and_atomic_wave_close(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Core engine")
        self.run_cli("lock-request", "--goal", "Deliver wave-closed project.")

        for wname, role, model, ms in (
            ("impl-m1", "implementer", "model-alpha", "M1"),
            ("ver-m1", "verifier", "model-beta", "M1"),
            ("impl-m2", "implementer", "model-alpha", "M2"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                    "--role", role, "--model", model, "--workspace", "share", "--milestone", ms,
                )[0],
                0,
            )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Wave 1 core",
            "--owner-worker", "impl-m1", "--files", "src/core.py", "--reqs", "REQ-1",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "Wave 2 cli",
            "--owner-worker", "impl-m2", "--files", "src/cli.py", "--reqs", "REQ-1",
        )
        self.run_cli(
            "add-issue", "--id", "I-BLK", "--kind", "issue", "--blocking",
            "--title", "Open blocker", "--owner", "coordinator", "--milestone", "M1",
        )

        art = self.root / "wave_art"
        (art / "logs").mkdir(parents=True)
        (art / "reviews").mkdir(parents=True)
        (art / "reviews" / "T-01-r1.md").write_text("Review pass\n", encoding="utf-8")
        (art / "M1_summary.md").write_text("# M1 Summary\n", encoding="utf-8")

        pass_cmd = f'"{sys.executable}" -B -c "print(\'Ran 3 tests\\nOK\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(art / "logs"), "--label", "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "complete-task", "--id", "T-01", "--reviewer", "ver-m1",
                "--review-file", "reviews/T-01-r1.md", "--seq", "5",
            )[0],
            0,
        )

        cat_path = self.root / "v4_catalog.json"
        cat_path.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "models": {
                        "model-alpha": v3_catalog_entry("Model Alpha", vendor="openai"),
                        "model-beta": v3_catalog_entry("Model Beta", vendor="anthropic"),
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # 1. Precondition failure (open blocking issue + active workers) aborts with zero disk mutation
        sched_before_1 = self.state_file.read_bytes()
        cat_before_1 = cat_path.read_bytes()
        rc_f1, _, err_f1 = self.run_cli(
            "close-milestone", "--id", "M1", "--close-wave",
            "--artifact-dir", str(art), "--catalog", str(cat_path), "--seq", "10",
        )
        self.assertEqual(rc_f1, 1)
        self.assertIn("open blocking issue", err_f1)
        self.assertIn("impl-m1", err_f1)
        self.assertEqual(self.state_file.read_bytes(), sched_before_1)
        self.assertEqual(cat_path.read_bytes(), cat_before_1)
        self.assertFalse((art / "archive").exists())
        self.assertFalse((art / "HANDOFF.md").exists())
        self.assertFalse((art / "PROGRESS.md").exists())

        # 2. Close blocking issue, keep active worker -> still aborts with zero disk mutation
        self.assertEqual(
            self.run_cli("close-issue", "--id", "I-BLK", "--resolution", "Resolved")[0], 0
        )
        sched_before_2 = self.state_file.read_bytes()
        rc_f2, _, err_f2 = self.run_cli(
            "close-milestone", "--id", "M1", "--close-wave",
            "--artifact-dir", str(art), "--catalog", str(cat_path), "--seq", "10",
        )
        self.assertEqual(rc_f2, 1)
        self.assertIn("active worker", err_f2)
        self.assertEqual(self.state_file.read_bytes(), sched_before_2)
        self.assertFalse((art / "archive").exists())

        # 3. Kill M1 workers -> full atomic wave close succeeds end-to-end
        self.assertEqual(self.run_cli("kill-worker", "--name", "impl-m1")[0], 0)
        self.assertEqual(self.run_cli("kill-worker", "--name", "ver-m1")[0], 0)
        rc_ok, out_ok, err_ok = self.run_cli(
            "close-milestone", "--id", "M1", "--close-wave",
            "--artifact-dir", str(art), "--catalog", str(cat_path), "--seq", "10",
        )
        self.assertEqual(rc_ok, 0, err_ok)
        res = json.loads(out_ok)
        self.assertEqual(res["closed"], "M1")
        self.assertEqual(res["seq"], 10)
        self.assertTrue(res["state_compacted"])
        self.assertGreaterEqual(res["archived_count"], 2)
        self.assertIn("model-alpha", res["catalog_updated"])
        self.assertEqual(res["errors"], [])

        # Verify milestone closed, archive created, catalog stats merged, HANDOFF/PROGRESS written, validate passes
        st_after = self.load_state()
        self.assertEqual(st_after["milestones"]["M1"]["status"], "closed")
        self.assertFalse(st_after["milestones"]["M1"]["active"])
        self.assertNotIn("impl-m1", st_after["workers"])
        self.assertIn("impl-m1", st_after["archived_workers"])
        self.assertTrue((art / "archive" / "M1" / "state-archive.json").is_file())
        self.assertTrue((art / "archive" / "M1" / "M1_summary.md").is_file())
        self.assertTrue((art / "archive" / "M1" / "reviews" / "T-01-r1.md").is_file())
        self.assertTrue((art / "HANDOFF.md").is_file())
        self.assertTrue((art / "PROGRESS.md").is_file())
        self.assertIn("Deliver wave-closed project.", (art / "HANDOFF.md").read_text(encoding="utf-8"))
        self.assertIn("## 1. Project Overview", (art / "PROGRESS.md").read_text(encoding="utf-8"))

        cat_after = json.loads(cat_path.read_text(encoding="utf-8"))
        self.assertEqual(cat_after["schema_version"], 4)
        self.assertIn("local_stats", cat_after["models"]["model-alpha"])
        self.assertEqual(
            cat_after["models"]["model-alpha"]["local_stats"]["tasks_done"], 1
        )
        rc_val, _, err_val = self.run_cli("validate")
        self.assertEqual(rc_val, 0, err_val)

    def test_view_rejects_task_and_milestone_together(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Build",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        for extra in ((), ("--json",)):
            rc, _, err = self.run_cli("view", "--task", "T-01", "--milestone", "M1", *extra)
            self.assertEqual(rc, 1)
            self.assertIn("cannot be used together", err)

    def test_v101_nonlinear_jit_hints_blocked_and_wave_boundary(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Dropped Wave", "--status", "dropped")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Core build",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "Follow-up",
            "--owner-worker", "impl-2", "--files", "src/b.py",
        )

        # 1. Trigger 1b fires on plain status="blocked" via CLI and direct emit_jit_hints
        rc_blk, out_blk, err_blk = self.run_cli("set-task-status", "--id", "T-01", "--status", "blocked")
        self.assertEqual(rc_blk, 0, err_blk)
        self.assertIn("Next: Task(s) T-01 hit a blocker; treat the plan as a hypothesis and replan", out_blk)

        # Precedence: needs_arch_challenge or awaiting_user_decision suppresses duplicate Trigger 1b for T-01
        st_chal = self.load_state()
        st_chal["tasks"]["T-01"]["needs_arch_challenge"] = True
        buf_chal = io.StringIO()
        hints_chal = pm_track.emit_jit_hints(st_chal, stream=buf_chal)
        self.assertTrue(any("Spawn a fresh read-only challenger for T-01" in h for h in hints_chal))
        self.assertFalse(any("treat the plan as a hypothesis" in h for h in hints_chal))

        st_esc = self.load_state()
        st_esc["tasks"]["T-01"]["awaiting_user_decision"] = True
        buf_esc = io.StringIO()
        hints_esc = pm_track.emit_jit_hints(st_esc, stream=buf_esc)
        self.assertTrue(any("challenger-verified requirement-vs-reality conflict" in h for h in hints_esc))
        self.assertFalse(any("treat the plan as a hypothesis" in h for h in hints_esc))

        # 2. Trigger 2b on plain close-milestone: emits for open M2 (ignoring dropped M3), omits when all closed
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "todo")[0], 0)
        self.complete_task("T-01", reviewer="ver-1")
        rc_cm1, out_cm1, err_cm1 = self.run_cli("close-milestone", "--id", "M1", "--seq", "10")
        self.assertEqual(rc_cm1, 0, err_cm1)
        self.assertIn("Next: Re-evaluate open milestone(s) M2 against findings from this wave", out_cm1)
        self.assertNotIn("M3", out_cm1)

        self.complete_task("T-02", reviewer="ver-2")
        rc_cm2, out_cm2, err_cm2 = self.run_cli("close-milestone", "--id", "M2", "--seq", "20")
        self.assertEqual(rc_cm2, 0, err_cm2)
        self.assertNotIn("Re-evaluate open milestone(s)", out_cm2)

        # 3. Trigger 2b on close-milestone --close-wave: JSON stdout stays clean, stderr carries Trigger 2b only while open milestones remain
        wave_art = self.root / "wave_jit_art"
        (wave_art / "logs").mkdir(parents=True)
        self.state_file = wave_art / "schedule.json"
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Dropped Wave", "--status", "dropped")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Wave 1 task",
            "--owner-worker", "impl-w1", "--files", "src/w1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "Wave 2 task",
            "--owner-worker", "impl-w2", "--files", "src/w2.py",
        )
        self.complete_task("T-01", reviewer="ver-w1")

        rc_cw1, out_cw1, err_cw1 = self.run_cli(
            "close-milestone", "--id", "M1", "--close-wave", "--artifact-dir", str(wave_art), "--seq", "10"
        )
        self.assertEqual(rc_cw1, 0, err_cw1)
        self.assertEqual(json.loads(out_cw1)["closed"], "M1")
        self.assertIn("Next: Re-evaluate open milestone(s) M2 against findings from this wave", err_cw1)
        self.assertNotIn("M3", err_cw1)

        self.complete_task("T-02", reviewer="ver-w2")
        rc_cw2, out_cw2, err_cw2 = self.run_cli(
            "close-milestone", "--id", "M2", "--close-wave", "--artifact-dir", str(wave_art), "--seq", "20"
        )
        self.assertEqual(rc_cw2, 0, err_cw2)
        self.assertEqual(json.loads(out_cw2)["closed"], "M2")
        self.assertNotIn("Re-evaluate open milestone(s)", err_cw2)

    def test_v102_handoff_open_issues_and_metrics_snapshot(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Measure perf",
            "--owner-worker", "impl-1", "--files", "src/perf.py",
        )
        # Register metrics covering min-only, max-only, range, and unrecorded
        self.assertEqual(self.run_cli("set-metric", "--name", "fps", "--min", "60", "--unit", "fps")[0], 0)
        self.assertEqual(self.run_cli("set-metric", "--name", "latency_ms", "--max", "20", "--unit", "ms")[0], 0)
        self.assertEqual(
            self.run_cli("set-metric", "--name", "band", "--min", "10", "--max", "20", "--unit", "u")[0], 0
        )
        self.assertEqual(self.run_cli("set-metric", "--name", "memory_mb", "--max", "512", "--unit", "MB")[0], 0)

        # Record passing active metric for fps (pass) and failing active metric for latency_ms (fail)
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--label", "bench-pass",
                "--metrics", json.dumps({"fps": 72.5}),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--label", "bench-fail",
                "--metrics", json.dumps({"latency_ms": 28}),
            )[0],
            1,
        )

        # Create archived schedule_slice.json and state-archive.json carrying archived metric measurements
        arch_m0 = self.state_file.parent / "archive" / "M0"
        arch_m0.mkdir(parents=True)
        (arch_m0 / "schedule_slice.json").write_text(
            json.dumps(
                {
                    "milestone": "M0",
                    "tasks": {
                        "T-00": {
                            "verifications": [
                                {
                                    "timestamp": "2026-01-01T00:00:00Z",
                                    "exit_code": 0,
                                    "log_sha256": "abc123",
                                    "metrics": {"band": 14, "fps": 50},
                                }
                            ]
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        # Unreadable/corrupt archive files (invalid JSON, non-UTF-8 bytes, null verifications) are safely ignored
        arch_bad = self.state_file.parent / "archive" / "M_BAD"
        arch_bad.mkdir(parents=True)
        (arch_bad / "state-archive.json").write_text("{corrupt json", encoding="utf-8")
        (arch_bad / "schedule_slice.json").write_bytes(b"\xff\xfe\x00invalid-utf8")
        arch_null = self.state_file.parent / "archive" / "M_NULL"
        arch_null.mkdir(parents=True)
        (arch_null / "state-archive.json").write_text(
            json.dumps({"milestone": "M_NULL", "tasks": {"T-NULL": {"verifications": None}}}),
            encoding="utf-8",
        )

        # Add open issues (blocking + non-blocking), closed issue, and dead_end
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "I-RISK", "--kind", "risk", "--blocking",
                "--title", "Memory | pressure risk", "--owner", "coordinator", "--scope", "runtime",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "I-ASM", "--kind", "assumption",
                "--title", "Linux kernel >= 6.1", "--owner", "impl-1", "--scope", "env",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "I-DEP", "--kind", "dependency", "--blocking",
                "--title", "Waiting on ABI freeze", "--owner", "coordinator", "--scope", "api",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "I-RES", "--kind", "issue",
                "--title", "Already fixed bug", "--owner", "impl-1", "--scope", "core",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("close-issue", "--id", "I-RES", "--resolution", "Fixed")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "DE-99", "--kind", "dead_end",
                "--title", "Avoid busy spin loop", "--owner", "impl-1", "--scope", "runtime",
            )[0],
            0,
        )

        handoff_path = self.root / "HANDOFF_V102.md"
        rc_h, _, err_h = self.run_cli("handoff", "--out", str(handoff_path))
        self.assertEqual(rc_h, 0, err_h)
        h_text = handoff_path.read_text(encoding="utf-8")
        self.assertNotIn("\x21", h_text)
        self.assertNotIn("\u2014", h_text)

        # Verify section order: Requirements -> Metrics Snapshot -> Active Tasks -> Open Issues -> Disproved Dead Ends
        idx_req = h_text.index("## Request Anchor and Requirements")
        idx_met = h_text.index("## Metrics Snapshot")
        idx_tsk = h_text.index("## Active, Blocked, and Pending Tasks")
        idx_iss = h_text.index("## Open Issues, Assumptions, and Risks")
        idx_de = h_text.index("## Disproved Dead Ends")
        self.assertTrue(idx_req < idx_met < idx_tsk < idx_iss < idx_de)

        # Verify Metrics Snapshot values, bounds, units, and pass/fail/unrecorded status
        sec_met = h_text[idx_met:idx_tsk]
        self.assertIn("| `band` | `[10, 20]` | 14 | u | `pass` |", sec_met)
        self.assertIn("| `fps` | `>= 60` | 72.5 | fps | `pass` |", sec_met)
        self.assertIn("| `latency_ms` | `<= 20` | 28 | ms | `fail` |", sec_met)
        self.assertIn("| `memory_mb` | `<= 512` | - | MB | `unrecorded` |", sec_met)

        # Verify Open Issues table: blocking sorted first (I-DEP, I-RISK before I-ASM); pipe escaped; closed/dead_end excluded
        sec_iss = h_text[idx_iss:idx_de]
        self.assertIn("| `I-DEP` | `dependency` | yes | `api` | Waiting on ABI freeze |", sec_iss)
        self.assertIn("| `I-RISK` | `risk` | yes | `runtime` | Memory \\| pressure risk |", sec_iss)
        self.assertIn("| `I-ASM` | `assumption` | no | `env` | Linux kernel >= 6.1 |", sec_iss)
        self.assertLess(sec_iss.index("I-DEP"), sec_iss.index("I-RISK"))
        self.assertLess(sec_iss.index("I-RISK"), sec_iss.index("I-ASM"))
        self.assertNotIn("I-RES", sec_iss)
        self.assertNotIn("DE-99", sec_iss)

        # Dead end remains exclusively under Disproved Dead Ends
        sec_de = h_text[idx_de:]
        self.assertIn("`DE-99`", sec_de)
        self.assertIn("Avoid busy spin loop", sec_de)

    def test_v110_handoff_artifact_dir_cost_section_critical_path_and_gc_preservation(self) -> None:
        from pm_track_lib.cost_telemetry import compute_weighted_critical_path

        # 1. Zero-cost schedule omits Cost, Rework, and Critical Path section
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli(
            "add-task", "--id", "T-Z", "--milestone", "M1", "--title", "Idle",
            "--owner-worker", "impl-z", "--files", "src/z.py",
        )
        ho_zero = self.root / "HANDOFF_ZERO.md"
        rc_z, _, err_z = self.run_cli("handoff", "--out", str(ho_zero))
        self.assertEqual(rc_z, 0, err_z)
        self.assertNotIn("## Cost, Rework, and Critical Path", ho_zero.read_text(encoding="utf-8"))
        self.assertEqual(compute_weighted_critical_path(self.load_state()), (0.0, []))

        # 2. Separate artifact_dir archive scan + cost section + weighted critical path
        state_dir = self.root / "state_sep"
        state_dir.mkdir()
        sep_art = self.root / "sep_artifacts"
        arch_m0 = sep_art / "archive" / "M0"
        arch_m0.mkdir(parents=True)
        self.state_file = state_dir / "schedule.json"
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Closed Wave", "--status", "closed")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Active Wave", "--active")
        self.run_cli("set-metric", "--name", "throughput", "--min", "100", "--unit", "ops/s")

        # Write archived metric + archived task cost into separate artifact_dir
        (arch_m0 / "state-archive.json").write_text(
            json.dumps(
                {
                    "milestone": "M0",
                    "tasks": {
                        "T-00": {
                            "id": "T-00",
                            "milestone": "M0",
                            "status": "done",
                            "verifications": [
                                {
                                    "timestamp": "2026-12-16T01:00:00Z",
                                    "exit_code": 0,
                                    "log_sha256": "a" * 64,
                                    "metrics": {"throughput": 140},
                                }
                            ],
                            "cost": {
                                "pass0": {
                                    "input_tokens": 5000, "cache_read_tokens": 5000,
                                    "output_tokens": 1000, "turns": 2, "tool_calls": 2,
                                    "verify_sec": 3.0,
                                },
                                "local_rework": {
                                    "input_tokens": 0, "cache_read_tokens": 0,
                                    "output_tokens": 0, "turns": 0, "tool_calls": 0,
                                    "verify_sec": 0.0,
                                },
                                "escaped_rework": {
                                    "input_tokens": 0, "cache_read_tokens": 0,
                                    "output_tokens": 0, "turns": 0, "tool_calls": 0,
                                    "verify_sec": 0.0,
                                },
                                "total": {
                                    "input_tokens": 5000, "cache_read_tokens": 5000,
                                    "output_tokens": 1000, "turns": 2, "tool_calls": 2,
                                    "verify_sec": 3.0,
                                },
                                "rework_token_ratio": 0.0,
                                "wall_span_sec": 12.0,
                                "initial_author_model": "model-a",
                                "review_by_model": {},
                            },
                        }
                    },
                    "workers": {},
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # Weighted diamond DAG on active tasks: T-1 (10s) -> T-2 (25s) -> T-4 (8s) vs T-1 -> T-3 (5s) -> T-4
        for tid, deps in (("T-1", ""), ("T-2", "T-1"), ("T-3", "T-1"), ("T-4", "T-2,T-3")):
            args_add = [
                "add-task", "--id", tid, "--milestone", "M1", "--title", f"Node {tid}",
                "--owner-worker", f"impl-{tid.lower()}", "--files", f"src/{tid.lower()}.py",
            ]
            if deps:
                args_add.extend(["--deps", deps])
            self.assertEqual(self.run_cli(*args_add)[0], 0)
        # Cancelled heavier branch must be excluded from critical path
        self.run_cli(
            "add-task", "--id", "T-CAN", "--milestone", "M1", "--title", "Cancelled heavy",
            "--owner-worker", "impl-can", "--files", "src/can.py", "--deps", "T-1",
        )
        self.assertEqual(
            self.run_cli("cancel-task", "--id", "T-CAN", "--reason", "dropped")[0], 0
        )

        st = self.load_state()
        cost_specs = {
            "T-1": (4000, 1000, 1000, 0, 0, 10.0, 2.0),
            "T-2": (6000, 2000, 2000, 3000, 1000, 25.0, 4.0),
            "T-3": (2000, 0, 500, 500, 200, 5.0, 1.0),
            "T-4": (3000, 1000, 500, 0, 0, 2.0, 8.0),
            "T-CAN": (1000, 0, 100, 0, 0, 999.0, 0.0),
        }
        for tid, (p0_in, p0_cr, p0_out, rw_in, rw_out, span, vsec) in cost_specs.items():
            tot_in = p0_in + rw_in
            tot_out = p0_out + rw_out
            ratio = round((rw_in + rw_out) / (tot_in + tot_out), 4) if (tot_in + tot_out) else 0.0
            st["tasks"][tid]["cost"] = {
                "pass0": {
                    "input_tokens": p0_in, "cache_read_tokens": p0_cr, "output_tokens": p0_out,
                    "turns": 1, "tool_calls": 1, "verify_sec": vsec,
                },
                "local_rework": {
                    "input_tokens": rw_in, "cache_read_tokens": 0, "output_tokens": rw_out,
                    "turns": 1 if rw_in else 0, "tool_calls": 0, "verify_sec": 0.0,
                },
                "escaped_rework": {
                    "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0,
                    "turns": 0, "tool_calls": 0, "verify_sec": 0.0,
                },
                "total": {
                    "input_tokens": tot_in, "cache_read_tokens": p0_cr, "output_tokens": tot_out,
                    "turns": 2 if rw_in else 1, "tool_calls": 1, "verify_sec": vsec,
                },
                "rework_token_ratio": ratio,
                "wall_span_sec": span,
                "initial_author_model": "model-a",
                "review_by_model": {},
            }
        st["tasks"]["T-2"]["rejection_rounds"] = 1
        st["milestones"]["M1"]["orchestration_overhead"] = {
            "input_tokens": 2000,
            "cache_read_tokens": 0,
            "output_tokens": 500,
            "turns": 3,
            "tool_calls": 2,
            "verify_sec": 0.0,
        }
        self.state_file.write_text(json.dumps(st, indent=2) + "\n", encoding="utf-8")

        cp_sec, cp_path = compute_weighted_critical_path(st)
        # T-1 (10.0) -> T-2 (25.0) -> T-4 (max(2.0, 8.0) = 8.0) = 43.0s
        self.assertEqual(cp_sec, 43.0)
        self.assertEqual(cp_path, ["T-1", "T-2", "T-4"])

        ho_sep = self.root / "HANDOFF_SEP.md"
        rc_h, _, err_h = self.run_cli(
            "handoff", "--out", str(ho_sep), "--artifact-dir", str(sep_art)
        )
        self.assertEqual(rc_h, 0, err_h)
        h_md = ho_sep.read_text(encoding="utf-8")
        self.assertIn("| `throughput` | `>= 100` | 140 | ops/s | `pass` |", h_md)
        self.assertIn("## Cost, Rework, and Critical Path", h_md)
        self.assertIn("T-1 -> T-2 -> T-4 (43.0s)", h_md)
        self.assertIn("`T-2` (4000 rework tokens", h_md)
        self.assertIn("Orchestration overhead token share:", h_md)
        self.assertNotIn("\x21", h_md)
        self.assertNotIn("\u2014", h_md)

        # 3. gc --archive-closed-milestones preserves task["cost"] on compacted tombstones
        gc_art = self.root / "gc_cost_art"
        (gc_art / "logs").mkdir(parents=True)
        self.state_file = gc_art / "schedule.json"
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Closed", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-gc", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-gc", "--workspace", "share", "--milestone", "M1",
        )
        self.run_cli(
            "add-worker", "--name", "ver-gc", "--parent", "coordinator", "--tier", "1",
            "--role", "verifier", "--model", "model-ver", "--workspace", "inherit", "--milestone", "M1",
        )
        self.run_cli(
            "add-task", "--id", "T-GC", "--milestone", "M1", "--title", "Compact me",
            "--owner-worker", "impl-gc", "--files", "src/gc.py",
        )
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        for lbl in ("v1", "v2"):
            self.assertEqual(
                self.run_cli(
                    "run-verify", "--task", "T-GC", "--cmd", pass_cmd,
                    "--log-dir", str(gc_art / "logs"), "--label", lbl,
                )[0],
                0,
            )
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-GC", "--reviewer", "ver-gc", "--result", "fail", "--round", "1")[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-GC", "--cmd", pass_cmd,
                "--log-dir", str(gc_art / "logs"), "--label", "v3",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-GC", "--reviewer", "ver-gc", "--round", "2", "--kill-worker")[0],
            0,
        )
        self.assertEqual(self.run_cli("kill-worker", "--name", "ver-gc")[0], 0)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "10")[0], 0)

        # Seed persisted task["cost"] before compaction and verify it survives worker pruning & trimming
        st_gc = self.load_state()
        st_gc["tasks"]["T-GC"]["cost"] = {
            "pass0": {
                "input_tokens": 9000, "cache_read_tokens": 1000, "output_tokens": 1500,
                "turns": 3, "tool_calls": 4, "verify_sec": 2.5,
            },
            "local_rework": {
                "input_tokens": 3000, "cache_read_tokens": 500, "output_tokens": 500,
                "turns": 1, "tool_calls": 1, "verify_sec": 1.2,
            },
            "escaped_rework": {
                "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0,
                "turns": 0, "tool_calls": 0, "verify_sec": 0.0,
            },
            "total": {
                "input_tokens": 12000, "cache_read_tokens": 1500, "output_tokens": 2000,
                "turns": 4, "tool_calls": 5, "verify_sec": 3.7,
            },
            "rework_token_ratio": 0.25,
            "wall_span_sec": 45.0,
            "initial_author_model": "model-gc",
            "review_by_model": {"model-ver": {"input_tokens": 1000, "cache_read_tokens": 0, "output_tokens": 200}},
        }
        self.state_file.write_text(json.dumps(st_gc, indent=2) + "\n", encoding="utf-8")

        rc_gc, _, err_gc = self.run_cli(
            "gc", "--artifact-dir", str(gc_art), "--archive-closed-milestones"
        )
        self.assertEqual(rc_gc, 0, err_gc)
        st_after = self.load_state()
        self.assertNotIn("impl-gc", st_after["workers"])
        self.assertIn("cost", st_after["tasks"]["T-GC"])
        self.assertEqual(st_after["tasks"]["T-GC"]["cost"]["total"]["input_tokens"], 12000)
        self.assertEqual(st_after["tasks"]["T-GC"]["cost"]["total"]["turns"], 4)
        self.assertEqual(st_after["tasks"]["T-GC"]["cost"]["total"]["verify_sec"], 3.7)
        arch_gc = json.loads((gc_art / "archive" / "M1" / "state-archive.json").read_text(encoding="utf-8"))
        self.assertEqual(arch_gc["tasks"]["T-GC"]["cost"]["total"]["input_tokens"], 12000)
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_v110_f4_fresh_cp_chunked_kb_and_retro_handoff(self) -> None:
        """Verify F4 live critical path override, chunked _resolve_transcript_kb, and retroactive handoff backfill."""
        from pm_track_lib.gc_archive import render_handoff_markdown
        from pm_track_lib.validation import _resolve_transcript_kb

        # 1. Chunked _resolve_transcript_kb sums *.jsonl chunks accurately and blocks traversal
        kb_root = self.root / "kb_chunks"
        cdir = kb_root / "conv-kb-1" / ".system_generated" / "logs" / "chunks" / "transcript"
        cdir.mkdir(parents=True)
        (cdir / "00000000.jsonl").write_bytes(b"a" * 1024)
        (cdir / "00000001.jsonl").write_bytes(b"b" * 512)
        self.assertEqual(_resolve_transcript_kb("conv-kb-1", transcript_dir=kb_root), 1.5)
        self.assertIsNone(_resolve_transcript_kb("../conv-kb-1", transcript_dir=kb_root))

        # 2. F4: render_handoff_markdown uses fresh live wall_span_sec over stale persisted task["cost"]
        f4_brain = self.root / "f4_brain"
        f4_coord = f4_brain / "33333333-3333-3333-3333-333333333333"
        f4_proj = f4_coord / "proj"
        f4_proj.mkdir(parents=True)
        (f4_coord / ".system_generated" / "swarm").mkdir(parents=True)
        (f4_coord / ".system_generated" / "swarm" / "members.json").write_text(
            json.dumps(
                {
                    "title": "F4",
                    "members": {
                        "imp-f4": {"conversation_id": "conv-f4-1", "applied_model": "m1", "role": "worker"},
                    },
                }
            ),
            encoding="utf-8",
        )
        f4_cdir = f4_brain / "conv-f4-1" / ".system_generated" / "logs" / "chunks" / "transcript"
        f4_cdir.mkdir(parents=True)
        f4_lines = (
            json.dumps(
                {
                    "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T01:00:00Z", "input_tokens": 100, "output_tokens": 20,
                }
            )
            + "\n"
            + json.dumps(
                {
                    "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T01:02:00Z", "input_tokens": 200, "output_tokens": 40,
                }
            )
            + "\n"
        ).encode("utf-8")
        (f4_cdir / "00000000.jsonl").write_bytes(f4_lines[:90])
        (f4_cdir / "00000001.jsonl").write_bytes(f4_lines[90:])

        f4_sched = f4_proj / "schedule.json"
        f4_state = {
            "schema_version": 4,
            "project": "F4Test",
            "depth": 1,
            "milestones": {"M1": {"id": "M1", "title": "W1", "status": "active", "active": True}},
            "workers": {"imp-f4": {"role": "implementer", "model": "m1", "status": "active", "milestone": "M1"}},
            "tasks": {
                "T1": {
                    "id": "T1", "milestone": "M1", "status": "done", "owner_worker": "imp-f4", "deps": [],
                    "cost": {
                        "pass0": {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20, "turns": 1, "tool_calls": 0, "verify_sec": 0.0},
                        "local_rework": {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "turns": 0, "tool_calls": 0, "verify_sec": 0.0},
                        "escaped_rework": {"input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0, "turns": 0, "tool_calls": 0, "verify_sec": 0.0},
                        "total": {"input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 20, "turns": 1, "tool_calls": 0, "verify_sec": 0.0},
                        "rework_token_ratio": 0.0,
                        "wall_span_sec": 5.0,
                        "initial_author_model": "m1",
                        "review_by_model": {},
                    },
                }
            },
            "replan_log": [],
        }
        f4_sched.write_text(json.dumps(f4_state, indent=2) + "\n", encoding="utf-8")

        md_direct = render_handoff_markdown(f4_state, f4_sched)
        self.assertIn("T1 (120.0s)", md_direct)
        self.assertNotIn("T1 (5.0s)", md_direct)

        # 3. Retroactive handoff CLI backfills schedule.json (conversation_id + fresh cost) and renders HANDOFF.md
        self.state_file = f4_sched
        ho_out = f4_proj / "HANDOFF.md"
        rc_ho, _, err_ho = self.run_cli("handoff", "--out", str(ho_out))
        self.assertEqual(rc_ho, 0, err_ho)
        self.assertIn("T1 (120.0s)", ho_out.read_text(encoding="utf-8"))
        st_saved = self.load_state()
        self.assertEqual(st_saved["workers"]["imp-f4"]["conversation_id"], "conv-f4-1")
        self.assertEqual(st_saved["tasks"]["T1"]["cost"]["wall_span_sec"], 120.0)
        self.assertEqual(st_saved["tasks"]["T1"]["cost"]["total"]["input_tokens"], 300)


if __name__ == "__main__":
    unittest.main()
