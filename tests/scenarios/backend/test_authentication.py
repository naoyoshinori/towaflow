"""Authentication and access, through the Web API.

Every route that is not public needs a valid credential, and every route needs what its policy names: a role
(``viewer < user < admin``), held for a Workspace the credential's scope includes when the route is about one.
The scenarios read the route list from the published OpenAPI document, so a new route is checked without being
added here.
"""

from __future__ import annotations

import pytest

from tests.support.agents import add_agent, add_workflow
from tests.support.app import BackendCase, grants

pytestmark = pytest.mark.domain_platform

METHODS = ("get", "post", "put", "patch", "delete")
ROLES = ("viewer", "user", "admin")
PUBLIC = {("POST", "/auth/session")}


class AuthenticationCase(BackendCase):
    def operations(self, workspace: str = "none") -> list[tuple[str, str, str | None]]:
        """``(method, path, need)`` for every route; the path has no ``/api/v1`` and its parameters are filled."""
        found = []
        for path, item in self.app.get("/openapi.json")["paths"].items():
            for method in METHODS:
                if method in item:
                    concrete = path.removeprefix("/api/v1")
                    for part in [p for p in concrete.split("/") if p.startswith("{")]:
                        fill = (
                            workspace
                            if part == "{workspace_name}"
                            else "0"
                            if "number" in part or "id" in part
                            else "none"
                        )
                        concrete = concrete.replace(part, fill)
                    found.append((method.upper(), concrete, item[method].get("x-permission")))
        return found

    def passes(self, reply) -> bool:
        """Whether a request got past the access check: whatever else the route says, it is not 401, 403 or the
        middleware's own 404 for a Workspace outside the credential's scope."""
        if reply.status in (401, 403):
            return False
        message = reply.data.get("error", {}).get("message", "") if isinstance(reply.data, dict) else ""
        return not (reply.status == 404 and message.startswith("workspace not found"))


