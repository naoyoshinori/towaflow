"""Regression tests for Batch 4 (0115): ACP client, transport, session matching, and pool eviction fixes."""

from __future__ import annotations

import json
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pytest

from tests.support.waiters.polling import wait_until
from towaflow.agents.acp.client import AcpClient, AcpProtocolError
from towaflow.agents.acp.pool import AcpSessionPool
from towaflow.agents.acp.transport import AcpRpcTransport
from towaflow.agents.contract import TurnObserver
from towaflow.execution.process_runner import EnvPolicy

pytestmark = pytest.mark.domain_agent_acl

FAKE_ACP = Path(__file__).resolve().parents[1] / "support" / "fake_acp.py"


class _FakeStream:
    def __init__(self, *, write_error: Exception | None = None, close_error: Exception | None = None) -> None:
        self.write_error = write_error
        self.close_error = close_error
        self.closed = False

    def write(self, data: bytes) -> int:
        if self.write_error is not None:
            raise self.write_error
        if self.closed:
            raise ValueError("write to closed file")
        return len(data)

    def flush(self) -> None:
        if self.closed:
            raise ValueError("I/O operation on closed file")

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


class _FakeProcess:
    def __init__(self, stdin: _FakeStream, stdout: _FakeStream, stderr: _FakeStream) -> None:
        self.pid = 999999
        self.stdin = stdin
        self.stdout = stdout
        self.stderr = stderr
        self._rc: int | None = 0

    def poll(self) -> int | None:
        return self._rc

    def wait(self, timeout: float | None = None) -> int:
        return 0


class _FakeTree:
    def __init__(self) -> None:
        self.killed = False
        self.closed = False

    def terminate(self) -> None:
        pass

    def kill(self) -> None:
        self.killed = True

    def close(self) -> None:
        self.closed = True


class _FakeRegistry:
    def __init__(self) -> None:
        self.released: list[int | None] = []

    def release(self, record: int | None) -> None:
        self.released.append(record)


class AcpClientSafetyTests(unittest.TestCase):
    def test_write_converts_value_error_from_closed_stdin_to_protocol_error(self) -> None:
        client = AcpClient((sys.executable, "-c", "pass"), Path("."))
        stdin = _FakeStream(write_error=ValueError("write to closed file"))
        client.process = _FakeProcess(stdin, _FakeStream(), _FakeStream())  # type: ignore[assignment]
        client._tree = _FakeTree()  # type: ignore[assignment]

        with self.assertRaises(AcpProtocolError):
            client.write({"jsonrpc": "2.0", "method": "ping"})

    def test_stop_completes_cleanup_even_when_stream_close_raises_value_error(self) -> None:
        registry = _FakeRegistry()
        client = AcpClient((sys.executable, "-c", "pass"), Path("."), registry=registry)  # type: ignore[arg-type]
        stdin = _FakeStream(close_error=ValueError("close of buffered file"))
        stdout = _FakeStream(close_error=ValueError("close of buffered file"))
        stderr = _FakeStream(close_error=ValueError("close of buffered file"))
        tree = _FakeTree()
        client.process = _FakeProcess(stdin, stdout, stderr)  # type: ignore[assignment]
        client._tree = tree  # type: ignore[assignment]
        client._record = 123

        client.stop(grace_sec=0.1)

        self.assertTrue(client._closed)
        self.assertTrue(tree.killed)
        self.assertTrue(tree.closed)
        self.assertEqual(registry.released, [123])
        self.assertIsNone(client._record)


class _StubTransportClient:
    def __init__(self) -> None:
        self.pid = 12345
        self.stderr_tail = ""
        self._next_id = 1
        self._inbox: queue.Queue[tuple[str, object]] = queue.Queue()
        self.fail_next_poll = False
        self.sent: list[dict] = []

    def alive(self) -> bool:
        return True

    def next_id(self) -> int:
        val = self._next_id
        self._next_id += 1
        return val

    def write(self, payload: dict) -> None:
        self.sent.append(payload)

    def poll_message(self, timeout: float = 0.2):
        if self.fail_next_poll:
            self.fail_next_poll = False
            raise RuntimeError("boom in poll_message")
        try:
            return self._inbox.get(timeout=timeout)
        except queue.Empty:
            return None


