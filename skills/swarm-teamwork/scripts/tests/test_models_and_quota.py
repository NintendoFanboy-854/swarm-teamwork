#!/usr/bin/env python3
"""Unit tests for model stats, model switching, catalog sync, vendor cooldowns, and quota checks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import pm_track  # noqa: E402
import pm_track_lib  # noqa: E402
from tests.helpers import MockCatalogServer, PMTrackTestBase, v3_catalog_entry  # noqa: E402


class TestModelsAndQuota(PMTrackTestBase):
    """Tests for model-stats, switch-model, sync-models, vendor-cooldown, and check-quota."""

    def test_model_stats_json_markdown_and_catalog_merge(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        workers_spec = [
            ("impl-a1", "implementer", "model-alpha"),
            ("impl-a2", "implementer", "model-alpha"),
            ("impl-b1", "implementer", "model-beta"),
            ("impl-u1", "implementer", "model-unlisted"),
            ("crit-t1", "verifier", "model-verifier"),
            ("crit-t2", "verifier", "model-verifier"),
            ("crit-t4", "verifier", "model-verifier"),
            ("crit-t5", "verifier", "model-verifier"),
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

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'

        # T-01 (model-alpha): first-pass done (1 pass verify, 0 fail reviews)
        self.complete_task("T-01", reviewer="crit-t1")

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
                "record-review", "--task", "T-02", "--reviewer", "crit-t2", "--result", "fail", "--round", "1",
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
                "record-review", "--task", "T-02", "--reviewer", "crit-t2", "--result", "pass", "--round", "2",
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
                    "record-review", "--task", "T-04", "--reviewer", "crit-t4", "--result", "fail",
                    "--round", str(r),
                )[0],
                0,
            )

        # T-05 (model-unlisted): first-pass done
        self.complete_task("T-05", reviewer="crit-t5")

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
            "schema_version": 4,
            "models": {
                "model-alpha": v3_catalog_entry("Alpha Coding", strengths=["Fast refactors"]),
                "model-beta": v3_catalog_entry("Beta Reasoning"),
                "model-untouched": v3_catalog_entry("Unused Model"),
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
            self.run_cli("init", "--project", "ProjectA", "--depth", "1")[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        for wname, role, model in (
            ("impl-a", "implementer", "model-verified"),
            ("impl-b", "implementer", "model-unverified"),
            ("impl-idle", "implementer", "model-no-activity"),
            ("crit-a1", "verifier", "model-inferred"),
            ("crit-a2", "verifier", "model-inferred"),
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

        # Complete T-01 with 1 fail + 1 pass review by crit-a1; complete T-02 first-pass by crit-a2
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", "T-01", "--reviewer", "crit-a1", "--result", "fail", "--round", "1",
            )[0],
            0,
        )
        self.complete_task("T-01", reviewer="crit-a1")
        self.complete_task("T-02", reviewer="crit-a2")

        # Schema v4 catalog with prior project local_stats on model-verified + various variant_evidence states
        catalog_path = self.root / "catalog.json"
        catalog_data = {
            "schema_version": 4,
            "models": {
                "model-verified": v3_catalog_entry(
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
                "model-unverified": v3_catalog_entry(
                    "Unverified Model", variant_evidence="unverified"
                ),
                "model-inferred": v3_catalog_entry(
                    "Inferred Verifier", variant_evidence="inferred_from_family"
                ),
                "model-no-activity": v3_catalog_entry(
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
            self.run_cli("init", "--project", "ProjectB", "--depth", "1")[0],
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

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'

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
                    "schema_version": 4,
                    "models": {"model-v2": v3_catalog_entry("V2", variant_evidence="unverified")},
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

    def test_sync_models_openrouter_litellm_and_offline(self) -> None:
        now = datetime.now(timezone.utc)
        fresh_iso = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stale_iso = (now - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
        catalog_path = self.root / "model-catalog.json"
        default_dims = {
            "planning_and_precision": "unknown",
            "agentic_coding": "unknown",
            "critique_discipline": "unknown",
        }
        catalog_path.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "models": {
                        "locked-model": {
                            "vendor": "openai",
                            "user_confirmed": True,
                            "pricing_note": "custom",
                            "supports_vision": True,
                            "dimensions": dict(default_dims),
                            "synced_at": stale_iso,
                        },
                        "fresh-model": {
                            "vendor": "google",
                            "pricing_note": "fresh",
                            "supports_vision": True,
                            "dimensions": dict(default_dims),
                            "synced_at": fresh_iso,
                        },
                        "Claude Sonnet 5.5": {
                            "vendor": "anthropic",
                            "supports_vision": True,
                            "synced_at": stale_iso,
                            "dimensions": {
                                **default_dims,
                                "critique_discipline": "strong",
                            },
                        },
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        openrouter_payload = {
            "data": [
                {
                    "id": "google/gemini-4-carbon",
                    "name": "Gemini 4 Carbon",
                    "context_length": 1000000,
                    "pricing": {"prompt": "0.000002", "completion": "0.000010"},
                    "architecture": {"input_modalities": ["text", "image"]},
                },
                {
                    "id": "anthropic/claude-sonnet-5.5",
                    "name": "Claude Sonnet 5.5",
                    "context_length": 200000,
                    "pricing": {"prompt": "0.000003", "completion": "0.000015"},
                    "architecture": {"modality": "text+image->text"},
                },
            ]
        }
        litellm_payload = {
            "deepseek/deepseek-reasoner": {
                "litellm_provider": "deepseek",
                "max_input_tokens": 128000,
                "input_cost_per_token": 0.0000005,
                "output_cost_per_token": 0.000002,
                "supports_vision": False,
            }
        }
        models_input = json.dumps(
            [
                "locked-model",
                "fresh-model",
                "orchestrator-auto",
                "Gemini 4 Carbon-high",
                "Claude Sonnet 5.5",
                "deepseek-reasoner-medium",
                "unknown-custom-99",
            ]
        )

        with MockCatalogServer(
            {"/or": (200, openrouter_payload), "/ll": (200, litellm_payload)}
        ) as base_url:
            rc, out, err = self.run_cli(
                "sync-models", "--models-json", models_input,
                "--catalog", str(catalog_path),
                "--api-url", f"{base_url}/or",
                "--litellm-url", f"{base_url}/ll",
            )
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertIn("locked-model", res["skipped_user_confirmed"])
        self.assertIn("fresh-model", res["skipped_fresh"])
        self.assertIn("orchestrator-auto", res["composite"])
        self.assertIn("unknown-custom-99", res["unmatched"])

        saved = json.loads(catalog_path.read_text(encoding="utf-8"))["models"]
        self.assertEqual(saved["locked-model"]["pricing_note"], "custom")
        self.assertEqual(saved["fresh-model"]["pricing_note"], "fresh")
        self.assertEqual(saved["orchestrator-auto"]["vendor"], "composite")
        self.assertEqual(saved["Gemini 4 Carbon-high"]["vendor"], "google")
        self.assertEqual(saved["Gemini 4 Carbon-high"]["context_window"], 1000000)
        self.assertTrue(saved["Gemini 4 Carbon-high"]["supports_vision"])
        self.assertNotIn("cost_tier", saved["Gemini 4 Carbon-high"])
        self.assertIn("$2.00/$10.00", saved["Gemini 4 Carbon-high"]["pricing_note"])
        self.assertEqual(saved["Gemini 4 Carbon-high"]["dimensions"]["agentic_coding"], "unknown")
        # Verified dimension preserved on stale update
        self.assertEqual(saved["Claude Sonnet 5.5"]["dimensions"]["critique_discipline"], "strong")
        self.assertEqual(saved["Claude Sonnet 5.5"]["dimensions"]["agentic_coding"], "unknown")
        # LiteLLM fallback matched deepseek-reasoner-medium
        self.assertEqual(saved["deepseek-reasoner-medium"]["vendor"], "deepseek")
        self.assertNotIn("cost_tier", saved["deepseek-reasoner-medium"])
        self.assertIn("$0.50/$2.00", saved["deepseek-reasoner-medium"]["pricing_note"])
        self.assertFalse(saved["deepseek-reasoner-medium"]["supports_vision"])

        # Offline mode works without network
        offline_cat = self.root / "offline-catalog.json"
        rc_off, out_off, err_off = self.run_cli(
            "sync-models", "--models-json", json.dumps(["gpt-5-high", "orchestrator-v2"]),
            "--catalog", str(offline_cat), "--offline",
        )
        self.assertEqual(rc_off, 0, err_off)
        off_res = json.loads(out_off)
        self.assertEqual(off_res["sources_used"], [])
        off_models = json.loads(offline_cat.read_text(encoding="utf-8"))["models"]
        self.assertEqual(off_models["gpt-5-high"]["vendor"], "openai")
        self.assertEqual(off_models["gpt-5-high"]["sync_source"], "offline")
        self.assertEqual(off_models["orchestrator-v2"]["vendor"], "composite")

    def test_dimensions_vision_reuse_low_quota_model_stats_and_render(self) -> None:
        self.init_default(depth=2, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        catalog_path = self.root / "model-catalog.json"
        catalog_path.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "models": {
                        "no-vision-weak": {
                            "vendor": "openai",
                            "supports_vision": False,
                            "dimensions": {
                                "planning_and_precision": "weak",
                                "agentic_coding": "standard",
                                "critique_discipline": "weak",
                            },
                        },
                        "deep-strong": {
                            "vendor": "anthropic",
                            "reasoning_variant": "high",
                            "supports_vision": True,
                            "dimensions": {
                                "planning_and_precision": "strong",
                                "agentic_coding": "strong",
                                "critique_discipline": "strong",
                            },
                        },
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        loaded_cat = pm_track_lib.load_local_catalog_models(catalog_path, strict=True)
        strong_dims = pm_track_lib.resolve_model_dimensions("deep-strong", loaded_cat)
        self.assertEqual(strong_dims["planning_and_precision"], "strong")
        self.assertEqual(strong_dims["agentic_coding"], "strong")
        self.assertEqual(strong_dims["critique_discipline"], "strong")
        self.assertTrue(strong_dims["supports_vision"])

        # Visual isolated review rejects supports_vision=False model
        art_dir = self.root / "iso_art"
        (art_dir / "briefs").mkdir(parents=True)
        img_file = self.root / "chart.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Plot",
            "--owner-worker", "impl-1", "--files", "plot.py",
        )
        self.assertEqual(
            self.run_cli(
                "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art_dir),
                "--sources", str(img_file),
            )[0],
            0,
        )
        rc_vis, _, err_vis = self.run_cli(
            "add-worker", "--name", "rev-vis", "--parent", "coordinator", "--tier", "1",
            "--role", "isolated-reviewer", "--model", "no-vision-weak", "--workspace", "inherit",
            "--isolated-review", "--conversation-id", "conv-vis", "--catalog", str(catalog_path),
        )
        self.assertNotEqual(rc_vis, 0)
        self.assertIn("supports_vision", err_vis)

        # Role warnings for weak verifiers and weak wave lead
        rc_v1, _, err_v1 = self.run_cli(
            "add-worker", "--name", "ver-weak-1", "--parent", "coordinator", "--tier", "1",
            "--role", "verifier", "--model", "no-vision-weak", "--workspace", "inherit",
            "--catalog", str(catalog_path),
        )
        self.assertEqual(rc_v1, 0)
        self.assertIn("WARNING:", err_v1)
        self.assertIn("critique_discipline", err_v1)

        rc_v2, _, err_v2 = self.run_cli(
            "add-worker", "--name", "ver-weak-2", "--parent", "coordinator", "--tier", "1",
            "--role", "verifier", "--model", "no-vision-weak", "--workspace", "inherit",
            "--catalog", str(catalog_path),
        )
        self.assertEqual(rc_v2, 0)
        self.assertIn("WARNING:", err_v2)

        rc_l, _, err_l = self.run_cli(
            "add-worker", "--name", "lead-weak", "--parent", "coordinator", "--tier", "1",
            "--role", "wave-lead", "--model", "no-vision-weak", "--workspace", "inherit",
            "--catalog", str(catalog_path),
        )
        self.assertEqual(rc_l, 0)
        self.assertIn("WARNING:", err_l)
        self.assertIn("planning_and_precision", err_l)

        # Switch model updates model without writing obsolete recall_tier
        self.assertEqual(
            self.run_cli(
                "switch-model", "--name", "lead-weak", "--model", "deep-strong",
                "--reason", "upgrade", "--catalog", str(catalog_path),
            )[0],
            0,
        )
        self.assertEqual(self.load_state()["workers"]["lead-weak"]["model"], "deep-strong")
        self.assertNotIn("recall_tier", self.load_state()["workers"]["lead-weak"])

        # Legitimate sequential worker reuse (--deps T-01) + monitor exemption + low-quota parallel warning
        self.run_cli(
            "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "no-vision-weak", "--workspace", "share",
            "--catalog", str(catalog_path),
        )
        self.run_cli(
            "add-worker", "--name", "impl-par", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "deep-strong", "--workspace", "share",
            "--catalog", str(catalog_path),
        )
        self.run_cli(
            "add-worker", "--name", "monitor", "--parent", "coordinator", "--tier", "1",
            "--role", "monitor", "--model", "no-vision-weak", "--workspace", "inherit",
            "--catalog", str(catalog_path),
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Second task",
            "--owner-worker", "impl-1", "--files", "mod2.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Parallel task",
            "--owner-worker", "impl-par", "--files", "mod3.py",
        )
        self.run_cli(
            "check-quota", "--models-json",
            json.dumps([{"id": "gpt-5", "vendor": "openai", "remaining_pct": 12, "resets": "1h"}]),
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0], 0)
        rc_q, _, err_q = self.run_cli("set-task-status", "--id", "T-03", "--status", "in_progress")
        self.assertEqual(rc_q, 0)
        self.assertIn("below concurrent reserve", err_q)
        self.assertIn("12% < 3 slots * 5% = 15%", err_q)

        # Complete T-01 with ver-weak-1 before starting dependent T-02 on impl-1 (legitimate sequential reuse)
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-weak-1", "--seq", "40")[0],
            0,
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")[0], 0)
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-weak-2", "--result", "fail")[0],
            0,
        )

        # Validate warns on impl-1 reuse (tasks_handled=2) but stays exit 0 and exempts open-wave monitor
        rc_val, _, err_val = self.run_cli("validate")
        self.assertEqual(rc_val, 0)
        self.assertIn("[worker-reuse] Active worker 'impl-1'", err_val)
        self.assertNotIn("Active worker 'monitor'", err_val)

        # Extended model-stats (first vs reused, scope_violations, escaped_regressions; no by_complexity)
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-02", "--status", "blocked")[0], 0)
        self.assertEqual(
            self.run_cli(
                "set-task-status", "--id", "T-01", "--status", "in_progress",
                "--reopen", "--reason", "escaped bug",
            )[0],
            0,
        )
        st_data = self.load_state()
        st_data["tasks"]["T-01"]["verifications"].append(
            {
                "label": "scope", "cmd": "check", "exit_code": 1, "log_path": "x.log",
                "log_sha256": "abc", "timestamp": "2026-01-01T00:00:00Z",
                "owner_model": "no-vision-weak", "file_check_passed": False,
            }
        )
        self.state_file.write_text(json.dumps(st_data, indent=2), encoding="utf-8")

        rc_ms, out_ms, err_ms = self.run_cli("model-stats", "--catalog", str(catalog_path))
        self.assertEqual(rc_ms, 0, err_ms)
        ms_entry = json.loads(out_ms)["models"]["no-vision-weak"]
        self.assertNotIn("by_complexity", ms_entry)
        self.assertEqual(ms_entry["escaped_regressions"], 1)
        self.assertEqual(ms_entry["scope_violations"], 1)
        self.assertEqual(ms_entry["first_task_runs"], 1)
        self.assertEqual(ms_entry["reused_task_runs"], 1)
        self.assertEqual(ms_entry["reused_task_rejections"], 1)

        # Render physical PROGRESS.md with observable worker reuse columns
        self.run_cli("set-metric", "--name", "fps", "--min", "60", "--unit", "fps")
        self.run_cli(
            "add-issue", "--id", "DE-1", "--kind", "dead_end",
            "--title", "Avoid bad cache", "--owner", "impl-1", "--scope", "cache",
        )
        rc_r, _, err_r = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(rc_r, 0, err_r)
        md = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("Highest-blocking bottleneck tasks:", md)
        self.assertIn(
            "| Task | Milestone | Kind | Status | Owner | Blocks | Depth | Last Verify (s) | Rejections | Dependencies |",
            md,
        )
        self.assertIn("Tasks Handled", md)
        self.assertIn("Reused After Rejection", md)
        self.assertIn("Transcript (KB)", md)
        self.assertIn("### Disproved Dead Ends", md)
        self.assertIn("### Metric Baselines", md)
        self.assertNotIn("Critical Path Duration (PE" + "RT)", md)
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

    def test_unlimited_wip_zero_and_dynamic_concurrent_quota_reserve(self) -> None:
        # 1. Negative WIP rejected; 0 disables both author and review limits and renders 'unlimited'
        self.assertEqual(
            self.run_cli("init", "--project", "BadWip", "--depth", "1", "--wip-author", "-1")[0],
            1,
        )
        self.assertEqual(
            self.run_cli("init", "--project", "BadWip", "--depth", "1", "--wip-review", "-1")[0],
            1,
        )
        rc_init, _, err_init = self.run_cli(
            "init", "--project", "UnlimitedWip", "--depth", "1",
            "--wip-author", "0", "--wip-review", "0",
        )
        self.assertEqual(rc_init, 0, err_init)
        self.assertEqual(self.load_state()["wip_limits"], {"author": 0, "review": 0})
        self.assertEqual(self.run_cli("check-schema")[0], 0)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Parallel", "--active")

        for idx in range(1, 6):
            self.assertEqual(
                self.run_cli(
                    "add-task", "--id", f"T-U{idx}", "--milestone", "M1", "--title", f"Parallel {idx}",
                    "--owner-worker", f"impl-{idx}", "--files", f"src/u{idx}.py",
                )[0],
                0,
            )
            self.assertEqual(
                self.run_cli("set-task-status", "--id", f"T-U{idx}", "--status", "in_progress")[0],
                0,
            )
        # Move 4 of them to in_review (exceeding default wip_review=2) while 1 stays in_progress
        for idx in range(1, 5):
            self.assertEqual(
                self.run_cli("set-task-status", "--id", f"T-U{idx}", "--status", "in_review")[0],
                0,
            )
        self.assertEqual(self.run_cli("validate")[0], 0)
        self.assertEqual(self.run_cli("render", "--out", str(self.progress_file))[0], 0)
        prog_md = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("Authoring `1/unlimited` \\| Review `4/unlimited`", prog_md)

        # 2. Dynamic concurrent quota reserve scales with --wip-author and check-quota --min-pct
        self.state_file = self.root / "quota_scale_3.json"
        self.init_default(depth=1, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Quota", "--active")
        for idx in (1, 2):
            self.run_cli(
                "add-worker", "--name", f"impl-q{idx}", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "gpt-5.4", "--workspace", "share",
            )
            self.run_cli(
                "add-task", "--id", f"T-Q{idx}", "--milestone", "M1", "--title", f"Quota {idx}",
                "--owner-worker", f"impl-q{idx}", "--files", f"src/q{idx}.py",
            )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-Q1", "--status", "in_progress")[0], 0
        )

        # 12% < 3 slots * 5% = 15% -> warns
        self.assertEqual(
            self.run_cli(
                "check-quota", "--models-json",
                json.dumps([{"id": "gpt-5.4", "remaining_pct": 12, "resets": "1h"}]),
            )[0],
            0,
        )
        self.assertEqual(self.load_state()["vendor_quotas"]["openai"]["min_pct"], 5.0)
        rc_q12, _, err_q12 = self.run_cli("set-task-status", "--id", "T-Q2", "--status", "in_progress")
        self.assertEqual(rc_q12, 0)
        self.assertIn("12% < 3 slots * 5% = 15%", err_q12)

        # 16% >= 3 slots * 5% = 15% -> does not warn
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-Q2", "--status", "todo")[0], 0)
        self.assertEqual(
            self.run_cli(
                "check-quota", "--models-json",
                json.dumps([{"id": "gpt-5.4", "remaining_pct": 16, "resets": "1h"}]),
            )[0],
            0,
        )
        rc_q16, _, err_q16 = self.run_cli("set-task-status", "--id", "T-Q2", "--status", "in_progress")
        self.assertEqual(rc_q16, 0)
        self.assertNotIn("below concurrent reserve", err_q16)

        # Raising --min-pct 6.0 makes 16% < 3 slots * 6% = 18% -> warns
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-Q2", "--status", "todo")[0], 0)
        self.assertEqual(
            self.run_cli(
                "check-quota", "--min-pct", "6.0", "--models-json",
                json.dumps([{"id": "gpt-5.4", "remaining_pct": 16, "resets": "1h"}]),
            )[0],
            0,
        )
        self.assertEqual(self.load_state()["vendor_quotas"]["openai"]["min_pct"], 6.0)
        rc_q18, _, err_q18 = self.run_cli("set-task-status", "--id", "T-Q2", "--status", "in_progress")
        self.assertEqual(rc_q18, 0)
        self.assertIn("16% < 3 slots * 6% = 18%", err_q18)

        # Raising --wip-author 4 with default --min-pct 5.0 makes 16% < 4 slots * 5% = 20% -> warns
        self.state_file = self.root / "quota_scale_4.json"
        self.init_default(depth=1, wip_author=4, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Quota4", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-q4a", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "gpt-5.4", "--workspace", "share",
        )
        self.run_cli(
            "add-worker", "--name", "impl-q4b", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "gpt-5.4", "--workspace", "share",
        )
        self.run_cli(
            "add-task", "--id", "T-4A", "--milestone", "M1", "--title", "Q4A",
            "--owner-worker", "impl-q4a", "--files", "src/q4a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-4B", "--milestone", "M1", "--title", "Q4B",
            "--owner-worker", "impl-q4b", "--files", "src/q4b.py",
        )
        self.run_cli(
            "check-quota", "--models-json",
            json.dumps([{"id": "gpt-5.4", "remaining_pct": 16, "resets": "1h"}]),
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-4A", "--status", "in_progress")[0], 0)
        rc_q20, _, err_q20 = self.run_cli("set-task-status", "--id", "T-4B", "--status", "in_progress")
        self.assertEqual(rc_q20, 0)
        self.assertIn("16% < 4 slots * 5% = 20%", err_q20)

    def test_v100_catalog_schema_v4_enforcement_and_switch_model_guards_sync(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Catalog", "--active")

        for bad_ver in (1, 2, 3, True):
            bad_cat = self.root / f"bad_cat_{bad_ver}.json"
            bad_cat.write_text(
                json.dumps(
                    {
                        "schema_version": bad_ver,
                        "models": {"gpt-5.4": v3_catalog_entry("GPT 5.4", vendor="openai")},
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            self.assertEqual(pm_track_lib.load_local_catalog_models(bad_cat, strict=False), {})
            with self.assertRaises(ValueError) as ctx:
                pm_track_lib.load_local_catalog_models(bad_cat, strict=True)
            self.assertIn("expected 4", str(ctx.exception))

            rc_chk, _, err_chk = self.run_cli("check-schema", "--no-schedule", "--catalog", str(bad_cat))
            self.assertEqual(rc_chk, 1)
            self.assertIn("expected 4", err_chk)

            rc_ms, _, err_ms = self.run_cli("model-stats", "--catalog", str(bad_cat))
            self.assertEqual(rc_ms, 1)
            self.assertIn("schema_version 4", err_ms)

            rc_sm, _, err_sm = self.run_cli(
                "sync-models", "--models-json", json.dumps(["gpt-5.4"]),
                "--catalog", str(bad_cat), "--offline",
            )
            self.assertEqual(rc_sm, 1)
            self.assertIn("schema_version 4", err_sm)

        # Fresh offline sync-models writes schema_version 4 catalog passing check-schema
        v4_cat = self.root / "fresh_v4_catalog.json"
        rc_ok, _, err_ok = self.run_cli(
            "sync-models", "--models-json", json.dumps(["gpt-5.4", "gemini-3.1-pro-high"]),
            "--catalog", str(v4_cat), "--offline",
        )
        self.assertEqual(rc_ok, 0, err_ok)
        v4_parsed = json.loads(v4_cat.read_text(encoding="utf-8"))
        self.assertEqual(v4_parsed["schema_version"], 4)
        rc_chk_ok, _, err_chk_ok = self.run_cli("check-schema", "--no-schedule", "--catalog", str(v4_cat))
        self.assertEqual(rc_chk_ok, 0, err_chk_ok)

        # switch-model syncs updated worker model directly into runtime-guards.json
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-sw", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "claude-sonnet-4-6", "--workspace", "share",
            )[0],
            0,
        )
        guards_file = Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"])
        state_key = self.state_file.resolve().as_posix()
        g_before = json.loads(guards_file.read_text(encoding="utf-8"))
        self.assertEqual(g_before["schedules"][state_key]["worker_guards"]["impl-sw"]["model"], "claude-sonnet-4-6")

        rc_sw, _, err_sw = self.run_cli(
            "switch-model", "--name", "impl-sw", "--model", "gemini-3.1-pro-high", "--reason", "quota"
        )
        self.assertEqual(rc_sw, 0, err_sw)
        g_after = json.loads(guards_file.read_text(encoding="utf-8"))
        self.assertEqual(g_after["schedules"][state_key]["worker_guards"]["impl-sw"]["model"], "gemini-3.1-pro-high")


if __name__ == "__main__":
    unittest.main()
