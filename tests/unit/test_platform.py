import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from tests.support.waiters.polling import wait_until

# Structural exception: Linux loads _platform_posix; Windows kill fallback tests import _platform_win32 directly.
from towaflow.infra import _platform_win32, platform
from towaflow.infra.executables import resolve_argv

pytestmark = pytest.mark.domain_platform

POSIX = os.name != "nt"


@unittest.skipUnless(POSIX, "the POSIX reference implementation")
class PosixPlatformTests(unittest.TestCase):
    def test_a_running_process_is_alive_and_an_ended_one_is_not(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(child.kill)
        self.assertTrue(platform.pid_alive(child.pid))
        self.assertIsNotNone(platform.process_start_token(child.pid))
        child.kill()
        child.wait()
        self.assertFalse(platform.pid_alive(child.pid))
        self.assertIsNone(platform.process_start_token(child.pid))

    def test_the_start_token_of_a_live_process_is_stable(self):
        self.assertEqual(platform.process_start_token(os.getpid()), platform.process_start_token(os.getpid()))

    def test_a_process_is_ours_when_its_command_names_towaflow(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "towaflow"])
        self.addCleanup(child.kill)
        stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(stranger.kill)
        wait_until(
            lambda: platform.is_towaflow_process(child.pid),
            "child process cmdline to identify as towaflow",
            timeout=2.0,
            every=0.02,
        )
        self.assertFalse(platform.is_towaflow_process(stranger.pid))

    def test_is_towaflow_process_ignores_parent_directory_name_in_argv0(self):
        cases = [
            (b"/home/user/towaflow/.venv/bin/python\0-c\0import time; time.sleep(1)\0", False),
            (b"/home/user/towaflow/.venv/bin/towaflow\0start\0", True),
            (b"/usr/bin/python3\0-m\0towaflow\0start\0", True),
            (b"", False),
        ]
        for raw_cmdline, expected in cases:
            with (
                self.subTest(raw_cmdline=raw_cmdline),
                mock.patch("pathlib.Path.read_bytes", return_value=raw_cmdline),
            ):
                self.assertEqual(platform.is_towaflow_process(12345), expected)

    def test_a_process_tree_ends_the_children_of_the_process_too(self):
        code = (
            "import subprocess, sys, time\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "print(c.pid, flush=True)\n"
            "time.sleep(60)\n"
        )
        process = subprocess.Popen(
            [sys.executable, "-c", code], stdout=subprocess.PIPE, **platform.ProcessTree.popen_options()
        )
        tree = platform.ProcessTree(process)
        self.addCleanup(process.kill)
        grandchild = int(process.stdout.readline())
        self.assertTrue(tree.terminate())
        process.wait(timeout=10)

        def _grandchild_exited() -> bool:
            if not platform.pid_alive(grandchild):
                return True
            tree.kill()
            return False

        wait_until(_grandchild_exited, f"grandchild process {grandchild} to exit", timeout=10.0, every=0.05)
        tree.close()

    def test_a_file_lock_is_refused_while_another_descriptor_holds_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "x.lock"
            first = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            second = os.open(path, os.O_RDWR)
            self.addCleanup(os.close, first)
            self.addCleanup(os.close, second)
            platform.try_lock_fd(first)
            with self.assertRaises(OSError):
                platform.try_lock_fd(second)
            platform.unlock_fd(first)
            platform.try_lock_fd(second)

    def test_the_argv_is_started_as_given(self):
        self.assertEqual(resolve_argv(["agent", "--x"]), ("agent", "--x"))


class FakeProcess:
    def __init__(self, alive=True, wait_times_out=False):
        self.pid = 4321
        self.alive = alive
        self.wait_times_out = wait_times_out
        self.killed = False

    def poll(self):
        return None if self.alive else 0

    def wait(self, timeout=None):
        if self.wait_times_out:
            raise subprocess.TimeoutExpired("fake", timeout)
        self.alive = False
        return 0

    def kill(self):
        self.killed = True
        self.alive = False


class WindowsKillTests(unittest.TestCase):
    """ProcessTree.kill on Windows, with the system calls replaced (they exist only there)."""

    def tree(self, process, job):
        tree = object.__new__(_platform_win32.ProcessTree)
        tree.process = process
        tree._job = job
        return tree

    def kill(self, tree, *, job_result=True, taskkill_code=0, taskkill_error=None):
        k32 = mock.Mock()
        k32.TerminateJobObject.return_value = job_result
        run = mock.Mock(return_value=mock.Mock(returncode=taskkill_code), side_effect=taskkill_error)
        with (
            mock.patch.object(_platform_win32, "_k32", k32),
            mock.patch.object(_platform_win32.subprocess, "run", run),
        ):
            return tree.kill(), k32, run

    def test_the_job_object_ends_the_tree_without_taskkill(self):
        process = FakeProcess()
        ended, k32, run = self.kill(self.tree(process, job=7))

        self.assertTrue(ended)
        k32.TerminateJobObject.assert_called_once_with(7, 1)
        run.assert_not_called()

    def test_without_a_job_object_taskkill_ends_the_tree(self):
        process = FakeProcess()
        ended, k32, run = self.kill(self.tree(process, job=None))

        self.assertTrue(ended)
        k32.TerminateJobObject.assert_not_called()
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["taskkill", "/PID", "4321", "/T", "/F"])
        self.assertEqual(kwargs["timeout"], 5)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["creationflags"], 0x08000000)  # CREATE_NO_WINDOW
        self.assertFalse(process.killed)

    def test_a_failing_job_object_falls_back_to_taskkill(self):
        process = FakeProcess()
        ended, _, run = self.kill(self.tree(process, job=7), job_result=False)

        self.assertTrue(ended)
        run.assert_called_once()

    def test_a_process_that_survives_the_job_object_is_ended_with_taskkill(self):
        process = FakeProcess(wait_times_out=True)
        ended, _, run = self.kill(self.tree(process, job=7), job_result=True)

        self.assertTrue(ended)
        run.assert_called_once()

    def test_a_failing_taskkill_falls_back_to_ending_the_process_alone(self):
        process = FakeProcess()
        ended, _, _ = self.kill(self.tree(process, job=None), taskkill_code=128)

        self.assertTrue(ended)
        self.assertTrue(process.killed)

    def test_a_missing_taskkill_falls_back_to_ending_the_process_alone(self):
        process = FakeProcess()
        ended, _, _ = self.kill(self.tree(process, job=None), taskkill_error=FileNotFoundError("taskkill"))

        self.assertTrue(ended)
        self.assertTrue(process.killed)

    def test_a_process_that_is_already_gone_is_not_attacked_again(self):
        process = FakeProcess(alive=False)
        ended, _, run = self.kill(self.tree(process, job=None))

        self.assertFalse(ended)
        run.assert_not_called()
        self.assertFalse(process.killed)

    def test_orphans_are_ended_with_what_they_started(self):
        with (
            mock.patch.object(_platform_win32, "kill_process_tree", return_value=False) as tree,
            mock.patch.object(_platform_win32, "terminate_pid", return_value=True) as single,
        ):
            self.assertTrue(_platform_win32.terminate_process_tree(99))

        tree.assert_called_once_with(99)
        single.assert_called_once_with(99)
