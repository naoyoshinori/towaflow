"""Web UI sessions: what the browser holds instead of a token (docs/design/security.md).

A session is made from a token (the start-up token or an issued one) by the session exchange and lives only in the
daemon's memory, so restarting the daemon ends every session. The browser gets an unpredictable id in a cookie; the
store keeps only its SHA-256 hash, so a memory dump does not hand out usable cookies. A session remembers which
token it came from (``None``: the start-up token, else the issued token's name) and holds no permissions of its own:
they are worked out from that token on every request (``api_deps``), so revoking or expiring the token ends the
session at once. A session also ends by itself after a lifetime, or after it has been idle for the idle limit.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

COOKIE = "towaflow_session"
COOKIE_PATH = "/api/v1"  # the cookie goes to the API only, never with a request for a page or a file

LIFETIME_BOUNDS = (60, 30 * 24 * 3600)  # seconds: a session lasts from a minute to thirty days
IDLE_BOUNDS = (60, 24 * 3600)  # seconds: and may stay unused from a minute to a day
DEFAULT_LIFETIME = 12 * 3600
DEFAULT_IDLE = 2 * 3600
DEFAULT_MAX_SESSIONS = 1024


@dataclass
class Session:
    source: str | None  # None: the start-up token; else the name of the issued token it was made from
    started: float
    last_seen: float


class Sessions:
    """The sessions of one daemon. Shared by every request thread."""

    def __init__(
        self,
        *,
        lifetime: int = DEFAULT_LIFETIME,
        idle: int = DEFAULT_IDLE,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.lifetime = _within(lifetime, LIFETIME_BOUNDS)
        self.idle = _within(idle, IDLE_BOUNDS)
        self.max_sessions = max(1, int(max_sessions))
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    @staticmethod
    def _key(session_id: str) -> str:
        return hashlib.sha256(session_id.encode("utf-8")).hexdigest()

    def _expired(self, session: Session, now: float) -> bool:
        return now - session.started >= self.lifetime or now - session.last_seen >= self.idle

    def create(self, source: str | None) -> str:
        """Start a session for the token named ``source`` (``None``: the start-up token); returns the cookie's id."""
        now = self._clock()
        session_id = secrets.token_urlsafe(32)  # 256 random bits; it contains no token
        with self._lock:
            for key in [k for k, s in self._sessions.items() if self._expired(s, now)]:
                del self._sessions[key]
            while len(self._sessions) >= self.max_sessions:
                oldest_key = min(self._sessions, key=lambda k: self._sessions[k].last_seen)
                del self._sessions[oldest_key]
            self._sessions[self._key(session_id)] = Session(source, now, now)
        return session_id

    def get(self, session_id: str) -> Session | None:
        """The live session with this id, counted as used now; ``None`` for an unknown or expired one."""
        key = self._key(session_id)
        now = self._clock()
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            if self._expired(session, now):
                del self._sessions[key]
                return None
            session.last_seen = now
            return session

    def peek(self, session_id: str) -> tuple[bool, str | None]:
        """Atomically check whether the session is still live and return `(alive, source)` without counting as use."""
        key = self._key(session_id)
        now = self._clock()
        with self._lock:
            session = self._sessions.get(key)
            if session is None or self._expired(session, now):
                return False, None
            return True, session.source

    def alive(self, session_id: str) -> bool:
        """Whether the session is still live, without counting as use: an open event stream must not keep it awake."""
        is_alive, _ = self.peek(session_id)
        return is_alive

    def source_of(self, session_id: str) -> str | None:
        """Where a live session came from (None: the start-up token), without counting as use."""
        is_alive, source = self.peek(session_id)
        return source if is_alive else None

    def end(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(self._key(session_id), None)

    def end_all(self, source: str | None) -> int:
        """End every session made from one token."""
        with self._lock:
            keys = [k for k, s in self._sessions.items() if s.source == source]
            for key in keys:
                del self._sessions[key]
            return len(keys)

    def __len__(self) -> int:
        with self._lock:
            return len(self._sessions)


def _within(value: int, bounds: tuple[int, int]) -> int:
    low, high = bounds
    return max(low, min(high, int(value)))
