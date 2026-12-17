"""Unit tests for declarative 'plan' transactions, requirements impact, anchors, and DAG validation."""

from __future__ import annotations

import json
import unittest

from tests.helpers import BaseV2TestCase


class TestPlanAndRequirements(BaseV2TestCase):
    def test_plan_init_requires_must_before_lock_and_supports_provisional_user_check(self) -> None:
        req_md = self.art / "REQUEST.md"
        req_md.write_text("# Request\nBuild solver.\n", encoding="utf-8")

        # Cannot lock without >= 1 active must requirement
        bad = self.run_plan({
            "init": {"project": "solver", "depth": 2, "vcs": "fs", "locale": "zh-CN", "repo_dir": str(self.repo)},
            "lock_request": {"goal": "Build solver", "request_file": str(req_md)},
        })
        self.assertEqual(bad.returncode, 1)
        self.assertIn("must", bad.stderr.lower())

        # Valid init with M0 user_check makes lock provisional until confirm_intent
        ok = self.run_plan({
            "init": {"project": "solver", "depth": 2, "vcs": "fs", "locale": "zh-CN", "repo_dir": str(self.repo), "blocked_domains": ["spam.example"]},
            "sources": [{"id": "SRC-1", "tier": 1, "locator": "https://docs.python.org/3/", "title": "Python Docs"}],
            "metrics": [{"name": "l2_err", "max": 1e-4, "unit": "rel"}],
            "milestones": [
                {"id": "M0", "title": "Sample check", "active": True, "user_check": True},
                {"id": "M1", "title": "Full wave", "confirm_before_activate": True},
            ],
            "requirements": [
                {"id": "REQ-1", "kind": "must", "title": "Conservative flux", "sources": ["SRC-1"]},
                {"id": "REQ-W", "kind": "wont", "title": "No GUI"},
            ],
            "lock_request": {"goal": "Build conservative solver", "request_file": str(req_md)},
        }, "-o", str(self.art / "PROGRESS.md"))
        self.assertEqual(ok.returncode, 0, msg=ok.stderr)
        data = json.loads(self.sched.read_text(encoding="utf-8"))
        self.assertTrue(data["request_anchor"]["locked"])
        self.assertTrue(data["request_anchor"]["provisional"])
        self.assertTrue((self.art / "PROGRESS.md").is_file())

        # M1 cannot activate before confirmation
        bad_act = self.run_plan({"milestones": [{"id": "M1", "op": "activate"}]})
        self.assertEqual(bad_act.returncode, 1)

        # confirm_intent promotes M0 and clears provisional anchor
        ci = self.run_plan({
            "milestones": [
                {"id": "M0", "op": "confirm_intent", "note": "Sample matches physics"},
                {"id": "M1", "op": "activate", "confirmed": True},
            ]
        })
        self.assertEqual(ci.returncode, 0, msg=ci.stderr)
        data2 = json.loads(self.sched.read_text(encoding="utf-8"))
        self.assertFalse(data2["request_anchor"]["provisional"])
        self.assertEqual(data2["request_anchor"]["baseline_must"], ["REQ-1"])
        self.assertEqual(data2["milestones"]["M1"]["status"], "active")

    def test_plan_amend_goal_with_user_seq_and_blocked_source_domain(self) -> None:
        req_md = self.art / "REQUEST.md"
        req_md.write_text("# Request v1\n", encoding="utf-8")
        self.assertEqual(
            self.run_plan({
                "init": {"project": "p", "depth": 1, "vcs": "none", "blocked_domains": ["bad.example"]},
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Alpha"}],
                "lock_request": {"goal": "Original goal", "request_file": str(req_md)},
            }).returncode,
            0,
        )
        # Blocked domain rejected
        b_src = self.run_plan({"sources": [{"id": "S-BAD", "tier": 2, "locator": "https://sub.bad.example/x", "title": "Bad"}]})
        self.assertEqual(b_src.returncode, 1)

        # Direct goal overwrite rejected without amend_goal
        b_goal = self.run_plan({"lock_request": {"goal": "Changed goal"}})
        self.assertEqual(b_goal.returncode, 1)

        # Audited amend_goal with user_seq succeeds
        req_md.write_text("# Request v2\n", encoding="utf-8")
        ok_amend = self.run_plan({
            "lock_request": {"goal": "Amended goal", "amend_goal": True, "reason": "User updated scope", "user_seq": 14, "request_file": str(req_md)}
        })
        self.assertEqual(ok_amend.returncode, 0, msg=ok_amend.stderr)
        data = json.loads(self.sched.read_text(encoding="utf-8"))
        self.assertEqual(data["request_anchor"]["core_goal"], "Amended goal")
        self.assertEqual(data["request_anchor"]["goal_history"][-1]["user_seq"], 14)

    def test_plan_dag_cycle_overlap_and_causal_req_impact(self) -> None:
        self.assertEqual(
            self.run_plan({
                "init": {"project": "dag", "depth": 1, "vcs": "none"},
                "milestones": [{"id": "M1", "title": "W1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Core"}],
                "lock_request": {"goal": "Core"},
                "tasks": [
                    {"id": "T1", "milestone": "M1", "title": "A", "files": ["src/a.py"], "reqs": ["REQ-1"]},
                    {"id": "T2", "milestone": "M1", "title": "B", "files": ["src/b.py"], "deps": ["T1"]},
                ],
            }).returncode,
            0,
        )
        # Cycle rejected
        cyc = self.run_plan({"tasks": [{"id": "T1", "op": "update", "deps": ["T2"]}]})
        self.assertEqual(cyc.returncode, 1)
        self.assertIn("Cycle", cyc.stderr)

        # Overlapping concurrent files rejected unless competitive_group or dep
        ov = self.run_plan({"tasks": [{"id": "T3", "milestone": "M1", "title": "C", "files": ["src/b.py"]}]})
        self.assertEqual(ov.returncode, 1)
        self.assertIn("overlapping", ov.stderr.lower())

        # Competitive group allows overlap
        cg = self.run_plan({
            "tasks": [
                {"id": "T4", "milestone": "M1", "title": "Alt A", "files": ["src/alt.py"], "competitive_group": "g1"},
                {"id": "T5", "milestone": "M1", "title": "Alt B", "files": ["src/alt.py"], "competitive_group": "g1"},
            ]
        })
        self.assertEqual(cg.returncode, 0, msg=cg.stderr)

        # Requirement dry-run reports causal direct + downstream tasks
        dry = self.run_plan({
            "requirements": [{"id": "REQ-1", "op": "update", "title": "Core v2", "reason": "clarify"}]
        }, "--dry-run")
        self.assertEqual(dry.returncode, 0, msg=dry.stderr)
        out = json.loads(dry.stdout)
        self.assertEqual(out["requirement_impacts"][0]["direct_tasks"], ["T1"])
        self.assertEqual(out["requirement_impacts"][0]["downstream_tasks"], ["T2"])


if __name__ == "__main__":
    unittest.main()
