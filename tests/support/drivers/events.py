"""A client of ``GET /api/v1/events``, for scenarios about what a screen is told when something changes."""

from __future__ import annotations

import contextlib
import http.client
import json
import queue
import socket
import threading

from tests.support.oracles.openapi_contract import validate_sse_event


class EventStream:
    """Open the stream, then read events one at a time. ``token`` is the Bearer secret (the Daemon's own by default).

    ``next_event`` returns ``(name, data)`` and skips keep-alive comments; it returns ``None`` when the server ended
    the stream, and raises ``TimeoutError`` when nothing arrives in ``timeout`` seconds.
    """

    def __init__(self, app, token: str | None = None) -> None:
        secret = app.daemon.token if token is None else token
        headers = {"Authorization": f"Bearer {secret}"}
        if app.daemon.host is not None:
            headers["Host"] = app.daemon.host
        self.connection = http.client.HTTPConnection("127.0.0.1", app.daemon.port, timeout=10)
        self.connection.request("GET", "/api/v1/events", headers=headers)
        self.response = self.connection.getresponse()
        self.status = self.response.status
        self._lines: queue.Queue[bytes] = queue.Queue()
        self._closed = threading.Event()
        self._close_lock = threading.Lock()
        self._connection_closed = False
        self._error: OSError | ValueError | None = None
        self._reader = threading.Thread(
            target=self._read_lines,
            name="towaflow-event-stream-reader",
            daemon=True,
        )
        self._reader.start()

    def _read_lines(self) -> None:
        try:
            while not self._closed.is_set():
                fp = self.response.fp
                if fp is None:
                    return
                line = fp.readline()
                if not line:
                    return
                self._lines.put(line)
        except (OSError, ValueError) as exc:
            # Expected when close() shuts down the underlying response/socket from another thread
            # while readline() is blocked; record unexpected stream failures for next_event().
            if not self._closed.is_set():
                self._error = exc
        finally:
            self._lines.put(b"")

    def next_event(self, timeout: float = 5.0):
        name, data = None, None
        while True:
            try:
                line = self._lines.get(timeout=timeout)
            except queue.Empty as exc:
                raise TimeoutError("no event arrived in time") from exc
            if not line:
                self._lines.put(line)  # the stream ended: say so again to the next read
                if self._error is not None and not self._closed.is_set():
                    raise self._error
                return None
            text = line.decode("utf-8").rstrip("\r\n")
            if text.startswith(":"):
                continue
            if text.startswith("event:"):
                name = text[6:].strip()
            elif text.startswith("data:"):
                data = json.loads(text[5:].strip())
            elif text == "" and name is not None:
                validate_sse_event("/api/v1/events", name, data)
                return name, data

    def next_change(self, timeout: float = 5.0):
        """The next ``change`` event's data (``revision``, ``workspace``, ``areas``); ``None`` if the stream ended."""
        while True:
            event = self.next_event(timeout)
            if event is None:
                return None
            if event[0] == "change":
                return event[1]

    def changes_until_quiet(self, quiet: float = 1.0) -> list[dict]:
        """Every ``change`` that arrives until none has come for ``quiet`` seconds."""
        found: list[dict] = []
        while True:
            try:
                change = self.next_change(quiet)
            except TimeoutError:
                return found
            if change is None:
                return found
            found.append(change)

    def close(self, *, join_timeout: float = 5.0) -> None:
        with self._close_lock:
            if self._connection_closed:
                return
            self._closed.set()
            sock = self.connection.sock
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.shutdown(socket.SHUT_RDWR)  # wakes the reader thread before closing the HTTPResponse
            reader = self._reader
            if reader.is_alive() and reader is not threading.current_thread():
                reader.join(timeout=join_timeout)
                if reader.is_alive():
                    raise RuntimeError(
                        f"EventStream reader thread {reader.name!r} did not exit within {join_timeout}s; "
                        "skipping connection.close() to avoid racing with HTTPResponse.fp"
                    )
            self.connection.close()
            self._connection_closed = True

    def __enter__(self) -> EventStream:
        return self

    def __exit__(self, *exc) -> None:
        self.close()
