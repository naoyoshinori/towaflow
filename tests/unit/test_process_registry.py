"""The process registry: what is recorded while a process runs, and what a restart ends."""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy import select

from tests.support.waiters.polling import wait_until
from towaflow.database import Database
from towaflow.database.tables import RunningProcessRow
from towaflow.execution.process_registry import ProcessRegistry, start_token
from towaflow.infra import platform
from towaflow.execution.process_runner import ProcessRunner

pytestmark = pytest.mark.domain_agent_acl

logging.getLogger("towaflow.processes").addHandler(logging.NullHandler())  # keep the test output quiet
LINUX = sys.platform.startswith("linux")


def spawn_group() -> subprocess.Popen:
    """A process in a session of its own, as the daemon starts Agents, with a child that stays in its group."""
    grandchild_code = "import os,time; print(f'ready:{os.getpid()}', flush=True); time.sleep(60)"
    code = f"import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',{grandchild_code!r}]); time.sleep(60)"
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=True)
    assert child.stdout is not None
    ready = child.stdout.readline().strip()
    child.stdout.close()
    assert ready.startswith("ready:"), f"spawn_group grandchild failed to signal readiness: {ready!r}"
    grandchild_pid = int(ready.split(":", 1)[1])
    assert grandchild_pid != child.pid, f"expected readiness signal from grandchild, got leader pid {child.pid}"
    return child


def gone(pgid: int, timeout: float = 5.0) -> bool:
    """Whether no member of the group is running any more (a zombie is not running)."""
    try:
        wait_until(lambda: not platform.group_alive(pgid), f"process group {pgid} to exit", timeout=timeout, every=0.05)
    except AssertionError:
        return False
    return True


class RegistryCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Database.create(Path(self.temporary.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        self.registry = ProcessRegistry(self.database)
        self.children: list[subprocess.Popen] = []
        self.addCleanup(self.reap)

    def reap(self):
        for child in self.children:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()

    def spawn(self) -> subprocess.Popen:
        child = spawn_group()
        self.children.append(child)
        threading.Thread(target=child.wait, daemon=True).start()  # reaped as init would reap an orphan
        return child

    def rows(self) -> list[tuple[int, str]]:
        with self.database.read() as session:
            return [(r.pid, r.purpose) for r in session.scalars(select(RunningProcessRow))]


@unittest.skipUnless(LINUX, "process identity is checked through /proc on Linux")
class OrphanTerminationTests(RegistryCase):
    def test_a_recorded_group_is_ended_and_forgotten(self):
        child = self.spawn()
        self.assertIsNotNone(self.registry.register(child.pid, "agent"))

        report = self.registry.terminate_orphans(grace_sec=2.0)

        self.assertEqual([(r["pid"], r["action"]) for r in report], [(child.pid, "terminated")])
        child.wait(timeout=5)
        self.assertTrue(gone(child.pid))  # the whole group, not only its leader
        self.assertEqual(self.rows(), [])

    def test_a_process_that_ignores_sigterm_is_killed(self):
        code = (
            "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('ready', flush=True); time.sleep(60)"
        )
        child = subprocess.Popen(
            [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=True
        )
        self.children.append(child)
        assert child.stdout is not None
        ready = child.stdout.readline().strip()
        child.stdout.close()
        self.assertEqual(ready, "ready")
        threading.Thread(target=child.wait, daemon=True).start()
        self.registry.register(child.pid, "acp")

        report = self.registry.terminate_orphans(grace_sec=0.3)

        self.assertEqual(report[0]["action"], "killed")
        child.wait(timeout=5)
        self.assertTrue(gone(child.pid))

    def test_a_reused_pid_is_not_signalled(self):
        child = self.spawn()
        self.registry.register(child.pid, "agent")
        with self.database.transaction() as session:
            for row in session.scalars(select(RunningProcessRow)):
                row.start_token = "linux:other-boot:1"  # as if the recorded process had ended and the pid been reused

        report = self.registry.terminate_orphans(grace_sec=0.2)

        self.assertEqual(report[0]["action"], "reused")
        self.assertIsNone(child.poll())  # still running
        self.assertFalse(gone(child.pid, timeout=0.3))
        self.assertEqual(self.rows(), [])  # the record is dropped all the same

    def test_members_of_a_group_whose_leader_has_ended_are_ended(self):
        child = self.spawn()
        self.registry.register(child.pid, "agent")
        os.kill(child.pid, signal.SIGKILL)  # only the leader; its child stays in the group
        child.wait(timeout=5)

        report = self.registry.terminate_orphans(grace_sec=1.0)

        self.assertEqual(report[0]["action"], "terminated")
        self.assertTrue(gone(child.pid))

    def test_a_group_that_has_ended_is_just_forgotten(self):
        child = self.spawn()
        self.registry.register(child.pid, "agent")
        os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=5)
        self.assertTrue(gone(child.pid))

        report = self.registry.terminate_orphans()

        self.assertEqual(report[0]["action"], "gone")
        self.assertEqual(self.rows(), [])

    def test_nothing_recorded_means_nothing_done(self):
        self.assertEqual(self.registry.terminate_orphans(), [])


@unittest.skipUnless(LINUX, "process identity is checked through /proc on Linux")
class StartUpTests(unittest.TestCase):
    def test_the_daemon_ends_what_an_earlier_daemon_left_before_it_serves(self):
        from towaflow.app import create_app
        from towaflow.initialize import initialize_home

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            initialize_home(home)
            database = Database(home / "towaflow.db")
            child = spawn_group()  # started by a daemon that was killed: nobody watches it
            threading.Thread(target=child.wait, daemon=True).start()
            try:
                ProcessRegistry(database).register(child.pid, "agent")
                database.close()

                app = create_app(home=home, environ={"TOWAFLOW_HOME": str(home), "TOWAFLOW_LAUNCH_TOKEN": "launch"})

                self.assertTrue(gone(child.pid))
                database = Database(home / "towaflow.db")
                with database.read() as session:
                    self.assertEqual(list(session.scalars(select(RunningProcessRow))), [])
                database.close()
                del app
            finally:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(child.pid, signal.SIGKILL)


class RegisterTests(RegistryCase):
    def test_an_unidentifiable_process_is_not_recorded(self):
        with mock.patch("towaflow.execution.process_registry.start_token", return_value=None):
            self.assertIsNone(self.registry.register(os.getpid(), "agent"))
        self.assertEqual(self.rows(), [])

    def test_a_database_failure_does_not_stop_the_work(self):
        with (
            mock.patch.object(self.database, "transaction", side_effect=RuntimeError("database is closed")),
            self.assertLogs("towaflow.processes", "WARNING"),
        ):
            self.assertIsNone(self.registry.register(os.getpid(), "agent"))
            self.registry.release(1)  # must not raise

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_the_token_of_a_live_process_is_stable_and_differs_between_processes(self):
        child = self.spawn()
        self.assertEqual(start_token(child.pid), start_token(child.pid))
        self.assertNotEqual(start_token(child.pid), start_token(os.getpid()))

    def test_the_token_of_a_missing_process_is_none(self):
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        self.assertIsNone(start_token(child.pid))


class RunnerRecordTests(RegistryCase):
    @unittest.skipUnless(LINUX, "needs /proc")
    def test_a_run_is_recorded_while_it_lasts_and_removed_when_it_ends(self):
        runner = ProcessRunner(terminate_grace_sec=0.1, poll_interval_sec=0.01, registry=self.registry)
        seen: list[tuple[int, str]] = []
        release_file = Path(self.temporary.name) / "release.flag"
        code = (
            "import pathlib, time\n"
            f"flag = pathlib.Path({str(release_file)!r})\n"
            "deadline = time.monotonic() + 10.0\n"
            "while not flag.exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.01)\n"
        )

        def watch(_stream, _text):
            pass

        def look():
            try:
                with contextlib.suppress(AssertionError):
                    found = wait_until(self.rows, "running process row to be recorded", timeout=5.0, every=0.01)
                    seen.extend(found)
            finally:
                release_file.write_text("1", encoding="utf-8")

        watcher = threading.Thread(target=look)
        watcher.start()
        result = runner.run(
            [sys.executable, "-c", code], cwd=Path(self.temporary.name), purpose="workflow", on_output=watch
        )
        watcher.join()

        self.assertEqual(result.status, "exited")
        self.assertEqual([purpose for _, purpose in seen], ["workflow"])
        self.assertEqual(self.rows(), [])

    @unittest.skipUnless(LINUX, "needs /proc")
    def test_a_cancelled_run_leaves_no_record(self):
        from threading import Event, Timer

        runner = ProcessRunner(terminate_grace_sec=0.1, poll_interval_sec=0.01, registry=self.registry)
        cancel = Event()
        Timer(0.3, cancel.set).start()
        result = runner.run(
            [sys.executable, "-c", "import time; time.sleep(30)"], cwd=Path(self.temporary.name), cancel=cancel
        )
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(self.rows(), [])

    def test_a_run_that_cannot_start_leaves_no_record(self):
        runner = ProcessRunner(registry=self.registry)
        result = runner.run(["/nonexistent/program"], cwd=Path(self.temporary.name))
        self.assertEqual(result.status, "start_error")
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