class AcpTransportResilienceTests(unittest.TestCase):
    def test_dispatch_loop_survives_on_message_exception(self) -> None:
        client = _StubTransportClient()
        eof_calls: list[bool] = []
        seen: list[dict] = []

        def on_message(_kind: str, msg: dict) -> None:
            seen.append(msg)
            if msg.get("method") == "bad/notification":
                raise RuntimeError("handler crash")

        transport = AcpRpcTransport(client, on_message=on_message, on_eof=eof_calls.append)  # type: ignore[arg-type]
        transport.open()
        transport.start_dispatch()
        self.addCleanup(transport.close)

        client._inbox.put(("msg", {"jsonrpc": "2.0", "method": "bad/notification", "params": {}}))

        result_holder: list[object] = []

        def do_rpc() -> None:
            result_holder.append(transport.call_rpc("session/ping", {}, timeout=2.0))

        t = threading.Thread(target=do_rpc, daemon=True)
        t.start()
        wait_until(lambda: client.sent, "ACP ping request to be sent", timeout=2.0, every=0.01)
        self.assertEqual(len(client.sent), 1)
        req_id = client.sent[0]["id"]
        client._inbox.put(("msg", {"jsonrpc": "2.0", "id": req_id, "result": {"ok": True}}))
        t.join(timeout=2.0)

        self.assertEqual(result_holder, [{"ok": True}])
        self.assertEqual(eof_calls, [])
        self.assertEqual(len(seen), 1)

    def test_dispatch_loop_unexpected_exit_wakes_waiters_and_calls_on_eof(self) -> None:
        client = _StubTransportClient()
        eof_done = threading.Event()
        eof_calls: list[bool] = []

        def on_eof(closed: bool) -> None:
            eof_calls.append(closed)
            eof_done.set()

        transport = AcpRpcTransport(client, on_message=lambda _k, _m: None, on_eof=on_eof)  # type: ignore[arg-type]
        transport.open()
        transport.start_dispatch()
        self.addCleanup(transport.close)

        err_holder: list[Exception] = []

        def do_rpc() -> None:
            try:
                transport.call_rpc("session/ping", {}, timeout=5.0)
            except Exception as exc:
                err_holder.append(exc)

        t = threading.Thread(target=do_rpc, daemon=True)
        t.start()
        wait_until(lambda: client.sent, "ACP ping request to be sent", timeout=2.0, every=0.01)
        client.fail_next_poll = True
        t.join(timeout=2.0)

        self.assertTrue(eof_done.wait(timeout=2.0))
        self.assertEqual(eof_calls, [False])
        self.assertEqual(len(err_holder), 1)
        self.assertIsInstance(err_holder[0], AcpProtocolError)


class AcpPoolAndMatchingFixesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cwd = Path(self.tmp.name)

    def write_scenario(self, name: str, scenario: dict) -> Path:
        path = self.cwd / f"{name}.json"
        path.write_text(json.dumps(scenario), encoding="utf-8")
        return path

    def make_pool(self, **kwargs) -> AcpSessionPool:
        pool = AcpSessionPool(
            reaper_interval_sec=60.0,
            env_policy=EnvPolicy(pass_env=("FAKE_ACP_SCENARIO", "FAKE_ACP_CALLS")),
            **kwargs,
        )
        self.addCleanup(lambda: (pool.request_shutdown(), pool.wait_for_shutdown(time.monotonic() + 5.0)))
        return pool

    def test_acquire_lease_protects_session_from_eviction_immediately(self) -> None:
        scenario = self.write_scenario("leased", {"session_id": "ses_l1", "steps": [{"text": "ok"}]})
        scenario2 = self.write_scenario("other", {"session_id": "ses_l2", "steps": [{"text": "ok"}]})
        pool = self.make_pool(max_sessions=1, idle_timeout_sec=0.05)

        with (
            mock.patch.dict("os.environ", {"FAKE_ACP_SCENARIO": str(scenario)}),
            pool.acquire_lease(
                ("chat", 1),
                argv=(sys.executable, str(FAKE_ACP)),
                cwd=self.cwd,
                session_id=None,
                session_settings={},
                agent_name="fake",
                owner_label="Agent 'fake'",
                observer=TurnObserver(),
            ) as session,
        ):
            self.assertTrue(session.busy)
            session.last_used -= 1.0
            self.assertEqual(pool.reap_idle(), 0)
            self.assertEqual(pool.evict_idle_for_agent("fake"), 0)

            # Another owner acquiring while max_sessions=1 must not evict the leased session.
            with mock.patch.dict("os.environ", {"FAKE_ACP_SCENARIO": str(scenario2)}):
                other = pool.acquire(
                    ("chat", 2),
                    argv=(sys.executable, str(FAKE_ACP)),
                    cwd=self.cwd,
                    session_id=None,
                    session_settings={},
                    agent_name="fake",
                    owner_label="Agent 'fake'",
                    observer=TurnObserver(),
                )
                self.assertTrue(other.alive())
            self.assertTrue(session.alive())
            self.assertTrue(pool.has_session(("chat", 1)))

        self.assertFalse(session.busy)
        session.last_used -= 1.0
        self.assertGreaterEqual(pool.reap_idle(), 1)
        self.assertFalse(pool.has_session(("chat", 1)))

    def test_release_and_stop_with_expected_preserves_replacement_session(self) -> None:
        s1_file = self.write_scenario("s1", {"session_id": "ses_1", "steps": [{"text": "ok"}]})
        s2_file = self.write_scenario("s2", {"session_id": "ses_2", "steps": [{"text": "ok"}]})
        pool = self.make_pool()

        with mock.patch.dict("os.environ", {"FAKE_ACP_SCENARIO": str(s1_file)}):
            s1 = pool.acquire(
                ("chat", 10),
                argv=(sys.executable, str(FAKE_ACP)),
                cwd=self.cwd,
                session_id=None,
                session_settings={},
                agent_name="fake",
                owner_label="Agent 'fake'",
                observer=TurnObserver(),
            )
        with mock.patch.dict("os.environ", {"FAKE_ACP_SCENARIO": str(s2_file)}):
            s2 = pool.acquire(
                ("chat", 11),
                argv=(sys.executable, str(FAKE_ACP)),
                cwd=self.cwd,
                session_id=None,
                session_settings={},
                agent_name="fake",
                owner_label="Agent 'fake'",
                observer=TurnObserver(),
            )

        # Simulate ("chat", 10) already being replaced by s2 before s1's eviction runs.
        with pool._lock:
            pool._sessions[("chat", 10)] = s2

        pool.release_and_stop(("chat", 10), close_session=False, expected=s1)

        self.assertFalse(s1.alive())
        self.assertTrue(s2.alive())
        self.assertIs(pool.get(("chat", 10)), s2)

    def test_matches_rejects_none_session_id_and_starts_fresh_session(self) -> None:
        s1_file = self.write_scenario("fresh1", {"session_id": "ses_old", "steps": [{"text": "one"}]})
        s2_file = self.write_scenario("fresh2", {"session_id": "ses_new", "steps": [{"text": "two"}]})
        pool = self.make_pool()

        with mock.patch.dict("os.environ", {"FAKE_ACP_SCENARIO": str(s1_file)}):
            s1 = pool.acquire(
                ("chat", 20),
                argv=(sys.executable, str(FAKE_ACP)),
                cwd=self.cwd,
                session_id=None,
                session_settings={},
                agent_name="fake",
                owner_label="Agent 'fake'",
                observer=TurnObserver(),
            )

        self.assertFalse(s1.matches((sys.executable, str(FAKE_ACP)), self.cwd, None))
        self.assertTrue(s1.matches((sys.executable, str(FAKE_ACP)), self.cwd, "ses_old"))

        with mock.patch.dict("os.environ", {"FAKE_ACP_SCENARIO": str(s2_file)}):
            s2 = pool.acquire(
                ("chat", 20),
                argv=(sys.executable, str(FAKE_ACP)),
                cwd=self.cwd,
                session_id=None,
                session_settings={},
                agent_name="fake",
                owner_label="Agent 'fake'",
                observer=TurnObserver(),
            )

        self.assertIsNot(s1, s2)
        self.assertFalse(s1.alive())
        self.assertTrue(s2.alive())
        self.assertEqual(s2.session_id, "ses_new")


if __name__ == "__main__":
    unittest.main()
