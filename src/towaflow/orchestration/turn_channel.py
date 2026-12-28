"""Live per-turn event channel and SSE streaming for Chats and Jobs.

One `TurnChannel` exists per Chat or Job turn. The runtime publishes normalized events into it from its worker
thread; the API reads them as a resource-scoped SSE stream (`stream_events`). Persisted messages stay authoritative:
the live stream is a view.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable

from ..agents.contract import AgentAdapter, TurnResult
from .tool_log import ToolLog

Key = tuple[str, str, int]  # ("chat" | "job", workspace name, number)

BUFFER_EVENTS = 500
SUBSCRIBER_EVENTS = 2000
KEEP_ALIVE_SECONDS = 20.0
TERMINAL = ("agent.completed", "agent.failed", "agent.cancelled")
_HIDDEN = ("session_id", "external_id", "sessionID")


def _clean(data: dict) -> dict:
    """What leaves the daemon: the Agent's own IDs and anything not meant for the browser stay inside."""
    return {key: value for key, value in data.items() if key not in _HIDDEN}


class Subscription:
    def __init__(self, channel: TurnChannel, loop: asyncio.AbstractEventLoop) -> None:
        self.channel, self.loop = channel, loop
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=SUBSCRIBER_EVENTS)  # (id, event) pairs; None: the end
        self.overflowed = False
        self.closed = False

    def _put(self, item) -> None:  # runs on the subscriber's loop
        if item is None:
            self.closed = True
            while True:
                try:
                    self.queue.put_nowait(None)
                    return
                except asyncio.QueueFull:
                    try:
                        self.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
        if self.closed:
            return
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            self.overflowed = True

    def close(self) -> None:
        self.channel._remove(self)


MAX_SNAPSHOT_CHARS = 256_000


class TurnChannel:
    """The events of one turn: a bounded replay buffer, accumulated text snapshots, and the connected readers."""

    def __init__(self, key: Key, adapter: AgentAdapter, *, turn_id: str | None = None) -> None:
        self.key, self.adapter = key, adapter
        self.turn = turn_id or secrets.token_hex(8)  # identifies this turn on the requests/messages it records
        self._lock = threading.Lock()
        self._events: deque[tuple[int, dict]] = deque(maxlen=BUFFER_EVENTS)
        self._text_parts: dict[str, str] = {}
        self._next = 1
        self._subscribers: list[Subscription] = []
        self.finished = False
        self._closing = False
        self._replies_closed = False
        self._inflight_replies = 0
        self._reply_cond = threading.Condition(self._lock)
        self.phase: str | None = "working"
        self._held_end: tuple[str, dict] | None = None  # the end the Agent reported, published by `finish`
        self._on_end: list[Callable[[], None]] = []
        self.tools: ToolLog | None = None  # the turn's tool calls (set by its recorder)

    def begin_reply(self) -> AgentAdapter | None:
        """Register an in-flight request reply and return the live adapter, or None if the turn is ending."""
        with self._lock:
            if self.finished or self._replies_closed:
                return None
            self._inflight_replies += 1
            return self.adapter

    def end_reply(self) -> None:
        """Mark an in-flight request reply finished and wake any turn teardown waiting in :meth:`drain_replies`."""
        with self._reply_cond:
            self._inflight_replies = max(0, self._inflight_replies - 1)
            if self._inflight_replies == 0:
                self._reply_cond.notify_all()

    def drain_replies(self, timeout: float = 5.0) -> bool:
        """Stop accepting new replies and wait for any in-flight reply to finish delivering and persisting."""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._reply_cond:
            self._replies_closed = True
            while self._inflight_replies > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._reply_cond.wait(timeout=remaining)
            return True

    def on_end(self, callback: Callable[[], None]) -> None:
        """Call `callback` once, when the turn's stream ends (at once if it has)."""
        with self._lock:
            if not self.finished:
                self._on_end.append(callback)
                return
        try:
            callback()
        except Exception:
            logging.getLogger("towaflow.agent").exception("turn channel on_end callback failed")

    def publish(self, type_: str, data: dict | None = None) -> int | None:
        """Add an event from any thread. Nothing follows a terminal event."""
        with self._lock:
            if self.finished:
                return None
            event_id, self._next = self._next, self._next + 1
            clean_data = _clean(data or {})
            event = {"type": type_, "data": clean_data}
            self._events.append((event_id, event))
            if type_ == "agent.text.delta":
                part_id = str(clean_data.get("part_id") or "")
                chunk = clean_data.get("text")
                if isinstance(chunk, str) and chunk:
                    prev = self._text_parts.get(part_id, "")
                    if len(prev) < MAX_SNAPSHOT_CHARS:
                        self._text_parts[part_id] = (prev + chunk)[:MAX_SNAPSHOT_CHARS]
            elif type_ == "agent.text.snapshot":
                part_id = str(clean_data.get("part_id") or "")
                text = clean_data.get("text")
                if isinstance(text, str):
                    self._text_parts[part_id] = text[:MAX_SNAPSHOT_CHARS]
            elif type_ == "reset":
                self._text_parts.clear()
            if type_ == "agent.status" and isinstance(clean_data.get("phase"), str):
                self.phase = clean_data["phase"]
            if type_ in TERMINAL:
                self.finished = True
                self._replies_closed = True
                self.phase = None
            subscribers = list(self._subscribers)
            closers, self._on_end = (self._on_end, []) if type_ in TERMINAL else ([], self._on_end)
        for subscription in subscribers:
            self._send(subscription, (event_id, event))
            if type_ in TERMINAL:
                self._send(subscription, None)
        for close in closers:
            try:
                close()
            except Exception:
                logging.getLogger("towaflow.agent").exception("turn channel on_end callback failed")
        return event_id

    def hold_end(self, type_: str, data: dict) -> None:
        """The Agent says the turn is over. The stream does not end yet: the runtime saves the outcome first and then
        calls `finish`, so a client that reads the last event always finds the outcome stored."""
        self._held_end = (type_, data)

    def finish(self, result: TurnResult | None = None, *, reason: str | None = None) -> None:
        """End the turn's stream, with the end the Agent held back (`hold_end`) or, when it gave none (a start error,
        a Command Agent, a defect), one made from the result."""
        if self.finished:
            return
        held = self._held_end
        if held is not None:
            self.publish(*held)
        elif result is not None and result.ok:
            self.publish("agent.completed")
        elif result is not None and result.status == "cancelled":
            self.publish("agent.cancelled")
        else:
            message = reason or (result.reason if result is not None else None) or "the Agent failed"
            self.publish("agent.failed", {"message": message})

    def subscribe(self, loop: asyncio.AbstractEventLoop, last_id: int | None):
        """Return (replay, reset, ended, subscription, snapshot_parts). `reset` is True when events after `last_id` were
        dropped from the buffer: `snapshot_parts` restores the accumulated live text so nothing is lost on reconnect."""
        subscription = Subscription(self, loop)
        with self._lock:
            events = list(self._events)
            first = events[0][0] if events else self._next
            reset = (last_id is None and first > 1) or (last_id is not None and last_id + 1 < first)
            replay = [item for item in events if last_id is None or item[0] > last_id]
            snapshot_parts = dict(self._text_parts) if reset else {}
            ended = self.finished or self._closing
            if not ended:
                self._subscribers.append(subscription)
        return replay, reset, ended, subscription, snapshot_parts

    def open_tools(self) -> list[dict]:
        """The tool calls that run now. They are kept apart from the buffer, so a client that missed events (a
        `reset`) still sees them."""
        return self.tools.open_calls() if self.tools is not None else []

    def _send(self, subscription: Subscription, item) -> None:
        try:
            subscription.loop.call_soon_threadsafe(subscription._put, item)
        except RuntimeError:  # the reader's loop has already closed
            self._remove(subscription)

    def close_subscribers(self) -> None:
        """End every live SSE subscriber on this channel (used during daemon shutdown)."""
        with self._lock:
            self._closing = True
            subscribers = list(self._subscribers)
        for subscription in subscribers:
            self._send(subscription, None)

    def _remove(self, subscription: Subscription) -> None:
        with self._lock:
            if subscription in self._subscribers:
                self._subscribers.remove(subscription)


