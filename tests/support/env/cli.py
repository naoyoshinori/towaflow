"""Isolated CLI test environment (``CliCase``) owning a temporary state directory and process-group tag."""

from __future__ import annotations

import contextlib
import os
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

from tests.support.drivers.cli import SOURCE, CliResult, run_cli
from tests.support.env.process_groups import (
    TAG,
    register_tag,
    tagged_processes,
    terminate_tagged,
    unregister_tag,
)


class CliCase(unittest.TestCase):
    """A fresh state directory per test, no daemon, and nothing left running afterwards."""

    def setUp(self) -> None:
        self.tag = uuid.uuid4().hex
        register_tag(self.tag)
        self.temporary = tempfile.TemporaryDirectory(prefix="towaflow-cli-")
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.reap)
        self.root = Path(self.temporary.name)
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.work.mkdir()

    def env(self, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env.update(TOWAFLOW_HOME=str(self.home), PYTHONPATH=str(SOURCE) + os.pathsep + env.get("PYTHONPATH", ""))
        env.update(PYTHONUNBUFFERED="1", **{TAG: self.tag})
        env.pop("TOWAFLOW_LAUNCH_TOKEN", None)
        env.update(extra)
        return env

    def cli(self, *args: str, stdin: str | None = None, **extra_env: str) -> CliResult:
        return run_cli(self.env(**extra_env), *args, stdin=stdin)

    def write_config(self, text: str) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.toml").write_text(text, encoding="utf-8")

    def reap(self) -> None:
        """Stop a daemon the test left running, then make sure no process of the test remains."""
        if (self.home / "daemon.json").exists() or tagged_processes(self.tag):
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                run_cli(self.env(), "stop", timeout=30)
        remaining = terminate_tagged(self.tag, grace_sec=3.0)
        if remaining:
            raise AssertionError(f"processes of the test are still running: {remaining}")
        unregister_tag(self.tag)