class RouteAccessTests(AuthenticationCase):
    def test_every_route_but_the_public_ones_refuses_a_missing_or_wrong_token(self):
        checked = 0
        for method, path, _ in self.operations():
            if (method, path) in PUBLIC:
                continue
            for label, token in (("no token", ""), ("wrong token", "not-a-token")):
                with self.subTest(route=f"{method} {path}", credential=label):
                    self.assertReply(self.app.call(method, path, token=token), 401, "unauthorized")
            checked += 1

        self.assertGreater(checked, 60)

    def test_a_route_that_needs_a_role_refuses_a_weaker_role_with_403(self):
        workspace = self.make_workspace()
        by_role = {
            role: self.app.make_token(self.unique(role), role, None if role == "admin" else [workspace])
            for role in ROLES
        }
        everywhere = {role: self.app.make_token(self.unique(f"all-{role}"), role) for role in ROLES}
        checked = 0
        for method, path, need in self.operations(workspace):
            if need not in ROLES:
                continue
            for role in ROLES:
                for label, tokens in (("in the Workspace", by_role), ("everywhere", everywhere)):
                    with self.subTest(route=f"{method} {path}", needs=need, holds=role, scope=label):
                        reply = self.app.call(method, path, token=tokens[role])
                        if ROLES.index(role) >= ROLES.index(need):
                            self.assertTrue(self.passes(reply), (reply.status, reply.data))
                        else:
                            self.assertReply(reply, 403, "forbidden")
            checked += 1

        self.assertGreater(checked, 60)

    def test_a_workspace_outside_the_scope_answers_404_exactly_as_a_workspace_that_does_not_exist(self):
        mine, theirs = self.make_workspace(), self.make_workspace()
        secret = self.app.make_token(self.unique("mine"), "user", [mine])
        checked = 0
        for method, path, need in self.operations("none"):
            if need not in ROLES or "/workspaces/none" not in path:
                continue
            real = path.replace("/workspaces/none", f"/workspaces/{theirs}")
            missing = path.replace("/workspaces/none", "/workspaces/does-not-exist")
            with self.subTest(route=f"{method} {path}"):
                refused = self.app.call(method, real, {}, token=secret)
                absent = self.app.call(method, missing, {}, token=secret)
                self.assertEqual((refused.status, absent.status), (404, 404))
                self.assertEqual(refused.data["error"]["code"], absent.data["error"]["code"])
            checked += 1

        self.assertGreater(checked, 30)

    def test_a_malformed_workspace_name_is_still_400_for_a_token_with_no_role_there(self):
        secret = self.app.make_token(self.unique("some"), "user", [self.make_workspace()])

        self.assertReply(self.app.call("GET", "/workspaces/Bad_Name/tasks", token=secret), 400, "invalid_request")

    def test_a_role_everywhere_gives_no_more_than_the_role(self):
        workspace = self.make_workspace()
        everywhere_user = self.app.make_token(self.unique("user"), "user")
        admin = self.app.make_token(self.unique("admin"), "admin")

        for path in ("/agent-tools/preview", "/tokens", "/audit", "/system/settings/runtime", "/system/settings/retry"):
            method = "POST" if path.endswith("preview") else "GET"
            with self.subTest(path=path):
                self.assertReply(self.app.call(method, path, {}, token=everywhere_user), 403, "forbidden")
                self.assertTrue(self.passes(self.app.call(method, path, {}, token=admin)))
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}", token=admin), 200)

    def test_a_viewer_sees_agent_tools_and_workflows_by_name_only(self):
        agent = add_agent(self.app, self.unique("agent"), "ok")
        workspace = self.make_workspace()
        add_workflow(self.app, workspace, self.unique("workflow"))
        viewer = self.app.make_token(self.unique("viewer"), "viewer", [workspace])
        user = self.app.make_token(self.unique("user"), "user", [workspace])
        admin = self.app.make_token(self.unique("admin"), "admin")

        for path, whole_token in (
            ("/agent-tools", admin),
            (f"/agent-tools/{agent}", admin),
            (f"/workspaces/{workspace}/workflows", user),
        ):
            with self.subTest(path=path):
                seen = self.app.call("GET", path, token=viewer).data
                whole = self.app.call("GET", path, token=whole_token).data
                seen = seen.get("items", seen)  # a list answers with a page
                whole = whole.get("items", whole)
                self.assertTrue(seen)
                for item, full in zip(
                    seen if isinstance(seen, list) else [seen],
                    whole if isinstance(whole, list) else [whole],
                    strict=True,
                ):
                    self.assertNotIn("config", item)
                    self.assertNotIn("command", item)
                    self.assertNotIn("options", item)
                    self.assertIn("name", item)
                    self.assertIn("config", full)
                    self.assertIn("command", full["config"])
        tool = self.app.call("GET", f"/agent-tools/{agent}", token=user).data
        self.assertNotIn("config", tool)  # only an admin sees how an Agent Tool is run

    def test_the_routes_open_to_any_signed_in_caller_need_nothing(self):
        weakest = self.app.make_token(self.unique("weakest"), "viewer", [self.make_workspace()])

        for path in ("/me", "/status", "/capabilities", "/notifications", "/client-preferences/web-ui"):
            with self.subTest(path=path):
                self.assertReply(self.app.call("GET", path, token=weakest), 200)

    def test_the_route_list_uses_every_role(self):
        needed = {need for _, _, need in self.operations() if need}

        self.assertEqual(needed, {*ROLES, "public", "authenticated"})

    def test_an_unknown_path_is_404_and_a_wrong_method_is_405_in_the_error_shape(self):
        self.assertReply(self.app.call("GET", "/no/such/path"), 404, "not_found")
        self.assertReply(self.app.call("PUT", "/me", {}), 405, "method_not_allowed")


