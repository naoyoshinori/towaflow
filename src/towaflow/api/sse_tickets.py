"""Short-lived, single-use, in-memory authentication tickets for browser EventSource SSE streams."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from datetime import timedelta

from ..infra.clock import format_utc, utc_now

SSE_TICKET_TTL_SECONDS = 30
DEFAULT_MAX_TICKETS = 1024
VALID_STREAMS = ("events", "agent_events")


@dataclass(frozen=True)
class TicketRecord:
    kind: str  # "daemon" | "token" | "session"
    source: str | None  # token name (for "token") or session_id (for "session") or None (for "daemon")
    stream: str  # "events" | "agent_events"
    expires_at: float


class SseTicketStore:
    """In-memory single-use SSE ticket store (never persisted to SQLite, never logged)."""

    def __init__(
        self,
        *,
        ttl_seconds: int = SSE_TICKET_TTL_SECONDS,
        max_tickets: int = DEFAULT_MAX_TICKETS,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_tickets = max(1, int(max_tickets))
        self._lock = threading.Lock()
        self._tickets: dict[str, TicketRecord] = {}

    def issue(self, *, kind: str, source: str | None, stream: str = "events") -> tuple[str, str]:
        if stream not in VALID_STREAMS:
            raise ValueError(f"stream must be one of: {', '.join(VALID_STREAMS)}")
        now = time.monotonic()
        ticket = secrets.token_urlsafe(32)
        expires_mono = now + self.ttl_seconds
        expires_iso = format_utc(utc_now() + timedelta(seconds=self.ttl_seconds))
        with self._lock:
            self._prune(now)
            while len(self._tickets) >= self.max_tickets:
                oldest_key = next(iter(self._tickets))
                del self._tickets[oldest_key]
            self._tickets[ticket] = TicketRecord(kind=kind, source=source, stream=stream, expires_at=expires_mono)
        return ticket, expires_iso

    def consume(self, ticket: str, *, stream: str) -> TicketRecord | None:
        """Atomically consume a ticket if valid, unexpired, and matching ``stream``."""
        if not ticket:
            return None
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            record = self._tickets.pop(ticket, None)
        if record is None or record.expires_at < now or record.stream != stream:
            return None
        return record

    def _prune(self, now: float) -> None:
        expired = [k for k, v in self._tickets.items() if v.expires_at < now]
        for k in expired:
            self._tickets.pop(k, None)
