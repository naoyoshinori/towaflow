"""Setup, the Daemon commands and the configuration, through the command line.

Specification: docs/cli.md, docs/configuration.md. Every test runs ``towaflow`` as a subprocess on a state directory of
its own (``CliCase``); a daemon a test starts is stopped and reaped when the test ends.
"""

from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tomllib

import pytest

from tests.e2e.harness import tagged_processes, wait_until
from tests.support.cli import CliCase, run_cli
from tests.support.levels import deep

pytestmark = [pytest.mark.daemon_setup, pytest.mark.domain_platform]

WAIT = 30  # seconds for a daemon to appear or to go


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@deep
class DaemonCase(CliCase):
    """What a scenario needs to look at a daemon it started through the CLI."""

    def daemon_info(self) -> dict:
        return json.loads((self.home / "daemon.json").read_text(encoding="utf-8"))

    def api_status(self, port: int, token: str) -> int:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.request("GET", "/api/v1/status", headers={"Authorization": f"Bearer {token}"})
            return connection.getresponse().status
        finally:
            connection.close()

    def start_detached(self, *options: str, **env: str):
        if not (self.home / "towaflow.db").exists():
            self.assertEqual(self.cli("init").code, 0)
        done = self.cli("start", "-d", *options, **env)
        self.assertEqual(done.code, 0, done.err)
        return done

    def spawn(self, *args: str, new_session: bool = False) -> subprocess.Popen:
        """A command that keeps running while the test talks to it; it is killed and its pipes closed afterwards."""
        process = subprocess.Popen(
            [sys.executable, "-m", "towaflow", *args],
            env=self.env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=new_session,
            # a shell that starts the test run in the background leaves SIGINT ignored, and Python then never turns
            # Ctrl-C into KeyboardInterrupt: the command under test must see the default, as at a terminal
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )

        def end() -> None:
            if process.poll() is None:
                process.kill()
            process.wait()
            for pipe in (process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()

        self.addCleanup(end)
        return process

    def assertNoDaemonRuns(self) -> None:
        wait_until(lambda: not tagged_processes(self.tag), "every process of the test to be gone", WAIT)


@deep
class InitTests(CliCase):
    def test_init_creates_the_home_with_a_database_and_a_configuration_with_the_four_sections(self):
        done = self.cli("init")

        self.assertEqual(done.code, 0, done.err)
        self.assertIn("initialised", done.out)
        self.assertIn("towaflow start", done.out)  # the next step
        self.assertTrue((self.home / "towaflow.db").is_file())
        config = tomllib.loads((self.home / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(sorted(config), ["daemon", "logging", "security", "ui"])

    def test_the_generated_configuration_lists_every_documented_key_at_its_default_with_comments(self):
        self.cli("init")
        text = (self.home / "config.toml").read_text(encoding="utf-8")

        config = tomllib.loads(text)

        self.assertEqual(
            config,
            {
                "daemon": {
                    "host": "127.0.0.1",
                    "port": 8765,
                    "allowed_hosts": ["localhost", "127.0.0.1", "[::1]"],
                },
                "security": {"session_lifetime_hours": 12, "session_idle_minutes": 60, "env_policy": "allowlist"},
                "logging": {"level": "INFO", "max_file_mib": 20, "backup_count": 5},
                "ui": {"enabled": True},
            },
        )  # every key of docs/configuration.md, with optional keys commented out
        for commented in ("# allow_from =", "# proxy_from =", "# tls_cert =", "# tls_key =", "# pass_env =",
                          "# directory =", "# allowed_origins ="):  # fmt: skip
            self.assertIn(commented, text)
        self.assertGreaterEqual(sum(1 for line in text.splitlines() if line.startswith("#")), 10)  # it is commented

    def test_the_generated_configuration_is_accepted_as_it_is(self):
        self.cli("init")

        done = self.cli("start", "-d", "--port", "0")  # the port in the file is overridden only to avoid a clash

        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(self.cli("status").code, 0)

    def test_init_never_writes_environment_values_to_the_configuration(self):
        self.cli("init", TOWAFLOW_LAUNCH_TOKEN="a-launch-token-that-must-not-be-saved")

        for path in self.home.iterdir():
            self.assertNotIn(b"a-launch-token-that-must-not-be-saved", path.read_bytes(), path.name)

    def test_init_is_idempotent_and_does_not_replace_the_database_or_the_configuration(self):
        self.cli("init")
        config = self.home / "config.toml"
        config.write_text(config.read_text(encoding="utf-8") + "\n# kept\n", encoding="utf-8")
        inode, content = (self.home / "towaflow.db").stat().st_ino, config.read_text(encoding="utf-8")

        again = self.cli("init")

        self.assertEqual(again.code, 0, again.err)
        self.assertIn("already initialised", again.out)
        self.assertEqual((self.home / "towaflow.db").stat().st_ino, inode)
        self.assertEqual(config.read_text(encoding="utf-8"), content)

    def test_init_with_an_invalid_configuration_fails_and_creates_no_database(self):
        for bad_config in (
            "[retention]\ndays = 30\n",
            '[daemon]\nallowed_hosts = ["bad host"]\n',
            '[daemon]\ntls_cert = "missing.pem"\ntls_key = "missing.key"\n',
        ):
            with self.subTest(bad_config=bad_config):
                self.write_config(bad_config)

                done = self.cli("init")

                self.assertEqual((done.code, done.out), (1, ""))
                self.assertTrue(done.err.startswith("error:"), done.err)
                self.assertFalse((self.home / "towaflow.db").exists())

    def test_init_does_not_start_a_daemon(self):
        self.cli("init")

        self.assertEqual(self.cli("status").code, 3)
        self.assertFalse((self.home / "daemon.json").exists())


@deep
class DoctorTests(CliCase):
    def test_a_fresh_installation_has_no_problems(self):
        self.cli("init")

        done = self.cli("doctor")

        self.assertEqual(done.code, 0, done.err)
        self.assertIn("No problems found", done.out)

    def test_a_corrupt_database_file_is_a_problem(self):
        self.cli("init")
        (self.home / "towaflow.db").write_bytes(os.urandom(300))

        done = self.cli("doctor")

        self.assertEqual(done.code, 1)
        self.assertIn("[FAIL]", done.out)
        self.assertNotIn("Traceback", done.err)

    def test_a_missing_database_is_a_problem_and_doctor_creates_nothing(self):
        done = self.cli("doctor")

        self.assertEqual(done.code, 1)
        self.assertIn("[FAIL]", done.out)
        self.assertFalse(self.home.exists())

    def test_an_invalid_configuration_is_reported_by_doctor(self):
        self.cli("init")
        (self.home / "config.toml").write_text("[daemon]\nport = 70000\n", encoding="utf-8")

        done = self.cli("doctor")

        self.assertEqual(done.code, 1)
        self.assertIn("[FAIL] configuration:", done.out)
        self.assertIn("[ok  ] database integrity", done.out)
        self.assertIn("1 problem(s) found.", done.out)


class DaemonLifecycleTests(DaemonCase):
    def test_start_detached_publishes_the_daemon_and_status_agrees_with_it(self):
        started = self.start_detached("--port", "0")

        info = self.daemon_info()
        self.assertIn("TowaFlow is running", started.out)
        self.assertIn(str(info["pid"]), started.out)
        self.assertIn(f"http://127.0.0.1:{info['port']}", started.out)
        self.assertIn(f"http://localhost:{info['port']}", started.out)
        status = self.cli("status")
        self.assertEqual(status.code, 0)
        self.assertIn(str(info["pid"]), status.out)
        self.assertEqual(self.api_status(info["port"], info["startup_token"]), 200)

    def test_start_does_not_initialise_a_missing_installation(self):
        for command in (("start", "-d", "--port", "0"), ("start", "--port", "0")):
            with self.subTest(command=command):
                done = self.cli(*command)

                self.assertEqual(done.code, 1)
                self.assertTrue(done.err.startswith("error:"), done.err)
                self.assertFalse(self.home.exists(), list(self.home.iterdir()) if self.home.exists() else [])
                self.assertEqual(tagged_processes(self.tag), [])

    def test_a_second_start_is_refused_and_the_first_daemon_keeps_running(self):
        self.start_detached("--port", "0")
        pid = self.daemon_info()["pid"]

        again = self.cli("start", "-d", "--port", "0")

        self.assertEqual(again.code, 1)
        self.assertTrue(again.err.startswith("error:"), again.err)
        self.assertIn("already running", again.err)
        self.assertEqual(self.daemon_info()["pid"], pid)

    def test_stop_waits_for_the_daemon_to_finish_and_leaves_no_process(self):
        self.start_detached("--port", "0")
        info = self.daemon_info()

        stopped = self.cli("stop")

        self.assertEqual(stopped.code, 0, stopped.err)
        self.assertIn("stopped", stopped.out)
        self.assertEqual(self.cli("status").code, 3)
        self.assertEqual(self.cli("status").out.strip(), "not running")
        self.assertNoDaemonRuns()
        with self.assertRaises(OSError):
            self.api_status(info["port"], info["startup_token"])

    def test_stop_without_a_daemon_succeeds_and_says_so(self):
        self.cli("init")

        done = self.cli("stop")

        self.assertEqual(done.code, 0, done.err)
        self.assertIn("no daemon is running", done.out)

    def test_restart_replaces_a_running_daemon_and_starts_one_when_none_runs(self):
        self.cli("init")
        self.write_config("[daemon]\nport = 0\n")
        first = self.cli("restart")
        self.assertEqual(first.code, 0, first.err)
        old = self.daemon_info()

        second = self.cli("restart")

        self.assertEqual(second.code, 0, second.err)
        new = self.daemon_info()
        self.assertNotEqual(new["pid"], old["pid"])
        self.assertEqual(self.api_status(new["port"], new["startup_token"]), 200)
        self.assertEqual(self.cli("status").code, 0)
        self.assertEqual(len(tagged_processes(self.tag)), 1)  # the old one is gone

    def test_start_and_restart_reject_unsupported_flags(self):
        self.cli("init")
        for args in (
            ("start", "--allowed-host", "a.example"),
            ("start", "--allow-from", "10.0.0.0/8"),
            ("start", "--proxy-from", "127.0.0.1"),
            ("start", "--behind-proxy"),
            ("start", "--tls-cert", "a.pem"),
            ("start", "--tls-key", "a.key"),
            ("restart", "--port", "0"),
            ("restart", "--host", "127.0.0.1"),
        ):
            with self.subTest(args=args):
                done = self.cli(*args)
                self.assertEqual(done.code, 2, (done.out, done.err))

    def test_a_daemon_that_was_killed_is_reported_as_not_running_and_can_be_started_again(self):
        self.start_detached("--port", "0")
        os.kill(self.daemon_info()["pid"], signal.SIGKILL)  # no shutdown handler runs
        wait_until(lambda: not tagged_processes(self.tag), "the daemon to be gone", WAIT)

        status = self.cli("status")
        stopped = self.cli("stop")
        restarted = self.cli("start", "-d", "--port", "0")

        self.assertEqual((status.code, status.out.strip()), (3, "not running"))
        self.assertEqual(stopped.code, 0, stopped.err)
        self.assertEqual(restarted.code, 0, restarted.err)
        self.assertEqual(self.cli("status").code, 0)

    def test_a_foreground_daemon_stops_cleanly_on_ctrl_c(self):
        self.cli("init")
        process = self.spawn("start", "--port", "0", new_session=True)
        wait_until(lambda: (self.home / "daemon.json").exists() or process.poll() is not None, "the daemon", WAIT)
        self.assertIsNone(process.poll(), "the foreground daemon exited early")

        os.killpg(process.pid, signal.SIGINT)
        _, err = process.communicate(timeout=WAIT)

        self.assertEqual(process.returncode, 0, err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.cli("status").code, 3)
        self.assertNoDaemonRuns()

    def test_restart_with_invalid_config_keeps_the_running_daemon_alive(self):
        self.cli("init")
        self.write_config("[daemon]\nport = 0\n")
        self.start_detached()
        old = self.daemon_info()

        self.write_config("[retention]\ndays = 30\n")
        failed = self.cli("restart")

        self.assertEqual(failed.code, 1)
        self.assertTrue(failed.err.startswith("error:"), failed.err)
        self.assertEqual(self.daemon_info()["pid"], old["pid"])
        self.assertEqual(self.api_status(old["port"], old["startup_token"]), 200)
        self.assertEqual(self.cli("status").code, 0)

    def test_stale_daemon_file_with_reused_live_pid_is_treated_as_not_running(self):
        self.cli("init")
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(lambda: (sleeper.kill(), sleeper.wait()))
        (self.home / "daemon.json").write_text(
            json.dumps(
                {
                    "port": 8765,
                    "pid": sleeper.pid,
                    "startup_token": "stale",
                    "connect": "127.0.0.1",
                    "scheme": "http",
                    "start_token": "not-the-sleeper-process",
                }
            ),
            encoding="utf-8",
        )

        self.assertEqual(self.cli("status").code, 3)
        stopped = self.cli("stop")
        self.assertEqual(stopped.code, 0, stopped.err)
        self.assertIn("removed a stale file", stopped.out)
        self.assertIsNone(sleeper.poll())  # unrelated process untouched
        self.write_config("[daemon]\nport = 0\n")
        restarted = self.cli("restart")
        self.assertEqual(restarted.code, 0, restarted.err)
        self.assertEqual(self.cli("status").code, 0)

    def test_failed_detached_start_excludes_prior_daemon_log_lines(self):
        self.cli("init")
        log_path = self.home / "daemon.log"
        log_path.write_text("stale-prior-failure-marker\n", encoding="utf-8")
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        self.addCleanup(blocker.close)
        occupied_port = blocker.getsockname()[1]
        self.write_config(f"[daemon]\nport = {occupied_port}\n")

        failed = self.cli("start", "-d")

        self.assertEqual(failed.code, 1)
        self.assertNotIn("stale-prior-failure-marker", failed.err)
        self.assertIn("cannot bind", failed.err)


class ConsoleLogTests(DaemonCase):
    def test_a_foreground_daemon_writes_its_log_to_standard_output_as_well(self):
        self.cli("init")

        process = self.spawn("start", "--port", "0", new_session=True)
        wait_until(lambda: (self.home / "daemon.json").exists() or process.poll() is not None, "the daemon", WAIT)
        os.killpg(process.pid, signal.SIGINT)
        out, _ = process.communicate(timeout=WAIT)

        self.assertIn("TowaFlow is running", out)
        self.assertIn("Daemon started", out)  # the log on the console, whatever the output is connected to
        self.assertIn("Daemon started", (self.home / "daemon.log").read_text(encoding="utf-8"))

    def test_a_detached_daemon_shows_nothing_and_keeps_the_address_out_of_the_log(self):
        done = self.start_detached("--port", "0")

        log = (self.home / "daemon.log").read_text(encoding="utf-8")
        self.assertNotIn("Daemon started", done.out)  # what the command prints is its own message, not the log
        self.assertIn("Daemon started", log)
        self.assertNotIn(self.daemon_info()["startup_token"], log)  # the launch token never reaches the log


class DaemonLogTests(DaemonCase):
    def test_logs_shows_the_daemon_log_with_or_without_a_running_daemon(self):
        self.start_detached("--port", "0")
        running = self.cli("logs")
        self.cli("stop")

        stopped = self.cli("logs")

        for done in (running, stopped):
            self.assertEqual(done.code, 0, done.err)
            self.assertIn("Daemon started", done.out)
        self.assertEqual(stopped.out, (self.home / "daemon.log").read_text(encoding="utf-8"))

    def test_logs_without_a_log_file_is_an_operational_error(self):
        self.cli("init")

        done = self.cli("logs")

        self.assertEqual(done.code, 1)
        self.assertTrue(done.err.startswith("error:"), done.err)
        self.assertIn("daemon log", done.err)

    def test_logs_shows_latest_lines_by_default_and_honors_lines_option(self):
        self.cli("init")
        log = self.home / "daemon.log"
        log.write_text("".join(f"line-{i}\n" for i in range(1, 151)), encoding="utf-8")

        default_out = self.cli("logs")
        self.assertEqual(default_out.code, 0, default_out.err)
        self.assertEqual(default_out.out.splitlines(), [f"line-{i}" for i in range(51, 151)])

        short_out = self.cli("logs", "-n", "5")
        self.assertEqual(short_out.code, 0, short_out.err)
        self.assertEqual(short_out.out.splitlines(), [f"line-{i}" for i in range(146, 151)])

        bad_lines = self.cli("logs", "--lines", "0")
        self.assertEqual(bad_lines.code, 2)

        removed_follow = self.cli("logs", "--follow")
        self.assertEqual(removed_follow.code, 2)

    def test_a_closed_pipe_ends_the_command_without_a_traceback(self):
        self.cli("init")
        (self.home / "daemon.log").write_text("a log line of some length\n" * 200_000, encoding="utf-8")
        process = self.spawn("logs", "-n", "200000")

        process.stdout.readline()
        process.stdout.close()  # what `towaflow logs | head -1` does
        err = process.stderr.read()
        process.wait(timeout=WAIT)

        self.assertNotIn("Traceback", err)
        self.assertNotIn("BrokenPipeError", err)


INVALID_CONFIGURATIONS = {
    "a section that is not supported": "[retention]\ndays = 30\n",
    "a key that is not supported": "[daemon]\nbogus = 1\n",
    "the retired behind_proxy key": "[daemon]\nbehind_proxy = true\n",
    "a port of the wrong type": '[daemon]\nport = "8765"\n',
    "a port outside 0 to 65535": "[daemon]\nport = 70000\n",
    "an empty host": '[daemon]\nhost = ""\n',
    "an empty allowed_hosts list": "[daemon]\nallowed_hosts = []\n",
    "an invalid allowed_hosts entry": '[daemon]\nallowed_hosts = ["bad host"]\n',
    "an empty allow_from list": "[daemon]\nallow_from = []\n",
    "an invalid allow_from CIDR": '[daemon]\nallow_from = ["not-a-cidr"]\n',
    "an empty proxy_from list": "[daemon]\nproxy_from = []\n",
    "a session lifetime below the range": "[security]\nsession_lifetime_hours = 0\n",
    "a session lifetime above the range": "[security]\nsession_lifetime_hours = 721\n",
    "an idle time below the range": "[security]\nsession_idle_minutes = 4\n",
    "a log level that does not exist": '[logging]\nlevel = "TRACE"\n',
    "a log size below the range": "[logging]\nmax_file_mib = 0\n",
    "a backup count above the range": "[logging]\nbackup_count = 101\n",
    "a certificate without a key": '[daemon]\ntls_cert = "cert.pem"\n',
    "an empty tls_cert string": '[daemon]\ntls_cert = ""\n',
    "a missing tls_cert and tls_key file": '[daemon]\ntls_cert = "missing.pem"\ntls_key = "missing.key"\n',
    "an empty ui directory string": '[ui]\ndirectory = ""\n',
    "an empty ui allowed_origins list": "[ui]\nallowed_origins = []\n",
    "text that is not TOML": "[daemon\n",
}


class ConfigurationFileTests(DaemonCase):
    def start_with(self, config: str, *options: str, foreground: bool = False, **env: str):
        if not (self.home / "towaflow.db").exists():
            self.cli("init")
        self.write_config(config)
        if not foreground:
            return self.cli("start", "-d", "--port", "0", *options, **env)
        try:  # a daemon that wrongly starts in the foreground runs forever: make that a failure, not a hang
            return run_cli(self.env(**env), "start", "--port", "0", *options, timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("the foreground daemon started although the configuration is invalid")

    _refusals: dict | None = None

    def refusals(self) -> dict:
        """What every invalid configuration did to ``start``, detached and in the foreground (run once per class)."""
        cls = type(self)
        if cls._refusals is None:
            found = {}
            for label, config in INVALID_CONFIGURATIONS.items():
                for foreground in (False, True):
                    done = self.start_with(config, foreground=foreground)
                    left = (self.home / "daemon.json").exists(), tagged_processes(self.tag)
                    found[(label, foreground)] = (done, left)
                    if left[0] or left[1]:  # a case that wrongly started a daemon must not spoil the next one
                        self.cli("stop")
                        wait_until(lambda: not tagged_processes(self.tag), "the daemon to be gone", WAIT)
            cls._refusals = found
        return cls._refusals

    def test_a_configuration_that_breaks_a_rule_stops_the_start_and_leaves_nothing_running(self):
        for (label, foreground), (done, (published, processes)) in self.refusals().items():
            with self.subTest(label, foreground=foreground):
                self.assertEqual(done.code, 1, done.out)
                self.assertFalse(published)
                self.assertEqual(processes, [])

    def test_a_detached_start_reports_the_refusal_as_one_clean_error(self):
        for (label, foreground), (done, _) in self.refusals().items():
            if not foreground:
                with self.subTest(label):
                    self.assertTrue(done.err.startswith("error:"), done.err)
                    self.assertNotIn("Traceback", done.err)

    def test_a_foreground_start_reports_the_refusal_as_one_clean_error(self):
        for (label, foreground), (done, _) in self.refusals().items():
            if foreground:
                with self.subTest(label):
                    self.assertTrue(done.err.startswith("error:"), done.err)
                    self.assertNotIn("Traceback", done.err)

    def test_the_command_line_port_wins_over_the_configuration(self):  # configuration priority
        in_file, on_command_line = free_port(), free_port()
        self.assertNotEqual(in_file, on_command_line)
        self.cli("init")
        self.write_config(f"[daemon]\nport = {in_file}\n")

        done = self.cli("start", "-d", "--port", str(on_command_line))

        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(self.daemon_info()["port"], on_command_line)

    def test_the_configuration_port_is_used_when_the_command_line_names_none(self):  # configuration priority
        in_file = free_port()
        self.cli("init")
        self.write_config(f"[daemon]\nport = {in_file}\n")

        done = self.cli("start", "-d")

        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(self.daemon_info()["port"], in_file)

    def test_the_log_level_of_the_configuration_decides_what_the_daemon_log_holds(self):
        quiet, normal = self.root / "quiet", self.root / "normal"
        for home, level in ((quiet, "WARNING"), (normal, "INFO")):
            env = self.env(TOWAFLOW_HOME=str(home))
            subprocess.run([sys.executable, "-m", "towaflow", "init"], env=env, check=True, capture_output=True)
            (home / "config.toml").write_text(f'[logging]\nlevel = "{level}"\n', encoding="utf-8")
            subprocess.run(
                [sys.executable, "-m", "towaflow", "start", "-d", "--port", "0"],
                env=env,
                check=True,
                capture_output=True,
            )
            subprocess.run([sys.executable, "-m", "towaflow", "stop"], env=env, check=True, capture_output=True)

        self.assertIn(" INFO ", (normal / "daemon.log").read_text(encoding="utf-8"))
        self.assertNotIn(" INFO ", (quiet / "daemon.log").read_text(encoding="utf-8"))


class LaunchTokenTests(DaemonCase):
    SECRET = "a-launch-token-chosen-by-the-test-0123456789"

    def test_a_launch_token_from_the_environment_is_the_one_the_daemon_accepts(self):
        self.cli("init")
        self.start_detached("--port", "0", TOWAFLOW_LAUNCH_TOKEN=self.SECRET)

        info = self.daemon_info()

        self.assertEqual(info["startup_token"], self.SECRET)
        self.assertEqual(self.api_status(info["port"], self.SECRET), 200)
        self.assertEqual(self.api_status(info["port"], "another-token"), 401)

    def test_the_launch_token_is_not_stored_in_the_configuration_the_database_or_the_log(self):
        self.cli("init")
        self.start_detached("--port", "0", TOWAFLOW_LAUNCH_TOKEN=self.SECRET)
        info = self.daemon_info()
        self.api_status(info["port"], self.SECRET)
        self.api_status(info["port"], "wrong-token")
        self.cli("stop")

        for name in ("config.toml", "towaflow.db", "daemon.log"):
            self.assertNotIn(self.SECRET.encode(), (self.home / name).read_bytes(), name)

    def test_an_empty_launch_token_is_a_configuration_error_and_nothing_starts(self):
        self.cli("init")

        detached = self.cli("start", "-d", "--port", "0", TOWAFLOW_LAUNCH_TOKEN="")
        try:
            foreground = run_cli(self.env(TOWAFLOW_LAUNCH_TOKEN=""), "start", "--port", "0", timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("the foreground daemon started with an empty launch token")

        self.assertEqual((detached.code, foreground.code), (1, 1))
        self.assertTrue(detached.err.startswith("error:"), detached.err)
        self.assertFalse((self.home / "daemon.json").exists())
        self.assertEqual(tagged_processes(self.tag), [])

    def test_without_one_the_daemon_makes_a_new_random_token_each_time(self):
        self.cli("init")
        self.start_detached("--port", "0")
        first = self.daemon_info()["startup_token"]
        self.cli("stop")
        self.start_detached("--port", "0")

        second = self.daemon_info()["startup_token"]

        self.assertTrue(first and second)
        self.assertNotEqual(first, second)
        self.assertGreaterEqual(len(second), 32)


# What `towaflow start` does with --host/--port vs config.toml, plus config-only [daemon] rules.
# (label, CLI options, [daemon] keys, whether the daemon starts)
OPTION_AND_KEY_CASES = (
    ("a port above 65535", ("--port", "65536"), {"port": 65536}, False),
    ("a negative port", ("--port", "-1"), {"port": -1}, False),
    ("an empty host", ("--host", ""), {"host": ""}, False),
    ("a whitespace host", ("--host", "   "), {"host": "   "}, False),
    ("a network address with default allowed_hosts", ("--host", "0.0.0.0"), {"host": "0.0.0.0"}, True),
)
CONFIG_ONLY_CASES = (
    ("an empty allowed host", {"allowed_hosts": [""]}, False),
    ("an allowed host with a space", {"allowed_hosts": ["bad host"]}, False),
    ("an allowed host with a port out of range", {"allowed_hosts": ["n:99999"]}, False),
    ("an allowed host with a port", {"allowed_hosts": ["n:8080"]}, True),
    ("an address that is not a CIDR", {"allow_from": ["x"]}, False),
    ("a prefix that is too long", {"allow_from": ["10.0.0.0/33"]}, False),
    ("a valid CIDR", {"allow_from": ["10.0.0.0/8"]}, True),
    ("proxy addresses alone", {"proxy_from": ["127.0.0.1/32"]}, True),
    (
        "a network listener whose clients are not all behind the proxy",
        {
            "host": "0.0.0.0",
            "allowed_hosts": ["a.example"],
            "allow_from": ["10.0.0.0/8"],
            "proxy_from": ["192.168.0.1/32"],
        },
        False,
    ),
    ("a certificate without a key", {"tls_cert": "a.pem"}, False),
    ("a key without a certificate", {"tls_key": "a.key"}, False),
    ("a certificate and a key that do not exist", {"tls_cert": "a.pem", "tls_key": "a.key"}, False),
)


class StartOptionsMatchConfigurationTests(DaemonCase):
    def toml(self, keys: dict) -> str:
        lines = ["[daemon]"] + [f"{k} = {json.dumps(v)}" for k, v in {"port": 0, **keys}.items()]
        return "\n".join(lines) + "\n"

    def attempt(self, *options: str):
        done = self.cli("start", "-d", *options)
        if done.code == 0 or (self.home / "daemon.json").exists() or tagged_processes(self.tag):
            self.cli("stop")
            wait_until(lambda: not tagged_processes(self.tag), "the daemon to be gone", WAIT)
        return done

    def test_an_option_and_its_config_key_are_held_to_the_same_rule(self):
        self.cli("init")
        for label, options, keys, starts in OPTION_AND_KEY_CASES:
            with self.subTest(label):
                self.write_config(self.toml({}))
                by_option = self.attempt("--port", "0", *options) if "--port" not in options else self.attempt(*options)
                self.write_config(self.toml(keys))
                by_key = self.attempt()

                self.assertEqual((by_option.code == 0, by_key.code == 0), (starts, starts), (by_option.err, by_key.err))
                for refused in (by_option, by_key):
                    if not starts:
                        self.assertTrue(refused.err.startswith("error:"), refused.err)
                        self.assertNotIn("Traceback", refused.err)

    def test_config_only_daemon_rules_are_enforced(self):
        self.cli("init")
        for label, keys, starts in CONFIG_ONLY_CASES:
            with self.subTest(label):
                self.write_config(self.toml(keys))
                done = self.attempt()

                self.assertEqual(done.code == 0, starts, done.err)
                if not starts:
                    self.assertTrue(done.err.startswith("error:"), done.err)
                    self.assertNotIn("Traceback", done.err)

    def test_the_port_of_an_option_must_be_in_range_and_never_falls_back_to_another_port(self):
        self.cli("init")

        for port in ("65536", "70000", "-1"):
            with self.subTest(port=port):
                done = self.cli("start", "-d", "--port", port)

                self.assertEqual(done.code, 1)
                self.assertIn("port must be an integer from 0 to 65535", done.err)
                self.assertFalse((self.home / "daemon.json").exists())

    def test_a_certificate_without_a_key_is_refused_even_when_its_file_exists(self):
        self.cli("init")
        existing = self.home / "existing.pem"
        existing.write_text("not a real certificate\n")
        self.write_config('[daemon]\nport = 0\ntls_cert = "existing.pem"\n')

        done = self.attempt()

        self.assertEqual(done.code, 1, done.err)
        self.assertIn("must be set together", done.err)

    def test_a_certificate_that_is_not_a_file_is_reported_with_its_home_relative_path(self):
        self.cli("init")
        self.write_config('[daemon]\nport = 0\ntls_cert = "nowhere.pem"\ntls_key = "nowhere.key"\n')

        by_key = self.cli("start", "-d")

        self.assertEqual(by_key.code, 1)
        self.assertIn(str(self.home / "nowhere.pem"), by_key.err)  # relative path resolved from TOWAFLOW_HOME

    def test_empty_towaflow_home_is_refused(self):
        for bad_home in ("", "   "):
            with self.subTest(bad_home=bad_home):
                done = self.cli("status", TOWAFLOW_HOME=bad_home)
                self.assertEqual(done.code, 1)
                self.assertTrue(done.err.startswith("error:"), done.err)
                self.assertIn("TOWAFLOW_HOME must not be empty", done.err)