class SessionTests(AuthenticationCase):
    def own_origin(self) -> str:
        return f"http://127.0.0.1:{self.app.daemon.port}"

    def test_a_session_starts_from_the_launch_token_and_sets_a_safe_cookie(self):
        status, headers, body = self.app.raw(
            "POST", "/auth/session", headers={"Authorization": f"Bearer {self.app.daemon.token}"}
        )

        self.assertEqual((status, body), (200, {"name": "daemon"}))
        cookie = headers["Set-Cookie"]
        self.assertTrue(cookie.startswith("towaflow_session="))
        for attribute in ("HttpOnly", "SameSite=strict", "Path=/api/v1"):
            self.assertIn(attribute, cookie)
        self.assertNotIn(self.app.daemon.token, cookie)  # the session holds a new random id, not the token

    def test_the_cookie_alone_authenticates_reads(self):
        cookie = self.app.sign_in()

        status, _, me = self.app.raw("GET", "/me", headers={"Cookie": cookie})

        self.assertEqual((status, me["name"]), (200, "daemon"))

    def test_a_token_that_is_not_valid_starts_no_session(self):
        revoked = self.app.post("/tokens", {"name": self.unique("gone"), **grants("viewer")})
        self.app.post(f"/tokens/{revoked['token']['name']}/revoke")

        for secret in ("nope", revoked["secret"]):
            status, headers, body = self.app.raw("POST", "/auth/session", headers={"Authorization": f"Bearer {secret}"})
            self.assertEqual(status, 401)
            self.assertEqual(body["error"]["code"], "unauthorized")
            self.assertIsNone(headers.get("Set-Cookie"))
        self.assertEqual(self.app.raw("POST", "/auth/session")[0], 401)

    def test_a_cookie_request_that_changes_state_needs_an_origin(self):
        cookie = self.app.sign_in()
        body = {"name": self.unique("o"), "display_name": "T", "work_directory": str(self.app.work_directory)}

        without_origin, _, error = self.app.raw("POST", "/workspaces", body, headers={"Cookie": cookie})
        own_origin, _, _ = self.app.raw(
            "POST", "/workspaces", body, headers={"Cookie": cookie, "Origin": self.own_origin()}
        )

        self.assertEqual((without_origin, error["error"]["code"]), (403, "forbidden"))
        self.assertEqual(own_origin, 201)

    def test_a_foreign_origin_is_refused(self):
        cookie = self.app.sign_in()
        body = {"name": self.unique("f"), "display_name": "T", "work_directory": str(self.app.work_directory)}

        status, _, _ = self.app.raw(
            "POST", "/workspaces", body, headers={"Cookie": cookie, "Origin": "http://evil.example"}
        )

        self.assertEqual(status, 403)

    def test_logout_ends_the_session_and_clears_the_cookie(self):
        cookie = self.app.sign_in()

        status, headers, body = self.app.raw(
            "POST", "/auth/logout", headers={"Cookie": cookie, "Origin": self.own_origin()}
        )

        self.assertEqual((status, body), (200, {"result": "ok"}))
        self.assertIn("towaflow_session=", headers["Set-Cookie"])
        self.assertEqual(self.app.raw("GET", "/me", headers={"Cookie": cookie})[0], 401)

    def test_a_session_from_a_token_has_that_tokens_access_and_ends_when_it_is_revoked(self):
        created = self.app.post("/tokens", {"name": self.unique("web"), **grants("viewer")})
        name = created["token"]["name"]
        cookie = self.app.sign_in(created["secret"])

        status, _, me = self.app.raw("GET", "/me", headers={"Cookie": cookie})
        self.assertEqual(
            (status, me),
            (200, {"name": f"token:{name}", "role": "viewer", "workspaces": ["*"]}),
        )
        self.assertEqual(self.app.raw("GET", "/tokens", headers={"Cookie": cookie})[0], 403)

        self.app.post(f"/tokens/{name}/revoke")

        self.assertEqual(self.app.raw("GET", "/me", headers={"Cookie": cookie})[0], 401)

    def test_a_session_from_an_expired_token_is_not_started(self):
        created = self.app.post(
            "/tokens",
            {"name": self.unique("old"), **grants("viewer"), "expires_at": "2001-01-01T00:00:00Z"},
        )

        status, headers, _ = self.app.raw(
            "POST", "/auth/session", headers={"Authorization": f"Bearer {created['secret']}"}
        )

        self.assertEqual(status, 401)
        self.assertIsNone(headers.get("Set-Cookie"))

    def test_a_bad_bearer_token_is_not_rescued_by_a_valid_cookie(self):
        cookie = self.app.sign_in()

        status, _, _ = self.app.raw("GET", "/me", headers={"Cookie": cookie, "Authorization": "Bearer nope"})

        self.assertEqual(status, 401)


