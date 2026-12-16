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

    def test_v110_transcript_parsing_resilience_and_serial_worker_slicing(self) -> None:
        from pm_track_lib.cost_telemetry import (
            compute_project_cost_telemetry,
            parse_transcript_turns,
        )

        tdir = self.root / "transcripts"
        tdir.mkdir()

        # 1. Malformed lines, non-UTF-8 bytes, non-MODEL lines, and valid MODEL turns
        conv_res = "conv-resilient"
        res_file = tdir / f"{conv_res}.jsonl"
        raw_chunks = [
            b"\n",
            b"{bad json line\n",
            b'["list-not-dict"]\n',
            b'{"source":"SYSTEM","type":"SYSTEM_MESSAGE","input_tokens":999}\n',
            b'{"source":"MODEL","type":"GENERIC","content":"no tokens"}\n',
            b'{"source":"MODEL","type":"PLANNER_RESPONSE","created_at":"2026-12-16T01:00:00Z",'
            b'"model":"model-a","input_tokens":1000,"cache_read_tokens":200,"output_tokens":150,'
            b'"tool_calls":[{"name":"read_file"},{"name":"edit_file"}]}\n',
            b'{"source":"MODEL","type":"CUSTOM","timestamp":"2026-12-16T01:01:00Z",'
            b'"model":"model-a","input_tokens":500,"cache_read_tokens":0,"output_tokens":50,'
            b'"tool_calls":1,"note":"bad-utf8-\xff\xfe"}\n',
        ]
        res_file.write_bytes(b"".join(raw_chunks))
        turns = parse_transcript_turns(conv_res, transcript_dir=tdir)
        self.assertEqual(len(turns), 2)
        self.assertEqual(turns[0]["input_tokens"], 1000)
        self.assertEqual(turns[0]["cache_read_tokens"], 200)
        self.assertEqual(turns[0]["output_tokens"], 150)
        self.assertEqual(turns[0]["tool_calls"], 2)
        self.assertEqual(turns[1]["input_tokens"], 500)
        self.assertEqual(turns[1]["output_tokens"], 50)
        self.assertEqual(turns[1]["tool_calls"], 1)
        self.assertEqual(parse_transcript_turns("missing-conv", transcript_dir=tdir), [])

        # Nested .system_generated/logs/transcript.jsonl resolution
        nested_path = tdir / "conv-nested" / ".system_generated" / "logs" / "transcript.jsonl"
        nested_path.parent.mkdir(parents=True)
        nested_path.write_text(
            json.dumps(
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T01:05:00Z",
                    "model": "model-lead",
                    "input_tokens": 400,
                    "cache_read_tokens": 100,
                    "output_tokens": 80,
                    "tool_calls": [],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        self.assertEqual(len(parse_transcript_turns("conv-nested", transcript_dir=tdir)), 1)

        # 2. Multi-task serial worker time-window slicing (100% sum, zero double-counting)
        serial_conv = "conv-serial"
        serial_lines = [
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-16T02:00:10Z",
                "model": "model-impl",
                "input_tokens": 1000,
                "cache_read_tokens": 100,
                "output_tokens": 200,
                "tool_calls": [{"name": "a"}],
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-16T02:04:59Z",
                "model": "model-impl",
                "input_tokens": 2000,
                "cache_read_tokens": 300,
                "output_tokens": 400,
                "tool_calls": [{"name": "a"}, {"name": "b"}],
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-16T02:05:00Z",
                "model": "model-impl",
                "input_tokens": 3000,
                "cache_read_tokens": 500,
                "output_tokens": 600,
                "tool_calls": [{"name": "c"}],
            },
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-16T02:06:30Z",
                "model": "model-impl",
                "input_tokens": 4000,
                "cache_read_tokens": 700,
                "output_tokens": 800,
                "tool_calls": [{"name": "d"}, {"name": "e"}, {"name": "f"}],
            },
        ]
        (tdir / f"{serial_conv}.jsonl").write_text(
            "\n".join(json.dumps(x) for x in serial_lines) + "\n", encoding="utf-8"
        )

        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-worker", "--name", "impl-ser", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-impl", "--workspace", "share",
            "--milestone", "M1", "--conversation-id", serial_conv,
        )
        self.run_cli(
            "add-worker", "--name", "lead-m1", "--parent", "coordinator", "--tier", "1",
            "--role", "lead", "--model", "model-lead", "--workspace", "inherit",
            "--milestone", "M1", "--conversation-id", "conv-nested",
        )
        self.run_cli(
            "add-task", "--id", "T-1", "--milestone", "M1", "--title", "First",
            "--owner-worker", "impl-ser", "--files", "src/a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-2", "--milestone", "M1", "--title", "Second",
            "--owner-worker", "impl-ser", "--files", "src/a.py", "--deps", "T-1",
        )
        state = self.load_state()
        state["replan_log"].extend(
            [
                {
                    "timestamp": "2026-12-16T02:00:00Z",
                    "action": "set-task-status",
                    "target": "T-1",
                    "detail": "todo -> in_progress",
                    "reason": "start T-1",
                },
                {
                    "timestamp": "2026-12-16T02:05:00Z",
                    "action": "set-task-status",
                    "target": "T-2",
                    "detail": "todo -> in_progress",
                    "reason": "start T-2",
                },
            ]
        )

        tel = compute_project_cost_telemetry(state, transcript_dir=tdir)
        t1_tot = tel["tasks"]["T-1"]["total"]
        t2_tot = tel["tasks"]["T-2"]["total"]
        self.assertEqual(t1_tot["input_tokens"], 3000)
        self.assertEqual(t1_tot["output_tokens"], 600)
        self.assertEqual(t1_tot["turns"], 2)
        self.assertEqual(t2_tot["input_tokens"], 7000)
        self.assertEqual(t2_tot["output_tokens"], 1400)
        self.assertEqual(t2_tot["turns"], 2)
        # Sum of slices == 100% of worker tokens/turns/tool_calls
        self.assertEqual(t1_tot["input_tokens"] + t2_tot["input_tokens"], 10000)
        self.assertEqual(t1_tot["cache_read_tokens"] + t2_tot["cache_read_tokens"], 1600)
        self.assertEqual(t1_tot["output_tokens"] + t2_tot["output_tokens"], 2000)
        self.assertEqual(t1_tot["tool_calls"] + t2_tot["tool_calls"], 7)
        # Orchestration lead goes strictly to milestone overhead, never into tasks
        self.assertEqual(tel["milestones"]["M1"]["input_tokens"], 400)
        self.assertEqual(tel["milestones"]["M1"]["output_tokens"], 80)
        self.assertEqual(tel["tasks_total"]["input_tokens"], 10000)
        self.assertEqual(tel["total"]["input_tokens"], 10400)

    def test_v110_effective_author_cost_rework_chain_usd_and_reviewer_escapes(self) -> None:
        from pm_track_lib.cost_telemetry import refresh_schedule_cost_snapshots
        from pm_track_lib.model_stats import _merge_catalog_model_stats, compute_model_stats

        tdir = self.root / "rework_transcripts"
        tdir.mkdir()

        def _write_conv(cid: str, rows: list[dict[str, object]]) -> None:
            (tdir / f"{cid}.jsonl").write_text(
                "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
            )

        # Initial author (model-cheap) runs pass0 before fail review at 03:05:00Z
        _write_conv(
            "c-impl",
            [
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T03:00:00Z",
                    "model": "model-cheap",
                    "input_tokens": 10000,
                    "cache_read_tokens": 2000,
                    "output_tokens": 2000,
                    "tool_calls": [{"name": "write_file"}],
                }
            ],
        )
        # Reviewer 1 (model-rev1) fails at 03:05:00Z (pass0), then re-reviews at 03:12:00Z (local_rework)
        _write_conv(
            "c-rev1",
            [
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T03:04:00Z",
                    "model": "model-rev1",
                    "input_tokens": 4000,
                    "cache_read_tokens": 500,
                    "output_tokens": 1000,
                    "tool_calls": [],
                },
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T03:12:00Z",
                    "model": "model-rev1",
                    "input_tokens": 3000,
                    "cache_read_tokens": 500,
                    "output_tokens": 500,
                    "tool_calls": [],
                },
            ],
        )
        # Challenger (model-chal) always attributed to local_rework
        _write_conv(
            "c-chal",
            [
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T03:06:00Z",
                    "model": "model-chal",
                    "input_tokens": 2000,
                    "cache_read_tokens": 0,
                    "output_tokens": 500,
                    "tool_calls": [],
                }
            ],
        )
        # Fixer (model-strong) takes over after challenge: 03:10 local_rework + 03:25 escaped_rework (after reopen 03:20)
        _write_conv(
            "c-fix",
            [
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T03:10:00Z",
                    "model": "model-strong",
                    "input_tokens": 6000,
                    "cache_read_tokens": 1000,
                    "output_tokens": 1500,
                    "tool_calls": [{"name": "edit_file"}],
                },
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T03:25:00Z",
                    "model": "model-strong",
                    "input_tokens": 5000,
                    "cache_read_tokens": 1000,
                    "output_tokens": 1000,
                    "tool_calls": [{"name": "edit_file"}],
                },
            ],
        )
        # Reviewer 2 (model-rev2) approves after reopen at 03:30:00Z (escaped_rework)
        _write_conv(
            "c-rev2",
            [
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T03:30:00Z",
                    "model": "model-rev2",
                    "input_tokens": 2500,
                    "cache_read_tokens": 0,
                    "output_tokens": 500,
                    "tool_calls": [],
                }
            ],
        )

        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        for wname, role, model, cid in (
            ("impl-a", "implementer", "model-cheap", "c-impl"),
            ("fix-a", "fixer", "model-strong", "c-fix"),
            ("rev-1", "verifier", "model-rev1", "c-rev1"),
            ("rev-2", "verifier", "model-rev2", "c-rev2"),
            ("chal-1", "challenger", "model-chal", "c-chal"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                    "--role", role, "--model", model, "--workspace", "share",
                    "--milestone", "M1", "--conversation-id", cid,
                )[0],
                0,
            )
        self.run_cli(
            "add-task", "--id", "T-RW", "--milestone", "M1", "--title", "Reworked task",
            "--owner-worker", "fix-a", "--files", "src/rw.py",
        )
        state = self.load_state()
        state["replan_log"].append(
            {
                "timestamp": "2026-12-16T03:08:00Z",
                "action": "update-task",
                "target": "T-RW",
                "detail": "owner_worker: impl-a -> fix-a",
                "reason": "fresh fixer after challenge",
            }
        )
        t = state["tasks"]["T-RW"]
        t["status"] = "done"
        t["completed_model"] = "model-strong"
        t["last_completed_model"] = "model-strong"
        t["reopen_count"] = 1
        t["reopened_at"] = "2026-12-16T03:20:00Z"
        t["reopened_at_review_count"] = 2
        t["verifications"] = [
            {
                "label": "v1",
                "cmd": "pytest",
                "exit_code": 0,
                "log_path": "logs/v1.log",
                "log_sha256": "a" * 64,
                "timestamp": "2026-12-16T03:02:00Z",
                "duration_sec": 4.0,
                "owner_model": "model-cheap",
            },
            {
                "label": "v2",
                "cmd": "pytest",
                "exit_code": 0,
                "log_path": "logs/v2.log",
                "log_sha256": "b" * 64,
                "timestamp": "2026-12-16T03:26:00Z",
                "duration_sec": 6.5,
                "owner_model": "model-strong",
            },
        ]
        t["reviews"] = [
            {
                "reviewer": "rev-1",
                "reviewer_model": "model-rev1",
                "author_model": "model-cheap",
                "result": "fail",
                "round": 1,
                "timestamp": "2026-12-16T03:05:00Z",
            },
            {
                "reviewer": "rev-1",
                "reviewer_model": "model-rev1",
                "author_model": "model-strong",
                "result": "pass",
                "round": 2,
                "timestamp": "2026-12-16T03:13:00Z",
            },
            {
                "reviewer": "rev-2",
                "reviewer_model": "model-rev2",
                "author_model": "model-strong",
                "result": "pass",
                "round": 3,
                "timestamp": "2026-12-16T03:31:00Z",
            },
        ]
        t["challenge_reviews"] = [
            {
                "challenger": "chal-1",
                "challenger_model": "model-chal",
                "challenged_owner": "impl-a",
                "decision": "replan",
                "reason": "fix arch",
                "timestamp": "2026-12-16T03:07:00Z",
            }
        ]

        tel = refresh_schedule_cost_snapshots(state, transcript_dir=tdir)
        t_cost = tel["tasks"]["T-RW"]
        self.assertEqual(t_cost["initial_author_model"], "model-cheap")
        # pass0: c-impl (10000/2000) + c-rev1@03:04 (4000/1000) = 14000 in / 3000 out
        self.assertEqual(t_cost["pass0"]["input_tokens"], 14000)
        self.assertEqual(t_cost["pass0"]["output_tokens"], 3000)
        self.assertEqual(t_cost["pass0"]["verify_sec"], 4.0)
        # local_rework: c-chal (2000/500) + c-fix@03:10 (6000/1500) + c-rev1@03:12 (3000/500) = 11000 in / 2500 out
        self.assertEqual(t_cost["local_rework"]["input_tokens"], 11000)
        self.assertEqual(t_cost["local_rework"]["output_tokens"], 2500)
        # escaped_rework: c-fix@03:25 (5000/1000) + c-rev2@03:30 (2500/500) = 7500 in / 1500 out
        self.assertEqual(t_cost["escaped_rework"]["input_tokens"], 7500)
        self.assertEqual(t_cost["escaped_rework"]["output_tokens"], 1500)
        self.assertEqual(t_cost["escaped_rework"]["verify_sec"], 6.5)

        stats, _ = compute_model_stats(state, transcript_dir=tdir)
        cheap = stats["model-cheap"]
        self.assertEqual(cheap["author_cost_tasks"], 1)
        self.assertEqual(cheap["pass0_input_tokens"], 14000)
        self.assertEqual(cheap["pass0_output_tokens"], 3000)
        self.assertEqual(cheap["rework_chain_input_tokens"], 18500)
        self.assertEqual(cheap["rework_chain_output_tokens"], 4000)
        self.assertEqual(cheap["effective_tokens_per_done_task"], 39500.0)

        # Reviewer token attribution & escaped regressions
        self.assertEqual(stats["model-rev1"]["review_input_tokens"], 7000)
        self.assertEqual(stats["model-rev1"]["review_output_tokens"], 1500)
        self.assertEqual(stats["model-rev1"]["reviewer_escaped_regressions"], 1)
        self.assertEqual(stats["model-rev2"]["reviewer_escaped_regressions"], 0)
        self.assertEqual(stats["model-chal"]["review_input_tokens"], 2000)

        # Fallback when reopened_at_review_count is absent (uses reopened_at timestamp)
        del state["tasks"]["T-RW"]["reopened_at_review_count"]
        stats_fb, _ = compute_model_stats(state, transcript_dir=tdir)
        self.assertEqual(stats_fb["model-rev1"]["reviewer_escaped_regressions"], 1)
        self.assertEqual(stats_fb["model-rev2"]["reviewer_escaped_regressions"], 0)

        # Catalog merge computes effective_usd_per_done_task when pricing is numeric
        cat_entry = v3_catalog_entry("Cheap Model")
        cat_entry["prompt_per_m"] = 2.0
        cat_entry["completion_per_m"] = 10.0
        _merge_catalog_model_stats(cat_entry, "DemoApp", cheap, "2026-12-16T04:00:00Z")
        # (32500 / 1e6) * 2.0 + (7000 / 1e6) * 10.0 = 0.065 + 0.070 = 0.135
        self.assertEqual(cat_entry["local_stats"]["effective_tokens_per_done_task"], 39500.0)
        self.assertAlmostEqual(cat_entry["local_stats"]["effective_usd_per_done_task"], 0.135, places=6)
        # Re-merging same project is idempotent
        _merge_catalog_model_stats(cat_entry, "DemoApp", cheap, "2026-12-16T04:05:00Z")
        self.assertEqual(cat_entry["local_stats"]["author_cost_tasks"], 1)
        self.assertAlmostEqual(cat_entry["local_stats"]["effective_usd_per_done_task"], 0.135, places=6)

    def test_v110_remediation_f2_f3_f5_f8_f9_and_retroactive_backfill(self) -> None:
        """Verify F2, F3, F5, F8, F9, and full end-to-end pre-v1.1.0 retroactive backfill."""
        from pm_track_lib.cost_telemetry import (
            compute_project_cost_telemetry,
            parse_transcript_turns,
        )
        from pm_track_lib.model_stats import (
            _extract_litellm_fields,
            _extract_openrouter_fields,
            compute_model_stats,
        )

        # --- F3: path traversal & symlinked parent dir rejection ---
        f3_root = self.root / "f3_tdir"
        f3_root.mkdir(parents=True)
        outside_secret = self.root / "outside_secret.jsonl"
        outside_secret.write_text(
            json.dumps({"source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": 777}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(parse_transcript_turns("../outside_secret", transcript_dir=f3_root), [])
        self.assertEqual(parse_transcript_turns("a/b", transcript_dir=f3_root), [])
        self.assertEqual(parse_transcript_turns("a\\b", transcript_dir=f3_root), [])
        real_conv_dir = self.root / "real_conv_outside"
        (real_conv_dir / ".system_generated" / "logs").mkdir(parents=True)
        (real_conv_dir / ".system_generated" / "logs" / "transcript.jsonl").write_text(
            json.dumps({"source": "MODEL", "type": "PLANNER_RESPONSE", "input_tokens": 42}) + "\n",
            encoding="utf-8",
        )
        link_conv = f3_root / "link_conv"
        os.symlink(real_conv_dir, link_conv, target_is_directory=True)
        self.assertEqual(parse_transcript_turns("link_conv", transcript_dir=f3_root), [])

        # --- F5: custom orchestration roles (orch-m1, program-lead) never leak into task buckets ---
        f5_tdir = self.root / "f5_tdir"
        f5_tdir.mkdir(parents=True)
        for cid, tok in (("c-imp", 400), ("c-orch-m1", 111), ("c-prog-lead", 222)):
            (f5_tdir / f"{cid}.jsonl").write_text(
                json.dumps(
                    {
                        "source": "MODEL",
                        "type": "PLANNER_RESPONSE",
                        "created_at": "2026-12-16T01:00:00Z",
                        "input_tokens": tok,
                        "output_tokens": 10,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
        f5_state = {
            "schema_version": 4,
            "milestones": {"M1": {"id": "M1", "status": "active"}},
            "workers": {
                "imp-1": {"role": "implementer", "model": "m1", "conversation_id": "c-imp", "milestone": "M1"},
                "orch-m1": {
                    "role": "orch-m1", "model": "m1", "conversation_id": "c-orch-m1",
                    "milestone": "M1", "assigned_tasks": ["T1"],
                },
                "prog-lead": {
                    "role": "program-lead", "model": "m1", "conversation_id": "c-prog-lead",
                    "milestone": None, "assigned_tasks": ["T1"],
                },
            },
            "tasks": {
                "T1": {"id": "T1", "milestone": "M1", "status": "done", "owner_worker": "imp-1", "deps": []},
            },
            "replan_log": [],
        }
        tel_f5 = compute_project_cost_telemetry(f5_state, transcript_dir=f5_tdir)
        self.assertEqual(tel_f5["tasks"]["T1"]["total"]["input_tokens"], 400)
        self.assertEqual(tel_f5["milestones"]["M1"]["input_tokens"], 111)
        self.assertEqual(tel_f5["project_overhead"]["input_tokens"], 222)
        self.assertEqual(tel_f5["orchestration_overhead"]["input_tokens"], 333)

        # --- F8: per-bucket merge keeps deleted pass0 + live post-reopen escaped_rework ---
        f8_tdir = self.root / "f8_tdir"
        f8_tdir.mkdir(parents=True)
        (f8_tdir / "c-reopen-fix.jsonl").write_text(
            json.dumps(
                {
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T05:00:00Z",
                    "model": "model-strong",
                    "input_tokens": 500,
                    "output_tokens": 100,
                    "tool_calls": 1,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        f8_state = {
            "schema_version": 4,
            "milestones": {"M1": {"id": "M1", "status": "active"}},
            "workers": {
                "imp-old": {"role": "implementer", "model": "model-cheap", "conversation_id": "c-deleted-pass0"},
                "imp-new": {"role": "implementer", "model": "model-strong", "conversation_id": "c-reopen-fix"},
            },
            "tasks": {
                "T-F8": {
                    "id": "T-F8",
                    "milestone": "M1",
                    "status": "done",
                    "owner_worker": "imp-new",
                    "reopened_at": "2026-12-16T04:00:00Z",
                    "cost": {
                        "pass0": {
                            "input_tokens": 1000, "cache_read_tokens": 50, "output_tokens": 200,
                            "turns": 5, "tool_calls": 6, "verify_sec": 3.0,
                        },
                        "local_rework": {
                            "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0,
                            "turns": 0, "tool_calls": 0, "verify_sec": 0.0,
                        },
                        "escaped_rework": {
                            "input_tokens": 0, "cache_read_tokens": 0, "output_tokens": 0,
                            "turns": 0, "tool_calls": 0, "verify_sec": 0.0,
                        },
                        "total": {
                            "input_tokens": 1000, "cache_read_tokens": 50, "output_tokens": 200,
                            "turns": 5, "tool_calls": 6, "verify_sec": 3.0,
                        },
                        "rework_token_ratio": 0.0,
                        "wall_span_sec": 25.0,
                        "initial_author_model": "model-cheap",
                        "review_by_model": {"m-rev": {"input_tokens": 300, "cache_read_tokens": 0, "output_tokens": 50}},
                    },
                }
            },
            "replan_log": [],
        }
        tel_f8 = compute_project_cost_telemetry(f8_state, transcript_dir=f8_tdir)["tasks"]["T-F8"]
        self.assertEqual(tel_f8["pass0"]["turns"], 5)
        self.assertEqual(tel_f8["pass0"]["input_tokens"], 1000)
        self.assertEqual(tel_f8["escaped_rework"]["turns"], 1)
        self.assertEqual(tel_f8["escaped_rework"]["input_tokens"], 500)
        self.assertEqual(tel_f8["total"]["turns"], 6)
        self.assertEqual(tel_f8["total"]["input_tokens"], 1500)
        self.assertEqual(tel_f8["total"]["output_tokens"], 300)
        self.assertEqual(tel_f8["rework_token_ratio"], round(600 / 1800, 4))
        self.assertEqual(tel_f8["initial_author_model"], "model-cheap")
        self.assertEqual(tel_f8["review_by_model"]["m-rev"]["input_tokens"], 300)

        # --- F9: sync-models numeric prompt_per_m / completion_per_m extraction ---
        or_fields = _extract_openrouter_fields(
            "openai/gpt-5", {"id": "openai/gpt-5", "pricing": {"prompt": "0.0000025", "completion": "0.00001"}}
        )
        self.assertEqual(or_fields["prompt_per_m"], 2.5)
        self.assertEqual(or_fields["completion_per_m"], 10.0)
        ll_fields = _extract_litellm_fields(
            "claude-4", "claude-4", {"input_cost_per_token": 0.000003, "output_cost_per_token": 0.000015}
        )
        self.assertEqual(ll_fields["prompt_per_m"], 3.0)
        self.assertEqual(ll_fields["completion_per_m"], 15.0)

        # --- F2: reviewer_escaped_regressions preserved across gc AND close-milestone --close-wave ---
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        for mode in ("gc", "close-wave"):
            f2_dir = self.root / f"f2_{mode}"
            (f2_dir / "logs").mkdir(parents=True)
            self.state_file = f2_dir / "schedule.json"
            self.assertEqual(self.run_cli("init", "--project", f"F2-{mode}", "--depth", "1")[0], 0)
            self.assertEqual(self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Core")[0], 0)
            self.assertEqual(self.run_cli("lock-request", "--goal", "Preserve escaped reviewer regressions")[0], 0)
            self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "W1", "--active")[0], 0)
            for wname, role, mod in (
                ("imp-a", "implementer", "m-auth"),
                ("rev-old", "verifier", "m-rev-old"),
                ("rev-new", "verifier", "m-rev-new"),
            ):
                self.assertEqual(
                    self.run_cli(
                        "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                        "--role", role, "--model", mod, "--workspace", "inherit", "--milestone", "M1",
                    )[0],
                    0,
                )
            self.assertEqual(
                self.run_cli(
                    "add-task", "--id", "T1", "--milestone", "M1", "--title", "Reopen target",
                    "--owner-worker", "imp-a", "--files", "a.py", "--reqs", "REQ-1",
                )[0],
                0,
            )
            self.assertEqual(
                self.run_cli("run-verify", "--task", "T1", "--cmd", pass_cmd, "--log-dir", str(f2_dir / "logs"), "--label", "v1")[0],
                0,
            )
            self.assertEqual(
                self.run_cli("complete-task", "--id", "T1", "--reviewer", "rev-old", "--round", "1")[0],
                0,
            )
            self.assertEqual(
                self.run_cli("set-task-status", "--id", "T1", "--status", "todo", "--reopen", "--reason", "bug escaped")[0],
                0,
            )
            self.assertEqual(
                self.run_cli("run-verify", "--task", "T1", "--cmd", pass_cmd, "--log-dir", str(f2_dir / "logs"), "--label", "v2")[0],
                0,
            )
            self.assertEqual(
                self.run_cli("complete-task", "--id", "T1", "--reviewer", "rev-new", "--round", "2")[0],
                0,
            )
            for wname in ("imp-a", "rev-old", "rev-new"):
                self.assertEqual(self.run_cli("kill-worker", "--name", wname)[0], 0)

            cat_path = f2_dir / "model-catalog.json"
            cat_path.write_text(
                json.dumps(
                    {
                        "schema_version": 4,
                        "models": {
                            "m-auth": v3_catalog_entry("Author"),
                            "m-rev-old": v3_catalog_entry("Rev Old"),
                            "m-rev-new": v3_catalog_entry("Rev New"),
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            if mode == "gc":
                self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "10")[0], 0)
                rc_gc, _, err_gc = self.run_cli("gc", "--artifact-dir", str(f2_dir), "--archive-closed-milestones")
                self.assertEqual(rc_gc, 0, err_gc)
                st_gc = self.load_state()
                self.assertEqual(st_gc["tasks"]["T1"]["archived_stats"]["escaped_reviewer_models"], ["m-rev-old"])
                ms_gc, _ = compute_model_stats(st_gc, state_path=self.state_file)
                self.assertEqual(ms_gc["m-rev-old"]["reviewer_escaped_regressions"], 1)
                self.assertEqual(ms_gc["m-rev-new"]["reviewer_escaped_regressions"], 0)
            else:
                rc_cw, _, err_cw = self.run_cli(
                    "close-milestone", "--id", "M1", "--seq", "10", "--close-wave",
                    "--artifact-dir", str(f2_dir), "--catalog", str(cat_path),
                )
                self.assertEqual(rc_cw, 0, err_cw)
                cat_after = json.loads(cat_path.read_text(encoding="utf-8"))
                self.assertEqual(cat_after["models"]["m-rev-old"]["local_stats"]["reviewer_escaped_regressions"], 1)
                self.assertEqual(cat_after["models"]["m-rev-new"]["local_stats"]["reviewer_escaped_regressions"], 0)

        # --- Full end-to-end retroactive v1.0.x backfill ---
        brain_root = self.root / "retro_brain"
        coord_uuid = "22222222-2222-2222-2222-222222222222"
        coord_dir = brain_root / coord_uuid
        proj_dir = coord_dir / "proj_v10x"
        (proj_dir / "archive" / "M1").mkdir(parents=True)
        (coord_dir / ".system_generated" / "swarm").mkdir(parents=True)

        def write_chunked_transcript(cid: str, records: list[dict], chunk_size: int = 100) -> None:
            cdir = brain_root / cid / ".system_generated" / "logs" / "chunks" / "transcript"
            cdir.mkdir(parents=True, exist_ok=True)
            raw = ("\n".join(json.dumps(r) for r in records) + "\n").encode("utf-8")
            for idx in range(0, len(raw), chunk_size):
                (cdir / f"{idx // chunk_size:08d}.jsonl").write_bytes(raw[idx : idx + chunk_size])

        write_chunked_transcript(
            "conv-imp-1",
            [
                {
                    "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T01:01:00Z", "model": "model-retro",
                    "input_tokens": 1000, "cache_read_tokens": 200, "output_tokens": 300, "tool_calls": 2,
                },
                {
                    "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T01:05:00Z", "model": "model-retro",
                    "input_tokens": 1500, "cache_read_tokens": 300, "output_tokens": 400, "tool_calls": 1,
                },
                {
                    "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T01:15:00Z", "model": "model-retro",
                    "input_tokens": 2000, "cache_read_tokens": 500, "output_tokens": 500, "tool_calls": 2,
                },
            ],
            chunk_size=100,
        )
        write_chunked_transcript(
            "conv-ver-1",
            [
                {
                    "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T01:20:00Z", "model": "model-rev-retro",
                    "input_tokens": 600, "cache_read_tokens": 100, "output_tokens": 150, "tool_calls": 1,
                }
            ],
            chunk_size=100,
        )
        write_chunked_transcript(
            "conv-lead-m1",
            [
                {
                    "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T01:00:30Z", "model": "model-lead",
                    "input_tokens": 400, "cache_read_tokens": 0, "output_tokens": 100, "tool_calls": 1,
                }
            ],
            chunk_size=100,
        )
        write_chunked_transcript(
            "conv-imp-2",
            [
                {
                    "source": "MODEL", "type": "PLANNER_RESPONSE",
                    "created_at": "2026-12-16T02:00:00Z", "model": "model-retro",
                    "input_tokens": 3000, "cache_read_tokens": 400, "output_tokens": 600, "tool_calls": 3,
                }
            ],
            chunk_size=100,
        )

        (coord_dir / ".system_generated" / "swarm" / "members.json").write_text(
            json.dumps(
                {
                    "title": "Retro",
                    "members": {
                        "imp-1": {"conversation_id": "conv-imp-1", "applied_model": "model-retro", "role": "worker"},
                        "ver-1": {"conversation_id": "conv-ver-1", "applied_model": "model-rev-retro", "role": "worker"},
                        "lead-m1": {"conversation_id": "conv-lead-m1", "applied_model": "model-lead", "role": "worker"},
                        "imp-2": {"conversation_id": "conv-imp-2", "applied_model": "model-retro", "role": "worker"},
                    },
                }
            ),
            encoding="utf-8",
        )
        (proj_dir / "archive" / "M1" / "state-archive.json").write_text(
            json.dumps(
                {
                    "milestone": "M1",
                    "tasks": {
                        "T1": {
                            "id": "T1", "milestone": "M1", "status": "done", "owner_worker": "imp-1",
                            "completed_model": "model-retro", "created_at": "2026-12-16T01:00:00Z",
                            "verifications": [{"timestamp": "2026-12-16T01:06:00Z", "exit_code": 0, "duration_sec": 12.0, "owner_model": "model-retro"}],
                            "reviews": [],
                        },
                        "T2": {
                            "id": "T2", "milestone": "M1", "status": "done", "owner_worker": "imp-1",
                            "completed_model": "model-retro", "created_at": "2026-12-16T01:08:00Z",
                            "verifications": [{"timestamp": "2026-12-16T01:18:00Z", "exit_code": 0, "duration_sec": 8.0, "owner_model": "model-retro"}],
                            "reviews": [{"reviewer": "ver-1", "reviewer_model": "model-rev-retro", "result": "pass", "timestamp": "2026-12-16T01:21:00Z"}],
                        },
                    },
                    "workers": {
                        "imp-1": {"role": "implementer", "model": "model-retro", "milestone": "M1", "status": "killed"},
                        "ver-1": {"role": "verifier", "model": "model-rev-retro", "milestone": "M1", "status": "killed"},
                        "lead-m1": {"role": "lead", "model": "model-lead", "milestone": "M1", "status": "killed"},
                    },
                }
            ),
            encoding="utf-8",
        )
        (proj_dir / "archive" / "replan_log.jsonl").write_text(
            "\n".join(
                [
                    json.dumps({"timestamp": "2026-12-16T01:00:10Z", "action": "set-task-status", "target": "T1", "detail": "todo -> in_progress", "reason": "start"}),
                    json.dumps({"timestamp": "2026-12-16T01:10:00Z", "action": "set-task-status", "target": "T2", "detail": "todo -> in_progress", "reason": "next"}),
                    "not-valid-json-line",
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        retro_sched = proj_dir / "schedule.json"
        retro_state = {
            "schema_version": 4,
            "project": "RetroV10x",
            "depth": 2,
            "milestones": {
                "M1": {"id": "M1", "title": "Wave 1", "status": "closed", "active": False},
                "M2": {"id": "M2", "title": "Wave 2", "status": "active", "active": True},
            },
            "tasks": {
                "T1": {"id": "T1", "milestone": "M1", "status": "done", "deps": []},
                "T2": {"id": "T2", "milestone": "M1", "status": "done", "deps": ["T1"]},
                "T3": {
                    "id": "T3", "milestone": "M2", "status": "done", "deps": ["T2"],
                    "owner_worker": "imp-2", "completed_model": "model-retro",
                    "verifications": [{"timestamp": "2026-12-16T02:01:00Z", "exit_code": 0, "duration_sec": 5.0}],
                    "reviews": [],
                },
            },
            "workers": {
                "imp-2": {"role": "implementer", "model": "model-retro", "milestone": "M2", "status": "active"},
            },
            "archived_workers": ["imp-1", "ver-1", "lead-m1"],
            "replan_log": [],
        }
        retro_sched.write_text(json.dumps(retro_state, indent=2) + "\n", encoding="utf-8")
        retro_before_txt = retro_sched.read_text(encoding="utf-8")

        self.state_file = retro_sched
        # Bare model-stats is read-only on schedule.json yet returns full retroactive stats
        rc_ro, out_ro, err_ro = self.run_cli("model-stats")
        self.assertEqual(rc_ro, 0, err_ro)
        self.assertEqual(retro_sched.read_text(encoding="utf-8"), retro_before_txt)
        ro_payload = json.loads(out_ro)
        retro_m = ro_payload["models"]["model-retro"]
        self.assertEqual(retro_m["author_cost_tasks"], 3)
        # T1: 1000+1500=2500 in / 700 out; T2: 2000+600=2600 in / 650 out; T3: 3000 in / 600 out => 8100 in / 1950 out
        self.assertEqual(retro_m["pass0_input_tokens"], 8100)
        self.assertEqual(retro_m["pass0_output_tokens"], 1950)
        self.assertEqual(retro_m["effective_tokens_per_done_task"], round((8100 + 1950) / 3, 1))
        self.assertEqual(ro_payload["models"]["model-rev-retro"]["review_input_tokens"], 600)

        # model-stats --catalog updates catalog with USD AND backfills schedule.json
        retro_cat = proj_dir / "model-catalog.json"
        cat_m = v3_catalog_entry("Retro Model")
        cat_m["prompt_per_m"] = 2.0
        cat_m["completion_per_m"] = 10.0
        retro_cat.write_text(
            json.dumps({"schema_version": 4, "models": {"model-retro": cat_m}}, indent=2),
            encoding="utf-8",
        )
        rc_mc, _, err_mc = self.run_cli("model-stats", "--catalog", str(retro_cat))
        self.assertEqual(rc_mc, 0, err_mc)
        st_backfilled = self.load_state()
        self.assertEqual(st_backfilled["workers"]["imp-2"]["conversation_id"], "conv-imp-2")
        self.assertEqual(st_backfilled["tasks"]["T1"]["cost"]["total"]["input_tokens"], 2500)
        self.assertEqual(st_backfilled["tasks"]["T2"]["cost"]["total"]["input_tokens"], 2600)
        self.assertEqual(st_backfilled["tasks"]["T3"]["cost"]["total"]["input_tokens"], 3000)
        self.assertEqual(st_backfilled["milestones"]["M1"]["orchestration_overhead"]["input_tokens"], 400)
        cat_updated = json.loads(retro_cat.read_text(encoding="utf-8"))
        # ((8100 / 1e6) * 2.0 + (1950 / 1e6) * 10.0) / 3 = (0.0162 + 0.0195) / 3 = 0.0119
        self.assertAlmostEqual(
            cat_updated["models"]["model-retro"]["local_stats"]["effective_usd_per_done_task"],
            0.0119,
            places=6,
        )

        # handoff renders full reconstructed DAG costs & weighted critical path
        ho_path = proj_dir / "HANDOFF.md"
        rc_ho, _, err_ho = self.run_cli("handoff", "--out", str(ho_path))
        self.assertEqual(rc_ho, 0, err_ho)
        ho_text = ho_path.read_text(encoding="utf-8")
        self.assertIn("## Cost, Rework, and Critical Path", ho_text)
        self.assertIn("T1 -> T2 -> T3", ho_text)

    def test_v110_n4_rejects_negative_and_nonfinite_pricing_sentinels(self) -> None:
        from pm_track_lib.model_stats import (
            _extract_litellm_fields,
            _extract_openrouter_fields,
            _merge_catalog_model_stats,
        )

        for bad_or in (
            {"id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}},
            {"id": "openrouter/nan", "pricing": {"prompt": "nan", "completion": "0.00001"}},
            {"id": "openrouter/inf", "pricing": {"prompt": "inf", "completion": "0.00001"}},
        ):
            fields = _extract_openrouter_fields(bad_or["id"], bad_or)
            self.assertEqual(fields["pricing_note"], "unverified")
            self.assertNotIn("prompt_per_m", fields)
            self.assertNotIn("completion_per_m", fields)

        bad_ll = _extract_litellm_fields(
            "m-neg", "m-neg", {"input_cost_per_token": -0.0001, "output_cost_per_token": 0.0002}
        )
        self.assertEqual(bad_ll["pricing_note"], "unverified")
        self.assertNotIn("prompt_per_m", bad_ll)
        self.assertNotIn("completion_per_m", bad_ll)

        free_or = _extract_openrouter_fields(
            "free/model", {"id": "free/model", "pricing": {"prompt": "0", "completion": "0"}}
        )
        self.assertEqual(free_or["prompt_per_m"], 0.0)
        self.assertEqual(free_or["completion_per_m"], 0.0)
        self.assertEqual(free_or["pricing_note"], "$0.00/$0.00 per 1M tokens")

        summary = {
            "tasks_total": 1,
            "tasks_done": 1,
            "first_pass_done": 1,
            "total_rejection_rounds": 0,
            "verify_runs": 1,
            "verify_failures": 0,
            "reviews_total": 1,
            "reviews_rejected": 0,
            "author_cost_tasks": 1,
            "pass0_input_tokens": 1_000_000,
            "pass0_cache_read_tokens": 500_000,
            "pass0_output_tokens": 500_000,
        }
        neg_entry = v3_catalog_entry("Neg Priced")
        neg_entry["prompt_per_m"] = -1000000.0
        neg_entry["completion_per_m"] = -1000000.0
        _merge_catalog_model_stats(neg_entry, "NegProj", summary, "2026-12-16T00:00:00Z")
        self.assertNotIn("effective_usd_per_done_task", neg_entry["local_stats"])

        neg_cache_entry = v3_catalog_entry("Neg Cache")
        neg_cache_entry["prompt_per_m"] = 2.0
        neg_cache_entry["completion_per_m"] = 10.0
        neg_cache_entry["cache_read_per_m"] = -5.0
        _merge_catalog_model_stats(neg_cache_entry, "NegCacheProj", summary, "2026-12-16T00:00:00Z")
        self.assertAlmostEqual(
            neg_cache_entry["local_stats"]["effective_usd_per_done_task"], 7.0, places=6
        )

    def test_v110_o3_pricing_bool_negzero_resync_and_catalog_schema(self) -> None:
        import math
        from pm_track_lib.model_stats import _extract_litellm_fields, _extract_openrouter_fields
        from pm_track_lib.schema_check import check_catalog_schema

        # Booleans rejected before float() coercion
        bool_or = _extract_openrouter_fields(
            "openai/bool", {"id": "openai/bool", "pricing": {"prompt": True, "completion": "0.000001"}}
        )
        self.assertEqual(bool_or["pricing_note"], "unverified")
        self.assertNotIn("prompt_per_m", bool_or)
        self.assertNotIn("completion_per_m", bool_or)

        bool_ll = _extract_litellm_fields(
            "ll-bool", "ll-bool", {"input_cost_per_token": True, "output_cost_per_token": 0.000002}
        )
        self.assertEqual(bool_ll["pricing_note"], "unverified")
        self.assertNotIn("prompt_per_m", bool_ll)
        self.assertNotIn("completion_per_m", bool_ll)

        # -0.0 normalized to +0.0 without negative sign formatting
        nz_or = _extract_openrouter_fields(
            "openai/nz", {"id": "openai/nz", "pricing": {"prompt": "-0.0", "completion": "-0.0"}}
        )
        self.assertEqual(nz_or["pricing_note"], "$0.00/$0.00 per 1M tokens")
        self.assertEqual(math.copysign(1.0, nz_or["prompt_per_m"]), 1.0)
        self.assertEqual(math.copysign(1.0, nz_or["completion_per_m"]), 1.0)

        nz_ll = _extract_litellm_fields(
            "ll-nz", "ll-nz", {"input_cost_per_token": -0.0, "output_cost_per_token": -0.0}
        )
        self.assertEqual(nz_ll["pricing_note"], "$0.00/$0.00 per 1M tokens")
        self.assertEqual(math.copysign(1.0, nz_ll["prompt_per_m"]), 1.0)

        # check_catalog_schema rejects negative, boolean, non-numeric, and non-finite rate fields
        default_dims = {
            "planning_and_precision": "unknown",
            "agentic_coding": "unknown",
            "critique_discipline": "unknown",
        }
        for bad_key, bad_val in (
            ("prompt_per_m", -1.0),
            ("completion_per_m", -0.5),
            ("cache_read_per_m", -2.0),
            ("prompt_per_m", True),
            ("completion_per_m", "2.0"),
        ):
            bad_cat = self.root / f"bad_cat_{bad_key}_{type(bad_val).__name__}.json"
            bad_cat.write_text(
                json.dumps(
                    {
                        "schema_version": 4,
                        "models": {
                            "m-bad": {
                                "supports_vision": None,
                                "dimensions": dict(default_dims),
                                bad_key: bad_val,
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            conflicts = check_catalog_schema(bad_cat)
            self.assertTrue(conflicts, f"Expected schema conflict for {bad_key}={bad_val!r}")
            self.assertIn(bad_key, conflicts[0])

        # Stale valid catalog entry re-synced against OpenRouter "-1" pops stale numeric rate keys
        stale_iso = (datetime.now(timezone.utc) - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
        resync_cat = self.root / "resync_o3_cat.json"
        resync_cat.write_text(
            json.dumps(
                {
                    "schema_version": 4,
                    "models": {
                        "openrouter/auto": {
                            "vendor": "openrouter",
                            "pricing_note": "$5.00/$10.00 per 1M tokens",
                            "prompt_per_m": 5.0,
                            "completion_per_m": 10.0,
                            "supports_vision": None,
                            "dimensions": dict(default_dims),
                            "synced_at": stale_iso,
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        or_payload = {
            "data": [
                {
                    "id": "openrouter/auto",
                    "name": "Auto",
                    "context_length": 128000,
                    "pricing": {"prompt": "-1", "completion": "-1"},
                }
            ]
        }
        with MockCatalogServer({"/or": (200, or_payload), "/ll": (200, {})}) as base_url:
            rc_rs, _, err_rs = self.run_cli(
                "sync-models", "--models-json", json.dumps(["openrouter/auto"]),
                "--catalog", str(resync_cat),
                "--api-url", f"{base_url}/or",
                "--litellm-url", f"{base_url}/ll",
            )
        self.assertEqual(rc_rs, 0, err_rs)
        after_cat = json.loads(resync_cat.read_text(encoding="utf-8"))
        auto_entry = after_cat["models"]["openrouter/auto"]
        self.assertEqual(auto_entry["pricing_note"], "unverified")
        self.assertNotIn("prompt_per_m", auto_entry)
        self.assertNotIn("completion_per_m", auto_entry)
        self.assertEqual(check_catalog_schema(resync_cat), [])


if __name__ == "__main__":
    unittest.main()
