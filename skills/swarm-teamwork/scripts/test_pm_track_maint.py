#!/usr/bin/env python3
"""Rendering, GC, model stats, switch-model, cooldown, and quota tests for pm_track.py."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pm_track  # noqa: E402
from test_pm_track import PMTrackTestBase  # noqa: E402


def _v2_catalog_entry(
    display_name: str,
    *,
    vendor: str = "other",
    supports_vision: bool | None = None,
    **extra: object,
) -> dict:
    entry: dict = {
        "display_name": display_name,
        "vendor": vendor,
        "supports_vision": supports_vision,
        "dimensions": {
            "planning_and_precision": "standard",
            "agentic_coding": "standard",
            "critique_discipline": "standard",
            "long_context_recall": "standard",
        },
    }
    entry.update(extra)
    return entry


class TestPMTrackMaint(PMTrackTestBase):
    """Tests for render, format_md_code, gc, model-stats, switch-model, cooldowns, and quota."""

    def test_set_seq_and_render_progress_markdown(self) -> None:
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
            "--owner-worker", "impl-core", "--files", "src/parser.py", "--wave", "active",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Build CLI",
            "--owner-worker", "impl-core", "--files", "src/cli.py", "--deps", "T-01", "--wave", "active",
        )
        self.run_cli(
            "add-issue", "--id", "R-01", "--kind", "dependency", "--severity", "medium",
            "--title", "Confirm CLI exit codes", "--owner", "orch-m1", "--milestone", "M1",
        )
        self.assertEqual(self.run_cli("set-seq", "--seq", "10")[0], 0)

        # Complete T-01
        pass_cmd = f'"{sys.executable}" -c "print(\'parser-ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-core", "--result", "pass",
                "--review-file", "reviews/T-01-r1.md",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0)
        self.assertEqual(self.run_cli("set-seq", "--seq", "24")[0], 0)
        self.assertEqual(self.run_cli("validate")[0], 0)

        r_code, _, r_err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(r_code, 0, r_err)
        md = self.progress_file.read_text(encoding="utf-8")

        # Check all 7 required sections and content
        self.assertIn("Interface Stubs First", md)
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
        self.assertIn("| Task | Milestone | Complexity | Kind | Status | Owner | Blocks | Depth | Last Verify (s) | Rejections | Dependencies |", md)
        self.assertIn("orch-m1", md)
        self.assertIn("impl-core", md)
        self.assertIn("R-01", md)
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
            self.run_cli("set-profile", "--profile", "Lean Iterative", "--reason", "Reduced scope")[0],
            0,
        )
        self.assertEqual(self.run_cli("set-seq", "--seq", "42")[0], 0)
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
        self.assertIn("`set-profile`", sec8)
        self.assertIn("Interface Stubs First -> Lean Iterative", sec8)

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
        (art / "reviews" / "T-05-r1.md").write_text("r1-sup", encoding="utf-8")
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
        pass_cmd = f'"{sys.executable}" -c "print(\'m3-ok\')"'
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

        # All 8 section headings match schema_version 2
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
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1", "--role", role,
                    "--model", model, "--workspace", "share",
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
                    "add-task", "--id", tid, "--milestone", "M1", "--title", f"Task {tid}",
                    "--owner-worker", owner, "--files", fname,
                )[0],
                0,
            )

        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(1)"'

        # T-01 (model-alpha): first-pass done (1 pass verify, 0 fail reviews)
        self.complete_task("T-01", reviewer="crit-1")

        # T-02 (model-alpha): 1 fail verify + 1 pass verify, 1 fail review + 1 pass review -> done (not first-pass)
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", fail_cmd, "--log-dir", str(self.log_dir),
                "--label", "v1",
            )[0],
            1,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-02", "--reviewer", "crit-1", "--result", "fail", "--round", "1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "v2",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-02", "--reviewer", "crit-1", "--result", "pass", "--round", "2",
            )[0],
            0,
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-02", "--status", "done")[0], 0)

        # T-03 (model-alpha): in_progress with 1 failed verification
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-03", "--cmd", fail_cmd, "--log-dir", str(self.log_dir),
                "--label", "v1",
            )[0],
            1,
        )

        # T-04 (model-beta): 2 consecutive rejection rounds, not done
        for r in (1, 2):
            self.assertEqual(
                self.run_cli(
                    "record-review", "--task", "T-04", "--reviewer", "crit-1", "--result", "fail",
                    "--round", str(r),
                )[0],
                0,
            )

        # T-05 (model-unlisted): first-pass done
        self.complete_task("T-05", reviewer="crit-1")

        # 1. JSON output without catalog
        c_json, out_json, err_json = self.run_cli("model-stats")
        self.assertEqual(c_json, 0, err_json)
        data = json.loads(out_json)
        models = data["models"]
        self.assertEqual(data["unassigned_todo_tasks"], 0)
        core_stats = lambda m: {k: models[m][k] for k in pm_track.MODEL_STAT_KEYS}
        self.assertEqual(
            core_stats("model-alpha"),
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
            core_stats("model-beta"),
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
            core_stats("model-unlisted"),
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
            core_stats("model-verifier"),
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
            "schema_version": 2,
            "models": {
                "model-alpha": _v2_catalog_entry("Alpha Coding", strengths=["Fast refactors"]),
                "model-beta": _v2_catalog_entry("Beta Reasoning"),
                "model-untouched": _v2_catalog_entry("Unused Model"),
            },
        }
        catalog_path.write_text(json.dumps(initial_catalog, indent=2), encoding="utf-8")

        c_cat, out_cat, err_cat = self.run_cli("model-stats", "--catalog", str(catalog_path), file_after=True)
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

    def test_switch_model_command_and_guards(self) -> None:
        self.init_default(depth=1)
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-a", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "model-v1", "--workspace", "share",
            )[0],
            0,
        )

        # Reject missing worker, empty model, empty reason
        self.assertNotEqual(
            self.run_cli("switch-model", "--name", "ghost", "--model", "model-v2", "--reason", "quota")[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli("switch-model", "--name", "impl-a", "--model", "   ", "--reason", "quota")[0],
            0,
        )
        self.assertNotEqual(
            self.run_cli("switch-model", "--name", "impl-a", "--model", "model-v2", "--reason", "  ")[0],
            0,
        )

        # Switch twice and verify history + replan_log
        c1, _, e1 = self.run_cli(
            "switch-model", "--name", "impl-a", "--model", "model-v2", "--reason", "vendor quota exhaustion",
        )
        self.assertEqual(c1, 0, e1)
        c2, _, e2 = self.run_cli(
            "switch-model", "--name", "impl-a", "--model", "model-v3", "--reason", "faster turnaround",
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
            "switch-model", "--name", "impl-a", "--model", "model-v4", "--reason", "should fail",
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
            "vendor-cooldown", "--vendor", "Anthropic", "--until", "2026-12-12T06:00:00Z",
            "--reason", "rate limit hit",
        )
        self.assertEqual(c1, 0, e1)
        c2, _, e2 = self.run_cli("vendor-cooldown", "--vendor", "OpenAI", "--until", "30m")
        self.assertEqual(c2, 0, e2)

        state = self.load_state()
        self.assertIn("anthropic", state["vendor_cooldowns"])
        self.assertIn("openai", state["vendor_cooldowns"])
        self.assertEqual(state["vendor_cooldowns"]["anthropic"]["until"], "2026-12-12T06:00:00Z")
        self.assertEqual(state["vendor_cooldowns"]["anthropic"]["reason"], "rate limit hit")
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
        self.assertEqual(self.run_cli("vendor-cooldown", "--vendor", "ANTHROPIC", "--clear")[0], 0)
        self.assertEqual(self.run_cli("vendor-cooldown", "--vendor", "openai", "--clear")[0], 0)
        self.assertEqual(self.load_state()["vendor_cooldowns"], {})
        r2, _, r2_err = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(r2, 0, r2_err)
        md_after = self.progress_file.read_text(encoding="utf-8")
        self.assertNotIn("### Active Vendor Cooldowns", md_after)

    def test_model_stats_multi_project_local_observed_verifiers_and_unassigned_todo(
        self,
    ) -> None:
        # Project A schedule
        sched_a = self.root / "project_a.json"
        self.state_file = sched_a
        self.assertEqual(
            self.run_cli("init", "--project", "ProjectA", "--profile", "Focused", "--depth", "1")[0],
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
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1", "--role", role,
                    "--model", model, "--workspace", "share",
                )[0],
                0,
            )

        # Tasks: T-01 done (model-verified), T-02 done (model-unverified), T-03 todo with idle worker,
        # T-04 todo unassigned (owner not in workers), T-05 todo empty owner
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "One", "--owner-worker", "impl-a",
            "--files", "a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Two", "--owner-worker", "impl-b",
            "--files", "b.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Idle", "--owner-worker", "impl-idle",
            "--files", "c.py",
        )
        self.run_cli(
            "add-task", "--id", "T-04", "--milestone", "M1", "--title", "FutureUnassigned",
            "--owner-worker", "not-spawned-yet", "--files", "d.py",
        )
        self.run_cli(
            "add-task", "--id", "T-05", "--milestone", "M1", "--title", "FutureBlank", "--owner-worker", "",
            "--files", "e.py",
        )

        # Complete T-01 with 1 fail + 1 pass review by crit-a; complete T-02 first-pass by crit-a
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-a", "--result", "fail", "--round", "1",
            )[0],
            0,
        )
        self.complete_task("T-01", reviewer="crit-a")
        self.complete_task("T-02", reviewer="crit-a")

        # Schema v2 catalog with prior project local_stats on model-verified + various variant_evidence states
        catalog_path = self.root / "catalog.json"
        catalog_data = {
            "schema_version": 2,
            "models": {
                "model-verified": _v2_catalog_entry(
                    "Verified Model",
                    variant_evidence="variant_verified",
                    local_stats={
                        "tasks_total": 5,
                        "tasks_done": 4,
                        "first_pass_done": 3,
                        "total_rejection_rounds": 2,
                        "verify_runs": 6,
                        "verify_failures": 1,
                        "reviews_total": 0,
                        "reviews_rejected": 0,
                        "by_project": {
                            "PriorProject": {
                                "tasks_total": 5,
                                "tasks_done": 4,
                                "first_pass_done": 3,
                                "total_rejection_rounds": 2,
                                "verify_runs": 6,
                                "verify_failures": 1,
                                "reviews_total": 0,
                                "reviews_rejected": 0,
                                "updated_at": "2026-01-01T00:00:00Z",
                            }
                        },
                        "updated_at": "2026-01-01T00:00:00Z",
                    },
                ),
                "model-unverified": _v2_catalog_entry(
                    "Unverified Model", variant_evidence="unverified"
                ),
                "model-inferred": _v2_catalog_entry(
                    "Inferred Verifier", variant_evidence="inferred_from_family"
                ),
                "model-no-activity": _v2_catalog_entry(
                    "Idle Model", variant_evidence="unverified"
                ),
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

        # Second merge for ProjectA must be idempotent (no double-counting)
        c1b, _, err1b = self.run_cli("model-stats", "--catalog", str(catalog_path))
        self.assertEqual(c1b, 0, err1b)

        cat_after_a = json.loads(catalog_path.read_text(encoding="utf-8"))
        mv = cat_after_a["models"]["model-verified"]
        # variant_verified must NOT be downgraded
        self.assertEqual(mv["variant_evidence"], "variant_verified")
        # PriorProject preserved and summed with ProjectA
        self.assertIn("PriorProject", mv["local_stats"]["by_project"])
        self.assertIn("ProjectA", mv["local_stats"]["by_project"])
        self.assertEqual(mv["local_stats"]["tasks_total"], 6)
        self.assertEqual(mv["local_stats"]["tasks_done"], 5)
        self.assertEqual(mv["local_stats"]["verify_runs"], 7)

        # unverified + inferred_from_family with observed activity upgrade to local_observed
        self.assertEqual(cat_after_a["models"]["model-unverified"]["variant_evidence"], "local_observed")
        self.assertEqual(cat_after_a["models"]["model-inferred"]["variant_evidence"], "local_observed")
        # model-no-activity has 0 tasks_done, 0 verify_runs, 0 reviews_total -> stays unverified
        self.assertEqual(cat_after_a["models"]["model-no-activity"]["variant_evidence"], "unverified")

        # Project B schedule merges additively without overwriting ProjectA or PriorProject
        sched_b = self.root / "project_b.json"
        self.state_file = sched_b
        self.assertEqual(
            self.run_cli("init", "--project", "ProjectB", "--profile", "Focused", "--depth", "1")[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-b2", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-verified", "--workspace", "share",
        )
        self.run_cli(
            "add-worker", "--name", "crit-b2", "--parent", "coordinator", "--tier", "1", "--role", "verifier",
            "--model", "model-inferred", "--workspace", "inherit",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "B task", "--owner-worker", "impl-b2",
            "--files", "b2.py",
        )
        self.complete_task("T-01", reviewer="crit-b2")

        c2, _, err2 = self.run_cli("model-stats", "--catalog", str(catalog_path))
        self.assertEqual(c2, 0, err2)
        cat_after_b = json.loads(catalog_path.read_text(encoding="utf-8"))
        mv_b = cat_after_b["models"]["model-verified"]["local_stats"]
        self.assertEqual(set(mv_b["by_project"].keys()), {"PriorProject", "ProjectA", "ProjectB"})
        # 5 (PriorProject) + 1 (ProjectA) + 1 (ProjectB) = 7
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
        self.assertIn('T_01["T-01: Core Engine (100%, coupled, blocks 0)"]', flow_block)
        self.assertIn('T_02["T-02: Side Docs (0%, coupled, blocks 0)"]', flow_block)
        for block in mermaid_blocks:
            self.assertNotIn("classDef", block)
            self.assertNotIn("style ", block)
            self.assertNotRegex(block, r"#[0-9a-fA-F]{3,6}")
            self.assertNotRegex(block, r"<[^>]+>")

    def test_model_stats_switch_model_inactive_filtering_and_project_disambiguation(self) -> None:
        sched_a = self.root / "dir_a" / "schedule.json"
        self.state_file = sched_a
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1", "--role", "implementer",
            "--model", "model-v1", "--workspace", "share",
        )
        self.run_cli(
            "add-worker", "--name", "crit-1", "--parent", "coordinator", "--tier", "1", "--role", "verifier",
            "--model", "rev-v1", "--workspace", "inherit",
        )
        for tid, fpath in (
            ("T-01", "src/a.py"),
            ("T-02", "src/b.py"),
            ("T-03", "src/c.py"),
        ):
            self.run_cli(
                "add-task", "--id", tid, "--milestone", "M1", "--title", f"Task {tid}",
                "--owner-worker", "impl-1", "--files", fpath,
            )

        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -c "import sys; sys.exit(1)"'

        # T-01: verify fails on model-v1, review fails on rev-v1 -> switch both -> pass verify on model-v2, pass review on rev-v2 -> done
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", fail_cmd, "--log-dir", str(self.log_dir),
                "--label", "r1",
            )[0],
            1,
        )
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-01", "--reviewer", "crit-1", "--result", "fail")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("switch-model", "--name", "impl-1", "--model", "model-v2", "--reason", "quota")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("switch-model", "--name", "crit-1", "--model", "rev-v2", "--reason", "quota")[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--label", "r2",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-01", "--reviewer", "crit-1", "--result", "pass")[0],
            0,
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "done")[0], 0)

        # T-02: unworked inactive task -> must be skipped
        self.assertEqual(
            self.run_cli("cancel-task", "--id", "T-02", "--status", "cancelled", "--reason", "unused")[0],
            0,
        )

        # T-03: worked inactive task (has 1 failed verify on model-v2) -> must still be counted
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-03", "--cmd", fail_cmd, "--log-dir", str(self.log_dir),
                "--label", "r1",
            )[0],
            1,
        )
        self.assertEqual(
            self.run_cli(
                "cancel-task", "--id", "T-03", "--status", "replaced", "--replaced-by", "T-01",
                "--reason", "merged",
            )[0],
            0,
        )

        c_ms, out_ms, err_ms = self.run_cli("model-stats")
        self.assertEqual(c_ms, 0, err_ms)
        models = json.loads(out_ms)["models"]
        # model-v1 gets the failed verify run before switch; model-v2 gets T-01 + worked inactive T-03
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

        # Catalog disambiguation for two different schedule.json paths with the same --project "DemoApp"
        catalog_path = self.root / "catalog.json"
        catalog_path.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "models": {"model-v2": _v2_catalog_entry("V2", variant_evidence="unverified")},
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        self.assertEqual(self.run_cli("model-stats", "--catalog", str(catalog_path))[0], 0)

        # Second schedule in dir_b also named DemoApp
        sched_b = self.root / "dir_b" / "schedule.json"
        self.state_file = sched_b
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-b", "--parent", "coordinator", "--tier", "1", "--role", "implementer",
            "--model", "model-v2", "--workspace", "share",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Second project task",
            "--owner-worker", "impl-b", "--files", "src/x.py",
        )
        self.complete_task("T-01")

        self.assertEqual(self.run_cli("model-stats", "--catalog", str(catalog_path))[0], 0)
        # Re-merge dir_b to verify idempotency
        self.assertEqual(self.run_cli("model-stats", "--catalog", str(catalog_path))[0], 0)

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
        self.assertEqual(pm_track.parse_cooldown_expiry("2h30m", now_dt=base_dt), "2026-12-14T02:30:00Z")
        self.assertEqual(pm_track.parse_cooldown_expiry("152h43m6s", now_dt=base_dt), "2026-12-20T08:43:06Z")
        self.assertEqual(pm_track.parse_cooldown_expiry("2099-01-01T00:00:00Z"), "2099-01-01T00:00:00Z")
        self.assertTrue(
            pm_track.is_cooldown_active({"until": "2099-01-01T00:00:00Z"}, now_iso="2026-12-14T00:00:00Z")
        )
        self.assertFalse(
            pm_track.is_cooldown_active({"until": "2020-01-01T00:00:00Z"}, now_iso="2026-12-14T00:00:00Z")
        )

        self.init_default(depth=1)
        self.assertEqual(
            self.run_cli(
                "vendor-cooldown", "--vendor", "anthropic", "--until", "2099-01-01T00:00:00Z",
                "--reason", "quota depleted",
            )[0],
            0,
        )
        guards_file = Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"])
        self.assertTrue(guards_file.exists())

        # add-worker blocked for anthropic model unless --force
        c_blk, _, e_blk = self.run_cli(
            "add-worker", "--name", "impl-c", "--parent", "coordinator", "--tier", "1", "--role", "implementer",
            "--model", "claude-sonnet-4-6", "--workspace", "share",
        )
        self.assertNotEqual(c_blk, 0)
        self.assertIn("cooldown", e_blk.lower())

        # Adding non-cooled-down vendor works
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-g", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "gemini-3.1-pro-high", "--workspace", "share",
            )[0],
            0,
        )

        # switch-model rejects no-op and rejects cooled-down vendor unless --force
        c_noop, _, e_noop = self.run_cli(
            "switch-model", "--name", "impl-g", "--model", "gemini-3.1-pro-high", "--reason", "same",
        )
        self.assertNotEqual(c_noop, 0)
        self.assertIn("already using", e_noop.lower())

        c_sw_blk, _, _ = self.run_cli(
            "switch-model", "--name", "impl-g", "--model", "claude-opus-4-6", "--reason", "try blocked",
        )
        self.assertNotEqual(c_sw_blk, 0)
        self.assertEqual(
            self.run_cli(
                "switch-model", "--name", "impl-g", "--model", "claude-opus-4-6", "--reason", "forced override",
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
        c_q1, out_q1, e_q1 = self.run_cli("check-quota", "--models-json", json.dumps(models_payload))
        self.assertEqual(c_q1, 0, e_q1)
        q1 = json.loads(out_q1)
        self.assertTrue(q1["all_vendors_exhausted"])
        self.assertIsNotNone(q1["paused_until"])
        self.assertIsNotNone(q1["sleep_seconds"])
        state = self.load_state()
        # Anthropic kept its later 2099 expiry (never shortened)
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
        self.assertEqual(self.run_cli("vendor-cooldown", "--vendor", "google", "--clear")[0], 0)
        c_q2, out_q2, e_q2 = self.run_cli("check-quota", "--models-json", str(models_file), "--clear-recovered")
        self.assertEqual(c_q2, 0, e_q2)
        q2 = json.loads(out_q2)
        self.assertFalse(q2["all_vendors_exhausted"])
        self.assertIn("legacy", q2["cleared_vendors"])
        self.assertNotIn("anthropic", q2["cleared_vendors"])
        self.assertIsNone(q2["paused_until"])
        self.assertNotIn("paused_until", self.load_state())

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

        # Set seq=10, then verify decreasing seq is rejected across set-seq, close-milestone, complete-task, gc
        self.assertEqual(self.run_cli("set-seq", "--seq", "10")[0], 0)
        self.assertEqual(self.run_cli("set-seq", "--seq", "10")[0], 0)
        self.assertEqual(len(self.load_state()["completion_history"]), 1)

        self.assertNotEqual(self.run_cli("set-seq", "--seq", "9")[0], 0)
        self.assertNotEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "5")[0], 0)
        art = self.root / "art"
        art.mkdir()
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
        c2, out2, e2 = self.run_cli("gc", "--artifact-dir", str(art), "--archive-closed-milestones")
        self.assertEqual(c2, 0, e2)
        p2 = json.loads(out2)
        self.assertEqual(p2["removed"], [])
        self.assertEqual(p2["archived"], [])
        self.assertEqual(p2["docs_compacted"], [])
        self.assertEqual(len(self.load_state()["replan_log"]), replan_len_before)


if __name__ == "__main__":
    unittest.main()