async def stream_events(
    channel: TurnChannel | None,
    last_id: int | None,
    *,
    is_disconnected: Callable[[], object],
    still_valid: Callable[[], bool],
    keep_alive: float = KEEP_ALIVE_SECONDS,
):
    """The body of a Chat's or Job's live event stream. Every event has an `id`; a client that reconnects sends
    the last one it saw (`Last-Event-ID`). `reset` tells it that events were lost. The stream ends after the turn's
    terminal event; with no turn to show, it says `idle` and ends."""
    if channel is None:
        yield "event: idle\ndata: {}\n\n"
        return
    replay, reset, ended, subscription, snapshot_parts = channel.subscribe(asyncio.get_running_loop(), last_id)
    try:
        if reset:
            yield "event: reset\ndata: {}\n\n"
            last_replay_id = replay[-1][0] if replay else None
            non_text_replay = [
                (event_id, event)
                for event_id, event in replay
                if event["type"] not in ("agent.text.delta", "agent.text.snapshot")
            ]
            snap_items = list(snapshot_parts.items())
            for index, (part_id, text) in enumerate(snap_items):
                payload = json.dumps({"part_id": part_id, "text": text}, ensure_ascii=False)
                is_last_snap = index == len(snap_items) - 1
                if is_last_snap and last_replay_id is not None and not non_text_replay:
                    yield f"event: agent.text.snapshot\nid: {last_replay_id}\ndata: {payload}\n\n"
                else:
                    yield f"event: agent.text.snapshot\ndata: {payload}\n\n"
            for event_id, event in non_text_replay:
                yield _frame(event_id, event)
        else:
            for event_id, event in replay:
                yield _frame(event_id, event)
        if reset and not ended:  # the calls the dropped events told about; no `id`, so the sequence is untouched
            with channel._lock:
                phase = None if channel.finished else channel.phase
            if phase is not None:
                yield f"event: agent.status\ndata: {json.dumps({'phase': phase}, ensure_ascii=False)}\n\n"
            for call in channel.open_tools():
                yield f"event: agent.tool.updated\ndata: {json.dumps(_clean(call), ensure_ascii=False)}\n\n"
        if ended:
            return
        while True:
            if subscription.closed or await _check(is_disconnected) or not still_valid():
                return
            try:
                item = await asyncio.wait_for(subscription.queue.get(), timeout=keep_alive)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if item is None:
                return
            if subscription.overflowed:
                yield "event: reset\ndata: {}\n\n"
                return  # the client reconnects and gets what the buffer still holds
            yield _frame(*item)
    finally:
        subscription.close()


def _frame(event_id: int, event: dict) -> str:
    return f"event: {event['type']}\nid: {event_id}\ndata: {json.dumps(event['data'], ensure_ascii=False)}\n\n"


async def _check(value: Callable[[], object]) -> bool:
    result = value()
    if asyncio.iscoroutine(result):
        result = await result
    return bool(result)
