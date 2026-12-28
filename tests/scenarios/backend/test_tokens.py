"""API tokens and role-based access, through the Web API.

A token carries a role (``viewer``, ``user``, or ``admin``), a Workspace scope (``["*"]`` or named Workspaces; ``admin``
always applies to ``["*"]``), and an optional expiry. Its secret is returned once, when the token is created; only a
hash is stored. Revoking takes effect on the next request.
"""

from __future__ import annotations

import threading

import pytest

from tests.support.app import BackendCase, grants

pytestmark = pytest.mark.domain_platform


class TokenCase(BackendCase):
    def create(self, role: str = "viewer", workspaces=None, **fields) -> dict:
        """Issue a token with the start-up token; defaults to viewer in every Workspace."""
        return self.app.post("/tokens", {"name": self.unique("token"), **grants(role, workspaces), **fields})

    def listed(self, name: str) -> dict:
        return next(t for t in self.app.get("/tokens")["items"] if t["name"] == name)


class CreatingTests(TokenCase):
    def test_a_token_is_created_with_role_workspaces_and_expiry_and_its_secret_works(self):
        workspace = self.make_workspace()

        created = self.create("user", [workspace], expires_at="2999-01-01T00:00:00+09:00")

        token = created["token"]
        self.assertEqual(token["role"], "user")
        self.assertEqual(token["workspaces"], [workspace])
        self.assertEqual(token["expires_at"], "2998-12-31T15:00:00.000Z")  # stored as UTC
        self.assertEqual((token["last_used"], token["revoked_at"]), (None, None))
        me = self.app.call("GET", "/me", token=created["secret"])
        self.assertEqual(me.data, {"name": f"token:{token['name']}", "role": "user", "workspaces": [workspace]})

    def test_the_secret_is_shown_once_and_is_not_kept(self):
        created = self.create()
        secret = created["secret"]

        self.assertGreaterEqual(len(secret), 32)
        self.assertNotIn("secret", self.listed(created["token"]["name"]))
        self.assertNotIn("secret", self.app.call("GET", "/tokens").data["items"][0])
        stored = b"".join(path.read_bytes() for path in self.app.state_files())
        self.assertIn(created["token"]["name"].encode(), stored)  # the search does read the stored token
        self.assertNotIn(secret.encode(), stored)  # only a hash of it is stored

    def test_every_token_has_its_own_secret(self):
        self.assertNotEqual(self.create()["secret"], self.create()["secret"])

    def test_use_updates_last_used(self):
        created = self.create()
        name = created["token"]["name"]
        self.assertIsNone(self.listed(name)["last_used"])

        self.app.call("GET", "/me", token=created["secret"])

        self.assertTrue(self.listed(name)["last_used"])

    def test_a_name_must_be_new_and_the_other_fields_valid(self):
        first = self.create()["token"]["name"]
        workspace = self.make_workspace()
        cases = {
            "duplicate name": ({"name": first, "role": "viewer", "workspaces": ["*"]}, 409),
            "empty name": ({"name": " ", "role": "viewer", "workspaces": ["*"]}, 400),
            "missing role": ({"name": "mr", "workspaces": ["*"]}, 400),
            "unknown role": ({"name": "ur", "role": "owner", "workspaces": ["*"]}, 400),
            "empty workspaces for viewer": ({"name": "ew", "role": "viewer", "workspaces": []}, 400),
            "empty workspaces for user": ({"name": "eu", "role": "user", "workspaces": []}, 400),
            "scoped admin": ({"name": "sa", "role": "admin", "workspaces": [workspace]}, 400),
            "wildcard plus specific": ({"name": "ws", "role": "user", "workspaces": ["*", workspace]}, 400),
            "a Workspace twice": ({"name": "pt", "role": "viewer", "workspaces": [workspace, workspace]}, 400),
            "date without a zone": (
                {"name": "dz", "role": "viewer", "workspaces": ["*"], "expires_at": "2999-01-01"},
                400,
            ),
            "unknown workspace": ({"name": "pr", "role": "viewer", "workspaces": ["missing"]}, 400),
            "unknown field": ({"name": "uf", "role": "viewer", "workspaces": ["*"], "secret": "mine"}, 400),
            "legacy system field": ({"name": "ls", "role": "viewer", "system": ["audit"], "workspaces": ["*"]}, 400),
        }

        for label, (body, status) in cases.items():
            with self.subTest(label):
                reply = self.app.call("POST", "/tokens", body)
                self.assertReply(reply, status, "conflict" if status == 409 else "invalid_request")

        self.assertEqual(
            [
                t["name"]
                for t in self.app.get("/tokens")["items"]
                if t["name"] in {"mr", "ur", "ew", "eu", "sa", "ws", "pt", "dz", "pr", "uf", "ls"}
            ],
            [],
        )

    def field_names(self, reply) -> list[str]:
        return [field["name"] for field in reply.data["error"]["fields"]]

    def test_every_independent_problem_is_reported_together_and_nothing_is_saved(self):
        body = {
            "name": " ",
            "role": "viewer",
            "workspaces": ["missing"],
            "expires_at": "2999-01-01",
        }

        reply = self.app.call("POST", "/tokens", body)

        self.assertReply(reply, 400, "invalid_request")
        self.assertCountEqual(self.field_names(reply), ["name", "workspaces", "expires_at"])
        self.assertEqual([t for t in self.app.get("/tokens")["items"] if t["name"].strip() == ""], [])

    def test_viewer_with_empty_workspaces_is_reported_under_workspaces(self):
        reply = self.app.call("POST", "/tokens", {"name": self.unique("token"), "role": "viewer", "workspaces": []})

        self.assertReply(reply, 400, "invalid_request")
        self.assertEqual(self.field_names(reply), ["workspaces"])

    def test_a_taken_name_alone_is_a_conflict_and_with_other_problems_a_400(self):
        first = self.create()["token"]["name"]

        alone = self.app.call("POST", "/tokens", {"name": first, "role": "viewer", "workspaces": ["*"]})
        mixed = self.app.call(
            "POST",
            "/tokens",
            {"name": first, "role": "viewer", "workspaces": ["*"], "expires_at": "2999-01-01"},
        )

        self.assertReply(alone, 409, "conflict")
        self.assertEqual(self.field_names(alone), ["name"])
        self.assertReply(mixed, 400, "invalid_request")
        self.assertCountEqual(self.field_names(mixed), ["name", "expires_at"])

    def test_admin_token_defaults_to_every_workspace_and_can_have_no_expiry(self):
        created = self.app.post("/tokens", {"name": self.unique("adm"), "role": "admin"})

        self.assertEqual(created["token"]["role"], "admin")
        self.assertEqual(created["token"]["workspaces"], ["*"])
        self.assertIsNone(created["token"]["expires_at"])
        self.assertReply(self.app.call("GET", "/tokens", token=created["secret"]), 200)

    def test_tokens_are_listed_and_managed_only_by_admin(self):
        name = self.create()["token"]["name"]
        for role in ("viewer", "user"):
            weak = self.app.make_token(self.unique(role), role, ["*"])
            self.assertReply(self.app.call("GET", "/tokens", token=weak), 403, "forbidden")
            self.assertReply(
                self.app.call("POST", "/tokens", {"name": "x", "role": "viewer", "workspaces": ["*"]}, token=weak),
                403,
                "forbidden",
            )
            self.assertReply(self.app.call("POST", f"/tokens/{name}/revoke", token=weak), 403, "forbidden")
            self.assertReply(self.app.call("DELETE", f"/tokens/{name}", token=weak), 403, "forbidden")

        self.assertIsNone(self.listed(name)["revoked_at"])


