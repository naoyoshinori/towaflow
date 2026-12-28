"""Static checks of the Web UI source that no browser scenario can show: the screens' Job states equal the backend's,
and the UI listens to the change stream instead of polling (docs/design/web-api.md)."""

import re
import unittest
from pathlib import Path

import pytest

from towaflow.services import jobs, queues, tasks

pytestmark = [pytest.mark.domain_work, pytest.mark.quick]

BACKEND_STATES = set(jobs._WAITING) | set(queues._OCCUPYING) | set(jobs.TERMINAL_STATES)
WEB = Path("src/towaflow/web")
COMMON = Path("src/towaflow/web/js/core/common-logic.js").read_text()


def declared():
    block = COMMON.split("export const JOB_STATES = {", 1)[1].split("\n};", 1)[0]
    return re.findall(r'^\s+(\w+): \{ label: "([^"]+)", group: "(\w+)"([^}]*)\}', block, re.M)


class JobStatesTests(unittest.TestCase):
    def test_the_screens_know_every_job_state_the_backend_has_and_no_other(self):
        self.assertEqual({name for name, *_ in declared()}, BACKEND_STATES)

    def test_groups_match_what_the_backend_treats_as_unfinished_and_occupying(self):
        by_group = {}
        for name, _label, group, _flags in declared():
            by_group.setdefault(group, []).append(name)
        self.assertEqual(set(by_group["waiting"] + by_group["running"]), set(tasks._UNFINISHED))
        self.assertEqual(set(by_group["running"]), set(queues._OCCUPYING))
        self.assertEqual(set(by_group["finished"]), set(jobs.TERMINAL_STATES))

    def test_state_names_and_labels_are_unchanged(self):
        self.assertEqual(
            {name: label for name, label, *_ in declared()},
            {
                "queued": "Queued",
                "on_hold": "On hold",
                "running": "Running",
                "verifying": "Verifying",
                "user_input_required": "Waiting for your reply",
                "completed": "Completed",
                "failed": "Failed",
                "cancelled": "Cancelled",
            },
        )

    def test_screens_use_the_groups_instead_of_their_own_lists(self):
        source = "\n".join([(WEB / "app.js").read_text()] + [f.read_text() for f in sorted((WEB / "js").rglob("*.js"))])
        for old in (
            'const RUNNING = ["running"',
            'const WAITING = ["queued"',
            "const TERMINAL = [",
            "const UNFINISHED = [",
            "const FINISHED = [",
            '["user_input_required", "waiting_for_permission"].includes',
        ):
            self.assertNotIn(old, source)
        self.assertEqual(source.count("export const JOB_STATES"), 1)


class NoPollingTests(unittest.TestCase):
    def test_the_screens_do_not_poll_and_the_change_stream_is_used(self):
        for path in sorted((WEB / "js").rglob("*.js")):
            # Only the change stream keeps a slow refresh timer, and only while it is down (change-notifications §7).
            # The Chat screen reads a Chat again every few seconds while its Agent has a background process running:
            # the end of an external process raises no change event (change-notifications §6).
            pattern = r"\bpoll\(" if path.name in ("events.js", "chat.js") else r"\bpoll\(|setInterval\("
            self.assertNotRegex(path.read_text(encoding="utf-8"), pattern, path.name)
        events_src = (WEB / "js" / "core" / "events.js").read_text(encoding="utf-8")
        self.assertIn('new EventSource("/api/v1/events"', events_src)
