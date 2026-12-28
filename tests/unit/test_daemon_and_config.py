"""Unit tests for daemon identity, IPv6 host formatting, home resolution, and log rotation."""

from __future__ import annotations

import logging
import logging.handlers
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from towaflow import cli
from towaflow.config.runtime import LoggingSettings, RuntimeConfigError, load_runtime_config, resolve_home
from towaflow.infra import auth, network, platform
from towaflow.infra.logs import configure_logging, reset_logging

pytestmark = pytest.mark.domain_platform


class DaemonIdentityAndNetworkTests(unittest.TestCase):
    def test_format_host_port_brackets_ipv6_only(self) -> None:
        self.assertEqual(auth.format_host_port("127.0.0.1", 8765), "127.0.0.1:8765")
        self.assertEqual(auth.format_host_port("localhost", 8765), "localhost:8765")
        self.assertEqual(auth.format_host_port("::1", 8765), "[::1]:8765")
        self.assertEqual(auth.format_host_port("[::1]", 8765), "[::1]:8765")
        info = auth.DaemonInfo(port=8765, pid=os.getpid(), connect="::1", startup_token="tok")
        self.assertEqual(info.link(), "http://[::1]:8765/#token=tok")

    def test_daemon_alive_verifies_start_token_and_falls_back(self) -> None:
        my_pid = os.getpid()
        token = platform.process_start_token(my_pid) or "tok"
        self.assertFalse(network.daemon_alive(None))
        with mock.patch("towaflow.infra.network.pid_alive", return_value=False):
            self.assertFalse(network.daemon_alive(auth.DaemonInfo(port=8765, pid=my_pid, start_token=token)))
        with (
            mock.patch("towaflow.infra.network.pid_alive", return_value=True),
            mock.patch("towaflow.infra.platform.process_start_token", return_value="real-start-token"),
            mock.patch("towaflow.infra.platform.is_towaflow_process", return_value=False),
        ):
            self.assertTrue(
                network.daemon_alive(auth.DaemonInfo(port=8765, pid=my_pid, start_token="real-start-token"))
            )
            self.assertFalse(network.daemon_alive(auth.DaemonInfo(port=8765, pid=my_pid, start_token="stale-token")))
        with (
            mock.patch("towaflow.infra.network.pid_alive", return_value=True),
            mock.patch("towaflow.infra.platform.is_towaflow_process", return_value=True),
        ):
            self.assertTrue(network.daemon_alive(auth.DaemonInfo(port=8765, pid=my_pid, start_token="")))
        with (
            mock.patch("towaflow.infra.network.pid_alive", return_value=True),
            mock.patch("towaflow.infra.platform.is_towaflow_process", return_value=False),
        ):
            self.assertFalse(network.daemon_alive(auth.DaemonInfo(port=8765, pid=my_pid, start_token="")))

    def test_bind_listener_strips_ipv6_brackets_before_resolving(self) -> None:
        seen: list[str] = []

        def fake_resolver(host, port, family, kind, proto, flags):
            seen.append(host)
            raise OSError("stop after capturing host")

        with self.assertRaises(network.NetworkError):
            network.bind_listener("[::1]", 0, resolver=fake_resolver)
        self.assertEqual(seen, ["::1"])
        _ = socket.SOCK_STREAM

    def test_resolve_home_rejects_empty_or_whitespace(self) -> None:
        self.assertEqual(resolve_home({}), Path("~/.towaflow").expanduser().resolve())
        for bad in ("", "   "):
            with self.assertRaises(RuntimeConfigError):
                resolve_home({"TOWAFLOW_HOME": bad})


class LoggingRotationConfigTests(unittest.TestCase):
    def test_backup_count_zero_disables_rotation_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            self.addCleanup(reset_logging)
            configure_logging(home, LoggingSettings(level="INFO", max_file_mib=20, backup_count=0), console=False)
            self.assertEqual(home.stat().st_mode & 0o777, 0o700)
            handlers = [
                h for h in logging.getLogger("towaflow").handlers if isinstance(h, logging.handlers.RotatingFileHandler)
            ]
            self.assertEqual(len(handlers), 1)
            self.assertEqual(handlers[0].maxBytes, 0)
            self.assertFalse(handlers[0].shouldRollover(logging.LogRecord("x", logging.INFO, "", 0, "msg", (), None)))
            stream_handlers = [h for h in logging.getLogger("towaflow").handlers if type(h) is logging.StreamHandler]
            self.assertEqual(stream_handlers, [])
            parsed = cli.build_parser().parse_args(["start", "--no-console"])
            self.assertTrue(parsed.no_console)


class SecurityConfigTests(unittest.TestCase):
    def test_security_env_policy_defaults_and_valid_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = load_runtime_config(home=home, environ={})
            self.assertEqual(cfg.security.env_policy, "allowlist")
            self.assertEqual(cfg.security.pass_env, ())

            (home / "config.toml").write_text(
                '[security]\nenv_policy = "inherit"\npass_env = ["OPENAI_API_KEY", "CUSTOM_FLAG"]\n',
                encoding="utf-8",
            )
            cfg2 = load_runtime_config(home=home, environ={})
            self.assertEqual(cfg2.security.env_policy, "inherit")
            self.assertEqual(cfg2.security.pass_env, ("OPENAI_API_KEY", "CUSTOM_FLAG"))

    def test_security_env_policy_rejects_invalid_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for content in (
                '[security]\nenv_policy = "none"\n',
                "[security]\nenv_policy = 123\n",
                "[security]\npass_env = []\n",
                '[security]\npass_env = ["  "]\n',
            ):
                (home / "config.toml").write_text(content, encoding="utf-8")
                with self.assertRaises(RuntimeConfigError):
                    load_runtime_config(home=home, environ={})

    def test_rotated_daemon_log_keeps_0600_permissions(self) -> None:
        if os.name == "nt":
            self.skipTest("POSIX permissions")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = configure_logging(home, LoggingSettings(level="INFO", max_file_mib=1, backup_count=2), console=False)
            self.addCleanup(reset_logging)
            logger = logging.getLogger("towaflow")
            handler = next(h for h in logger.handlers if getattr(h, "_towaflow_handler", False))
            handler.doRollover()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_tls_cert_key_content_is_validated_before_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "cert.pem").write_text("not a cert\n", encoding="utf-8")
            (home / "key.pem").write_text("not a key\n", encoding="utf-8")
            (home / "config.toml").write_text(
                '[daemon]\ntls_cert = "cert.pem"\ntls_key = "key.pem"\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeConfigError, "invalid daemon TLS certificate/key"):
                load_runtime_config(home=home, environ={})

    def test_session_idle_cannot_exceed_session_lifetime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "config.toml").write_text(
                "[security]\nsession_lifetime_hours = 1\nsession_idle_minutes = 120\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeConfigError, "session_idle_minutes must not exceed"):
                load_runtime_config(home=home, environ={})


if __name__ == "__main__":
    unittest.main()
