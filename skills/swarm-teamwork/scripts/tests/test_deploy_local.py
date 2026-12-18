"""Unit tests for the standalone workspace deployer (scripts/deploy_local.py)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


def _load_deploy_module():
    repo_root = Path(__file__).resolve().parents[4]
    script_path = repo_root / "scripts" / "deploy_local.py"
    spec = importlib.util.spec_from_file_location("deploy_local_mod", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return repo_root, script_path, mod


class TestDeployLocal(unittest.TestCase):
    def test_collect_runtime_bundle_excludes_dev_files_and_tests(self) -> None:
        repo_root, script_path, mod = _load_deploy_module()
        rel_files = set(mod.collect_runtime_bundle(repo_root))

        for required in (
            "plugin.json",
            "hooks.json",
            "LICENSE",
            "README.md",
            "assets/logo.svg",
            "skills/swarm-teamwork/SKILL.md",
            "skills/swarm-teamwork/scripts/pm_track.py",
            "skills/swarm-teamwork/scripts/run_guard.sh",
            "skills/swarm-teamwork/scripts/run_guard.cmd",
        ):
            self.assertIn(required, rel_files)

        for excluded in (
            "AGENTS.md",
            ".gitattributes",
            ".gitignore",
            "docs/V2_HANDOVER.md",
            "scripts/deploy_local.py",
            "skills/swarm-teamwork/scripts/tests/test_deploy_local.py",
        ):
            self.assertNotIn(excluded, rel_files)
        self.assertFalse(any("/tests/" in p or p.startswith("tests/") for p in rel_files))
        self.assertFalse(any("__pycache__" in p or p.endswith(".pyc") for p in rel_files))

        with tempfile.TemporaryDirectory(prefix="st_deploy_dry_") as tmp:
            target = Path(tmp) / "installed"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(script_path),
                    "--dry-run",
                    "--skip-verify",
                    "--target",
                    str(target),
                ],
                cwd=str(repo_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["mode"], "dry-run")
            self.assertFalse(target.exists())
            self.assertEqual(report["runtime_file_count"], len(rel_files))
            self.assertEqual(set(report["would_add"]), rel_files)
            self.assertEqual(report["would_update"], [])
            self.assertEqual(report["would_prune"], [])

    def test_apply_stages_atomically_preserves_line_endings_and_prunes_stale(self) -> None:
        repo_root, script_path, mod = _load_deploy_module()
        expected = set(mod.collect_runtime_bundle(repo_root))

        with tempfile.TemporaryDirectory(prefix="st_deploy_apply_") as tmp:
            parent = Path(tmp)
            target = parent / "swarm-teamwork"
            target.mkdir(parents=True, exist_ok=True)
            stale_file = target / "stale_old.py"
            stale_file.write_text("# obsolete\n", encoding="utf-8")

            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(script_path),
                    "--apply",
                    "--skip-verify",
                    "--target",
                    str(target),
                ],
                cwd=str(repo_root),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            report = json.loads(proc.stdout)
            self.assertEqual(report["mode"], "apply")
            self.assertIn("stale_old.py", report["would_prune"])
            self.assertFalse(stale_file.exists())

            deployed_files = {
                p.relative_to(target).as_posix()
                for p in target.rglob("*")
                if p.is_file()
            }
            self.assertEqual(deployed_files, expected)

            sh_bytes = (target / "skills/swarm-teamwork/scripts/run_guard.sh").read_bytes()
            cmd_bytes = (target / "skills/swarm-teamwork/scripts/run_guard.cmd").read_bytes()
            self.assertEqual(sh_bytes.count(b"\r"), 0)
            self.assertEqual(cmd_bytes.replace(b"\r\n", b"").count(b"\n"), 0)
            self.assertEqual(
                sh_bytes,
                (repo_root / "skills/swarm-teamwork/scripts/run_guard.sh").read_bytes(),
            )
            self.assertEqual(
                cmd_bytes,
                (repo_root / "skills/swarm-teamwork/scripts/run_guard.cmd").read_bytes(),
            )

            leftovers = [
                p.name
                for p in parent.iterdir()
                if p.name.startswith(".swarm-teamwork-stage-")
                or p.name.startswith(".swarm-teamwork-prev-")
            ]
            self.assertEqual(leftovers, [])

    def test_apply_falls_back_to_in_place_sync_when_windows_locks_target_rename(self) -> None:
        repo_root, _script_path, mod = _load_deploy_module()
        rel_files = mod.collect_runtime_bundle(repo_root)
        expected = set(rel_files)

        with tempfile.TemporaryDirectory(prefix="st_deploy_inplace_") as tmp:
            parent = Path(tmp)
            target = parent / "swarm-teamwork"
            obsolete_dir = target / "skills" / "swarm-teamwork" / "obsolete_dir"
            obsolete_dir.mkdir(parents=True, exist_ok=True)
            stale_file = obsolete_dir / "old_mod.py"
            stale_file.write_text("# stale\n", encoding="utf-8")
            (target / "plugin.json").write_text('{"name":"swarm-teamwork","version":"1.1.0"}\n', encoding="utf-8")

            orig_rename = Path.rename

            def _locked_rename(self_path: Path, new_target: Path) -> Path:
                if self_path.resolve() == target.resolve():
                    err = PermissionError(13, "Access is denied")
                    err.winerror = 5
                    raise err
                return orig_rename(self_path, new_target)

            with (
                mock.patch.object(mod, "_IS_WINDOWS", True),
                mock.patch.object(Path, "rename", autospec=True, side_effect=_locked_rename),
            ):
                strategy = mod.apply_bundle(repo_root, rel_files, target)

            self.assertEqual(strategy, "in-place-sync")
            self.assertFalse(stale_file.exists())
            self.assertFalse(obsolete_dir.exists())
            deployed_files = {
                p.relative_to(target).as_posix()
                for p in target.rglob("*")
                if p.is_file()
            }
            self.assertEqual(deployed_files, expected)
            expected_version = json.loads((repo_root / "plugin.json").read_text(encoding="utf-8"))["version"]
            self.assertEqual(
                json.loads((target / "plugin.json").read_text(encoding="utf-8"))["version"],
                expected_version,
            )
            leftovers = [
                p.name
                for p in parent.iterdir()
                if p.name.startswith(".swarm-teamwork-stage-")
                or p.name.startswith(".swarm-teamwork-prev-")
            ]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
