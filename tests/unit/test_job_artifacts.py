import json
import tempfile
import unittest
from pathlib import Path

import pytest

from towaflow.infra.job_artifacts import (
    JobArtifactError,
    approved_path,
    artifact_directory,
    fallback_artifact_directory,
    fallback_workflow_directory,
    preparation_failure,
    resolve_artifact_directory,
    workflow_log_parts,
    write_text,
)

pytestmark = pytest.mark.domain_work


class JobArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.work = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_creates_private_tree_and_approved_file(self):
        directory = artifact_directory(str(self.work), "alpha", 1, create=True)
        path = write_text(directory, "workflow.log", "ok\n")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)

    def test_rejects_traversal_and_unapproved_file(self):
        with self.assertRaises(JobArtifactError):
            artifact_directory(str(self.work), "../escape", 1, create=True)
        directory = artifact_directory(str(self.work), "alpha", 1, create=True)
        with self.assertRaises(JobArtifactError):
            approved_path(directory, "result.json")

    def test_rejects_symlink_component(self):
        (self.work / ".towaflow").symlink_to(self.work / "outside")
        with self.assertRaises(JobArtifactError):
            artifact_directory(str(self.work), "alpha", 1, create=True)

    def test_preparation_failure_summary(self):
        path = preparation_failure(str(self.work), "alpha", 2, "agent is not configured")
        data = json.loads(path.read_text())
        self.assertEqual((data["state"], data["error"]["stage"]), ("failed", "preparation"))
        self.assertEqual(set(p.name for p in path.parent.iterdir()), {"summary.json"})

    def test_numbered_workflow_log_parts_are_approved_and_ordered(self):
        directory = artifact_directory(str(self.work), "alpha", 3, create=True)
        write_text(directory, "workflow.log.2", "two\n")
        write_text(directory, "workflow.log", "zero\n")
        write_text(directory, "workflow.log.10", "ten\n")
        write_text(directory, "workflow.log.1", "one\n")
        self.assertEqual(
            [p.name for p in workflow_log_parts(directory)],
            ["workflow.log", "workflow.log.1", "workflow.log.2", "workflow.log.10"],
        )
        with self.assertRaises(JobArtifactError):
            approved_path(directory, "workflow.log.0")
        (directory / "workflow.log.11").symlink_to(directory / "workflow.log")
        with self.assertRaises(JobArtifactError):
            workflow_log_parts(directory)

    def test_fallback_artifact_and_workflow_directories_under_towaflow_home(self):
        home = self.work / "tf-home"
        home.mkdir()
        art = fallback_artifact_directory(home, "default", 4, create=True)
        self.assertEqual(art, (home / "workspaces" / "default" / "logs" / "4").resolve())
        self.assertEqual(art.stat().st_mode & 0o777, 0o700)

        wf_dir = fallback_workflow_directory(home, "default", create=True)
        self.assertEqual(wf_dir, (home / "workspaces" / "default" / "work").resolve())
        self.assertEqual(wf_dir.stat().st_mode & 0o777, 0o700)

        self.assertEqual(resolve_artifact_directory(None, "default", 4, towaflow_home=home), art)
        summary = preparation_failure(None, "default", 5, "boom", towaflow_home=home)
        self.assertEqual(summary.parent, (home / "workspaces" / "default" / "logs" / "5").resolve())
        self.assertEqual(json.loads(summary.read_text())["error"]["message"], "boom")

        with self.assertRaises(JobArtifactError):
            fallback_artifact_directory(home, "../escape", 1, create=True)

        bad_home = self.work / "bad-home"
        bad_home.mkdir()
        (bad_home / "workspaces").symlink_to(self.work)
        with self.assertRaises(JobArtifactError):
            fallback_artifact_directory(bad_home, "default", 1, create=True)
        with self.assertRaises(JobArtifactError):
            fallback_workflow_directory(bad_home, "default", create=True)
