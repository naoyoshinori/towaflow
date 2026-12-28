"""ACP Job, Queue exclusivity, cancellation, background followup, and Daemon crash-recovery scenarios."""

from __future__ import annotations

import http.client
import json
import sys
from pathlib import Path

import pytest

from tests.e2e.harness import EndToEnd, alive, requires_linux, tagged_processes, wait_until
from tests.scenarios.backend._acp_helpers import read_calls, temporary_file, tool_of
from tests.support.agents import add_agent, FAKE_ACP, add_acp_agent, wait_for_job, wait_for_queue
from tests.support.app import BackendCase
from tests.support.levels import deep

pytestmark = [pytest.mark.domain_work, pytest.mark.domain_conversation, pytest.mark.domain_agent_acl]


class AcpJobTests(BackendCase):
    def acp_workspace(self, scenario: dict) -> str:
        agent = add_acp_agent(self.app, self.unique("acp-job"), scenario)
        return self.make_workspace("acp-prj", defaults={"job_preset": self.ensure_preset(agent)})

    def add_job(self, workspace: str, queue: int = 1, title: str = "work", **fields) -> dict:
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": title, "content": "Do it."})
        return self.app.post(
            f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": queue, **fields}
        )

    def test_a_permission_request_stops_the_queue_and_the_answer_resumes_the_same_job(self):
        workspace = self.acp_workspace(
            {
                "session_id": "acp_ses_job_1",
                "steps": [
                    {"text": "step1 "},
                    {
                        "permission": {
                            "id": "p1",
                            "options": [
                                {"optionId": "once_id", "name": "Once", "kind": "allow_once"},
                                {"optionId": "always_id", "name": "Always", "kind": "allow_always"},
                                {"optionId": "no_id", "name": "No", "kind": "reject_once"},
                            ],
                        }
                    },
                    {"text": " step2"},
                ],
            }
        )
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "user_input_required")
        queue = self.app.get(f"/workspaces/{workspace}/queues/1")
        self.assertEqual(queue["state"], "running")
        request = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"][0]
        self.assertEqual((request["kind"], request["source"], request["state"]), ("permission", "acp", "pending"))
        self.assertTrue(request["payload"]["supports_remember"])
        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/queues/1/start"), 409, "conflict")

        reply = f"/workspaces/{workspace}/jobs/{job['number']}/requests/{request['id']}/reply"
        viewer = self.app.make_token(self.unique("viewer"), "viewer", [workspace])
        self.assertReply(self.app.call("POST", reply, {"decision": "allow_always"}, token=viewer), 403, "forbidden")
        self.assertEqual(
            self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"][0]["state"], "pending"
        )

        user_tok = self.app.make_token(self.unique("user"), "user", [workspace])
        answered = self.assertReply(
            self.app.call("POST", reply, {"decision": "allow_always"}, token=user_tok), 200
        ).data

        self.assertEqual(answered["response"], {"decision": "allow_always", "remember": True})
        finished = wait_for_job(self.app, workspace, job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(finished["agent_session_id"], "acp_ses_job_1")
        messages = [
            m
            for m in self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]
            if m["kind"] not in ("tool_call", "request_event")
        ]
        self.assertEqual(messages[-1]["content"], "step1 [perm:once_id] step2")  # the Agent is told "allow once" only
        saved = [r for r in self.app.get(f"/workspaces/{workspace}/permissions")["items"] if r["kind"] == "execute"]
        self.assertEqual(
            [(r["tool_name"], r["match_target"], r["created_by"] != "system") for r in saved],
            [("run_command", "ls", True)],
        )

    def test_a_job_whose_turn_ends_on_a_quota_notice_fails(self):
        workspace = self.acp_workspace(
            {
                "session_id": "acp_quota_job",
                "steps": [{"text": "Started."}, {"text": "\u26a0 Individual quota reached. Please upgrade."}],
            }
        )
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")

        failed = wait_for_job(self.app, workspace, job["number"], "failed")

        self.assertEqual(failed["exec_result"], "error")
        messages = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]
        self.assertTrue(any("quota reached" in m["content"] for m in messages))  # the person can read why it stopped

    def failed_job_with_copy(self, calls: Path | None = None) -> tuple[str, dict, dict]:
        agent = add_acp_agent(
            self.app,
            self.unique("acp-copy"),
            {
                "session_id": "acp_copy_ses",
                "steps": [{"text": "Started."}, {"text": "\u26a0 Individual quota reached. Please upgrade."}],
                "resume_steps": [{"text": "finished now"}],
            },
            calls_file=calls,
        )
        workspace = self.make_workspace("acp-prj", defaults={"job_preset": self.ensure_preset(agent)})
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        failed = wait_for_job(self.app, workspace, job["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        copy = next(j for j in self.app.get(f"/workspaces/{workspace}/jobs")["items"] if j["state"] == "queued")
        return workspace, failed, copy

    def test_the_copy_of_a_failed_job_clears_agent_and_session_by_default(self):
        calls = temporary_file(self, "acp-copy-default-calls")
        workspace, failed, copy = self.failed_job_with_copy(calls)
        self.assertEqual(failed["agent_session_id"], "acp_copy_ses")
        self.assertIsNone(copy["preset"])
        self.assertIsNone(copy["agent_session_id"])

        self.app.post(f"/workspaces/{workspace}/queues/1/start")

        wait_for_job(self.app, workspace, copy["number"], "failed")
        self.assertEqual(
            read_calls(calls),
            ["initialize", "session/new", "session/prompt", "initialize", "session/new", "session/prompt"],
        )

    def test_the_copy_of_a_failed_job_resumes_the_session_of_the_original(self):
        self.addCleanup(
            lambda: self.app.call(
                "PUT",
                "/system/settings/retry",
                {"clear_agent_on_retry": True, "clear_workflow_on_retry": True},
            )
        )
        self.app.patch("/system/settings/retry", {"clear_agent_on_retry": False})
        calls = temporary_file(self, "acp-copy-calls")
        workspace, failed, copy = self.failed_job_with_copy(calls)
        self.assertEqual(failed["agent_session_id"], "acp_copy_ses")
        self.assertEqual(copy["agent_session_id"], "acp_copy_ses")

        self.app.post(f"/workspaces/{workspace}/queues/1/start")

        wait_for_job(self.app, workspace, copy["number"], "completed")
        self.assertEqual(
            read_calls(calls),
            ["initialize", "session/new", "session/prompt", "initialize", "session/resume", "session/prompt"],
        )

    def test_another_agent_for_a_job_leaves_the_session_of_the_old_one_behind(self):
        self.addCleanup(
            lambda: self.app.call(
                "PUT",
                "/system/settings/retry",
                {"clear_agent_on_retry": True, "clear_workflow_on_retry": True},
            )
        )
        self.app.patch("/system/settings/retry", {"clear_agent_on_retry": False})
        workspace, _, copy = self.failed_job_with_copy()
        self.assertEqual(copy["agent_session_id"], "acp_copy_ses")
        other = add_acp_agent(self.app, self.unique("acp-other"), {"session_id": "x", "steps": [{"text": "hi"}]})

        changed = self.app.patch(
            f"/workspaces/{workspace}/jobs/{copy['number']}", {"preset_id": self.ensure_preset(other)}
        )

        self.assertIsNone(changed["agent_session_id"])

    def test_the_end_of_the_event_stream_finds_the_outcome_of_the_job_stored(self):
        workspace = self.acp_workspace(
            {"session_id": "acp_ses_job_end", "steps": [{"sleep": 2.0}, {"text": "all done"}]}
        )
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "running")
        path = f"/api/v1/workspaces/{workspace}/jobs/{job['number']}/agent-events"
        ended = []

        def read_to_the_end() -> bool:
            connection = http.client.HTTPConnection("127.0.0.1", self.app.daemon.port, timeout=15)
            try:
                connection.request("GET", path, headers={"Authorization": f"Bearer {self.app.daemon.token}"})
                response = connection.getresponse()
                while True:
                    line = response.fp.readline().decode().strip()
                    if line == "event: idle":  # the turn has not opened yet: ask again
                        return False
                    if line == "event: agent.completed":
                        ended.append(line)
                        return True
                    if not line and response.isclosed():
                        return False
            finally:
                connection.close()

        self.app.wait_until(read_to_the_end, "the end of the turn")

        stored = self.app.get(
            f"/workspaces/{workspace}/jobs/{job['number']}"
        )  # at once, as a client that has just read the end
        messages = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]

        self.assertEqual(stored["state"], "completed")
        self.assertEqual((messages[-1]["role"], messages[-1]["content"]), ("assistant", "all done"))

    def test_another_queue_of_the_workspace_cannot_start_while_one_waits_for_the_person(self):
        ok = add_agent(self.app, self.unique("ok"), "ok")
        workspace = self.acp_workspace({"steps": [{"permission": {"id": "p1"}}, {"text": "done"}]})
        second = self.app.post(f"/workspaces/{workspace}/queues", {"name": "Second"})["number"]
        first_job = self.add_job(workspace, 1, "first")
        other_job = self.add_job(workspace, second, "second", preset_id=self.ensure_preset(ok))
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, first_job["number"], "user_input_required")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "running")

        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/queues/{second}/start"), 409, "conflict")

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{other_job['number']}")["state"], "queued")
        request = self.app.get(f"/workspaces/{workspace}/jobs/{first_job['number']}/requests")["items"][0]
        self.app.post(
            f"/workspaces/{workspace}/jobs/{first_job['number']}/requests/{request['id']}/reply", {"decision": "deny"}
        )
        wait_for_job(self.app, workspace, first_job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/queues/{second}/start"), 202)
        wait_for_job(self.app, workspace, other_job["number"], "completed")

    def test_cancelling_the_queue_ends_the_agent_and_everything_it_started(self):
        workspace = self.acp_workspace({"steps": [{"spawn_hang": True}]})
        folder = self.app.work_directory / workspace
        folder.mkdir()
        self.app.patch(f"/workspaces/{workspace}", {"work_directory": str(folder)})
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        self.app.wait_until(lambda: (folder / "started").exists(), "the Agent to start its processes")
        pids = json.loads((folder / "pids.json").read_text(encoding="utf-8"))
        tree = [pids["agent"][0], pids["child"][0], pids["grandchild"][0]]
        self.assertTrue(all(alive(pid) for pid in tree), tree)

        self.app.post(f"/workspaces/{workspace}/queues/1/cancel")

        wait_for_job(self.app, workspace, job["number"], "cancelled")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.app.wait_until(lambda: not any(alive(pid) for pid in tree), f"the processes {tree} to end")

    def test_cancelling_while_a_request_is_open_cancels_it_and_keeps_a_copy_of_the_job(self):
        workspace = self.acp_workspace({"steps": [{"permission": {"id": "p1"}}, {"text": "never"}]})
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "user_input_required")

        self.app.post(f"/workspaces/{workspace}/queues/1/cancel")

        requests = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")[
            "items"
        ]  # at once: no waiting
        self.assertEqual([r["state"] for r in requests], ["cancelled"])
        reply = f"/workspaces/{workspace}/jobs/{job['number']}/requests/{requests[0]['id']}/reply"
        self.assertReply(self.app.call("POST", reply, {"decision": "allow_once"}), 409, "conflict")  # too late
        wait_for_job(self.app, workspace, job["number"], "cancelled")
        wait_for_queue(self.app, workspace, 1, "stopped")
        waiting = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual([j["task_number"] for j in waiting], [job["task_number"]])

    def test_a_cancelled_job_keeps_its_tool_calls(self):
        workspace = self.acp_workspace(
            {
                "steps": [
                    {"tool": {"id": "c1", "name": "read_file", "title": "a.txt", "status": "completed"}},
                    {"permission": {"id": "p1"}},
                    {"text": "never"},
                ]
            }
        )
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "user_input_required")

        self.app.post(f"/workspaces/{workspace}/queues/1/cancel")

        wait_for_job(self.app, workspace, job["number"], "cancelled")
        found = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages?role=tool")["items"]
        self.assertEqual(
            [(c["tool"], c["title"], c["status"]) for c in map(tool_of, found)],
            [("read_file", "a.txt", "completed")],
        )

    def test_job_waits_for_background_and_sends_transparent_auto_followup(self):
        calls = temporary_file(self, "acp-job-bg")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-job-bg"),
            {
                "session_id": "acp_ses_job_bg",
                "turn_steps": [
                    [
                        {"spawn_bg": {"seconds": 0.3}},
                        {
                            "tool": {
                                "id": "bg1",
                                "name": "run_command",
                                "title": "tests",
                                "status": "in_progress",
                            }
                        },
                        {"text": "started tests"},
                    ],
                    [{"text": "tests passed"}],
                ],
            },
            calls_file=calls,
        )
        workspace = self.make_workspace("acp-job-bg", defaults={"job_preset": self.ensure_preset(agent)})
        folder = self.app.work_directory / workspace
        folder.mkdir()
        self.app.patch(f"/workspaces/{workspace}", {"work_directory": str(folder)})
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")

        finished = wait_for_job(self.app, workspace, job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(finished["agent_session_id"], "acp_ses_job_bg")
        items = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]
        visible = [(m["role"], m["kind"], m["content"]) for m in items if m["role"] in ("user", "assistant")]
        self.assertEqual(
            visible[-3:],
            [
                ("assistant", "text", "started tests"),
                ("user", "auto_followup", "Background process finished. Check the output/results and continue."),
                ("assistant", "text", "tests passed"),
            ],
        )
        followup = next(m for m in items if m["kind"] == "auto_followup")
        self.assertEqual(
            followup["payload"],
            {"reason": "background_finished", "attempt": 1, "max_attempts": 5},
        )
        # Job waits for the background child to finish, then sends one automatic follow-up session/prompt.
        self.assertEqual(read_calls(calls), ["initialize", "session/new", "session/prompt", "session/prompt"])
        pids = json.loads((folder / "bg_pid.json").read_text(encoding="utf-8"))
        self.app.wait_until(
            lambda: not alive(pids["agent_pid"]) and not alive(pids["bg_pid"]),
            "job ACP session to stop after completion",
        )

    def test_job_times_out_when_background_wait_exceeds_configured_timeout(self):
        self.app.patch("/system/settings/runtime", {"background_wait_timeout_sec": 1})
        self.addCleanup(lambda: self.app.patch("/system/settings/runtime", {"background_wait_timeout_sec": 3600}))
        agent = add_acp_agent(
            self.app,
            self.unique("acp-job-timeout"),
            {
                "session_id": "acp_ses_job_timeout",
                "steps": [{"spawn_bg": {"seconds": 60}}, {"text": "started"}],
            },
        )
        workspace = self.make_workspace("acp-job-timeout", defaults={"job_preset": self.ensure_preset(agent)})
        folder = self.app.work_directory / workspace
        folder.mkdir()
        self.app.patch(f"/workspaces/{workspace}", {"work_directory": str(folder)})
        job = self.add_job(workspace)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")

        failed = wait_for_job(self.app, workspace, job["number"], "failed")
        self.assertEqual(failed["exec_result"], "timeout")
        messages = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]
        self.assertTrue(any("timed out" in m["content"] for m in messages))
        pids = json.loads((folder / "bg_pid.json").read_text(encoding="utf-8"))
        self.app.wait_until(
            lambda: not alive(pids["agent_pid"]) and not alive(pids["bg_pid"]),
            "timed out job background process to be cleaned up",
        )


