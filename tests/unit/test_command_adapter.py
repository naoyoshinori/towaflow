"""Unit tests for the one-shot auxiliary CommandAdapter and Chat timeout message handling."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import pytest

from tests.support.waiters.polling import wait_until
from towaflow.agents.command import COMMAND_TIMEOUT_SEC, CommandAdapter
from towaflow.agents.contract import AgentEvent, AgentSpec, Turn, TurnObserver, TurnResult
from towaflow.execution.process_runner import ProcessRunner
from towaflow.orchestration.chat_runtime import ChatAgentRuntime

pytestmark = pytest.mark.domain_agent_acl


class _RecordingObserver(TurnObserver):
    def __init__(self) -> None:
        self.events: list[AgentEvent] = []

    def event(self, event: AgentEvent) -> None:
        self.events.append(event)


def _gone(pid: int, wait_sec: float = 5.0) -> bool:
    def _is_gone() -> bool:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):
            return True
        return state in ("Z", "X")

    try:
        wait_until(_is_gone, f"process {pid} to exit", timeout=wait_sec, every=0.05)
    except AssertionError:
        return False
    return True


class CommandAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cwd = Path(self.temp.name)
        self.runner = ProcessRunner(terminate_grace_sec=0.1, poll_interval_sec=0.01)

    @staticmethod
    def _spec(options: str) -> AgentSpec:
        return AgentSpec(name="cmd-test", type="command", command=sys.executable, options=options)

    def test_default_timeout_is_five_minutes(self) -> None:
        self.assertEqual(COMMAND_TIMEOUT_SEC, 300.0)
        self.assertEqual(CommandAdapter().timeout_sec, 300.0)

    def test_run_emits_started_working_status_and_stream_deltas(self) -> None:
        adapter = CommandAdapter(self.runner)
        spec = self._spec('-c \'import sys; print("hello"); print("diag", file=sys.stderr)\'')
        adapter.ensure_runnable(spec)
        prepared = adapter.prepare(Turn(spec, "hi", self.cwd, None))
        observer = _RecordingObserver()

        result = adapter.run(prepared, observer)

        self.assertTrue(result.ok)
        self.assertEqual(result.stdout, "hello\n")
        self.assertEqual(result.stderr, "diag\n")
        self.assertGreaterEqual(len(observer.events), 2)
        self.assertEqual(observer.events[0], AgentEvent("agent.started"))
        self.assertEqual(observer.events[1], AgentEvent("agent.status", {"phase": "working"}))
        types = [event.type for event in observer.events]
        self.assertIn("agent.text.delta", types)
        self.assertIn("agent.stderr.delta", types)

    @unittest.skipUnless(os.name != "nt", "process-group cleanup checks use /proc")
    def test_timeout_terminates_process_tree_and_reports_seconds(self) -> None:
        adapter = CommandAdapter(self.runner, timeout_sec=0.2)
        pid_file = self.cwd / "child.pid"
        code = (
            "import subprocess, sys, time; "
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            f"open({str(pid_file)!r}, 'w').write(str(c.pid)); "
            "print('partial', flush=True); time.sleep(60)"
        )
        spec = self._spec(f'-c "{code}"')
        prepared = adapter.prepare(Turn(spec, "hi", self.cwd, None))

        result = adapter.run(prepared, _RecordingObserver())

        self.assertEqual(result.status, "timeout")
        self.assertIn("command timed out after 0.2 seconds", result.reason or "")
        self.assertEqual(result.stdout, "partial\n")
        self.assertTrue(_gone(int(pid_file.read_text())))

    @unittest.skipUnless(os.name != "nt", "process-group cleanup checks use /proc")
    def test_cancel_terminates_waiting_command_and_children(self) -> None:
        adapter = CommandAdapter(self.runner, timeout_sec=30.0)
        pid_file = self.cwd / "child.pid"
        code = (
            "import subprocess, sys, time; "
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            f"open({str(pid_file)!r}, 'w').write(str(c.pid)); "
            "print('waiting', flush=True); time.sleep(60)"
        )
        spec = self._spec(f'-c "{code}"')
        prepared = adapter.prepare(Turn(spec, "hi", self.cwd, None))
        cancel = threading.Event()

        def stop_when_ready() -> None:
            for _ in range(200):
                if pid_file.exists():
                    cancel.set()
                    return
                threading.Event().wait(0.01)

        stopper = threading.Thread(target=stop_when_ready, daemon=True)
        stopper.start()
        result = adapter.run(prepared, _RecordingObserver(), cancel=cancel)
        stopper.join(timeout=2.0)

        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.stdout, "waiting\n")
        self.assertTrue(_gone(int(pid_file.read_text())))

    @unittest.skipUnless(os.name != "nt", "process-group cleanup checks use /proc")
    def test_normal_exit_cleans_up_detached_background_child(self) -> None:
        adapter = CommandAdapter(self.runner)
        code = (
            "import subprocess, sys; "
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            "print(c.pid, flush=True)"
        )
        spec = self._spec(f'-c "{code}"')
        prepared = adapter.prepare(Turn(spec, "hi", self.cwd, None))

        result = adapter.run(prepared, _RecordingObserver())

        self.assertTrue(result.ok)
        self.assertTrue(_gone(int(result.stdout.strip())))

    def test_prepared_handle_runs_through_its_adapter(self) -> None:
        adapter = CommandAdapter(self.runner)
        spec = self._spec("-c 'print(\"via-handle\")'")
        prepared = adapter.prepare(Turn(spec, "hi", self.cwd, None))
        observer = _RecordingObserver()

        result = prepared.run(observer)

        self.assertTrue(result.ok)
        self.assertEqual(result.stdout, "via-handle\n")

    def test_chat_messages_keep_partial_stdout_before_timeout_notice(self) -> None:
        result = TurnResult(
            status="timeout",
            exit_code=-9,
            stdout="partial answer",
            stderr="",
            duration_sec=300.0,
            reason="command timed out after 300 seconds",
        )
        messages = ChatAgentRuntime._messages(result)
        self.assertEqual(
            messages,
            [
                ("assistant", "partial answer"),
                ("system", "Agent failed (timeout): command timed out after 300 seconds"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
