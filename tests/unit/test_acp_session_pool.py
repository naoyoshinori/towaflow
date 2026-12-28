"""Unit tests for SessionGrant and AcpSessionPool (persistent ACP session lifecycle, LRU/idle reaping, shutdown)."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pytest

from towaflow.agents.acp.pool import AcpSessionPool
from towaflow.agents.contract import TurnObserver
from towaflow.execution.process_runner import EnvPolicy
from towaflow.execution.turn_credentials import Endpoint, SessionGrant, TurnCredentials

pytestmark = pytest.mark.domain_agent_acl

FAKE_ACP = Path(__file__).resolve().parents[1] / "support" / "fake_acp.py"


class SessionGrantTests(unittest.TestCase):
    def test_grant_routes_only_while_a_turn_is_bound_and_revokes_cleanly(self):
        creds = TurnCredentials()
        creds.endpoint = Endpoint("http://127.0.0.1:9999")
        grant = SessionGrant()
        secret = creds.issue(grant)

        self.assertIs(creds.find(secret), grant)
        self.assertIsNone(grant.current())

        turn1 = object()
        turn2 = object()
        grant.bind(turn1)
        self.assertIs(grant.current(), turn1)

        # unbind with a non-matching recorder does not clear the active one
        grant.unbind(turn2)
        self.assertIs(grant.current(), turn1)

        grant.unbind(turn1)
        self.assertIsNone(grant.current())

        grant.bind(turn2)
        self.assertIs(grant.current(), turn2)

        creds.revoke(secret)
        self.assertIsNone(creds.find(secret))


class AcpSessionPoolTests(unittest.TestCase):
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
            reaper_interval_sec=60.0, env_policy=EnvPolicy(pass_env=("FAKE_ACP_SCENARIO", "FAKE_ACP_CALLS")), **kwargs
        )
        self.addCleanup(lambda: (pool.request_shutdown(), pool.wait_for_shutdown(time.monotonic() + 5.0)))
        return pool

    def acquire(self, pool: AcpSessionPool, owner_id: int, scenario_file: Path, *, session_id=None, calls_file=None):
        env = {"FAKE_ACP_SCENARIO": str(scenario_file)}
        if calls_file is not None:
            env["FAKE_ACP_CALLS"] = str(calls_file)
        with mock.patch.dict("os.environ", env):
            return pool.acquire(
                ("chat", owner_id),
                argv=(sys.executable, str(FAKE_ACP)),
                cwd=self.cwd,
                session_id=session_id,
                session_settings={},
                agent_name="fake",
                owner_label="Agent 'fake'",
                observer=TurnObserver(),
            )

    def test_reuses_live_session_across_turns_and_closes_on_shutdown(self):
        calls = self.cwd / "calls.jsonl"
        scenario = self.write_scenario(
            "reuse",
            {
                "session_id": "ses_reuse",
                "capabilities": {"sessionCapabilities": {"resume": {}, "close": {}}},
                "turn_steps": [[{"text": "one"}], [{"text": "two"}]],
            },
        )
        pool = self.make_pool()
        s1 = self.acquire(pool, 1, scenario, calls_file=calls)
        r1 = s1.run_turn("first", TurnObserver())
        self.assertTrue(r1.ok)
        self.assertEqual(r1.stdout, "one")

        s2 = self.acquire(pool, 1, scenario, session_id="ses_reuse", calls_file=calls)
        self.assertIs(s1, s2)
        r2 = s2.run_turn("second", TurnObserver())
        self.assertTrue(r2.ok)
        self.assertEqual(r2.stdout, "two")

        pool.request_shutdown()
        left = pool.wait_for_shutdown(time.monotonic() + 5.0)
        self.assertEqual(left, [])
        self.assertFalse(s1.alive())
        methods = [json.loads(line)["method"] for line in calls.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(methods, ["initialize", "session/new", "session/prompt", "session/prompt", "session/close"])

    def test_lru_eviction_skips_sessions_with_active_background_work(self):
        bg_scenario = self.write_scenario(
            "bg",
            {
                "session_id": "ses_bg",
                "steps": [
                    {"tool": {"id": "t1", "name": "run_command", "status": "in_progress"}},
                    {"text": "started"},
                ],
            },
        )
        plain_scenario = self.write_scenario("plain", {"session_id": "ses_plain", "steps": [{"text": "ok"}]})
        pool = self.make_pool(max_sessions=2)

        # Owner 1 is oldest, but has an open background tool.
        s1 = self.acquire(pool, 1, bg_scenario)
        s1.run_turn("start bg", TurnObserver())
        self.assertTrue(s1.has_background_activity())

        # Owner 2 is newer, idle, no background work.
        s2 = self.acquire(pool, 2, plain_scenario)
        s2.run_turn("hi", TurnObserver())
        self.assertFalse(s2.has_background_activity())

        # Acquiring Owner 3 must evict Owner 2 (not Owner 1 with background work).
        s3 = self.acquire(pool, 3, plain_scenario)
        s3.run_turn("hi", TurnObserver())

        self.assertTrue(pool.has_session(("chat", 1)))
        self.assertFalse(pool.has_session(("chat", 2)))
        self.assertTrue(pool.has_session(("chat", 3)))

    def test_idle_reaper_reaps_quiet_sessions_and_protects_background_sessions(self):
        bg_scenario = self.write_scenario(
            "reap_bg",
            {
                "session_id": "ses_rbg",
                "steps": [{"tool": {"id": "t1", "name": "run_command", "status": "in_progress"}}, {"text": "go"}],
            },
        )
        plain_scenario = self.write_scenario("reap_plain", {"session_id": "ses_rp", "steps": [{"text": "ok"}]})
        pool = self.make_pool(idle_timeout_sec=0.05)

        s_bg = self.acquire(pool, 1, bg_scenario)
        s_bg.run_turn("bg", TurnObserver())
        s_idle = self.acquire(pool, 2, plain_scenario)
        s_idle.run_turn("idle", TurnObserver())

        s_bg.last_used -= 1.0
        s_idle.last_used -= 1.0
        reaped = pool.reap_idle()

        self.assertEqual(reaped, 1)
        self.assertTrue(pool.has_session(("chat", 1)))
        self.assertFalse(pool.has_session(("chat", 2)))

    def test_background_tool_completion_while_leased_notifies_observer_and_unblocks_wait(self):
        events: list[str] = []

        class Recorder(TurnObserver):
            def event(self, ev):
                events.append(f"{ev.type}:{ev.data.get('status')}")

        scenario = self.write_scenario("idle_tool", {"session_id": "ses_it", "steps": [{"text": "ok"}]})
        pool = self.make_pool()
        s = self.acquire(pool, 1, scenario)
        observer = Recorder()

        with s.execution_lease(observer):
            self.assertTrue(s.busy)
            s.runner._background_tools["c1"] = {"call_id": "c1", "status": "in_progress"}
            s.runner._lease_tool_state.tools["c1"] = "in_progress"
            self.assertTrue(s.has_background_activity())

            waiting = threading.Event()
            original_bg_changed = s.runner.bg_changed

            class _ObservedEvent:
                def clear(self) -> None:
                    original_bg_changed.clear()

                def set(self) -> None:
                    original_bg_changed.set()

                def is_set(self) -> bool:
                    return original_bg_changed.is_set()

                def wait(self, timeout: float | None = None) -> bool:
                    waiting.set()
                    return original_bg_changed.wait(timeout=timeout)

            s.runner.bg_changed = _ObservedEvent()

            def finish_tool():
                if not waiting.wait(timeout=5.0):
                    return
                s.runner.handle_idle_message(
                    {
                        "method": "session/update",
                        "params": {
                            "sessionId": "ses_it",
                            "update": {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"},
                        },
                    }
                )

            t = threading.Thread(target=finish_tool, daemon=True)
            t.start()
            outcome = s.wait_for_background(timeout_sec=5.0, include_tools=True)
            t.join(timeout=2.0)
            self.assertTrue(waiting.is_set())

        self.assertEqual(outcome, "done")
        self.assertFalse(s.busy)
        self.assertFalse(s.has_background_activity())
        self.assertIn("agent.tool.completed:completed", events)

    def test_execution_lease_protects_session_from_reaping_even_without_background_activity(self):
        plain_scenario = self.write_scenario("leased_plain", {"session_id": "ses_lp", "steps": [{"text": "ok"}]})
        pool = self.make_pool(idle_timeout_sec=0.05)
        s = self.acquire(pool, 1, plain_scenario)
        with s.execution_lease(TurnObserver()):
            s.last_used -= 1.0
            reaped = pool.reap_idle()
            self.assertEqual(reaped, 0)
            self.assertTrue(pool.has_session(("chat", 1)))
        s.last_used -= 1.0
        self.assertEqual(pool.reap_idle(), 1)
        self.assertFalse(pool.has_session(("chat", 1)))

    def test_startup_handshake_can_be_cancelled_without_waiting_for_startup_timeout(self):
        from towaflow.agents.acp.client import AcpCancelledError

        hung_script = self.cwd / "hung_acp.py"
        hung_script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        pool = self.make_pool(startup_timeout_sec=30.0)
        cancel = threading.Event()
        threading.Timer(0.15, cancel.set).start()

        started = time.monotonic()
        with self.assertRaises(AcpCancelledError):
            pool.acquire(
                ("chat", 42),
                argv=(sys.executable, str(hung_script)),
                cwd=self.cwd,
                session_id=None,
                session_settings={},
                agent_name="hung",
                owner_label="Agent 'hung'",
                observer=TurnObserver(),
                cancel=cancel,
            )
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        self.assertFalse(pool.has_session(("chat", 42)))

    def test_concurrent_acquire_for_same_owner_reuses_single_session(self):
        calls = self.cwd / "concurrent_calls.jsonl"
        scenario = self.write_scenario(
            "concurrent",
            {
                "session_id": "ses_conc",
                "capabilities": {"sessionCapabilities": {"resume": {}}},
                "steps": [{"text": "ok"}],
            },
        )
        pool = self.make_pool()
        results: list = []
        errors: list = []
        barrier = threading.Barrier(2)

        def worker():
            try:
                barrier.wait(timeout=5.0)
                results.append(
                    pool.acquire(
                        ("chat", 77),
                        argv=(sys.executable, str(FAKE_ACP)),
                        cwd=self.cwd,
                        session_id="ses_conc",
                        session_settings={},
                        agent_name="fake",
                        owner_label="Agent 'fake'",
                        observer=TurnObserver(),
                    )
                )
            except Exception as exc:
                errors.append(exc)

        with mock.patch.dict("os.environ", {"FAKE_ACP_SCENARIO": str(scenario), "FAKE_ACP_CALLS": str(calls)}):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join(timeout=10.0)
            t2.join(timeout=10.0)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertIs(results[0], results[1])
        methods = [json.loads(line)["method"] for line in calls.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(methods.count("initialize"), 1)


class ShutdownDeadlineTests(unittest.TestCase):
    """wait_for_shutdown returns by its deadline however the sessions behave."""

    class Session:
        """Stops as the test says: at once, by raising, or never (until the test lets it)."""

        def __init__(self, behaviour="ok", release=None, barrier=None):
            self.behaviour = behaviour
            self.release = release
            self.barrier = barrier
            self.calls: list[dict] = []
            self.started = threading.Event()

        def stop(self, grace_sec=2.0, *, close_session=True):
            self.calls.append({"grace_sec": grace_sec, "close_session": close_session})
            self.started.set()
            if self.behaviour == "hang":
                self.release.wait(30)
            elif self.behaviour == "slow":
                self.barrier.wait(timeout=5.0)
            elif self.behaviour == "raise":
                raise RuntimeError("could not stop")

    def pool_with(self, **sessions):
        pool = AcpSessionPool(reaper_interval_sec=60.0)
        for index, (name, session) in enumerate(sessions.items()):
            pool._sessions[(name, index)] = session
        return pool

    def setUp(self):
        self.release = threading.Event()
        self.addCleanup(self.release.set)  # lets a hung stop end when the test is over

    def test_a_session_whose_stop_never_returns_is_reported_at_the_deadline(self):
        pool = self.pool_with(chat=self.Session("hang", self.release), job=self.Session("ok"))
        started = time.monotonic()

        left = pool.wait_for_shutdown(started + 0.5)

        self.assertEqual(left, ["chat#0"])
        self.assertLess(time.monotonic() - started, 1.5)  # the deadline, not the 30 s of the hung stop

    def test_sessions_are_stopped_in_parallel_and_share_the_deadline(self):
        barrier = threading.Barrier(4)
        sessions = [self.Session("slow", barrier=barrier) for _ in range(4)]
        pool = self.pool_with(**{f"s{i}": session for i, session in enumerate(sessions)})
        started = time.monotonic()

        left = pool.wait_for_shutdown(started + 5.0)

        self.assertEqual(left, [])
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertTrue(all(len(session.calls) == 1 for session in sessions))

    def test_a_hung_session_does_not_keep_the_others_from_being_stopped(self):
        hung, fine = self.Session("hang", self.release), self.Session("ok")
        pool = self.pool_with(a=hung, b=fine)

        pool.wait_for_shutdown(time.monotonic() + 0.5)

        self.assertEqual(len(fine.calls), 1)
        self.assertTrue(hung.started.is_set())

    def test_a_session_that_fails_to_stop_is_reported(self):
        pool = self.pool_with(chat=self.Session("raise"), job=self.Session("ok"))

        left = pool.wait_for_shutdown(time.monotonic() + 5.0)

        self.assertEqual(left, ["chat#0"])

    def test_after_the_deadline_a_session_is_ended_without_asking_it_to_close(self):
        session = self.Session("ok")
        pool = self.pool_with(chat=session)

        pool.wait_for_shutdown(time.monotonic() - 1.0)
        session.started.wait(2)

        self.assertEqual(session.calls, [{"grace_sec": 0.2, "close_session": False}])

    def test_before_the_deadline_a_session_may_close_in_an_orderly_way(self):
        session = self.Session("ok")
        pool = self.pool_with(chat=session)

        pool.wait_for_shutdown(time.monotonic() + 30.0)

        self.assertEqual(session.calls, [{"grace_sec": 2.0, "close_session": True}])

    def test_the_pool_is_empty_afterwards_and_a_second_wait_has_nothing_to_do(self):
        pool = self.pool_with(chat=self.Session("ok"))

        pool.wait_for_shutdown(time.monotonic() + 5.0)

        self.assertEqual(pool.wait_for_shutdown(time.monotonic() + 5.0), [])


if __name__ == "__main__":
    unittest.main()
