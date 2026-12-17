"""Unit tests for 'spawn': closed ROLE_SPECS, tier derivation, isolated staging, briefs, cooldowns, kill."""

from __future__ import annotations

import json
import unittest

from tests.helpers import BaseV2TestCase


class TestSpawnAndRoles(BaseV2TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(
            self.run_plan({
                "init": {"project": "spawn-test", "depth": 2, "vcs": "none", "locale": "zh-CN", "repo_dir": str(self.repo)},
                "milestones": [{"id": "M1", "title": "Wave 1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Build"}],
                "lock_request": {"goal": "Build"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Impl", "files": ["src/a.py"], "reqs": ["REQ-1"]}],
            }).returncode,
            0,
        )

    def test_spawn_derives_tier_enforces_closed_roles_and_injects_monitor_cooldowns(self) -> None:
        # Unknown role rejected
        bad_role = self.run_cli("spawn", "--worker", "w-bad", "--role", "wizard", "--model", "gemini-2.5-pro")
        self.assertEqual(bad_role.returncode, 1)

        # Set active vendor cooldown and spawn monitor + tier 1 lead + tier 2 implementer
        self.assertEqual(self.run_plan({"vendor_cooldowns": [{"vendor": "anthropic", "until": "2h", "reason": "429"}]}).returncode, 0)

        p_mon = self.run_cli("spawn", "--worker", "monitor-m1", "--role", "monitor", "--model", "gemini-2.5-flash", "--milestone", "M1")
        self.assertEqual(p_mon.returncode, 0, msg=p_mon.stderr)
        mon_out = json.loads(p_mon.stdout)
        self.assertEqual(mon_out["tier"], 1)
        self.assertIn("/locales/zh-CN/references/monitor-guide.md", mon_out["role_guide"])
        mon_brief = (self.art / "briefs" / "monitor-m1.md").read_text(encoding="utf-8")
        self.assertIn("anthropic", mon_brief)
        self.assertIn('swarm{action:"model"}', mon_brief)
        self.assertLess(len(mon_out["board_pointer"]), 500)
        self.assertNotIn("\n", mon_out["board_pointer"])

        # Tier 1 lead and Tier 2 implementer (tier automatically derived from parent)
        p_lead = self.run_cli("spawn", "--worker", "orch-m1", "--role", "lead", "--model", "gemini-2.5-pro", "--milestone", "M1")
        self.assertEqual(p_lead.returncode, 0, msg=p_lead.stderr)
        self.assertEqual(json.loads(p_lead.stdout)["tier"], 1)

        p_impl = self.run_cli("spawn", "--worker", "impl-1", "--role", "implementer", "--model", "gemini-2.5-pro", "--parent", "orch-m1", "--task", "T1", "--bind-owner")
        self.assertEqual(p_impl.returncode, 0, msg=p_impl.stderr)
        self.assertEqual(json.loads(p_impl.stdout)["tier"], 2)

        # Spawning with cooled vendor rejected without --force
        p_cd = self.run_cli("spawn", "--worker", "ver-1", "--role", "verifier", "--model", "claude-sonnet-4", "--task", "T1")
        self.assertEqual(p_cd.returncode, 1)
        self.assertIn("cooldown", p_cd.stderr.lower())

        # Switch model and bottom-up kill enforcement
        p_sw = self.run_cli("spawn", "--worker", "impl-1", "--switch-model", "gpt-5", "--reason", "route")
        self.assertEqual(p_sw.returncode, 0, msg=p_sw.stderr)
        p_bad_kill = self.run_cli("spawn", "--worker", "orch-m1", "--kill")
        self.assertEqual(p_bad_kill.returncode, 1)
        p_ok_kill = self.run_cli("spawn", "--worker", "impl-1,orch-m1,monitor-m1", "--kill")
        self.assertEqual(p_ok_kill.returncode, 0, msg=p_ok_kill.stderr)

    def test_spawn_isolated_reviewer_stages_anonymized_files_and_checks_mp4_vision(self) -> None:
        cat = self.guards_dir / "model-catalog.json"
        cat.write_text(json.dumps({"schema_version": 5, "models": {"text-only-m": {"vendor": "openai", "supports_vision": False}}}), encoding="utf-8")

        fig_mp4 = self.root / "flow.mp4"
        fig_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        bad_py = self.root / "leak.py"
        bad_py.write_text("print(1)\n", encoding="utf-8")

        # Rejects source code file
        p_src = self.run_cli("spawn", "--worker", "iso-bad", "--role", "isolated-reviewer", "--model", "gemini-2.5-pro", "--task", "T1", "--sources", str(bad_py))
        self.assertEqual(p_src.returncode, 1)

        # Rejects supports_vision=False on visual .mp4
        p_novis = self.run_cli("spawn", "--worker", "iso-novis", "--role", "isolated-reviewer", "--model", "text-only-m", "--task", "T1", "--sources", str(fig_mp4), "--catalog", str(cat))
        self.assertEqual(p_novis.returncode, 1)
        self.assertIn("supports_vision", p_novis.stderr)

        # Warns when .mp4 is staged without PNG keyframe contact sheet
        p_vid = self.run_cli("spawn", "--worker", "iso-vid", "--role", "isolated-reviewer", "--model", "gemini-2.5-pro", "--task", "T1", "--sources", str(fig_mp4))
        self.assertEqual(p_vid.returncode, 0, msg=p_vid.stderr)
        out = json.loads(p_vid.stdout)
        self.assertTrue(any("keyframe" in w.lower() for w in out["warnings"]))
        iso_dir = self.art / "isolated" / "T1"
        self.assertTrue((iso_dir / "item_01.mp4").is_file())
        self.assertTrue((iso_dir / "manifest.json").is_file())


if __name__ == "__main__":
    unittest.main()
