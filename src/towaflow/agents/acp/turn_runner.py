"""One turn of a resident ACP session, and what happens to the session between turns.

Lock order (one direction only; never take a lock to the left while holding one to its right)::

    AcpSession._stop_lock  ->  AcpSession._lock  ->  AcpRpcTransport._lock

The runner has no lock of its own: everything it shares with the session (the turn state, the background tools, the
lease) is guarded by the session's ``_lock``, which it receives from the session. It never takes ``_stop_lock`` and
never calls the transport while holding ``_lock`` except through ``AcpSession.stop``.
"""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from ..contract import AdapterError, AgentEvent, TurnObserver, TurnResult
from .client import AcpError
from .mapper import TERMINAL_TOOL_STATES, AcpTurnState, clean_title, question_content
from .permissions import handle_agent_request
from .session_setup import with_sign_in_hint

if TYPE_CHECKING:
    from .session import AcpSession

_TERMINAL_TOOL_STATES = TERMINAL_TOOL_STATES


def guard(call, *args) -> None:
    """Call an observer; a failing observer never breaks the session."""
    try:
        call(*args)
    except Exception:
        logging.getLogger("towaflow.agent").exception("an Agent turn observer failed")


def give_title(title: str | None, observer: TurnObserver) -> None:
    if title is None:
        return
    try:
        observer.title(title)
    except Exception:
        logging.getLogger("towaflow.agent").exception("could not keep the title of an ACP session")


