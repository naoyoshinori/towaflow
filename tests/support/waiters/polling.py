"""Polling and state-transition waiters shared across backend, browser, and E2E suites."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tests.support.env.app import RunningApp

WAIT_TIMEOUT = 60  # the longest any scenario waits for a state to arrive


def wait_until(
    condition: Callable[[], Any],
    what: str,
    timeout: float = WAIT_TIMEOUT,
    every: float = 0.1,
) -> Any:
    """Poll ``condition`` until it returns a truthy value or ``timeout`` seconds elapse."""
    deadline = time.monotonic() + timeout
    while True:
        value = condition()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")
        time.sleep(every)


def wait_for_job(app: RunningApp, workspace: str, number: int, state: str) -> dict[str, Any]:
    """Wait until the Job reaches ``state`` and return it; fail with the last state seen when it does not."""
    seen: dict[str, Any] = {}

    def reached() -> bool:
        seen.update(app.get(f"/workspaces/{workspace}/jobs/{number}"))
        return seen["state"] == state

    app.wait_until(reached, f"Job #{number} to be {state} (last seen: {seen.get('state')})")
    return seen


def wait_for_queue(app: RunningApp, workspace: str, number: int, state: str) -> dict[str, Any]:
    """Wait until the Queue reaches ``state`` and return it; fail with the last state seen when it does not."""
    seen: dict[str, Any] = {}

    def reached() -> bool:
        seen.update(app.get(f"/workspaces/{workspace}/queues/{number}"))
        return seen["state"] == state

    app.wait_until(reached, f"Queue #{number} to be {state} (last seen: {seen.get('state')})")
    return seen
