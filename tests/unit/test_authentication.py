"""Unit tests for API authentication, SSE ticket credential binding, and session validity."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pytest
from starlette.requests import Request

from towaflow.api.authentication import Authenticator
from towaflow.api.sse_tickets import SseTicketStore, TicketRecord
from towaflow.database import Database
from towaflow.initialize import initialize_home
from towaflow.services.sessions import COOKIE, Sessions
from towaflow.services.tokens import TokenService

pytestmark = pytest.mark.domain_platform


def _make_request(
    *,
    method: str = "GET",
    path: str = "/api/v1/events",
    query: str = "",
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
) -> Request:
    raw_headers: list[tuple[bytes, bytes]] = []
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_str.encode("latin-1")))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query.encode("ascii"),
        "headers": raw_headers,
    }
    return Request(scope)


class AuthenticationBranchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        initialize_home(self.root)
        self.db = Database(self.root / "towaflow.db")
        self.addCleanup(self.db.close)
        self.tokens = TokenService(self.db)
        self.sessions = Sessions(lifetime=3600, idle=300)
        self.tickets = SseTicketStore(ttl_seconds=60)
        self.launch_token = "launch-secret-token"
        self.auth = Authenticator(
            launch_token=self.launch_token,
            tokens=self.tokens,
            sessions=self.sessions,
            sse_tickets=self.tickets,
        )

    def test_non_bearer_authorization_header_does_not_fall_through_to_session_cookie(self) -> None:
        sid = self.sessions.create(None)
        req = _make_request(
            path="/api/v1/me",
            headers={"Authorization": "Basic dXNlcjpwYXNz"},
            cookies={COOKIE: sid},
        )
        res = self.auth.authenticate(req)
        self.assertEqual(getattr(res, "status_code", None), 401)

    def test_token_sourced_session_returns_401_when_token_service_is_disabled(self) -> None:
        sid = self.sessions.create("some-token")
        auth_no_tokens = Authenticator(
            launch_token=self.launch_token,
            tokens=None,
            sessions=self.sessions,
            sse_tickets=self.tickets,
        )
        req = _make_request(path="/api/v1/me", cookies={COOKIE: sid})
        res = auth_no_tokens.authenticate(req)
        self.assertEqual(getattr(res, "status_code", None), 401)

    def test_credential_identity_distinguishes_daemon_token_session_and_fallback(self) -> None:
        issued = self.tokens.create(name="ci-bot", role="viewer", workspaces=["*"])

        daemon_req = _make_request(headers={"Authorization": f"Bearer {self.launch_token}"})
        self.assertEqual(self.auth.credential_identity(daemon_req), ("daemon", None))

        token_req = _make_request(headers={"Authorization": f"Bearer {issued.secret}"})
        principal = self.auth.authenticate(token_req)
        token_req.state.principal = principal
        self.assertEqual(self.auth.credential_identity(token_req), ("token", "ci-bot"))

        sid = self.sessions.create(None)
        cookie_req = _make_request(cookies={COOKIE: sid})
        self.assertEqual(self.auth.credential_identity(cookie_req), ("session", sid))

        bare_req = _make_request()
        self.assertEqual(self.auth.credential_identity(bare_req), ("daemon", None))

    def test_cookie_session_sse_ticket_for_daemon_session(self) -> None:
        sid = self.sessions.create(None)
        ticket, _ = self.tickets.issue(kind="session", source=sid, stream="events")

        req = _make_request(path="/api/v1/events", query=f"ticket={ticket}")
        principal = self.auth.authenticate(req)
        self.assertEqual(getattr(principal, "name", None), "daemon")
        self.assertTrue(self.auth.still_valid(req))

        # Ending the session invalidates the active stream immediately.
        self.sessions.end(sid)
        self.assertFalse(self.auth.still_valid(req))

        # A ticket whose session already ended cannot authenticate.
        ticket2, _ = self.tickets.issue(kind="session", source=sid, stream="events")
        req2 = _make_request(path="/api/v1/events", query=f"ticket={ticket2}")
        res2 = self.auth.authenticate(req2)
        self.assertEqual(getattr(res2, "status_code", None), 401)

    def test_cookie_session_sse_ticket_for_issued_token_and_revocation(self) -> None:
        self.tokens.create(name="web-viewer", role="viewer", workspaces=["*"])
        sid = self.sessions.create("web-viewer")
        ticket, _ = self.tickets.issue(kind="session", source=sid, stream="events")

        req = _make_request(path="/api/v1/events", query=f"ticket={ticket}")
        principal = self.auth.authenticate(req)
        self.assertEqual(getattr(principal, "name", None), "token:web-viewer")
        self.assertTrue(self.auth.still_valid(req))

        # Revoking the underlying token invalidates both active stream and future tickets.
        self.tokens.revoke("web-viewer")
        self.assertFalse(self.auth.still_valid(req))

        ticket2, _ = self.tickets.issue(kind="session", source=sid, stream="events")
        req2 = _make_request(path="/api/v1/events", query=f"ticket={ticket2}")
        res2 = self.auth.authenticate(req2)
        self.assertEqual(getattr(res2, "status_code", None), 401)

    def test_sse_ticket_defensive_boundaries_and_still_valid_without_credentials(self) -> None:
        # Empty source or disabled token service returns 401 on ticket authentication.
        t_empty_tok, _ = self.tickets.issue(kind="token", source="", stream="events")
        res_empty_tok = self.auth.authenticate(_make_request(query=f"ticket={t_empty_tok}"))
        self.assertEqual(getattr(res_empty_tok, "status_code", None), 401)

        t_empty_sess, _ = self.tickets.issue(kind="session", source="", stream="events")
        res_empty_sess = self.auth.authenticate(_make_request(query=f"ticket={t_empty_sess}"))
        self.assertEqual(getattr(res_empty_sess, "status_code", None), 401)

        t_unknown_kind, _ = self.tickets.issue(kind="unknown", source="x", stream="events")
        res_unknown = self.auth.authenticate(_make_request(query=f"ticket={t_unknown_kind}"))
        self.assertEqual(getattr(res_unknown, "status_code", None), 401)

        # Token-sourced session ticket when tokens=None returns 401.
        sid = self.sessions.create("web-viewer")
        t_no_tokens, _ = self.tickets.issue(kind="session", source=sid, stream="events")
        auth_no_tokens = Authenticator(
            launch_token=self.launch_token,
            tokens=None,
            sessions=self.sessions,
            sse_tickets=self.tickets,
        )
        res_no_tokens = auth_no_tokens.authenticate(_make_request(query=f"ticket={t_no_tokens}"))
        self.assertEqual(getattr(res_no_tokens, "status_code", None), 401)

        # still_valid defensive cases: empty session source, unknown ticket kind, and bare request.
        req_empty_sess = _make_request()
        req_empty_sess.state.sse_ticket_record = TicketRecord("session", "", "events", 9999.0)
        self.assertFalse(self.auth.still_valid(req_empty_sess))

        req_unknown = _make_request()
        req_unknown.state.sse_ticket_record = TicketRecord("unknown", "x", "events", 9999.0)
        self.assertFalse(self.auth.still_valid(req_unknown))

        self.assertFalse(self.auth.still_valid(_make_request()))


if __name__ == "__main__":
    unittest.main()
