"""Unit tests for workspace_fs (code_roots metadata-first diff, always-on frozen_paths) and 'verify'."""

from __future__ import annotations

import json
import sys
import unittest
from unittest import mock

from pm_track_lib import workspace_fs
from tests.helpers import BaseV2TestCase


class TestWorkspaceFsAndVerify(BaseV2TestCase):
    def test_frozen_paths_baseline_enforced_even_in_vcs_none(self) -> None:
        (self.repo / "tests").mkdir(parents=True, exist_ok=True)
        frozen_f = self.repo / "tests" / "golden.py"
        frozen_f.write_text("assert 1 == 1\n", encoding="utf-8")
        self.assertEqual(
            self.run_plan({
                "init": {"project": "frozen-none", "depth": 1, "vcs": "none", "repo_dir": str(self.repo), "frozen_paths": ["tests/golden.py"]},
                "milestones": [{"id": "M1", "title": "W1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Keep golden"}],
                "lock_request": {"goal": "Keep golden"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Work", "files": ["src/a.py"], "reqs": ["REQ-1"]}],
            }).returncode,
            0,
        )
        # Clean check passes
        p_ok = self.run_cli("verify", "--task", "T1", "--check-files")
        self.assertEqual(p_ok.returncode, 0, msg=p_ok.stderr)

        # Tampering with frozen file fails even under vcs="none"
        frozen_f.write_text("assert 1 == 2\n", encoding="utf-8")
        p_fail = self.run_cli("verify", "--task", "T1", "--check-files")
        self.assertEqual(p_fail.returncode, 1)

    def test_code_roots_metadata_first_diff_skips_unrelated_data_and_unchanged_reads(self) -> None:
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "sim_outputs").mkdir(parents=True, exist_ok=True)
        code_a = self.repo / "src" / "a.py"
        code_b = self.repo / "src" / "b.py"
        huge_sim = self.repo / "sim_outputs" / "field_0001.bin"
        code_a.write_text("x = 1\n", encoding="utf-8")
        code_b.write_text("y = 2\n", encoding="utf-8")
        huge_sim.write_bytes(b"\x00" * 4096)

        self.assertEqual(
            self.run_plan({
                "init": {"project": "sci", "depth": 1, "vcs": "fs", "repo_dir": str(self.repo), "code_roots": ["src"]},
                "milestones": [{"id": "M1", "title": "W1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Flux"}],
                "lock_request": {"goal": "Flux"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Edit a", "files": ["src/a.py"], "reqs": ["REQ-1"]}],
            }).returncode,
            0,
        )
        # Transition to in_progress captures pre-snapshot of code_roots only
        self.assertEqual(self.run_plan({"tasks": [{"id": "T1", "op": "status", "status": "in_progress"}]}).returncode, 0)
        pre_path = workspace_fs.get_task_snapshot_path(self.sched, "T1")
        pre_data = json.loads(pre_path.read_text(encoding="utf-8"))
        self.assertIn("src/a.py", pre_data["files"])
        self.assertNotIn("sim_outputs/field_0001.bin", pre_data["files"])

        # Modify sim_outputs (outside code_roots) and modify src/a.py (inside owned files); leave src/b.py untouched
        huge_sim.write_bytes(b"\x01" * 8192)
        code_a.write_text("x = 42\n", encoding="utf-8")

        hashed: list[str] = []
        orig_hash = workspace_fs.compute_file_sha256

        def _spy_hash(p):
            hashed.append(p.name)
            return orig_hash(p)

        with mock.patch.object(workspace_fs, "compute_file_sha256", side_effect=_spy_hash):
            changed = workspace_fs.diff_task_snapshot(pre_path, self.repo, code_roots=["src"], artifact_dir=self.art)
        self.assertEqual(changed, ["src/a.py"])
        self.assertIn("a.py", hashed)
        self.assertNotIn("b.py", hashed)
        self.assertNotIn("field_0001.bin", hashed)

        # In-scope edit passes verify --check-files; out-of-scope edit to src/b.py fails
        self.assertEqual(self.run_cli("verify", "--task", "T1", "--check-files").returncode, 0)
        code_b.write_text("y = 99\n", encoding="utf-8")
        self.assertEqual(self.run_cli("verify", "--task", "T1", "--check-files").returncode, 1)

    def test_verify_vacuous_probe_metrics_resource_lock_and_check_code(self) -> None:
        (self.repo / "low.py").write_text("import high\n", encoding="utf-8")
        (self.repo / "high.py").write_text("def f():\n    return 1\n", encoding="utf-8")
        self.assertEqual(
            self.run_plan({
                "init": {"project": "ver", "depth": 1, "vcs": "none", "repo_dir": str(self.repo), "layer_order": ["low", "high"]},
                "metrics": [{"name": "err", "max": 0.1}],
                "milestones": [{"id": "M1", "title": "W1", "active": True}],
                "requirements": [{"id": "REQ-1", "kind": "must", "title": "Verify"}],
                "lock_request": {"goal": "Verify"},
                "tasks": [{"id": "T1", "milestone": "M1", "title": "Run", "files": ["high.py"], "required_metrics": ["err"], "resource_lock": "gpu0"}],
            }).returncode,
            0,
        )
        # Vacuous zero-test output rejected
        vac = self.run_cli("verify", "--task", "T1", "--cmd", f'"{sys.executable}" -B -c "print(\'Ran 0 tests in 0.0s\')"', "--adversarial", "--probe-kind", "boundary")
        self.assertEqual(vac.returncode, 1)

        # Positive probe with resource lock and passing metric succeeds
        good = self.run_cli("verify", "--task", "T1", "--cmd", f'"{sys.executable}" -B -c "print(\'Ran 4 tests in 0.01s\')"', "--adversarial", "--probe-kind", "boundary", "--metrics", "err=0.05")
        self.assertEqual(good.returncode, 0, msg=good.stderr)
        rec = json.loads(good.stdout)
        self.assertEqual(rec["resource_lock"], "gpu0")
        self.assertTrue(rec["metric_check_passed"])

        # Metric out of bounds fails
        bad_m = self.run_cli("verify", "--task", "T1", "--metrics", "err=0.5")
        self.assertEqual(bad_m.returncode, 1)

        # Standalone --check-code catches upward layer import low -> high
        cc = self.run_cli("verify", "--check-code", "--diagnose")
        self.assertEqual(cc.returncode, 1)
        cc_out = json.loads(cc.stdout)
        self.assertTrue(any("[layer]" in v for v in cc_out["violations"]))


if __name__ == "__main__":
    unittest.main()