class RevokingTests(TokenCase):
    def test_a_revoked_token_is_refused_from_the_next_request(self):
        created = self.create()
        name, secret = created["token"]["name"], created["secret"]
        self.assertReply(self.app.call("GET", "/me", token=secret), 200)

        revoked = self.assertReply(self.app.call("POST", f"/tokens/{name}/revoke"), 200).data

        self.assertTrue(revoked["revoked_at"])
        self.assertReply(self.app.call("GET", "/me", token=secret), 401, "unauthorized")
        self.assertTrue(self.listed(name)["revoked_at"])  # the record stays in the list

    def test_revoking_twice_or_an_unknown_token_is_refused(self):
        name = self.create()["token"]["name"]
        self.app.post(f"/tokens/{name}/revoke")

        self.assertReply(self.app.call("POST", f"/tokens/{name}/revoke"), 409, "conflict")
        self.assertReply(self.app.call("POST", "/tokens/nothing/revoke"), 404, "not_found")

    def test_two_revocations_at_once_revoke_the_token_once(self):
        for _ in range(5):
            name = self.create()["token"]["name"]
            replies: list[int] = []
            threads = [
                threading.Thread(
                    target=lambda r=replies, n=name: r.append(self.app.call("POST", f"/tokens/{n}/revoke").status)
                )
                for _ in range(2)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(sorted(replies), [200, 409])
            revoked = [e for e in self.app.get("/audit?page_size=500")["items"] if e["kind"] == "token.revoked"]
            self.assertEqual(len([e for e in revoked if e["detail"].get("name") == name]), 1)

    def test_an_expired_token_is_refused(self):
        created = self.create(expires_at="2001-01-01T00:00:00Z")

        self.assertReply(self.app.call("GET", "/me", token=created["secret"]), 401, "unauthorized")

    def test_a_token_that_has_not_expired_yet_is_accepted(self):
        created = self.create(expires_at="2999-01-01T00:00:00Z")

        self.assertReply(self.app.call("GET", "/me", token=created["secret"]), 200)

    def test_revoking_one_token_leaves_the_others_working(self):
        one, two = self.create(), self.create()

        self.app.post(f"/tokens/{one['token']['name']}/revoke")

        self.assertReply(self.app.call("GET", "/me", token=two["secret"]), 200)

    def test_an_admin_token_can_issue_list_and_revoke_tokens_including_itself(self):
        created = self.create("admin", ["*"])
        name, secret = created["token"]["name"], created["secret"]

        other = self.assertReply(
            self.app.call(
                "POST",
                "/tokens",
                {"name": self.unique("sub"), "role": "user", "workspaces": ["*"]},
                token=secret,
            ),
            201,
        ).data["token"]["name"]
        listed = [t["name"] for t in self.app.call("GET", "/tokens", token=secret).data["items"]]
        self.assertIn(other, listed)
        self.assertReply(self.app.call("POST", f"/tokens/{other}/revoke", token=secret), 200)

        self.assertReply(self.app.call("POST", f"/tokens/{name}/revoke", token=secret), 200)
        self.assertReply(self.app.call("GET", "/tokens", token=secret), 401, "unauthorized")

    def test_deleting_requires_revoked_or_expired_status_and_frees_the_name(self):
        created = self.create()
        name = created["token"]["name"]

        self.assertReply(self.app.call("DELETE", f"/tokens/{name}"), 409, "conflict")
        self.assertReply(self.app.call("DELETE", "/tokens/nothing"), 404, "not_found")

        self.app.post(f"/tokens/{name}/revoke")
        self.assertReply(self.app.call("DELETE", f"/tokens/{name}"), 204)
        self.assertNotIn(name, [t["name"] for t in self.app.get("/tokens")["items"]])

        deleted_events = [
            e
            for e in self.app.get("/audit?page_size=500")["items"]
            if e["kind"] == "token.deleted" and e["detail"].get("name") == name
        ]
        self.assertEqual(len(deleted_events), 1)

        recreated = self.app.call("POST", "/tokens", {"name": name, "role": "viewer", "workspaces": ["*"]})
        self.assertReply(recreated, 201)

    def test_an_expired_token_can_be_deleted_directly(self):
        created = self.create(expires_at="2001-01-01T00:00:00Z")
        name = created["token"]["name"]

        self.assertReply(self.app.call("DELETE", f"/tokens/{name}"), 204)
        self.assertNotIn(name, [t["name"] for t in self.app.get("/tokens")["items"]])


class RolePolicyTests(TokenCase):
    """Verify the three-role hierarchy (viewer < user < admin) and Workspace scope boundaries."""

    def test_viewer_user_admin_boundaries(self):
        inside, outside = self.make_workspace("in"), self.make_workspace("out")
        viewer = self.app.make_token(self.unique("viewer"), "viewer", [inside])
        user = self.app.make_token(self.unique("user"), "user", [inside])
        admin = self.app.make_token(self.unique("admin"), "admin", ["*"])

        # Shared read endpoints: viewer, user, admin all succeed
        for tok in (viewer, user, admin):
            self.assertReply(self.app.call("GET", "/workspaces", token=tok), 200)
            self.assertReply(self.app.call("GET", "/knowledge", token=tok), 200)
            self.assertReply(self.app.call("GET", "/agent-presets", token=tok), 200)
            self.assertReply(self.app.call("GET", "/agent-tools", token=tok), 200)
            self.assertReply(self.app.call("GET", "/client-preferences/towaflow.web", token=tok), 200)

        # Workspace scope: inside visible, outside hidden (404) for scoped tokens
        self.assertReply(self.app.call("GET", f"/workspaces/{inside}/tasks", token=viewer), 200)
        self.assertReply(self.app.call("GET", f"/workspaces/{outside}/tasks", token=viewer), 404, "not_found")
        self.assertReply(self.app.call("GET", f"/workspaces/{outside}/tasks", token=user), 404, "not_found")
        self.assertReply(self.app.call("GET", f"/workspaces/{outside}/tasks", token=admin), 200)

        # viewer cannot mutate inside allowed workspace or shared library
        self.assertReply(
            self.app.call("POST", f"/workspaces/{inside}/tasks", {"title": "x"}, token=viewer), 403, "forbidden"
        )
        self.assertReply(
            self.app.call("POST", "/knowledge", {"type": "note", "title": "v", "content": "c"}, token=viewer),
            403,
            "forbidden",
        )
        self.assertReply(
            self.app.call("PATCH", "/client-preferences/towaflow.web", {"values": {"x": 1}}, token=viewer),
            403,
            "forbidden",
        )

        # user can mutate inside allowed workspace, knowledge, presets, client preferences
        self.assertReply(self.app.call("POST", f"/workspaces/{inside}/tasks", {"title": "u"}, token=user), 201)
        self.assertReply(self.app.call("PATCH", f"/workspaces/{inside}", {"display_name": "Updated"}, token=user), 200)
        created_k = self.assertReply(
            self.app.call("POST", "/knowledge", {"type": "note", "title": "u", "content": "c"}, token=user), 201
        ).data
        self.assertReply(self.app.call("DELETE", f"/knowledge/{created_k['id']}", token=user), 204)

        # user cannot access admin-only routes (create workspace, agent-tools write, system settings, audit, tokens)
        self.assertReply(
            self.app.call("POST", "/workspaces", {"name": self.unique("ws"), "display_name": "X"}, token=user),
            403,
            "forbidden",
        )
        self.assertReply(self.app.call("GET", "/system/settings/runtime", token=user), 403, "forbidden")
        self.assertReply(self.app.call("GET", "/system/settings/retry", token=user), 403, "forbidden")
        self.assertReply(self.app.call("GET", "/audit", token=user), 403, "forbidden")
        self.assertReply(self.app.call("GET", "/tokens", token=user), 403, "forbidden")
        self.assertReply(
            self.app.call(
                "POST",
                "/agent-tools/preview",
                {"kind": "command", "command": "echo", "options": []},
                token=user,
            ),
            403,
            "forbidden",
        )

        # admin can access all admin-only routes
        self.assertReply(self.app.call("GET", "/system/settings/runtime", token=admin), 200)
        self.assertReply(self.app.call("GET", "/system/settings/retry", token=admin), 200)
        self.assertReply(self.app.call("GET", "/audit", token=admin), 200)
        self.assertReply(self.app.call("GET", "/tokens", token=admin), 200)
