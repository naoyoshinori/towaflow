"""The console log of a Workflow run: what ``workflow.log`` holds and how it splits cleanly across parts."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pytest

from towaflow.infra.job_artifacts import ConsoleLog, workflow_log_parts

pytestmark = pytest.mark.domain_platform


class ConsoleLogTests(unittest.TestCase):
    def read_parts(self, build, **options) -> tuple[list[str], list[str]]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log = ConsoleLog(root, **options)
            build(log)
            log.close()
            parts = workflow_log_parts(root)
            return [p.name for p in parts], [p.read_text(encoding="utf-8") for p in parts]

    def read(self, build, **options) -> str:
        _, contents = self.read_parts(build, **options)
        return "".join(contents)

    def test_output_is_kept_as_it_arrives_between_the_command_and_the_closing_line(self):
        def build(log):
            log.line("$ run")
            log.write("one\ntw")
            log.write("o\n")
            log.write("no newline at the end")
            log.line("[exit code 0 after 0.1s]")

        self.assertEqual(self.read(build), "$ run\none\ntwo\nno newline at the end\n[exit code 0 after 0.1s]\n")

    def test_the_log_splits_into_numbered_parts_and_keeps_all_output_and_closing_line(self):
        def build(log):
            log.line("$ run")
            log.write("x" * 100)
            log.write("tail-output")
            log.line("[exit code 0 after 0.1s]", force=True)

        names, contents = self.read_parts(build, max_file_bytes=30)
        joined = "".join(contents)

        self.assertGreater(len(names), 1)
        self.assertEqual(names[0], "workflow.log")
        self.assertEqual(names[1:], [f"workflow.log.{i}" for i in range(1, len(names))])
        self.assertTrue(all(len(part.encode("utf-8")) <= 30 for part in contents))
        self.assertIn("x" * 100, joined)
        self.assertIn("tail-output", joined)
        self.assertTrue(joined.endswith("[exit code 0 after 0.1s]\n"))

    def test_a_multibyte_character_is_not_cut_in_half_across_split_parts(self):
        names, contents = self.read_parts(lambda log: log.write("あ" * 10), max_file_bytes=7)

        self.assertEqual(
            names, ["workflow.log", "workflow.log.1", "workflow.log.2", "workflow.log.3", "workflow.log.4"]
        )
        for part in contents:
            self.assertEqual(part, "ああ")
            self.assertNotIn("\ufffd", part)
        self.assertEqual("".join(contents), "あ" * 10)
