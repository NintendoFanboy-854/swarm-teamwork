"""Unit tests for probe command, minimal PreToolUse startup guard, hooks.json, and launchers."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

from tests.helpers import BaseV2TestCase, REPO_ROOT, SCRIPTS_DIR, SWARM_GUARD


class TestProbeAndGuard(BaseV2TestCase):
    def test_probe_defaults_never_call_git_and_emit_localized_guides(self) -> None:
        proc = self.run_cli("probe", "--locale", "zh-CN", "--repo-dir", str(self.repo), use_sched=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["schema_version"], 5)
        self.assertEqual(out["locale"], "zh-CN")
        self.assertEqual(out["vcs_mode"], "none")
        self.assertIsNone(out["git_head"])
        self.assertIn("monitor-guide.md", out["guides"])
        self.assertIn("/locales/zh-CN/references/monitor-guide.md", out["guides"]["monitor-guide.md"])
        self.assertIn("PreToolUse", out["security_boundary"])
        self.assertIn("transcript", out["security_boundary"])

    def test_probe_explicit_vcs_git_and_write_python_path(self) -> None:
        sha = self.init_git_repo()
        proc = self.run_cli("probe", "--vcs", "git", "--repo-dir", str(self.repo), "--write-python-path", "--locale", "en", use_sched=False)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["git_head"], sha)
        py_file = self.guards_dir / "python-path.txt"
        self.assertTrue(py_file.is_file())
        self.assertEqual(py_file.read_text(encoding="utf-8").strip(), sys.executable)
        self.assertIn("/references/monitor-guide.md", out["guides"]["monitor-guide.md"])
        self.assertNotIn("/locales/", out["guides"]["monitor-guide.md"])

    def test_probe_verify_hooks_and_cache(self) -> None:
        p1 = self.run_cli("probe", "--verify-hooks", "--use-cache", "--plugin-dir", str(REPO_ROOT), use_sched=False)
        self.assertEqual(p1.returncode, 0, msg=p1.stderr)
        d1 = json.loads(p1.stdout)
        self.assertTrue(d1["hooks_check"]["passed"])
        self.assertFalse(d1["hooks_check"]["cached"])
        p2 = self.run_cli("probe", "--verify-hooks", "--use-cache", "--plugin-dir", str(REPO_ROOT), use_sched=False)
        self.assertEqual(p2.returncode, 0, msg=p2.stderr)
        d2 = json.loads(p2.stdout)
        self.assertTrue(d2["hooks_check"]["cached"])

    def test_probe_check_schema_rejects_v4_schedule(self) -> None:
        self.sched.write_text(json.dumps({"schema_version": 4, "project": "old"}), encoding="utf-8")
        proc = self.run_cli("probe", "--check-schema")
        self.assertEqual(proc.returncode, 1)
        out = json.loads(proc.stdout)
        self.assertFalse(out["schema_check"]["passed"])
        self.assertTrue(any("expected 5" in msg for msg in out["schema_check"]["issues"]))

    def test_probe_sync_models_and_check_quota(self) -> None:
        p = self.run_plan({"init": {"project": "demo", "depth": 1, "vcs": "none"}})
        self.assertEqual(p.returncode, 0, msg=p.stderr)
        models_payload = {
            "models": [
                {"id": "claude-sonnet-4", "supports_vision": True, "quota_remaining_pct": 2, "resets": "2h"},
                {"id": "gemini-2.5-pro", "supports_vision": True, "quota_remaining_pct": 85},
            ]
        }
        cat = self.guards_dir / "model-catalog.json"
        proc = self.run_cli(
            "probe", "--models-json", json.dumps(models_payload),
            "--catalog", str(cat), "--sync-models", "--check-quota", "--min-pct", "5",
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["model_sync"]["synced_count"], 2)
        self.assertEqual(out["quota_check"]["exhausted_vendors"], ["anthropic"])
        self.assertFalse(out["quota_check"]["all_vendors_exhausted"])
        self.assertIn("anthropic", out["quota_check"]["active_cooldowns"])

    def test_hooks_json_matcher_excludes_read_and_shell_tools(self) -> None:
        hdata = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
        matcher = hdata["swarm-teamwork-guard"]["PreToolUse"][0]["matcher"]
        tools = set(matcher.split("|"))
        for present in ("swarm", "invoke_subagent", "write_file", "edit_file"):
            self.assertIn(present, tools)
        for absent in ("read_file", "view_file", "grep_search", "find_by_name", "run_command", "read_board", "post_message", "search_web"):
            self.assertNotIn(absent, tools)
        total_lines = len((REPO_ROOT / "hooks.json").read_text(encoding="utf-8").splitlines()) + len(SWARM_GUARD.read_text(encoding="utf-8").splitlines())
        self.assertLessEqual(total_lines, 300)

    def test_launcher_line_endings_and_guard_fail_closed_rules(self) -> None:
        sh_bytes = (SCRIPTS_DIR / "run_guard.sh").read_bytes()
        cmd_bytes = (SCRIPTS_DIR / "run_guard.cmd").read_bytes()
        self.assertEqual(sh_bytes.count(b"\r"), 0)
        self.assertEqual(cmd_bytes.replace(b"\r\n", b"").count(b"\n"), 0)

        self.assertEqual(self.run_guard("{bad json")["decision"], "deny")
        self.assertEqual(self.run_guard({"tool_name": "read_file", "tool_input": {"Path": str(self.repo / "a.py")}})["decision"], "allow")

        # Turn-0 pre-init activation blocks swarm add and repo write
        res_add = self.run_guard({
            "tool_name": "swarm", "tool_input": {"action": "add", "name": "impl-1", "brief": "hi"},
            "cwd": str(self.repo), "artifactDirectoryPath": str(self.art), "lastUserInput": "/swarm-teamwork build",
        })
        self.assertEqual(res_add["decision"], "deny")

        # After init but before Checkpoint 1 lock: repo write blocked, protected file edit blocked
        self.assertEqual(self.run_plan({"init": {"project": "g", "depth": 1, "vcs": "none", "repo_dir": str(self.repo)}}).returncode, 0)
        res_write = self.run_guard({
            "tool_name": "write_file", "tool_input": {"Path": str(self.repo / "app.py")},
            "cwd": str(self.repo), "artifactDirectoryPath": str(self.art),
        })
        self.assertEqual(res_write["decision"], "deny")
        self.assertIn("Checkpoint 1", res_write["reason"])

        res_sched = self.run_guard({
            "tool_name": "edit_file", "tool_input": {"Path": str(self.sched)},
            "cwd": str(self.repo), "artifactDirectoryPath": str(self.art),
        })
        self.assertEqual(res_sched["decision"], "deny")

        # Fork, unregistered worker, bloated brief, cooldown, and quota-kill protections
        self.assertEqual(
            self.run_plan({
                "milestones": [{"id": "M1", "title": "Wave 1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Core feature"}],
                "lock_request": {"goal": "Build core feature"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Core", "files": ["src/app.py"], "reqs": ["REQ-1"]}],
            }).returncode,
            0,
        )
        self.assertEqual(self.run_cli("spawn", "--worker", "impl-1", "--role", "implementer", "--model", "claude-sonnet-4", "--task", "T1", "--bind-owner").returncode, 0)
        self.assertEqual(self.run_plan({"tasks": [{"id": "T1", "op": "status", "status": "in_progress"}]}).returncode, 0)

        self.assertEqual(self.run_guard({"tool_name": "swarm", "tool_input": {"action": "add", "name": "impl-1", "fork": "coordinator", "brief": "x"}, "cwd": str(self.repo), "artifactDirectoryPath": str(self.art)})["decision"], "deny")
        self.assertEqual(self.run_guard({"tool_name": "swarm", "tool_input": {"action": "add", "name": "ghost-1", "brief": "x"}, "cwd": str(self.repo), "artifactDirectoryPath": str(self.art)})["decision"], "deny")
        self.assertEqual(self.run_guard({"tool_name": "swarm", "tool_input": {"action": "add", "name": "impl-1", "brief": "```py\ncode\n```"}, "cwd": str(self.repo), "artifactDirectoryPath": str(self.art)})["decision"], "deny")
        self.assertEqual(self.run_guard({"tool_name": "swarm", "tool_input": {"action": "add", "name": "impl-1", "brief": "Read brief.md."}, "cwd": str(self.repo), "artifactDirectoryPath": str(self.art)})["decision"], "allow")

        # Cooldown blocks swarm model/add and protects in_progress worker from swarm kill
        self.assertEqual(self.run_plan({"vendor_cooldowns": [{"vendor": "anthropic", "until": "2h", "reason": "429"}]}).returncode, 0)
        self.assertEqual(self.run_guard({"tool_name": "swarm", "tool_input": {"action": "model", "name": "impl-1", "model": "claude-opus-4"}, "cwd": str(self.repo), "artifactDirectoryPath": str(self.art)})["decision"], "deny")
        self.assertEqual(self.run_guard({"tool_name": "swarm", "tool_input": {"action": "kill", "name": "impl-1"}, "cwd": str(self.repo), "artifactDirectoryPath": str(self.art)})["decision"], "deny")


if __name__ == "__main__":
    unittest.main()
