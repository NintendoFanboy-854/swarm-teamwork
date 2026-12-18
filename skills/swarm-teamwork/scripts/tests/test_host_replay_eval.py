"""Sanitized real-host transcript replay and harness regression suite."""

from __future__ import annotations

import json
import sys
import unittest

from tests.helpers import BaseV2TestCase


class TestHostReplayEval(BaseV2TestCase):
    def _write_subagent_meta(self, worker_name: str, conv_id: str) -> None:
        sdir = self.art / ".system_generated" / "subagents"
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / f"{conv_id}.json").write_text(
            json.dumps({
                "conversationId": conv_id,
                "subagentDescriptor": {"role": f"Swarm Worker ({worker_name})"},
            }),
            encoding="utf-8",
        )

    def test_replay_compact_chunked_subagents_skills_and_turn1_agents_md_collision(self) -> None:
        brain = self.root / "brain"
        brain.mkdir(parents=True, exist_ok=True)
        app_data = self.root / "app_data"
        mon_skill = app_data / "builtin" / "skills" / "swarm_monitor" / "SKILL.md"
        mon_skill.parent.mkdir(parents=True, exist_ok=True)
        mon_skill.write_text("# swarm_monitor\n", encoding="utf-8")
        user_skill = app_data / "skills" / "review-rules" / "SKILL.md"
        user_skill.parent.mkdir(parents=True, exist_ok=True)
        user_skill.write_text("# review-rules\n", encoding="utf-8")
        env_extra = {"ANTIGRAVITY_APP_DATA_DIR": str(app_data)}

        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "core.py").write_text("def compute(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
        deliv = self.root / "summary.md"
        deliv.write_text("# Summary\nMeasured output = 2.0.\n", encoding="utf-8")

        self.assertEqual(
            self.run_plan({
                "init": {"project": "replay-eval", "depth": 1, "vcs": "fs", "repo_dir": str(self.repo), "code_roots": ["src"], "locale": "zh-CN"},
                "milestones": [{"id": "M4", "title": "Wave 4", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Deliver summary"}],
                "lock_request": {"goal": "Deliver verified summary"},
                "tasks": [{"id": "T-406", "milestone": "M4", "title": "Summary", "files": ["src/core.py"], "reqs": ["REQ-1"], "require_cold_review": True}],
            }).returncode,
            0,
        )

        self.assertEqual(self.run_cli("spawn", "--worker", "impl-t406", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T-406", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "iso-t406", "--role", "isolated-reviewer", "--model", "claude-sonnet-4", "--task", "T-406", "--sources", str(deliv)).returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "iso-t406-leak", "--role", "isolated-reviewer", "--model", "claude-sonnet-4", "--task", "T-406").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "iso-t406-b", "--role", "isolated-reviewer", "--model", "claude-sonnet-4", "--task", "T-406").returncode, 0)
        p_mon = self.run_cli("spawn", "--worker", "monitor-m4", "--role", "monitor", "--model", "gemini-2.5-flash", "--milestone", "M4")
        self.assertEqual(p_mon.returncode, 0, msg=p_mon.stderr)
        mon_guide = json.loads(p_mon.stdout)["role_guide"]

        # Discover strictly via subagents/*.json (no members.json) and compact byte-sliced chunks (47-byte slices)
        self._write_subagent_meta("impl-t406", "conv-r-impl")
        self._write_subagent_meta("iso-t406", "conv-r-isobad")
        self._write_subagent_meta("iso-t406-leak", "conv-r-isoleak")
        self._write_subagent_meta("iso-t406-b", "conv-r-isogood")
        self._write_subagent_meta("monitor-m4", "conv-r-mon")

        self.write_chunked_transcript(brain, "conv-r-impl", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:00:00Z", "model": "gemini-2.5-pro", "input_tokens": 500, "output_tokens": 120,
             "tool_calls": [{"name": "write_file", "args": {"Path": str(self.repo / "src" / "core.py"), "Note": "中文UTF8切片边界"}}]},
        ], compact=True, chunk_bytes=47)
        # iso-t406 hit workspace AGENTS.md conda rule on Turn 1 before reading deliverables
        self.write_chunked_transcript(brain, "conv-r-isobad", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:01:00Z", "model": "claude-sonnet-4", "input_tokens": 80, "output_tokens": 20,
             "tool_calls": [{"name": "run_command", "args": {"CommandLine": "conda env list"}}, {"name": "read_board", "args": {"since": 0}}]},
        ], compact=True, chunk_bytes=47)
        # iso-t406-leak attempts to read monitor-only builtin swarm_monitor skill (must be rejected)
        self.write_chunked_transcript(brain, "conv-r-isoleak", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:01:30Z", "model": "claude-sonnet-4", "input_tokens": 80, "output_tokens": 20,
             "tool_calls": [{"name": "read_file", "args": {"Path": str(mon_skill)}}]},
        ], compact=True, chunk_bytes=47)
        # iso-t406-b reads global user skill + staged anonymized deliverable + writes review
        self.write_chunked_transcript(brain, "conv-r-isogood", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:02:00Z", "model": "claude-sonnet-4", "input_tokens": 200, "output_tokens": 60,
             "tool_calls": [
                 {"name": "read_file", "args": {"Path": str(user_skill)}},
                 {"name": "read_file", "args": {"Path": str(self.art / "isolated" / "T-406" / "item_01.md")}},
                 {"name": "write_file", "args": {"Path": str(self.art / "reviews" / "T-406-r1.md")}},
             ]},
        ], compact=True, chunk_bytes=47)
        # monitor-m4 reads builtin swarm_monitor/SKILL.md + localized monitor-guide.md + brief + manages cron + posts quota alert
        self.write_chunked_transcript(brain, "conv-r-mon", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:03:00Z", "model": "gemini-2.5-flash", "input_tokens": 120, "output_tokens": 30,
             "tool_calls": [
                 {"name": "read_file", "args": {"Path": str(mon_skill)}},
                 {"name": "read_file", "args": {"Path": mon_guide}},
                 {"name": "read_file", "args": {"Path": str(self.art / "briefs" / "monitor-m4.md")}},
                 {"name": "schedule", "args": {"CronExpression": "*/3 * * * *", "IsDaemon": True, "Prompt": "tick"}},
                 {"name": "manage_task", "args": {"Action": "list"}},
                 {"name": "read_board", "args": {"status": True}},
                 {"name": "post_message", "args": {"Message": "@coordinator [quota] low quota notice"}},
             ]},
        ], compact=True, chunk_bytes=47)

        self.assertEqual(self.run_cli("verify", "--task", "T-406", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"').returncode, 0)

        # isolated-reviewer reading monitor-only builtin skill must fail gate
        p_leak = self.run_cli("gate", "--task", "T-406", "--reviewer", "iso-t406-leak", "--result", "pass", "--transcript-dir", str(brain), env_extra=env_extra)
        self.assertEqual(p_leak.returncode, 1)
        self.assertIn("outside staged allowlist", p_leak.stderr)

        # Clean iso-t406-b passes gate --complete
        p_ok = self.run_cli("gate", "--task", "T-406", "--reviewer", "iso-t406-b", "--result", "pass", "--complete", "--kill-worker", "--seq", "10", "--transcript-dir", str(brain), env_extra=env_extra)
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)

        # Discard aborted isolated reviewers and retire clean monitor-m4
        self.assertEqual(self.run_cli("spawn", "--worker", "iso-t406,iso-t406-leak", "--kill", "--discard", "--reason", "Aborted on turn 1 before contributing; replaced by iso-t406-b").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m4", "--kill").returncode, 0)

        cw = self.run_cli("close-wave", "--milestone", "M4", "--seq", "11", "--check-completion", "--transcript-dir", str(brain), env_extra=env_extra)
        self.assertEqual(cw.returncode, 0, msg=cw.stderr)
        cw_out = json.loads(cw.stdout)
        self.assertEqual(cw_out["status"], "closed")
        self.assertEqual(len(cw_out["discarded_workers_audited"]), 2)

    def test_baseline_cmd_injection_entropy_drift_and_overhead_advisory(self) -> None:
        brain = self.root / "brain"
        brain.mkdir(parents=True, exist_ok=True)
        src_dir = self.repo / "src"
        src_dir.mkdir(parents=True, exist_ok=True)
        (src_dir / "mod.py").write_text(
            "def calc(x: int) -> int:\n"
            "    a = x + 1\n"
            "    b = a * 2\n"
            "    c = b - 3\n"
            "    return c\n",
            encoding="utf-8",
        )
        deliv = self.root / "note.md"
        deliv.write_text("# Note\nResult = 5.\n", encoding="utf-8")
        bcmd = f'"{sys.executable}" -B -c "print(\'2 passed\')"'

        self.assertEqual(
            self.run_plan({
                "init": {
                    "project": "entropy-eval",
                    "depth": 1,
                    "vcs": "fs",
                    "repo_dir": str(self.repo),
                    "code_roots": ["src"],
                    "baseline_cmd": bcmd,
                },
                "milestones": [{"id": "M1", "title": "Wave 1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Baseline and check"}],
                "lock_request": {"goal": "Verify baseline and entropy tracking"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Feature", "files": ["src/mod.py", "src/mod2.py"], "reqs": ["REQ-1"]}],
            }).returncode,
            0,
        )

        # Save initial repo_mass baseline
        p_base = self.run_cli("verify", "--check-code", "--save-baseline")
        self.assertEqual(p_base.returncode, 0, msg=p_base.stderr)

        # Standalone --baseline succeeds; combining --baseline with --cmd fails
        p_st_base = self.run_cli("verify", "--baseline")
        self.assertEqual(p_st_base.returncode, 0, msg=p_st_base.stderr)
        self.assertTrue(json.loads(p_st_base.stdout)["baseline"])
        self.assertEqual(self.run_cli("verify", "--baseline", "--cmd", "echo hi").returncode, 1)

        # Spawn workers and verify baseline_cmd appears in implementer brief only (never isolated-reviewer or monitor)
        self.assertEqual(self.run_cli("spawn", "--worker", "impl-1", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T1", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-1", "--role", "verifier", "--model", "claude-sonnet-4", "--task", "T1").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "iso-1", "--role", "isolated-reviewer", "--model", "claude-sonnet-4", "--task", "T1", "--sources", str(deliv)).returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m1", "--role", "monitor", "--model", "gemini-2.5-flash", "--milestone", "M1").returncode, 0)

        self.assertIn("Baseline Command:", (self.art / "briefs" / "impl-1.md").read_text(encoding="utf-8"))
        self.assertNotIn("Baseline Command:", (self.art / "briefs" / "iso-1.md").read_text(encoding="utf-8"))
        self.assertNotIn("Baseline Command:", (self.art / "briefs" / "monitor-m1.md").read_text(encoding="utf-8"))

        # Introduce cross-file duplicate function and unreferenced symbol to trigger non-blocking [entropy] warnings at close-wave
        dup_fn = (
            "def calc(x: int) -> int:\n"
            "    a = x + 1\n"
            "    b = a * 2\n"
            "    c = b - 3\n"
            "    d = c + 4\n"
            "    e = d * 5\n"
            "    return e\n"
        )
        (src_dir / "mod.py").write_text(dup_fn, encoding="utf-8")
        (src_dir / "mod2.py").write_text(dup_fn.replace("def calc", "def _unused_dup"), encoding="utf-8")

        # Task-level verify --baseline
        p_tv = self.run_cli("verify", "--task", "T1", "--baseline")
        self.assertEqual(p_tv.returncode, 0, msg=p_tv.stderr)
        self.assertEqual(json.loads(p_tv.stdout)["label"], "baseline")

        # High monitor overhead (> 25%) to trigger [overhead] advisory
        self.write_members_json({
            "impl-1": {"conversation_id": "conv-e-impl", "model": "gemini-2.5-pro"},
            "ver-1": {"conversation_id": "conv-e-ver", "model": "claude-sonnet-4"},
            "iso-1": {"conversation_id": "conv-e-iso", "model": "claude-sonnet-4"},
            "monitor-m1": {"conversation_id": "conv-e-mon", "model": "gemini-2.5-flash"},
        })
        self.write_chunked_transcript(brain, "conv-e-impl", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:00:00Z", "model": "gemini-2.5-pro", "input_tokens": 100, "output_tokens": 50,
             "tool_calls": [{"name": "write_file", "args": {"Path": str(src_dir / "mod.py")}}]},
        ])
        self.write_chunked_transcript(brain, "conv-e-ver", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:01:00Z", "model": "claude-sonnet-4", "input_tokens": 100, "output_tokens": 50,
             "tool_calls": [{"name": "read_file", "args": {"Path": str(src_dir / "mod.py")}}]},
        ])
        self.write_chunked_transcript(brain, "conv-e-iso", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:01:30Z", "model": "claude-sonnet-4", "input_tokens": 50, "output_tokens": 10,
             "tool_calls": [{"name": "read_file", "args": {"Path": str(self.art / "isolated" / "T1" / "item_01.md")}}]},
        ])
        self.write_chunked_transcript(brain, "conv-e-mon", [
            {"source": "MODEL", "type": "PLANNER_RESPONSE", "step_index": 1, "created_at": "2026-12-02T00:02:00Z", "model": "gemini-2.5-flash", "input_tokens": 500, "output_tokens": 100,
             "tool_calls": [{"name": "read_board", "args": {}}]},
        ])

        self.assertEqual(self.run_cli("gate", "--task", "T1", "--reviewer", "ver-1", "--result", "pass", "--complete", "--kill-worker", "--seq", "1", "--transcript-dir", str(brain)).returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "iso-1,monitor-m1", "--kill").returncode, 0)

        cw = self.run_cli("close-wave", "--milestone", "M1", "--seq", "2", "--check-completion", "--transcript-dir", str(brain))
        self.assertEqual(cw.returncode, 0, msg=cw.stderr)
        cw_out = json.loads(cw.stdout)
        self.assertIn("entropy_report", cw_out)
        self.assertGreater(cw_out["entropy_report"]["duplicate_blocks_count"], 0)
        self.assertTrue(any(w.startswith("[entropy]") for w in cw_out["warnings"]))
        self.assertFalse(any(w.startswith("[overhead]") for w in cw_out["warnings"]))
        handoff_txt = (self.art / "HANDOFF.md").read_text(encoding="utf-8")
        self.assertIn("## Structural Entropy Summary", handoff_txt)
        self.assertIn("Orchestration overhead share:", handoff_txt)

    def test_view_parallel_layers_ready_tasks_jit_hint_wip_update_and_wide_scope_warning(self) -> None:
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        for name in ("t0.py", "t1.py", "t2.py", "t3.py", "t4.py", "t5.py"):
            (self.repo / "src" / name).write_text("x = 1\n", encoding="utf-8")

        p_init = self.run_plan({
            "init": {"project": "dag-fanout", "depth": 1, "vcs": "fs", "repo_dir": str(self.repo), "code_roots": ["src"]},
            "milestones": [{"id": "M1", "title": "Fanout Wave", "active": True}],
            "requirements": [{"id": "REQ-1", "kind": "must", "title": "Parallel pipeline"}],
            "lock_request": {"goal": "Build fanout pipeline"},
            "tasks": [
                {"id": "T0", "milestone": "M1", "title": "Contracts", "files": ["src/"], "reqs": ["REQ-1"]},
                {"id": "T1", "milestone": "M1", "title": "Leaf 1", "files": ["src/t1.py"], "deps": ["T0"], "reqs": ["REQ-1"]},
                {"id": "T2", "milestone": "M1", "title": "Leaf 2", "files": ["src/t2.py"], "deps": ["T0"], "reqs": ["REQ-1"]},
                {"id": "T3", "milestone": "M1", "title": "Leaf 3", "files": ["src/t3.py"], "deps": ["T0"], "reqs": ["REQ-1"]},
                {"id": "T4", "milestone": "M1", "title": "Leaf 4", "files": ["src/t4.py"], "deps": ["T0"], "reqs": ["REQ-1"]},
                {"id": "T5", "milestone": "M1", "title": "Integrate", "files": ["src/t5.py"], "deps": ["T1", "T2", "T3", "T4"], "reqs": ["REQ-1"]},
            ],
        })
        self.assertEqual(p_init.returncode, 0, msg=p_init.stderr)
        init_out = json.loads(p_init.stdout)
        self.assertTrue(any("[scope]" in w for w in init_out.get("warnings") or []))

        # Narrow T0 from entire code_root 'src/' to 'src/t0.py'; [scope] warning clears
        p_narrow = self.run_plan({"tasks": [{"id": "T0", "op": "update", "files": ["src/t0.py"]}]})
        self.assertEqual(p_narrow.returncode, 0, msg=p_narrow.stderr)
        self.assertFalse(any("[scope]" in w for w in json.loads(p_narrow.stdout).get("warnings") or []))

        v0 = self.run_cli("view", "--active", "--json")
        self.assertEqual(v0.returncode, 0, msg=v0.stderr)
        v0_out = json.loads(v0.stdout)
        self.assertEqual([r["id"] for r in v0_out["ready_tasks"]], ["T0"])
        self.assertEqual(v0_out["ready_tasks"][0]["blocks_count"], 5)
        self.assertEqual(v0_out["max_parallel_width"], 4)
        self.assertEqual(
            v0_out["parallel_layers"],
            [
                {"layer": 0, "tasks": ["T0"]},
                {"layer": 1, "tasks": ["T1", "T2", "T3", "T4"]},
                {"layer": 2, "tasks": ["T5"]},
            ],
        )

        # Complete T0; gate JIT hint should announce parallel ready batch T1..T4
        self.assertEqual(self.run_cli("spawn", "--worker", "impl-0", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T0", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-0", "--role", "verifier", "--model", "claude-sonnet-4", "--task", "T0").returncode, 0)
        self.assertEqual(self.run_cli("verify", "--task", "T0", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"').returncode, 0)
        p_gate0 = self.run_cli("gate", "--task", "T0", "--reviewer", "ver-0", "--result", "pass", "--complete", "--kill-worker", "--seq", "1")
        self.assertEqual(p_gate0.returncode, 0, msg=p_gate0.stderr)
        self.assertIn("ready to swarm in parallel now", p_gate0.stderr)

        v1 = self.run_cli("view", "--active", "--json")
        self.assertEqual(v1.returncode, 0, msg=v1.stderr)
        self.assertEqual([r["id"] for r in json.loads(v1.stdout)["ready_tasks"]], ["T1", "T2", "T3", "T4"])

        # Default wip_author=3 blocks 4 concurrent in_progress leaves; explicit runtime wip_limits update unblocks them
        p_wip_fail = self.run_plan({
            "tasks": [{"id": tid, "op": "status", "status": "in_progress"} for tid in ("T1", "T2", "T3", "T4")],
        })
        self.assertEqual(p_wip_fail.returncode, 1)
        self.assertIn("WIP author limit exceeded", p_wip_fail.stderr)

        p_wip_ok = self.run_plan({
            "wip_limits": {"author": 4, "review": 3, "reason": "Wave M1 has 4 disjoint independent leaves"},
            "tasks": [{"id": tid, "op": "status", "status": "in_progress"} for tid in ("T1", "T2", "T3", "T4")],
        })
        self.assertEqual(p_wip_ok.returncode, 0, msg=p_wip_ok.stderr)
        self.assertEqual(json.loads(p_wip_ok.stdout)["wip_limits"], {"author": 4, "review": 3})


if __name__ == "__main__":
    unittest.main()
