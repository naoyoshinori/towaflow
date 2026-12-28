"""Stop the Daemon's execution systems together: one cancellation phase, then one shared deadline."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Protocol

from ..infra.logs import event

#: The Daemon's graceful-stop budget (docs/design/architecture.md): the total for every system together.
SHUTDOWN_BUDGET_SEC = 30.0


class Stoppable(Protocol):
    def request_shutdown(self) -> None: ...

    def wait_for_shutdown(self, deadline: float) -> list[str]: ...


def stop_execution(
    systems: list[Stoppable],
    close: Callable[[], None],
    *,
    budget_sec: float = SHUTDOWN_BUDGET_SEC,
) -> list[str]:
    """Stop every system, then call `close` (the Database). Returns what was still running at the deadline.

    1. Every system refuses new work and cancels what it runs, before any of them waits.
    2. They are waited for against one deadline, so a slow system leaves less time for the next, never more.
    3. Work still running at the deadline is logged. `close` is called anyway: those threads are daemon threads that
       die with the process, and a Job they leave open is closed by the recovery at the next start. A late write to the
       closed Database fails and is logged by its worker; it is not silently lost.
    """
    deadline = time.monotonic() + budget_sec
    for system in systems:
        try:
            system.request_shutdown()
        except Exception:
            logging.getLogger("towaflow.daemon").exception("could not signal %s to stop", type(system).__name__)
    left: list[str] = []
    for system in systems:
        try:
            left += system.wait_for_shutdown(deadline)
        except Exception:
            logging.getLogger("towaflow.daemon").exception("could not wait for %s", type(system).__name__)
    if left:
        event(
            "daemon",
            "Work was still running when the stop budget ended; closing the Database anyway",
            level=logging.WARNING,
            running=", ".join(left),
            budget_sec=budget_sec,
        )
    close()
    return left