class WorkspaceScopeTests(AuthenticationCase):
    """What a credential sees and makes depends on its role and Workspace scope alone."""

    def limited(self, workspace: str, role: str = "viewer") -> str:
        return self.app.make_token(self.unique("scoped"), role, [workspace])

    def test_the_workspace_list_holds_only_the_workspaces_in_scope_in_every_archive_view(self):
        inside, outside, archived_outside = self.make_workspace(), self.make_workspace(), self.make_workspace()
        self.app.patch(f"/workspaces/{archived_outside}", {"archived": True})
        secret = self.limited(inside)

        for view in ("active", "archived", "all"):
            names = [p["name"] for p in self.app.call("GET", f"/workspaces?archive={view}", token=secret).data["items"]]
            self.assertTrue(set(names) <= {inside}, (view, names))
        listed = [p["name"] for p in self.app.call("GET", "/workspaces", token=secret).data["items"]]
        self.assertEqual(listed, [inside])
        self.assertNotIn(outside, listed)

    def test_a_scope_of_every_workspace_lists_every_workspace(self):
        one, two = self.make_workspace(), self.make_workspace()
        secret = self.app.make_token(self.unique("open"), "viewer")

        names = [p["name"] for p in self.app.call("GET", "/workspaces", token=secret).data["items"]]

        self.assertTrue({one, two} <= set(names))

    def test_a_user_works_in_its_workspaces_and_finds_no_other(self):
        mine, other = self.make_workspace(), self.make_workspace()
        scoped = self.limited(mine, "user")
        everywhere = self.app.make_token(self.unique("everywhere"), "user")

        self.assertReply(self.app.call("PATCH", f"/workspaces/{mine}", {"display_name": "T"}, token=scoped), 200)
        self.assertReply(
            self.app.call("PATCH", f"/workspaces/{other}", {"display_name": "T"}, token=scoped), 404, "not_found"
        )
        self.assertReply(self.app.call("GET", f"/workspaces/{other}", token=scoped), 404, "not_found")
        self.assertReply(self.app.call("PATCH", f"/workspaces/{other}", {"display_name": "T"}, token=everywhere), 200)

    def test_creating_a_workspace_needs_admin_and_an_admin_reaches_the_new_workspace(self):
        def body():
            return {"name": self.unique("new"), "display_name": "New", "work_directory": str(self.app.work_directory)}

        admin = self.app.make_token(self.unique("admin"), "admin")
        user = self.app.make_token(self.unique("user"), "user")
        limited_user = self.limited(self.make_workspace(), "user")
        made = body()

        self.assertReply(self.app.call("POST", "/workspaces", made, token=admin), 201)
        self.assertReply(self.app.call("POST", "/workspaces", body(), token=user), 403, "forbidden")
        self.assertReply(self.app.call("POST", "/workspaces", body(), token=limited_user), 403, "forbidden")
        self.assertReply(self.app.call("GET", f"/workspaces/{made['name']}", token=admin), 200)
        self.assertReply(self.app.call("GET", f"/workspaces/{made['name']}", token=limited_user), 404, "not_found")

    def test_the_start_up_token_is_an_admin_in_every_workspace(self):
        me = self.app.get("/me")

        self.assertEqual((me["role"], me["workspaces"]), ("admin", ["*"]))
