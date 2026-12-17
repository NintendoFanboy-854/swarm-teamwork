"""Unit tests for 'close-wave', monitor transcript audit, DAG cost backfill, archiving, and 'view'."""

from __future__ import annotations

import json
import sys
import unittest

from tests.helpers import BaseV2TestCase


class TestCloseWaveTelemetryAndView(BaseV2TestCase):
    def test_close_wave_enforces_monitor_rotation_transcript_audit_archiving_and_stats(self) -> None:
        brain = self.root / "brain"
        brain.mkdir(parents=True, exist_ok=True)
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        (self.art / "DECISIONS.md").write_text("# Decisions\n\n## [M1] Wave 1 Choice\nUse RK4.\n\n## [M2] Next\nPending.\n", encoding="utf-8")

        self.assertEqual(
            self.run_plan({
                "init": {"project": "cw-test", "depth": 1, "vcs": "fs", "repo_dir": str(self.repo), "code_roots": ["src"]},
                "milestones": [{"id": "M1", "title": "Wave 1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Core"}],
                "lock_request": {"goal": "Core"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Solver", "files": ["src/a.py"], "reqs": ["REQ-1"]}],
            }).returncode,
            0,
        )
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m1", "--role", "monitor", "--model", "gemini-2.5-flash", "--milestone", "M1").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "impl-1", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T1", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-1", "--role", "verifier", "--model", "claude-sonnet-4", "--task", "T1").returncode, 0)

        self.write_members_json({
            "monitor-m1": {"conversation_id": "conv-mon-1", "model": "gemini-2.5-flash"},
            "impl-1": {"conversation_id": "conv-impl-1", "model": "gemini-2.5-pro"},
            "ver-1": {"conversation_id": "conv-ver-1", "model": "claude-sonnet-4"},
        })
        self.write_chunked_transcript(brain, "conv-impl-1", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:00:00Z", "model": "gemini-2.5-pro", "input_tokens": 500, "cache_read_tokens": 200, "output_tokens": 120,
             "tool_calls": [{"name": "write_file", "args": {"Path": str(self.repo / "src" / "a.py")}}]},
        ])
        self.write_chunked_transcript(brain, "conv-ver-1", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:02:00Z", "model": "claude-sonnet-4", "input_tokens": 300, "cache_read_tokens": 100, "output_tokens": 80,
             "tool_calls": [{"name": "read_file", "args": {"Path": str(self.repo / "src" / "a.py")}}]},
        ])
        # Violating monitor calling swarm{action:"model"}
        self.write_chunked_transcript(brain, "conv-mon-1", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:01:00Z", "model": "gemini-2.5-flash", "input_tokens": 100, "output_tokens": 20,
             "tool_calls": [{"name": "swarm", "args": {"action": "model", "name": "monitor-m1", "model": "claude-sonnet-4"}}]},
        ])

        self.assertEqual(self.run_cli("verify", "--task", "T1", "--cmd", f'"{sys.executable}" -B -c "print(\'2 passed\')"').returncode, 0)
        self.assertEqual(self.run_cli("gate", "--task", "T1", "--reviewer", "ver-1", "--result", "pass", "--complete", "--kill-worker", "--seq", "1", "--transcript-dir", str(brain)).returncode, 0)

        # Cannot close wave while monitor-m1 is still active
        cw_act = self.run_cli("close-wave", "--milestone", "M1", "--seq", "2", "--transcript-dir", str(brain))
        self.assertEqual(cw_act.returncode, 1)
        self.assertIn("monitor", cw_act.stderr.lower())

        # Kill monitor-m1; close-wave now catches monitor's forbidden swarm{action:"model"} call
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m1", "--kill").returncode, 0)
        cw_viol = self.run_cli("close-wave", "--milestone", "M1", "--seq", "2", "--transcript-dir", str(brain))
        self.assertEqual(cw_viol.returncode, 1)
        self.assertIn("forbidden swarm action", cw_viol.stderr.lower())

        # Replace monitor transcript with clean read_board call and close wave cleanly
        self.write_chunked_transcript(brain, "conv-mon-1", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:01:00Z", "model": "gemini-2.5-flash", "input_tokens": 100, "output_tokens": 20,
             "tool_calls": [{"name": "read_board", "args": {}}]},
        ])
        cat = self.guards_dir / "model-catalog.json"
        cw_ok = self.run_cli("close-wave", "--milestone", "M1", "--seq", "2", "--check-completion", "--catalog", str(cat), "--transcript-dir", str(brain))
        self.assertEqual(cw_ok.returncode, 0, msg=cw_ok.stderr)
        cw_out = json.loads(cw_ok.stdout)
        self.assertTrue((self.art / "archive" / "M1" / "schedule_slice.json").is_file())
        self.assertTrue((self.art / "archive" / "M1" / "DECISIONS.md").is_file())
        self.assertTrue((self.art / "HANDOFF.md").is_file())
        self.assertTrue((self.art / "PROGRESS.md").is_file())
        self.assertIn("Cost and Rework Telemetry", (self.art / "HANDOFF.md").read_text(encoding="utf-8"))
        self.assertEqual(cw_out["status"], "closed")

        # view --stats, --task, --validate --check-completion
        vs = self.run_cli("view", "--stats", "--json", "--transcript-dir", str(brain))
        self.assertEqual(vs.returncode, 0, msg=vs.stderr)
        stats = json.loads(vs.stdout)["models"]
        self.assertEqual(stats["gemini-2.5-pro"]["tasks_done"], 1)
        self.assertGreater(stats["gemini-2.5-pro"]["effective_tokens_per_done_task"], 0)

        vv = self.run_cli("view", "--validate", "--check-completion", "--json")
        self.assertEqual(vv.returncode, 0, msg=vv.stderr)
        self.assertTrue(json.loads(vv.stdout)["valid"])

        vt = self.run_cli("view", "--task", "T1", "--json")
        self.assertEqual(vt.returncode, 0, msg=vt.stderr)
        self.assertEqual(json.loads(vt.stdout)["status"], "done")


if __name__ == "__main__":
    unittest.main()
