"""JSON-RPC over the ACP subprocess: one dispatcher thread, request/response matching and cancellation.

Lock order (one direction only; never take a lock to the left while holding one to its right)::

    AcpSession._stop_lock  ->  AcpSession._lock  ->  AcpRpcTransport._lock

The transport takes only its own lock, and never calls the session or the turn runner while holding it: the callbacks
run on the dispatcher thread with no lock held.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

from .backend import AcpTransportBackend
from .client import AcpCancelledError, AcpError, AcpProtocolError
import contextlib

Message = tuple[str, Any]


class AcpRpcTransport:
    """Sends the Client's requests and sorts what the Agent writes back.

    A reply to a request made through ``call_rpc`` goes to the caller waiting for it. Everything else (notifications,
    requests of the Agent, a reply nobody waits for) goes to ``on_message``; the end of the Agent's output goes to
    ``on_eof``. ``close`` and the end of the output both release every waiting caller at once."""

    def __init__(
        self,
        client: AcpTransportBackend,
        *,
        on_message: Callable[[str, dict[str, Any]], None],
        on_eof: Callable[[bool], None],
    ) -> None:
        self.client = client
        self._on_message = on_message
        self._on_eof = on_eof
        self._lock = threading.Lock()
        self._waiters: dict[Any, queue.Queue[Message]] = {}
        self._open = False  # requests are accepted: set by open(), cleared by close() and by the end of the output
        self._closed = False
        self._dispatcher: threading.Thread | None = None

    @property
    def dispatching(self) -> bool:
        return self._dispatcher is not None

    def open(self) -> None:
        with self._lock:
            self._open = True

    def start_dispatch(self) -> None:
        self._dispatcher = threading.Thread(
            target=self._dispatch_loop, name=f"acp-dispatch-{self.client.pid}", daemon=True
        )
        self._dispatcher.start()

    def close(self) -> None:
        """Refuse new requests, stop the dispatcher and release every caller that is still waiting."""
        with self._lock:
            self._open = False
            self._closed = True
            waiters = list(self._waiters.values())
        for waiter in waiters:
            waiter.put(("eof", None))

    def _running(self) -> bool:
        with self._lock:
            return self._open and self.client.alive()

    def call(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 30.0,
        cancel: threading.Event | None = None,
    ) -> Any:
        """``call_rpc`` under the name ``AcpClient.call`` has, so settings can be applied through either."""
        return self.call_rpc(method, params, timeout=timeout, cancel=cancel)

    def call_rpc(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 30.0,
        cancel: threading.Event | None = None,
    ) -> Any:
        """Send one JSON-RPC request through the dispatcher and wait for its matching reply."""
        if cancel is not None and cancel.is_set():
            raise AcpCancelledError(f"cancelled before ACP {method!r}")
        waiter: queue.Queue[Message] = queue.Queue()
        req_id = self.client.next_id()
        with self._lock:
            if not self._open:
                raise AcpProtocolError("the ACP Agent process is not running")
            self._waiters[req_id] = waiter
        try:
            self.client.write({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            deadline = time.monotonic() + timeout
            while True:
                if cancel is not None and cancel.is_set():
                    raise AcpCancelledError(f"cancelled while waiting for ACP {method!r}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AcpProtocolError(f"timed out waiting for ACP {method!r}")
                try:
                    kind, msg = waiter.get(timeout=min(0.1 if cancel is not None else 0.2, remaining))
                except queue.Empty:
                    if not self._running():
                        raise AcpProtocolError(f"the ACP Agent closed stdout during {method!r}") from None
                    continue
                if kind == "eof":
                    tail = f": {self.client.stderr_tail[-300:]}" if self.client.stderr_tail else ""
                    raise AcpProtocolError(f"the ACP Agent closed stdout during {method!r}{tail}")
                if "error" in msg:
                    err = msg["error"] or {}
                    code = err.get("code")
                    raise AcpProtocolError(
                        str(err.get("message") or f"ACP {method!r} failed"),
                        code if isinstance(code, int) else None,
                    )
                return msg.get("result")
        finally:
            with self._lock:
                self._waiters.pop(req_id, None)

    def send_cancel(self, session_id: str, pending: list[tuple[Any, str]]) -> None:
        """Tell the Agent to stop the turn and answer each request it waits on (``(rpc id, kind)``) as cancelled."""
        with contextlib.suppress(AcpError):
            self.client.send_notification("session/cancel", {"sessionId": session_id})
        for rpc_id, kind in pending:
            with contextlib.suppress(AcpError):
                self.client.send_result(
                    rpc_id,
                    {"outcome": {"outcome": "cancelled"}} if kind == "permission" else {"action": "cancel"},
                )

    def _finish_dispatch(self) -> None:
        with self._lock:
            self._open = False
            waiters = list(self._waiters.values())
            closed = self._closed
        for waiter in waiters:
            waiter.put(("eof", None))
        try:
            self._on_eof(closed)
        except Exception:
            logging.getLogger("towaflow.agent").exception("ACP EOF handler failed")

    def _dispatch_loop(self) -> None:
        eof_sent = False
        try:
            while True:
                item = self.client.poll_message(0.2)
                if item is None:
                    with self._lock:
                        if self._closed:
                            return
                    continue
                kind, msg = item
                if kind == "eof":
                    self._finish_dispatch()
                    eof_sent = True
                    return
                if not isinstance(msg, dict):
                    continue
                if "id" in msg and "method" not in msg:
                    with self._lock:
                        waiter = self._waiters.get(msg["id"])
                    if waiter is not None:
                        waiter.put((kind, msg))
                        continue
                try:
                    self._on_message(kind, msg)
                except Exception:
                    logging.getLogger("towaflow.agent").exception("ACP message handler failed")
        except Exception:
            logging.getLogger("towaflow.agent").exception("ACP dispatch loop failed unexpectedly")
        finally:
            if not eof_sent:
                with self._lock:
                    closed = self._closed
                if not closed:
                    self._finish_dispatch()
