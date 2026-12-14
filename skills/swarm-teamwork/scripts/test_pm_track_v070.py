#!/usr/bin/env python3
"""Unit tests for v0.7.0 features in scripts/pm_track.py and pm_track_lib."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import unittest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import pm_track  # noqa: E402
import pm_track_lib  # noqa: E402
from test_pm_track import PMTrackTestBase  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial commit")
    return _git(repo, "rev-parse", "HEAD")


class _MockCatalogServer:
    """In-process local HTTP server serving mock OpenRouter and LiteLLM JSON."""

    def __init__(self, routes: dict[str, tuple[int, Any]]) -> None:
        self.routes = routes
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        routes = self.routes

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                status, payload = routes.get(self.path, (404, {"error": "not found"}))
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                _ = (format, args)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{port}"

    def __exit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()


class TestPMTrackV070(PMTrackTestBase):
    """Comprehensive tests for Stage S2-B v0.7.0 ledger capabilities."""

    def test_cross_wave_milestone_reopen_and_activate_reopen(self) -> None:
        self.init_default(depth=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Wave 1", "--active")
        self.run_cli("add-milestone", "--id", "M2", "--title", "Wave 2", "--active")
        self.run_cli("add-milestone", "--id", "M3", "--title", "Dropped Wave")

        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Base API",
            "--owner-worker", "impl-1", "--files", "src/api.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M2", "--title", "Consumer",
            "--owner-worker", "impl-2", "--files", "src/consumer.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M3", "--title", "Dropped Task",
            "--owner-worker", "impl-3", "--files", "src/drop.py",
        )

        self.complete_task("T-01")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M1", "--seq", "5")[0], 0)
        self.complete_task("T-02")
        self.assertEqual(self.run_cli("close-milestone", "--id", "M2", "--seq", "10")[0], 0)
        self.assertEqual(
            self.run_cli("drop-milestone", "--id", "M3", "--reason", "out of scope")[0], 0
        )

        # Plain activate-milestone without --reopen still rejects closed and dropped milestones
        self.assertNotEqual(self.run_cli("activate-milestone", "--id", "M1")[0], 0)
        self.assertNotEqual(self.run_cli("activate-milestone", "--id", "M3")[0], 0)

        # Reopening T-01 with --cascade auto-reopens both closed M1 and M2
        rc, _, err = self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "in_progress",
            "--reopen", "--cascade", "--reason", "fix schema bug",
        )
        self.assertEqual(rc, 0, err)
        state = self.load_state()
        for mid in ("M1", "M2"):
            self.assertEqual(state["milestones"][mid]["status"], "active")
            self.assertTrue(state["milestones"][mid]["active"])
            self.assertEqual(state["milestones"][mid]["reopened_reason"], "fix schema bug")
            self.assertTrue(state["milestones"][mid]["reopened_at"])
        self.assertIn("reopened milestone(s): M1, M2", state["replan_log"][-1]["detail"])

        # Reopen rejection on task inside a dropped milestone (simulate done task in dropped M3)
        state["tasks"]["T-03"]["status"] = "done"
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")
        rc_drop, _, err_drop = self.run_cli(
            "set-task-status", "--id", "T-03", "--status", "todo",
            "--reopen", "--reason", "revive",
        )
        self.assertNotEqual(rc_drop, 0)
        self.assertIn("activate-milestone --id M3 --reopen --reason", err_drop)

        # Restore cancelled status on T-03 and verify activate-milestone --reopen rules
        state["tasks"]["T-03"]["status"] = "cancelled"
        self.state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

        # --reopen requires explicit --reason and rejects already-open milestones
        self.assertNotEqual(self.run_cli("activate-milestone", "--id", "M3", "--reopen")[0], 0)
        self.assertNotEqual(
            self.run_cli("activate-milestone", "--id", "M1", "--reopen", "--reason", "noop")[0], 0
        )

        rc_rm, _, err_rm = self.run_cli(
            "activate-milestone", "--id", "M3", "--reopen", "--reason", "restored by user"
        )
        self.assertEqual(rc_rm, 0, err_rm)
        state2 = self.load_state()
        m3 = state2["milestones"]["M3"]
        self.assertEqual(m3["status"], "active")
        self.assertTrue(m3["active"])
        self.assertNotIn("dropped_reason", m3)
        self.assertEqual(m3["reopened_reason"], "restored by user")
        self.assertEqual(state2["tasks"]["T-03"]["status"], "cancelled")
        self.assertEqual(state2["replan_log"][-1]["action"], "reopen-milestone")

    @unittest.skipIf(shutil.which("git") is None, "git executable required")
    def test_merge_queue_base_commit_check(self) -> None:
        repo = self.root / "repo"
        sha0 = _init_git_repo(repo)
        self.assertEqual(
            self.run_cli(
                "init", "--project", "MergeQ", "--depth", "1", "--repo-dir", str(repo)
            )[0],
            0,
        )
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Same HEAD",
            "--owner-worker", "impl-1", "--files", "a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "One Commit",
            "--owner-worker", "impl-2", "--files", "b.py",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Stale Trunk",
            "--owner-worker", "impl-3", "--files", "c.py",
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        # T-01: verified on sha0, completed on sha0 -> passes
        rc, out, err = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir)
        )
        self.assertEqual(rc, 0, err)
        rec = json.loads(out)
        self.assertEqual(rec["tested_base_commit"], sha0)
        self.assertIsInstance(rec["duration_sec"], float)
        self.assertEqual(
            self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")[0], 0
        )

        # T-02: verified on sha0, then task commits sha1, completed with --commit sha1 -> HEAD^ == sha0 passes
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir)
            )[0],
            0,
        )
        (repo / "b.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", "b.py")
        _git(repo, "commit", "-m", "task T-02")
        sha1 = _git(repo, "rev-parse", "HEAD")
        rc2, _, err2 = self.run_cli(
            "complete-task", "--id", "T-02", "--reviewer", "ver-1", "--commit", sha1
        )
        self.assertEqual(rc2, 0, err2)

        # T-03: verified on sha1, then an intervening commit advances trunk to sha2 -> rejected
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-03", "--cmd", pass_cmd, "--log-dir", str(self.log_dir)
            )[0],
            0,
        )
        (repo / "other.txt").write_text("trunk move\n", encoding="utf-8")
        _git(repo, "add", "other.txt")
        _git(repo, "commit", "-m", "intervening trunk commit")
        (repo / "c.py").write_text("y = 2\n", encoding="utf-8")
        _git(repo, "add", "c.py")
        _git(repo, "commit", "-m", "task T-03")
        sha3 = _git(repo, "rev-parse", "HEAD")

        rc_stale, _, err_stale = self.run_cli(
            "complete-task", "--id", "T-03", "--reviewer", "ver-1", "--commit", sha3
        )
        self.assertNotEqual(rc_stale, 0)
        self.assertIn("tested_base_commit", err_stale)

        # --allow-stale-base requires non-empty --reason
        self.assertNotEqual(
            self.run_cli(
                "complete-task", "--id", "T-03", "--reviewer", "ver-1",
                "--commit", sha3, "--allow-stale-base",
            )[0],
            0,
        )
        rc_ovr, _, err_ovr = self.run_cli(
            "complete-task", "--id", "T-03", "--reviewer", "ver-1", "--commit", sha3,
            "--allow-stale-base", "--reason", "unrelated doc commit on trunk",
        )
        self.assertEqual(rc_ovr, 0, err_ovr)
        self.assertEqual(self.load_state()["replan_log"][-1]["action"], "stale-base-override")

    def test_competitive_spike_groups_and_single_winner(self) -> None:
        self.init_default(depth=1, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Spike", "--active")
        self.run_cli(
            "add-worker", "--name", "spike-a", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-a", "--workspace", "inherit",
        )
        self.run_cli(
            "add-worker", "--name", "spike-b", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "model-b", "--workspace", "inherit",
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Approach A",
                "--owner-worker", "spike-a", "--files", "src/solver.py",
                "--kind", "spike", "--competitive-group", "grp-solver",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Approach B",
                "--owner-worker", "spike-b", "--files", "src/solver.py",
                "--kind", "spike", "--competitive-group", "grp-solver",
            )[0],
            0,
        )

        # Shared ownership inside one competitive group passes validate and update-task
        self.assertEqual(self.run_cli("validate")[0], 0)
        self.assertEqual(
            self.run_cli(
                "update-task", "--id", "T-02", "--files", "src/solver.py,src/helper.py",
                "--kind", "spike", "--competitive-group", "grp-solver",
            )[0],
            0,
        )

        # Moving both to in_progress is allowed, but warns because both use workspace: inherit
        self.assertEqual(
            self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0], 0
        )
        rc_b, _, err_b = self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")
        self.assertEqual(rc_b, 0)
        self.assertIn("WARNING:", err_b)
        self.assertIn("grp-solver", err_b)

        # T-01 wins; T-02 is blocked from becoming done via complete-task or set-task-status
        self.complete_task("T-01", reviewer="ver-1")
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli("run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))[0],
            0,
        )
        rc_c2, _, err_c2 = self.run_cli("complete-task", "--id", "T-02", "--reviewer", "ver-1")
        self.assertNotEqual(rc_c2, 0)
        self.assertIn("grp-solver", err_c2)

        self.assertEqual(
            self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-1", "--result", "pass")[0],
            0,
        )
        rc_s2, _, err_s2 = self.run_cli("set-task-status", "--id", "T-02", "--status", "done")
        self.assertNotEqual(rc_s2, 0)
        self.assertIn("grp-solver", err_s2)

        # Tampered schedule with two done tasks in one competitive group fails validate
        tampered = self.load_state()
        tampered["tasks"]["T-02"]["status"] = "done"
        self.state_file.write_text(json.dumps(tampered, indent=2), encoding="utf-8")
        rc_v, _, err_v = self.run_cli("validate")
        self.assertNotEqual(rc_v, 0)
        self.assertIn("[competitive]", err_v)

    def test_metric_baselines_and_bugfix_repro_checks(self) -> None:
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Perf and Fixes", "--active")
        self.assertEqual(
            self.run_cli("set-metric", "--name", "fps", "--op", "min", "--target", "60", "--unit", "fps")[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-metric", "--name", "mem_mb", "--op", "max", "--target", "512", "--unit", "MB")[0],
            0,
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Fix crash",
            "--owner-worker", "impl-1", "--files", "src/crash.py", "--kind", "bugfix",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Fix typo bug",
            "--owner-worker", "impl-2", "--files", "src/typo.py", "--kind", "bugfix",
        )

        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        fail_cmd = f'"{sys.executable}" -B -c "import sys; print(\'repro fail\'); sys.exit(1)"'

        # Metric regression forces exit 1 even when shell command exits 0
        rc_reg, out_reg, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--metrics", "fps=55,mem_mb=400",
        )
        self.assertEqual(rc_reg, 1)
        reg_rec = json.loads(out_reg)
        self.assertFalse(reg_rec["metric_check_passed"])
        log_text = Path(reg_rec["log_path"]).read_text(encoding="utf-8")
        self.assertIn("[pm_track --metrics] FAILED", log_text)

        # Bugfix T-01 without --repro-fail cannot be completed even after passing verification
        rc_ok, out_ok, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", pass_cmd,
            "--log-dir", str(self.log_dir), "--metrics", '{"fps": 62.5, "mem_mb": 480}',
        )
        self.assertEqual(rc_ok, 0)
        self.assertTrue(json.loads(out_ok)["metric_check_passed"])
        rc_blk, _, err_blk = self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-1")
        self.assertNotEqual(rc_blk, 0)
        self.assertIn("--repro-fail", err_blk)

        # Record failing reproduction run, then passing adversarial run -> completion succeeds
        rc_rep, out_rep, _ = self.run_cli(
            "run-verify", "--task", "T-01", "--cmd", fail_cmd,
            "--log-dir", str(self.log_dir), "--repro-fail",
        )
        self.assertEqual(rc_rep, 1)
        self.assertTrue(json.loads(out_rep)["repro_fail"])
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-01", "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--metrics", "fps=65,mem_mb=450",
                "--adversarial", "--probe-kind", "boundary",
            )[0],
            0,
        )
        # Complete-task --metrics rejects regression
        self.assertNotEqual(
            self.run_cli(
                "complete-task", "--id", "T-01", "--reviewer", "ver-1", "--metrics", "fps=50"
            )[0],
            0,
        )
        rc_done, _, err_done = self.run_cli(
            "complete-task", "--id", "T-01", "--reviewer", "ver-1", "--metrics", "fps=65"
        )
        self.assertEqual(rc_done, 0, err_done)

        # T-02 uses --repro-checked escape hatch together with adversarial proof
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", "T-02", "--cmd", pass_cmd, "--log-dir", str(self.log_dir),
                "--adversarial", "--probe-kind", "boundary",
            )[0],
            0,
        )
        rc_t2, _, err_t2 = self.run_cli(
            "complete-task", "--id", "T-02", "--reviewer", "ver-1", "--repro-checked"
        )
        self.assertEqual(rc_t2, 0, err_t2)

        # Clear metric removes it from schedule.json
        self.assertEqual(self.run_cli("set-metric", "--name", "mem_mb", "--clear")[0], 0)
        self.assertNotIn("mem_mb", self.load_state()["metrics"])

    def test_dead_end_handoff_and_gc_core_files(self) -> None:
        repo = self.root / "handoff_repo"
        head_sha = _init_git_repo(repo) if shutil.which("git") else None
        init_args = ["init", "--project", "HandoffApp", "--depth", "1"]
        if head_sha:
            init_args.extend(["--repo-dir", str(repo)])
        self.assertEqual(self.run_cli(*init_args)[0], 0)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Active Wave", "--active")
        self.run_cli("add-milestone", "--id", "M0", "--title", "Old Wave")
        self.run_cli(
            "add-worker", "--name", "impl-s", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "small-fast", "--workspace", "share",
        )
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Root blocker",
            "--owner-worker", "impl-s", "--files", "a.py",
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Leaf 1",
            "--owner-worker", "impl-s", "--files", "b.py", "--deps", "T-01",
        )
        self.run_cli(
            "add-task", "--id", "T-03", "--milestone", "M1", "--title", "Leaf 2",
            "--owner-worker", "impl-s", "--files", "c.py", "--deps", "T-02",
        )
        self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")
        self.assertEqual(
            self.run_cli(
                "add-issue", "--id", "DE-01", "--kind", "dead_end",
                "--title", "Do not use naive O(n^2) sweep", "--owner", "impl-s", "--scope", "solver",
            )[0],
            0,
        )
        self.run_cli("vendor-cooldown", "--vendor", "anthropic", "--until", "2h", "--reason", "limit")
        self.run_cli(
            "check-quota", "--models-json",
            json.dumps([{"id": "gpt-5", "remaining_pct": 15, "resets": "1h"}]),
        )

        handoff_path = self.root / "HANDOFF.md"
        rc_h, _, err_h = self.run_cli("handoff", "--out", str(handoff_path))
        self.assertEqual(rc_h, 0, err_h)
        h_text = handoff_path.read_text(encoding="utf-8")
        if head_sha:
            self.assertIn(head_sha, h_text)
        self.assertIn("`T-01`", h_text)
        self.assertIn("### Scope: solver", h_text)
        self.assertIn("Do not use naive O(n^2) sweep", h_text)
        self.assertIn("`anthropic`", h_text)
        self.assertIn("15%", h_text)
        self.assertIn("`impl-s`", h_text)
        self.assertIn("validate", h_text)
        self.assertNotIn("\x21", h_text)
        self.assertNotIn("\u2014", h_text)

        # Verify GC_CORE_FILES protects CODEBASE_MAP.md and HANDOFF.md
        self.assertIn("codebase_map.md", pm_track_lib.GC_CORE_FILES)
        self.assertIn("handoff.md", pm_track_lib.GC_CORE_FILES)
        self.assertEqual(self.run_cli("close-milestone", "--id", "M0", "--seq", "2")[0], 0)
        art_dir = self.root / "art"
        art_dir.mkdir()
        (art_dir / "CODEBASE_MAP.md").write_text("# M0 map\n", encoding="utf-8")
        (art_dir / "HANDOFF.md").write_text("# M0 handoff\n", encoding="utf-8")
        (art_dir / "M0-report.md").write_text("# M0 report\n", encoding="utf-8")
        rc_gc, _, err_gc = self.run_cli(
            "gc", "--artifact-dir", str(art_dir), "--archive-closed-milestones"
        )
        self.assertEqual(rc_gc, 0, err_gc)
        self.assertTrue((art_dir / "CODEBASE_MAP.md").exists())
        self.assertTrue((art_dir / "HANDOFF.md").exists())
        self.assertFalse((art_dir / "M0-report.md").exists())

    def test_sync_models_openrouter_litellm_and_offline(self) -> None:
        now = datetime.now(timezone.utc)
        fresh_iso = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        stale_iso = (now - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
        catalog_path = self.root / "model-catalog.json"
        default_dims = {
            "planning_and_precision": "unknown",
            "agentic_coding": "unknown",
            "critique_discipline": "unknown",
        }
        catalog_path.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "models": {
                        "locked-model": {
                            "vendor": "openai",
                            "user_confirmed": True,
                            "pricing_note": "custom",
                            "supports_vision": True,
                            "dimensions": dict(default_dims),
                            "synced_at": stale_iso,
                        },
                        "fresh-model": {
                            "vendor": "google",
                            "pricing_note": "fresh",
                            "supports_vision": True,
                            "dimensions": dict(default_dims),
                            "synced_at": fresh_iso,
                        },
                        "Claude Sonnet 5.5": {
                            "vendor": "anthropic",
                            "supports_vision": True,
                            "synced_at": stale_iso,
                            "dimensions": {
                                **default_dims,
                                "critique_discipline": "strong",
                            },
                        },
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        openrouter_payload = {
            "data": [
                {
                    "id": "google/gemini-4-carbon",
                    "name": "Gemini 4 Carbon",
                    "context_length": 1000000,
                    "pricing": {"prompt": "0.000002", "completion": "0.000010"},
                    "architecture": {"input_modalities": ["text", "image"]},
                },
                {
                    "id": "anthropic/claude-sonnet-5.5",
                    "name": "Claude Sonnet 5.5",
                    "context_length": 200000,
                    "pricing": {"prompt": "0.000003", "completion": "0.000015"},
                    "architecture": {"modality": "text+image->text"},
                },
            ]
        }
        litellm_payload = {
            "deepseek/deepseek-reasoner": {
                "litellm_provider": "deepseek",
                "max_input_tokens": 128000,
                "input_cost_per_token": 0.0000005,
                "output_cost_per_token": 0.000002,
                "supports_vision": False,
            }
        }
        models_input = json.dumps(
            [
                "locked-model",
                "fresh-model",
                "orchestrator-auto",
                "Gemini 4 Carbon-high",
                "Claude Sonnet 5.5",
                "deepseek-reasoner-medium",
                "unknown-custom-99",
            ]
        )

        with _MockCatalogServer(
            {"/or": (200, openrouter_payload), "/ll": (200, litellm_payload)}
        ) as base_url:
            rc, out, err = self.run_cli(
                "sync-models", "--models-json", models_input,
                "--catalog", str(catalog_path),
                "--api-url", f"{base_url}/or",
                "--litellm-url", f"{base_url}/ll",
            )
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertIn("locked-model", res["skipped_user_confirmed"])
        self.assertIn("fresh-model", res["skipped_fresh"])
        self.assertIn("orchestrator-auto", res["composite"])
        self.assertIn("unknown-custom-99", res["unmatched"])

        saved = json.loads(catalog_path.read_text(encoding="utf-8"))["models"]
        self.assertEqual(saved["locked-model"]["pricing_note"], "custom")
        self.assertEqual(saved["fresh-model"]["pricing_note"], "fresh")
        self.assertEqual(saved["orchestrator-auto"]["vendor"], "composite")
        self.assertEqual(saved["Gemini 4 Carbon-high"]["vendor"], "google")
        self.assertEqual(saved["Gemini 4 Carbon-high"]["context_window"], 1000000)
        self.assertTrue(saved["Gemini 4 Carbon-high"]["supports_vision"])
        self.assertNotIn("cost_tier", saved["Gemini 4 Carbon-high"])
        self.assertIn("$2.00/$10.00", saved["Gemini 4 Carbon-high"]["pricing_note"])
        self.assertEqual(saved["Gemini 4 Carbon-high"]["dimensions"]["agentic_coding"], "unknown")
        # Verified dimension preserved on stale update
        self.assertEqual(saved["Claude Sonnet 5.5"]["dimensions"]["critique_discipline"], "strong")
        self.assertEqual(saved["Claude Sonnet 5.5"]["dimensions"]["agentic_coding"], "unknown")
        # LiteLLM fallback matched deepseek-reasoner-medium
        self.assertEqual(saved["deepseek-reasoner-medium"]["vendor"], "deepseek")
        self.assertNotIn("cost_tier", saved["deepseek-reasoner-medium"])
        self.assertIn("$0.50/$2.00", saved["deepseek-reasoner-medium"]["pricing_note"])
        self.assertFalse(saved["deepseek-reasoner-medium"]["supports_vision"])

        # Offline mode works without network
        offline_cat = self.root / "offline-catalog.json"
        rc_off, out_off, err_off = self.run_cli(
            "sync-models", "--models-json", json.dumps(["gpt-5-high", "orchestrator-v2"]),
            "--catalog", str(offline_cat), "--offline",
        )
        self.assertEqual(rc_off, 0, err_off)
        off_res = json.loads(out_off)
        self.assertEqual(off_res["sources_used"], [])
        off_models = json.loads(offline_cat.read_text(encoding="utf-8"))["models"]
        self.assertEqual(off_models["gpt-5-high"]["vendor"], "openai")
        self.assertEqual(off_models["gpt-5-high"]["sync_source"], "offline")
        self.assertEqual(off_models["orchestrator-v2"]["vendor"], "composite")

    def test_dimensions_vision_reuse_low_quota_model_stats_and_render(self) -> None:
        self.init_default(depth=2, wip_author=3, wip_review=2)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")

        catalog_path = self.root / "model-catalog.json"
        catalog_path.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "models": {
                        "no-vision-weak": {
                            "vendor": "openai",
                            "supports_vision": False,
                            "dimensions": {
                                "planning_and_precision": "weak",
                                "agentic_coding": "standard",
                                "critique_discipline": "weak",
                            },
                        },
                        "deep-strong": {
                            "vendor": "anthropic",
                            "reasoning_variant": "high",
                            "supports_vision": True,
                            "dimensions": {
                                "planning_and_precision": "strong",
                                "agentic_coding": "strong",
                                "critique_discipline": "strong",
                            },
                        },
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        loaded_cat = pm_track_lib.load_local_catalog_models(catalog_path, strict=True)
        strong_dims = pm_track_lib.resolve_model_dimensions("deep-strong", loaded_cat)
        self.assertEqual(strong_dims["planning_and_precision"], "strong")
        self.assertEqual(strong_dims["agentic_coding"], "strong")
        self.assertEqual(strong_dims["critique_discipline"], "strong")
        self.assertTrue(strong_dims["supports_vision"])

        # Visual isolated review rejects supports_vision=False model
        art_dir = self.root / "iso_art"
        (art_dir / "briefs").mkdir(parents=True)
        img_file = self.root / "chart.png"
        img_file.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Plot",
            "--owner-worker", "impl-1", "--files", "plot.py",
        )
        self.assertEqual(
            self.run_cli(
                "prepare-isolated-review", "--task", "T-01", "--artifact-dir", str(art_dir),
                "--sources", str(img_file),
            )[0],
            0,
        )
        rc_vis, _, err_vis = self.run_cli(
            "add-worker", "--name", "rev-vis", "--parent", "coordinator", "--tier", "1",
            "--role", "isolated-reviewer", "--model", "no-vision-weak", "--workspace", "inherit",
            "--isolated-review", "--conversation-id", "conv-vis", "--catalog", str(catalog_path),
        )
        self.assertNotEqual(rc_vis, 0)
        self.assertIn("supports_vision", err_vis)

        # Role warnings for weak verifier and weak wave lead
        rc_v, _, err_v = self.run_cli(
            "add-worker", "--name", "ver-weak", "--parent", "coordinator", "--tier", "1",
            "--role", "verifier", "--model", "no-vision-weak", "--workspace", "inherit",
            "--catalog", str(catalog_path),
        )
        self.assertEqual(rc_v, 0)
        self.assertIn("WARNING:", err_v)
        self.assertIn("critique_discipline", err_v)

        rc_l, _, err_l = self.run_cli(
            "add-worker", "--name", "lead-weak", "--parent", "coordinator", "--tier", "1",
            "--role", "wave-lead", "--model", "no-vision-weak", "--workspace", "inherit",
            "--catalog", str(catalog_path),
        )
        self.assertEqual(rc_l, 0)
        self.assertIn("WARNING:", err_l)
        self.assertIn("planning_and_precision", err_l)

        # Switch model updates model without writing obsolete recall_tier
        self.assertEqual(
            self.run_cli(
                "switch-model", "--name", "lead-weak", "--model", "deep-strong",
                "--reason", "upgrade", "--catalog", str(catalog_path),
            )[0],
            0,
        )
        self.assertEqual(self.load_state()["workers"]["lead-weak"]["model"], "deep-strong")
        self.assertNotIn("recall_tier", self.load_state()["workers"]["lead-weak"])

        # Worker reuse warning + monitor exemption + low-quota fan-out warning
        self.run_cli(
            "add-worker", "--name", "impl-1", "--parent", "coordinator", "--tier", "1",
            "--role", "implementer", "--model", "no-vision-weak", "--workspace", "share",
            "--catalog", str(catalog_path),
        )
        self.run_cli(
            "add-worker", "--name", "monitor", "--parent", "coordinator", "--tier", "1",
            "--role", "monitor", "--model", "no-vision-weak", "--workspace", "inherit",
            "--catalog", str(catalog_path),
        )
        self.run_cli(
            "add-task", "--id", "T-02", "--milestone", "M1", "--title", "Second task",
            "--owner-worker", "impl-1", "--files", "mod2.py",
        )
        self.run_cli(
            "check-quota", "--models-json",
            json.dumps([{"id": "gpt-5", "vendor": "openai", "remaining_pct": 12, "resets": "1h"}]),
        )
        self.assertEqual(self.run_cli("set-task-status", "--id", "T-01", "--status", "in_progress")[0], 0)
        rc_q, _, err_q = self.run_cli("set-task-status", "--id", "T-02", "--status", "in_progress")
        self.assertEqual(rc_q, 0)
        self.assertIn("below concurrent reserve", err_q)
        self.assertIn("12% < 3 slots * 5% = 15%", err_q)

        # Validate warns on impl-1 reuse (tasks_handled=2) but stays exit 0 and exempts monitor
        rc_val, _, err_val = self.run_cli("validate")
        self.assertEqual(rc_val, 0)
        self.assertIn("[worker-reuse] Active worker 'impl-1'", err_val)
        self.assertNotIn("Active worker 'monitor'", err_val)

        # Extended model-stats (first vs reused, scope_violations, escaped_regressions; no by_complexity)
        self.run_cli("record-review", "--task", "T-02", "--reviewer", "ver-weak", "--result", "fail")
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.run_cli("run-verify", "--task", "T-01", "--cmd", pass_cmd, "--log-dir", str(self.log_dir))
        self.run_cli("complete-task", "--id", "T-01", "--reviewer", "ver-weak", "--seq", "40")
        self.run_cli(
            "set-task-status", "--id", "T-01", "--status", "in_progress",
            "--reopen", "--reason", "escaped bug",
        )
        st_data = self.load_state()
        st_data["tasks"]["T-01"]["verifications"].append(
            {
                "label": "scope", "cmd": "check", "exit_code": 1, "log_path": "x.log",
                "log_sha256": "abc", "timestamp": "2026-01-01T00:00:00Z",
                "owner_model": "no-vision-weak", "file_check_passed": False,
            }
        )
        self.state_file.write_text(json.dumps(st_data, indent=2), encoding="utf-8")

        rc_ms, out_ms, err_ms = self.run_cli("model-stats", "--catalog", str(catalog_path))
        self.assertEqual(rc_ms, 0, err_ms)
        ms_entry = json.loads(out_ms)["models"]["no-vision-weak"]
        self.assertNotIn("by_complexity", ms_entry)
        self.assertEqual(ms_entry["escaped_regressions"], 1)
        self.assertEqual(ms_entry["scope_violations"], 1)
        self.assertEqual(ms_entry["first_task_runs"], 1)
        self.assertEqual(ms_entry["reused_task_runs"], 1)
        self.assertEqual(ms_entry["reused_task_rejections"], 1)

        # Render physical PROGRESS.md with observable worker reuse columns
        self.run_cli("set-metric", "--name", "fps", "--op", "min", "--target", "60", "--unit", "fps")
        self.run_cli(
            "add-issue", "--id", "DE-1", "--kind", "dead_end",
            "--title", "Avoid bad cache", "--owner", "impl-1", "--scope", "cache",
        )
        rc_r, _, err_r = self.run_cli("render", "--out", str(self.progress_file))
        self.assertEqual(rc_r, 0, err_r)
        md = self.progress_file.read_text(encoding="utf-8")
        self.assertIn("Highest-blocking bottleneck tasks:", md)
        self.assertIn(
            "| Task | Milestone | Kind | Status | Owner | Blocks | Depth | Last Verify (s) | Rejections | Dependencies |",
            md,
        )
        self.assertIn("Tasks Handled", md)
        self.assertIn("Reused After Rejection", md)
        self.assertIn("Transcript (KB)", md)
        self.assertIn("### Disproved Dead Ends", md)
        self.assertIn("### Metric Baselines", md)
        self.assertNotIn("Critical Path Duration (PERT)", md)
        self.assertNotIn("\x21", md)
        self.assertNotIn("\u2014", md)

    def test_public_exports_and_37_cli_subcommands(self) -> None:
        required_v3 = {
            "SCHEMA_VERSION",
            "VALID_TASK_KINDS",
            "VALID_PROBE_KINDS",
            "VALID_METRIC_OPS",
            "VALID_REQ_KINDS",
            "VALID_REQ_STATUSES",
            "VALID_SOURCE_TIERS",
            "VALID_DIMENSION_TIERS",
            "resolve_model_dimensions",
            "compute_worker_reuse_facts",
            "find_worker_reuse_warnings",
            "compute_dag_blocking",
            "compute_file_sha256",
            "compute_req_impact",
            "detect_vacuous_probe_output",
            "emit_jit_hints",
            "extract_url_host",
            "host_matches_blocked",
            "get_anchor_mirror_path",
            "write_anchor_mirror",
            "analyze_code_structure",
            "run_code_structure_check",
            "cmd_check_code",
            "cmd_check_schema",
            "cmd_verify_hooks",
            "check_schedule_schema",
            "check_catalog_schema",
            "check_artifact_dir_schema",
            "cmd_lock_request",
            "cmd_add_req",
            "cmd_update_req",
            "cmd_confirm_intent",
            "cmd_add_source",
            "cmd_apply_plan",
            "cmd_cancel_task",
            "cmd_record_review",
            "cmd_resolve_challenge",
            "cmd_add_issue",
            "cmd_close_issue",
            "cmd_set_metric",
            "cmd_handoff",
            "cmd_sync_models",
        }
        exported = set(pm_track_lib.__all__)
        self.assertEqual(pm_track_lib.SCHEMA_VERSION, 3)
        self.assertEqual(pm_track_lib.VALID_REQ_KINDS, ("must", "optional", "wont"))
        self.assertEqual(pm_track_lib.VALID_MILESTONE_STATUSES, ("planned", "active", "closed", "dropped"))
        self.assertIn("fault", pm_track_lib.VALID_PROBE_KINDS)
        self.assertTrue(required_v3.issubset(exported), f"Missing exports: {required_v3 - exported}")
        for removed_name in (
            "compute_pert",
            "compute_cpm",
            "run_codebase_hygiene_check",
            "cmd_check_hygiene",
            "cmd_record_signoff",
            "cmd_supersede_task",
            "cmd_add_raid",
            "cmd_close_raid",
            "resolve_worker_model",
            "commands",
            "VALID_COMPLEXITIES",
            "VALID_COST_TIERS",
            "VALID_ISSUE_SEVERITIES",
            "VALID_WAVES",
            "VALID_RECALL_TIERS",
            "RECALL_ROTATION_BUDGETS",
            "COMPLEXITY_LOAD_WEIGHTS",
            "compute_worker_staleness",
            "compute_req_change_cost",
            "cmd_set_profile",
            "cmd_set_seq",
            "DEFAULT_MAX_SOURCE_LINES",
            "DEFAULT_MAX_TEST_LINES",
        ):
            self.assertNotIn(removed_name, exported)
            self.assertFalse(hasattr(pm_track_lib, removed_name))

        parser = pm_track.build_parser()
        subparsers_actions = [
            act for act in parser._actions if act.dest == "command" and hasattr(act, "choices")
        ]
        self.assertEqual(len(subparsers_actions), 1)
        subcommands = set(subparsers_actions[0].choices.keys())
        expected_37 = {
            "init", "apply-plan", "check-schema", "verify-hooks", "lock-request", "add-req",
            "update-req", "confirm-intent", "add-source", "add-milestone",
            "activate-milestone", "close-milestone", "drop-milestone",
            "add-task", "update-task", "cancel-task",
            "set-task-status", "run-verify", "record-review", "resolve-challenge", "complete-task",
            "add-worker", "switch-model", "kill-worker", "vendor-cooldown",
            "check-quota", "prepare-isolated-review", "add-issue",
            "close-issue", "set-metric", "check-code", "validate",
            "render", "handoff", "gc", "model-stats", "sync-models",
        }
        self.assertEqual(len(subcommands), 37)
        self.assertEqual(subcommands, expected_37)

    def test_check_schema_v3_valid_and_v1_v2_conflict_detection(self) -> None:
        # 1. Valid schema_version 3 schedule, catalog, and clean artifact dir pass with exit 0
        self.init_default(depth=1)
        self.run_cli("add-milestone", "--id", "M1", "--title", "Core", "--active")
        self.run_cli(
            "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Build",
            "--owner-worker", "impl-1", "--files", "src/app.py",
        )
        v3_catalog = self.root / "v3-catalog.json"
        v3_catalog.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "models": {
                        "model-a": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "dimensions": {
                                "planning_and_precision": "strong",
                                "agentic_coding": "strong",
                                "critique_discipline": "standard",
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        clean_art = self.root / "clean_art"
        (clean_art / "briefs").mkdir(parents=True)
        (clean_art / "briefs" / "T-01.md").write_text(
            "Follow implementer-guide.md for edits.\n", encoding="utf-8"
        )
        self.assertEqual(
            self.run_cli("render", "--out", str(clean_art / "PROGRESS.md"))[0], 0
        )

        rc_ok, out_ok, err_ok = self.run_cli(
            "check-schema", "--catalog", str(v3_catalog), "--artifact-dir", str(clean_art)
        )
        self.assertEqual(rc_ok, 0, err_ok)
        self.assertIn("schema_version 3 check passed", out_ok)

        # 2. check-schema --catalog <v3-catalog.json> works cleanly when no schedule.json exists in cwd
        empty_cwd = self.root / "no_sched_cwd"
        empty_cwd.mkdir()
        proc_cat_only = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                "check-schema", "--catalog", str(v3_catalog),
            ],
            cwd=str(empty_cwd),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_cat_only.returncode, 0, proc_cat_only.stderr)
        self.assertIn("schema_version 3 check passed", proc_cat_only.stdout)

        # 3. Conflicting v1 schedule.json reports every obsolete key
        v1_sched = self.root / "v1_schedule.json"
        v1_sched.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "project": "OldApp",
                    "profile": "Focused",
                    "depth": 1,
                    "wip_author": 3,
                    "wip_review": 2,
                    "integrity_mode": "development",
                    "last_milestone_seq": 0,
                    "milestones": {},
                    "raid": {},
                    "burnup_history": [],
                    "hygiene_rules": {},
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "tasks": {
                        "T-01": {
                            "id": "T-01",
                            "status": "superseded",
                            "optimistic": 1,
                            "verifications": [{"after_signoff_count": 0}],
                            "signoffs": [{"verifier": "v1", "verdict": "pass"}],
                        }
                    },
                    "workers": {
                        "impl-1": {
                            "name": "impl-1",
                            "context_tier": "shallow_recall",
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        proc_s1 = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                "check-schema", "-f", str(v1_sched),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_s1.returncode, 1)
        for token in (
            "schema_version is 1",
            "'profile'",
            "'raid'",
            "'burnup_history'",
            "'hygiene_rules'",
            "tasks.T-01.optimistic",
            "tasks.T-01.signoffs",
            "after_signoff_count",
            "workers.impl-1.context_tier",
            "Target schema_version 3 structure:",
        ):
            self.assertIn(token, proc_s1.stderr)

        # 4. Conflicting v2 schedule.json reports obsolete v2 keys cleanly
        v2_sched = self.root / "v2_schedule.json"
        v2_sched.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "project": "V2App",
                    "profile": "adaptive",
                    "depth": 1,
                    "wip_limits": {"author": 3, "review": 2},
                    "integrity_mode": "development",
                    "last_milestone_seq": 0,
                    "milestones": {},
                    "issues": {},
                    "metrics": {},
                    "completion_history": [],
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "request_anchor": {
                        "locked": False,
                        "cumulative_rework_load": 2,
                        "peak_done_load": 6,
                    },
                    "requirements": {},
                    "sources": {},
                    "tasks": {
                        "T-01": {
                            "id": "T-01",
                            "complexity": "hard",
                        }
                    },
                    "workers": {
                        "impl-1": {
                            "name": "impl-1",
                            "recall_tier": "deep",
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        proc_s2 = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                "check-schema", "-f", str(v2_sched),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_s2.returncode, 1)
        for token in (
            "schema_version is 2",
            "'profile'",
            "request_anchor.cumulative_rework_load",
            "request_anchor.peak_done_load",
            "tasks.T-01.complexity",
            "workers.impl-1.recall_tier",
        ):
            self.assertIn(token, proc_s2.stderr)

        # 5. Conflicting v1 and v2 model-catalog.json report legacy fields cleanly
        v1_cat = self.root / "v1_catalog.json"
        v1_cat.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "models": {
                        "old-model": {
                            "vendor": "openai",
                            "capability_tier": "flagship",
                            "best_roles": ["orchestrator"],
                            "avoid_roles": ["monitor"],
                            "context_durability": "deep_recall",
                            "local_stats": {"by_project": {"_legacy": {"tasks_total": 1}}},
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        rc_c1, _, err_c1 = self.run_cli("check-schema", "--no-schedule", "--catalog", str(v1_cat))
        self.assertEqual(rc_c1, 1)
        for token in (
            "schema_version is 1",
            "capability_tier",
            "best_roles",
            "avoid_roles",
            "context_durability",
            "_legacy",
        ):
            self.assertIn(token, err_c1)

        v2_cat = self.root / "v2_catalog.json"
        v2_cat.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "models": {
                        "v2-model": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "recall_tier": "deep",
                            "dimensions": {
                                "planning_and_precision": "strong",
                                "agentic_coding": "strong",
                                "critique_discipline": "standard",
                                "context_durability": "deep",
                            },
                            "local_stats": {
                                "by_complexity": {"hard": {"tasks_total": 1}},
                                "by_project": {
                                    "ProjA": {"by_complexity": {"hard": {"tasks_total": 1}}}
                                },
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        rc_c2, _, err_c2 = self.run_cli("check-schema", "--no-schedule", "--catalog", str(v2_cat))
        self.assertEqual(rc_c2, 1)
        for token in (
            "schema_version is 2",
            "recall_tier",
            "dimensions.context_durability",
            "local_stats.by_complexity",
            "by_project.ProjA.by_complexity",
        ):
            self.assertIn(token, err_c2)

        # 6. Stale artifact-dir reports *-playbook.md refs and old PROGRESS.md headings
        stale_art = self.root / "stale_art"
        (stale_art / "briefs").mkdir(parents=True)
        (stale_art / "briefs" / "T-01.md").write_text(
            "Read implementer-playbook.md and verifier-playbook.md first.\n",
            encoding="utf-8",
        )
        (stale_art / "PROGRESS.md").write_text(
            "## 3. Active-Wave Schedule\n## 4. Scope vs Completion Burnup\n## 6. RAID Register\n",
            encoding="utf-8",
        )
        rc_a1, _, err_a1 = self.run_cli(
            "check-schema", "--no-schedule", "--artifact-dir", str(stale_art)
        )
        self.assertEqual(rc_a1, 1)
        for token in (
            "implementer-playbook.md",
            "verifier-playbook.md",
            "## 3. Active-Wave Schedule",
            "## 4. Scope vs Completion Burnup",
            "## 6. RAID Register",
        ):
            self.assertIn(token, err_a1)

        # 7. Obsolete v0.8.0 enum and field names flagged by check-schema and strict catalog load
        obsolete_sched = self.root / "obsolete_enums_schedule.json"
        obsolete_sched.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "project": "ObsEnum",
                    "depth": 1,
                    "wip_limits": {"author": 3, "review": 2},
                    "integrity_mode": "development",
                    "last_milestone_seq": 0,
                    "milestones": {
                        "M1": {"id": "M1", "title": "Old", "active": False, "status": "completed"}
                    },
                    "tasks": {
                        "T-01": {"id": "T-01", "milestone": "M1", "wave": "active"}
                    },
                    "workers": {},
                    "issues": {
                        "I-01": {"id": "I-01", "kind": "risk", "severity": "high", "title": "Legacy"}
                    },
                    "metrics": {},
                    "completion_history": [],
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "request_anchor": {"locked": False},
                    "requirements": {
                        "REQ-1": {"id": "REQ-1", "kind": "should", "title": "Old should", "status": "active"},
                        "REQ-2": {"id": "REQ-2", "kind": "could", "title": "Old could", "status": "active"},
                    },
                    "sources": {},
                    "code_baseline": {"src/big.py": 1100},
                    "code_rules": {
                        "max_source_lines": 800,
                        "max_test_lines": 1600,
                        "layer_order": ["storage"],
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        obsolete_cat = self.root / "obsolete_cost_tier_catalog.json"
        obsolete_cat.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "models": {
                        "m-cost": {
                            "vendor": "openai",
                            "supports_vision": True,
                            "cost_tier": "standard",
                            "dimensions": {
                                "planning_and_precision": "standard",
                                "agentic_coding": "standard",
                                "critique_discipline": "standard",
                            },
                        }
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        proc_obs = subprocess.run(
            [
                sys.executable, "-B", str(SCRIPT_DIR / "pm_track.py"),
                "check-schema", "-f", str(obsolete_sched), "--catalog", str(obsolete_cat),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_obs.returncode, 1)
        for token in (
            "milestones.M1.status is 'completed'",
            "tasks.T-01.wave",
            "issues.I-01.severity",
            "requirements.REQ-1.kind is 'should'",
            "requirements.REQ-2.kind is 'could'",
            "models.m-cost.cost_tier",
            "obsolete top-level key 'code_baseline'",
            "code_rules.max_source_lines",
            "code_rules.max_test_lines",
        ):
            self.assertIn(token, proc_obs.stderr)
        with self.assertRaises(ValueError):
            pm_track_lib.load_local_catalog_models(obsolete_cat, strict=True)
        with self.assertRaises(ValueError):
            pm_track.load_schedule(obsolete_sched)

        # Schedule with only code_rules.max_source_lines / max_test_lines is also rejected on load
        obsolete_rules_sched = self.root / "obsolete_code_rules_schedule.json"
        obsolete_rules_sched.write_text(
            json.dumps(
                {
                    "schema_version": 3,
                    "project": "ObsRules",
                    "depth": 1,
                    "wip_limits": {"author": 3, "review": 2},
                    "integrity_mode": "development",
                    "last_milestone_seq": 0,
                    "milestones": {},
                    "tasks": {},
                    "workers": {},
                    "issues": {},
                    "metrics": {},
                    "completion_history": [],
                    "replan_log": [],
                    "vendor_cooldowns": {},
                    "request_anchor": {"locked": False},
                    "requirements": {},
                    "sources": {},
                    "code_rules": {
                        "max_source_lines": 800,
                        "max_test_lines": 1600,
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            pm_track.load_schedule(obsolete_rules_sched)

    def test_strict_schema_v3_rejection_on_v1_and_v2_schedule_and_catalog(self) -> None:
        # Reject both v1 and v2 schedule.json on load_schedule, validate, render, and add-task
        for bad_ver in (1, 2):
            self.state_file.write_text(
                json.dumps({"schema_version": bad_ver, "project": "Legacy", "milestones": {}, "tasks": {}}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                pm_track.load_schedule(self.state_file)
            for argv in (
                ("validate",),
                ("render", "--out", str(self.progress_file)),
                (
                    "add-task", "--id", "T-01", "--milestone", "M1", "--title", "Blocked",
                    "--owner-worker", "impl-1", "--files", "a.py",
                ),
            ):
                rc, _, err = self.run_cli(*argv)
                self.assertEqual(rc, 1, f"Expected exit 1 for v{bad_ver} {argv}")
                self.assertIn("check-schema", err)

        # Reject both v1 and v2 model-catalog.json on sync-models and model-stats --catalog
        self.init_default(depth=1)
        for bad_ver in (1, 2):
            bad_cat = self.root / f"v{bad_ver}_reject_catalog.json"
            bad_cat.write_text(
                json.dumps(
                    {
                        "schema_version": bad_ver,
                        "models": {
                            "old-model": {
                                "vendor": "openai",
                                "supports_vision": True,
                                "dimensions": {
                                    "planning_and_precision": "standard",
                                    "agentic_coding": "standard",
                                    "critique_discipline": "standard",
                                },
                            }
                        },
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            rc_sm, _, err_sm = self.run_cli(
                "sync-models", "--models-json", json.dumps(["gpt-5"]),
                "--catalog", str(bad_cat), "--offline",
            )
            self.assertEqual(rc_sm, 1)
            self.assertIn("check-schema", err_sm)

            rc_ms, _, err_ms = self.run_cli("model-stats", "--catalog", str(bad_cat))
            self.assertEqual(rc_ms, 1)
            self.assertIn("check-schema", err_ms)


if __name__ == "__main__":
    unittest.main()
