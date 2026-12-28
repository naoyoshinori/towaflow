"""Who may talk to the Daemon: client address, Host, scheme and Origin (docs/design/security.md).

Two layers. ``RequestPolicy`` is a pure rule set, so every cell of the Host and Origin tables and the client-address
rule is checked with plain values. The Daemon scenarios then show the rules are in force on real requests and that
the start-up settings fit together.
"""

from __future__ import annotations

import socket
import unittest

import pytest

from tests.support.app import BackendCase, RunningApp
from tests.support.levels import deep
from towaflow.infra.request_policy import RequestPolicy

pytestmark = pytest.mark.domain_platform

LOCAL = RequestPolicy(exposed=False)
EXPOSED = RequestPolicy(
    exposed=True, allowed_hosts=["towa.example", "Other.Example:8443", "[::1]"], allow_from=["10.0.0.0/8"]
)
PROXIED = RequestPolicy(
    exposed=True,
    allowed_hosts=["towa.example"],
    allow_from=["172.20.0.0/16"],
    proxy_from=["172.20.0.0/16"],
)


def check(policy, host, *, origin=None, peer="127.0.0.1", proto=None, scheme="http"):
    hosts = [] if host is None else host if isinstance(host, list) else [host]
    origins = [] if origin is None else origin if isinstance(origin, list) else [origin]
    got, refusal = policy.check(
        peer=peer, hosts=hosts, origins=origins, forwarded_proto=proto or [], connection_scheme=scheme
    )
    return got, (refusal.status if refusal else None)


class HostTests(unittest.TestCase):
    def test_a_loopback_listener_allows_exactly_the_loopback_names(self):
        for host in ("localhost", "localhost:8765", "LOCALHOST:1", "127.0.0.1:9", "[::1]:9", "localhost."):
            self.assertEqual(check(LOCAL, host)[1], None, host)
        for host in ("evil.example", "127.0.0.2:1", "0.0.0.0:1", "localhost.evil.example"):
            self.assertEqual(check(LOCAL, host)[1], 403, host)

    def test_a_missing_repeated_or_malformed_host_is_a_bad_request(self):
        self.assertEqual(check(LOCAL, None)[1], 400)
        self.assertEqual(check(LOCAL, ["localhost", "localhost"])[1], 400)
        for host in (
            "",
            " localhost",
            "local host",
            "localhost:",
            "localhost:0",
            "localhost:70000",
            "localhost:1x",
            "[::1",
            "[zz]",
            "a@b",
        ):
            self.assertEqual(check(LOCAL, host)[1], 400, repr(host))

    def test_an_entry_without_a_port_allows_any_port_and_one_with_a_port_only_that(self):
        self.assertIsNone(check(EXPOSED, "towa.example:1234")[1])
        self.assertIsNone(check(EXPOSED, "TOWA.example")[1])
        self.assertIsNone(check(EXPOSED, "other.example:8443")[1])
        self.assertEqual(check(EXPOSED, "other.example:9000")[1], 403)
        self.assertEqual(check(EXPOSED, "other.example")[1], 403)  # no port means 80 on http

    def test_an_exposed_listener_allows_only_what_is_listed(self):
        for host in ("localhost", "127.0.0.1", "0.0.0.0", "10.0.0.5:8765"):
            self.assertEqual(check(EXPOSED, host)[1], 403, host)
        self.assertIsNone(check(EXPOSED, "[::1]:5")[1])


class OriginTests(unittest.TestCase):
    def test_the_origin_must_be_the_origin_of_the_request(self):
        self.assertIsNone(check(LOCAL, "localhost:8765", origin="http://localhost:8765")[1])
        for origin in (
            "http://127.0.0.1:8765",  # another name for the same machine is another origin
            "http://localhost:8766",
            "https://localhost:8765",
            "http://evil.example",
            "null",
            "http://localhost:8765/",
            "http://localhost:8765/x",
            "http://user@localhost:8765",
            "ftp://localhost:8765",
            "localhost:8765",
            "",
        ):
            self.assertEqual(check(LOCAL, "localhost:8765", origin=origin)[1], 403, repr(origin))

    def test_a_repeated_origin_is_refused(self):
        same = "http://localhost:8765"
        self.assertEqual(check(LOCAL, "localhost:8765", origin=[same, same])[1], 403)

    def test_the_standard_port_is_filled_in_on_both_sides(self):
        self.assertIsNone(check(EXPOSED, "towa.example", origin="http://towa.example:80")[1])
        self.assertIsNone(check(EXPOSED, "towa.example:80", origin="http://towa.example")[1])
        self.assertIsNone(check(EXPOSED, "towa.example", origin="https://towa.example", scheme="https")[1])
        self.assertEqual(check(EXPOSED, "towa.example", origin="https://towa.example")[1], 403)  # http connection

    def test_an_ipv6_origin_is_compared_in_its_compressed_form(self):
        self.assertIsNone(check(LOCAL, "[::1]:8765", origin="http://[0:0:0:0:0:0:0:1]:8765")[1])

    def test_a_request_without_origin_is_allowed_here(self):
        self.assertIsNone(check(LOCAL, "localhost")[1])  # a cookie request without one is refused by authentication