class AcpTurnRunner:
    """Runs ``session/prompt`` turns on a live session, keeps track of background tools and answers the Agent's
    messages between turns."""

    def __init__(self, session: AcpSession) -> None:
        self.session = session
        self.client = session.client
        self._lock = session._lock
        self._busy = False
        self._leased = False
        self._lease_observer: TurnObserver | None = None
        self._lease_tool_state: AcpTurnState | None = None
        self.bg_changed = threading.Event()
        self._state: AcpTurnState | None = None
        self._observer: TurnObserver | None = None
        self.inbox: queue.Queue[tuple[str, Any]] | None = None  # what the running turn is sent; None between turns
        self._background_tools: dict[str, dict[str, Any]] = {}
        self._idle_tool_state = AcpTurnState(
            "",
            cwd=None if getattr(session, "is_container", False) else session.cwd,
            container_mode=bool(getattr(session, "is_container", False)),
        )
        self._last_title: str | None = None

    def sync_runtime_cwd(self) -> None:
        """Refresh idle tool state once the backend's live ``runtime_cwd`` has been negotiated."""
        with self._lock:
            self._idle_tool_state.cwd = getattr(self.session, "runtime_cwd", self.session.cwd)
            self._idle_tool_state.container_mode = bool(getattr(self.session, "is_container", False))

    # --- state shared with the session (caller holds the session's lock where the name says so) --------------

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy or self._leased

    def stopped_locked(self) -> queue.Queue[tuple[str, Any]] | None:
        """The session is being stopped: forget the background tools and return the inbox of a running turn."""
        self._background_tools.clear()
        return self.inbox

    def open_background_tools(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._background_tools.values()]

    def has_background_activity(self) -> bool:
        if not self.session.alive():
            return False
        with self._lock:
            if self._background_tools:
                return True
        return self.session.has_external_children()

    def begin_lease(self, observer: TurnObserver) -> None:
        """Mark the session leased for an active execution so idle reaping or LRU eviction never reaps it."""
        tool_state = AcpTurnState(
            self.session.session_id or "",
            cwd=getattr(self.session, "runtime_cwd", self.session.cwd),
            container_mode=bool(getattr(self.session, "is_container", False)),
        )
        with self._lock:
            self._leased = True
            self._lease_observer = observer
            self._lease_tool_state = tool_state
            self.session.last_used = time.monotonic()

    def end_lease(self) -> None:
        """Release the execution lease acquired by ``begin_lease``."""
        with self._lock:
            self._leased = False
            self._lease_observer = None
            self._lease_tool_state = None
            self.session.last_used = time.monotonic()

    @contextmanager
    def lease(self, observer: TurnObserver) -> Iterator[None]:
        """Hold the session across a full logical execution (initial turn, background wait, and evaluation turns)
        so idle reaping or LRU eviction never reaps it between subturns."""
        self.begin_lease(observer)
        try:
            yield
        finally:
            self.end_lease()

    # --- what the dispatcher hands over -----------------------------------------------------------------------

    def route(self, kind: str, msg: dict[str, Any]) -> None:
        """A message that is not the reply to a request of the Client: it goes to the running turn, or is handled
        here when the session is between turns (a reply nobody waits for is dropped)."""
        with self._lock:
            inbox = self.inbox
        if inbox is not None:
            inbox.put((kind, msg))
        elif not ("id" in msg and "method" not in msg):
            self.handle_idle_message(msg)

    def handle_idle_message(self, msg: dict[str, Any]) -> None:
        """Process notifications or unexpected requests arriving between turns while the session stays resident."""
        if "method" in msg and "id" in msg:
            method = msg.get("method")
            try:
                if method == "elicitation/create":
                    self.client.send_result(msg["id"], {"action": "decline"})
                elif method == "session/request_permission":
                    self.client.send_result(msg["id"], {"outcome": {"outcome": "cancelled"}})
                else:
                    self.client.send_error(msg["id"], -32601, f"Method not supported while idle: {method}")
            except AcpError:
                pass
            return

        if msg.get("method") != "session/update":
            return
        params = msg.get("params")
        if not isinstance(params, dict) or params.get("sessionId") not in (None, self.session.session_id):
            return
        update = params.get("update")
        if not isinstance(update, dict):
            return
        kind = update.get("sessionUpdate")
        if kind == "session_info_update":
            title = clean_title(update.get("title"))
            if title is not None and title != self._last_title:
                self._last_title = title
                with self._lock:
                    lease_observer = self._lease_observer
                if lease_observer is not None:
                    give_title(title, lease_observer)
                elif self.session.on_idle_title is not None:
                    guard(self.session.on_idle_title, title)
            return
        if kind in ("tool_call", "tool_call_update"):
            call_id = str(update.get("toolCallId") or "")
            if not call_id:
                return
            status = str(update.get("status") or "pending")
            with self._lock:
                lease_observer = self._lease_observer
                lease_tool_state = self._lease_tool_state
                if status in _TERMINAL_TOOL_STATES:
                    self._background_tools.pop(call_id, None)
                else:
                    self._background_tools[call_id] = {
                        "call_id": call_id,
                        "tool": str(update.get("name") or update.get("kind") or "tool"),
                        "title": str(update.get("title") or "")[:200],
                        "status": status,
                    }
            if lease_observer is not None and lease_tool_state is not None:
                for event in lease_tool_state.feed_notification(msg):
                    self._emit(lease_observer, event)
            elif self.session.on_idle_tool_update is not None:
                with self._lock:
                    idle_events = self._idle_tool_state.feed_notification(msg)
                for event in idle_events:
                    if event.type.startswith("agent.tool."):
                        guard(self.session.on_idle_tool_update, dict(event.data))
            self.bg_changed.set()

    # --- requests during an active turn -----------------------------------------------------------------------

    def deliver(self, kind: str, external_id: str, reply: Any) -> None:
        if kind not in ("permission", "question"):
            raise AdapterError(f"ACP delivers permission decisions and answers only, not {kind!r}")
        with self._lock:
            state, observer = self._state, self._observer
            if not self.session._alive or state is None or external_id not in state.pending:
                raise AdapterError("this ACP permission request is no longer pending")
            rpc_id, pending_kind, how = state.pending[external_id]
            if pending_kind != kind:
                raise AdapterError(f"this ACP request is a {pending_kind}, not a {kind}")
            result: dict[str, Any]
            if kind == "permission":
                option_id = how.get(reply)
                if option_id is None:
                    raise AdapterError(f"the ACP Agent did not offer a {reply!r} option for this request")
                result = {"outcome": {"outcome": "selected", "optionId": option_id}}
            else:
                result = {"action": "accept", "content": question_content(how, reply)}
            state.pending.pop(external_id, None)
        try:
            self.client.send_result(rpc_id, result)
        except AcpError as exc:
            raise AdapterError(f"could not send the reply to the ACP Agent: {exc}") from exc
        if observer is not None:
            guard(observer.request_resolved, kind, external_id, reply)

    def is_pending(self, kind: str, external_id: str) -> bool:
        if kind not in ("permission", "question"):
            return False
        with self._lock:
            if not self.session._alive or not self.client.alive():
                raise AdapterError("the ACP Agent of this turn is no longer running")
            if self._state is None:
                return False
            entry = self._state.pending.get(external_id)
            return entry is not None and entry[1] == kind

    # --- waiting for background work --------------------------------------------------------------------------

    def wait_for_background(
        self,
        cancel: threading.Event | None = None,
        *,
        timeout_sec: float,
        poll_interval_sec: float | None = None,
        include_tools: bool = False,
    ) -> str:
        """Passively wait until active background work finishes, returning
        ``"done"``, ``"cancelled"``, ``"dead"``, or ``"timeout"``."""
        if poll_interval_sec is None:
            # Linux reads /proc directly; non-Linux POSIX (macOS) spawns `ps`, so poll slightly less aggressively.
            base_poll = 0.25 if (sys.platform.startswith("linux") or sys.platform == "win32") else 0.5
        else:
            base_poll = poll_interval_sec
        active = self.has_background_activity if include_tools else self.session.has_external_children
        started = time.monotonic()
        deadline = started + max(0.0, timeout_sec)
        while True:
            if cancel is not None and cancel.is_set():
                return "cancelled"
            if not self.session.alive():
                return "dead"
            if not active():
                return "done"
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                return "timeout"
            elapsed = now - started
            interval = max(base_poll, 2.0) if elapsed >= 30.0 else max(base_poll, 1.0) if elapsed >= 5.0 else base_poll
            wait_sec = min(interval, remaining)
            if not include_tools and cancel is not None:
                # External-child exit is polled, so waiting directly on `cancel` wakes immediately on cancellation.
                if cancel.wait(timeout=wait_sec):
                    return "cancelled"
                continue
            self.bg_changed.clear()
            if not self.session.alive():
                return "dead"
            if not active():
                return "done"
            self.bg_changed.wait(timeout=wait_sec)

    # --- running a turn ---------------------------------------------------------------------------------------

    def run_turn(
        self,
        prompt: str,
        observer: TurnObserver,
        cancel: threading.Event | None = None,
        *,
        emit_started: bool = True,
        emit_completed: bool = True,
        part_id: str = "acp_text",
    ) -> TurnResult:
        """Execute one ``session/prompt`` turn on the live session."""
        session = self.session
        if session.session_id is None:
            raise RuntimeError("ACP session has no session_id")
        started = time.monotonic()
        state = AcpTurnState(
            session.session_id,
            cwd=getattr(session, "runtime_cwd", session.cwd),
            container_mode=bool(getattr(session, "is_container", False)),
            part_id=part_id,
        )
        state.auth_methods = list(session.auth_methods)
        turn_inbox: queue.Queue[tuple[str, Any]] = queue.Queue()

        def finish(
            status: str,
            exit_code: int | None = None,
            text: str = "",
            reason: str | None = None,
            truncated: bool = False,
        ) -> TurnResult:
            return TurnResult(
                status,
                exit_code,
                text,
                self.client.stderr_tail,
                time.monotonic() - started,
                reason,
                session.session_id,
                stdout_truncated=truncated,
            )

        self.client.reset_stderr()
        with self._lock:
            self._busy = True
            self._state = state
            self._observer = observer
            self.inbox = turn_inbox
            session.last_used = started
        if session._grant is not None:
            session._grant.bind(observer)

        if emit_started:
            self._emit(observer, AgentEvent("agent.started", {"session_id": session.session_id}))

        try:
            try:
                prompt_id = self.client.send_request(
                    "session/prompt",
                    {"sessionId": session.session_id, "prompt": [{"type": "text", "text": prompt}]},
                )
            except AcpError as exc:
                message = str(exc)
                self._emit(observer, AgentEvent("agent.failed", {"message": message}))
                return finish("failed", reason=message)

            aborted_at: float | None = None
            while True:
                now = time.monotonic()
                if cancel is not None and cancel.is_set() and aborted_at is None:
                    aborted_at = now
                    self._send_cancel(state)
                if aborted_at is not None and now - aborted_at > session.abort_wait_sec:
                    self._emit(observer, AgentEvent("agent.cancelled"))
                    return finish("cancelled", text=state.text, reason="turn cancelled", truncated=state.truncated)

                try:
                    item = turn_inbox.get(timeout=0.1)
                except queue.Empty:
                    if not self.client.alive() and aborted_at is not None:
                        self._emit(observer, AgentEvent("agent.cancelled"))
                        return finish("cancelled", text=state.text, reason="turn cancelled", truncated=state.truncated)
                    continue

                kind, msg = item
                if kind == "eof":
                    if aborted_at is not None:
                        self._emit(observer, AgentEvent("agent.cancelled"))
                        return finish("cancelled", text=state.text, reason="turn cancelled", truncated=state.truncated)
                    tail = f": {self.client.stderr_tail[-300:]}" if self.client.stderr_tail else ""
                    message = f"the ACP Agent exited before finishing the turn{tail}"
                    self._emit(observer, AgentEvent("agent.failed", {"message": message}))
                    return finish("failed", text=state.text, reason=message, truncated=state.truncated)

                if "id" in msg and "method" not in msg and msg["id"] == prompt_id:
                    if "error" in msg:
                        if aborted_at is not None:
                            self._emit(observer, AgentEvent("agent.cancelled"))
                            return finish(
                                "cancelled", text=state.text, reason="turn cancelled", truncated=state.truncated
                            )
                        err = msg["error"] or {}
                        message = with_sign_in_hint(
                            str(err.get("message") or "the ACP Agent returned an error"),
                            err.get("code") if isinstance(err.get("code"), int) else None,
                            state.auth_methods,
                            container=bool(getattr(session, "is_container", False)),
                        )
                        self._emit(observer, AgentEvent("agent.failed", {"message": message}))
                        return finish("failed", text=state.text, reason=message, truncated=state.truncated)
                    stop_reason = (msg.get("result") or {}).get("stopReason")
                    if stop_reason == "cancelled" or aborted_at is not None:
                        self._emit(observer, AgentEvent("agent.cancelled"))
                        return finish("cancelled", text=state.text, reason="turn cancelled", truncated=state.truncated)
                    self._take_late_titles(turn_inbox, state, observer)
                    notice = state.trailing_notice()
                    if notice is not None:
                        self._emit(observer, AgentEvent("agent.failed", {"message": notice}))
                        return finish("failed", text=state.text, reason=notice, truncated=state.truncated)
                    self._sync_background_tools(state)
                    if emit_completed:
                        self._emit(observer, AgentEvent("agent.completed"))
                    return finish("exited", 0, state.text, truncated=state.truncated)

                if "method" in msg and "id" not in msg:
                    title = state.feed_title(msg)
                    if title is not None:
                        self._last_title = title
                        give_title(title, observer)
                    for event in state.feed_notification(msg):
                        if event.type == "agent.tool.completed":
                            call_id = event.data.get("call_id")
                            if call_id:
                                with self._lock:
                                    self._background_tools.pop(call_id, None)
                        self._emit(observer, event)
                elif "method" in msg and "id" in msg:
                    handle_agent_request(self.client, self._lock, state, msg, observer, cancel)
        finally:
            if session._grant is not None:
                session._grant.unbind(observer)
            with self._lock:
                self._idle_tool_state.session_id = session.session_id or ""
                self._idle_tool_state.tools.update(state.tools)
                for cid, payload in state.tool_data.items():
                    self._idle_tool_state.tool_data[cid] = dict(payload)
                if self._lease_tool_state is not None:
                    self._lease_tool_state.tools.update(state.tools)
                    for cid, payload in state.tool_data.items():
                        self._lease_tool_state.tool_data[cid] = dict(payload)
                self._state = None
                self._observer = None
                self.inbox = None
                self._busy = False
                session.last_used = time.monotonic()
            while True:
                try:
                    kind, msg = turn_inbox.get_nowait()
                except queue.Empty:
                    break
                if kind == "msg" and isinstance(msg, dict) and not ("id" in msg and "method" not in msg):
                    self.handle_idle_message(msg)

    def _sync_background_tools(self, state: AcpTurnState) -> None:
        """Record any tool call that stayed non-terminal at ``end_turn`` so background activity stays tracked."""
        with self._lock:
            for call_id, status in state.tools.items():
                if status in _TERMINAL_TOOL_STATES:
                    self._background_tools.pop(call_id, None)
                else:
                    self._background_tools[call_id] = {"call_id": call_id, "status": status}

    def _take_late_titles(
        self, turn_inbox: queue.Queue[tuple[str, Any]], state: AcpTurnState, observer: TurnObserver
    ) -> None:
        while True:
            try:
                kind, msg = turn_inbox.get_nowait()
            except queue.Empty:
                return
            if kind != "msg" or not isinstance(msg, dict):
                continue
            if "method" in msg and "id" not in msg:
                title = state.feed_title(msg)
                if title is not None:
                    self._last_title = title
                    give_title(title, observer)
                for event in state.feed_notification(msg):
                    if event.type == "agent.tool.completed":
                        call_id = event.data.get("call_id")
                        if call_id:
                            with self._lock:
                                self._background_tools.pop(call_id, None)
                    self._emit(observer, event)
            elif "method" in msg and "id" in msg:
                self.handle_idle_message(msg)

    def _send_cancel(self, state: AcpTurnState) -> None:
        if self.session.session_id is None:
            return
        with self._lock:
            pending = [(rpc_id, kind) for rpc_id, kind, _how in state.pending.values()]
            state.pending.clear()
        self.session.transport.send_cancel(self.session.session_id, pending)

    def _emit(self, observer: TurnObserver, event: AgentEvent) -> None:
        if event.type in ("agent.completed", "agent.failed", "agent.cancelled"):
            with self._lock:
                pass
        guard(observer.event, event)
