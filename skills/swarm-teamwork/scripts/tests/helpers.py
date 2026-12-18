"""Shared isolated test harness helpers for swarm-teamwork v2.1.0 tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[4]
PM_TRACK = SCRIPTS_DIR / "pm_track.py"
SWARM_GUARD = SCRIPTS_DIR / "swarm_guard.py"


class BaseV2TestCase(unittest.TestCase):
    """Isolated temp workspace with dedicated SWARM_TEAMWORK_GUARDS_PATH and zero bytecode."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="st_v2_test_")
        self.root = Path(self._tmp.name).resolve()
        self.art = self.root / "art"
        self.repo = self.root / "repo"
        self.guards_dir = self.root / "guards"
        self.art.mkdir(parents=True, exist_ok=True)
        self.repo.mkdir(parents=True, exist_ok=True)
        self.guards_dir.mkdir(parents=True, exist_ok=True)
        self.sched = self.art / "schedule.json"
        self.guards_path = self.guards_dir / "runtime-guards.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["SWARM_TEAMWORK_GUARDS_PATH"] = str(self.guards_path)
        if extra:
            env.update(extra)
        return env

    def run_cli(
        self, *args: str, use_sched: bool = True, env_extra: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        cmd = [sys.executable, "-B", str(PM_TRACK)]
        if use_sched:
            cmd.extend(["-f", str(self.sched)])
        cmd.extend(args)
        return subprocess.run(
            cmd,
            cwd=str(self.root),
            env=self.make_env(env_extra),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )

    def run_plan(self, payload: dict[str, Any], *extra_args: str) -> subprocess.CompletedProcess[str]:
        pfile = self.root / "plan_tx.json"
        pfile.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return self.run_cli("plan", "--json", str(pfile), *extra_args)

    def run_guard(self, payload: dict[str, Any] | str) -> dict[str, Any]:
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        proc = subprocess.run(
            [sys.executable, "-B", str(SWARM_GUARD)],
            input=raw,
            cwd=str(self.root),
            env=self.make_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"swarm_guard rc={proc.returncode} stderr={proc.stderr}")
        return json.loads(proc.stdout.strip())

    def init_git_repo(self) -> str:
        env = dict(os.environ, GIT_AUTHOR_NAME="test", GIT_AUTHOR_EMAIL="test@example.com", GIT_COMMITTER_NAME="test", GIT_COMMITTER_EMAIL="test@example.com")
        for gargs in (["init", "-b", "main"], ["config", "core.autocrlf", "false"]):
            subprocess.run(["git", "-C", str(self.repo), *gargs], env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        (self.repo / "src").mkdir(parents=True, exist_ok=True)
        (self.repo / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (self.repo / "frozen.txt").write_text("do not modify\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "."], env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "-C", str(self.repo), "commit", "-m", "initial"], env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        sha = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], env=env, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()
        return sha

    def write_chunked_transcript(
        self,
        brain_root: Path,
        conv_id: str,
        records: list[dict[str, Any]],
        *,
        compact: bool = False,
        chunk_bytes: int = 80,
    ) -> None:
        sub = "chunks/transcript" if compact else "chunks/transcript_full"
        cdir = brain_root / conv_id / ".system_generated" / "logs" / sub
        cdir.mkdir(parents=True, exist_ok=True)
        lines: list[bytes] = []
        for rec in records:
            r = dict(rec)
            if compact and isinstance(r.get("tool_calls"), list):
                enc_tcs = []
                for tc in r["tool_calls"]:
                    args = {k: json.dumps(v) for k, v in (tc.get("args") or {}).items()}
                    enc_tcs.append({"name": tc["name"], "args": args})
                r["tool_calls"] = enc_tcs
            lines.append((json.dumps(r) + "\n").encode("utf-8"))
        blob = b"".join(lines)
        for idx, offset in enumerate(range(0, max(1, len(blob)), chunk_bytes)):
            (cdir / f"{idx:08d}.jsonl").write_bytes(blob[offset : offset + chunk_bytes])

    def write_members_json(self, members: dict[str, dict[str, str]]) -> None:
        mpath = self.art / ".system_generated" / "swarm" / "members.json"
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mpath.write_text(json.dumps({"members": members}, indent=2), encoding="utf-8")
