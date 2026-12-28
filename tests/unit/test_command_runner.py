"""Unit tests for the shared CommandRunner foundation and 32 KiB argument contract."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import pytest

from towaflow.execution.command_runner import CommandExecutionError, CommandExecutionSpec, CommandRunner, OutputPolicy
from towaflow.execution.process_runner import ProcessRunner
from towaflow.infra.command_contract import (
    MAX_ARGUMENT_BYTES,
    MAX_ARGUMENT_CHARS,
    CommandContractError,
    agent_argv,
    workflow_argv,
)
from towaflow.infra.job_artifacts import ConsoleLog, workflow_log_parts

pytestmark = pytest.mark.domain_agent_acl


class CommandRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cwd = Path(self.temp.name)
        self.runner = ProcessRunner(terminate_grace_sec=0.1, poll_interval_sec=0.01)
        self.command_runner = CommandRunner(self.runner)

    def test_argument_limit_is_64kib_and_16000_chars_for_agent_and_workflow(self) -> None:
        self.assertEqual(MAX_ARGUMENT_BYTES, 64 * 1024)
        self.assertEqual(MAX_ARGUMENT_CHARS, 16_000)
        exact = "あ" * MAX_ARGUMENT_CHARS
        too_big = "x" * (MAX_ARGUMENT_CHARS + 1)

        self.assertEqual(agent_argv("cmd", "{{ prompt }}", prompt=exact, session_id="s", work_directory="/w")[1], exact)
        with self.assertRaises(CommandContractError):
            agent_argv("cmd", "{{ prompt }}", prompt=too_big, session_id="s", work_directory="/w")

        self.assertEqual(workflow_argv("cmd", "{{ work_directory }}", work_directory=exact)[1], exact)
        with self.assertRaises(CommandContractError):
            workflow_argv("cmd", "{{ work_directory }}", work_directory=too_big)

    def test_file_only_policy_writes_split_logs_without_ram_retention(self) -> None:
        log = ConsoleLog(self.cwd, max_file_bytes=40)
        spec = CommandExecutionSpec(
            owner="Workflow 'split'",
            command=sys.executable,
            options='-c \'import sys; print("A" * 90); print("B" * 40, file=sys.stderr)\'',
            kind="workflow",
            variables={"work_directory": str(self.cwd)},
            cwd=self.cwd,
            timeout_sec=10.0,
            purpose="workflow",
        )
        prepared = self.command_runner.prepare(spec)
        result = self.command_runner.execute(prepared, output=OutputPolicy(retain_bytes=0, log_file=log))

        self.assertEqual((result.status, result.exit_code), ("exited", 0))
        self.assertEqual((result.stdout, result.stderr), ("", ""))
        self.assertFalse(result.stdout_truncated)
        self.assertFalse(result.stderr_truncated)
        parts = workflow_log_parts(self.cwd)
        self.assertGreater(len(parts), 2)
        joined = "".join(p.read_text(encoding="utf-8") for p in parts)
        self.assertIn("A" * 90, joined)
        self.assertIn("B" * 40, joined)
        self.assertIn("[exit code 0 after", joined)

    def test_ram_policy_retains_streams_without_creating_log_files(self) -> None:
        seen: list[tuple[str, str]] = []
        spec = CommandExecutionSpec(
            owner="Agent 'ram'",
            command=sys.executable,
            options='-c \'import sys; print("hi"); print("err", file=sys.stderr)\'',
            kind="command",
            variables={"prompt": "p", "session_id": "s", "work_directory": str(self.cwd)},
            cwd=self.cwd,
            timeout_sec=10.0,
            purpose="agent",
        )
        prepared = self.command_runner.prepare(spec)
        result = self.command_runner.execute(
            prepared,
            output=OutputPolicy(retain_bytes=1024, log_file=None, on_output=lambda s, t: seen.append((s, t))),
        )
        self.assertEqual((result.stdout, result.stderr), ("hi\n", "err\n"))
        self.assertEqual(workflow_log_parts(self.cwd), [])
        self.assertTrue(seen)

    def test_ensure_runnable_raises_command_execution_error(self) -> None:
        with self.assertRaises(CommandExecutionError):
            self.command_runner.ensure_runnable("/no/such/towaflow-executable", "Workflow 'missing'")

    @unittest.skipUnless(os.name != "nt", "process-group cancel checks use /proc")
    def test_cancel_writes_cancelled_closing_line_to_log(self) -> None:
        cancel = threading.Event()
        marker = self.cwd / "started"
        code = f"import time; open({str(marker)!r}, 'w').write('ok'); print('running', flush=True); time.sleep(30)"
        spec = CommandExecutionSpec(
            owner="Workflow 'cancel'",
            command=sys.executable,
            options=f'-c "{code}"',
            kind="workflow",
            variables={"work_directory": str(self.cwd)},
            cwd=self.cwd,
            timeout_sec=30.0,
            purpose="workflow",
        )
        prepared = self.command_runner.prepare(spec)
        log = ConsoleLog(self.cwd)

        def trigger() -> None:
            for _ in range(200):
                if marker.exists():
                    cancel.set()
                    return
                threading.Event().wait(0.01)

        thread = threading.Thread(target=trigger, daemon=True)
        thread.start()
        result = self.command_runner.execute(prepared, output=OutputPolicy(retain_bytes=0, log_file=log), cancel=cancel)
        thread.join(timeout=2.0)

        self.assertEqual(result.status, "cancelled")
        text = (self.cwd / "workflow.log").read_text(encoding="utf-8")
        self.assertIn("[cancelled after", text)


if __name__ == "__main__":
    unittest.main()