class ClientAddressTests(unittest.TestCase):
    def test_only_the_networks_in_allow_from_may_connect(self):
        self.assertIsNone(check(EXPOSED, "towa.example", peer="10.1.2.3")[1])
        self.assertEqual(check(EXPOSED, "towa.example", peer="192.168.0.1")[1], 403)
        self.assertEqual(check(EXPOSED, "towa.example", peer="2001:db8::1")[1], 403)
        self.assertEqual(check(EXPOSED, "towa.example", peer=None)[1], 403)

    def test_a_client_on_this_computer_always_connects(self):
        for peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            self.assertIsNone(check(EXPOSED, "towa.example", peer=peer)[1], peer)

    def test_the_address_is_checked_before_the_host(self):
        self.assertEqual(check(EXPOSED, None, peer="192.168.0.1")[1], 403)  # not 400

    def test_without_allow_from_every_address_may_connect_on_a_loopback_listener(self):
        self.assertIsNone(check(LOCAL, "localhost", peer="192.168.0.1")[1])

    def test_without_allow_from_every_address_may_connect_on_an_exposed_listener_too(self):
        open_policy = RequestPolicy(exposed=True, allowed_hosts=["towa.example"])
        self.assertIsNone(check(open_policy, "towa.example", peer="203.0.113.9")[1])
        self.assertEqual(check(open_policy, "evil.example", peer="203.0.113.9")[1], 403)  # Host still applies


class SchemeTests(unittest.TestCase):
    def test_the_connection_decides_unless_a_trusted_proxy_reports_otherwise(self):
        self.assertEqual(check(EXPOSED, "towa.example", peer="10.1.1.1", proto=["https"])[0], "http")
        self.assertEqual(check(PROXIED, "towa.example", peer="172.20.0.2", proto=["https"])[0], "https")
        self.assertEqual(check(PROXIED, "towa.example", peer="172.20.0.2", proto=["http"], scheme="https")[0], "http")

    def test_a_forwarded_scheme_from_anyone_but_the_proxy_is_ignored(self):
        # the peer is on loopback, which is not in proxy_from here
        self.assertEqual(check(PROXIED, "towa.example", peer="127.0.0.1", proto=["https"])[0], "http")

    def test_nonsense_is_ignored_and_the_last_hop_wins(self):
        self.assertEqual(check(PROXIED, "towa.example", peer="172.20.0.2", proto=["gopher"])[0], "http")
        self.assertEqual(check(PROXIED, "towa.example", peer="172.20.0.2", proto=["http, https"])[0], "https")

    def test_a_forwarded_scheme_is_ignored_without_proxy_from(self):
        self.assertEqual(check(LOCAL, "localhost", proto=["https"])[0], "http")

    def test_the_origin_is_compared_with_the_forwarded_scheme(self):
        ok = check(PROXIED, "towa.example", origin="https://towa.example", peer="172.20.0.2", proto=["https"])
        bad = check(PROXIED, "towa.example", origin="http://towa.example", peer="172.20.0.2", proto=["https"])
        self.assertEqual((ok[1], bad[1]), (None, 403))


class StartUpTests(unittest.TestCase):
    def test_a_policy_refuses_an_invalid_setting(self):
        for kwargs in (
            {"allowed_hosts": []},
            {"allowed_hosts": ["bad host"]},
            {"allow_from": ["not-a-network"]},
            {"proxy_from": ["x"]},
        ):
            with self.assertRaises(ValueError):
                RequestPolicy(exposed=True, **kwargs)

    def test_an_exposed_listener_defaults_to_loopback_allowed_hosts(self):
        policy = RequestPolicy(exposed=True)
        self.assertIsNone(check(policy, "localhost:8765")[1])
        self.assertIsNone(check(policy, "127.0.0.1:8765")[1])
        self.assertIsNone(check(policy, "[::1]:8765")[1])
        self.assertEqual(check(policy, "evil.example")[1], 403)


