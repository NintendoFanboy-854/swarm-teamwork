#!/usr/bin/env python3
"""Unit tests for PreToolUse guard hook enforcement, isolated review, and i18n routing."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import pm_track  # noqa: E402
from tests.helpers import PMTrackTestBase, SCRIPT_DIR, v3_catalog_entry  # noqa: E402


class TestSwarmGuardAndI18n(PMTrackTestBase):
    """Tests for swarm_guard.py, hooks.json, isolated reviews, leaf guards, and i18n overwrite."""

    def _verifier_guide_context(self) -> tuple[Path, contextlib.AbstractContextManager]:
        real_guide = (SCRIPT_DIR.parent / "references" / "verifier-guide.md").resolve()
        if real_guide.exists() and real_guide.is_file():
            return real_guide, contextlib.nullcontext()
        temp_guide = self.root / "verifier-guide.md"
        temp_guide.write_text("# Verifier Guide\n", encoding="utf-8")
        return (
            temp_guide.resolve(),
            mock.patch(
                "pm_track_lib.worker_commands._bundled_verifier_guide_path",
                return_value=temp_guide.resolve().as_posix(),
            ),
        )

    def _run_guard_subproc(
        self, event: dict | str, env_overrides: dict[str, str | None] | None = None
    ) -> dict:
        raw_in = event if isinstance(event, str) else json.dumps(event)
        env = dict(os.environ)
        if env_overrides:
            for k, v in env_overrides.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "swarm_guard.py")],
            input=raw_in,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        if "reason" in parsed:
            self.assertNotIn("\x21", parsed["reason"])
            self.assertNotIn("\u2014", parsed["reason"])
        return parsed

    def _run_hooks_json_subproc(
        self, event: dict, env_overrides: dict[str, str | None] | None = None
    ) -> dict:
        plugin_root = SCRIPT_DIR.parent.parent.parent
        hooks_data = json.loads((plugin_root / "hooks.json").read_text(encoding="utf-8"))
        hook_command = hooks_data["swarm-teamwork-guard"]["PreToolUse"][0]["hooks"][0]["command"]
        shell_cmd = (
            ["cmd", "/c", hook_command]
            if sys.platform == "win32"
            else ["sh", "-c", hook_command]
        )
        env = dict(os.environ)
        if env_overrides:
            for k, v in env_overrides.items():
                if v is None:
                    env.pop(k, None)
                else:
                    env[k] = v
        proc = subprocess.run(
            shell_cmd,
            cwd=str(plugin_root),
            input=json.dumps(event),
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        if "reason" in parsed:
            self.assertNotIn("\x21", parsed["reason"])
            self.assertNotIn("\u2014", parsed["reason"])
        return parsed

    def test_prepare_isolated_review_and_swarm_guard_hook(self) -> None:
        # Validate hooks.json exists, parses cleanly, and matches IDE write tools and run_workflow
        plugin_root = SCRIPT_DIR.parent.parent.parent
        hooks_path = plugin_root / "hooks.json"
        self.assertTrue(hooks_path.exists())
        hooks_data = json.loads(hooks_path.read_text(encoding="utf-8"))
        self.assertIn("swarm-teamwork-guard", hooks_data)
        hook_entries = hooks_data["swarm-teamwork-guard"]["PreToolUse"]
        matcher = hook_entries[0]["matcher"]
        for expected_tool in (
            "write_to_file",
            "replace_file_content",
            "multi_replace_file_content",
            "run_workflow",
        ):
            self.assertIn(expected_tool, matcher.split("|"))
        hook_command = hook_entries[0]["hooks"][0]["command"]

        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Review", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1",
            "--title", "Visual render", "--owner-worker", "impl-1", "--files", "src/render.py",
        )
        art = self.root / "artifacts"
        (art / "briefs").mkdir(parents=True, exist_ok=True)
        (art / "reviews").mkdir(parents=True, exist_ok=True)
        (art / "briefs" / "T-01.md").write_text("Review rubric", encoding="utf-8")
        (art / "briefs" / "crit-blind.md").write_text("Isolated reviewer rubric", encoding="utf-8")
        (art / "briefs" / "other-worker.md").write_text("Other brief", encoding="utf-8")

        deliverables = self.root / "deliverables"
        deliverables.mkdir()
        img_file = deliverables / "secret_project_render_v2.png"
        csv_file = deliverables / "secret_metrics.csv"
        py_file = deliverables / "engine.py"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nFAKEIMG")
        csv_file.write_text("fps,ms\n60,16.6\n", encoding="utf-8")
        py_file.write_text("print('code')\n", encoding="utf-8")

        # Disallowed source/control files rejected
        c_dis, _, e_dis = self.run_cli(
            "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art),
            "--sources", str(py_file),
        )
        self.assertNotEqual(c_dis, 0)
        self.assertIn("Disallowed", e_dis)

        # Valid prepare-isolated-review anonymizes files, includes verifier-guide.md, and registers session
        verifier_guide, guide_ctx = self._verifier_guide_context()
        with guide_ctx:
            c_iso, out_iso, e_iso = self.run_cli(
                "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art),
                "--sources", f"{img_file},{csv_file}", "--worker", "crit-blind",
                "--conversation-id", "conv-blind-1",
            )
        self.assertEqual(c_iso, 0, e_iso)
        iso_res = json.loads(out_iso)
        self.assertEqual(iso_res["item_count"], 2)
        self.assertTrue(iso_res["registered_session"])
        manifest_text = Path(iso_res["manifest_path"]).read_text(encoding="utf-8")
        self.assertNotIn("secret_project_render_v2", manifest_text)
        self.assertNotIn("secret_metrics", manifest_text)
        self.assertIn("item_01.png", manifest_text)
        self.assertIn("item_02.csv", manifest_text)

        tech_writing_guide = (SCRIPT_DIR.parent / "references" / "technical-writing-guide.md").resolve()
        self.assertTrue(verifier_guide.exists())
        self.assertTrue(tech_writing_guide.exists())
        state_after_iso = self.load_state()
        self.assertIn("T-01", state_after_iso.get("isolated_reviews", {}))
        self.assertIn(
            verifier_guide.as_posix(),
            state_after_iso["isolated_sessions"]["conv-blind-1"]["allowed_read_paths"],
        )
        self.assertIn(
            tech_writing_guide.as_posix(),
            state_after_iso["isolated_sessions"]["conv-blind-1"]["allowed_read_paths"],
        )
        self.assertIn(
            (art / "briefs" / "crit-blind.md").resolve().as_posix(),
            state_after_iso["isolated_sessions"]["conv-blind-1"]["allowed_read_paths"],
        )

        # Also add vendor cooldown + paused_until for hook Rule 2 and Rule 3 tests
        self.assertEqual(
            self.run_cli("vendor-cooldown", "--vendor", "anthropic", "--until", "2099-01-01T00:00:00Z")[0],
            0,
        )
        state = self.load_state()
        state["paused_until"] = "2099-01-01T00:00:00Z"
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        pm_track.sync_runtime_guards(self.state_file, state)

        def make_pre_tool_event(
            tool_name: str,
            tool_args: dict,
            conversation_id: str,
            step_idx: int = 5,
        ) -> dict:
            return {
                "toolCall": {
                    "id": f"toolu_{step_idx:02d}",
                    "name": tool_name,
                    "args": tool_args,
                },
                "stepIdx": step_idx,
                "conversationId": conversation_id,
                "hookEventName": "PreToolUse",
                "cwd": str(self.root),
                "artifactDirectoryPath": str(art),
                "modelName": "gemini-3.1-pro-high",
            }

        def run_guard(event: dict | str) -> dict:
            return self._run_guard_subproc(event)

        # End-to-end subprocess test running exact hooks.json command from plugin root
        shell_cmd = (
            ["cmd", "/c", hook_command]
            if sys.platform == "win32"
            else ["sh", "-c", hook_command]
        )
        hook_proc = subprocess.run(
            shell_cmd,
            cwd=str(plugin_root),
            input=json.dumps(
                make_pre_tool_event(
                    "swarm",
                    {"action": "add", "name": "w1", "model": "claude-sonnet-4-6"},
                    "conv-coord",
                )
            ),
            capture_output=True,
            text=True,
            env=dict(os.environ),
            check=False,
        )
        self.assertEqual(hook_proc.returncode, 0, hook_proc.stderr)
        self.assertEqual(json.loads(hook_proc.stdout)["decision"], "deny")

        # Fail open on malformed input
        self.assertEqual(run_guard("not-json")["decision"], "allow")
        self.assertEqual(run_guard("")["decision"], "allow")

        # Non-isolated conversation fast-path allows run_command, run_workflow, and IDE write tools
        self.assertEqual(
            run_guard(make_pre_tool_event("run_command", {"CommandLine": "echo hi"}, "conv-normal"))["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(make_pre_tool_event("run_workflow", {"Script": "print(1)"}, "conv-normal"))["decision"],
            "allow",
        )
        for ide_write_tool in ("write_to_file", "replace_file_content", "multi_replace_file_content"):
            self.assertEqual(
                run_guard(make_pre_tool_event(ide_write_tool, {"TargetFile": str(py_file)}, "conv-normal"))[
                    "decision"
                ],
                "allow",
            )

        # Rule 1: Isolated review session enforcement
        for denied_tool in (
            "read_board",
            "run_command",
            "run_workflow",
            "grep_search",
            "find_by_name",
            "search_web",
            "view_code_item",
            "view_file_outline",
        ):
            res = run_guard(make_pre_tool_event(denied_tool, {}, "conv-blind-1"))
            self.assertEqual(res["decision"], "deny", f"Expected deny for {denied_tool}")

        self.assertEqual(
            run_guard(
                make_pre_tool_event(
                    "swarm",
                    {"action": "add", "name": "helper", "model": "gemini-3.1-pro-high"},
                    "conv-blind-1",
                )
            )["decision"],
            "deny",
        )
        # Allowed read inside isolated dir, task brief, and verifier-guide.md; denied outside
        self.assertEqual(
            run_guard(
                make_pre_tool_event("read_file", {"Path": str(art / "isolated" / "T-01" / "item_01.png")}, "conv-blind-1")
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event("view_file", {"AbsolutePath": str(art / "briefs" / "T-01.md")}, "conv-blind-1")
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event("read_file", {"Path": str(art / "briefs" / "crit-blind.md")}, "conv-blind-1")
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event("read_file", {"Path": str(art / "briefs" / "other-worker.md")}, "conv-blind-1")
            )["decision"],
            "deny",
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event("list_dir", {"DirectoryPath": str(art / "isolated" / "T-01")}, "conv-blind-1")
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(make_pre_tool_event("read_file", {"Path": str(verifier_guide)}, "conv-blind-1"))["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(make_pre_tool_event("read_file", {"Path": str(tech_writing_guide)}, "conv-blind-1"))["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(make_pre_tool_event("read_file", {"Path": str(self.state_file)}, "conv-blind-1"))["decision"],
            "deny",
        )
        # Allowed write inside reviews/; denied outside (including IDE write tools via TargetFile)
        self.assertEqual(
            run_guard(
                make_pre_tool_event("write_file", {"Path": str(art / "reviews" / "T-01-r1.md")}, "conv-blind-1")
            )["decision"],
            "allow",
        )
        self.assertEqual(
            run_guard(make_pre_tool_event("write_file", {"Path": str(py_file)}, "conv-blind-1"))["decision"],
            "deny",
        )
        for ide_write_tool in ("write_to_file", "replace_file_content", "multi_replace_file_content"):
            self.assertEqual(
                run_guard(
                    make_pre_tool_event(ide_write_tool, {"TargetFile": str(art / "reviews" / "T-01-r1.md")}, "conv-blind-1")
                )["decision"],
                "allow",
            )
            self.assertEqual(
                run_guard(make_pre_tool_event(ide_write_tool, {"TargetFile": str(py_file)}, "conv-blind-1"))[
                    "decision"
                ],
                "deny",
            )

        # Rule 2: Vendor cooldown deny on swarm add / model; allow pre-registered worker on other vendor
        res_cd_add = run_guard(
            make_pre_tool_event("swarm", {"action": "add", "name": "w1", "model": "claude-sonnet-4-6"}, "conv-coord")
        )
        self.assertEqual(res_cd_add["decision"], "deny")
        self.assertIn("cooldown", res_cd_add["reason"])
        self.assertEqual(
            run_guard(
                make_pre_tool_event("swarm", {"action": "model", "name": "w1", "model": "claude-opus-4-6"}, "conv-coord")
            )["decision"],
            "deny",
        )
        # Unregistered w2 is denied until pre-registered via add-worker
        res_unreg_w2 = run_guard(
            make_pre_tool_event("swarm", {"action": "add", "name": "w2", "model": "gemini-3.1-pro-high"}, "conv-coord")
        )
        self.assertEqual(res_unreg_w2["decision"], "deny")
        self.assertIn("add-worker", res_unreg_w2["reason"])
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "w2", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "gemini-3.1-pro-high", "--workspace", "share",
            )[0],
            0,
        )
        self.assertEqual(
            run_guard(
                make_pre_tool_event("swarm", {"action": "add", "name": "w2", "model": "gemini-3.1-pro-high"}, "conv-coord")
            )["decision"],
            "allow",
        )

        # Rule 3: [stall] post denied while paused_until > utc_now(); non-stall allowed
        self.assertEqual(
            run_guard(make_pre_tool_event("post_message", {"text": "@coordinator [stall] no posts for 20m"}, "conv-mon"))[
                "decision"
            ],
            "deny",
        )
        self.assertEqual(
            run_guard(make_pre_tool_event("post_message", {"text": "@coordinator [done] task finished"}, "conv-mon"))[
                "decision"
            ],
            "allow",
        )

        # add-worker --isolated-review without staging or --allow-read fails; with paths registers session and kill-worker cleans it
        c_no_allow, _, _ = self.run_cli(
            "add-worker", "--name", "crit-iso2", "--parent", "coordinator", "--tier", "1",
            "--role", "critic", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
            "--isolated-review",
        )
        self.assertNotEqual(c_no_allow, 0)
        with guide_ctx:
            self.assertEqual(
                self.run_cli(
                    "add-worker", "--name", "crit-iso2", "--parent", "coordinator", "--tier", "1",
                    "--role", "critic", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                    "--isolated-review", "--conversation-id", "conv-iso2",
                    "--allow-read", str(art / "isolated" / "T-01"),
                    "--allow-write", str(art / "reviews"),
                )[0],
                0,
            )
        self.assertIn("conv-iso2", self.load_state()["isolated_sessions"])
        self.assertIn(
            verifier_guide.as_posix(),
            self.load_state()["isolated_sessions"]["conv-iso2"]["allowed_read_paths"],
        )
        self.assertIn(
            tech_writing_guide.as_posix(),
            self.load_state()["isolated_sessions"]["conv-iso2"]["allowed_read_paths"],
        )
        self.assertEqual(self.run_cli("kill-worker", "--name", "crit-iso2")[0], 0)
        self.assertNotIn("conv-iso2", self.load_state().get("isolated_sessions", {}))

    def test_isolated_review_staging_merge_and_empty_allowlist_rejection(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Review", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Output check",
            "--owner-worker", "impl-1", "--files", "src/out.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Owned review task",
            "--owner-worker", "crit-owned", "--files", "docs/review.md",
        )

        # 1. Bare add-worker --isolated-review without staging or --allow-read must fail
        c_empty, _, e_empty = self.run_cli(
            "add-worker", "--name", "crit-empty", "--parent", "coordinator", "--tier", "1",
            "--role", "isolated-reviewer", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
            "--isolated-review",
            "--conversation-id", "conv-empty",
        )
        self.assertNotEqual(c_empty, 0)
        self.assertIn("prepare-isolated-review", e_empty)
        self.assertNotIn("conv-empty", self.load_state().get("isolated_sessions", {}))

        art = self.root / "artifacts"
        (art / "briefs").mkdir(parents=True, exist_ok=True)
        (art / "reviews").mkdir(parents=True, exist_ok=True)
        (art / "briefs" / "T-01.md").write_text("Rubric 1", encoding="utf-8")
        (art / "briefs" / "T-02.md").write_text("Rubric 2", encoding="utf-8")
        extra_rubric = art / "rubric_extra.md"
        extra_rubric.write_text("Extra criteria", encoding="utf-8")
        img_file = self.root / "render.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nDATA")
        verifier_guide, guide_ctx = self._verifier_guide_context()

        with guide_ctx:
            # 2. prepare-isolated-review WITHOUT --conversation-id persists isolated_reviews[T-01]
            c_stage1, out_stage1, e_stage1 = self.run_cli(
                "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art), "--sources", str(img_file),
                "--worker", "crit-staged",
            )
            self.assertEqual(c_stage1, 0, e_stage1)
            self.assertFalse(json.loads(out_stage1)["registered_session"])
            staged_map = self.load_state().get("isolated_reviews", {})
            tech_writing_guide = (SCRIPT_DIR.parent / "references" / "technical-writing-guide.md").resolve()
            self.assertIn("T-01", staged_map)
            self.assertIn(verifier_guide.as_posix(), staged_map["T-01"]["allowed_read_paths"])
            self.assertIn(tech_writing_guide.as_posix(), staged_map["T-01"]["allowed_read_paths"])
            self.assertIn(
                (art / "briefs" / "crit-staged.md").resolve().as_posix(),
                staged_map["T-01"]["allowed_read_paths"],
            )

            # Documented sequence: add-worker --isolated-review binds staged T-01 automatically
            c_add1, _, e_add1 = self.run_cli(
                "add-worker", "--name", "crit-staged", "--parent", "coordinator", "--tier", "1",
                "--role", "isolated-reviewer", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--isolated-review",
                "--conversation-id", "conv-staged-1",
            )
            self.assertEqual(c_add1, 0, e_add1)
            sess1 = self.load_state()["isolated_sessions"]["conv-staged-1"]
            self.assertIn((art / "isolated" / "T-01").resolve().as_posix(), sess1["allowed_read_paths"])
            self.assertIn(verifier_guide.as_posix(), sess1["allowed_read_paths"])
            self.assertIn(tech_writing_guide.as_posix(), sess1["allowed_read_paths"])
            self.assertIn(
                (art / "briefs" / "crit-staged.md").resolve().as_posix(),
                sess1["allowed_read_paths"],
            )
            self.assertIn((art / "reviews").resolve().as_posix(), sess1["allowed_write_paths"])
            self.assertIn((art / "tmp" / "crit-staged").resolve().as_posix(), sess1["allowed_write_paths"])

            # 3. Staged review without --worker binds to task owner_worker (T-02 -> crit-owned)
            c_stage2, _, e_stage2 = self.run_cli(
                "prepare-isolated-review", "--task", "T-02", "--artifact-dir", str(art), "--sources", str(img_file),
            )
            self.assertEqual(c_stage2, 0, e_stage2)
            c_add2, _, e_add2 = self.run_cli(
                "add-worker", "--name", "crit-owned", "--parent", "coordinator", "--tier", "1",
                "--role", "isolated-reviewer", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--isolated-review",
                "--conversation-id", "conv-owned-2",
            )
            self.assertEqual(c_add2, 0, e_add2)
            sess2 = self.load_state()["isolated_sessions"]["conv-owned-2"]
            self.assertIn((art / "isolated" / "T-02").resolve().as_posix(), sess2["allowed_read_paths"])
            self.assertIn(verifier_guide.as_posix(), sess2["allowed_read_paths"])
            self.assertIn(
                (art / "briefs" / "crit-owned.md").resolve().as_posix(),
                sess2["allowed_read_paths"],
            )

            # 4. Existing isolated_sessions[conv_id] preserved and merged instead of overwritten with []
            c_pre, _, e_pre = self.run_cli(
                "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art), "--sources", str(img_file),
                "--worker", "crit-merge", "--conversation-id", "conv-merge-3",
            )
            self.assertEqual(c_pre, 0, e_pre)
            c_add3, _, e_add3 = self.run_cli(
                "add-worker", "--name", "crit-merge", "--parent", "coordinator", "--tier", "1",
                "--role", "isolated-reviewer", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--isolated-review",
                "--conversation-id", "conv-merge-3", "--allow-read", str(extra_rubric),
            )
            self.assertEqual(c_add3, 0, e_add3)
            sess3 = self.load_state()["isolated_sessions"]["conv-merge-3"]
            self.assertIn((art / "isolated" / "T-01").resolve().as_posix(), sess3["allowed_read_paths"])
            self.assertIn(extra_rubric.resolve().as_posix(), sess3["allowed_read_paths"])
            self.assertIn(verifier_guide.as_posix(), sess3["allowed_read_paths"])
            self.assertIn((art / "reviews").resolve().as_posix(), sess3["allowed_write_paths"])

    def test_fast_idle_allow_skips_pm_track_lib_import(self) -> None:
        idle_dir = self.root / "idle_workspace"
        idle_dir.mkdir()
        event = {
            "toolCall": {"name": "run_command", "args": {"CommandLine": "echo hello"}},
            "conversationId": "conv-idle",
            "cwd": str(idle_dir),
            "artifactDirectoryPath": str(idle_dir),
        }

        probe_code = (
            "import io, json, sys\n"
            f"sys.path.insert(0, {str(SCRIPT_DIR)!r})\n"
            "import swarm_guard\n"
            f"sys.stdin = io.StringIO({json.dumps(json.dumps(event))})\n"
            "buf = io.StringIO()\n"
            "orig_out = sys.stdout\n"
            "sys.stdout = buf\n"
            "rc = swarm_guard.main()\n"
            "sys.stdout = orig_out\n"
            "loaded = any(m == 'pm_track_lib' or m.startswith('pm_track_lib.') for m in sys.modules)\n"
            "print(json.dumps({'rc': rc, 'out': json.loads(buf.getvalue()), 'loaded': loaded}))\n"
        )

        # Case 1: missing guards file (via SWARM_TEAMWORK_GUARDS_FILE)
        missing_guards = idle_dir / "missing-guards.json"
        env_missing = dict(os.environ)
        env_missing.pop("SWARM_TEAMWORK_GUARDS_PATH", None)
        env_missing["SWARM_TEAMWORK_GUARDS_FILE"] = str(missing_guards)
        p1 = subprocess.run(
            [sys.executable, "-B", "-c", probe_code],
            capture_output=True, text=True, env=env_missing, check=False,
        )
        self.assertEqual(p1.returncode, 0, p1.stderr)
        res1 = json.loads(p1.stdout)
        self.assertEqual(res1["rc"], 0)
        self.assertEqual(res1["out"]["decision"], "allow")
        self.assertFalse(res1["loaded"])

        # Case 2: 2-byte empty JSON object guards file
        tiny_guards = idle_dir / "tiny-guards.json"
        tiny_guards.write_text("{}", encoding="utf-8")
        env_tiny = dict(env_missing, SWARM_TEAMWORK_GUARDS_FILE=str(tiny_guards))
        p2 = subprocess.run(
            [sys.executable, "-B", "-c", probe_code],
            capture_output=True, text=True, env=env_tiny, check=False,
        )
        self.assertEqual(p2.returncode, 0, p2.stderr)
        res2 = json.loads(p2.stdout)
        self.assertEqual(res2["out"]["decision"], "allow")
        self.assertFalse(res2["loaded"])

        # Case 3: empty schedules object in guards file
        empty_sched_guards = idle_dir / "empty-sched-guards.json"
        empty_sched_guards.write_text(
            json.dumps({"schema_version": 3, "schedules": {}}), encoding="utf-8"
        )
        env_empty = dict(env_missing, SWARM_TEAMWORK_GUARDS_FILE=str(empty_sched_guards))
        p3 = subprocess.run(
            [sys.executable, "-B", "-c", probe_code],
            capture_output=True, text=True, env=env_empty, check=False,
        )
        self.assertEqual(p3.returncode, 0, p3.stderr)
        res3 = json.loads(p3.stdout)
        self.assertEqual(res3["out"]["decision"], "allow")
        self.assertFalse(res3["loaded"])

        # Real hooks.json subprocess idle check
        hook_idle = self._run_hooks_json_subproc(
            event,
            env_overrides={
                "SWARM_TEAMWORK_GUARDS_PATH": None,
                "SWARM_TEAMWORK_GUARDS_FILE": str(missing_guards),
            },
        )
        self.assertEqual(hook_idle["decision"], "allow")

    def test_transcript_lookup_and_leaf_role_guards(self) -> None:
        repo = self.root / "repo_target"
        (repo / "src" / "pkg").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "src" / "other.py").write_text("y = 2\n", encoding="utf-8")
        (repo / "src" / "pkg" / "mod.py").write_text("z = 3\n", encoding="utf-8")
        (repo / "tests" / "test_app.py").write_text("assert True\n", encoding="utf-8")

        art = self.root / "artifacts"
        for sub in ("archive", "briefs", "logs", "patches", "reviews", "tmp", "isolated"):
            (art / sub).mkdir(parents=True, exist_ok=True)
        (art / "DECISIONS.md").write_text("# Decisions\n", encoding="utf-8")
        (art / "CONTRACTS.md").write_text("# Contracts\n", encoding="utf-8")
        (art / "PROGRESS.md").write_text("# Progress\n", encoding="utf-8")
        (art / "CODEBASE_MAP.md").write_text("# Map\n", encoding="utf-8")
        (art / "PLAN.md").write_text("# Plan\n", encoding="utf-8")
        (art / "REQUEST.md").write_text("# Request\n", encoding="utf-8")
        (art / "HANDOFF.md").write_text("# Handoff\n", encoding="utf-8")
        (art / "archive" / "old.md").write_text("Archived note\n", encoding="utf-8")
        (art / "briefs" / "T-01.md").write_text("Task brief\n", encoding="utf-8")
        secret_note = art / "secret_notes.md"
        secret_note.write_text("Do not read\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("init", "--project", "GuardV070", "--depth", "2", "--repo-dir", str(repo))[0],
            0,
        )
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)

        # Register wave lead (tier 1), leaf author (tier 2), leaf verifier (tier 2), and isolated reviewer
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "lead-m1", "--parent", "coordinator", "--tier", "1",
                "--role", "wave-lead", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--artifact-dir", str(art), "--conversation-id", "conv-lead-1",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-a", "--parent", "lead-m1", "--tier", "2",
                "--role", "implementer", "--model", "gemini-3.1-pro-high", "--workspace", "share",
                "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "ver-a", "--parent", "lead-m1", "--tier", "2",
                "--role", "verifier", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Core impl",
                "--owner-worker", "impl-a", "--files", "src/app.py,src/pkg,tests/test_*.py",
            )[0],
            0,
        )

        # Add explicit denied_read_paths on impl-a and sync runtime-guards.json
        state = self.load_state()
        state["workers"]["impl-a"]["denied_read_paths"] = [secret_note.resolve().as_posix()]
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        pm_track.sync_runtime_guards(self.state_file, state)

        # Stage isolated reviewer with a placeholder conversation ID, then trigger via transcriptPath
        img_file = self.root / "plot.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nPLOT")
        self.assertEqual(
            self.run_cli(
                "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art),
                "--sources", str(img_file), "--worker", "iso-crit",
                "--conversation-id", "conv-iso-placeholder",
            )[0],
            0,
        )

        # Create JSONL transcript files for first-call worker lookup (with padding > 4096 bytes for impl-a)
        transcripts_dir = self.root / "transcripts"
        transcripts_dir.mkdir()
        padding = "x" * 4200
        impl_tr = transcripts_dir / "impl_a.jsonl"
        impl_tr.write_text(
            json.dumps({"role": "system", "content": padding}) + "\n"
            + json.dumps({
                "role": "user",
                "content": "You have just started. Your assignment (recorded on the board as #42 for @impl-a):\nDo work.",
            }) + "\n",
            encoding="utf-8",
        )
        ver_tr = transcripts_dir / "ver_a.jsonl"
        ver_tr.write_text(
            json.dumps({
                "role": "user",
                "content": "You have just started. Assignment recorded on the board as #43 for @ver-a:\nVerify.",
            }) + "\n",
            encoding="utf-8",
        )
        iso_tr = transcripts_dir / "iso_crit.jsonl"
        iso_tr.write_text(
            json.dumps({
                "role": "user",
                "content": "You have just started. Your assignment (recorded on the board as #44 for @iso-crit):\nBlind review.",
            }) + "\n",
            encoding="utf-8",
        )

        def make_event(
            tool_name: str,
            tool_args: dict,
            conversation_id: str = "",
            transcript_path: Path | None = None,
        ) -> dict:
            ev: dict = {
                "toolCall": {"id": "toolu_01", "name": tool_name, "args": tool_args},
                "conversationId": conversation_id,
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
            }
            if transcript_path is not None:
                ev["transcriptPath"] = str(transcript_path)
            return ev

        # 1. Isolated reviewer identified on first tool call via transcriptPath (unmatched conversationId)
        for blocked_action in ("add", "kill", "model", "title"):
            self.assertEqual(
                self._run_guard_subproc(
                    make_event("swarm", {"action": blocked_action, "name": "x"}, "conv-unmatched", iso_tr)
                )["decision"],
                "deny",
                f"Expected isolated reviewer swarm {blocked_action} deny",
            )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("swarm", {"action": "status"}, "conv-unmatched", iso_tr)
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("run_command", {"CommandLine": "git status"}, "", iso_tr)
            )["decision"],
            "deny",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("read_file", {"Path": str(art / "isolated" / "T-01" / "item_01.png")}, "", iso_tr)
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("read_file", {"Path": str(repo / "src" / "app.py")}, "", iso_tr)
            )["decision"],
            "deny",
        )

        # 2. Leaf swarm add/kill/model/title blocked; status/models allowed; wave-lead add allowed
        for tr_path in (impl_tr, ver_tr):
            for blocked_action in ("add", "kill", "model", "title"):
                self.assertEqual(
                    self._run_guard_subproc(
                        make_event("swarm", {"action": blocked_action, "name": "helper"}, "", tr_path)
                    )["decision"],
                    "deny",
                    f"Expected leaf swarm {blocked_action} deny",
                )
            for allowed_action in ("status", "models"):
                self.assertEqual(
                    self._run_guard_subproc(
                        make_event("swarm", {"action": allowed_action}, "", tr_path)
                    )["decision"],
                    "allow",
                )
        # Wave lead cannot swarm add an unregistered worker, but succeeds after add-worker
        self.assertEqual(
            self._run_guard_subproc(
                make_event(
                    "swarm",
                    {"action": "add", "name": "impl-b", "model": "gemini-3.1-pro-high"},
                    "conv-lead-1",
                )
            )["decision"],
            "deny",
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-b", "--parent", "lead-m1", "--tier", "2",
                "--role", "implementer", "--model", "gemini-3.1-pro-high", "--workspace", "share",
                "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_event(
                    "swarm",
                    {"action": "add", "name": "impl-b", "model": "gemini-3.1-pro-high"},
                    "conv-lead-1",
                )
            )["decision"],
            "allow",
        )

        # 3. Leaf run_command: pm_track mutations and runtime-guards.json blocked; normal dev/test allowed
        blocked_cmds = [
            "python -B skills/swarm-teamwork/scripts/pm_track.py complete-task --id T-01",
            "python -B skills/swarm-teamwork/scripts/pm_track.py --file schedule.json set-task-status --id T-01 --status done",
            "python -B pm_track.py add-task --id T-02 --milestone M1 --title x",
            "python -B pm_track.py cancel-task --id T-01 --reason cut",
            "python -B pm_track.py record-review --task T-01 --reviewer ver-a --result pass",
            "python -B pm_track.py add-issue --id I-01 --kind issue --blocking --title x --owner impl-a",
            "python -B pm_track.py close-issue --id I-01 --resolution fixed",
            "python -B pm_track.py kill-worker --name ver-a",
            "python -B pm_track.py gc --artifact-dir art",
            "python -B pm_track.py model-stats --catalog catalog.json",
            "python -B pm_track.py set-metric --name fps --op max --target 60",
            "python -B pm_track.py sync-models --models-json models.json",
            "python -B pm_track.py check-code --repo-dir . --save-baseline",
            "cat /home/demo/.gemini/config/swarm-teamwork/runtime-guards.json",
            "git status && python -B skills/swarm-teamwork/scripts/pm_track.py init --project X",
        ]
        for cmd in blocked_cmds:
            self.assertEqual(
                self._run_guard_subproc(make_event("run_command", {"CommandLine": cmd}, "", impl_tr))["decision"],
                "deny",
                f"Expected deny for command: {cmd}",
            )
            self.assertEqual(
                self._run_guard_subproc(make_event("run_command", {"CommandLine": cmd}, "", ver_tr))["decision"],
                "deny",
                f"Expected verifier deny for command: {cmd}",
            )

        allowed_cmds = [
            'python -B -m unittest discover -s skills/swarm-teamwork/scripts/tests -p "test_swarm_guard_and_i18n.py" -v',
            'python -B -m unittest discover -s skills/swarm-teamwork/scripts -p "test_*.py" -v',
            "pytest skills/swarm-teamwork/scripts/tests/test_code_checks.py -q",
            "git status -s",
            "git diff --stat",
            "ssh buildbox 'pytest -q'",
            "python -B skills/swarm-teamwork/scripts/pm_track.py --file /tmp/init/schedule.json validate",
            "python -B skills/swarm-teamwork/scripts/pm_track.py check-schema -f schedule.json",
            "python -B skills/swarm-teamwork/scripts/pm_track.py check-code --repo-dir .",
            "python -B skills/swarm-teamwork/scripts/pm_track.py check-code --repo-dir . --diagnose",
            "python -B skills/swarm-teamwork/scripts/pm_track.py handoff --out HANDOFF.md",
        ]
        for cmd in allowed_cmds:
            self.assertEqual(
                self._run_guard_subproc(make_event("run_command", {"CommandLine": cmd}, "", impl_tr))["decision"],
                "allow",
                f"Expected allow for command: {cmd}",
            )
            self.assertEqual(
                self._run_guard_subproc(make_event("run_command", {"CommandLine": cmd}, "", ver_tr))["decision"],
                "allow",
                f"Expected verifier allow for command: {cmd}",
            )

        # 4. Leaf verifier read/write rules
        self.assertEqual(
            self._run_guard_subproc(
                make_event("write_file", {"Path": str(art / "reviews" / "T-01-r1.md")}, "", ver_tr)
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("write_file", {"Path": str(art / "logs" / "verify.log")}, "", ver_tr)
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("write_file", {"Path": str(art / "tmp" / "ver-a" / "notes.txt")}, "", ver_tr)
            )["decision"],
            "allow",
        )
        for denied_ver_write in (
            repo / "src" / "app.py",
            art / "tmp" / "impl-a" / "notes.txt",
            self.state_file,
            art / "CONTRACTS.md",
            art / "CODEBASE_MAP.md",
            art / "PROGRESS.md",
            art / "DECISIONS.md",
            art / "PLAN.md",
            art / "REQUEST.md",
            art / "HANDOFF.md",
            Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"]),
        ):
            self.assertEqual(
                self._run_guard_subproc(
                    make_event("edit_file", {"Path": str(denied_ver_write)}, "", ver_tr)
                )["decision"],
                "deny",
                f"Expected verifier write deny for {denied_ver_write}",
            )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("read_file", {"Path": str(art / "archive" / "old.md")}, "", ver_tr)
            )["decision"],
            "deny",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("read_file", {"Path": str(art / "DECISIONS.md")}, "", ver_tr)
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("read_file", {"Path": str(repo / "src" / "app.py")}, "", ver_tr)
            )["decision"],
            "allow",
        )

        # 5. Leaf author scope enforcement and read/write rules
        for allowed_auth_write in (
            repo / "src" / "app.py",
            repo / "src" / "pkg" / "mod.py",
            repo / "tests" / "test_app.py",
            art / "tmp" / "impl-a" / "scratch.txt",
            art / "patches" / "T-01.patch",
            art / "logs" / "build.log",
        ):
            self.assertEqual(
                self._run_guard_subproc(
                    make_event("write_file", {"Path": str(allowed_auth_write)}, "", impl_tr)
                )["decision"],
                "allow",
                f"Expected author write allow for {allowed_auth_write}",
            )
        for denied_auth_write in (
            repo / "src" / "other.py",
            repo / "tests" / "helper.py",
            self.state_file,
            art / "PROGRESS.md",
            art / "CONTRACTS.md",
            art / "CODEBASE_MAP.md",
            art / "DECISIONS.md",
            art / "PLAN.md",
            art / "REQUEST.md",
            art / "HANDOFF.md",
            art / "reviews" / "T-01-r1.md",
            Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"]),
        ):
            self.assertEqual(
                self._run_guard_subproc(
                    make_event("replace_file_content", {"TargetFile": str(denied_auth_write)}, "", impl_tr)
                )["decision"],
                "deny",
                f"Expected author write deny for {denied_auth_write}",
            )
        for denied_auth_read in (
            art / "archive" / "old.md",
            art / "DECISIONS.md",
            secret_note,
        ):
            self.assertEqual(
                self._run_guard_subproc(
                    make_event("read_file", {"Path": str(denied_auth_read)}, "", impl_tr)
                )["decision"],
                "deny",
                f"Expected author read deny for {denied_auth_read}",
            )
        self.assertEqual(
            self._run_guard_subproc(
                make_event("read_file", {"Path": str(art / "CONTRACTS.md")}, "", impl_tr)
            )["decision"],
            "allow",
        )

        # 6. End-to-end real hooks.json shell command tests for leaf guards
        self.assertEqual(
            self._run_hooks_json_subproc(
                make_event("write_file", {"Path": str(repo / "src" / "other.py")}, "", impl_tr)
            )["decision"],
            "deny",
        )
        self.assertEqual(
            self._run_hooks_json_subproc(
                make_event("write_file", {"Path": str(repo / "src" / "app.py")}, "", impl_tr)
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_hooks_json_subproc(
                make_event(
                    "run_command",
                    {"CommandLine": "python -B skills/swarm-teamwork/scripts/pm_track.py complete-task --id T-01"},
                    "",
                    ver_tr,
                )
            )["decision"],
            "deny",
        )
        self.assertEqual(
            self._run_hooks_json_subproc(
                make_event("write_file", {"Path": str(art / "reviews" / "T-01-r1.md")}, "", ver_tr)
            )["decision"],
            "allow",
        )

    def test_swarm_guard_ignores_stale_v1_runtime_guards(self) -> None:
        # Write a stale schema_version 1 schedule and runtime-guards.json outside cwd
        stale_dir = self.root / "stale_v1"
        stale_dir.mkdir()
        stale_sched = stale_dir / "schedule.json"
        stale_sched.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")
        guards_path = Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"])
        guards_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "schedules": {
                        stale_sched.resolve().as_posix(): {
                            "updated_at": "2099-01-01T00:00:00Z",
                            "vendor_cooldowns": {
                                "anthropic": {
                                    "until": "2099-01-01T00:00:00Z",
                                    "expires_at": "2099-01-01T00:00:00Z",
                                    "reason": "old v1 cooldown",
                                }
                            },
                            "paused_until": "2099-01-01T00:00:00Z",
                            "isolated_sessions": {
                                "conv-old": {
                                    "worker": "crit-old",
                                    "allowed_read_paths": [],
                                    "allowed_write_paths": [],
                                }
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        # swarm_guard.py must ignore schema_version 1 guards and allow cleanly
        events = [
            {
                "toolCall": {
                    "name": "swarm",
                    "args": {"action": "add", "name": "w1", "model": "claude-sonnet-4-6"},
                },
                "conversationId": "conv-coord",
                "cwd": str(stale_dir),
                "artifactDirectoryPath": str(stale_dir),
            },
            {
                "toolCall": {
                    "name": "post_message",
                    "args": {"text": "@coordinator [stall] waiting"},
                },
                "conversationId": "conv-mon",
                "cwd": str(stale_dir),
                "artifactDirectoryPath": str(stale_dir),
            },
            {
                "toolCall": {
                    "name": "run_command",
                    "args": {"CommandLine": "git status"},
                },
                "conversationId": "conv-old",
                "cwd": str(stale_dir),
                "artifactDirectoryPath": str(stale_dir),
            },
        ]
        for ev in events:
            self.assertEqual(self._run_guard_subproc(ev), {"decision": "allow"})

    def test_all_worker_request_md_and_requirement_command_guards(self) -> None:
        repo = self.root / "repo_req_guard"
        art = self.root / "art_req_guard"
        (repo / "src").mkdir(parents=True)
        (art / "briefs").mkdir(parents=True)
        (art / "REQUEST.md").write_text("# Request\n", encoding="utf-8")
        (art / "PROGRESS.md").write_text("# Progress\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("init", "--project", "ReqGuard", "--depth", "2", "--repo-dir", str(repo))[0],
            0,
        )
        self.assertEqual(
            self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "program-lead", "--parent", "coordinator", "--tier", "1",
                "--role", "orchestrator", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--conversation-id", "conv-prog-lead", "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "orch-m1", "--parent", "program-lead", "--tier", "2",
                "--role", "lead", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--conversation-id", "conv-orch-m1", "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-req", "--parent", "orch-m1", "--tier", "3",
                "--role", "implementer", "--model", "gpt-5.3-codex", "--workspace", "share",
                "--conversation-id", "conv-impl-req", "--artifact-dir", str(art),
            )[0],
            0,
        )

        def make_ev(tool_name: str, tool_args: dict, conv_id: str) -> dict:
            return {
                "toolCall": {"id": "toolu_req", "name": tool_name, "args": tool_args},
                "conversationId": conv_id,
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
            }

        # Tier 1 and Tier 2 wave leads are denied editing REQUEST.md and running requirement-control commands
        for lead_conv in ("conv-prog-lead", "conv-orch-m1"):
            for write_tool, path_key in (
                ("write_file", "Path"),
                ("edit_file", "Path"),
                ("write_to_file", "TargetFile"),
                ("replace_file_content", "TargetFile"),
            ):
                res = self._run_guard_subproc(
                    make_ev(write_tool, {path_key: str(art / "REQUEST.md")}, lead_conv)
                )
                self.assertEqual(res["decision"], "deny")
                self.assertIn("Only coordinator may update REQUEST.md", res["reason"])

            for blocked_req_cmd in (
                "python -B skills/swarm-teamwork/scripts/pm_track.py lock-request --goal 'Changed'",
                "python -B skills/swarm-teamwork/scripts/pm_track.py add-req --id REQ-2 --kind must --title x",
                "python -B skills/swarm-teamwork/scripts/pm_track.py update-req --id REQ-1 --title y --reason z",
                "python -B skills/swarm-teamwork/scripts/pm_track.py confirm-intent --milestone M0 --note ok",
                "git status && python -B pm_track.py update-req --id REQ-1 --status dropped --reason z",
            ):
                res_cmd = self._run_guard_subproc(
                    make_ev("run_command", {"CommandLine": blocked_req_cmd}, lead_conv)
                )
                self.assertEqual(res_cmd["decision"], "deny", f"Expected deny for {blocked_req_cmd}")

            # Leads remain allowed to write PROGRESS.md, briefs/, and run add-task / add-source
            for allowed_path in (art / "PROGRESS.md", art / "briefs" / "T-01.md"):
                self.assertEqual(
                    self._run_guard_subproc(
                        make_ev("write_file", {"Path": str(allowed_path)}, lead_conv)
                    )["decision"],
                    "allow",
                )
            for allowed_cmd in (
                "python -B skills/swarm-teamwork/scripts/pm_track.py add-task --id T-01 --milestone M1 --title x --owner-worker impl-req",
                "python -B skills/swarm-teamwork/scripts/pm_track.py add-source --id SRC-1 --tier 1 --locator https://example.org --title Spec",
            ):
                self.assertEqual(
                    self._run_guard_subproc(
                        make_ev("run_command", {"CommandLine": allowed_cmd}, lead_conv)
                    )["decision"],
                    "allow",
                )

        # Leaf worker is also denied add-source as well as requirement-control commands
        for leaf_cmd in (
            "python -B pm_track.py add-source --id SRC-1 --tier 1 --locator https://example.org --title Spec",
            "python -B pm_track.py lock-request --goal 'X'",
        ):
            self.assertEqual(
                self._run_guard_subproc(
                    make_ev("run_command", {"CommandLine": leaf_cmd}, "conv-impl-req")
                )["decision"],
                "deny",
            )

        # Coordinator (unregistered conversation) is allowed to edit REQUEST.md and run req commands
        self.assertEqual(
            self._run_guard_subproc(
                make_ev("edit_file", {"Path": str(art / "REQUEST.md")}, "conv-coordinator")
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_ev(
                    "run_command",
                    {"CommandLine": "python -B pm_track.py lock-request --goal 'Core goal'"},
                    "conv-coordinator",
                )
            )["decision"],
            "allow",
        )

        # End-to-end real hooks.json shell check for Tier 2 lead orch-m1
        hook_deny_req = self._run_hooks_json_subproc(
            make_ev("edit_file", {"Path": str(art / "REQUEST.md")}, "conv-orch-m1")
        )
        self.assertEqual(hook_deny_req["decision"], "deny")
        self.assertIn("Only coordinator may update REQUEST.md", hook_deny_req["reason"])

        hook_deny_cmd = self._run_hooks_json_subproc(
            make_ev(
                "run_command",
                {"CommandLine": "python -B skills/swarm-teamwork/scripts/pm_track.py confirm-intent --milestone M0 --note x"},
                "conv-prog-lead",
            )
        )
        self.assertEqual(hook_deny_cmd["decision"], "deny")

        hook_allow_src = self._run_hooks_json_subproc(
            make_ev(
                "run_command",
                {"CommandLine": "python -B skills/swarm-teamwork/scripts/pm_track.py add-source --id SRC-1 --tier 1 --locator https://example.org --title Spec"},
                "conv-orch-m1",
            )
        )
        self.assertEqual(hook_allow_src["decision"], "allow")

    def test_verify_hooks_and_3layer_interception_hardening(self) -> None:
        # 1. verify-hooks passes exit 0 on the real plugin hooks.json with all 4 probes passing
        plugin_root = SCRIPT_DIR.parent.parent.parent
        rc_vh, out_vh, err_vh = self.run_cli("verify-hooks", "--plugin-dir", str(plugin_root))
        self.assertEqual(rc_vh, 0, err_vh)
        vh_data = json.loads(out_vh)
        self.assertTrue(vh_data["passed"])
        self.assertTrue(vh_data["matcher_ok"])
        self.assertTrue(vh_data["hook_errors_empty"])
        self.assertEqual(len(vh_data["probes"]), 4)
        self.assertTrue(all(p["passed"] for p in vh_data["probes"]))

        # Verify default --plugin-dir auto-discovery also passes
        rc_vh_def, out_vh_def, err_vh_def = self.run_cli("verify-hooks")
        self.assertEqual(rc_vh_def, 0, err_vh_def)
        self.assertTrue(json.loads(out_vh_def)["passed"])

        # 2. Set up active schedule with lead, leaf author, leaf verifier, and isolated reviewer
        repo = self.root / "repo_hard"
        art = self.root / "art_hard"
        (repo / "src").mkdir(parents=True)
        (art / "briefs").mkdir(parents=True)
        (art / "reviews").mkdir(parents=True)
        (repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        (art / "REQUEST.md").write_text("# Request\n", encoding="utf-8")
        img = self.root / "fig.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\nIMG")

        self.assertEqual(self.run_cli("init", "--project", "HardGuard", "--depth", "2", "--repo-dir", str(repo))[0], 0)
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "lead-1", "--parent", "coordinator", "--tier", "1",
                "--role", "wave-lead", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--conversation-id", "conv-lead", "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-1", "--parent", "lead-1", "--tier", "2",
                "--role", "implementer", "--model", "gemini-3.1-pro-high", "--workspace", "share",
                "--conversation-id", "conv-impl", "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "ver-1", "--parent", "lead-1", "--tier", "2",
                "--role", "verifier", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--conversation-id", "conv-ver", "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Build a",
                "--owner-worker", "impl-1", "--files", "src/a.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art),
                "--sources", str(img), "--worker", "iso-1", "--conversation-id", "conv-iso",
            )[0],
            0,
        )

        def make_ev(tool_name: str, tool_args: dict, conv_id: str = "", transcript: Path | None = None) -> dict:
            ev: dict = {
                "toolCall": {"id": "toolu_h", "name": tool_name, "args": tool_args},
                "conversationId": conv_id,
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
            }
            if transcript is not None:
                ev["transcriptPath"] = str(transcript)
            return ev

        # 3. Isolated reviewer blocked from subagents and MCP tools
        for iso_tool in (
            "invoke_subagent", "define_subagent", "manage_subagents",
            "call_mcp_tool", "list_resources", "read_resource",
        ):
            self.assertEqual(
                self._run_guard_subproc(make_ev(iso_tool, {}, "conv-iso"))["decision"],
                "deny",
                f"Expected isolated deny for {iso_tool}",
            )

        # 4. Leaf author and verifier blocked from subagents, run_workflow, and shell writes to REQUEST.md
        for leaf_conv in ("conv-impl", "conv-ver"):
            for leaf_tool in ("invoke_subagent", "define_subagent", "manage_subagents", "run_workflow"):
                self.assertEqual(
                    self._run_guard_subproc(make_ev(leaf_tool, {}, leaf_conv))["decision"],
                    "deny",
                    f"Expected leaf deny for {leaf_tool}",
                )
            for req_shell in (
                "echo hack > REQUEST.md",
                'python -c "open(\'REQUEST.md\', \'w\').write(\'x\')"',
                "sed -i 's/a/b/' request.md",
            ):
                self.assertEqual(
                    self._run_guard_subproc(make_ev("run_command", {"CommandLine": req_shell}, leaf_conv))["decision"],
                    "deny",
                    f"Expected leaf shell REQUEST.md write deny for {req_shell}",
                )

        # 5. Wave lead blocked from reading/writing <guards_dir>/anchors/ and hook-errors.log
        guards_dir = Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"]).resolve().parent
        anchor_file = guards_dir / "anchors" / "deadbeef.json"
        anchor_file.parent.mkdir(parents=True, exist_ok=True)
        anchor_file.write_text("{}", encoding="utf-8")
        err_log_file = guards_dir / "hook-errors.log"
        for tool_n, key_n, path_v in (
            ("read_file", "Path", anchor_file),
            ("write_file", "Path", anchor_file),
            ("list_dir", "DirectoryPath", anchor_file.parent),
            ("read_file", "Path", err_log_file),
            ("edit_file", "Path", Path(os.environ["SWARM_TEAMWORK_GUARDS_PATH"])),
        ):
            self.assertEqual(
                self._run_guard_subproc(make_ev(tool_n, {key_n: str(path_v)}, "conv-lead"))["decision"],
                "deny",
                f"Expected lead guards_dir deny for {tool_n} {path_v}",
            )
        for cmd_v in (
            f"type {anchor_file}",
            "type hook-errors.log",
            "cat runtime-guards.json",
        ):
            self.assertEqual(
                self._run_guard_subproc(make_ev("run_command", {"CommandLine": cmd_v}, "conv-lead"))["decision"],
                "deny",
            )

        # 6. Pre-registration and no-fork checks on swarm add (including monitor)
        res_fork = self._run_guard_subproc(
            make_ev("swarm", {"action": "add", "name": "impl-1", "fork": "coordinator"}, "conv-lead")
        )
        self.assertEqual(res_fork["decision"], "deny")
        self.assertIn("Forking", res_fork["reason"])

        res_unreg_add = self._run_guard_subproc(
            make_ev("swarm", {"action": "add", "name": "ghost-w", "model": "gemini-3.1-pro-high"}, "conv-coord")
        )
        self.assertEqual(res_unreg_add["decision"], "deny")
        self.assertIn("add-worker", res_unreg_add["reason"])

        res_shard = self._run_guard_subproc(
            make_ev("swarm", {"action": "add", "name": "impl", "tasks": ["a", "b"]}, "conv-coord")
        )
        self.assertEqual(res_shard["decision"], "deny")
        self.assertIn("impl-2", res_shard["reason"])

        res_unreg_mon = self._run_guard_subproc(
            make_ev("swarm", {"action": "add", "name": "monitor"}, "conv-coord")
        )
        self.assertEqual(res_unreg_mon["decision"], "deny")
        self.assertIn("add-worker", res_unreg_mon["reason"])

        # 7. Fail-closed on unregistered @unreg-worker and unregistered @monitor; allowed once registered
        tr_dir = self.root / "tr_hard"
        tr_dir.mkdir()
        big_tr = tr_dir / "big_unreg.jsonl"
        big_tr.write_text(
            json.dumps({"role": "user", "content": "recorded on the board as #1 for @impl-1:\nOld."}) + "\n"
            + ("p" * 24000) + "\n"
            + json.dumps({"role": "user", "content": "recorded on the board as #99 for @unreg-worker:\nNew."}) + "\n",
            encoding="utf-8",
        )
        for tool_n, t_args in (
            ("write_file", {"Path": str(repo / "src" / "a.py")}),
            ("run_command", {"CommandLine": "git status"}),
            ("run_workflow", {"Script": "print(1)"}),
            ("invoke_subagent", {"Prompt": "hi"}),
            ("swarm", {"action": "add", "name": "impl-1"}),
        ):
            res_u = self._run_guard_subproc(make_ev(tool_n, t_args, "conv-unreg", big_tr))
            self.assertEqual(res_u["decision"], "deny", f"Expected unregistered deny for {tool_n}")
            self.assertIn("@unreg-worker", res_u["reason"])
        self.assertEqual(
            self._run_guard_subproc(make_ev("read_file", {"Path": str(repo / "src" / "a.py")}, "conv-unreg", big_tr))["decision"],
            "allow",
        )
        mon_tr = tr_dir / "mon.jsonl"
        mon_tr.write_text(
            json.dumps({"role": "user", "content": "recorded on the board as #2 for @monitor:\nWatch."}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(
            self._run_guard_subproc(make_ev("write_file", {"Path": str(art / "tmp" / "mon.txt")}, "conv-mon", mon_tr))["decision"],
            "deny",
        )
        self.assertEqual(
            self._run_guard_subproc(make_ev("run_command", {"CommandLine": "echo ok"}, "conv-mon", mon_tr))["decision"],
            "deny",
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "monitor", "--parent", "coordinator", "--tier", "1",
                "--role", "monitor", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--artifact-dir", str(art),
            )[0],
            0,
        )
        self.assertEqual(
            self._run_guard_subproc(make_ev("swarm", {"action": "add", "name": "monitor"}, "conv-coord"))["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(make_ev("write_file", {"Path": str(art / "tmp" / "mon.txt")}, "conv-mon", mon_tr))["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(make_ev("run_command", {"CommandLine": "echo ok"}, "conv-mon", mon_tr))["decision"],
            "allow",
        )

        # 8. Unexpected internal exception logs to stderr and hook-errors.log before failing open
        err_log_path = guards_dir / "hook-errors.log"
        if err_log_path.exists():
            err_log_path.unlink()
        exc_probe = (
            "import io, json, sys\n"
            f"sys.path.insert(0, {str(SCRIPT_DIR)!r})\n"
            "import swarm_guard\n"
            "def _boom(payload):\n"
            "    raise RuntimeError('simulated guard boom')\n"
            "swarm_guard.evaluate_hook = _boom\n"
            "sys.stdin = io.StringIO(json.dumps({'toolCall': {'name': 'write_file', 'args': {}}}))\n"
            "rc = swarm_guard.main()\n"
            "sys.exit(rc)\n"
        )
        proc_exc = subprocess.run(
            [sys.executable, "-B", "-c", exc_probe],
            capture_output=True, text=True, env=dict(os.environ), check=False,
        )
        self.assertEqual(proc_exc.returncode, 0)
        self.assertEqual(json.loads(proc_exc.stdout)["decision"], "allow")
        self.assertIn("[swarm_guard error] RuntimeError: simulated guard boom", proc_exc.stderr)
        self.assertTrue(err_log_path.is_file())
        self.assertIn("simulated guard boom", err_log_path.read_text(encoding="utf-8"))

    def test_cross_conversation_isolation_preserves_global_vendor_cooldowns(self) -> None:
        conv_a_dir = self.root / "brain" / "conv-a"
        sub_a_dir = conv_a_dir / "subproj"
        conv_b_dir = self.root / "brain" / "conv-b"
        repo_a = self.root / "repo-a"
        repo_b = self.root / "repo-b"
        for d in (sub_a_dir, conv_b_dir, repo_a, repo_b):
            d.mkdir(parents=True, exist_ok=True)
        sched_a = sub_a_dir / "schedule.json"

        def _run_a(*argv: str) -> tuple[int, str, str]:
            proc = subprocess.run(
                [sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"), "-f", str(sched_a), *argv],
                capture_output=True, text=True, check=False, env=dict(os.environ),
            )
            return proc.returncode, proc.stdout, proc.stderr

        self.assertEqual(_run_a("init", "--project", "ConvA", "--depth", "1", "--repo-dir", str(repo_a))[0], 0)
        self.assertEqual(_run_a("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)
        self.assertEqual(
            _run_a(
                "add-worker", "--name", "impl-a", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "gemini-3.1-pro-high", "--workspace", "share",
                "--conversation-id", "conv-impl-a",
            )[0],
            0,
        )
        self.assertEqual(_run_a("vendor-cooldown", "--vendor", "anthropic", "--until", "2099-01-01T00:00:00Z")[0], 0)
        st_a = json.loads(sched_a.read_text(encoding="utf-8"))
        st_a["paused_until"] = "2099-01-01T00:00:00Z"
        sched_a.write_text(json.dumps(st_a, indent=2), encoding="utf-8")
        pm_track.sync_runtime_guards(sched_a, st_a)

        # Conversation B still enforces global vendor_cooldowns for anthropic
        ev_b_cd = {
            "toolCall": {"name": "swarm", "args": {"action": "add", "name": "worker-b", "model": "claude-sonnet-4-6"}},
            "conversationId": "conv-b",
            "cwd": str(repo_b),
            "artifactDirectoryPath": str(conv_b_dir),
        }
        res_b_cd = self._run_guard_subproc(ev_b_cd)
        self.assertEqual(res_b_cd["decision"], "deny")
        self.assertIn("cooldown", res_b_cd["reason"])

        # Conversation B is NOT blocked on non-cooldown swarm add, fork, [stall], or unregistered @worker-b
        ev_b_add = {
            "toolCall": {"name": "swarm", "args": {"action": "add", "name": "worker-b", "model": "gemini-3.1-pro-high"}},
            "conversationId": "conv-b",
            "cwd": str(repo_b),
            "artifactDirectoryPath": str(conv_b_dir),
        }
        self.assertEqual(self._run_guard_subproc(ev_b_add)["decision"], "allow")

        ev_b_stall = {
            "toolCall": {"name": "post_message", "args": {"text": "@coordinator [stall] waiting on worker-b"}},
            "conversationId": "conv-b",
            "cwd": str(repo_b),
            "artifactDirectoryPath": str(conv_b_dir),
        }
        self.assertEqual(self._run_guard_subproc(ev_b_stall)["decision"], "allow")

        tr_b = conv_b_dir / "tr_b.jsonl"
        tr_b.write_text(
            json.dumps({"role": "user", "content": "recorded on the board as #5 for @worker-b:\nGo."}) + "\n",
            encoding="utf-8",
        )
        ev_b_write = {
            "toolCall": {"name": "write_file", "args": {"Path": str(repo_b / "app.py")}},
            "conversationId": "conv-b-worker",
            "transcriptPath": str(tr_b),
            "cwd": str(repo_b),
            "artifactDirectoryPath": str(conv_b_dir),
        }
        self.assertEqual(self._run_guard_subproc(ev_b_write)["decision"], "allow")

        # Conversation A (parent artifact_dir of nested subproj/schedule.json) STILL enforces pre-registration and [stall]
        ev_a_add = {
            "toolCall": {"name": "swarm", "args": {"action": "add", "name": "ghost-a", "model": "gemini-3.1-pro-high"}},
            "conversationId": "conv-a",
            "cwd": str(repo_a),
            "artifactDirectoryPath": str(conv_a_dir),
        }
        res_a_add = self._run_guard_subproc(ev_a_add)
        self.assertEqual(res_a_add["decision"], "deny")
        self.assertIn("add-worker", res_a_add["reason"])

        ev_a_stall = {
            "toolCall": {"name": "post_message", "args": {"text": "@coordinator [stall] paused"}},
            "conversationId": "conv-a",
            "cwd": str(repo_a),
            "artifactDirectoryPath": str(conv_a_dir),
        }
        self.assertEqual(self._run_guard_subproc(ev_a_stall)["decision"], "deny")

    def test_verify_hooks_use_cache_and_path_invalidation(self) -> None:
        plugin_root = SCRIPT_DIR.parents[2]
        rc1, out1, err1 = self.run_cli("verify-hooks", "--plugin-dir", str(plugin_root), "--use-cache")
        self.assertEqual(rc1, 0, err1)
        rep1 = json.loads(out1)
        self.assertTrue(rep1["passed"])
        self.assertFalse(rep1["cached"])

        rc2, out2, err2 = self.run_cli("verify-hooks", "--plugin-dir", str(plugin_root), "--use-cache")
        self.assertEqual(rc2, 0, err2)
        rep2 = json.loads(out2)
        self.assertTrue(rep2["passed"])
        self.assertTrue(rep2["cached"])

        extra_dir = self.root / "extra_path_dir"
        extra_dir.mkdir()
        env_mod = dict(os.environ)
        env_mod["PATH"] = env_mod.get("PATH", "") + os.pathsep + str(extra_dir)
        proc3 = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                "verify-hooks", "--plugin-dir", str(plugin_root), "--use-cache",
            ],
            capture_output=True, text=True, check=False, env=env_mod,
        )
        self.assertEqual(proc3.returncode, 0, proc3.stderr)
        rep3 = json.loads(proc3.stdout)
        self.assertTrue(rep3["passed"])
        self.assertFalse(rep3["cached"])

    def test_challenger_hook_isolation_and_cross_conversation_isolation(self) -> None:
        repo = self.root / "repo_chal"
        art = self.root / "art_chal"
        (repo / "src").mkdir(parents=True)
        (art / "archive" / "M0").mkdir(parents=True)
        (art / "reviews").mkdir(parents=True)
        (art / "logs").mkdir(parents=True)

        (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (art / "PLAN.md").write_text("# Plan\n", encoding="utf-8")
        (art / "DECISIONS.md").write_text("# Decisions\n", encoding="utf-8")
        (art / "PROGRESS.md").write_text("# Progress\n", encoding="utf-8")
        (art / "REQUEST.md").write_text("# Request\n", encoding="utf-8")
        (art / "CONTRACTS.md").write_text("# Contracts\n", encoding="utf-8")
        (art / "CODEBASE_MAP.md").write_text("# Map\n", encoding="utf-8")
        (art / "archive" / "M0" / "notes.md").write_text("old notes\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("init", "--project", "ChalGuard", "--depth", "1", "--repo-dir", str(repo))[0],
            0,
        )
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "chal-1", "--parent", "coordinator", "--tier", "1",
                "--role", "challenger", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--conversation-id", "conv-chal-1", "--artifact-dir", str(art),
            )[0],
            0,
        )

        def make_ev(tool_name: str, tool_args: dict, conv_id: str, cwd: Path, art_dir: Path) -> dict:
            return {
                "toolCall": {"id": "toolu_c", "name": tool_name, "args": tool_args},
                "conversationId": conv_id,
                "cwd": str(cwd),
                "artifactDirectoryPath": str(art_dir),
            }

        # Challenger is DENIED reading PLAN.md, DECISIONS.md, PROGRESS.md, archive/M0/notes.md
        for blocked_read in (
            art / "PLAN.md",
            art / "DECISIONS.md",
            art / "PROGRESS.md",
            art / "archive" / "M0" / "notes.md",
        ):
            res = self._run_guard_subproc(
                make_ev("read_file", {"Path": str(blocked_read)}, "conv-chal-1", repo, art)
            )
            self.assertEqual(res["decision"], "deny", f"Expected challenger read deny for {blocked_read}")

        # Challenger is DENIED reading those files via run_command
        for blocked_cmd in (
            "cat PLAN.md",
            "type DECISIONS.md",
            "cat PROGRESS.md",
            "type archive/M0/notes.md",
        ):
            res_cmd = self._run_guard_subproc(
                make_ev("run_command", {"CommandLine": blocked_cmd}, "conv-chal-1", repo, art)
            )
            self.assertEqual(res_cmd["decision"], "deny", f"Expected challenger cmd deny for {blocked_cmd}")

        # Challenger is DENIED writing repo files
        res_write = self._run_guard_subproc(
            make_ev("write_file", {"Path": str(repo / "src" / "app.py")}, "conv-chal-1", repo, art)
        )
        self.assertEqual(res_write["decision"], "deny")

        # Challenger is ALLOWED reading REQUEST.md, CONTRACTS.md, CODEBASE_MAP.md, and source files
        for allowed_read in (
            art / "REQUEST.md",
            art / "CONTRACTS.md",
            art / "CODEBASE_MAP.md",
            repo / "src" / "app.py",
        ):
            res_ok = self._run_guard_subproc(
                make_ev("read_file", {"Path": str(allowed_read)}, "conv-chal-1", repo, art)
            )
            self.assertEqual(res_ok["decision"], "allow", f"Expected challenger read allow for {allowed_read}")

        # Challenger is ALLOWED writing review output under reviews/
        self.assertEqual(
            self._run_guard_subproc(
                make_ev("write_file", {"Path": str(art / "reviews" / "T-01-challenge.md")}, "conv-chal-1", repo, art)
            )["decision"],
            "allow",
        )

        # Cross-conversation isolation still holds for an unrelated conversation
        other_repo = self.root / "other_repo"
        other_art = self.root / "other_art"
        other_repo.mkdir()
        other_art.mkdir()
        (other_art / "PLAN.md").write_text("# Other Plan\n", encoding="utf-8")
        self.assertEqual(
            self._run_guard_subproc(
                make_ev("read_file", {"Path": str(other_art / "PLAN.md")}, "conv-other", other_repo, other_art)
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_ev("write_file", {"Path": str(other_repo / "main.py")}, "conv-other", other_repo, other_art)
            )["decision"],
            "allow",
        )

    def test_v083_pretooluse_i18n_overwrite_chinese_english_transcript_and_env(self) -> None:
        skill_root = SCRIPT_DIR.parent
        skill_md = skill_root / "SKILL.md"
        lead_md = skill_root / "references" / "lead-guide.md"
        zh_coord = skill_root / "locales" / "zh-CN" / "coordinator.md"
        zh_lead = skill_root / "locales" / "zh-CN" / "references" / "lead-guide.md"

        zh_prompt = "/swarm-teamwork 帮我重构核心模块"
        en_prompt = "/swarm-teamwork Refactor the core module across packages"

        # 1. Chinese lastUserInput + read_file on SKILL.md -> overwrite Path to locales/zh-CN/coordinator.md
        res_skill = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-zh-1", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-zh-1",
                "cwd": str(self.root),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertEqual(res_skill["decision"], "allow")
        self.assertIn("overwrite", res_skill)
        self.assertIn("Path", res_skill["overwrite"])
        self.assertEqual(Path(res_skill["overwrite"]["Path"]).resolve(), zh_coord.resolve())

        # 2. Chinese lastUserInput + view_file (AbsolutePath) on references/lead-guide.md -> overwrite AbsolutePath
        res_lead = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-zh-2", "name": "view_file", "args": {"AbsolutePath": str(lead_md)}},
                "conversationId": "conv-zh-2",
                "cwd": str(self.root),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertEqual(res_lead["decision"], "allow")
        self.assertIn("overwrite", res_lead)
        self.assertIn("AbsolutePath", res_lead["overwrite"])
        self.assertEqual(Path(res_lead["overwrite"]["AbsolutePath"]).resolve(), zh_lead.resolve())

        # 3. Ambiguous short lastUserInput ("ok") falls back to earlier Chinese <USER_REQUEST> in transcriptPath
        transcript_file = self.root / "zh_transcript.jsonl"
        transcript_file.write_text(
            json.dumps(
                {
                    "type": "USER_INPUT",
                    "content": "<USER_REQUEST>/swarm-teamwork 帮我重构核心模块</USER_REQUEST>",
                },
                ensure_ascii=False,
            )
            + "\n"
            + json.dumps({"type": "USER_INPUT", "content": "ok"})
            + "\n",
            encoding="utf-8",
        )
        res_tr = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-zh-3", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-zh-3",
                "cwd": str(self.root),
                "lastUserInput": "ok",
                "transcriptPath": str(transcript_file),
            }
        )
        self.assertEqual(res_tr["decision"], "allow")
        self.assertIn("overwrite", res_tr)
        self.assertEqual(Path(res_tr["overwrite"]["Path"]).resolve(), zh_coord.resolve())

        # 4. English lastUserInput -> plain allow with no overwrite
        res_en = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-en-1", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-en-1",
                "cwd": str(self.root),
                "lastUserInput": en_prompt,
            }
        )
        self.assertEqual(res_en, {"decision": "allow"})
        self.assertNotIn("overwrite", res_en)

        # 5. SWARM_TEAMWORK_LOCALE=zh-CN overrides English prompt; SWARM_TEAMWORK_LOCALE=en disables Chinese overwrite
        res_env_zh = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-env-1", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-env-1",
                "cwd": str(self.root),
                "lastUserInput": en_prompt,
            },
            env_overrides={"SWARM_TEAMWORK_LOCALE": "zh-CN"},
        )
        self.assertEqual(res_env_zh["decision"], "allow")
        self.assertIn("overwrite", res_env_zh)
        self.assertEqual(Path(res_env_zh["overwrite"]["Path"]).resolve(), zh_coord.resolve())

        res_env_en = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-env-2", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-env-2",
                "cwd": str(self.root),
                "lastUserInput": zh_prompt,
            },
            env_overrides={"SWARM_TEAMWORK_LOCALE": "en"},
        )
        self.assertEqual(res_env_en, {"decision": "allow"})
        self.assertNotIn("overwrite", res_env_en)

    def test_v083_isolated_reviewer_security_precedence_and_localized_guides(self) -> None:
        skill_root = SCRIPT_DIR.parent
        skill_md = skill_root / "SKILL.md"
        en_verifier = skill_root / "references" / "verifier-guide.md"
        zh_verifier = skill_root / "locales" / "zh-CN" / "references" / "verifier-guide.md"
        zh_writing = skill_root / "locales" / "zh-CN" / "references" / "technical-writing-guide.md"

        repo = self.root / "repo_iso_i18n"
        art = self.root / "art_iso_i18n"
        (repo / "src").mkdir(parents=True)
        (art / "reviews").mkdir(parents=True)
        sample_report = self.root / "report.md"
        sample_report.write_text("# Deliverable\n\nSummary text.\n", encoding="utf-8")

        self.assertEqual(
            self.run_cli("init", "--project", "IsoI18n", "--depth", "1", "--repo-dir", str(repo))[0],
            0,
        )
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Review", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-ISO", "--milestone", "M1", "--title", "Isolated check",
                "--owner-worker", "iso-rev", "--files", "src/report.md",
            )[0],
            0,
        )
        rc_prep, _, err_prep = self.run_cli(
            "prepare-isolated-review", "--task", "T-ISO", "--artifact-dir", str(art),
            "--sources", str(sample_report), "--worker", "iso-rev", "--conversation-id", "conv-iso-i18n",
        )
        self.assertEqual(rc_prep, 0, err_prep)
        rc_add, _, err_add = self.run_cli(
            "add-worker", "--name", "iso-rev", "--parent", "coordinator", "--tier", "1",
            "--role", "isolated-reviewer", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
            "--isolated-review", "--conversation-id", "conv-iso-i18n", "--artifact-dir", str(art),
        )
        self.assertEqual(rc_add, 0, err_add)

        zh_prompt = "/swarm-teamwork 请进行独立冷审"

        # 1. Reading non-allowlisted SKILL.md is DENIED with no overwrite (deny beats overwrite)
        res_deny = self._run_guard_subproc(
            {
                "toolCall": {"id": "iso-1", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-iso-i18n",
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertEqual(res_deny["decision"], "deny")
        self.assertNotIn("overwrite", res_deny)

        # 2. Reading allowlisted references/verifier-guide.md with Chinese prompt allows + overwrites to zh-CN
        res_ver = self._run_guard_subproc(
            {
                "toolCall": {"id": "iso-2", "name": "read_file", "args": {"Path": str(en_verifier)}},
                "conversationId": "conv-iso-i18n",
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertEqual(res_ver["decision"], "allow")
        self.assertIn("overwrite", res_ver)
        self.assertEqual(Path(res_ver["overwrite"]["Path"]).resolve(), zh_verifier.resolve())

        # 3. Direct reads of localized verifier-guide.md and technical-writing-guide.md are allowed
        for guide_path in (zh_verifier, zh_writing):
            res_direct = self._run_guard_subproc(
                {
                    "toolCall": {"id": "iso-3", "name": "read_file", "args": {"Path": str(guide_path)}},
                    "conversationId": "conv-iso-i18n",
                    "cwd": str(repo),
                    "artifactDirectoryPath": str(art),
                    "lastUserInput": zh_prompt,
                }
            )
            self.assertEqual(res_direct["decision"], "allow", f"Expected allow for {guide_path}")
            self.assertNotIn("overwrite", res_direct)

    def test_v083_locale_bundle_and_marketplace_manifest_integrity(self) -> None:
        plugin_root = SCRIPT_DIR.parents[2]
        zh_root = SCRIPT_DIR.parent / "locales" / "zh-CN"
        expected_locale_files = [
            zh_root / "coordinator.md",
            zh_root / "references" / "setup-models-and-env.md",
            zh_root / "references" / "lead-guide.md",
            zh_root / "references" / "implementer-guide.md",
            zh_root / "references" / "verifier-guide.md",
            zh_root / "references" / "technical-writing-guide.md",
        ]
        link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
        fenced_code_re = re.compile(r"```.*?```", re.DOTALL)
        inline_code_re = re.compile(r"`[^`\n]+`")

        for fpath in expected_locale_files:
            self.assertTrue(fpath.is_file(), f"Missing localized bundle file: {fpath}")
            text = fpath.read_text(encoding="utf-8")
            self.assertNotIn("\x21", text, f"ASCII exclamation mark found in {fpath}")
            self.assertNotIn("\uff01", text, f"Fullwidth exclamation mark found in {fpath}")
            self.assertNotIn("\u2014", text, f"Em dash found in {fpath}")
            self.assertNotIn("\u2014\u2014", text, f"Chinese double em dash found in {fpath}")
            prose = inline_code_re.sub(" ", fenced_code_re.sub(" ", text))
            self.assertNotIn(" -" + "- ", prose, f"Prose double hyphen found in {fpath}")

            for match in link_re.finditer(text):
                raw_target = match.group(1).strip()
                target = raw_target.split("#", 1)[0].strip()
                if not target or target.startswith(("http://", "https://", "mailto:", "customization://")):
                    continue
                resolved = (fpath.parent / target).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"Broken relative Markdown link '{raw_target}' in {fpath} -> {resolved}",
                )

        manifest_path = plugin_root / "plugin.json"
        self.assertTrue(manifest_path.is_file())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIsInstance(manifest, dict)

        required_keys = {
            "$schema", "name", "displayName", "version", "description", "logo",
            "author", "homepage", "repository", "license", "keywords", "suggestedPrompts",
        }
        allowed_v1_keys = required_keys | {"disabled"}
        self.assertEqual(set(manifest.keys()) - allowed_v1_keys, set())
        for req_key in required_keys:
            self.assertIn(req_key, manifest, f"Missing required key '{req_key}' in plugin.json")
            self.assertTrue(manifest[req_key], f"Empty required key '{req_key}' in plugin.json")

        self.assertIsInstance(manifest["description"], str)
        self.assertLessEqual(len(manifest["description"]), 200)

        logo_path = plugin_root / str(manifest["logo"])
        self.assertTrue(logo_path.is_file(), f"Missing plugin logo on disk: {logo_path}")

        self.assertIsInstance(manifest["keywords"], list)
        self.assertTrue(all(isinstance(k, str) and k.strip() for k in manifest["keywords"]))

        prompts = manifest["suggestedPrompts"]
        self.assertEqual(len(prompts), 3)
        self.assertTrue(all(isinstance(p, str) and p.strip() for p in prompts))

    def test_v084_mixed_language_and_code_block_locale_detection(self) -> None:
        import swarm_guard  # noqa: PLC0415

        skill_root = SCRIPT_DIR.parent
        skill_md = skill_root / "SKILL.md"
        zh_coord = skill_root / "locales" / "zh-CN" / "coordinator.md"

        # (a) English prompt containing 2 Chinese characters -> "en" with NO overwrite
        mixed_en = "Refactor parser to handle 中文 filenames properly across all unit tests"
        self.assertEqual(swarm_guard._detect_text_locale(mixed_en), "en")
        res_en = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-v84-a", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-v84-a",
                "cwd": str(self.root),
                "lastUserInput": mixed_en,
            }
        )
        self.assertEqual(res_en, {"decision": "allow"})
        self.assertNotIn("overwrite", res_en)

        # (b) Short Chinese prompt + long fenced English traceback -> "zh-CN" WITH overwrite
        zh_with_tb = (
            "帮我修复这个报错：\n"
            "```python\n"
            "Traceback (most recent call last):\n"
            '  File "src/service/worker_runner.py", line 142, in execute_pipeline\n'
            "    result = dispatcher.dispatch_payload(request_context, retry_limit=3)\n"
            '  File "src/service/dispatcher.py", line 88, in dispatch_payload\n'
            "    raise RuntimeError('unexpected timeout while waiting for lock acquisition')\n"
            "RuntimeError: unexpected timeout while waiting for lock acquisition\n"
            "```"
        )
        self.assertEqual(swarm_guard._detect_text_locale(zh_with_tb), "zh-CN")
        res_tb = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-v84-b", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-v84-b",
                "cwd": str(self.root),
                "lastUserInput": zh_with_tb,
            }
        )
        self.assertEqual(res_tb["decision"], "allow")
        self.assertIn("overwrite", res_tb)
        self.assertEqual(Path(res_tb["overwrite"]["Path"]).resolve(), zh_coord.resolve())

        # (c) Chinese prompt with long snake_case identifier -> "zh-CN" WITH overwrite
        zh_ident = "帮我重构 check_task_done_requirements 里的并发锁"
        self.assertEqual(swarm_guard._detect_text_locale(zh_ident), "zh-CN")
        res_ident = self._run_guard_subproc(
            {
                "toolCall": {"id": "t-v84-c", "name": "read_file", "args": {"Path": str(skill_md)}},
                "conversationId": "conv-v84-c",
                "cwd": str(self.root),
                "lastUserInput": zh_ident,
            }
        )
        self.assertEqual(res_ident["decision"], "allow")
        self.assertIn("overwrite", res_ident)
        self.assertEqual(Path(res_ident["overwrite"]["Path"]).resolve(), zh_coord.resolve())

    def test_leaf_author_explicit_artifact_read_allowlist_frozen_denied_and_out_of_repo_writes(
        self,
    ) -> None:
        repo = self.root / "repo_allowlist"
        art = self.root / "art_allowlist"
        outside_dir = self.root / "outside_dir"
        for d in (
            repo / "src",
            repo / "Archive",
            art / "contracts",
            art / "briefs",
            art / "reviews",
            art / "tmp" / "impl-1",
            art / "archive",
            outside_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "src" / "frozen.py").write_text("CONST = 42\n", encoding="utf-8")
        (repo / "Archive" / "old.py").write_text("legacy = 0\n", encoding="utf-8")
        secret_file = self.root / "secret_vault.txt"
        secret_file.write_text("top secret\n", encoding="utf-8")

        for fname in (
            "PLAN.md",
            "REQUEST.md",
            "PROGRESS.md",
            "HANDOFF.md",
            "DECISIONS.md",
            "CODEBASE_MAP.md",
            "CONTRACTS.md",
        ):
            (art / fname).write_text(f"# {fname}\n", encoding="utf-8")
        (art / "schedule.json").write_text("{}\n", encoding="utf-8")
        (art / "contracts" / "core.md").write_text("# Core Contract\n", encoding="utf-8")
        (art / "briefs" / "T-01.md").write_text("T-01 brief\n", encoding="utf-8")
        (art / "briefs" / "T-02.md").write_text("T-02 brief\n", encoding="utf-8")
        (art / "reviews" / "T-01-r1.md").write_text("T-01 review\n", encoding="utf-8")
        (art / "reviews" / "T-02-r1.md").write_text("T-02 review\n", encoding="utf-8")
        (art / "tmp" / "impl-1" / "note.txt").write_text("own scratch\n", encoding="utf-8")
        (art / "archive" / "old.md").write_text("archived\n", encoding="utf-8")

        rc_init, _, err_init = self.run_cli(
            "init", "--project", "AllowlistApp", "--depth", "1",
            "--repo-dir", str(repo),
            "--frozen-paths", "src/frozen.py",
            "--denied-paths", "Archive",
        )
        self.assertEqual(rc_init, 0, err_init)
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
                "--role", "implementer", "--model", "gemini-3.1-pro-high", "--workspace", "share",
                "--conversation-id", "conv-impl-1", "--artifact-dir", str(art),
                "--deny-read", str(secret_file),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-worker", "--name", "ver-1", "--parent", "coordinator", "--tier", "1",
                "--role", "verifier", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
                "--conversation-id", "conv-ver-1", "--artifact-dir", str(art),
                "--deny-read", str(secret_file),
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Task 1",
                "--owner-worker", "impl-1", "--files", "src/app.py,src/frozen.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Task 2",
                "--owner-worker", "impl-2", "--files", "src/other.py",
            )[0],
            0,
        )

        def make_ev(tool_name: str, tool_args: dict, conv_id: str) -> dict:
            return {
                "toolCall": {"id": "toolu_al", "name": tool_name, "args": tool_args},
                "conversationId": conv_id,
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
            }

        # 1. Leaf author edit_file on --frozen-paths denied; non-frozen scoped file allowed
        res_frozen = self._run_guard_subproc(
            make_ev("edit_file", {"Path": str(repo / "src" / "frozen.py")}, "conv-impl-1")
        )
        self.assertEqual(res_frozen["decision"], "deny")
        self.assertIn("frozen", res_frozen["reason"].lower())
        self.assertEqual(
            self._run_guard_subproc(
                make_ev("edit_file", {"Path": str(repo / "src" / "app.py")}, "conv-impl-1")
            )["decision"],
            "allow",
        )

        # 2. All 7 read/search tools on --denied-paths and --deny-read denied for both author and verifier
        seven_tools = (
            ("read_file", "Path"),
            ("view_file", "AbsolutePath"),
            ("list_dir", "DirectoryPath"),
            ("view_file_outline", "AbsolutePath"),
            ("view_code_item", "AbsolutePath"),
            ("grep_search", "SearchPath"),
            ("find_by_name", "SearchDirectory"),
        )
        for conv_id in ("conv-impl-1", "conv-ver-1"):
            for target_path in (repo / "Archive" / "old.py", secret_file):
                for tool_name, arg_key in seven_tools:
                    res_d = self._run_guard_subproc(
                        make_ev(tool_name, {arg_key: str(target_path)}, conv_id)
                    )
                    self.assertEqual(
                        res_d["decision"],
                        "deny",
                        f"Expected deny for {conv_id} {tool_name} on {target_path}",
                    )

        # 3. Leaf author explicit artifact read allowlist vs denied docs/sibling tasks
        for denied_art_read in (
            art / "PLAN.md",
            art / "REQUEST.md",
            art / "PROGRESS.md",
            art / "HANDOFF.md",
            art / "DECISIONS.md",
            art / "schedule.json",
            art / "archive" / "old.md",
            art / "reviews" / "T-02-r1.md",
            art / "briefs" / "T-02.md",
        ):
            res_da = self._run_guard_subproc(
                make_ev("read_file", {"Path": str(denied_art_read)}, "conv-impl-1")
            )
            self.assertEqual(
                res_da["decision"],
                "deny",
                f"Expected leaf author read deny for {denied_art_read}",
            )

        for allowed_art_read in (
            art / "CODEBASE_MAP.md",
            art / "CONTRACTS.md",
            art / "contracts" / "core.md",
            art / "briefs" / "T-01.md",
            art / "reviews" / "T-01-r1.md",
            art / "tmp" / "impl-1" / "note.txt",
        ):
            res_aa = self._run_guard_subproc(
                make_ev("read_file", {"Path": str(allowed_art_read)}, "conv-impl-1")
            )
            self.assertEqual(
                res_aa["decision"],
                "allow",
                f"Expected leaf author read allow for {allowed_art_read}",
            )

        # 4. Leaf author writing outside both repo_dir and art_write_dirs is denied
        res_out = self._run_guard_subproc(
            make_ev("write_file", {"Path": str(outside_dir / "escape.txt")}, "conv-impl-1")
        )
        self.assertEqual(res_out["decision"], "deny")
        self.assertIn("outside bound repository", res_out["reason"])

    def test_isolated_reviewer_prespawn_without_conv_id_and_mp4_vision_check(self) -> None:
        repo = self.root / "repo_iso_pre"
        art = self.root / "art_iso_pre"
        (repo / "src").mkdir(parents=True)
        (art / "briefs").mkdir(parents=True)
        (art / "reviews").mkdir(parents=True)
        (repo / "src" / "app.py").write_text("val = 1\n", encoding="utf-8")
        (art / "briefs" / "iso-1.md").write_text("Isolated review brief\n", encoding="utf-8")

        img_file = self.root / "shot.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\nSHOT")
        mp4_file = self.root / "demo.mp4"
        mp4_file.write_bytes(b"\x00\x00\x00\x18ftypmp42")

        self.assertEqual(
            self.run_cli("init", "--project", "IsoPrespawn", "--depth", "1", "--repo-dir", str(repo))[0],
            0,
        )
        self.assertEqual(self.run_cli("add-milestone", "--id", "M1", "--title", "Review", "--active")[0], 0)
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Visual check",
                "--owner-worker", "impl-1", "--files", "src/app.py",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Video check",
                "--owner-worker", "impl-2", "--files", "src/video.py",
            )[0],
            0,
        )

        # Stage and pre-register isolated reviewer WITHOUT --conversation-id
        rc_prep, out_prep, err_prep = self.run_cli(
            "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art),
            "--sources", str(img_file), "--worker", "iso-1",
        )
        self.assertEqual(rc_prep, 0, err_prep)
        self.assertFalse(json.loads(out_prep)["registered_session"])

        rc_add, _, err_add = self.run_cli(
            "add-worker", "--name", "iso-1", "--parent", "coordinator", "--tier", "1",
            "--role", "isolated-reviewer", "--model", "gemini-3.1-pro-high", "--workspace", "inherit",
            "--isolated-review", "--artifact-dir", str(art),
        )
        self.assertEqual(rc_add, 0, err_add)

        # swarm add for pre-registered iso-1 is allowed
        res_spawn = self._run_guard_subproc(
            {
                "toolCall": {
                    "id": "toolu_sp",
                    "name": "swarm",
                    "args": {"action": "add", "name": "iso-1", "model": "gemini-3.1-pro-high"},
                },
                "conversationId": "conv-coord",
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
            }
        )
        self.assertEqual(res_spawn["decision"], "allow")

        # Turn-1 @iso-1 transcript without matching conversationId enforces isolated boundaries
        iso_tr = self.root / "iso_1_turn1.jsonl"
        iso_tr.write_text(
            json.dumps(
                {
                    "role": "user",
                    "content": "You have just started. Your assignment (recorded on the board as #10 for @iso-1):\nReview.",
                }
            )
            + "\n",
            encoding="utf-8",
        )

        def make_iso_ev(tool_name: str, tool_args: dict) -> dict:
            return {
                "toolCall": {"id": "toolu_iso1", "name": tool_name, "args": tool_args},
                "conversationId": "conv-turn1-fresh",
                "transcriptPath": str(iso_tr),
                "cwd": str(repo),
                "artifactDirectoryPath": str(art),
            }

        self.assertEqual(
            self._run_guard_subproc(make_iso_ev("read_file", {"Path": str(art / "briefs" / "iso-1.md")}))["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_iso_ev("read_file", {"Path": str(art / "isolated" / "T-01" / "item_01.png")})
            )["decision"],
            "allow",
        )
        self.assertEqual(
            self._run_guard_subproc(make_iso_ev("read_file", {"Path": str(repo / "src" / "app.py")}))["decision"],
            "deny",
        )
        self.assertEqual(
            self._run_guard_subproc(
                make_iso_ev("write_file", {"Path": str(art / "reviews" / "T-01-iso.md")})
            )["decision"],
            "allow",
        )

        # .mp4 artifact rejects a supports_vision=False model in add-worker --isolated-review
        cat_path = self.root / "catalog.json"
        cat_path.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "models": {
                        "text-only-model": v3_catalog_entry(
                            "Text Only", vendor="other", supports_vision=False
                        ),
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        rc_prep2, _, err_prep2 = self.run_cli(
            "prepare-isolated-review", "--task", "T-02", "--artifact-dir", str(art),
            "--sources", str(mp4_file), "--worker", "iso-vid",
        )
        self.assertEqual(rc_prep2, 0, err_prep2)
        rc_novis, _, err_novis = self.run_cli(
            "add-worker", "--name", "iso-vid", "--parent", "coordinator", "--tier", "1",
            "--role", "isolated-reviewer", "--model", "text-only-model", "--workspace", "inherit",
            "--isolated-review", "--artifact-dir", str(art), "--catalog", str(cat_path),
        )
        self.assertNotEqual(rc_novis, 0)
        self.assertIn("supports_vision", err_novis)

    def test_i18n_overwrite_bypasses_ranged_reads_and_plugin_repo_cwd(self) -> None:
        import swarm_guard  # noqa: PLC0415

        skill_root = SCRIPT_DIR.parent
        plugin_root = SCRIPT_DIR.parents[2]
        skill_md = skill_root / "SKILL.md"
        zh_coord = skill_root / "locales" / "zh-CN" / "coordinator.md"
        zh_prompt = "/swarm-teamwork 帮我重构核心模块"

        # Ranged reads (StartLine, EndLine, ByteOffset) return None even in a Chinese session outside plugin root
        for range_args in (
            {"Path": str(skill_md), "StartLine": 1},
            {"Path": str(skill_md), "EndLine": 50},
            {"Path": str(skill_md), "ByteOffset": 0},
            {"Path": str(skill_md), "start_line": 1, "end_line": 20},
        ):
            res_range = swarm_guard._resolve_localized_skill_overwrite(
                {
                    "toolCall": {"name": "read_file", "args": range_args},
                    "cwd": str(self.root),
                    "lastUserInput": zh_prompt,
                }
            )
            self.assertIsNone(res_range, f"Expected None for ranged read {range_args}")

        # Full-file reads when cwd is inside the plugin root return None
        for plugin_cwd in (plugin_root, skill_root, SCRIPT_DIR):
            res_in_plugin = swarm_guard._resolve_localized_skill_overwrite(
                {
                    "toolCall": {"name": "read_file", "args": {"Path": str(skill_md)}},
                    "cwd": str(plugin_cwd),
                    "lastUserInput": zh_prompt,
                }
            )
            self.assertIsNone(res_in_plugin, f"Expected None when cwd is inside plugin root: {plugin_cwd}")

        # Full-file read in a Chinese session outside plugin root still redirects to zh-CN/coordinator.md
        res_full = swarm_guard._resolve_localized_skill_overwrite(
            {
                "toolCall": {"name": "read_file", "args": {"Path": str(skill_md)}},
                "cwd": str(self.root),
                "lastUserInput": zh_prompt,
            }
        )
        self.assertIsNotNone(res_full)
        self.assertEqual(Path(res_full["Path"]).resolve(), zh_coord.resolve())


if __name__ == "__main__":
    unittest.main()
