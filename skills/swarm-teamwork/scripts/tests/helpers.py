#!/usr/bin/env python3
"""Shared test base harness and helpers for the swarm-teamwork test suite."""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from typing import Any
import unittest

sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
SCRIPT_DIR = SCRIPTS_DIR
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import pm_track  # noqa: E402


def run_git(repo: Path, *args: str) -> str:
    """Run a git command inside repo and return stripped stdout."""
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return proc.stdout.decode("utf-8", errors="replace").strip()


def init_git_repo(repo: Path) -> str:
    """Create a temporary git repository with an initial commit and return HEAD SHA."""
    repo.mkdir(parents=True, exist_ok=True)
    run_git(repo, "init")
    run_git(repo, "config", "user.email", "test@example.com")
    run_git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    run_git(repo, "add", "README.md")
    run_git(repo, "commit", "-m", "initial commit")
    return run_git(repo, "rev-parse", "HEAD")


def v3_catalog_entry(
    display_name: str,
    *,
    vendor: str = "other",
    supports_vision: bool | None = None,
    **extra: object,
) -> dict[str, Any]:
    """Build a schema_version 4 model catalog entry dict for tests."""
    entry: dict[str, Any] = {
        "display_name": display_name,
        "vendor": vendor,
        "supports_vision": supports_vision,
        "dimensions": {
            "planning_and_precision": "standard",
            "agentic_coding": "standard",
            "critique_discipline": "standard",
        },
    }
    entry.update(extra)
    return entry


class MockCatalogServer:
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


class PMTrackTestBase(unittest.TestCase):
    """Shared temporary workspace and CLI runner harness without test methods."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state_file = self.root / "schedule.json"
        self.log_dir = self.root / "logs"
        self.progress_file = self.root / "PROGRESS.md"
        self._prev_guards_path = os.environ.get("SWARM_TEAMWORK_GUARDS_PATH")
        self._prev_locale = os.environ.pop("SWARM_TEAMWORK_LOCALE", None)
        self._prev_system_locale = os.environ.pop("SWARM_TEAMWORK_SYSTEM_LOCALE", None)
        os.environ["SWARM_TEAMWORK_GUARDS_PATH"] = str(self.root / "runtime-guards.json")

    def tearDown(self) -> None:
        if self._prev_guards_path is None:
            os.environ.pop("SWARM_TEAMWORK_GUARDS_PATH", None)
        else:
            os.environ["SWARM_TEAMWORK_GUARDS_PATH"] = self._prev_guards_path
        if self._prev_locale is None:
            os.environ.pop("SWARM_TEAMWORK_LOCALE", None)
        else:
            os.environ["SWARM_TEAMWORK_LOCALE"] = self._prev_locale
        if self._prev_system_locale is None:
            os.environ.pop("SWARM_TEAMWORK_SYSTEM_LOCALE", None)
        else:
            os.environ["SWARM_TEAMWORK_SYSTEM_LOCALE"] = self._prev_system_locale
        self._tmp.cleanup()

    def run_cli(self, *args: str, file_after: bool = False) -> tuple[int, str, str]:
        """Run pm_track.main in-process and capture (exit_code, stdout, stderr)."""
        if file_after:
            argv = [*args, "--file", str(self.state_file)]
        else:
            argv = ["--file", str(self.state_file), *args]
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            try:
                code = pm_track.main(argv)
            except SystemExit as exc:
                code = int(exc.code) if isinstance(exc.code, int) else 1
        return code, out_buf.getvalue(), err_buf.getvalue()

    def load_state(self) -> dict[str, Any]:
        return json.loads(self.state_file.read_text(encoding="utf-8"))

    def init_default(
        self,
        depth: int = 3,
        wip_author: int = 2,
        wip_review: int = 1,
        integrity_mode: str = "demo",
    ) -> None:
        code, _, err = self.run_cli(
            "init", "--project", "DemoApp",
            "--depth", str(depth), "--wip-author", str(wip_author),
            "--wip-review", str(wip_review), "--integrity-mode", integrity_mode,
        )
        self.assertEqual(code, 0, err)

    def complete_task(self, task_id: str, reviewer: str | None = None) -> None:
        eff_reviewer = (
            reviewer
            if reviewer is not None
            else f"crit-{pm_track.sanitize_filename_part(task_id).lower()}"
        )
        pass_cmd = f'"{sys.executable}" -B -c "print(\'ok\')"'
        self.assertEqual(
            self.run_cli(
                "run-verify", "--task", task_id, "--cmd", pass_cmd,
                "--log-dir", str(self.log_dir), "--label", "unit",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli(
                "record-review", "--task", task_id, "--reviewer", eff_reviewer, "--result", "pass",
            )[0],
            0,
        )
        self.assertEqual(
            self.run_cli("set-task-status", "--id", task_id, "--status", "done")[0],
            0,
        )
