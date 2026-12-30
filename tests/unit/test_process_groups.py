"""Contract tests for shared process-group lifecycle management and worker teardown safety net (Phase 2-B1)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

import pytest

from tests.support import levels
from tests.support.drivers import cli as cli_driver
from tests.support.drivers.cli import run_cli
from tests.support.env import daemon as daemon_env
from tests.support.env.process_groups import (
    _DEFAULT_REGISTRY,
    TAG,
    ProcessGroupRegistry,
    alive,
    tagged_processes,
    unregister_tag,
)
from tests.support.waiters.polling import wait_until

pytestmark = pytest.mark.domain_agent_acl

REPO_ROOT = Path(__file__).resolve().parents[2]
LINUX_ONLY = unittest.skipUnless(sys.platform.startswith("linux"), "Process-group /proc checks require Linux")


def _wait_for_file(path: Path, timeout: float = 5.0) -> str:
    def _read_non_empty() -> str | None:
        if not path.exists():
            return None
        text = path.read_text(encoding="utf-8").strip()
        return text or None

    return wait_until(_read_non_empty, f"{path} to be written", timeout=timeout, every=0.02)


@LINUX_ONLY
class ProcessGroupRegistryContractTests(unittest.TestCase):
    def test_registry_tracks_pgid_pid_tag_is_idempotent_and_preserves_unrelated_processes(self) -> None:
        registry = ProcessGroupRegistry()
        tag_owned = f"pg-owned-{uuid.uuid4().hex}"
        tag_other = f"pg-other-{uuid.uuid4().hex}"

        env_owned = {**os.environ, TAG: tag_owned}
        env_other = {**os.environ, TAG: tag_other}

        owned = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], env=env_owned, start_new_session=True
        )
        unrelated = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"], env=env_other, start_new_session=True
        )
        try:
            entry = registry.register_process(owned, tag=tag_owned, label="owned-test")
            self.assertEqual(entry.pid, owned.pid)
            self.assertEqual(entry.pgid, owned.pid)
            self.assertEqual(entry.tag, tag_owned)

            groups, _ = registry.snapshot()
            self.assertEqual(groups, [entry])

            # Terminate twice + reap_all twice: must be idempotent and leave unrelated process untouched
            self.assertEqual(registry.terminate_group(entry, grace_sec=1.0, reap_tag=True), [])
            self.assertEqual(registry.terminate_group(entry, grace_sec=1.0, reap_tag=True), [])
            self.assertEqual(registry.reap_all(grace_sec=1.0), [])
            self.assertEqual(registry.reap_all(grace_sec=1.0), [])

            self.assertFalse(alive(owned.pid))
            self.assertEqual(tagged_processes(tag_owned), [])
            self.assertTrue(alive(unrelated.pid))
        finally:
            cleanup_reg = ProcessGroupRegistry()
            cleanup_entry = cleanup_reg.register_process(unrelated, tag=tag_other)
            cleanup_reg.terminate_group(cleanup_entry, grace_sec=1.0, force=True, reap_tag=True)

    def test_terminate_group_sends_sigterm_first_for_cooperative_process(self) -> None:
        registry = ProcessGroupRegistry()
        tag = f"pg-term-{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as tmpdir:
            ready = Path(tmpdir) / "ready.txt"
            marker = Path(tmpdir) / "sigterm.txt"
            script = (
                "import pathlib, signal, sys, time\n"
                f"ready = pathlib.Path({str(ready)!r})\n"
                f"marker = pathlib.Path({str(marker)!r})\n"
                "def on_term(signum, frame):\n"
                "    marker.write_text('got-sigterm', encoding='utf-8')\n"
                "    sys.exit(0)\n"
                "signal.signal(signal.SIGTERM, on_term)\n"
                "ready.write_text('ok', encoding='utf-8')\n"
                "time.sleep(60)\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-c", script],
                env={**os.environ, TAG: tag},
                start_new_session=True,
            )
            entry = registry.register_process(proc, tag=tag, label="coop")
            _wait_for_file(ready)
            self.assertEqual(registry.terminate_group(entry, grace_sec=3.0, reap_tag=True), [])
            self.assertEqual(marker.read_text(encoding="utf-8"), "got-sigterm")
            self.assertEqual(proc.returncode, 0)
            self.assertFalse(alive(proc.pid))

    def test_terminate_group_escalates_to_sigkill_and_reaps_detached_descendant(self) -> None:
        registry = ProcessGroupRegistry()
        tag = f"pg-kill-{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as tmpdir:
            pid_file = Path(tmpdir) / "grandchild.pid"
            pid_tmp = Path(tmpdir) / "grandchild.pid.tmp"
            grandchild_script = (
                "import os, pathlib, signal, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"tmp = pathlib.Path({str(pid_tmp)!r})\n"
                "tmp.write_text(str(os.getpid()), encoding='utf-8')\n"
                f"tmp.replace(pathlib.Path({str(pid_file)!r}))\n"
                "time.sleep(60)\n"
            )
            script = (
                "import signal, subprocess, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"subprocess.Popen([sys.executable, '-c', {grandchild_script!r}], start_new_session=True)\n"
                "time.sleep(60)\n"
            )
            proc = subprocess.Popen(
                [sys.executable, "-c", script],
                env={**os.environ, TAG: tag},
                start_new_session=True,
            )
            entry = registry.register_process(proc, tag=tag, label="stubborn")
            grandchild_pid = int(_wait_for_file(pid_file))
            self.assertTrue(alive(grandchild_pid))
            self.assertIn(grandchild_pid, tagged_processes(tag))

            remaining = registry.terminate_group(entry, grace_sec=0.3, reap_tag=True)
            self.assertEqual(remaining, [])
            self.assertFalse(alive(proc.pid))
            self.assertFalse(alive(grandchild_pid))
            self.assertEqual(tagged_processes(tag), [])

    def test_run_cli_timeout_reaps_child_and_detached_descendant(self) -> None:
        tag = f"pg-cli-{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_pkg = Path(tmpdir) / "towaflow"
            fake_pkg.mkdir()
            pid_file = Path(tmpdir) / "grandchild.pid"
            pid_tmp = Path(tmpdir) / "grandchild.pid.tmp"
            (fake_pkg / "__init__.py").write_text("", encoding="utf-8")
            (fake_pkg / "__main__.py").write_text(
                "import pathlib, signal, subprocess, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "child = subprocess.Popen(\n"
                "    [sys.executable, '-c', "
                "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],\n"
                "    start_new_session=True,\n"
                ")\n"
                f"tmp = pathlib.Path({str(pid_tmp)!r})\n"
                "tmp.write_text(str(child.pid), encoding='utf-8')\n"
                f"tmp.replace(pathlib.Path({str(pid_file)!r}))\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )
            env = {**os.environ, "PYTHONPATH": tmpdir, TAG: tag}
            with self.assertRaises(subprocess.TimeoutExpired):
                run_cli(env, "hang", timeout=1.5)

            grandchild_pid = int(_wait_for_file(pid_file, timeout=2.0))
            self.assertFalse(alive(grandchild_pid))
            self.assertEqual(tagged_processes(tag), [])

    def test_pytest_sessionfinish_safety_net_reaps_leaked_group_in_direct_and_xdist_runs(self) -> None:
        for mode, extra_args in (
            ("direct-timeout", ["--timeout=1"]),
            ("xdist-worker-failure", ["-n", "1"]),
            ("xdist-worker-timeout", ["-n", "1", "--timeout=1"]),
        ):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmpdir:
                tag = f"pg-pytest-{mode}-{uuid.uuid4().hex}"
                pid_file = Path(tmpdir) / "pids.txt"
                pid_tmp = Path(tmpdir) / "pids.txt.tmp"
                test_file = Path(tmpdir) / "test_leak_safety_net.py"
                body = "time.sleep(10)" if "timeout" in mode else "raise AssertionError('aborted mid-body')"
                test_file.write_text(
                    "import os, pathlib, subprocess, sys, time\n"
                    "import pytest\n"
                    "from tests.support.env.process_groups import TAG, register_process, register_tag\n"
                    "\n"
                    "@pytest.mark.layer_unit\n"
                    "@pytest.mark.fast\n"
                    "@pytest.mark.domain_agent_acl\n"
                    "def test_spawn_without_teardown():\n"
                    f"    tag = {tag!r}\n"
                    "    register_tag(tag)\n"
                    "    proc = subprocess.Popen(\n"
                    "        [sys.executable, '-c', 'import time; time.sleep(60)'],\n"
                    "        env={**os.environ, TAG: tag},\n"
                    "        start_new_session=True,\n"
                    "    )\n"
                    "    register_process(proc, tag=tag, label='leaked')\n"
                    f"    tmp = pathlib.Path({str(pid_tmp)!r})\n"
                    "    tmp.write_text(str(proc.pid), encoding='utf-8')\n"
                    f"    tmp.replace(pathlib.Path({str(pid_file)!r}))\n"
                    f"    {body}\n",
                    encoding="utf-8",
                )
                env = {**os.environ, "PYTHONPATH": f"{REPO_ROOT / 'src'}{os.pathsep}{REPO_ROOT}"}
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "-c",
                        str(REPO_ROOT / "pyproject.toml"),
                        "--confcutdir",
                        str(REPO_ROOT),
                        "-p",
                        "tests.conftest",
                        *extra_args,
                        str(test_file),
                    ],
                    cwd=REPO_ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                leaked_pid = int(_wait_for_file(pid_file, timeout=2.0))
                self.assertFalse(
                    alive(leaked_pid), f"Process {leaked_pid} survived {mode}: {proc.stdout}\n{proc.stderr}"
                )
                self.assertEqual(tagged_processes(tag), [])

    def test_daemon_cli_timeout_reaps_child_and_detached_descendant(self) -> None:
        tag = f"pg-daemon-cli-{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_pkg = Path(tmpdir) / "towaflow"
            fake_pkg.mkdir()
            pid_file = Path(tmpdir) / "grandchild.pid"
            pid_tmp = Path(tmpdir) / "grandchild.pid.tmp"
            (fake_pkg / "__init__.py").write_text("", encoding="utf-8")
            (fake_pkg / "__main__.py").write_text(
                "import pathlib, signal, subprocess, sys, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "child = subprocess.Popen(\n"
                "    [sys.executable, '-c', "
                "'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],\n"
                "    start_new_session=True,\n"
                ")\n"
                f"tmp = pathlib.Path({str(pid_tmp)!r})\n"
                "tmp.write_text(str(child.pid), encoding='utf-8')\n"
                f"tmp.replace(pathlib.Path({str(pid_file)!r}))\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )
            daemon_root = Path(tmpdir) / "daemon-root"
            daemon_root.mkdir()
            daemon = daemon_env.Daemon(daemon_root, tag)
            with (
                mock.patch.object(daemon_env, "SOURCE", Path(tmpdir)),
                mock.patch.object(daemon_env, "REQUEST_TIMEOUT", 1.5),
                self.assertRaises(subprocess.TimeoutExpired),
            ):
                daemon.cli("hang")

            grandchild_pid = int(_wait_for_file(pid_file, timeout=2.0))
            self.assertFalse(alive(grandchild_pid))
            self.assertEqual(tagged_processes(tag), [])

    def test_run_cli_raises_and_retains_tag_when_cleanup_leaves_stragglers(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_pkg = Path(tmpdir) / "towaflow"
            fake_pkg.mkdir()
            (fake_pkg / "__init__.py").write_text("", encoding="utf-8")
            (fake_pkg / "__main__.py").write_text(
                "import sys, time\nif 'hang' in sys.argv: time.sleep(10)\n", encoding="utf-8"
            )
            base_env = {k: v for k, v in os.environ.items() if k != TAG}
            base_env["PYTHONPATH"] = tmpdir

            _, tags_before = _DEFAULT_REGISTRY.snapshot()
            try:
                with (
                    mock.patch.object(cli_driver, "terminate_tagged", return_value=[999999]),
                    self.assertRaises(AssertionError) as normal_err,
                ):
                    run_cli(base_env, "ok", timeout=5.0)
                self.assertIn("999999", str(normal_err.exception))
                _, tags_after_normal = _DEFAULT_REGISTRY.snapshot()
                leaked_normal = set(tags_after_normal) - set(tags_before)
                self.assertEqual(len(leaked_normal), 1)
                for t in leaked_normal:
                    unregister_tag(t)

                real_terminate_group = cli_driver.terminate_group

                def terminate_with_straggler(*args, **kwargs):
                    real_terminate_group(*args, **kwargs)
                    return [888888]

                with (
                    mock.patch.object(cli_driver, "terminate_group", side_effect=terminate_with_straggler),
                    self.assertRaises(AssertionError) as timeout_err,
                ):
                    run_cli(base_env, "hang", timeout=0.2)
                self.assertIn("888888", str(timeout_err.exception))
                _, tags_after_timeout = _DEFAULT_REGISTRY.snapshot()
                leaked_timeout = set(tags_after_timeout) - set(tags_before)
                self.assertEqual(len(leaked_timeout), 1)
                for t in leaked_timeout:
                    unregister_tag(t)
            finally:
                _, current_tags = _DEFAULT_REGISTRY.snapshot()
                for t in set(current_tags) - set(tags_before):
                    unregister_tag(t)

    def test_reap_all_retains_tag_when_stragglers_remain(self) -> None:
        registry = ProcessGroupRegistry()
        tag = f"pg-stubborn-tag-{uuid.uuid4().hex}"
        registry.register_tag(tag)
        with mock.patch.object(registry, "terminate_tagged", return_value=[777777]):
            remaining = registry.reap_all(grace_sec=0.1)
        self.assertEqual(remaining, [777777])
        _, tags = registry.snapshot()
        self.assertIn(tag, tags)


class WatchdogRetirementTests(unittest.TestCase):
    def test_arm_watchdog_is_retired_and_deep_attaches_pytest_marker(self) -> None:
        self.assertFalse(hasattr(levels, "arm_watchdog"))
        self.assertFalse(hasattr(levels, "enable_pytest_mode"))

        @levels.deep
        class SampleDeep(unittest.TestCase):
            def test_noop(self) -> None:
                pass

        self.assertTrue(getattr(SampleDeep, "_towaflow_deep", False))
        self.assertFalse(getattr(SampleDeep, "__unittest_skip__", False))
        self.assertIn("deep", {m.name for m in getattr(SampleDeep, "pytestmark", [])})