def _raw(app: RunningApp, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", app.daemon.port), timeout=10) as sock:
        sock.sendall(request)
        sock.settimeout(10)
        chunks = []
        try:
            while chunk := sock.recv(65536):
                chunks.append(chunk)
        except TimeoutError:
            # Server may keep the raw HTTP/1.1 connection open after sending the response;
            # only treat timeout as end-of-response when at least some bytes were received.
            if not chunks:
                raise
        return b"".join(chunks)


class LoopbackDaemonTests(BackendCase):
    def test_a_foreign_host_is_refused_on_every_route(self):
        for path in ("/status", "/me", "/events", "/openapi.json", "/nonexistent"):
            status, _, body = self.app.raw(
                "GET", path, headers={"Authorization": f"Bearer {self.app.daemon.token}", "Host": "evil.example"}
            )
            self.assertEqual(status, 403, path)
            self.assertEqual(body["error"]["code"], "forbidden", path)
        status, _, _ = self.app.raw("GET", "/status", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)  # the Host check runs before authentication

    def test_a_missing_or_repeated_host_is_a_bad_request(self):
        no_host = _raw(self.app, b"GET /api/v1/status HTTP/1.1\r\nConnection: close\r\n\r\n")
        twice = _raw(
            self.app,
            b"GET /api/v1/status HTTP/1.1\r\nHost: localhost\r\nHost: localhost\r\nConnection: close\r\n\r\n",
        )
        self.assertTrue(no_host.startswith(b"HTTP/1.1 400"), no_host[:40])
        self.assertTrue(twice.startswith(b"HTTP/1.1 400"), twice[:40])

    def test_a_foreign_origin_is_refused_for_a_bearer_token_too(self):
        auth = {"Authorization": f"Bearer {self.app.daemon.token}"}
        for origin in ("http://evil.example", "null"):
            status, _, _ = self.app.raw("GET", "/me", headers={**auth, "Origin": origin})
            self.assertEqual(status, 403, origin)
        own = f"http://127.0.0.1:{self.app.daemon.port}"
        status, _, _ = self.app.raw("GET", "/me", headers={**auth, "Origin": own})
        self.assertEqual(status, 200)


@deep
class ExposedDaemonTests(unittest.TestCase):
    CONFIG = '[daemon]\nhost = "0.0.0.0"\nallowed_hosts = ["towa.example"]\nallow_from = ["10.0.0.0/8"]\n'

    def test_it_answers_only_to_its_allowed_host(self):
        with RunningApp(config=self.CONFIG, host="towa.example") as app:
            self.assertEqual(app.raw("GET", "/status", headers={})[0], 401)
            self.assertEqual(app.call("GET", "/me", token=app.daemon.token).status, 200)
            localhost = app.raw("GET", "/status", headers={"Host": f"127.0.0.1:{app.daemon.port}"})
            self.assertEqual(localhost[0], 403)  # the listen address is never an allowed host

    def test_the_command_line_client_still_reaches_it(self):
        with RunningApp(config=self.CONFIG, host="towa.example") as app:
            self.assertIn("towa.example", app.daemon.cli("status"))

    def test_exposed_listener_starts_with_default_allowed_hosts_and_refuses_empty(self):
        with RunningApp(start_args=("--host", "0.0.0.0"), host="localhost") as app:
            self.assertEqual(app.call("GET", "/me", token=app.daemon.token).status, 200)
            foreign = app.raw("GET", "/status", headers={"Host": "evil.example"})
            self.assertEqual(foreign[0], 403)
        with self.assertRaises(AssertionError):
            RunningApp(config='[daemon]\nhost = "0.0.0.0"\nallowed_hosts = []\n').start()

    def test_without_allow_from_it_starts_and_warns_that_no_client_address_is_restricted(self):
        cfg = '[daemon]\nhost = "0.0.0.0"\nallowed_hosts = ["towa.example"]\n'
        with RunningApp(config=cfg, host="towa.example") as app:
            self.assertEqual(app.call("GET", "/me", token=app.daemon.token).status, 200)
            logs = [path for path in app.state_files() if path.suffix == ".log"]
            self.assertTrue(any("no client address is restricted" in path.read_text() for path in logs), logs)

    def test_with_proxy_from_a_given_allow_from_must_lie_inside_proxy_from(self):
        base = '[daemon]\nhost = "0.0.0.0"\nallowed_hosts = ["towa.example"]\n'
        with self.assertRaises(AssertionError):
            RunningApp(config=base + 'allow_from = ["0.0.0.0/0"]\nproxy_from = ["172.20.0.0/16"]\n').start()
        for accepted in (
            base + 'allow_from = ["172.20.0.0/16"]\nproxy_from = ["172.20.0.0/16"]\n',
            base + 'proxy_from = ["172.20.0.0/16"]\n',  # no allow_from: the network keeps other clients away
        ):
            with RunningApp(config=accepted, host="towa.example") as app:
                self.assertEqual(app.call("GET", "/me", token=app.daemon.token).status, 200)


@deep
class ProxiedDaemonTests(unittest.TestCase):
    def test_a_cookie_is_secure_when_the_trusted_proxy_says_https(self):
        with RunningApp(config='[daemon]\nproxy_from = ["127.0.0.1", "::1"]\n') as app:
            headers = {"Authorization": f"Bearer {app.daemon.token}"}
            plain = app.raw("POST", "/auth/session", headers=headers)[1]["Set-Cookie"]
            secure = app.raw("POST", "/auth/session", headers={**headers, "X-Forwarded-Proto": "https"})[1][
                "Set-Cookie"
            ]
            self.assertNotIn("Secure", plain)
            self.assertIn("Secure", secure)


if __name__ == "__main__":
    unittest.main()
