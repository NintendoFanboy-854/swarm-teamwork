#!/usr/bin/env python3
"""Unit tests for architecture challenges, reviewer/challenger isolation, monitor rotation, and author reuse."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pm_track  # noqa: E402
from tests.helpers import PMTrackTestBase  # noqa: E402


class TestRoleReuseAndChallenges(PMTrackTestBase):
    """Tests for architecture challenges, JIT hints, and deterministic per-role reuse boundaries."""

    def test_architecture_challenge_brake_three_triggers_and_resolve(self) -> None:
        self.init_default(depth=1, wip_author=4, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        for wname, role in (
            ("impl-1", "implementer"),
            ("impl-2", "implementer"),
            ("impl-3", "implementer"),
            ("impl-4", "implementer"),
            ("fixer-1", "fixer"),
            ("ver-1", "verifier"),
            ("ver-2", "verifier"),
            ("ver-3", "verifier"),
            ("ver-5", "verifier"),
            ("chal-1", "challenger"),
            ("chal-owner", "challenger"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                    "--role", role, "--model", "model-a", "--workspace", "share",
                )[0],
                0,
            )

        for tid, owner, fpath in (
            ("T-01", "impl-1", "src/a.py"),
            ("T-02", "impl-2", "src/b.py"),
            ("T-03", "impl-3", "src/c.py"),
            ("T-04", "impl-4", "src/solver.py"),
            ("T-05", "chal-owner", "src/e.py"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-task", "--id", tid, "--milestone", "M1", "--title", f"Task {tid}",
                    "--owner-worker", owner, "--files", fpath,
                )[0],
                0,
            )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -B -c "import sys; sys.exit(1)"'

        # Trigger 1: 2nd record-review --result fail sets needs_arch_challenge = True
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-01", "--reviewer", "ver-1", "--result", "fail")[0],
            0,
        )
        self.assertFalse(self.load_state()["tasks"]["T-01"]["needs_arch_challenge"])
        rc_r2, out_r2, _ = self.run_cli(
            "record-review", "--task", "T-01", "--reviewer", "ver-1", "--result", "fail"
        )
        self.assertEqual(rc_r2, 0)
        self.assertTrue(json.loads(out_r2)["needs_arch_challenge"])
        self.assertTrue(self.load_state()["tasks"]["T-01"]["needs_arch_challenge"])

        # Trigger 2a: failing run-verify after --reopen sets needs_arch_challenge = True
        self.complete_task("T-02", reviewer="ver-2")
        self.assertEqual(
            self.run_cli(
                "set-task-status", "--id", "T-02", "--status", "todo",
                "--reopen", "--reason", "regression",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-02", "--cmd", fail_cmd, "--log-dir", str(self.log_dir))[0],
            1,
        )
        self.assertTrue(self.load_state()["tasks"]["T-02"]["needs_arch_challenge"])

        # Trigger 2b: failing record-review after --reopen sets needs_arch_challenge = True
        self.complete_task("T-03", reviewer="ver-3")
        self.assertEqual(
            self.run_cli(
                "set-task-status", "--id", "T-03", "--status", "todo",
                "--reopen", "--reason", "regression",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-03", "--reviewer", "ver-3", "--result", "fail")[0],
            0,
        )
        self.assertTrue(self.load_state()["tasks"]["T-03"]["needs_arch_challenge"])

        # Trigger 3: 2nd open dead_end issue overlapping task files sets needs_arch_challenge = True
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "DE-01", "--kind", "dead_end",
                "--title", "First solver dead end", "--owner", "impl-4", "--scope", "src/solver.py",
            )[0],
            0,
        )
        self.assertFalse(self.load_state()["tasks"]["T-04"]["needs_arch_challenge"])
        rc_de2, _, err_de2 = self.run_cli(
            "add-issue", "--id", "DE-02", "--kind", "dead_end",
            "--title", "Second solver dead end", "--owner", "impl-4", "--scope", "src",
        )
        self.assertEqual(rc_de2, 0)
        self.assertIn("Architecture challenge triggered", err_de2)
        self.assertTrue(self.load_state()["tasks"]["T-04"]["needs_arch_challenge"])

        # Blocked set-task-status in_progress and complete-task while needs_arch_challenge is True
        rc_blk_st, _, err_blk_st = self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")
        self.assertEqual(rc_blk_st, 1)
        self.assertIn("resolve-challenge", err_blk_st)

        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        rc_blk_ct, _, err_blk_ct = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertEqual(rc_blk_ct, 1)
        self.assertIn("resolve-challenge", err_blk_ct)

        # resolve-challenge rejects non-challenger role and same owner_worker
        rc_bad_role, _, err_bad_role = self.run_cli(
            "resolve-challenge", "--task", "T-01", "--challenger", "ver-1",
            "--decision", "continue", "--reason", "wrong role",
        )
        self.assertEqual(rc_bad_role, 1)
        self.assertIn("expected 'challenger'", err_bad_role)

        # Trigger challenge on T-05 owned by chal-owner, then reject self-challenge
        self.run_cli("record-review", "--task", "T-05", "--reviewer", "ver-5", "--result", "fail")
        self.run_cli("record-review", "--task", "T-05", "--reviewer", "ver-5", "--result", "fail")
        rc_self_chal, _, err_self_chal = self.run_cli(
            "resolve-challenge", "--task", "T-05", "--challenger", "chal-owner",
            "--decision", "continue", "--reason", "self challenge",
        )
        self.assertEqual(rc_self_chal, 1)
        self.assertIn("owner_worker", err_self_chal)

        # Valid resolve-challenge clears block and records challenged_owner
        rc_res, out_res, err_res = self.run_cli(
            "resolve-challenge", "--task", "T-01", "--challenger", "chal-1",
            "--decision", "continue", "--reason", "Root cause is localized to input parsing",
            "--review-file", "reviews/T-01-challenge.md",
        )
        self.assertEqual(rc_res, 0, err_res)
        res_payload = json.loads(out_res)
        self.assertEqual(res_payload["challenger"], "chal-1")
        self.assertEqual(res_payload["decision"], "continue")
        self.assertFalse(res_payload["needs_arch_challenge"])

        t1 = self.load_state()["tasks"]["T-01"]
        self.assertFalse(t1["needs_arch_challenge"])
        self.assertEqual(len(t1["challenge_reviews"]), 1)
        self.assertEqual(t1["challenge_reviews"][0]["challenger"], "chal-1")
        self.assertEqual(t1["challenge_reviews"][0]["challenged_owner"], "impl-1")
        self.assertEqual(t1["challenge_reviews"][0]["review_file"], "reviews/T-01-challenge.md")

        # Post-challenge owner rotation: impl-1 is blocked until rotated to fresh fixer-1
        rc_same_own, _, err_same_own = self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")
        self.assertEqual(rc_same_own, 1)
        self.assertIn("update-task --id T-01 --owner-worker", err_same_own)

        self.assertEqual(
            self.run_cli(
                "update-task", "--id", "T-01", "--owner-worker", "fixer-1", "--reason", "fresh fixer",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0], 0
        )
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")[0], 0
        )

    def test_worker_reuse_facts_and_bounded_jit_hints(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M0", "--title", "Sample", "--active", "--user-check")
        self.run_cli("add-milestone", "--id", "M1", "--title", "Build")

        tr_dir = self.root / "transcripts"
        tr_dir.mkdir()
        (tr_dir / "conv-reuse-1.jsonl").write_bytes(b"a" * 4096)

        self.run_cli(
            "add-worker", "--name", "impl-reuse", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
            "--conversation-id", "conv-reuse-1",
        )
        self.run_cli(
            "add-worker", "--name", "impl-clean", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
        )
        self.run_cli(
            "add-worker", "--name", "monitor", "--parent", "coordinator", "--tier", "1",
            "--role", "monitor", "--model", "model-a", "--workspace", "inherit",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M0", "--title", "Sample work",
            "--owner-worker", "impl-clean", "--files", "src/s.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Reused 1",
            "--owner-worker", "impl-reuse", "--files", "src/r1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Reused 2",
            "--owner-worker", "impl-reuse", "--files", "src/r2.py",
        )

        # Nominal state emits zero JIT hints
        nom_buf = io.StringIO()
        nom_hints = pm_track.emit_jit_hints(self.load_state(), stream=nom_buf)
        self.assertEqual(nom_hints, [])
        self.assertEqual(nom_buf.getvalue(), "")

        # Trigger rejection on T-02 and check compute_worker_reuse_facts with temp transcript
        self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-t2", "--result", "fail")
        facts = pm_track.compute_worker_reuse_facts(self.load_state(), transcript_dir=tr_dir)
        self.assertEqual(facts["impl-reuse"]["tasks_handled"], 2)
        self.assertTrue(facts["impl-reuse"]["reused_after_rejection"])
        self.assertEqual(facts["impl-reuse"]["transcript_kb"], 4.0)
        self.assertEqual(facts["impl-clean"]["tasks_handled"], 1)
        self.assertFalse(facts["impl-clean"]["reused_after_rejection"])
        self.assertIsNone(facts["impl-clean"]["transcript_kb"])

        warns = pm_track.find_worker_reuse_warnings(self.load_state(), transcript_dir=tr_dir)
        self.assertEqual(len(warns), 1)
        self.assertIn("impl-reuse", warns[0])
        self.assertIn("transcript_kb=4.0", warns[0])

        # Trigger all 4 JIT hint conditions simultaneously and verify strict <= 3 line cap
        # Condition 1: needs_arch_challenge on T-02 (2nd fail review -> JSON stdout clean, hints on stderr)
        rc_rr, out_rr, err_rr = self.run_cli(
            "record-review", "--task", "T-02", "--reviewer", "ver-t2", "--result", "fail"
        )
        self.assertEqual(rc_rr, 0)
        self.assertTrue(json.loads(out_rr)["needs_arch_challenge"])
        self.assertIn("Next: Spawn a fresh read-only challenger", err_rr)

        # Condition 2 & 3: complete T-01 (completes --user-check M0 and leaves impl-clean idle)
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))
        rc_ct, out_ct, err_ct = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-t1")
        self.assertEqual(rc_ct, 0)
        self.assertEqual(json.loads(out_ct)["status"], "done")
        self.assertIn("Next:", err_ct)

        # Condition 4: net repo growth + unreferenced symbol in last_repo_mass
        state = self.load_state()
        state.setdefault("code_rules", {})["last_repo_mass"] = {
            "source_files": 2,
            "source_lines": 100,
            "test_files": 1,
            "test_lines": 20,
            "estimated_tokens": 500,
            "net_delta": {"source_files": 1, "source_lines": 25},
            "duplicate_blocks_count": 0,
            "unreferenced_symbols_count": 2,
        }
        hint_buf = io.StringIO()
        emitted = pm_track.emit_jit_hints(state, stream=hint_buf)
        lines = [ln for ln in hint_buf.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(emitted), 3)
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(ln.startswith("Next: ") for ln in lines))

    def test_reviewer_and_challenger_cross_task_block_including_post_gc_compaction(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")

        for wname, role in (
            ("chal-1", "challenger"),
            ("chal-2", "challenger"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                    "--role", role, "--model", "model-a", "--workspace", "inherit",
                )[0],
                0,
            )

        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Wave 1 task",
            "--owner-worker", "impl-1", "--files", "src/w1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "Wave 2 task",
            "--owner-worker", "impl-2", "--files", "src/w2.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Same-task re-review",
            "--owner-worker", "impl-3", "--files", "src/w1_b.py",
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'

        # 1. Same-task same-lens r1 fail -> r2 pass by ver-1 is allowed on T-03
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-03", "--reviewer", "ver-1", "--result", "fail")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-03", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-03", "--reviewer", "ver-1")[0],
            0,
        )

        # 2. On T-01, record r1 fail by ver-trimmed, r2 fail by ver-pass (triggers challenge),
        #    resolve with chal-1, rotate owner to fixer-1, then pass with ver-pass
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-01", "--reviewer", "ver-trimmed", "--result", "fail")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-01", "--reviewer", "ver-pass", "--result", "fail")[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "resolve-challenge", "--task", "T-01", "--challenger", "chal-1",
                "--decision", "continue", "--reason", "Localized fix",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("update-task", "--id", "T-01", "--owner-worker", "fixer-1", "--reason", "rotate")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-pass")[0],
            0,
        )

        # 3. Before gc: reusing ver-1, ver-pass, or ver-trimmed on T-02 is rejected in record-review and complete-task
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        for reused_rev in ("ver-1", "ver-pass", "ver-trimmed"):
            rc_rr, _, err_rr = self.run_cli(
                "record-review", "--task", "T-02", "--reviewer", reused_rev, "--result", "pass",
            )
            self.assertEqual(rc_rr, 1, f"Expected record-review block for {reused_rev}")
            self.assertIn("Spawn a fresh verifier per task", err_rr)

            rc_ct, _, err_ct = self.run_cli(
                "complete-task", "--id", "T-02", "--reviewer", reused_rev,
            )
            self.assertEqual(rc_ct, 1, f"Expected complete-task block for {reused_rev}")
            self.assertIn("Spawn a fresh verifier per task", err_ct)

        # 4. Close M1 and compact via gc --archive-closed-milestones
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "10")[0], 0)
        art_dir = self.root / "gc_art"
        art_dir.mkdir()
        rc_gc, _, err_gc = self.run_cli(
            "gc", "--artifact-dir", str(art_dir), "--archive-closed-milestones",
        )
        self.assertEqual(rc_gc, 0, err_gc)

        # Verify T-01's trimmed r1 fail reviewer is preserved in archived_reviewers
        t1_after = self.load_state()["tasks"]["T-01"]
        self.assertEqual(len(t1_after["reviews"]), 1)
        self.assertIn("ver-trimmed", t1_after.get("archived_reviewers", []))

        # 5. Post-gc: reusing ver-1, ver-pass, or trimmed ver-trimmed on T-02 is still rejected
        for reused_rev in ("ver-1", "ver-pass", "ver-trimmed"):
            rc_rr2, _, err_rr2 = self.run_cli(
                "record-review", "--task", "T-02", "--reviewer", reused_rev, "--result", "pass",
            )
            self.assertEqual(rc_rr2, 1, f"Expected post-gc record-review block for {reused_rev}")
            self.assertIn("Spawn a fresh verifier per task", err_rr2)

            rc_ct2, _, err_ct2 = self.run_cli(
                "complete-task", "--id", "T-02", "--reviewer", reused_rev,
            )
            self.assertEqual(rc_ct2, 1, f"Expected post-gc complete-task block for {reused_rev}")
            self.assertIn("Spawn a fresh verifier per task", err_ct2)

        # 6. resolve-challenge blocks reusing chal-1 across T-01 and T-02 while allowing fresh chal-2
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-2", "--result", "fail")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-2", "--result", "fail")[0],
            0,
        )
        rc_c_dup, _, err_c_dup = self.run_cli(
            "resolve-challenge", "--task", "T-02", "--challenger", "chal-1",
            "--decision", "continue", "--reason", "reuse challenger",
        )
        self.assertEqual(rc_c_dup, 1)
        self.assertIn("Spawn a fresh challenger", err_c_dup)

        rc_c_ok, _, err_c_ok = self.run_cli(
            "resolve-challenge", "--task", "T-02", "--challenger", "chal-2",
            "--decision", "continue", "--reason", "fresh challenger",
        )
        self.assertEqual(rc_c_ok, 0, err_c_ok)

    def test_monitor_mandatory_wave_close_rotation_and_archived_worker_name_block(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2")

        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "monitor", "--parent", "coordinator", "--tier", "1",
                "--role", "monitor", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Wave 1 core",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        self.complete_task("T-01")

        # Active monitor blocks close-milestone M1
        rc_blk, _, err_blk = self.run_cli("close-milestone", "--id", "M1", "--seq", "10")
        self.assertEqual(rc_blk, 1)
        self.assertIn("active monitor worker 'monitor'", err_blk)

        # Killing monitor unblocks close-milestone M1
        self.assertEqual(self.run_cli("kill-worker", "--name", "monitor")[0], 0)
        rc_close, _, err_close = self.run_cli("close-milestone", "--id", "M1", "--seq", "10")
        self.assertEqual(rc_close, 0, err_close)

        # gc --archive-closed-milestones prunes killed monitor into archived_workers
        art_dir = self.root / "mon_art"
        art_dir.mkdir()
        rc_gc, _, err_gc = self.run_cli(
            "gc", "--artifact-dir", str(art_dir), "--archive-closed-milestones",
        )
        self.assertEqual(rc_gc, 0, err_gc)
        st_after = self.load_state()
        self.assertNotIn("monitor", st_after["workers"])
        self.assertIn("monitor", st_after.get("archived_workers", []))

        # Re-registering archived worker name 'monitor' is blocked; fresh 'monitor-m2' succeeds
        rc_reuse, _, err_reuse = self.run_cli(
            "add-worker", "--name", "monitor", "--parent", "coordinator", "--tier", "1",
            "--role", "monitor", "--model", "model-a", "--workspace", "inherit",
        )
        self.assertEqual(rc_reuse, 1)
        self.assertIn("archived", err_reuse)

        rc_new, _, err_new = self.run_cli(
            "add-worker", "--name", "monitor-m2", "--parent", "coordinator", "--tier", "1",
            "--role", "monitor", "--model", "model-a", "--workspace", "inherit",
        )
        self.assertEqual(rc_new, 0, err_new)
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_author_reuse_boundaries_concurrent_cross_milestone_unrelated_and_post_challenge(self) -> None:
        self.init_default(depth=1, wip_author=4, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")

        for wname, role in (
            ("chal-1", "challenger"),
            ("chal-2", "challenger"),
        ):
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", wname, "--parent", "coordinator", "--tier", "1",
                    "--role", role, "--model", "model-a", "--workspace", "inherit",
                )[0],
                0,
            )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'

        # 1. Same-task r1 fail -> fix allowed for impl-a
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Initial module",
            "--owner-worker", "impl-a", "--files", "src/a.py",
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0], 0)
        self.assertEqual(
            self.run_cli("record-review", "--task", "T-01", "--reviewer", "ver-1", "--result", "fail")[0],
            0,
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0], 0)
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        self.assertEqual(self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")[0], 0)

        # 2a. Same-milestone sequential task allowed with --files overlap
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Extend module",
            "--owner-worker", "impl-a", "--files", "src/a.py",
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")[0], 0)
        self.complete_task("T-02", reviewer="ver-2")

        # 2b. Same-milestone sequential task allowed with direct --deps (no file overlap)
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Dependent consumer",
            "--owner-worker", "impl-a", "--files", "src/b.py", "--deps", "T-02",
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-03", "--status", "in_progress")[0], 0)
        self.complete_task("T-03", reviewer="ver-3")

        # 3. Concurrent in-flight task blocked for same owner
        self.run_cli(
            "add-task", "--id", "T-C1", "--milestone", "M1", "--title", "Concurrent 1",
            "--owner-worker", "impl-c", "--files", "src/c1.py",
        )
        self.run_cli(
            "add-task", "--id", "T-C2", "--milestone", "M1", "--title", "Concurrent 2",
            "--owner-worker", "impl-c", "--files", "src/c2.py",
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-C1", "--status", "in_progress")[0], 0)
        rc_conc, _, err_conc = self.run_cli("set-task-status", "--id", "T-C2", "--status", "in_progress")
        self.assertEqual(rc_conc, 1)
        self.assertIn("active in-flight task", err_conc)

        # 4. Cross-milestone task blocked for impl-a (even with --deps or overlapping file)
        self.run_cli(
            "add-task", "--id", "T-M2", "--milestone", "M2", "--title", "Wave 2 reuse",
            "--owner-worker", "impl-a", "--files", "src/a.py", "--deps", "T-03",
        )
        rc_xms, _, err_xms = self.run_cli("set-task-status", "--id", "T-M2", "--status", "in_progress")
        self.assertEqual(rc_xms, 1)
        self.assertIn("Cross-milestone author reuse is blocked", err_xms)

        # 5. Unrelated same-milestone task (neither --files overlap nor --deps) blocked
        self.run_cli(
            "add-task", "--id", "T-UNREL", "--milestone", "M1", "--title", "Unrelated work",
            "--owner-worker", "impl-a", "--files", "src/unrelated.py",
        )
        rc_unrel, _, err_unrel = self.run_cli("set-task-status", "--id", "T-UNREL", "--status", "in_progress")
        self.assertEqual(rc_unrel, 1)
        self.assertIn("Unrelated same-milestone author reuse is blocked", err_unrel)

        # 6. Post-resolve-challenge blocked for both 'continue' and 'replan' until owner rotated to fresh fixer
        for idx, (tid, owner, fixer, chal, ver, decision) in enumerate(
            (
                ("T-CH1", "impl-ch1", "fixer-1", "chal-1", "ver-ch1", "continue"),
                ("T-CH2", "impl-ch2", "fixer-2", "chal-2", "ver-ch2", "replan"),
            ),
            start=1,
        ):
            self.run_cli(
                "add-task", "--id", tid, "--milestone", "M1", "--title", f"Challenged {idx}",
                "--owner-worker", owner, "--files", f"src/ch{idx}.py",
            )
            self.run_cli("record-review", "--task", tid, "--reviewer", ver, "--result", "fail")
            self.run_cli("record-review", "--task", tid, "--reviewer", ver, "--result", "fail")
            self.assertEqual(
                self.run_cli(
                    "resolve-challenge", "--task", tid, "--challenger", chal,
                    "--decision", decision, "--reason", f"Decision {decision}",
                )[0],
                0,
            )
            rc_blk_ip, _, err_blk_ip = self.run_cli("set-task-status", "--id", tid, "--status", "in_progress")
            self.assertEqual(rc_blk_ip, 1)
            self.assertIn(f"update-task --id {tid} --owner-worker", err_blk_ip)

            self.assertEqual(
                self.run_cli("run-verify", "--task", tid, "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
                0,
            )
            rc_blk_ct, _, err_blk_ct = self.run_cli("complete-task", "--id", tid, "--reviewer", ver)
            self.assertEqual(rc_blk_ct, 1)
            self.assertIn(f"update-task --id {tid} --owner-worker", err_blk_ct)

            self.assertEqual(
                self.run_cli("update-task", "--id", tid, "--owner-worker", fixer, "--reason", "fresh fixer")[0],
                0,
            )
            self.assertEqual(self.run_cli("set-task-status", "--id", tid, "--status", "in_progress")[0], 0)
            self.assertEqual(self.run_cli("complete-task", "--id", tid, "--reviewer", ver)[0], 0)

    def test_update_task_owner_worker_enforces_author_reuse_immediately_in_flight(self) -> None:
        self.init_default(depth=1, wip_author=4, wip_review=3)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "chal-1", "--parent", "coordinator", "--tier", "1",
                "--role", "challenger", "--model", "model-a", "--workspace", "inherit",
            )[0],
            0,
        )

        # Complete T-M1 under impl-m1 in M1
        self.run_cli(
            "add-task", "--id", "T-M1", "--milestone", "M1", "--title", "Done M1",
            "--owner-worker", "impl-m1", "--files", "src/m1.py",
        )
        self.complete_task("T-M1", reviewer="ver-m1")

        # Keep T-BUSY in_progress under impl-busy
        self.run_cli(
            "add-task", "--id", "T-BUSY", "--milestone", "M1", "--title", "Busy",
            "--owner-worker", "impl-busy", "--files", "src/busy.py",
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-BUSY", "--status", "in_progress")[0], 0
        )

        # Active in_progress task T-IP in M2 owned by impl-2
        self.run_cli(
            "add-task", "--id", "T-IP", "--milestone", "M2", "--title", "Wave 2 active",
            "--owner-worker", "impl-2", "--files", "src/m2.py",
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-IP", "--status", "in_progress")[0], 0
        )

        # Active in_review task T-REV in M1 owned by impl-3 (unrelated to T-M1)
        self.run_cli(
            "add-task", "--id", "T-REV", "--milestone", "M1", "--title", "In review unrelated",
            "--owner-worker", "impl-3", "--files", "src/unrel.py",
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-REV", "--status", "in_review")[0], 0
        )

        # 1. Reassigning in_progress T-IP to concurrent owner impl-busy is blocked immediately
        rc_conc_ip, _, err_conc_ip = self.run_cli(
            "update-task", "--id", "T-IP", "--owner-worker", "impl-busy", "--reason", "bad reassign"
        )
        self.assertEqual(rc_conc_ip, 1)
        self.assertIn("active in-flight task", err_conc_ip)
        self.assertEqual(self.load_state()["tasks"]["T-IP"]["owner_worker"], "impl-2")

        # 2. Reassigning in_progress T-IP (M2) to cross-milestone author impl-m1 is blocked immediately
        rc_xms_ip, _, err_xms_ip = self.run_cli(
            "update-task", "--id", "T-IP", "--owner-worker", "impl-m1", "--reason", "cross ms"
        )
        self.assertEqual(rc_xms_ip, 1)
        self.assertIn("Cross-milestone author reuse is blocked", err_xms_ip)
        self.assertEqual(self.load_state()["tasks"]["T-IP"]["owner_worker"], "impl-2")

        # 3. Reassigning in_review T-REV to concurrent owner impl-busy is blocked immediately
        rc_conc_rev, _, err_conc_rev = self.run_cli(
            "update-task", "--id", "T-REV", "--owner-worker", "impl-busy", "--reason", "busy rev"
        )
        self.assertEqual(rc_conc_rev, 1)
        self.assertIn("active in-flight task", err_conc_rev)
        self.assertEqual(self.load_state()["tasks"]["T-REV"]["owner_worker"], "impl-3")

        # 4. Reassigning in_review T-REV to unrelated same-milestone author impl-m1 is blocked immediately
        rc_unrel_rev, _, err_unrel_rev = self.run_cli(
            "update-task", "--id", "T-REV", "--owner-worker", "impl-m1", "--reason", "unrel rev"
        )
        self.assertEqual(rc_unrel_rev, 1)
        self.assertIn("Unrelated same-milestone author reuse is blocked", err_unrel_rev)
        self.assertEqual(self.load_state()["tasks"]["T-REV"]["owner_worker"], "impl-3")

        # 5. Reassigning in_progress challenged task back to its challenged owner is blocked immediately
        self.run_cli(
            "add-task", "--id", "T-CH", "--milestone", "M1", "--title", "Challenged",
            "--owner-worker", "impl-ch", "--files", "src/ch.py",
        )
        self.run_cli("record-review", "--task", "T-CH", "--reviewer", "ver-ch", "--result", "fail")
        self.run_cli("record-review", "--task", "T-CH", "--reviewer", "ver-ch", "--result", "fail")
        self.assertEqual(
            self.run_cli(
                "resolve-challenge", "--task", "T-CH", "--challenger", "chal-1",
                "--decision", "continue", "--reason", "Fix locally",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("update-task", "--id", "T-CH", "--owner-worker", "fixer-1", "--reason", "rotate")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-CH", "--status", "in_progress")[0], 0
        )
        rc_ch_back, _, err_ch_back = self.run_cli(
            "update-task", "--id", "T-CH", "--owner-worker", "impl-ch", "--reason", "revert owner"
        )
        self.assertEqual(rc_ch_back, 1)
        self.assertIn("resolved an architecture challenge", err_ch_back)
        self.assertEqual(self.load_state()["tasks"]["T-CH"]["owner_worker"], "fixer-1")

        # 6. Reassigning in_progress T-IP to a fresh eligible author succeeds cleanly
        rc_ok, _, err_ok = self.run_cli(
            "update-task", "--id", "T-IP", "--owner-worker", "fixer-fresh", "--reason", "handoff"
        )
        self.assertEqual(rc_ok, 0, err_ok)
        self.assertEqual(self.load_state()["tasks"]["T-IP"]["owner_worker"], "fixer-fresh")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_add_worker_task_scoping_and_unknown_task_rejection(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "First",
            "--owner-worker", "impl-1", "--files", "src/a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Second",
            "--owner-worker", "impl-2", "--files", "src/b.py",
        )

        # Single --task and multi --task store assigned_tasks accurately
        rc_one, _, err_one = self.run_cli(
            "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
            "--task", "T-01",
        )
        self.assertEqual(rc_one, 0, err_one)
        rc_two, _, err_two = self.run_cli(
            "add-worker", "--name", "ver-multi", "--parent", "coordinator", "--tier", "1",
            "--role", "verifier", "--model", "model-a", "--workspace", "inherit",
            "--task", "T-01, T-02",
        )
        self.assertEqual(rc_two, 0, err_two)
        rc_none, _, err_none = self.run_cli(
            "add-worker", "--name", "impl-none", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "share",
        )
        self.assertEqual(rc_none, 0, err_none)

        workers = self.load_state()["workers"]
        self.assertEqual(workers["impl-1"]["assigned_tasks"], ["T-01"])
        self.assertEqual(workers["ver-multi"]["assigned_tasks"], ["T-01", "T-02"])
        self.assertEqual(workers["impl-none"]["assigned_tasks"], [])

        # Unknown task IDs are rejected without mutating workers
        for bad_name, bad_tasks, missing_tok in (
            ("impl-bad1", "T-999", "T-999"),
            ("impl-bad2", "T-01,T-NOPE", "T-NOPE"),
        ):
            rc_bad, _, err_bad = self.run_cli(
                "add-worker", "--name", bad_name, "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "model-a", "--workspace", "share",
                "--task", bad_tasks,
            )
            self.assertEqual(rc_bad, 1)
            self.assertIn(missing_tok, err_bad)
            self.assertNotIn(bad_name, self.load_state()["workers"])

        # apply-plan rejects unknown assigned_tasks atomically
        bad_plan = {
            "workers": [
                {
                    "name": "impl-plan-bad",
                    "parent": "coordinator",
                    "tier": 1,
                    "role": "implementer",
                    "model": "model-a",
                    "workspace": "share",
                    "task": "T-UNKNOWN",
                }
            ]
        }
        rc_ap, _, err_ap = self.run_cli("apply-plan", "--plan-json", json.dumps(bad_plan))
        self.assertEqual(rc_ap, 1)
        self.assertIn("T-UNKNOWN", err_ap)
        self.assertNotIn("impl-plan-bad", self.load_state()["workers"])
        self.assertEqual(self.run_cli("validate")[0], 0)


if __name__ == "__main__":
    unittest.main()
