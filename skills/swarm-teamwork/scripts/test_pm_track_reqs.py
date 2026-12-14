#!/usr/bin/env python3
"""Unit tests for requirement anchor, cost-tiered changes, sample brake, and tiered sources."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pm_track  # noqa: E402
from test_pm_track import PMTrackTestBase  # noqa: E402


class TestPMTrackReqsAndSources(PMTrackTestBase):
    """Tests for lock-request, add-req, update-req, confirm-intent, add-source, and validation."""

    def test_lock_request_write_once_hash_refresh_and_tamper_detection(self) -> None:
        self.init_default(depth=1)
        req_file = self.root / "REQUEST.md"
        req_file.write_text("# Request\nGoal: Build parser.\n", encoding="utf-8")

        rc, out, err = self.run_cli(
            "lock-request", "--goal", "Build deterministic CSV parser.",
            "--request-file", str(req_file),
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("Locked request anchor", out)

        state = self.load_state()
        anchor = state["request_anchor"]
        self.assertTrue(anchor["locked"])
        self.assertEqual(anchor["core_goal"], "Build deterministic CSV parser.")
        self.assertEqual(anchor["request_sha256"], pm_track.compute_file_sha256(req_file))
        self.assertEqual(state["replan_log"][-1]["action"], "lock-request")

        # Validate passes while REQUEST.md matches stored hash
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Changing core_goal is unconditionally rejected with zero --force flag
        rc_chg, _, err_chg = self.run_cli(
            "lock-request", "--goal", "Build a completely different 3D renderer."
        )
        self.assertEqual(rc_chg, 1)
        self.assertIn("Core one-sentence goal is locked and cannot be changed in this project.", err_chg)

        # Same goal without --refresh-hash or without --reason is rejected
        self.assertEqual(
            self.run_cli("lock-request", "--goal", "Build deterministic CSV parser.")[0], 1
        )
        self.assertEqual(
            self.run_cli(
                "lock-request", "--goal", "Build deterministic CSV parser.", "--refresh-hash"
            )[0],
            1,
        )

        # Modifying REQUEST.md triggers [request] SHA-256 mismatch in validate
        req_file.write_text("# Request\nGoal: Build parser.\nAdded detail: UTF-8 BOM.\n", encoding="utf-8")
        rc_val, _, err_val = self.run_cli("validate")
        self.assertEqual(rc_val, 1)
        self.assertIn("[request]", err_val)
        self.assertIn("SHA-256 mismatch", err_val)

        # Refreshing hash with exact same core goal, --refresh-hash, and --reason passes
        rc_ref, out_ref, err_ref = self.run_cli(
            "lock-request",
            "--goal", "Build deterministic CSV parser.",
            "--refresh-hash",
            "--reason", "User clarified UTF-8 BOM handling",
        )
        self.assertEqual(rc_ref, 0, err_ref)
        self.assertIn("Refreshed request file SHA-256", out_ref)
        state2 = self.load_state()
        self.assertEqual(state2["request_anchor"]["request_sha256"], pm_track.compute_file_sha256(req_file))
        self.assertEqual(state2["replan_log"][-1]["action"], "refresh-request-hash")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_add_req_traceability_wont_rejection_orphan_catch_and_check_completion(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Sample", "--active", "--user-check")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Build")

        # Register requirements before lock (no --reason required before lock)
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Parse RFC 4180 CSV")[0], 0
        )
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-W1", "--kind", "wont", "--title", "Do not add GUI")[0], 0
        )
        # Duplicate ID rejected
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Dup")[0], 1
        )

        # Link tasks: wont and unknown reqs rejected
        rc_w, _, err_w = self.run_cli(
            "add-task", "--id", "T-BAD", "--milestone", "M0", "--title", "GUI",
            "--owner-worker", "impl-1", "--files", "src/gui.py", "--reqs", "REQ-W1",
        )
        self.assertEqual(rc_w, 1)
        self.assertIn("wont", err_w)
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-UNK", "--milestone", "M0", "--title", "Unk",
                "--owner-worker", "impl-1", "--files", "src/u.py", "--reqs", "REQ-999",
            )[0],
            1,
        )

        # Add valid linked task and one unlinked task
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M0", "--title", "Parser core",
                "--owner-worker", "impl-1", "--files", "src/parser.py", "--reqs", "REQ-1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M0", "--title", "Helper",
                "--owner-worker", "impl-1", "--files", "src/helper.py",
            )[0],
            0,
        )

        # Validate passes and warns on unlinked task T-02
        rc_v, _, err_v = self.run_cli("validate")
        self.assertEqual(rc_v, 0)
        self.assertIn("WARNING: [requirements] Task 'T-02' is not linked to any requirement ID (--reqs).", err_v)

        # Cancelling T-01 leaves active must REQ-1 orphaned -> validate fails
        self.assertEqual(
            self.run_cli("cancel-task", "--id", "T-01", "--reason", "replacing")[0], 0
        )
        rc_orph, _, err_orph = self.run_cli("validate")
        self.assertEqual(rc_orph, 1)
        self.assertIn("[requirements] Active 'must' requirement 'REQ-1' has no active linked task.", err_orph)

        # Re-link T-02 to REQ-1 via update-task
        self.assertEqual(
            self.run_cli("update-task", "--id", "T-02", "--reqs", "REQ-1", "--reason", "cover REQ-1")[0], 0
        )
        self.assertEqual(self.run_cli("validate")[0], 0)

        # validate --check-completion fails until locked, confirmed, and all active must reqs have a done task
        rc_cc1, _, err_cc1 = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_cc1, 1)
        self.assertIn("[completion] Request anchor is not locked", err_cc1)
        self.assertIn("[completion] Milestone 'M0' has unconfirmed --user-check intent", err_cc1)
        self.assertIn("[completion] Active 'must' requirement 'REQ-1' has no done task", err_cc1)

        # Lock request -> adding new req now requires --reason
        self.assertEqual(
            self.run_cli("lock-request", "--goal", "Build CSV parser.")[0], 0
        )
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-2", "--kind", "should", "--title", "Stream mode")[0], 1
        )
        self.assertEqual(
            self.run_cli(
                "add-req", "--id", "REQ-2", "--kind", "should", "--title", "Stream mode",
                "--reason", "Added optional streaming requirement",
            )[0],
            0,
        )

        # Confirm intent and complete T-02 -> validate --check-completion now passes
        self.assertEqual(
            self.run_cli("confirm-intent", "--milestone", "M0", "--note", "Sample approved")[0], 0
        )
        self.complete_task("T-02")
        rc_cc2, out_cc2, err_cc2 = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_cc2, 0, err_cc2)
        self.assertIn("OK:", out_cc2)

    def test_update_req_cost_tiers_reopen_and_keep_done_rules(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Wave 3", "--active")
        self.run_cli("add-req", "--id", "REQ-LOW", "--kind", "must", "--title", "Low req")
        self.run_cli("add-req", "--id", "REQ-MED", "--kind", "must", "--title", "Med req")
        self.run_cli("add-req", "--id", "REQ-HIGH", "--kind", "must", "--title", "High req")

        # Low-cost requirement: linked only to a todo task -> updates directly with --reason
        self.run_cli(
            "add-task", "--id", "T-LOW", "--milestone", "M1", "--title", "Low task",
            "--owner-worker", "impl-1", "--files", "src/low.py", "--reqs", "REQ-LOW",
        )
        rc_dry, out_dry, err_dry = self.run_cli(
            "update-req", "--id", "REQ-LOW", "--title", "Low req v2",
            "--reason", "clarify", "--dry-run",
        )
        self.assertEqual(rc_dry, 0, err_dry)
        self.assertEqual(json.loads(out_dry)["cost_tier"], "low")
        self.assertEqual(self.load_state()["requirements"]["REQ-LOW"]["title"], "Low req")

        rc_low, _, err_low = self.run_cli(
            "update-req", "--id", "REQ-LOW", "--title", "Low req v2", "--reason", "clarify"
        )
        self.assertEqual(rc_low, 0, err_low)
        self.assertEqual(self.load_state()["requirements"]["REQ-LOW"]["title"], "Low req v2")

        # Build done tasks so total_done_load >= 6:
        # T-M1 (routine=1, M1, REQ-MED), T-H1 (hard=3, M1, REQ-HIGH) -> T-H2 (hard=3, M2, dep T-H1)
        self.run_cli(
            "add-task", "--id", "T-M1", "--milestone", "M1", "--title", "Med task",
            "--owner-worker", "impl-1", "--files", "src/med.py", "--complexity", "routine", "--reqs", "REQ-MED",
        )
        self.run_cli(
            "add-task", "--id", "T-H1", "--milestone", "M1", "--title", "High base",
            "--owner-worker", "impl-1", "--files", "src/h1.py", "--complexity", "hard", "--reqs", "REQ-HIGH",
        )
        self.run_cli(
            "add-task", "--id", "T-H2", "--milestone", "M2", "--title", "High downstream",
            "--owner-worker", "impl-1", "--files", "src/h2.py", "--complexity", "hard", "--deps", "T-H1",
        )
        self.complete_task("T-LOW")
        self.complete_task("T-M1")
        self.complete_task("T-H1")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "10")[0], 0)
        self.complete_task("T-H2")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M2", "--seq", "20")[0], 0)

        # Medium cost on REQ-MED (rework_load=1 out of total_done_load=9, 1 closed milestone M1)
        rc_m_no, out_m_no, err_m_no = self.run_cli(
            "update-req", "--id", "REQ-MED", "--title", "Med req changed", "--reason", "new detail"
        )
        self.assertEqual(rc_m_no, 1)
        bill_med = json.loads(out_m_no)
        self.assertEqual(bill_med["cost_tier"], "medium")
        self.assertEqual(bill_med["affected_done_or_review"], ["T-M1"])
        self.assertEqual(bill_med["affected_closed_milestones"], ["M1"])
        self.assertIn("medium rework cost", err_m_no)

        # Medium with --confirm-cost medium but without --reopen-affected or --keep-done -> rejected
        self.assertEqual(
            self.run_cli(
                "update-req", "--id", "REQ-MED", "--title", "Med req changed",
                "--reason", "new detail", "--confirm-cost", "medium",
            )[0],
            1,
        )

        # --keep-done rejected when changing --title or moving to wont
        rc_kd_bad, _, err_kd_bad = self.run_cli(
            "update-req", "--id", "REQ-MED", "--title", "Med req changed",
            "--reason", "new detail", "--confirm-cost", "medium", "--keep-done",
        )
        self.assertEqual(rc_kd_bad, 1)
        self.assertIn("--keep-done", err_kd_bad)
        self.assertEqual(
            self.run_cli(
                "update-req", "--id", "REQ-MED", "--kind", "wont",
                "--reason", "exclude", "--confirm-cost", "medium", "--keep-done",
            )[0],
            1,
        )

        # --keep-done allowed when relaxing must -> should without title change
        rc_kd_ok, _, err_kd_ok = self.run_cli(
            "update-req", "--id", "REQ-MED", "--kind", "should",
            "--reason", "relax priority", "--confirm-cost", "medium", "--keep-done",
        )
        self.assertEqual(rc_kd_ok, 0, err_kd_ok)
        st_kd = self.load_state()
        self.assertEqual(st_kd["requirements"]["REQ-MED"]["kind"], "should")
        self.assertEqual(st_kd["tasks"]["T-M1"]["status"], "done")
        self.assertEqual(st_kd["milestones"]["M1"]["status"], "closed")

        # Medium with --confirm-cost medium --reopen-affected resets T-M1 and reopens M1
        rc_m_re, _, err_m_re = self.run_cli(
            "update-req", "--id", "REQ-MED", "--title", "Med req v2",
            "--reason", "user approved rework", "--confirm-cost", "medium", "--reopen-affected",
        )
        self.assertEqual(rc_m_re, 0, err_m_re)
        st_re = self.load_state()
        self.assertEqual(st_re["tasks"]["T-M1"]["status"], "todo")
        self.assertEqual(st_re["tasks"]["T-M1"]["reopen_count"], 1)
        self.assertEqual(st_re["tasks"]["T-M1"]["reopened_reason"], "user approved rework")
        self.assertTrue(st_re["tasks"]["T-M1"]["reopened_at"])
        self.assertEqual(st_re["milestones"]["M1"]["status"], "active")
        self.assertTrue(st_re["milestones"]["M1"]["active"])

        # Re-close M1 after completing T-M1 so M1 and M2 are both closed for high-cost test
        self.complete_task("T-M1")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "25")[0], 0)

        # High cost on REQ-HIGH: affects 2 closed milestones (M1, M2) and rework_load=6 > 0.5*9
        rc_h_no, out_h_no, err_h_no = self.run_cli(
            "update-req", "--id", "REQ-HIGH", "--kind", "wont",
            "--reason", "major pivot", "--confirm-cost", "medium", "--reopen-affected",
        )
        self.assertEqual(rc_h_no, 1)
        bill_high = json.loads(out_h_no)
        self.assertEqual(bill_high["cost_tier"], "high")
        self.assertEqual(bill_high["affected_done_or_review"], ["T-H1", "T-H2"])
        self.assertEqual(bill_high["affected_closed_milestones"], ["M1", "M2"])
        self.assertIn("high rework cost", err_h_no)

        # High cost passes with --confirm-cost high --reopen-affected, reopens M1+M2 and removes REQ-HIGH from tasks
        rc_h_ok, _, err_h_ok = self.run_cli(
            "update-req", "--id", "REQ-HIGH", "--kind", "wont",
            "--reason", "explicitly approved pivot", "--confirm-cost", "high", "--reopen-affected",
        )
        self.assertEqual(rc_h_ok, 0, err_h_ok)
        st_h = self.load_state()
        self.assertEqual(st_h["tasks"]["T-H1"]["status"], "todo")
        self.assertEqual(st_h["tasks"]["T-H2"]["status"], "todo")
        self.assertNotIn("REQ-HIGH", st_h["tasks"]["T-H1"]["reqs"])
        self.assertEqual(st_h["milestones"]["M1"]["status"], "active")
        self.assertEqual(st_h["milestones"]["M2"]["status"], "active")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_early_sample_brake_blocks_close_and_later_milestones(self) -> None:
        self.init_default(depth=1)
        self.assertEqual(
            self.run_cli("add-milestone", "--id", "M0", "--title", "Sample Slice", "--active", "--user-check")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("add-milestone", "--id", "M1", "--title", "Full Scale", "--active")[0], 0
        )
        self.run_cli(
            "add-task", "--id", "T-S0", "--milestone", "M0", "--title", "Sample task",
            "--owner-worker", "impl-1", "--files", "src/sample.py",
        )
        self.run_cli(
            "add-task", "--id", "T-M1", "--milestone", "M1", "--title", "Scale task",
            "--owner-worker", "impl-2", "--files", "src/scale.py",
        )

        # Tasks inside M0 can start, but tasks in M1 cannot start while M0 is unconfirmed
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-S0", "--status", "in_progress")[0], 0
        )
        rc_blk, _, err_blk = self.run_cli(
            "set-task-status", "--id", "T-M1", "--status", "in_progress"
        )
        self.assertEqual(rc_blk, 1)
        self.assertIn("confirm-intent", err_blk)

        # Even after completing T-S0, close-milestone M0 is blocked EVEN WITH --force
        self.complete_task("T-S0")
        rc_cf, _, err_cf = self.run_cli("close-milestone", "--id", "M0", "--force", "--seq", "5")
        self.assertEqual(rc_cf, 1)
        self.assertIn("confirm-intent", err_cf)

        # confirm-intent rejects milestones without --user-check
        self.assertEqual(
            self.run_cli("confirm-intent", "--milestone", "M1", "--note", "not user check")[0], 1
        )

        # Confirm intent on M0 -> unblocks close-milestone M0 and starting T-M1
        rc_ci, _, err_ci = self.run_cli(
            "confirm-intent", "--milestone", "M0", "--note", "User checked sample output"
        )
        self.assertEqual(rc_ci, 0, err_ci)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M0", "--seq", "6")[0], 0)
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-M1", "--status", "in_progress")[0], 0
        )

    def test_tiered_sources_blocked_domains_validation_warnings_and_render_handoff(self) -> None:
        self.assertEqual(
            self.run_cli(
                "init", "--project", "BenchProj", "--depth", "1",
                "--integrity-mode", "benchmark",
                "--blocked-domains", "bad-mirror.example, spam.test",
            )[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M0", "--title", "Sample", "--active", "--user-check")
        self.run_cli("lock-request", "--goal", "Verify algorithm against primary paper.")

        # Blocked domain and subdomain rejected
        rc_b1, _, err_b1 = self.run_cli(
            "add-source", "--id", "SRC-BAD1", "--tier", "2",
            "--locator", "https://bad-mirror.example/paper", "--title", "Mirror",
        )
        self.assertEqual(rc_b1, 1)
        self.assertIn("blocked domain", err_b1)
        self.assertEqual(
            self.run_cli(
                "add-source", "--id", "SRC-BAD2", "--tier", "3",
                "--locator", "http://sub.spam.test/post", "--title", "Subdomain",
            )[0],
            1,
        )

        # Non-HTTP locators (DOI, local path) and allowed URLs pass
        self.assertEqual(
            self.run_cli(
                "add-source", "--id", "SRC-T1", "--tier", "1",
                "--locator", "DOI:10.1000/primary-spec", "--title", "Primary Paper",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-source", "--id", "SRC-T2", "--tier", "2",
                "--locator", "https://docs.python.org/3/", "--title", "Python Docs",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-source", "--id", "SRC-T3", "--tier", "3",
                "--locator", "https://forum.example.org/thread/1", "--title", "Community Hint",
            )[0],
            0,
        )
        st = self.load_state()
        self.assertTrue(st["sources"]["SRC-T1"]["verified"])
        self.assertTrue(st["sources"]["SRC-T2"]["verified"])
        self.assertFalse(st["sources"]["SRC-T3"]["verified"])

        # Invalid --verified-by rejected (Tier 2 source ID, missing file, empty file)
        empty_log = self.root / "empty.log"
        empty_log.write_text("", encoding="utf-8")
        for bad_vb in ("SRC-T2", "missing.log", str(empty_log)):
            self.assertEqual(
                self.run_cli(
                    "add-source", "--id", "SRC-T3", "--tier", "3",
                    "--locator", "https://forum.example.org/thread/1",
                    "--title", "Community Hint", "--verified-by", bad_vb,
                )[0],
                1,
            )

        # Active must requirement or done task relying ONLY on unverified Tier 3 fails validate
        self.assertEqual(
            self.run_cli(
                "add-req", "--id", "REQ-1", "--kind", "must", "--title", "Formula match",
                "--sources", "SRC-T3", "--reason", "Add formula requirement",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-req", "--id", "REQ-W1", "--kind", "wont", "--title", "Skip legacy format",
                "--reason", "Explicit exclusion",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M0", "--title", "Implement formula",
                "--owner-worker", "impl-1", "--files", "src/formula.py",
                "--reqs", "REQ-1", "--sources", "SRC-T3",
            )[0],
            0,
        )
        self.complete_task("T-01")
        rc_t3, _, err_t3 = self.run_cli("validate")
        self.assertEqual(rc_t3, 1)
        self.assertIn("Active 'must' requirement 'REQ-1' relies only on unverified Tier 3", err_t3)
        self.assertIn("Done task 'T-01' relies only on unverified Tier 3", err_t3)

        # Verify SRC-T3 using a non-empty probe log path -> validate passes
        probe_log = self.root / "probe.log"
        probe_log.write_text("probe ok: matched formula output\n", encoding="utf-8")
        rc_up1, _, err_up1 = self.run_cli(
            "add-source", "--id", "SRC-T3", "--tier", "3",
            "--locator", "https://forum.example.org/thread/1",
            "--title", "Community Hint", "--verified-by", str(probe_log),
        )
        self.assertEqual(rc_up1, 0, err_up1)
        self.assertTrue(self.load_state()["sources"]["SRC-T3"]["verified"])
        rc_v_ok, _, err_v_ok = self.run_cli("validate")
        self.assertEqual(rc_v_ok, 0, err_v_ok)
        # Benchmark mode warns because T-01 has no Tier 1 primary source
        self.assertIn("WARNING: [sources] Done task 'T-01' in benchmark mode has no Tier 1 primary source.", err_v_ok)

        # Also verify updating Tier 3 with a Tier 1 source ID works
        self.assertEqual(
            self.run_cli(
                "add-source", "--id", "SRC-T3B", "--tier", "3",
                "--locator", "https://forum.example.org/thread/2",
                "--title", "Hint 2", "--verified-by", "SRC-T1",
            )[0],
            0,
        )
        self.assertTrue(self.load_state()["sources"]["SRC-T3B"]["verified"])

        # Add Tier-2-only done task in benchmark mode -> emits benchmark warning
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M0", "--title", "Docs ref",
                "--owner-worker", "impl-1", "--files", "src/docs_ref.py",
                "--reqs", "REQ-1", "--sources", "SRC-T2",
            )[0],
            0,
        )
        self.complete_task("T-02")
        rc_bwarn, _, err_bwarn = self.run_cli("validate")
        self.assertEqual(rc_bwarn, 0)
        self.assertIn("WARNING: [sources] Done task 'T-02' in benchmark mode has no Tier 1 primary source.", err_bwarn)

        # Catalog source_tier validation in check-schema and warning in add-worker
        cat_ok = self.root / "cat_t3.json"
        cat_ok.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "models": {
                        "comm-model": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "source_tier": 3,
                            "dimensions": {
                                "planning_and_precision": "standard",
                                "agentic_coding": "standard",
                                "critique_discipline": "standard",
                                "long_context_recall": "standard",
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        self.assertEqual(self.run_cli("check-schema", "--catalog", str(cat_ok))[0], 0)
        rc_aw, _, err_aw = self.run_cli(
            "add-worker", "--name", "w-t3", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "comm-model", "--workspace", "share",
            "--catalog", str(cat_ok),
        )
        self.assertEqual(rc_aw, 0, err_aw)
        self.assertIn("WARNING: [sources]", err_aw)
        self.assertIn("source_tier 3", err_aw)

        cat_bad = self.root / "cat_bad_tier.json"
        cat_bad.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "models": {
                        "bad-model": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "source_tier": True,
                            "dimensions": {
                                "planning_and_precision": "standard",
                                "agentic_coding": "standard",
                                "critique_discipline": "standard",
                                "long_context_recall": "standard",
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        rc_cb, _, err_cb = self.run_cli("check-schema", "--no-schedule", "--catalog", str(cat_bad))
        self.assertEqual(rc_cb, 1)
        self.assertIn("source_tier", err_cb)

        # Render PROGRESS.md and HANDOFF.md and verify new sections + zero banned punctuation
        rc_r, _, err_r = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(rc_r, 0, err_r)
        md = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("| Locked Core Goal | Verify algorithm against primary paper. (provisional pending user-check) |", md)
        self.assertIn("| MUST Requirements Verified | `1/1` |", md)
        self.assertIn("### Requirements Summary", md)
        self.assertIn("REQ-W1", md)
        self.assertIn("### External Sources", md)
        self.assertIn("SRC-T1", md)
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

        handoff_file = self.root / "HANDOFF.md"
        rc_h, _, err_h = self.run_cli("handoff", "--out", str(handoff_file))
        self.assertEqual(rc_h, 0, err_h)
        h_md = handoff_file.read_text(encoding="utf-8")
        self.assertIn("Verify algorithm against primary paper.", h_md)
        self.assertIn("Unconfirmed user-check milestones: `M0`", h_md)
        self.assertIn("Active MUST requirements:", h_md)
        self.assertIn("Active WONT exclusions:", h_md)
        self.assertIn("## External Sources", h_md)
        self.assertNotIn("\x21", h_md)
        self.assertNotIn("\u2014", h_md)

    def test_out_of_band_anchor_mirror_tamper_detection(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Build",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        req_file = self.root / "REQUEST.md"
        req_file.write_text("# Request\nGoal: Exact core goal.\n", encoding="utf-8")

        rc_lock, _, err_lock = self.run_cli(
            "lock-request", "--goal", "Exact core goal.", "--request-file", str(req_file)
        )
        self.assertEqual(rc_lock, 0, err_lock)
        mirror_path = pm_track.get_anchor_mirror_path(self.state_file)
        self.assertTrue(mirror_path.is_file())
        mirror_data = json.loads(mirror_path.read_text(encoding="utf-8"))
        self.assertEqual(mirror_data["core_goal"], "Exact core goal.")
        self.assertEqual(mirror_data["request_sha256"], pm_track.compute_file_sha256(req_file))
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Tamper 1: manually edit schedule.json to alter core_goal -> validate and complete-task fail
        good_raw = self.state_file.read_text(encoding="utf-8")
        tampered = json.loads(good_raw)
        tampered["request_anchor"]["core_goal"] = "Quietly altered goal."
        self.state_file.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
        rc_t1, _, err_t1 = self.run_cli("validate")
        self.assertEqual(rc_t1, 1)
        self.assertIn("[request] schedule.json request_anchor does not match external anchor record", err_t1)

        rc_ct, _, err_ct = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_ct, 1)
        self.assertIn("external anchor record", err_ct)

        # Tamper 2: manually set locked = False -> validate fails
        tampered2 = json.loads(good_raw)
        tampered2["request_anchor"]["locked"] = False
        self.state_file.write_text(json.dumps(tampered2, indent=2), encoding="utf-8")
        rc_t2, _, err_t2 = self.run_cli("validate")
        self.assertEqual(rc_t2, 1)
        self.assertIn("external anchor record", err_t2)

        # Restore schedule.json and refresh hash via add-req --request-file -> mirror syncs cleanly
        self.state_file.write_text(good_raw, encoding="utf-8")
        req_file.write_text("# Request\nGoal: Exact core goal.\nDetail: added REQ-1.\n", encoding="utf-8")
        rc_ar, _, err_ar = self.run_cli(
            "add-req", "--id", "REQ-1", "--kind", "should", "--title", "Extra detail",
            "--reason", "User clarified detail", "--request-file", str(req_file),
        )
        self.assertEqual(rc_ar, 0, err_ar)
        self.assertEqual(self.run_cli("validate")[0], 0)
        self.assertEqual(
            json.loads(mirror_path.read_text(encoding="utf-8"))["request_sha256"],
            pm_track.compute_file_sha256(req_file),
        )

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

        pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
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
            self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-1", "--result", "pass")[0],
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
            "complete-task", "--id", "T-03", "--reviewer", "ver-1",
            "--skip-file-check", "--reason", "non-git deliverable",
        )
        self.assertEqual(rc_skip_ct, 0, err_skip_ct)
        self.assertEqual(self.load_state()["replan_log"][-1]["action"], "skip-file-check")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_provisional_m0_anchor_revisions_and_auto_promotion(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Sample", "--active", "--user-check")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Build")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Core output")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M0", "--title", "Sample slice",
            "--owner-worker", "impl-1", "--files", "src/sample.py", "--reqs", "REQ-1",
        )
        req_file = self.root / "REQUEST.md"
        req_file.write_text("# Request\nInitial draft.\n", encoding="utf-8")

        rc_l1, out_l1, err_l1 = self.run_cli(
            "lock-request", "--goal", "Initial draft goal.", "--request-file", str(req_file)
        )
        self.assertEqual(rc_l1, 0, err_l1)
        self.assertIn("provisional", out_l1)
        anchor1 = self.load_state()["request_anchor"]
        self.assertTrue(anchor1["locked"])
        self.assertTrue(anchor1["provisional"])
        self.assertEqual(anchor1["baseline_must"], {})

        # Render and handoff mark provisional anchor; check-completion rejects provisional anchor
        self.assertEqual(self.run_cli("render", "--out", str(self.progress_file))[0], 0)
        self.assertIn("(provisional pending user-check)", self.progress_file.read_text(encoding="utf-8"))
        handoff_p = self.root / "HANDOFF_PROV.md"
        self.assertEqual(self.run_cli("handoff", "--out", str(handoff_p))[0], 0)
        self.assertIn("(provisional pending user-check)", handoff_p.read_text(encoding="utf-8"))
        self.complete_task("T-01")
        rc_cc_prov, _, err_cc_prov = self.run_cli("validate", "--check-completion")
        self.assertEqual(rc_cc_prov, 1)
        self.assertIn("provisional", err_cc_prov)

        # Revising provisional goal requires --reason
        self.assertEqual(self.run_cli("lock-request", "--goal", "Revised draft goal.")[0], 1)
        req_file.write_text("# Request\nRevised draft.\n", encoding="utf-8")
        rc_rev, _, err_rev = self.run_cli(
            "lock-request", "--goal", "Revised draft goal.",
            "--request-file", str(req_file), "--reason", "User clarified sample direction",
        )
        self.assertEqual(rc_rev, 0, err_rev)
        st_rev = self.load_state()
        self.assertEqual(st_rev["request_anchor"]["core_goal"], "Revised draft goal.")
        self.assertTrue(st_rev["request_anchor"]["provisional"])
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Mirror catches tampering with provisional flag
        good_raw = self.state_file.read_text(encoding="utf-8")
        bad_prov = json.loads(good_raw)
        bad_prov["request_anchor"]["provisional"] = False
        self.state_file.write_text(json.dumps(bad_prov, indent=2), encoding="utf-8")
        rc_tp, _, err_tp = self.run_cli("validate")
        self.assertEqual(rc_tp, 1)
        self.assertIn("provisional flag mismatch", err_tp)
        self.state_file.write_text(good_raw, encoding="utf-8")

        # confirm-intent with --goal updates goal and auto-promotes to permanent lock + baseline_must
        rc_ci, _, err_ci = self.run_cli(
            "confirm-intent", "--milestone", "M0", "--note", "Sample approved",
            "--goal", "Final locked goal.", "--reason", "Finalized after M0 review",
        )
        self.assertEqual(rc_ci, 0, err_ci)
        st_fin = self.load_state()
        anc_fin = st_fin["request_anchor"]
        self.assertTrue(anc_fin["locked"])
        self.assertFalse(anc_fin["provisional"])
        self.assertEqual(anc_fin["core_goal"], "Final locked goal.")
        self.assertEqual(anc_fin["baseline_must"], {"REQ-1": "Core output"})
        self.assertEqual(st_fin["replan_log"][-1]["action"], "finalize-request-anchor")

        # Mirror catches baseline_must tampering
        fin_raw = self.state_file.read_text(encoding="utf-8")
        bad_bm = json.loads(fin_raw)
        bad_bm["request_anchor"]["baseline_must"] = {}
        self.state_file.write_text(json.dumps(bad_bm, indent=2), encoding="utf-8")
        rc_bm, _, err_bm = self.run_cli("validate")
        self.assertEqual(rc_bm, 1)
        self.assertIn("baseline_must mismatch", err_bm)
        self.state_file.write_text(fin_raw, encoding="utf-8")

        # Subsequent goal changes are strictly rejected on both lock-request and confirm-intent
        self.assertEqual(self.run_cli("lock-request", "--goal", "Pivoted goal.", "--reason", "pivot")[0], 1)
        self.assertEqual(
            self.run_cli("confirm-intent", "--milestone", "M0", "--note", "recheck", "--goal", "Pivoted goal.")[0],
            1,
        )
        self.assertEqual(self.run_cli("render", "--out", str(self.progress_file))[0], 0)
        self.assertNotIn("(provisional pending user-check)", self.progress_file.read_text(encoding="utf-8"))
        self.assertEqual(self.run_cli("validate", "--check-completion")[0], 0)

        # Completion check rejects a permanently locked project with zero active must requirements
        empty_state = self.root / "no_must_schedule.json"
        self.assertEqual(
            pm_track.main(["-f", str(empty_state), "init", "--project", "NoMust", "--depth", "1"]), 0
        )
        self.assertEqual(
            pm_track.main(["-f", str(empty_state), "lock-request", "--goal", "Goal without reqs."]), 0
        )
        proc_nm = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"), "-f", str(empty_state), "validate", "--check-completion"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_nm.returncode, 1)
        self.assertIn("At least one active 'must' requirement", proc_nm.stderr)

    def test_baseline_must_hollow_out_and_cumulative_rework_drift(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Feature A")
        self.run_cli("add-req", "--id", "REQ-2", "--kind", "must", "--title", "Feature B")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Impl A",
            "--owner-worker", "impl-1", "--files", "src/a.py", "--reqs", "REQ-1",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Impl B",
            "--owner-worker", "impl-1", "--files", "src/b.py", "--reqs", "REQ-2",
        )
        self.assertEqual(self.run_cli("lock-request", "--goal", "Deliver A and B.")[0], 0)
        self.assertEqual(
            self.load_state()["request_anchor"]["baseline_must"],
            {"REQ-1": "Feature A", "REQ-2": "Feature B"},
        )

        # Dropping 1 of 2 baseline must requirements (50% erosion) escalates to high cost even before done tasks
        rc_d1, out_d1, _ = self.run_cli(
            "update-req", "--id", "REQ-2", "--status", "dropped", "--reason", "cut B", "--dry-run"
        )
        self.assertEqual(rc_d1, 0)
        bill1 = json.loads(out_d1)
        self.assertEqual(bill1["cost_tier"], "high")
        self.assertEqual(bill1["baseline_must_total"], 2)
        self.assertEqual(bill1["baseline_must_remaining"], 1)
        self.assertEqual(
            self.run_cli("update-req", "--id", "REQ-2", "--status", "dropped", "--reason", "cut B")[0], 1
        )
        rc_ok1, _, err_ok1 = self.run_cli(
            "update-req", "--id", "REQ-2", "--status", "dropped", "--reason", "cut B", "--confirm-cost", "high"
        )
        self.assertEqual(rc_ok1, 0, err_ok1)

        # Dropping or demoting the last baseline must requirement is unconditionally rejected
        rc_last, _, err_last = self.run_cli(
            "update-req", "--id", "REQ-1", "--status", "dropped",
            "--reason", "cut A too", "--confirm-cost", "high",
        )
        self.assertEqual(rc_last, 1)
        self.assertIn("Cannot drop or demote all baseline 'must' requirements", err_last)
        rc_demote, _, err_demote = self.run_cli(
            "update-req", "--id", "REQ-1", "--kind", "should",
            "--reason", "demote A", "--confirm-cost", "high",
        )
        self.assertEqual(rc_demote, 1)
        self.assertIn("Cannot drop or demote all baseline 'must' requirements", err_demote)

        # Cumulative rework exceeding 50% of peak_done_load escalates second medium rework to high
        cum_state = self.root / "cum_schedule.json"
        def _run_cum(*argv: str) -> tuple[int, str, str]:
            proc = subprocess.run(
                [sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"), "-f", str(cum_state), *argv],
                capture_output=True, text=True, check=False, env=dict(os.environ),
            )
            return proc.returncode, proc.stdout, proc.stderr

        self.assertEqual(_run_cum("init", "--project", "CumDrift", "--depth", "1")[0], 0)
        self.assertEqual(_run_cum("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)
        for suffix in ("A", "B", "C"):
            self.assertEqual(_run_cum("add-req", "--id", f"REQ-{suffix}", "--kind", "must", "--title", f"Req {suffix}")[0], 0)
            self.assertEqual(
                _run_cum(
                    "add-task", "--id", f"T-{suffix}", "--milestone", "M1", "--title", f"Task {suffix}",
                    "--owner-worker", "impl-1", "--files", f"src/{suffix.lower()}.py",
                    "--complexity", "coupled", "--reqs", f"REQ-{suffix}",
                )[0],
                0,
            )
            pass_cmd = f'"{sys.executable}" -c "print(\'ok\')"'
            self.assertEqual(_run_cum("run-verify", "--task", f"T-{suffix}", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0], 0)
            self.assertEqual(_run_cum("complete-task", "--id", f"T-{suffix}", "--reviewer", "ver-1")[0], 0)
        self.assertEqual(_run_cum("lock-request", "--goal", "Build A, B, and C.")[0], 0)

        # First rework: 2 / 6 <= 50% -> medium passes
        rc_r1, _, err_r1 = _run_cum(
            "update-req", "--id", "REQ-A", "--title", "Req A v2",
            "--reason", "rework 1", "--confirm-cost", "medium", "--reopen-affected",
        )
        self.assertEqual(rc_r1, 0, err_r1)
        st_c1 = json.loads(cum_state.read_text(encoding="utf-8"))
        self.assertEqual(st_c1["request_anchor"]["peak_done_load"], 6)
        self.assertEqual(st_c1["request_anchor"]["cumulative_rework_load"], 2)

        # Second rework: cumulative (2 + 2 = 4) > 0.5 * peak_done_load (3.0) -> escalates to high
        rc_r2_med, out_r2_med, err_r2_med = _run_cum(
            "update-req", "--id", "REQ-B", "--title", "Req B v2",
            "--reason", "rework 2", "--confirm-cost", "medium", "--reopen-affected",
        )
        self.assertEqual(rc_r2_med, 1)
        self.assertEqual(json.loads(out_r2_med)["cost_tier"], "high")
        self.assertIn("high rework cost", err_r2_med)
        rc_r2_hi, _, err_r2_hi = _run_cum(
            "update-req", "--id", "REQ-B", "--title", "Req B v2",
            "--reason", "rework 2 approved", "--confirm-cost", "high", "--reopen-affected",
        )
        self.assertEqual(rc_r2_hi, 0, err_r2_hi)
        self.assertEqual(json.loads(cum_state.read_text(encoding="utf-8"))["request_anchor"]["cumulative_rework_load"], 4)

    def test_apply_plan_atomic_transaction_rollback_and_leaf_guard(self) -> None:
        req_file = self.root / "REQ_BATCH.md"
        req_file.write_text("# Request\nBatch plan goal.\n", encoding="utf-8")
        repo_dir = self.root / "batch_repo"
        repo_dir.mkdir()
        render_out = self.root / "BATCH_PROGRESS.md"
        plan = {
            "init": {"project": "BatchProj", "depth": 2, "repo_dir": str(repo_dir)},
            "sources": [{"id": "SRC-1", "tier": 1, "locator": "DOI:10.1000/spec", "title": "Spec"}],
            "milestones": [{"id": "M0", "title": "Sample", "active": True, "user_check": True}],
            "requirements": [
                {"id": "REQ-1", "kind": "must", "title": "Primary feature", "sources": ["SRC-1"]},
                {"id": "REQ-W1", "kind": "wont", "title": "Out of scope"},
            ],
            "workers": [
                {"name": "lead-1", "parent": "coordinator", "tier": 1, "role": "wave-lead", "model": "gemini-3.1-pro-high", "workspace": "inherit"},
                {"name": "impl-1", "parent": "lead-1", "tier": 2, "role": "implementer", "model": "gemini-3.1-pro-high", "workspace": "share", "conversation_id": "conv-batch-impl"},
            ],
            "tasks": [
                {"id": "T-01", "milestone": "M0", "title": "Core", "owner_worker": "impl-1", "files": ["src/a.py"], "reqs": ["REQ-1"], "sources": ["SRC-1"]},
                {"id": "T-02", "milestone": "M0", "title": "Tests", "owner_worker": "impl-1", "files": ["tests/test_a.py"], "deps": ["T-01"], "reqs": ["REQ-1"]},
            ],
            "metrics": [{"name": "latency_ms", "op": "max", "target": 50, "unit": "ms"}],
            "issues": [{"id": "R-1", "kind": "risk", "severity": "low", "title": "Cold start", "owner": "lead-1", "milestone": "M0"}],
            "seq": 10,
            "lock_request": {"goal": "Deliver batch project.", "request_file": str(req_file)},
        }
        plan_file = self.root / "plan.json"
        plan_file.write_text(json.dumps(plan, indent=2), encoding="utf-8")

        rc, out, err = self.run_cli("apply-plan", "--plan-json", str(plan_file), "--render-out", str(render_out))
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertTrue(res["applied"])
        self.assertTrue(res["locked"])
        self.assertTrue(res["provisional"])
        self.assertEqual(res["counts"]["tasks"], 2)
        self.assertEqual(res["counts"]["workers"], 2)
        self.assertTrue(self.state_file.is_file())
        self.assertTrue(render_out.is_file())
        self.assertTrue(pm_track.get_anchor_mirror_path(self.state_file).is_file())
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Atomic rollback on cycle leaves zero files created on a fresh target
        fresh_dir = self.root / "rollback_fresh"
        fresh_dir.mkdir()
        fresh_sched = fresh_dir / "schedule.json"
        fresh_prog = fresh_dir / "PROGRESS.md"
        cyclic_plan = {
            "init": {"project": "Cyclic", "depth": 1},
            "milestones": [{"id": "M1", "title": "Core", "active": True}],
            "tasks": [
                {"id": "T-A", "milestone": "M1", "title": "A", "owner_worker": "w1", "deps": ["T-B"]},
                {"id": "T-B", "milestone": "M1", "title": "B", "owner_worker": "w1", "deps": ["T-A"]},
            ],
            "lock_request": {"goal": "Should not persist."},
        }
        proc_cyc = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"), "-f", str(fresh_sched),
                "apply-plan", "--plan-json", json.dumps(cyclic_plan), "--render-out", str(fresh_prog),
            ],
            capture_output=True, text=True, check=False, env=dict(os.environ),
        )
        self.assertEqual(proc_cyc.returncode, 1)
        self.assertIn("Cycle detected", proc_cyc.stderr)
        self.assertFalse(fresh_sched.exists())
        self.assertFalse(fresh_prog.exists())
        self.assertFalse(pm_track.get_anchor_mirror_path(fresh_sched).exists())

        # Atomic rollback on bad wont req link leaves existing schedule and render untouched
        before_sched = self.state_file.read_bytes()
        before_prog = render_out.read_bytes()
        bad_ext = {"tasks": [{"id": "T-BAD", "milestone": "M0", "title": "Bad", "owner_worker": "impl-1", "reqs": ["REQ-W1"]}]}
        rc_bad, _, err_bad = self.run_cli("apply-plan", "--plan-json", json.dumps(bad_ext), "--render-out", str(render_out))
        self.assertEqual(rc_bad, 1)
        self.assertIn("wont", err_bad)
        self.assertEqual(self.state_file.read_bytes(), before_sched)
        self.assertEqual(render_out.read_bytes(), before_prog)

        # swarm_guard blocks leaf worker from invoking apply-plan
        guard_ev = {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "python -B pm_track.py apply-plan --plan-json plan.json"}},
            "conversationId": "conv-batch-impl",
            "cwd": str(repo_dir),
            "artifactDirectoryPath": str(self.root),
        }
        proc_g = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "swarm_guard.py")],
            input=json.dumps(guard_ev), capture_output=True, text=True, check=False, env=dict(os.environ),
        )
        self.assertEqual(proc_g.returncode, 0, proc_g.stderr)
        self.assertEqual(json.loads(proc_g.stdout)["decision"], "deny")

    def test_verify_hooks_use_cache_and_path_invalidation(self) -> None:
        plugin_root = SCRIPT_DIR.parents[2]
        rc1, out1, err1 = self.run_cli("verify-hooks", "--plugin-dir", str(plugin_root), "--use-cache")
        self.assertEqual(rc1, 0, err1)
        rep1 = json.loads(out1)
        self.assertTrue(rep1["passed"])
        self.assertFalse(rep1["cached"])

        rc2, out2, err2 = self.run_cli("verify-hooks", "--plugin-dir", str(plugin_root), "--use-cache")
        self.assertEqual(rc2, 0, err2)
        rep2 = json.loads(out2)
        self.assertTrue(rep2["passed"])
        self.assertTrue(rep2["cached"])

        extra_dir = self.root / "extra_path_dir"
        extra_dir.mkdir()
        env_mod = dict(os.environ)
        env_mod["PATH"] = env_mod.get("PATH", "") + os.pathsep + str(extra_dir)
        proc3 = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                "verify-hooks", "--plugin-dir", str(plugin_root), "--use-cache",
            ],
            capture_output=True, text=True, check=False, env=env_mod,
        )
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        rep3 = json.loads(proc3.stdout)
        self.assertTrue(rep3["passed"])
        self.assertFalse(rep3["cached"])


if __name__ == "__main__":
    unittest.main()
