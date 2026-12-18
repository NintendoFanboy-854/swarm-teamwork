"""Sanitized real-host transcript replay and harness regression suite."""

from __future__ import annotations

import json
import sys
import unittest

from tests.helpers import BaseV2TestCase


class TestHostReplayEval(BaseV2TestCase):
    def _read_schedule(self) -> dict:
        return json.loads(self.sched.read_text(encoding="utf-8"))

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

    def test_planned_milestone_tasks_are_not_ready_or_layered_until_activated(self) -> None:
        p_init = self.run_plan({
            "init": {"project": "rolling", "depth": 1, "vcs": "none"},
            "milestones": [
                {"id": "M1", "title": "Now", "active": True},
                {"id": "M2", "title": "Later"},
                {"id": "M3", "title": "Abandoned"},
            ],
            "requirements": [{"id": "REQ-1", "kind": "must", "title": "Core"}],
            "tasks": [
                {"id": "T1", "milestone": "M1", "title": "Current wave", "reqs": ["REQ-1"]},
                {"id": "T2", "milestone": "M2", "title": "Future A", "reqs": ["REQ-1"]},
                {"id": "T3", "milestone": "M2", "title": "Future B", "reqs": ["REQ-1"]},
                {"id": "T4", "milestone": "M3", "title": "Dropped work", "reqs": ["REQ-1"]},
            ],
        })
        self.assertEqual(p_init.returncode, 0, msg=p_init.stderr)
        self.assertNotIn("ready to swarm", p_init.stderr)

        v_open = json.loads(self.run_cli("view", "--active", "--json").stdout)
        self.assertEqual([m["id"] for m in v_open["milestones"]], ["M1", "M2", "M3"])
        self.assertEqual([r["id"] for r in v_open["ready_tasks"]], ["T1"])
        self.assertEqual(v_open["parallel_layers"], [{"layer": 0, "tasks": ["T1"]}])

        v_m2 = json.loads(self.run_cli("view", "--milestone", "M2", "--json").stdout)
        self.assertEqual(v_m2["ready_tasks"], [])
        self.assertEqual(v_m2["parallel_layers"], [])

        p_act = self.run_plan({"milestones": [
            {"id": "M2", "op": "activate", "reason": "M1 accepted"},
            {"id": "M3", "op": "drop", "reason": "out of scope"},
        ]})
        self.assertEqual(p_act.returncode, 0, msg=p_act.stderr)
        self.assertIn("ready to swarm in parallel now (T1, T2, T3)", p_act.stderr)
        v_act = json.loads(self.run_cli("view", "--active", "--json").stdout)
        self.assertEqual([r["id"] for r in v_act["ready_tasks"]], ["T1", "T2", "T3"])

        # Tasks of a dropped milestone cannot be assigned
        sp = self.run_cli("spawn", "--worker", "impl-4", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T4", "--bind-owner")
        self.assertEqual(sp.returncode, 1)
        self.assertIn("dropped milestone 'M3'", sp.stderr)

    def test_fs_parallel_sibling_scope_snapshot_preservation_and_patch_hunk_enforcement(self) -> None:
        src = self.repo / "src"
        src.mkdir(parents=True, exist_ok=True)
        for name, body in (
            ("a.py", "A = 1\n"),
            ("b.py", "B = 1\n"),
            ("c.py", "C = 1\n"),
            ("idle.py", "IDLE = 1\n"),
            ("frozen.txt", "locked=1\n"),
        ):
            (src / name).write_text(body, encoding="utf-8")

        self.assertEqual(
            self.run_plan({
                "init": {
                    "project": "fs-parallel",
                    "depth": 1,
                    "vcs": "fs",
                    "repo_dir": str(self.repo),
                    "code_roots": ["src"],
                    "frozen_paths": ["src/frozen.txt"],
                },
                "milestones": [{"id": "M5", "title": "Parallel FS", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Parallel leaves"}],
                "lock_request": {"goal": "Verify parallel fs file scope"},
                "tasks": [
                    {"id": "T-A", "milestone": "M5", "title": "Leaf A", "files": ["src/a.py"], "reqs": ["REQ-1"]},
                    {"id": "T-B", "milestone": "M5", "title": "Leaf B", "files": ["src/b.py"], "reqs": ["REQ-1"]},
                    {"id": "T-C", "milestone": "M5", "title": "Leaf C", "files": ["src/c.py"], "reqs": ["REQ-1"]},
                    {"id": "T-IDLE", "milestone": "M5", "title": "Idle leaf", "files": ["src/idle.py"], "reqs": ["REQ-1"]},
                ],
            }).returncode,
            0,
        )

        # spawn --bind-owner auto-transitions todo -> in_progress and captures pre-snapshots
        for tid, w in (("T-A", "impl-a"), ("T-B", "impl-b"), ("T-C", "impl-c")):
            p_sp = self.run_cli("spawn", "--worker", w, "--role", "implementer", "--model", "gemini-2.5-pro", "--task", tid, "--bind-owner")
            self.assertEqual(p_sp.returncode, 0, msg=p_sp.stderr)
        sched = self._read_schedule()
        for tid in ("T-A", "T-B", "T-C"):
            self.assertEqual(sched["tasks"][tid]["status"], "in_progress")
        self.assertEqual(sched["tasks"]["T-IDLE"]["status"], "todo")

        snap_a_path = self.art / "snapshots" / "T-A-pre.json"
        snap_a_initial = snap_a_path.read_text(encoding="utf-8")

        # Concurrent sibling edits across T-A, T-B, T-C must not fail T-A --check-files
        (src / "a.py").write_text("A = 2\n", encoding="utf-8")
        (src / "b.py").write_text("B = 2\n", encoding="utf-8")
        (src / "c.py").write_text("C = 2\n", encoding="utf-8")
        p_va = self.run_cli("verify", "--task", "T-A", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"', "--check-files")
        self.assertEqual(p_va.returncode, 0, msg=p_va.stderr)
        self.assertTrue(json.loads(p_va.stdout)["file_check_passed"])

        # Synthetic header-only patch file is rejected, and real disk edits in unstarted todo task still fail
        header_only = self.art / "patches" / "T-A.patch"
        header_only.parent.mkdir(parents=True, exist_ok=True)
        header_only.write_text("--- a/src/a.py\n+++ b/src/a.py\n", encoding="utf-8")
        p_synth = self.run_cli("verify", "--task", "T-A", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"', "--check-files", "--patch-file", str(header_only))
        self.assertEqual(p_synth.returncode, 1)

        (src / "idle.py").write_text("IDLE = 99\n", encoding="utf-8")
        real_patch = self.art / "patches" / "T-A-real.patch"
        real_patch.write_text("--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n-A = 1\n+A = 2\n", encoding="utf-8")
        p_idle_fail = self.run_cli("verify", "--task", "T-A", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"', "--check-files", "--patch-file", str(real_patch))
        self.assertEqual(p_idle_fail.returncode, 1)
        (src / "idle.py").write_text("IDLE = 1\n", encoding="utf-8")

        # Second --bind-owner on T-A preserves original pre-snapshot baseline
        self.assertEqual(self.run_cli("spawn", "--worker", "fix-a", "--role", "fixer", "--model", "claude-sonnet-4", "--task", "T-A", "--bind-owner").returncode, 0)
        self.assertEqual(snap_a_path.read_text(encoding="utf-8"), snap_a_initial)

        # Re-verify and complete T-A while T-B and T-C edits remain concurrently on disk
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-a", "--role", "verifier", "--model", "gpt-5", "--task", "T-A").returncode, 0)
        self.assertEqual(self.run_cli("verify", "--task", "T-A", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"', "--check-files").returncode, 0)
        p_ga = self.run_cli("gate", "--task", "T-A", "--reviewer", "ver-a", "--result", "pass", "--complete", "--kill-worker", "--seq", "1")
        self.assertEqual(p_ga.returncode, 0, msg=p_ga.stderr)
        # Prior replaced author impl-a was also retired cleanly on --complete --kill-worker
        sched_after = self._read_schedule()
        self.assertEqual(sched_after["workers"]["impl-a"]["status"], "killed")
        self.assertEqual(sched_after["workers"]["fix-a"]["status"], "killed")
        self.assertEqual(sched_after["workers"]["ver-a"]["status"], "killed")

    def test_multilens_round_counting_order_independence_continue_no_dummy_fixer_and_gate_flags(self) -> None:
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "doc.tex").write_text("v1\n", encoding="utf-8")
        (self.repo / "src" / "pkg.tex").write_text("p1\n", encoding="utf-8")

        self.assertEqual(
            self.run_plan({
                "init": {"project": "gate-lenses", "depth": 1, "vcs": "fs", "repo_dir": str(self.repo), "code_roots": ["src"]},
                "milestones": [{"id": "M5", "title": "Lenses", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Dual lens review"}],
                "lock_request": {"goal": "Validate round-aware multi-lens gate"},
                "tasks": [
                    {"id": "T-501C", "milestone": "M5", "title": "Section 4", "files": ["src/doc.tex"], "reqs": ["REQ-1"], "review_lenses": ["lens_2d", "lens_3d"]},
                    {"id": "T-502", "milestone": "M5", "title": "Package", "files": ["src/pkg.tex"], "reqs": ["REQ-1"], "review_lenses": ["cold", "pkg"]},
                ],
            }).returncode,
            0,
        )

        self.assertEqual(self.run_cli("spawn", "--worker", "impl-c", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T-501C", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-c-2d", "--role", "verifier", "--model", "claude-sonnet-4", "--task", "T-501C").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-c-3d", "--role", "verifier", "--model", "gpt-5", "--task", "T-501C").returncode, 0)
        self.assertEqual(self.run_cli("verify", "--task", "T-501C", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"').returncode, 0)

        # Complete-only flags must be rejected on non-complete gate
        p_bad_flag = self.run_cli("gate", "--task", "T-501C", "--reviewer", "ver-c-2d", "--lens", "lens_2d", "--result", "fail", "--check-files")
        self.assertEqual(p_bad_flag.returncode, 1)
        self.assertIn("only valid with --complete", p_bad_flag.stderr)

        # Round 1 parallel double-fail counts as 1 rejection round, NOT 2; honors --kill-worker and -o PROGRESS.md
        prog_path = self.art / "PROGRESS.md"
        p_f1a = self.run_cli("gate", "--task", "T-501C", "--reviewer", "ver-c-2d", "--lens", "lens_2d", "--result", "fail", "--kill-worker", "-o", str(prog_path))
        self.assertEqual(p_f1a.returncode, 0, msg=p_f1a.stderr)
        o_f1a = json.loads(p_f1a.stdout)
        self.assertEqual(o_f1a["round"], 1)
        self.assertEqual(o_f1a["consecutive_rejection_rounds"], 1)
        self.assertFalse(o_f1a["needs_arch_challenge"])
        self.assertEqual(o_f1a["killed_workers"], ["ver-c-2d"])
        self.assertTrue(prog_path.is_file())

        p_f1b = self.run_cli("gate", "--task", "T-501C", "--reviewer", "ver-c-3d", "--lens", "lens_3d", "--result", "fail")
        self.assertEqual(p_f1b.returncode, 0, msg=p_f1b.stderr)
        o_f1b = json.loads(p_f1b.stdout)
        self.assertEqual(o_f1b["round"], 1)
        self.assertEqual(o_f1b["consecutive_rejection_rounds"], 1)
        self.assertFalse(o_f1b["needs_arch_challenge"])
        self.assertEqual(self._read_schedule()["workers"]["impl-c"]["status"], "active")

        # Round 2 parallel fails reach 2 consecutive rejection rounds and log arch-challenge-triggered once
        self.assertEqual(self.run_cli("verify", "--task", "T-501C", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"').returncode, 0)
        self.assertEqual(self.run_cli("gate", "--task", "T-501C", "--reviewer", "ver-c-2d", "--lens", "lens_2d", "--result", "fail").returncode, 0)
        p_f2b = self.run_cli("gate", "--task", "T-501C", "--reviewer", "ver-c-3d", "--lens", "lens_3d", "--result", "fail")
        self.assertEqual(p_f2b.returncode, 0, msg=p_f2b.stderr)
        o_f2b = json.loads(p_f2b.stdout)
        self.assertEqual(o_f2b["round"], 2)
        self.assertEqual(o_f2b["consecutive_rejection_rounds"], 2)
        self.assertTrue(o_f2b["needs_arch_challenge"])
        trig_events = [e for e in self._read_schedule()["replan_log"] if e.get("action") == "arch-challenge-triggered"]
        self.assertEqual(len(trig_events), 1)

        # Challenger verdict 'continue' honors --kill-worker and -o PROGRESS.md and allows original owner impl-c to complete
        self.assertEqual(self.run_cli("spawn", "--worker", "chal-c", "--role", "challenger", "--model", "gpt-5", "--task", "T-501C").returncode, 0)
        p_ch = self.run_cli("gate", "--task", "T-501C", "--challenger", "chal-c", "--decision", "continue", "--reason", "Local wording defect already fixed", "--kill-worker", "-o", str(prog_path))
        self.assertEqual(p_ch.returncode, 0, msg=p_ch.stderr)
        o_ch = json.loads(p_ch.stdout)
        self.assertEqual(o_ch["killed_workers"], ["chal-c"])
        self.assertEqual(self._read_schedule()["workers"]["chal-c"]["status"], "killed")

        self.assertEqual(self.run_cli("verify", "--task", "T-501C", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"').returncode, 0)
        p_p3a = self.run_cli("gate", "--task", "T-501C", "--reviewer", "ver-c-2d", "--lens", "lens_2d", "--result", "pass")
        self.assertEqual(p_p3a.returncode, 0, msg=p_p3a.stderr)
        p_p3b = self.run_cli("gate", "--task", "T-501C", "--reviewer", "ver-c-3d", "--lens", "lens_3d", "--result", "pass", "--complete", "--kill-worker", "--seq", "2")
        self.assertEqual(p_p3b.returncode, 0, msg=p_p3b.stderr)
        self.assertEqual(self._read_schedule()["tasks"]["T-501C"]["owner_worker"], "impl-c")

        # T-502 order-independence: Round 1 fail then pass keeps rejection_rounds == 1 and status == in_progress
        self.assertEqual(self.run_cli("spawn", "--worker", "impl-502", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T-502", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-502-cold", "--role", "verifier", "--model", "claude-sonnet-4", "--task", "T-502").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "ver-502-pkg", "--role", "verifier", "--model", "gpt-5", "--task", "T-502").returncode, 0)
        self.assertEqual(self.run_cli("verify", "--task", "T-502", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"').returncode, 0)
        self.assertEqual(self.run_cli("gate", "--task", "T-502", "--reviewer", "ver-502-cold", "--lens", "cold", "--result", "fail").returncode, 0)
        p_502_pkg = self.run_cli("gate", "--task", "T-502", "--reviewer", "ver-502-pkg", "--lens", "pkg", "--result", "pass")
        self.assertEqual(p_502_pkg.returncode, 0, msg=p_502_pkg.stderr)
        o_502_pkg = json.loads(p_502_pkg.stdout)
        self.assertEqual(o_502_pkg["round"], 1)
        self.assertEqual(o_502_pkg["consecutive_rejection_rounds"], 1)
        self.assertEqual(o_502_pkg["status"], "in_progress")

    def test_plan_unknown_keys_comma_paths_pointer_prefix_task_diagnose_and_archive_dedup(self) -> None:
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "main.py").write_text("def run(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
        papers = self.root / "papers"
        papers.mkdir(parents=True, exist_ok=True)
        pdf1 = papers / "Energy-Stable, L2-Stable, and weakly H1-Stable scheme.pdf"
        pdf2 = papers / "Heterogeneous wettability, capillary pressure, and permeability.pdf"
        pdf1.write_bytes(b"%PDF-1.4\n1\n")
        pdf2.write_bytes(b"%PDF-1.4\n2\n")

        self.assertEqual(
            self.run_plan({
                "init": {"project": "edge-contracts", "depth": 1, "vcs": "fs", "repo_dir": str(self.repo), "code_roots": ["src"], "locale": "zh-CN"},
                "milestones": [{"id": "M1", "title": "Wave 1", "active": True}, {"id": "M2", "title": "Wave 2"}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Deliver PDF"}],
                "lock_request": {"goal": "Verify contract edge cases"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Manuscript", "files": ["src/main.py"], "reqs": ["REQ-1"], "require_cold_review": True}],
            }).returncode,
            0,
        )

        # Unknown top-level and task keys fail closed
        p_unk_top = self.run_plan({"update_tasks": [{"id": "T1", "status": "in_progress"}]})
        self.assertEqual(p_unk_top.returncode, 1)
        self.assertIn("Unknown top-level key", p_unk_top.stderr)
        p_unk_task = self.run_plan({"tasks": [{"id": "T1", "op": "update", "bogus_field": 1}]})
        self.assertEqual(p_unk_task.returncode, 1)
        self.assertIn("unknown key", p_unk_task.stderr)

        # Comma-containing PDF paths + multi-PDF warning + front-loaded untruncated board_pointer
        self.assertEqual(self.run_cli("spawn", "--worker", "impl-1", "--role", "implementer", "--model", "gemini-2.5-pro", "--task", "T1", "--bind-owner").returncode, 0)
        p_iso = self.run_cli(
            "spawn", "--worker", "iso-1", "--role", "isolated-reviewer", "--model", "claude-sonnet-4",
            "--task", "T1", "--sources", str(pdf1), "--extra-allow-read", str(pdf2),
        )
        self.assertEqual(p_iso.returncode, 0, msg=p_iso.stderr)
        iso_out = json.loads(p_iso.stdout)
        self.assertTrue(iso_out["board_pointer"].startswith("[ISOLATED REVIEW:"))
        self.assertIn("overrides workspace AGENTS.md", iso_out["board_pointer"])
        self.assertNotIn("...", iso_out["board_pointer"])
        self.assertTrue(any("PDF files" in w for w in iso_out["warnings"]))

        # Task-level verify --check-code --diagnose returns diagnose and repo_mass on both --cmd and --verify-log
        p_diag_cmd = self.run_cli("verify", "--task", "T1", "--cmd", f'"{sys.executable}" -B -c "print(\'1 passed\')"', "--check-code", "--diagnose")
        self.assertEqual(p_diag_cmd.returncode, 0, msg=p_diag_cmd.stderr)
        o_diag_cmd = json.loads(p_diag_cmd.stdout)
        self.assertIn("repo_mass", o_diag_cmd)
        self.assertIsInstance(o_diag_cmd.get("diagnose"), dict)

        vlog = self.art / "logs" / "manual.log"
        vlog.parent.mkdir(parents=True, exist_ok=True)
        vlog.write_text("1 passed\n", encoding="utf-8")
        p_diag_log = self.run_cli("verify", "--task", "T1", "--verify-log", str(vlog), "--check-code", "--diagnose")
        self.assertEqual(p_diag_log.returncode, 0, msg=p_diag_log.stderr)
        o_diag_log = json.loads(p_diag_log.stdout)
        self.assertIn("repo_mass", o_diag_log)
        self.assertIsInstance(o_diag_log.get("diagnose"), dict)

        # view --active --json exposes static quotas_checked_at after probe --check-quota
        models_json = self.root / "models.json"
        models_json.write_text(json.dumps({"models": [{"id": "gemini-2.5-pro", "vendor": "google", "remaining_pct": 80}]}), encoding="utf-8")
        p_pr = self.run_cli("probe", "--models-json", str(models_json), "--check-quota")
        self.assertEqual(p_pr.returncode, 0, msg=p_pr.stderr)
        v_out = json.loads(self.run_cli("view", "--active", "--json").stdout)
        self.assertIsNotNone(v_out.get("quotas_checked_at"))

        # close-wave coalesces contiguous M1 sections in DECISIONS.md into one unique title-preserving placeholder
        (self.art / "DECISIONS.md").write_text(
            "# Decisions\n\n"
            "## [M1] ADR-001: First choice\nBody 1.\n\n"
            "## [M1] ADR-002: Second choice\nBody 2.\n\n"
            "## [M2] ADR-003: Active choice\nBody 3.\n",
            encoding="utf-8",
        )
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m1", "--role", "monitor", "--model", "gemini-2.5-flash", "--milestone", "M1").returncode, 0)
        self.assertEqual(self.run_cli("gate", "--task", "T1", "--reviewer", "iso-1", "--result", "pass", "--complete", "--kill-worker", "--seq", "1").returncode, 0)
        self.assertEqual(self.run_cli("spawn", "--worker", "monitor-m1", "--kill").returncode, 0)
        p_cw = self.run_cli("close-wave", "--milestone", "M1", "--seq", "2")
        self.assertEqual(p_cw.returncode, 0, msg=p_cw.stderr)
        dec_after = (self.art / "DECISIONS.md").read_text(encoding="utf-8")
        archived_lines = [ln for ln in dec_after.splitlines() if ln.startswith("> Archived ")]
        self.assertEqual(len(archived_lines), 1)
        self.assertIn("ADR-001", archived_lines[0])
        self.assertIn("ADR-002", archived_lines[0])
        self.assertIn("## [M2] ADR-003: Active choice", dec_after)


if __name__ == "__main__":
    unittest.main()
