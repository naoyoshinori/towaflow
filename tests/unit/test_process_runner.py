import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pytest

from tests.support.waiters.polling import wait_until
from towaflow.agents.acp.client import AcpClient
from towaflow.execution.process_runner import EnvPolicy, ProcessRunner

pytestmark = pytest.mark.domain_agent_acl


class ProcessRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.temp.name)
        self.runner = ProcessRunner(terminate_grace_sec=0.1, poll_interval_sec=0.01)

    def tearDown(self):
        self.temp.cleanup()

    def test_shell_free_execution_cwd_streams_and_stdin(self):
        code = (
            "import os,sys; print(os.getcwd()); print(os.environ['PWD']); print(sys.stdin.read()); "
            "print('diagnostic', file=sys.stderr)"
        )
        result = self.runner.run([sys.executable, "-c", code], cwd=self.cwd, environ={"PWD": "/stale/path"})
        self.assertEqual((result.status, result.exit_code), ("exited", 0))
        self.assertEqual(result.stdout.splitlines()[:2], [str(self.cwd), str(self.cwd)])
        self.assertIn("diagnostic", result.stderr)

    def test_retained_output_is_bounded_but_the_listener_and_the_child_see_all_of_it(self):
        runner = ProcessRunner(max_retained_bytes=1000)
        code = "import sys; sys.stdout.write('a' * 300000); sys.stderr.write('b' * 10); sys.stdout.write('z' * 5)"
        seen = {"stdout": 0, "stderr": 0}

        def listen(stream, text):
            seen[stream] += len(text)

        result = runner.run([sys.executable, "-c", code], cwd=self.cwd, on_output=listen)
        self.assertEqual((result.status, result.exit_code), ("exited", 0))  # the child was never blocked
        self.assertEqual(result.stdout, "a" * 1000)  # the start is kept
        self.assertTrue(result.stdout_truncated)
        self.assertEqual((result.stderr, result.stderr_truncated), ("b" * 10, False))  # each stream has its own limit
        self.assertEqual(seen, {"stdout": 300005, "stderr": 10})  # the live view is not cut

    def test_the_cut_never_splits_a_multibyte_character(self):
        runner = ProcessRunner(max_retained_bytes=10)
        result = runner.run([sys.executable, "-c", "print('あ' * 20)"], cwd=self.cwd)
        self.assertTrue(result.stdout_truncated)
        self.assertEqual(result.stdout, "あ" * 3)  # 9 of the 10 bytes: a whole character or nothing
        self.assertNotIn("\ufffd", result.stdout)

    def test_output_exactly_at_the_limit_is_not_truncated(self):
        runner = ProcessRunner(max_retained_bytes=6)
        result = runner.run([sys.executable, "-c", "import sys; sys.stdout.write('abcdef')"], cwd=self.cwd)
        self.assertEqual((result.stdout, result.stdout_truncated), ("abcdef", False))

    def test_only_the_launch_token_is_withheld_from_the_environment(self):
        code = "import os; print(sorted(os.environ))"
        inherit_runner = ProcessRunner(
            terminate_grace_sec=0.1, poll_interval_sec=0.01, env_policy=EnvPolicy(mode="inherit")
        )
        result = inherit_runner.run(
            [sys.executable, "-c", code],
            cwd=self.cwd,
            environ={
                "PATH": "/bin",
                "TOWAFLOW_LAUNCH_TOKEN": "hidden",
                "GITHUB_TOKEN": "needed-by-the-agent",
                "API_KEY": "needed-by-the-agent",
            },
        )
        self.assertNotIn("TOWAFLOW_LAUNCH_TOKEN", result.stdout)
        for name in ("PATH", "GITHUB_TOKEN", "API_KEY"):
            self.assertIn(name, result.stdout)

    def test_timeout_terminates_process_group(self):
        result = self.runner.run([sys.executable, "-c", "import time; time.sleep(10)"], cwd=self.cwd, timeout_sec=0.05)
        self.assertEqual(result.status, "timeout")
        self.assertIsNotNone(result.exit_code)

    def test_cancel_terminates_process_group(self):
        cancel = threading.Event()
        threading.Timer(0.05, cancel.set).start()
        result = self.runner.run([sys.executable, "-c", "import time; time.sleep(10)"], cwd=self.cwd, cancel=cancel)
        self.assertEqual(result.status, "cancelled")

    # --- streaming -------------------------------------------------------------------------------------------

    def stream(self, code, **kwargs):
        chunks, stamps = [], []

        def on_output(stream, text):
            chunks.append((stream, text))
            stamps.append(time.monotonic())

        started = time.monotonic()
        result = self.runner.run([sys.executable, "-u", "-c", code], cwd=self.cwd, on_output=on_output, **kwargs)
        return result, chunks, [stamp - started for stamp in stamps]

    def test_stdout_and_stderr_arrive_while_the_process_runs(self):
        code = "import sys,time; print('out1'); print('err1', file=sys.stderr); time.sleep(0.6); print('out2')"
        result, chunks, times = self.stream(code)
        self.assertEqual(result.stdout, "out1\nout2\n")
        self.assertEqual(result.stderr, "err1\n")
        # A chunk is one read, and print() writes the text and its newline separately, so a read may fall between
        # them: compare what arrived per stream, not how it was cut.
        self.assertTrue("".join(text for name, text in chunks if name == "stdout").startswith("out1\n"))
        self.assertEqual("".join(text for name, text in chunks if name == "stderr"), "err1\n")
        self.assertLess(times[0], 0.5)  # before the process ended
        self.assertGreater(result.duration_sec, 0.5)

    def test_large_concurrent_output_does_not_deadlock(self):
        code = (
            "import sys,threading\n"
            "def w(f): [f.write('x'*1000+'\\n') for _ in range(2000)]\n"
            "t=threading.Thread(target=w,args=(sys.stderr,)); t.start(); w(sys.stdout); t.join()"
        )
        result, chunks, _ = self.stream(code)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(len(result.stdout), 2000 * 1001)
        self.assertEqual(len(result.stderr), 2000 * 1001)
        self.assertEqual("".join(t for s, t in chunks if s == "stdout"), result.stdout)  # in order, nothing lost

    def test_a_character_split_across_reads_is_decoded(self):
        code = (
            "import sys,time\n"
            "b='あ🙂'.encode()\n"
            "for i in range(len(b)): sys.stdout.buffer.write(b[i:i+1]); sys.stdout.buffer.flush(); time.sleep(0.02)"
        )
        result, chunks, _ = self.stream(code)
        self.assertEqual(result.stdout, "あ🙂")
        self.assertEqual("".join(t for s, t in chunks), "あ🙂")
        self.assertNotIn("\ufffd", "".join(t for s, t in chunks))

    def test_exit_status_is_kept_and_cancel_ends_the_readers(self):
        result, _, _ = self.stream("import sys; print('x'); sys.exit(3)")
        self.assertEqual((result.status, result.exit_code, result.stdout), ("exited", 3, "x\n"))
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        before = threading.active_count()
        result, chunks, _ = self.stream("import time; print('start', flush=True); time.sleep(60)", cancel=cancel)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.stdout, "start\n")
        wait_until(
            lambda: threading.active_count() <= before + 1,
            "cancelled runner reader threads to exit",
            timeout=2.0,
            every=0.01,
        )

    @staticmethod
    def gone(pid, wait_sec=5.0):
        """Whether the process has ended (a zombie waiting to be reaped has ended too)."""

        def _is_gone() -> bool:
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except (FileNotFoundError, ProcessLookupError):  # ESRCH when it ends during the read
                return True
            return state in ("Z", "X")

        try:
            wait_until(_is_gone, f"process {pid} to exit", timeout=wait_sec, every=0.05)
        except AssertionError:
            return False
        return True

    def test_a_descendant_that_outlives_the_process_is_stopped(self):
        code = "import subprocess, sys; child = subprocess.Popen(['sleep', '60']); print(child.pid, flush=True)"
        started = time.monotonic()
        result = self.runner.run([sys.executable, "-c", code], cwd=self.cwd)
        self.assertEqual((result.status, result.exit_code), ("exited", 0))
        self.assertLess(time.monotonic() - started, 10)  # it did not wait for the child's 60 seconds
        self.assertTrue(self.gone(int(result.stdout.strip())))

    def test_a_detached_stdio_descendant_is_stopped_when_the_process_exits(self):
        code = (
            "import subprocess, sys; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
            "print(child.pid, flush=True)"
        )
        started = time.monotonic()
        result = self.runner.run([sys.executable, "-c", code], cwd=self.cwd)
        self.assertEqual((result.status, result.exit_code), ("exited", 0))
        self.assertLess(time.monotonic() - started, 10)
        self.assertTrue(self.gone(int(result.stdout.strip())))

    def test_an_error_while_waiting_does_not_leave_the_process_running(self):
        marker = self.cwd / "pid"

        class Broken:
            def is_set(self):
                if not marker.exists():
                    return False
                raise RuntimeError("cancel check failed")

        # the pid is written to a temporary file and renamed, so the marker never exists while it is still empty
        code = (
            f"import os, time; open({str(marker)!r} + '.tmp', 'w').write(str(os.getpid())); "
            f"os.replace({str(marker)!r} + '.tmp', {str(marker)!r}); time.sleep(60)"
        )
        with self.assertRaises(RuntimeError):
            self.runner.run([sys.executable, "-c", code], cwd=self.cwd, cancel=Broken())
        self.assertTrue(self.gone(int(marker.read_text())))

    def test_a_failing_listener_does_not_stop_the_process(self):
        def broken(stream, text):
            raise RuntimeError("listener failed")

        result = self.runner.run([sys.executable, "-c", "print('ok')"], cwd=self.cwd, on_output=broken)
        self.assertEqual((result.exit_code, result.stdout), (0, "ok\n"))

    def test_start_error_is_normalized(self):
        result = self.runner.run(["./missing-command"], cwd=self.cwd)
        self.assertEqual((result.status, result.exit_code), ("start_error", None))
        self.assertTrue(result.reason)

    def test_env_allowlist_filters_secrets_and_respects_pass_env_and_extra_env(self):
        code = (
            "import json, os; "
            "print(json.dumps({k: os.environ.get(k) for k in "
            "['FAKE_SECRET_KEY', 'FAKE_ALLOWED', 'TOWAFLOW_LAUNCH_TOKEN', 'TOWAFLOW_TURN_TOKEN', 'PATH']}))"
        )
        parent_env = {
            "PATH": os.environ.get("PATH", ""),
            "FAKE_SECRET_KEY": "secret",
            "FAKE_ALLOWED": "visible",
            "TOWAFLOW_LAUNCH_TOKEN": "launch-secret",
        }
        with mock.patch.dict(os.environ, parent_env, clear=False):
            # Default allowlist hides FAKE_SECRET_KEY and TOWAFLOW_LAUNCH_TOKEN
            res_default = ProcessRunner().run(
                [sys.executable, "-c", code],
                cwd=self.cwd,
                extra_env={"TOWAFLOW_TURN_TOKEN": "turn-123"},
            )
            data_default = json.loads(res_default.stdout)
            self.assertIsNone(data_default["FAKE_SECRET_KEY"])
            self.assertIsNone(data_default["FAKE_ALLOWED"])
            self.assertIsNone(data_default["TOWAFLOW_LAUNCH_TOKEN"])
            self.assertEqual(data_default["TOWAFLOW_TURN_TOKEN"], "turn-123")
            self.assertTrue(data_default["PATH"])

            # pass_env allows FAKE_ALLOWED only, never TOWAFLOW_LAUNCH_TOKEN
            runner_pass = ProcessRunner(
                env_policy=EnvPolicy(mode="allowlist", pass_env=("FAKE_ALLOWED", "TOWAFLOW_LAUNCH_TOKEN"))
            )
            res_pass = runner_pass.run([sys.executable, "-c", code], cwd=self.cwd)
            data_pass = json.loads(res_pass.stdout)
            self.assertIsNone(data_pass["FAKE_SECRET_KEY"])
            self.assertEqual(data_pass["FAKE_ALLOWED"], "visible")
            self.assertIsNone(data_pass["TOWAFLOW_LAUNCH_TOKEN"])

            # inherit passes parent env except TOWAFLOW_LAUNCH_TOKEN
            runner_inherit = ProcessRunner(env_policy=EnvPolicy(mode="inherit"))
            res_inherit = runner_inherit.run([sys.executable, "-c", code], cwd=self.cwd)
            data_inherit = json.loads(res_inherit.stdout)
            self.assertEqual(data_inherit["FAKE_SECRET_KEY"], "secret")
            self.assertEqual(data_inherit["FAKE_ALLOWED"], "visible")
            self.assertIsNone(data_inherit["TOWAFLOW_LAUNCH_TOKEN"])

    def test_acp_client_applies_env_policy(self):
        out_file = self.cwd / "acp_env.json"
        code = (
            "import json, os, pathlib; "
            f"pathlib.Path({str(out_file)!r}).write_text(json.dumps(dict("
            "FAKE_SECRET_KEY=os.environ.get('FAKE_SECRET_KEY'), "
            "FAKE_ALLOWED=os.environ.get('FAKE_ALLOWED'), "
            "TOWAFLOW_LAUNCH_TOKEN=os.environ.get('TOWAFLOW_LAUNCH_TOKEN')"
            ")), encoding='utf-8')"
        )
        parent_env = {
            "FAKE_SECRET_KEY": "secret",
            "FAKE_ALLOWED": "visible",
            "TOWAFLOW_LAUNCH_TOKEN": "launch-secret",
        }
        with mock.patch.dict(os.environ, parent_env, clear=False):
            client = AcpClient(
                [sys.executable, "-c", code],
                self.cwd,
                env_policy=EnvPolicy(mode="allowlist", pass_env=("FAKE_ALLOWED", "TOWAFLOW_LAUNCH_TOKEN")),
            )
            client.start()
            try:
                rc = client.process.wait(timeout=5)
                self.assertEqual(rc, 0, client.stderr_tail)
            finally:
                client.stop()
        data = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertIsNone(data["FAKE_SECRET_KEY"])
        self.assertEqual(data["FAKE_ALLOWED"], "visible")
        self.assertIsNone(data["TOWAFLOW_LAUNCH_TOKEN"])