@deep
@requires_linux
class AcpCrashRecoveryTests(EndToEnd):
    def acp_agent(self, identifier: str, scenario: dict) -> str:
        scenario_file = Path(self.temporary.name) / f"{identifier}.json"
        scenario_file.write_text(json.dumps(scenario), encoding="utf-8")
        shim = Path(self.temporary.name) / f"{identifier}.sh"
        shim.write_text(
            f'#!/bin/sh\nFAKE_ACP_SCENARIO={scenario_file} exec "{sys.executable}" "{FAKE_ACP}" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
        self.daemon.request(
            "POST",
            "/agent-tools",
            {
                "name": identifier,
                "display_name": identifier,
                "type": "acp",
                "config": {"command": str(shim), "options": ""},
            },
        )
        return identifier

    def test_after_the_daemon_is_killed_a_restart_recovers_the_job_and_ends_the_orphans(self):
        agent = self.acp_agent("acp-hang", {"steps": [{"spawn_hang": True}]})
        workspace = self.workspace(agent=agent)
        queue = self.queue(workspace)
        job = self.job(workspace, queue, "hang in acp")
        self.start_queue(workspace, queue)
        self.wait_job(workspace, job["number"], "running")
        wait_until(lambda: (self.daemon.work / "started").exists(), "the Agent to start its processes")
        pids = json.loads((self.daemon.work / "pids.json").read_text(encoding="utf-8"))
        tree = [pids["agent"][0], pids["child"][0], pids["grandchild"][0]]
        self.assertTrue(all(alive(pid) for pid in tree), tree)

        self.daemon.kill()
        self.daemon.start()

        self.assertEqual(self.get_job(workspace, job["number"])["state"], "cancelled")
        stopped = self.get_queue(workspace, queue)
        self.assertEqual(stopped["state"], "stopped")
        self.assertEqual([j["task_number"] for j in self.waiting_jobs(workspace, queue)], [job["task_number"]])
        wait_until(lambda: not any(alive(pid) for pid in tree), f"the orphaned processes {tree} to end")
        self.assertEqual(tagged_processes(self.tag), [self.daemon.process.pid])
