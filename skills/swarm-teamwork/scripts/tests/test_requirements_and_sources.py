#!/usr/bin/env python3
"""Unit tests for request anchors, goal amendments, requirement impact, and tiered sources."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pm_track  # noqa: E402
import swarm_guard  # noqa: E402
from tests.helpers import PMTrackTestBase  # noqa: E402


class TestRequirementsAndSources(PMTrackTestBase):
    """Tests for lock-request, add-req, update-req, confirm-intent, add-source, and apply-plan."""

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

        # Changing core_goal without --amend-goal is rejected and cites audited command flags
        rc_chg, _, err_chg = self.run_cli(
            "lock-request", "--goal", "Build a completely different 3D renderer."
        )
        self.assertEqual(rc_chg, 1)
        self.assertIn("Core one-sentence goal is locked and cannot be changed directly.", err_chg)
        self.assertIn("--amend-goal --reason <text> --user-seq <int>", err_chg)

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

        # Lock request -> adding new req now requires --reason; legacy should/could rejected
        self.assertEqual(
            self.run_cli("lock-request", "--goal", "Build CSV parser.")[0], 0
        )
        for bad_kind in ("should", "could"):
            self.assertNotEqual(
                self.run_cli(
                    "add-req", "--id", "REQ-BAD", "--kind", bad_kind,
                    "--title", "Legacy kind", "--reason", "test",
                )[0],
                0,
            )
        self.assertEqual(
            self.run_cli("add-req", "--id", "REQ-2", "--kind", "optional", "--title", "Stream mode")[0], 1
        )
        self.assertEqual(
            self.run_cli(
                "add-req", "--id", "REQ-2", "--kind", "optional", "--title", "Stream mode",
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

    def test_update_req_exact_dag_impact_reopen_and_keep_done_rules(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.run_cli("add-req", "--id", "REQ-ZERO", "--kind", "must", "--title", "Zero verified req")
        self.run_cli("add-req", "--id", "REQ-ONE", "--kind", "must", "--title", "Single verified req")
        self.run_cli("add-req", "--id", "REQ-CHAIN", "--kind", "must", "--title", "Chain req")

        # 0 verified impacted tasks -> dry-run reports requires_confirm_rework=False and updates with --reason alone
        self.run_cli(
            "add-task", "--id", "T-ZERO", "--milestone", "M1", "--title", "Todo task",
            "--owner-worker", "impl-zero", "--files", "src/zero.py", "--reqs", "REQ-ZERO",
        )
        rc_dry, out_dry, err_dry = self.run_cli(
            "update-req", "--id", "REQ-ZERO", "--title", "Zero verified req v2",
            "--reason", "clarify", "--dry-run",
        )
        self.assertEqual(rc_dry, 0, err_dry)
        dry_impact = json.loads(out_dry)
        self.assertEqual(dry_impact["verified_tasks"], [])
        self.assertEqual(dry_impact["unverified_tasks"], ["T-ZERO"])
        self.assertFalse(dry_impact["requires_confirm_rework"])
        self.assertEqual(self.load_state()["requirements"]["REQ-ZERO"]["title"], "Zero verified req")

        rc_zero, _, err_zero = self.run_cli(
            "update-req", "--id", "REQ-ZERO", "--title", "Zero verified req v2", "--reason", "clarify"
        )
        self.assertEqual(rc_zero, 0, err_zero)
        self.assertEqual(self.load_state()["requirements"]["REQ-ZERO"]["title"], "Zero verified req v2")

        # Build verified tasks across closed milestones M1 and M2 with distinct task authors
        self.run_cli(
            "add-task", "--id", "T-ONE", "--milestone", "M1", "--title", "Verified M1 task",
            "--owner-worker", "impl-one", "--files", "src/one.py", "--reqs", "REQ-ONE",
        )
        self.run_cli(
            "add-task", "--id", "T-C1", "--milestone", "M1", "--title", "Chain base",
            "--owner-worker", "impl-c1", "--files", "src/c1.py", "--reqs", "REQ-CHAIN",
        )
        self.run_cli(
            "add-task", "--id", "T-C2", "--milestone", "M2", "--title", "Chain downstream",
            "--owner-worker", "impl-c2", "--files", "src/c2.py", "--deps", "T-C1",
        )
        self.complete_task("T-ZERO")
        self.complete_task("T-ONE")
        self.complete_task("T-C1")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "10")[0], 0)
        self.complete_task("T-C2")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M2", "--seq", "20")[0], 0)

        # >=1 verified impacted task -> fails without --confirm-rework and prints exact DAG impact
        rc_no, out_no, err_no = self.run_cli(
            "update-req", "--id", "REQ-ONE", "--title", "Single verified req changed", "--reason", "new detail"
        )
        self.assertEqual(rc_no, 1)
        imp_one = json.loads(out_no)
        self.assertTrue(imp_one["requires_confirm_rework"])
        self.assertEqual(imp_one["verified_tasks"], ["T-ONE"])
        self.assertEqual(imp_one["closed_milestones"], ["M1"])
        self.assertIn("--confirm-rework", err_no)

        # --confirm-rework alone without --reopen-affected or --keep-done is rejected
        self.assertEqual(
            self.run_cli(
                "update-req", "--id", "REQ-ONE", "--title", "Single verified req changed",
                "--reason", "new detail", "--confirm-rework",
            )[0],
            1,
        )

        # --keep-done is rejected when changing --title or moving to wont
        rc_kd_bad, _, err_kd_bad = self.run_cli(
            "update-req", "--id", "REQ-ONE", "--title", "Single verified req changed",
            "--reason", "new detail", "--confirm-rework", "--keep-done",
        )
        self.assertEqual(rc_kd_bad, 1)
        self.assertIn("--keep-done", err_kd_bad)
        self.assertEqual(
            self.run_cli(
                "update-req", "--id", "REQ-ONE", "--kind", "wont",
                "--reason", "exclude", "--confirm-rework", "--keep-done",
            )[0],
            1,
        )

        # --keep-done succeeds when relaxing must -> optional without title change
        rc_kd_ok, _, err_kd_ok = self.run_cli(
            "update-req", "--id", "REQ-ONE", "--kind", "optional",
            "--reason", "relax priority", "--confirm-rework", "--keep-done",
        )
        self.assertEqual(rc_kd_ok, 0, err_kd_ok)
        st_kd = self.load_state()
        self.assertEqual(st_kd["requirements"]["REQ-ONE"]["kind"], "optional")
        self.assertEqual(st_kd["tasks"]["T-ONE"]["status"], "done")
        self.assertEqual(st_kd["milestones"]["M1"]["status"], "closed")

        # --keep-done is rejected when tightening optional -> must
        rc_tight, _, err_tight = self.run_cli(
            "update-req", "--id", "REQ-ONE", "--kind", "must",
            "--reason", "tighten priority", "--confirm-rework", "--keep-done",
        )
        self.assertEqual(rc_tight, 1)
        self.assertIn("--keep-done", err_tight)

        # --keep-done succeeds when setting --status dropped
        rc_drop_kd, _, err_drop_kd = self.run_cli(
            "update-req", "--id", "REQ-ONE", "--status", "dropped",
            "--reason", "drop relaxed requirement", "--confirm-rework", "--keep-done",
        )
        self.assertEqual(rc_drop_kd, 0, err_drop_kd)
        self.assertEqual(self.load_state()["requirements"]["REQ-ONE"]["status"], "dropped")
        self.assertEqual(self.load_state()["tasks"]["T-ONE"]["status"], "done")
        self.assertNotIn("REQ-ONE", self.load_state()["tasks"]["T-ONE"]["reqs"])

        # Transitive DAG impact on REQ-CHAIN affects both T-C1 (M1) and T-C2 (M2)
        rc_c_dry, out_c_dry, err_c_dry = self.run_cli(
            "update-req", "--id", "REQ-CHAIN", "--kind", "wont",
            "--reason", "pivot", "--dry-run",
        )
        self.assertEqual(rc_c_dry, 0, err_c_dry)
        imp_chain = json.loads(out_c_dry)
        self.assertEqual(imp_chain["verified_tasks"], ["T-C1", "T-C2"])
        self.assertEqual(imp_chain["closed_milestones"], ["M1", "M2"])

        # --confirm-rework --reopen-affected reopens T-C1, T-C2, M1, and M2 and strips REQ-CHAIN
        rc_c_ok, _, err_c_ok = self.run_cli(
            "update-req", "--id", "REQ-CHAIN", "--kind", "wont",
            "--reason", "approved pivot", "--confirm-rework", "--reopen-affected",
        )
        self.assertEqual(rc_c_ok, 0, err_c_ok)
        st_c = self.load_state()
        self.assertEqual(st_c["tasks"]["T-C1"]["status"], "todo")
        self.assertEqual(st_c["tasks"]["T-C2"]["status"], "todo")
        self.assertEqual(st_c["tasks"]["T-C1"]["reopen_count"], 1)
        self.assertEqual(st_c["tasks"]["T-C1"]["reopened_reason"], "approved pivot")
        self.assertNotIn("REQ-CHAIN", st_c["tasks"]["T-C1"]["reqs"])
        self.assertEqual(st_c["milestones"]["M1"]["status"], "active")
        self.assertEqual(st_c["milestones"]["M2"]["status"], "active")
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

        # Even after completing T-S0, close-milestone M0 is blocked even with --force
        self.complete_task("T-S0")
        rc_cf, _, err_cf = self.run_cli("close-milestone", "--id", "M0", "--force", "--seq", "5")
        self.assertEqual(rc_cf, 1)
        self.assertIn("confirm-intent", err_cf)

        # confirm-intent rejects milestones without --user-check or --confirm-before-activate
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

        # Active must requirement or done task relying only on unverified Tier 3 fails validate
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
                "--owner-worker", "impl-2", "--files", "src/docs_ref.py",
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
                    "schema_version": 4,
                    "models": {
                        "comm-model": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "source_tier": 3,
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
                    "schema_version": 4,
                    "models": {
                        "bad-model": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "source_tier": True,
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
        rc_cb, _, err_cb = self.run_cli("check-schema", "--no-schedule", "--catalog", str(cat_bad))
        self.assertEqual(rc_cb, 1)
        self.assertIn("source_tier", err_cb)

        # Render PROGRESS.md and HANDOFF.md and verify new sections and zero banned punctuation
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
            "add-req", "--id", "REQ-1", "--kind", "optional", "--title", "Extra detail",
            "--reason", "User clarified detail", "--request-file", str(req_file),
        )
        self.assertEqual(rc_ar, 0, err_ar)
        self.assertEqual(self.run_cli("validate")[0], 0)
        self.assertEqual(
            json.loads(mirror_path.read_text(encoding="utf-8"))["request_sha256"],
            pm_track.compute_file_sha256(req_file),
        )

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
        self.assertEqual(anchor1["baseline_must"], [])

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
        self.assertEqual(anc_fin["baseline_must"], ["REQ-1"])
        self.assertEqual(st_fin["replan_log"][-1]["action"], "finalize-request-anchor")

        # Mirror catches baseline_must tampering
        fin_raw = self.state_file.read_text(encoding="utf-8")
        bad_bm = json.loads(fin_raw)
        bad_bm["request_anchor"]["baseline_must"] = []
        self.state_file.write_text(json.dumps(bad_bm, indent=2), encoding="utf-8")
        rc_bm, _, err_bm = self.run_cli("validate")
        self.assertEqual(rc_bm, 1)
        self.assertIn("baseline_must mismatch", err_bm)
        self.state_file.write_text(fin_raw, encoding="utf-8")

        # Subsequent goal changes without --amend-goal are rejected on lock-request and confirm-intent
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
            [sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"), "-f", str(empty_state), "validate", "--check-completion"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc_nm.returncode, 1)
        self.assertIn("At least one active 'must' requirement", proc_nm.stderr)

    def test_baseline_must_hollow_out_hard_block(self) -> None:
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
            "--owner-worker", "impl-2", "--files", "src/b.py", "--reqs", "REQ-2",
        )
        self.assertEqual(self.run_cli("lock-request", "--goal", "Deliver A and B.")[0], 0)
        anchor = self.load_state()["request_anchor"]
        self.assertEqual(anchor["baseline_must"], ["REQ-1", "REQ-2"])
        self.assertNotIn("cumulative_rework_load", anchor)
        self.assertNotIn("peak_done_load", anchor)

        # Dropping 1 of 2 baseline must requirements with 0 verified impacted tasks succeeds with --reason
        rc_d1, out_d1, _ = self.run_cli(
            "update-req", "--id", "REQ-2", "--status", "dropped", "--reason", "cut B", "--dry-run"
        )
        self.assertEqual(rc_d1, 0)
        impact1 = json.loads(out_d1)
        self.assertEqual(impact1["baseline_must_total"], 2)
        self.assertEqual(impact1["baseline_must_remaining"], 1)
        self.assertFalse(impact1["requires_confirm_rework"])
        rc_ok1, _, err_ok1 = self.run_cli(
            "update-req", "--id", "REQ-2", "--status", "dropped", "--reason", "cut B"
        )
        self.assertEqual(rc_ok1, 0, err_ok1)

        # Dropping or demoting the last baseline must requirement is unconditionally blocked
        rc_last, _, err_last = self.run_cli(
            "update-req", "--id", "REQ-1", "--status", "dropped",
            "--reason", "cut A too", "--confirm-rework",
        )
        self.assertEqual(rc_last, 1)
        self.assertIn("Cannot drop or demote all baseline 'must' requirements", err_last)
        rc_demote, _, err_demote = self.run_cli(
            "update-req", "--id", "REQ-1", "--kind", "optional",
            "--reason", "demote A", "--confirm-rework",
        )
        self.assertEqual(rc_demote, 1)
        self.assertIn("Cannot drop or demote all baseline 'must' requirements", err_demote)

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
            "metrics": [{"name": "latency_ms", "max": 50, "unit": "ms"}],
            "issues": [
                {"id": "R-1", "kind": "risk", "blocking": False, "title": "Cold start", "owner": "lead-1", "milestone": "M0"},
                {"id": "R-2", "kind": "issue", "blocking": True, "title": "Need sample approval", "owner": "lead-1", "milestone": "M0"},
            ],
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
        self.assertEqual(res["counts"]["issues"], 2)
        st_batch = self.load_state()
        self.assertFalse(st_batch["issues"]["R-1"]["blocking"])
        self.assertTrue(st_batch["issues"]["R-2"]["blocking"])
        self.assertTrue(self.state_file.is_file())
        self.assertTrue(render_out.is_file())
        self.assertTrue(pm_track.get_anchor_mirror_path(self.state_file).is_file())
        self.assertEqual(self.run_cli("validate")[0], 0)

        # apply-plan rejects legacy severity, non-boolean blocking, and obsolete task wave
        for bad_payload, expected_err in (
            (
                {"issues": [{"id": "R-BAD1", "kind": "risk", "severity": "high", "title": "Legacy", "owner": "lead-1"}]},
                "boolean 'blocking'",
            ),
            (
                {"issues": [{"id": "R-BAD2", "kind": "risk", "blocking": "yes", "title": "BadType", "owner": "lead-1"}]},
                "must be a boolean",
            ),
            (
                {"tasks": [{"id": "T-BADW", "milestone": "M0", "title": "Wave", "owner_worker": "impl-1", "wave": "active"}]},
                "obsolete key 'wave'",
            ),
        ):
            rc_bp, _, err_bp = self.run_cli("apply-plan", "--plan-json", json.dumps(bad_payload))
            self.assertEqual(rc_bp, 1)
            self.assertIn(expected_err, err_bp)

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
                sys.executable, "-B", str(SCRIPTS_DIR / "pm_track.py"), "-f", str(fresh_sched),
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
            [sys.executable, "-B", str(SCRIPTS_DIR / "swarm_guard.py")],
            input=json.dumps(guard_ev), capture_output=True, text=True, check=False, env=dict(os.environ),
        )
        self.assertEqual(proc_g.returncode, 0, proc_g.stderr)
        self.assertEqual(json.loads(proc_g.stdout)["decision"], "deny")

    def test_lock_request_amend_goal_history_mirror_and_refresh_baseline(self) -> None:
        repo_dir = self.root / "amend_repo"
        repo_dir.mkdir()
        self.assertEqual(
            self.run_cli("init", "--project", "AmendProj", "--depth", "1", "--repo-dir", str(repo_dir))[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Base CSV parser")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Parser",
            "--owner-worker", "impl-1", "--files", "src/parser.py", "--reqs", "REQ-1",
        )
        self.run_cli(
            "add-worker", "--name", "lead-1", "--parent", "coordinator", "--tier", "1",
            "--role", "wave-lead", "--model", "model-a", "--workspace", "inherit",
            "--conversation-id", "conv-lead-amend", "--artifact-dir", str(self.root),
        )

        req_file = self.root / "REQUEST.md"
        req_file.write_text("# Request\nInitial goal.\n", encoding="utf-8")
        self.assertEqual(
            self.run_cli(
                "lock-request", "--goal", "Build CSV parser.", "--request-file", str(req_file)
            )[0],
            0,
        )

        # Reject --amend-goal with empty reason or identical goal
        rc_no_reason, _, err_no_reason = self.run_cli(
            "lock-request", "--amend-goal", "--goal", "Build CSV and JSON parser.",
            "--request-file", str(req_file),
        )
        self.assertEqual(rc_no_reason, 1)
        self.assertIn("--reason", err_no_reason)

        rc_same, _, err_same = self.run_cli(
            "lock-request", "--amend-goal", "--goal", "Build CSV parser.",
            "--reason", "unchanged", "--request-file", str(req_file),
        )
        self.assertEqual(rc_same, 1)
        self.assertIn("differs", err_same)

        # Add a second must requirement after lock
        self.assertEqual(
            self.run_cli(
                "add-req", "--id", "REQ-2", "--kind", "must", "--title", "JSON parser",
                "--reason", "User added JSON support",
            )[0],
            0,
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "JSON parser",
            "--owner-worker", "impl-2", "--files", "src/json_parser.py", "--reqs", "REQ-2",
        )

        # Amend locked goal without --refresh-baseline: updates core_goal, goal_history, and mirror
        req_file.write_text("# Request\nAmended goal v2.\n", encoding="utf-8")
        rc_a1, out_a1, err_a1 = self.run_cli(
            "lock-request", "--amend-goal", "--goal", "Build CSV and JSON parser.",
            "--reason", "User expanded scope to JSON", "--request-file", str(req_file),
        )
        self.assertEqual(rc_a1, 0, err_a1)
        self.assertIn("Amended locked core goal", out_a1)

        st1 = self.load_state()
        anc1 = st1["request_anchor"]
        self.assertEqual(anc1["core_goal"], "Build CSV and JSON parser.")
        self.assertEqual(len(anc1["goal_history"]), 1)
        self.assertEqual(anc1["goal_history"][0]["previous_goal"], "Build CSV parser.")
        self.assertEqual(anc1["goal_history"][0]["new_goal"], "Build CSV and JSON parser.")
        self.assertEqual(anc1["goal_history"][0]["reason"], "User expanded scope to JSON")
        self.assertEqual(anc1["baseline_must"], ["REQ-1"])
        self.assertEqual(st1["replan_log"][-1]["action"], "amend-core-goal")
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Mirror verifies goal_history: tampering goal_history in schedule.json fails validate
        good_raw = self.state_file.read_text(encoding="utf-8")
        tampered = json.loads(good_raw)
        tampered["request_anchor"]["goal_history"] = []
        self.state_file.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
        rc_tgh, _, err_tgh = self.run_cli("validate")
        self.assertEqual(rc_tgh, 1)
        self.assertIn("goal_history mismatch", err_tgh)
        self.state_file.write_text(good_raw, encoding="utf-8")

        # Amend again with --refresh-baseline: baseline_must captures both REQ-1 and REQ-2
        req_file.write_text("# Request\nAmended goal v3.\n", encoding="utf-8")
        rc_a2, _, err_a2 = self.run_cli(
            "lock-request", "--amend-goal", "--goal", "Build streaming CSV and JSON parser.",
            "--reason", "User added streaming baseline", "--request-file", str(req_file),
            "--refresh-baseline",
        )
        self.assertEqual(rc_a2, 0, err_a2)
        anc2 = self.load_state()["request_anchor"]
        self.assertEqual(len(anc2["goal_history"]), 2)
        self.assertEqual(
            anc2["baseline_must"],
            ["REQ-1", "REQ-2"],
        )
        self.assertEqual(self.run_cli("validate")[0], 0)

        # Non-coordinator worker (even Tier 1 lead) is blocked by swarm_guard.evaluate_hook from amend-goal
        decision, reason = swarm_guard.evaluate_hook(
            {
                "toolCall": {
                    "name": "run_command",
                    "args": {
                        "CommandLine": (
                            f"python -B pm_track.py lock-request --amend-goal "
                            f"--goal \"Hijacked\" --reason \"bypass\" --request-file {req_file.as_posix()}"
                        )
                    },
                },
                "conversationId": "conv-lead-amend",
                "cwd": str(repo_dir),
                "artifactDirectoryPath": str(self.root),
            }
        )
        self.assertEqual(decision, "deny")
        self.assertIsNotNone(reason)
        self.assertIn("lock-request", reason or "")

    def test_baseline_must_sorted_list_parity_and_dict_schema_rejection(self) -> None:
        # 1. Permanent lock-request stores sorted list[str] in schedule.json and mirror
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli("add-req", "--id", "REQ-Z", "--kind", "must", "--title", "Zeta requirement")
        self.run_cli("add-req", "--id", "REQ-A", "--kind", "must", "--title", "Alpha requirement")
        self.run_cli("add-req", "--id", "REQ-OPT", "--kind", "optional", "--title", "Optional feature")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Impl",
            "--owner-worker", "impl-1", "--files", "src/a.py", "--reqs", "REQ-A,REQ-Z",
        )
        req_file = self.root / "REQUEST_LIST.md"
        req_file.write_text("# Request\nDeliver A and Z.\n", encoding="utf-8")

        rc_lock, _, err_lock = self.run_cli(
            "lock-request", "--goal", "Deliver Alpha and Zeta.", "--request-file", str(req_file)
        )
        self.assertEqual(rc_lock, 0, err_lock)
        state = self.load_state()
        self.assertEqual(state["request_anchor"]["baseline_must"], ["REQ-A", "REQ-Z"])
        mirror_path = pm_track.get_anchor_mirror_path(self.state_file)
        mirror = json.loads(mirror_path.read_text(encoding="utf-8"))
        self.assertEqual(mirror["schema_version"], 4)
        self.assertEqual(mirror["baseline_must"], ["REQ-A", "REQ-Z"])
        self.assertEqual(self.run_cli("check-schema")[0], 0)

        # update-req computes baseline counts cleanly against sorted list[str]
        rc_dry, out_dry, err_dry = self.run_cli(
            "update-req", "--id", "REQ-Z", "--status", "dropped", "--reason", "trim Z", "--dry-run"
        )
        self.assertEqual(rc_dry, 0, err_dry)
        imp = json.loads(out_dry)
        self.assertEqual(imp["baseline_must_total"], 2)
        self.assertEqual(imp["baseline_must_remaining"], 1)

        # check-schema and validate reject legacy dict baseline_must
        good_raw = self.state_file.read_text(encoding="utf-8")
        bad_dict_state = json.loads(good_raw)
        bad_dict_state["request_anchor"]["baseline_must"] = {"REQ-A": "Alpha", "REQ-Z": "Zeta"}
        self.state_file.write_text(json.dumps(bad_dict_state, indent=2), encoding="utf-8")
        rc_sch, _, err_sch = self.run_cli("check-schema")
        self.assertEqual(rc_sch, 1)
        self.assertIn("request_anchor.baseline_must must be a list of strings", err_sch)
        rc_val_dict, _, err_val_dict = self.run_cli("validate")
        self.assertEqual(rc_val_dict, 1)
        self.assertIn("baseline_must mismatch", err_val_dict)
        self.state_file.write_text(good_raw, encoding="utf-8")
        self.assertEqual(self.run_cli("check-schema")[0], 0)

        # 2. Provisional M0 lock -> confirm-intent promotes sorted list[str] to schedule and mirror
        prov_sched = self.root / "prov_list_schedule.json"
        self.state_file = prov_sched
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Sample", "--active", "--user-check")
        self.run_cli("add-req", "--id", "REQ-2", "--kind", "must", "--title", "Second must")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "First must")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M0", "--title", "Sample",
            "--owner-worker", "impl-1", "--files", "src/s.py", "--reqs", "REQ-1,REQ-2",
        )
        self.assertEqual(self.run_cli("lock-request", "--goal", "Provisional goal.")[0], 0)
        self.assertEqual(self.load_state()["request_anchor"]["baseline_must"], [])
        self.assertEqual(
            self.run_cli("confirm-intent", "--milestone", "M0", "--note", "Approved")[0], 0
        )
        self.assertEqual(self.load_state()["request_anchor"]["baseline_must"], ["REQ-1", "REQ-2"])
        prov_mirror = json.loads(
            pm_track.get_anchor_mirror_path(self.state_file).read_text(encoding="utf-8")
        )
        self.assertEqual(prov_mirror["baseline_must"], ["REQ-1", "REQ-2"])
        self.assertEqual(self.run_cli("check-schema")[0], 0)
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_locked_goal_errors_cite_amend_goal_with_user_seq(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Sample", "--active", "--user-check")
        self.run_cli("add-req", "--id", "REQ-1", "--kind", "must", "--title", "Core feature")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M0", "--title", "Impl",
            "--owner-worker", "impl-1", "--files", "src/a.py", "--reqs", "REQ-1",
        )
        req_file = self.root / "REQ_SEQ.md"
        req_file.write_text("# Request\nOriginal goal.\n", encoding="utf-8")
        self.assertEqual(
            self.run_cli(
                "lock-request", "--goal", "Original locked goal.", "--request-file", str(req_file)
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("confirm-intent", "--milestone", "M0", "--note", "Locked")[0], 0
        )

        # Direct lock-request goal change cites --amend-goal --reason <text> --user-seq <int>
        rc_lr, _, err_lr = self.run_cli("lock-request", "--goal", "Changed directly.")
        self.assertEqual(rc_lr, 1)
        self.assertIn("--amend-goal --reason <text> --user-seq <int>", err_lr)

        # confirm-intent goal change after permanent lock cites --amend-goal --reason <text> --user-seq <int>
        rc_ci, _, err_ci = self.run_cli(
            "confirm-intent", "--milestone", "M0", "--note", "Try change", "--goal", "Sneaky change."
        )
        self.assertEqual(rc_ci, 1)
        self.assertIn("--amend-goal --reason <text> --user-seq <int>", err_ci)

        # Negative --user-seq is rejected
        rc_neg, _, err_neg = self.run_cli(
            "lock-request", "--amend-goal", "--goal", "Valid amended goal.",
            "--reason", "User requested scope change", "--user-seq", "-3",
            "--request-file", str(req_file),
        )
        self.assertEqual(rc_neg, 1)
        self.assertIn("non-negative integer", err_neg)

        # Valid --amend-goal with --user-seq records user_seq in goal_history and mirror
        req_file.write_text("# Request\nAmended goal.\n", encoding="utf-8")
        rc_ok, _, err_ok = self.run_cli(
            "lock-request", "--amend-goal", "--goal", "Valid amended goal.",
            "--reason", "User approved pivot", "--user-seq", "42",
            "--request-file", str(req_file),
        )
        self.assertEqual(rc_ok, 0, err_ok)
        hist = self.load_state()["request_anchor"]["goal_history"]
        self.assertEqual(hist[-1]["user_seq"], 42)
        mirror = json.loads(
            pm_track.get_anchor_mirror_path(self.state_file).read_text(encoding="utf-8")
        )
        self.assertEqual(mirror["goal_history"][-1]["user_seq"], 42)
        self.assertEqual(self.run_cli("validate")[0], 0)


if __name__ == "__main__":
    unittest.main()
