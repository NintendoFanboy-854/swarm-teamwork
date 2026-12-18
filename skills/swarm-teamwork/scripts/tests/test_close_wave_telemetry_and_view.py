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

    def test_monitor_builtin_skill_allowlist_and_auditable_discard_recovery(self) -> None:
        brain = self.root / "brain"
        brain.mkdir(parents=True, exist_ok=True)
        app_data = self.root / "antigravity_app"
        mon_skill = app_data / "builtin" / "skills" / "swarm_monitor" / "SKILL.md"
        mon_skill.parent.mkdir(parents=True, exist_ok=True)
        mon_skill.write_text("# swarm_monitor\n", encoding="utf-8")
        env_extra = {"ANTIGRAVITY_APP_DATA_DIR": str(app_data)}

        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        deliv = self.root / "report.md"
        deliv.write_text("# Report\nObserved value = 1.0.\n", encoding="utf-8")

        self.assertEqual(
            self.run_plan({
                "init": {"project": "discard-test", "depth": 1, "vcs": "fs", "repo_dir": str(self.repo), "code_roots": ["src"]},
                "milestones": [{"id": "M1", "title": "Wave 1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Deliver report"}],
                "lock_request": {"goal": "Deliver verified report"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Report", "files": ["src/a.py"], "reqs": ["REQ-1"], "require_cold_review": True}],
            }).returncode,
            0,
        )
        self.assertEqual(self.run_cli("spawn", "--worker", "impl-1", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T1", "--bind-owner").returncode, 0)
        p_iso_bad = self.run_cli("spawn", "--worker", "iso-bad", "--role", "isolated-reviewer", "--model", "claude-sonnet-4", "--task", "T1", "--sources", str(deliv))
        self.assertEqual(p_iso_bad.returncode, 0, msg=p_iso_bad.stderr)
        iso_bad_out = json.loads(p_iso_bad.stdout)
        self.assertIn("AGENTS.md", iso_bad_out["board_pointer"])
        self.assertLess(len(iso_bad_out["board_pointer"]), 500)

        p_iso_good = self.run_cli("spawn", "--worker", "iso-good", "--role", "isolated-reviewer", "--model", "claude-sonnet-4", "--task", "T1")
        self.assertEqual(p_iso_good.returncode, 0, msg=p_iso_good.stderr)
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m1", "--role", "monitor", "--model", "gemini-2.5-flash", "--milestone", "M1").returncode, 0)

        self.write_members_json({
            "impl-1": {"conversation_id": "conv-impl-d", "model": "gemini-2.5-pro"},
            "iso-bad": {"conversation_id": "conv-iso-bad", "model": "claude-sonnet-4"},
            "iso-good": {"conversation_id": "conv-iso-good", "model": "claude-sonnet-4"},
            "monitor-m1": {"conversation_id": "conv-mon-d1", "model": "gemini-2.5-flash"},
        })
        self.write_chunked_transcript(brain, "conv-impl-d", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:00:00Z", "model": "gemini-2.5-pro", "input_tokens": 200, "output_tokens": 50,
             "tool_calls": [{"name": "write_file", "args": {"Path": str(self.repo / "src" / "a.py")}}]},
        ])
        # iso-bad triggered run_command and read_board before reading deliverables
        self.write_chunked_transcript(brain, "conv-iso-bad", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:01:00Z", "model": "claude-sonnet-4", "input_tokens": 90, "output_tokens": 20,
             "tool_calls": [{"name": "run_command", "args": {"CommandLine": "conda info"}}, {"name": "read_board", "args": {}}]},
        ])
        # iso-good reads only staged deliverable and writes review
        self.write_chunked_transcript(brain, "conv-iso-good", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:02:00Z", "model": "claude-sonnet-4", "input_tokens": 150, "output_tokens": 40,
             "tool_calls": [{"name": "read_file", "args": {"Path": str(self.art / "isolated" / "T1" / "item_01.md")}}]},
        ])
        # monitor-m1 violates with grep_search (and later we test clean replacement reading builtin swarm_monitor/SKILL.md)
        self.write_chunked_transcript(brain, "conv-mon-d1", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:01:00Z", "model": "gemini-2.5-flash", "input_tokens": 50, "output_tokens": 10,
             "tool_calls": [{"name": "grep_search", "args": {"Query": "x"}}]},
        ])

        self.assertEqual(self.run_cli("verify", "--task", "T1", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"').returncode, 0)
        self.assertEqual(
            self.run_cli("gate", "--task", "T1", "--reviewer", "iso-good", "--result", "pass", "--complete", "--kill-worker", "--seq", "1", "--transcript-dir", str(brain), env_extra=env_extra).returncode,
            0,
        )

        # Normal kill of iso-bad and monitor-m1 still blocks close-wave (no silent laundering)
        self.assertEqual(self.run_cli("spawn", "--worker", "iso-bad,monitor-m1", "--kill").returncode, 0)
        cw_block = self.run_cli("close-wave", "--milestone", "M1", "--seq", "2", "--transcript-dir", str(brain), env_extra=env_extra)
        self.assertEqual(cw_block.returncode, 1)
        self.assertIn("--discard", cw_block.stderr)

        # Cannot discard iso-good because it produced an accepted review
        p_bad_disc = self.run_cli("spawn", "--worker", "iso-good", "--kill", "--discard", "--reason", "cannot discard accepted reviewer")
        self.assertEqual(p_bad_disc.returncode, 1)
        self.assertIn("contributed", p_bad_disc.stderr.lower())

        # Discard already-killed iso-bad and monitor-m1 with explicit audit reasons
        p_disc = self.run_cli("spawn", "--worker", "iso-bad", "--kill", "--discard", "--reason", "Aborted on turn 1 from AGENTS.md conda check; replaced by iso-good")
        self.assertEqual(p_disc.returncode, 0, msg=p_disc.stderr)
        self.assertIn("iso-bad", json.loads(p_disc.stdout)["discarded"])

        # Discarded worker cannot be used in gate
        p_gate_disc = self.run_cli("gate", "--task", "T1", "--reviewer", "iso-bad", "--result", "fail", "--transcript-dir", str(brain))
        self.assertEqual(p_gate_disc.returncode, 1)
        self.assertIn("discarded", p_gate_disc.stderr.lower())

        # Discarding sole monitor without a clean replacement must still fail close-wave
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m1", "--kill", "--discard", "--reason", "aborted monitor").returncode, 0)
        cw_no_mon = self.run_cli("close-wave", "--milestone", "M1", "--seq", "2", "--transcript-dir", str(brain), env_extra=env_extra)
        self.assertEqual(cw_no_mon.returncode, 1)
        self.assertIn("lacks a clean non-discarded 'monitor' replacement", cw_no_mon.stderr)

        # Spawn clean replacement monitor-m1b that reads builtin swarm_monitor/SKILL.md + brief + monitor-guide.md + manage_task
        p_mon2 = self.run_cli("spawn", "--worker", "monitor-m1b", "--role", "monitor", "--model", "gemini-2.5-flash", "--milestone", "M1")
        self.assertEqual(p_mon2.returncode, 0, msg=p_mon2.stderr)
        mon2_guide = json.loads(p_mon2.stdout)["role_guide"]
        self.write_members_json({
            "impl-1": {"conversation_id": "conv-impl-d", "model": "gemini-2.5-pro"},
            "iso-bad": {"conversation_id": "conv-iso-bad", "model": "claude-sonnet-4"},
            "iso-good": {"conversation_id": "conv-iso-good", "model": "claude-sonnet-4"},
            "monitor-m1": {"conversation_id": "conv-mon-d1", "model": "gemini-2.5-flash"},
            "monitor-m1b": {"conversation_id": "conv-mon-d2", "model": "gemini-2.5-flash"},
        })
        self.write_chunked_transcript(brain, "conv-mon-d2", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-01T00:03:00Z", "model": "gemini-2.5-flash", "input_tokens": 80, "output_tokens": 20,
             "tool_calls": [
                 {"name": "read_file", "args": {"Path": str(mon_skill)}},
                 {"name": "read_file", "args": {"Path": mon2_guide}},
                 {"name": "read_file", "args": {"Path": str(self.art / "briefs" / "monitor-m1b.md")}},
                 {"name": "manage_task", "args": {"Action": "list"}},
                 {"name": "read_board", "args": {}},
             ]},
        ])
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m1b", "--kill").returncode, 0)

        cw_ok = self.run_cli("close-wave", "--milestone", "M1", "--seq", "2", "--check-completion", "--transcript-dir", str(brain), env_extra=env_extra)
        self.assertEqual(cw_ok.returncode, 0, msg=cw_ok.stderr)
        cw_out = json.loads(cw_ok.stdout)
        self.assertEqual(cw_out["status"], "closed")
        disc_map = {item["worker"]: item for item in cw_out["discarded_workers_audited"]}
        self.assertEqual(disc_map["iso-bad"]["status"], "discarded_exempted")
        self.assertEqual(len(disc_map["iso-bad"]["violations"]), 2)
        self.assertEqual(disc_map["monitor-m1"]["status"], "discarded_exempted")
        handoff_txt = (self.art / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn("## Discarded Workers", handoff_txt)
        self.assertIn("`iso-bad`", handoff_txt)
        self.assertIn("`monitor-m1`", handoff_txt)
        slice_data = json.loads((self.art / "archive" / "M1" / "schedule_slice.json").read_text(encoding="utf-8"))
        self.assertTrue(slice_data["workers"]["iso-bad"]["discarded"])
        self.assertEqual(len(slice_data["workers"]["iso-bad"]["discard_audit_violations"]), 2)


if __name__ == "__main__":
    unittest.main()
