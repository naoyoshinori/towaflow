"""Paging, sorting and search of the lists that answer with a page.

Tasks, Jobs, Workspaces, Agents, Workflows, API tokens and the Audit Log answer ``{items, total, page, page_size,
total_pages}`` and take ``page``, ``page_size``, ``sort``, ``order`` and ``q``. Every scenario works on rows it made
itself (the daemon is shared) and finds them again by a search text that only they carry.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest

from tests.scenarios.backend.test_run_history import HistoryCase
from tests.support.agents import add_agent, add_workflow, wait_for_job
from tests.support.app import BackendCase, grants

pytestmark = pytest.mark.domain_platform

PAGE_KEYS = {"items", "total", "page", "page_size", "total_pages"}


def numbers(page: dict) -> list[int]:
    return [item["number"] for item in page["items"]]


def names(page: dict, key: str = "name") -> list[str]:
    return [item[key] for item in page["items"]]


class PagedCase(BackendCase):
    def tasks(self, workspace: str, query: str = "") -> dict:
        return self.app.get(f"/workspaces/{workspace}/tasks{query}")

    def make_task(self, workspace: str, title: str, content: str = "c", **patch) -> dict:
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": title, "content": content})
        return self.app.patch(f"/workspaces/{workspace}/tasks/{task['number']}", patch) if patch else task


class PageShapeTests(PagedCase):
    def test_a_page_says_how_many_rows_there_are_and_a_page_past_the_end_is_empty(self):
        workspace = self.make_workspace()
        made = [self.make_task(workspace, f"t{index}")["number"] for index in range(5)]

        first = self.tasks(workspace, "?page_size=2")
        last = self.tasks(workspace, "?page_size=2&page=3")
        beyond = self.tasks(workspace, "?page_size=2&page=4")

        self.assertEqual(set(first), PAGE_KEYS)
        self.assertEqual((first["total"], first["page"], first["page_size"], first["total_pages"]), (5, 1, 2, 3))
        self.assertEqual(numbers(first), made[::-1][:2])
        self.assertEqual(numbers(last), [made[0]])
        self.assertEqual((beyond["items"], beyond["total"], beyond["page"]), ([], 5, 4))

    def test_the_defaults_are_page_one_of_twenty_five_and_an_empty_list_has_no_pages(self):
        workspace = self.make_workspace()

        empty = self.tasks(workspace)
        for index in range(26):
            self.make_task(workspace, f"t{index}")
        full = self.tasks(workspace)

        self.assertEqual((empty["items"], empty["total"], empty["total_pages"]), ([], 0, 0))
        self.assertEqual((len(full["items"]), full["page"], full["page_size"], full["total_pages"]), (25, 1, 25, 2))

    def test_every_list_refuses_a_bad_page_sort_or_order(self):
        workspace = self.make_workspace()
        for path in (
            f"/workspaces/{workspace}/tasks",
            f"/workspaces/{workspace}/jobs",
            "/workspaces",
            "/agent-tools",
            f"/workspaces/{workspace}/workflows",
            "/tokens",
            "/audit",
        ):
            for query in ("page=0", "page_size=0", "page_size=501", "page=x", "sort=bogus", "order=up"):
                with self.subTest(path=path, query=query):
                    self.assertReply(self.app.call("GET", f"{path}?{query}"), 400, "invalid_request")

    def test_the_old_cursors_are_gone(self):
        workspace = self.make_workspace()
        self.make_task(workspace, "one")

        listed = self.tasks(workspace, "?limit=1&before_number=1")  # unknown parameters are ignored

        self.assertEqual(listed["page_size"], 25)


class TaskListTests(PagedCase):
    def test_tasks_sort_by_each_column_with_the_number_breaking_ties(self):
        workspace = self.make_workspace()
        b = self.make_task(workspace, "Bravo", status="done")["number"]
        a = self.make_task(workspace, "alpha", status="in_progress")["number"]
        c = self.make_task(workspace, "Charlie", status="done")["number"]
        d = self.make_task(workspace, "ALPHA")["number"]

        def order(query: str) -> list[int]:
            return numbers(self.tasks(workspace, query))

        self.assertEqual(order("?sort=number"), [d, c, a, b])  # newest first by default
        self.assertEqual(order("?sort=number&order=asc"), [b, a, c, d])
        self.assertEqual(order("?sort=title"), [a, d, b, c])  # case-insensitive; equal titles by number
        self.assertEqual(order("?sort=title&order=desc"), [c, b, d, a])
        self.assertEqual(order("?sort=status"), [b, c, a, d])  # done, in_progress, todo; equal ones by number
        self.assertEqual(order("?sort=status&order=desc"), [d, a, c, b])
        # times have one-second resolution, so the order of equal times is the number's
        self.assertEqual(order("?sort=created_at&order=asc"), [b, a, c, d])
        self.assertEqual(sorted(order("?sort=updated_at")), sorted([a, b, c, d]))

    def test_the_default_order_puts_pinned_tasks_first_and_follows_order(self):
        workspace = self.make_workspace()
        one, two, three = (self.make_task(workspace, f"t{n}")["number"] for n in range(3))
        self.app.patch(f"/workspaces/{workspace}/tasks/{one}", {"pinned": True})

        self.assertEqual(numbers(self.tasks(workspace)), [one, three, two])
        self.assertEqual(numbers(self.tasks(workspace, "?order=asc")), [one, two, three])
        self.assertEqual(numbers(self.tasks(workspace, "?sort=number")), [one, three, two])
        self.assertEqual(numbers(self.tasks(workspace, "?sort=number&order=asc")), [one, two, three])

    def test_pinned_filters_the_list_and_the_total_follows_the_filters(self):
        workspace = self.make_workspace()
        one, two, three = (self.make_task(workspace, f"t{n}")["number"] for n in range(3))
        self.app.patch(f"/workspaces/{workspace}/tasks/{two}", {"pinned": True})

        pinned = self.tasks(workspace, "?pinned=true")
        others = self.tasks(workspace, "?pinned=false&page_size=1")

        self.assertEqual((numbers(pinned), pinned["total"]), ([two], 1))
        self.assertEqual((numbers(others), others["total"], others["total_pages"]), ([three], 2, 2))

    def test_a_search_matches_title_or_content_whatever_the_case_and_takes_wildcards_literally(self):
        workspace = self.make_workspace()
        title = self.make_task(workspace, "Deploy NOTES", "x")["number"]
        body = self.make_task(workspace, "other", "see the deploy notes")["number"]
        percent = self.make_task(workspace, "100% done", "x")["number"]
        under = self.make_task(workspace, "a_b", "x")["number"]
        self.make_task(workspace, "axb", "x")

        self.assertEqual(sorted(numbers(self.tasks(workspace, "?q=deploy+notes"))), [title, body])
        self.assertEqual(numbers(self.tasks(workspace, "?q=%25")), [percent])  # % is not a wildcard
        self.assertEqual(numbers(self.tasks(workspace, "?q=a_b")), [under])  # nor is _
        self.assertEqual(numbers(self.tasks(workspace, "?q=%5C")), [])  # nor a backslash
        self.assertEqual(self.tasks(workspace, "?q=%20%20")["total"], 5)  # blank text is no filter
        self.assertEqual(self.tasks(workspace, "?q=++deploy+NOTES++")["total"], 2)  # trimmed

    def test_task_search_and_filters_combine_with_paging(self):
        workspace = self.make_workspace()
        for index in range(4):
            self.make_task(workspace, f"match {index}", status="done")
        self.make_task(workspace, "match todo")
        self.make_task(workspace, "different", status="done")

        page = self.tasks(workspace, "?q=match&status=done&page_size=3&sort=title")

        self.assertEqual((page["total"], page["total_pages"]), (4, 2))
        self.assertEqual(names(page, "title"), ["match 0", "match 1", "match 2"])


class JobListTests(HistoryCase):
    def jobs(self, workspace: str, query: str = "") -> dict:
        return self.app.get(f"/workspaces/{workspace}/jobs{query}")

    def test_scope_groups_the_states_and_state_narrows_it_further(self):
        workspace = self.workspace_with_queues("hanging-agent")
        done = self.finish(workspace, agent="ok-agent")["number"]
        running = self.add_job(workspace)["number"]
        waiting = self.add_job(workspace)["number"]
        held = self.add_job(workspace)["number"]
        self.app.patch(f"/workspaces/{workspace}/jobs/{held}", {"state": "on_hold"})
        self.start(workspace)
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, running, "running")

        def got(query: str) -> list[int]:
            return sorted(numbers(self.jobs(workspace, query)))

        self.assertEqual(got("?scope=finished"), [done])
        self.assertEqual(got("?scope=waiting"), [waiting, held])
        self.assertEqual(got("?scope=active"), [running])
        self.assertEqual(got("?scope=all"), sorted([done, running, waiting, held]))
        self.assertEqual(got("?scope=finished&state=completed"), [done])
        self.assertEqual(got("?scope=finished&state=failed"), [])
        self.assertEqual(got("?scope=finished&state=queued"), [])  # both must hold
        self.assertEqual(self.jobs(workspace, "?scope=all&page_size=1")["total"], 4)

    def test_jobs_sort_by_number_title_and_finish_time_and_are_found_by_the_task_text(self):
        workspace = self.workspace_with_queues()
        tasks = [
            self.app.post(f"/workspaces/{workspace}/tasks", {"title": t, "content": c})
            for t, c in (("Zebra run", "stripes"), ("apple run", "fruit"), ("Mango", "has a run in it"))
        ]
        jobs = [self.finish(workspace, agent="ok-agent", task_number=task["number"])["number"] for task in tasks]
        zebra, apple, mango = jobs

        def got(query: str) -> list[int]:
            return numbers(self.jobs(workspace, query))

        self.assertEqual(got(""), [mango, apple, zebra])
        self.assertEqual(got("?sort=number&order=asc"), [zebra, apple, mango])
        self.assertEqual(got("?sort=title"), [apple, mango, zebra])
        self.assertEqual(got("?sort=finished_at&order=asc"), [zebra, apple, mango])
        self.assertEqual(got("?sort=finished_at"), [mango, apple, zebra])
        self.assertEqual(sorted(got("?q=RUN")), sorted([zebra, apple, mango]))  # title or content
        self.assertEqual(got("?q=fruit"), [apple])
        self.assertEqual(got(f"?task_number={tasks[0]['number']}"), [zebra])

    def test_a_job_not_started_is_found_by_its_tasks_title(self):
        workspace = self.workspace_with_queues()
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "Waiting to start", "content": "later"})
        job = self.add_job(workspace, task_number=task["number"])["number"]

        self.assertEqual(numbers(self.jobs(workspace, "?q=waiting+to")), [job])
        self.assertEqual(numbers(self.jobs(workspace, "?q=later")), [job])


class WorkspaceListTests(PagedCase):
    def test_workspaces_sort_search_and_filter_by_archive(self):
        tag = self.unique("wsq")
        first, second, third = (
            self.make_workspace(f"{tag}-{s}", display_name=t) for s, t in (("a", "Zed"), ("b", "alpha"), ("c", "Mid"))
        )
        self.app.patch(f"/workspaces/{third}", {"archived": True})

        def got(query: str, key: str = "name") -> list[str]:
            return names(self.app.get(f"/workspaces?q={tag}{query}"), key)

        self.assertEqual(got(""), [first, second])
        self.assertEqual(got("&archive=all"), [first, second, third])
        self.assertEqual(got("&archive=archived"), [third])
        self.assertEqual(got("&archive=all&sort=display_name", "display_name"), ["alpha", "Mid", "Zed"])
        self.assertEqual(got("&sort=name&order=desc"), [second, first])
        self.assertEqual(got("&archive=all&sort=archived&order=desc"), [third, second, first])  # ties run the same way
        self.assertEqual(sorted(got("&sort=created_at")), sorted([first, second]))

    def test_a_workspace_is_found_by_its_title_or_work_directory(self):
        tag = self.unique("wst")
        name = self.make_workspace(tag, display_name=f"Billing {tag}")

        self.assertEqual(names(self.app.get(f"/workspaces?q=BILLING+{tag}")), [name])
        folder = self.app.get(f"/workspaces/{name}")["work_directory"]
        self.assertIn(name, names(self.app.get(f"/workspaces?q={folder}")))

    def test_the_total_counts_only_the_workspaces_the_caller_may_see(self):
        tag = self.unique("wsv")
        mine = [self.make_workspace(f"{tag}-{n}") for n in "abc"]
        others = [self.make_workspace(f"{tag}-{n}") for n in "xy"]
        secret = self.app.make_token(self.unique("reader"), "viewer", [mine[0], mine[2]])

        page = self.app.call("GET", f"/workspaces?q={tag}&page_size=1&page=2", token=secret).data

        self.assertEqual((page["total"], page["total_pages"]), (2, 2))
        self.assertEqual(names(page), [mine[2]])
        self.assertTrue(set(others).isdisjoint(names(self.app.call("GET", f"/workspaces?q={tag}", token=secret).data)))


class DefinitionListTests(PagedCase):
    def make_agent(self, identifier: str, name: str, mode: str = "ok", **fields) -> None:
        add_agent(self.app, identifier, mode)
        body = self.app.get(f"/agent-tools/{identifier}")
        body.update(display_name=name, **fields)
        for key in ("id", "version", "created_at", "updated_at", "name"):
            body.pop(key, None)
        self.app.patch(f"/agent-tools/{identifier}", body)

    def test_agents_sort_and_filter_by_type(self):
        tag = self.unique("agq")
        b, a = f"{tag}-b", f"{tag}-a"
        self.make_agent(b, "Alpha")
        self.make_agent(a, "alpha")

        def got(query: str) -> list[str]:
            return names(self.app.get(f"/agent-tools?q={tag}{query}"), "name")

        self.assertEqual(got(""), [a, b])  # equal names: the identifier decides
        self.assertEqual(got("&sort=name&order=desc"), [b, a])
        self.assertEqual(sorted(got("&sort=updated_at")), [a, b])
        self.assertEqual(got("&type=command"), [a, b])
        self.assertEqual(got("&type=acp"), [])
        self.assertEqual(self.app.get(f"/agent-tools?q={tag}&page_size=1")["total"], 2)

    def test_workflows_sort_filter_and_search_by_name_or_identifier(self):
        tag = self.unique("wfq")
        workspace = self.make_workspace()
        one = add_workflow(self.app, workspace, f"{tag}-one")
        two = add_workflow(self.app, workspace, f"{tag}-two")
        base = f"/workspaces/{workspace}/workflows"

        listed = self.app.get(f"{base}?q={tag.upper()}&sort=name&order=desc")

        self.assertEqual(names(listed, "name"), [two, one])
        self.assertEqual(self.app.get(f"{base}?q={tag}&type=command")["total"], 2)
        self.assertEqual(self.app.get(f"{base}?q={tag}-one")["total"], 1)

    def test_the_command_is_searched_only_for_a_caller_who_may_read_it(self):
        tag = self.unique("agc")
        identifier = f"{tag}-agent"
        add_agent(self.app, identifier, "ok")
        command = self.app.get(f"/agent-tools/{identifier}")["config"]["command"]
        reader = self.app.make_token(self.unique("reader"), "user", [self.make_workspace()])
        definer = self.app.make_token(self.unique("definer"), "admin", ["*"])

        by_reader = self.app.call("GET", f"/agent-tools?q={command}", token=reader).data
        by_definer = self.app.call("GET", f"/agent-tools?q={command}", token=definer).data

        self.assertEqual(by_reader["total"], 0)
        self.assertIn(identifier, names(by_definer, "name"))
        self.assertEqual(
            self.app.call("GET", f"/agent-tools?q={tag}", token=reader).data["total"], 1
        )  # the name is found


class TokenListTests(BackendCase):
    def create(self, tag: str, suffix: str, **fields) -> str:
        name = f"{tag}-{suffix}"
        self.app.post("/tokens", {"name": name, **grants("viewer", ["*"]), **fields})
        return name

    def test_tokens_filter_by_status_sort_and_search(self):
        tag = self.unique("tkq")
        active = self.create(tag, "Bee", expires_at="2999-01-01T00:00:00Z")
        revoked = self.create(tag, "ant")
        expired = self.create(tag, "cat", expires_at="2999-01-01T00:00:00Z")
        self.app.post(f"/tokens/{revoked}/revoke")
        # a token past its expiry cannot be made through the API, so the list is checked against what it says now
        listed = self.app.get(f"/tokens?q={tag}")["items"]
        self.assertEqual({t["name"] for t in listed}, {active, revoked, expired})

        def got(query: str) -> list[str]:
            return names(self.app.get(f"/tokens?q={tag}{query}"))

        self.assertEqual(got(""), [revoked, active, expired])  # case-insensitive by name
        self.assertEqual(got("&sort=name&order=desc"), [expired, active, revoked])
        self.assertEqual(got("&status=revoked"), [revoked])
        self.assertEqual(got("&status=active"), [active, expired])
        self.assertEqual(got("&status=expired"), [])
        self.assertEqual(got("&sort=status"), [active, expired, revoked])  # active < expired < revoked, then name
        self.assertEqual(sorted(got("&sort=created_at")), sorted([active, revoked, expired]))
        self.assertEqual(sorted(got("&sort=last_used")), sorted([active, revoked, expired]))
        self.assertEqual(got("&sort=expires_at"), [revoked, active, expired])  # no expiry sorts first

    def test_an_admin_token_lists_and_pages_all_tokens(self):
        tag = self.unique("tkv")
        workspace = self.make_workspace()
        admin = self.app.make_token(self.unique("adm"), "admin", ["*"])
        for n in range(3):
            self.app.post("/tokens", {"name": f"{tag}-in{n}", **grants("viewer", [workspace])})

        page = self.app.call("GET", f"/tokens?q={tag}&page_size=2&page=2", token=admin).data

        self.assertEqual((page["total"], page["total_pages"]), (3, 2))
        self.assertEqual(names(page), [f"{tag}-in2"])


class AuditListTests(BackendCase):
    def test_audit_entries_sort_and_are_found_by_kind_who_client_or_detail(self):
        tag = self.unique("audq")
        workspace = self.make_workspace()
        for index in range(3):
            self.app.post(f"/workspaces/{workspace}/tasks", {"title": f"{tag} {index}", "content": "c"})

        found = self.app.get(f"/audit?q={tag}&page_size=500")
        oldest_first = self.app.get(f"/audit?q={tag}&order=asc&page_size=500")
        by_kind = self.app.get(f"/audit?q={tag}&sort=kind&page_size=500")

        self.assertEqual(found["total"], 3)
        ids = [e["id"] for e in found["items"]]
        self.assertEqual(ids, sorted(ids, reverse=True))
        self.assertEqual([e["id"] for e in oldest_first["items"]], sorted(ids))
        self.assertEqual({e["kind"] for e in by_kind["items"]}, {"task.created"})
        self.assertEqual(self.app.get(f"/audit?q={tag.upper()}")["total"], 3)  # the detail is searched, any case
        self.assertGreaterEqual(self.app.get("/audit?q=TASK.CREATED&page_size=1")["total"], 3)  # the kind too
        self.assertEqual(self.app.get(f"/audit?q={tag}&kind=workspace.created")["total"], 0)  # filters combine

    def test_the_sort_columns_order_by_text_without_regard_to_case_and_break_ties_by_id(self):
        tag = self.unique("audo")
        workspace = self.make_workspace()
        self.app.post(f"/workspaces/{workspace}/tasks", {"title": tag, "content": "c"})
        self.app.patch(f"/workspaces/{workspace}/tasks/1", {"title": f"{tag} again"})

        asc = self.app.get(f"/audit?q={tag}&sort=kind&order=asc&page_size=500")["items"]
        desc = self.app.get(f"/audit?q={tag}&sort=kind&order=desc&page_size=500")["items"]

        self.assertEqual([e["kind"] for e in asc], ["task.created", "task.updated"])
        self.assertEqual([e["kind"] for e in desc], ["task.updated", "task.created"])
        self.assertEqual(len(self.app.get(f"/audit?q={tag}&sort=who&page_size=500")["items"]), 2)
        self.assertEqual(len(self.app.get(f"/audit?q={tag}&sort=client")["items"]), 2)
        self.assertEqual(len(self.app.get(f"/audit?q={tag}&sort=created_at")["items"]), 2)


class MultiValueFilterTests(PagedCase):
    """A filter that takes several values is a repeated parameter (``?status=todo&status=done``): a row matching any
    one of them is listed, a repeated value counts once, and no value means no filter."""

    def test_tasks_match_any_of_the_given_statuses(self):
        workspace = self.make_workspace()
        todo = self.make_task(workspace, "one")["number"]
        working = self.make_task(workspace, "two", status="in_progress")["number"]
        done = self.make_task(workspace, "three", status="done")["number"]

        def got(query: str) -> list[int]:
            return sorted(numbers(self.tasks(workspace, query)))

        self.assertEqual(got("?status=todo"), [todo])  # one value still works
        self.assertEqual(got("?status=todo&status=done"), [todo, done])
        self.assertEqual(got("?status=done&status=done"), [done])  # a repeat counts once
        self.assertEqual(got(""), [todo, working, done])
        self.assertEqual(self.tasks(workspace, "?status=todo&status=done&page_size=1")["total"], 2)
        self.assertEqual(got("?status=todo&status=done&q=three"), [done])  # filters combine

    def test_a_value_outside_the_allowed_ones_is_refused_even_among_valid_ones(self):
        workspace = self.make_workspace()
        for path in (
            f"/workspaces/{workspace}/tasks?status=todo&status=bogus",
            f"/workspaces/{workspace}/jobs?state=queued&state=bogus",
            "/tokens?status=active&status=bogus",
            "/agent-tools?type=command&type=bogus",
        ):
            with self.subTest(path=path):
                self.assertReply(self.app.call("GET", path), 400, "invalid_request")

    def test_agents_match_any_of_the_given_types(self):
        tag = self.unique("agm")
        add_agent(self.app, f"{tag}-a", "ok")

        def got(query: str) -> list[str]:
            return names(self.app.get(f"/agent-tools?q={tag}{query}"), "name")

        self.assertEqual(got("&type=acp&type=command"), [f"{tag}-a"])
        self.assertEqual(got("&type=acp"), [])

    def test_tokens_match_any_of_the_given_statuses(self):
        tag = self.unique("tkm")
        for suffix in ("a", "b", "c"):
            self.app.post("/tokens", {"name": f"{tag}-{suffix}", **grants("viewer", ["*"])})
        self.app.post(f"/tokens/{tag}-b/revoke")

        def got(query: str) -> list[str]:
            return names(self.app.get(f"/tokens?q={tag}{query}"))

        self.assertEqual(got("&status=revoked&status=active"), [f"{tag}-a", f"{tag}-b", f"{tag}-c"])
        self.assertEqual(got("&status=revoked&status=expired"), [f"{tag}-b"])
        self.assertEqual(got("&status=active&status=active"), [f"{tag}-a", f"{tag}-c"])


class JobStateFilterTests(HistoryCase):
    def test_jobs_match_any_of_the_given_states(self):
        workspace = self.workspace_with_queues()
        done = self.finish(workspace, agent="ok-agent")["number"]
        failed = self.finish(workspace, agent="failing-agent")["number"]
        waiting = self.add_job(workspace)["number"]

        def got(query: str) -> list[int]:
            return sorted(numbers(self.app.get(f"/workspaces/{workspace}/jobs{query}")))

        self.assertEqual(got("?state=failed"), [failed])
        self.assertEqual(got("?state=completed&state=failed"), [done, failed])
        self.assertEqual(got("?state=completed&state=failed&state=failed"), [done, failed])
        self.assertEqual(got("?scope=finished&state=completed&state=queued"), [done])  # the scope still holds
        self.assertTrue({done, failed, waiting} <= set(got("")))  # no state, no filter


class AuditPeriodTests(BackendCase):
    """``from`` and ``to`` bound the time an entry was recorded, both ends included."""

    def entry(self) -> tuple[dict, datetime]:
        tag = self.unique("audp")
        workspace = self.make_workspace()
        self.app.post(f"/workspaces/{workspace}/tasks", {"title": tag, "content": "c"})
        entry = self.app.get(f"/audit?q={tag}")["items"][0]
        return entry, datetime.fromisoformat(entry["created_at"].replace("Z", "+00:00"))

    def count(self, entry: dict, **bounds: str) -> int:
        query = "&".join(f"{key}={quote(value)}" for key, value in bounds.items())
        found = self.app.get(f"/audit?kind={entry['kind']}&who={entry['who']}&{query}&page_size=500")["items"]
        return sum(1 for item in found if item["id"] == entry["id"])

    def test_the_bounds_include_their_own_second_and_exclude_what_is_outside(self):
        entry, moment = self.entry()
        second = timedelta(seconds=1)

        def iso(value) -> str:
            return value.isoformat().replace("+00:00", "Z")

        self.assertEqual(self.count(entry, **{"from": iso(moment)}), 1)
        self.assertEqual(self.count(entry, **{"from": iso(moment + second)}), 0)
        self.assertEqual(self.count(entry, to=iso(moment)), 1)
        self.assertEqual(self.count(entry, to=iso(moment - second)), 0)
        self.assertEqual(self.count(entry, **{"from": iso(moment - second), "to": iso(moment + second)}), 1)
        self.assertEqual(self.count(entry, **{"from": iso(moment + second), "to": iso(moment + 2 * second)}), 0)

    def test_a_time_with_an_offset_is_the_same_moment_in_utc(self):
        entry, moment = self.entry()
        tokyo = timezone(timedelta(hours=9))
        local = moment.astimezone(tokyo)

        self.assertEqual(self.count(entry, **{"from": local.isoformat()}), 1)
        self.assertEqual(self.count(entry, **{"from": (local + timedelta(seconds=1)).isoformat()}), 0)
        self.assertEqual(self.count(entry, to=local.isoformat()), 1)

    def test_the_period_narrows_the_total_and_combines_with_search(self):
        entry, moment = self.entry()
        future = (moment + timedelta(days=1)).isoformat().replace("+00:00", "Z")

        self.assertEqual(self.app.get(f"/audit?from={future}&page_size=1")["total"], 0)
        self.assertGreater(self.app.get("/audit?page_size=1")["total"], 0)
        self.assertEqual(self.app.get(f"/audit?to={future}&q={entry['detail']['title']}")["total"], 1)

    def test_a_bound_without_a_time_zone_or_not_a_time_is_refused(self):
        for query in (
            "from=2026-11-20",
            "from=2026-11-20T00:00:00",
            "to=2026-11-20T00:00:00",
            "from=yesterday",
            "to=",
        ):
            with self.subTest(query=query):
                self.assertReply(self.app.call("GET", f"/audit?{query}"), 400, "invalid_request")
