"""The recorded and shown paths go through the shared redaction (towaflow.redaction)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import select

from towaflow.api.errors import error_response
from towaflow.database import Database
from towaflow.database.tables import AuditRow
from towaflow.services.agent_tools import AgentToolService

pytestmark = pytest.mark.domain_platform

SECRET = "sk-live-0123456789abcdef"


class RedactionPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database.create(Path(self.temp.name) / "towaflow.db")

    def tearDown(self):
        self.database.close()
        self.temp.cleanup()

    def audit_details(self):
        with self.database.read() as session:
            return [row.detail for row in session.scalars(select(AuditRow).order_by(AuditRow.id))]

    def test_an_agent_command_option_secret_is_not_written_to_the_audit_log(self):
        AgentToolService(self.database).create(
            name="codex",
            display_name="Codex",
            type="command",
            command=sys.executable,
            options=f"--api-key {SECRET} --token={SECRET} --model gpt-5 {{{{ prompt }}}}",
        )
        details = self.audit_details()
        self.assertTrue(details)
        self.assertTrue(all(SECRET not in detail for detail in details))
        created = json.loads(details[-1])
        self.assertIn("--model", json.dumps(created))  # the rest of the detail is kept
        self.assertIn("gpt-5", json.dumps(created))

    def test_any_audit_entry_is_redacted_whichever_service_wrote_it(self):
        with self.database.transaction() as session:
            session.add(
                AuditRow(
                    created_at="2026-01-01T00:00:00Z",
                    kind="test.event",
                    who="local",
                    client="test",
                    detail=json.dumps({"headers": {"Authorization": f"Bearer {SECRET}"}, "note": f"password={SECRET}"}),
                )
            )
        detail = json.loads(self.audit_details()[-1])
        self.assertEqual(detail["headers"]["Authorization"], "***")
        self.assertNotIn(SECRET, detail["note"])

    def test_an_api_error_does_not_quote_a_secret(self):
        response = error_response(
            400,
            "invalid_request",
            f"request to https://user:{SECRET}@host/a?token={SECRET} failed with Authorization: Bearer {SECRET}",
            [{"name": "url", "message": f"password={SECRET} is not allowed"}],
        )
        body = response.body.decode()
        self.assertNotIn(SECRET, body)
        self.assertIn("failed with", body)  # the rest of the message stays useful
        self.assertEqual(json.loads(body)["error"]["fields"][0]["name"], "url")

    def test_a_notification_source_is_redacted_before_it_is_stored(self):
        from towaflow.services import notifications

        with self.database.transaction() as session:
            row = notifications.add(
                session,
                notifications.CONFIGURATION_ISSUE,
                {"type": "system", "issue": f"Authorization: Bearer {SECRET}"},
            )
            session.flush()
            stored = row.source_meta or ""
        self.assertNotIn(SECRET, stored)
        self.assertIn("issue", stored)

    def test_the_daemon_log_and_the_command_line_shown_in_it_do_not_carry_a_secret(self):
        from types import SimpleNamespace

        from towaflow.infra.logs import command_text, configure_logging, event, reset_logging

        argv = ("codex", "--api-key", SECRET, "--model", "gpt-5")
        shown = command_text(f"--api-key {SECRET} --model gpt-5", argv)
        self.assertNotIn(SECRET, shown)
        self.assertIn("gpt-5", shown)

        log_home = Path(self.temp.name) / "logs-daemon"
        settings = SimpleNamespace(level="INFO", max_file_mib=1, backup_count=1)
        log_path = configure_logging(log_home, settings, console=False)
        self.addCleanup(reset_logging)
        event(
            "agent",
            "Agent command failed",
            reason=f"401 for Authorization: Bearer {SECRET} at http://u:{SECRET}@h/",
        )
        reset_logging()
        written = log_path.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, written)
        self.assertIn("Agent command failed", written)

    def test_a_prompt_option_is_shown_as_its_template_and_never_as_the_prompt(self):
        from towaflow.infra.logs import command_text

        shown = command_text("--print {{ prompt }}", ("codex", "--print", "private prompt text"))

        self.assertIn("{{ prompt }}", shown)
        self.assertNotIn("private prompt text", shown)

    def test_the_access_line_masks_a_secret_in_the_query_and_keeps_the_rest(self):
        import logging
        from types import SimpleNamespace

        from towaflow.infra.logs import configure_logging, reset_logging

        log_home = Path(self.temp.name) / "logs-access"
        settings = SimpleNamespace(level="INFO", max_file_mib=1, backup_count=1)
        log_path = configure_logging(log_home, settings, console=False)
        self.addCleanup(reset_logging)
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1:1",
            "GET",
            f"/api/v1/x?token={SECRET}&page=2",
            "1.1",
            200,
        )
        reset_logging()
        line = log_path.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, line)
        self.assertIn("page=2", line)

    def test_a_summary_is_written_without_a_secret(self):
        from towaflow.infra.job_artifacts import preparation_failure

        work = Path(self.temp.name) / "work"
        work.mkdir()
        path = preparation_failure(str(work), "alpha", 1, f"cannot start: password={SECRET}")
        self.assertNotIn(SECRET, path.read_text())
        self.assertIn("cannot start", path.read_text())


if __name__ == "__main__":
    unittest.main()