class StuckProcess:
    """A process that cannot be ended: it never reports an exit, and waiting for it times out."""

    pid = 4242
    returncode = None
    stdin = None
    stdout = None
    stderr = None

    def __init__(self):
        self.waits: list[float | None] = []

    def poll(self):
        return None

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if timeout is None:
            raise AssertionError("an unbounded wait")
        raise subprocess.TimeoutExpired("stuck", timeout)


class StuckTree:
    def __init__(self, process):
        self.process = process
        self.closed = False

    def terminate(self):
        return True

    def kill(self):
        return True

    def close(self):
        self.closed = True


class NeverEndingTests(unittest.TestCase):
    """A process the system does not end must not hold the caller."""

    def test_stopping_an_acp_client_returns_and_keeps_the_record_of_a_process_that_stays(self):
        registry = mock.Mock()
        client = AcpClient(["agent"], Path("."), registry=registry)
        process = StuckProcess()
        client.process, client._tree, client._record = process, StuckTree(process), object()

        started = time.monotonic()
        client.stop(grace_sec=0.2)

        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(all(wait is not None for wait in process.waits))
        self.assertTrue(client._tree.closed)  # the rest of the cleanup still ran
        registry.release.assert_not_called()  # the next start ends it

    def test_stopping_an_acp_client_forgets_a_process_that_ended(self):
        registry = mock.Mock()
        client = AcpClient(["agent"], Path("."), registry=registry)
        process = StuckProcess()
        process.poll = lambda: 0
        record = object()
        client.process, client._tree, client._record = process, StuckTree(process), record

        client.stop(grace_sec=0.2)

        registry.release.assert_called_once_with(record)

    def test_terminating_a_group_that_stays_does_not_wait_for_ever(self):
        process = StuckProcess()
        runner = ProcessRunner(terminate_grace_sec=0.1, poll_interval_sec=0.01)

        started = time.monotonic()
        runner._terminate_group(StuckTree(process))

        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(process.waits and all(wait is not None for wait in process.waits))
