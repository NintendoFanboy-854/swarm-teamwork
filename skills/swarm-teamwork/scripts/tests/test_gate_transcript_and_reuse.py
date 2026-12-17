"""Unit tests for 'gate': dual ground-truth transcript audits, role reuse, lenses, and challenges."""

from __future__ import annotations

import json
import sys
import unittest

from tests.helpers import BaseV2TestCase


class TestGateTranscriptAndReuse(BaseV2TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.brain = self.root / "brain"
        self.brain.mkdir(parents=True, exist_ok=True)
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        (self.repo / "src" / "b.py").write_text("y = 2\n", encoding="utf-8")
        (self.repo / "secret.key").write_text("top-secret\n", encoding="utf-8")
        self.assertEqual(
            self.run_plan({
                "init": {"project": "gate-test", "depth": 1, "vcs": "fs", "repo_dir": str(self.repo), "code_roots": ["src"], "denied_paths": ["secret.key"]},
                "milestones": [{"id": "M1", "title": "W1", "active": True}, {"id": "M2", "title": "W2"}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Core"}],
                "lock_request": {"goal": "Core"},
                "tasks": [
                    {"id": "T1", "milestone": "M1", "title": "Task 1", "files": ["src/a.py"], "reqs": ["REQ-1"], "review_lenses": ["correctness", "security"]},
                    {"id": "T2", "milestone": "M1", "title": "Task 2", "files": ["src/b.py"], "reqs": ["REQ-1"]},
                ],
            }).returncode,
            0,
        )
        self.assertEqual(self.run_cli("spawn", "--worker", "impl-1", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T1", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-c", "--role", "verifier", "--model", "claude-sonnet-4", "--task", "T1").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-s", "--role", "sec-auditor", "--model", "gpt-5", "--task", "T1").returncode, 0)
        self.assertEqual(self.run_cli("verify", "--task", "T1", "--cmd", f'"{sys.executable}" -B -c "print(\'3 passed\')"').returncode, 0)

    def test_gate_rejects_blind_governance_read_and_isolated_shell_from_chunked_transcript(self) -> None:
        self.write_members_json({
            "impl-1": {"conversation_id": "conv-impl-1", "model": "gemini-2.5-pro"},
            "ver-c": {"conversation_id": "conv-ver-c", "model": "claude-sonnet-4"},
            "ver-s": {"conversation_id": "conv-ver-s", "model": "gpt-5"},
        })
        # Clean implementer transcript
        self.write_chunked_transcript(self.brain, "conv-impl-1", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "input_tokens": 100, "output_tokens": 50,
             "tool_calls": [{"name": "write_file", "args": {"Path": str(self.repo / "src" / "a.py")}}]},
        ])
        # Violating verifier transcript reading blind governance file PLAN.md (encoded in compact chunks!)
        self.write_chunked_transcript(self.brain, "conv-ver-c", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 2, "input_tokens": 80, "output_tokens": 30,
             "tool_calls": [{"name": "read_file", "args": {"Path": str(self.art / "PLAN.md")}}]},
        ], compact=True, chunk_bytes=45)

        bad_gate = self.run_cli("gate", "--task", "T1", "--reviewer", "ver-c", "--result", "pass", "--lens", "correctness", "--transcript-dir", str(self.brain))
        self.assertEqual(bad_gate.returncode, 1)
        self.assertIn("blind governance", bad_gate.stderr.lower())

        # Isolated reviewer calling run_command is rejected
        fig = self.root / "plot.png"
        fig.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.assertEqual(self.run_cli("spawn", "--worker", "iso-1", "--role", "isolated-reviewer", "--model", "gemini-2.5-pro", "--task", "T1", "--sources", str(fig)).returncode, 0)
        self.write_members_json({
            "impl-1": {"conversation_id": "conv-impl-1", "model": "gemini-2.5-pro"},
            "iso-1": {"conversation_id": "conv-iso-1", "model": "gemini-2.5-pro"},
        })
        self.write_chunked_transcript(self.brain, "conv-iso-1", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1,
             "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ls"}}]},
        ])
        bad_iso = self.run_cli("gate", "--task", "T1", "--reviewer", "iso-1", "--result", "pass", "--lens", "visual", "--transcript-dir", str(self.brain))
        self.assertEqual(bad_iso.returncode, 1)
        self.assertIn("run_command", bad_iso.stderr)

    def test_gate_orthogonal_lenses_challenge_fresh_fixer_and_completion(self) -> None:
        # 2 consecutive fails trigger needs_arch_challenge
        self.assertEqual(self.run_cli("gate", "--task", "T1", "--reviewer", "ver-c", "--result", "fail", "--lens", "correctness").returncode, 0)
        p_f2 = self.run_cli("gate", "--task", "T1", "--reviewer", "ver-c", "--result", "fail", "--lens", "correctness")
        self.assertEqual(p_f2.returncode, 0, msg=p_f2.stderr)
        self.assertTrue(json.loads(p_f2.stdout)["needs_arch_challenge"])

        # Challenger resolves with replan; old owner impl-1 cannot complete without fresh fixer
        self.assertEqual(self.run_cli("spawn", "--worker", "chal-1", "--role", "challenger", "--model", "gpt-5", "--task", "T1").returncode, 0)
        self.assertEqual(self.run_cli("gate", "--task", "T1", "--challenger", "chal-1", "--decision", "replan", "--reason", "Split parser").returncode, 0)

        # Fresh fixer assigned
        self.assertEqual(self.run_cli("spawn", "--worker", "fix-1", "--role", "fixer", "--model", "gemini-2.5-pro", "--task", "T1", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_cli("verify", "--task", "T1", "--cmd", f'"{sys.executable}" -B -c "print(\'5 passed\')"').returncode, 0)

        # Same reviewer cannot cover both lenses
        self.assertEqual(self.run_cli("gate", "--task", "T1", "--reviewer", "ver-c", "--result", "pass", "--lens", "correctness").returncode, 0)
        bad_reuse = self.run_cli("gate", "--task", "T1", "--reviewer", "ver-c", "--result", "pass", "--lens", "security")
        self.assertEqual(bad_reuse.returncode, 1)

        # Distinct reviewer completes second lens and task atomically
        ok_done = self.run_cli("gate", "--task", "T1", "--reviewer", "ver-s", "--result", "pass", "--lens", "security", "--complete", "--kill-worker", "--seq", "1", "-o", str(self.art / "PROGRESS.md"))
        self.assertEqual(ok_done.returncode, 0, msg=ok_done.stderr)
        out = json.loads(ok_done.stdout)
        self.assertTrue(out["completed"])
        self.assertIn("fix-1", out["killed_workers"])

        # Same reviewer cannot review T2
        bad_xtask = self.run_cli("gate", "--task", "T2", "--reviewer", "ver-s", "--result", "pass")
        self.assertEqual(bad_xtask.returncode, 1)

        # Author reuse on unrelated T2 (no dep and no file overlap) is blocked
        self.assertEqual(self.run_plan({"tasks": [{"id": "T2", "op": "update", "owner": "fix-1"}]}).returncode, 0)
        bad_author = self.run_plan({"tasks": [{"id": "T2", "op": "status", "status": "in_progress"}]})
        self.assertEqual(bad_author.returncode, 1)
        self.assertIn("overlap", bad_author.stderr.lower())


if __name__ == "__main__":
    unittest.main()
