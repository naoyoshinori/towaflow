"""Unit tests for Batch 0124: Workspace-managed file uploads under .towaflow/files/."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from towaflow.database import Database
from towaflow.infra.text_limits import MAX_UPLOAD_FILE_BYTES, MAX_UPLOAD_FILES_PER_REQUEST
from towaflow.initialize import initialize_home
from towaflow.services import workspace_files as workspace_files_mod
from towaflow.services.workspace_files import (
    WorkspaceFileError,
    WorkspaceFileService,
    WorkspaceFileTooLarge,
    open_unique_upload_file,
    resolve_files_dir,
    sanitize_upload_filename,
    split_filename_for_collision,
)
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_workspace


class WorkspaceFilesUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        initialize_home(self.root)
        self.db = Database(self.root / "towaflow.db")
        self.addCleanup(self.db.close)
        self.work_dir = self.root / "work"
        self.work_dir.mkdir()
        self.workspaces = WorkspaceService(self.db)
        self.workspaces.create(name="ws1", display_name="WS1", work_directory=str(self.work_dir))
        self.files = WorkspaceFileService(self.workspaces)

    def test_upload_limit_constants_match_approved_specification(self) -> None:
        self.assertEqual(MAX_UPLOAD_FILE_BYTES, 50 * 1024 * 1024)
        self.assertEqual(MAX_UPLOAD_FILES_PER_REQUEST, 1)

    def test_sanitize_upload_filename_strips_posix_and_windows_paths(self) -> None:
        self.assertEqual(sanitize_upload_filename("report.pdf"), "report.pdf")
        self.assertEqual(sanitize_upload_filename("/etc/passwd"), "passwd")
        self.assertEqual(sanitize_upload_filename("../../secret/report.pdf"), "report.pdf")
        self.assertEqual(sanitize_upload_filename(r"C:\Users\alice\Docs\memo.txt"), "memo.txt")
        self.assertEqual(sanitize_upload_filename("日本語ファイル.txt"), "日本語ファイル.txt")
        # OS-specific characters are not rejected by an artificial Windows-only blocklist.
        self.assertEqual(sanitize_upload_filename("a:b?c*.txt"), "a:b?c*.txt")

        for bad in ("", ".", "..", "/", "\\", "dir/", "dir\\", "a\x00b.txt"):
            with self.assertRaises(WorkspaceFileError):
                sanitize_upload_filename(bad)
        with self.assertRaises(WorkspaceFileError):
            sanitize_upload_filename(None)  # type: ignore[arg-type]

    def test_split_filename_for_collision_uses_final_extension_boundary(self) -> None:
        self.assertEqual(split_filename_for_collision("report.pdf"), ("report", ".pdf"))
        self.assertEqual(split_filename_for_collision("report.tar.gz"), ("report.tar", ".gz"))
        self.assertEqual(split_filename_for_collision("README"), ("README", ""))
        self.assertEqual(split_filename_for_collision(".env"), (".env", ""))
        self.assertEqual(split_filename_for_collision("report."), ("report.", ""))

    def test_save_stream_resolves_collisions_with_explorer_numbering_and_never_overwrites(self) -> None:
        first = self.files.save_stream("ws1", "report.pdf", [b"v1"])
        second = self.files.save_stream("ws1", "report.pdf", [b"v2"])
        third = self.files.save_stream("ws1", "report.pdf", [b"v3"])
        self.assertEqual(first.filename, "report.pdf")
        self.assertEqual(second.filename, "report (1).pdf")
        self.assertEqual(third.filename, "report (2).pdf")
        self.assertEqual(first.relative_path, ".towaflow/files/report.pdf")
        self.assertEqual(second.relative_path, ".towaflow/files/report (1).pdf")

        # Removing (1) makes (1) the lowest available positive number on next collision.
        (self.work_dir / ".towaflow" / "files" / "report (1).pdf").unlink()
        reused = self.files.save_stream("ws1", "report.pdf", [b"v4"])
        self.assertEqual(reused.filename, "report (1).pdf")

        # Multi-extension and extensionless filenames.
        tar1 = self.files.save_stream("ws1", "archive.tar.gz", [b"a"])
        tar2 = self.files.save_stream("ws1", "archive.tar.gz", [b"b"])
        self.assertEqual((tar1.filename, tar2.filename), ("archive.tar.gz", "archive.tar (1).gz"))

        readme1 = self.files.save_stream("ws1", "README", [b"r1"])
        readme2 = self.files.save_stream("ws1", "README", [b"r2"])
        self.assertEqual((readme1.filename, readme2.filename), ("README", "README (1)"))

        # Verify original contents were never overwritten.
        self.assertEqual((self.work_dir / ".towaflow" / "files" / "report.pdf").read_bytes(), b"v1")
        self.assertEqual((self.work_dir / ".towaflow" / "files" / "report (1).pdf").read_bytes(), b"v4")
        self.assertEqual((self.work_dir / ".towaflow" / "files" / "report (2).pdf").read_bytes(), b"v3")

    def test_save_stream_enforces_max_bytes_and_cleans_up_partial_file(self) -> None:
        with self.assertRaises(WorkspaceFileTooLarge):
            self.files.save_stream("ws1", "big.bin", [b"a" * 60, b"b" * 60], max_bytes=100)

        files_dir = self.work_dir / ".towaflow" / "files"
        self.assertEqual(list(files_dir.iterdir()), [])
        self.assertEqual(self.files.list_files("ws1"), [])

    def test_symlink_storage_directory_is_rejected(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        os.symlink(outside, self.work_dir / ".towaflow")

        with self.assertRaises(WorkspaceFileError):
            self.files.save_stream("ws1", "escape.txt", [b"nope"])
        with self.assertRaises(WorkspaceFileError):
            self.files.list_files("ws1")
        self.assertEqual(list(outside.iterdir()), [])

    def test_list_files_returns_regular_files_only_and_ignores_symlinks_and_dirs(self) -> None:
        self.assertEqual(self.files.list_files("ws1"), [])
        self.files.save_stream("ws1", "b.txt", [b"hello"])
        self.files.save_stream("ws1", "a.txt", [b"world!"])
        files_dir = self.work_dir / ".towaflow" / "files"
        (files_dir / "nested").mkdir()
        os.symlink(files_dir / "a.txt", files_dir / "link.txt")

        listed = self.files.list_files("ws1")
        self.assertEqual([f.filename for f in listed], ["a.txt", "b.txt"])
        self.assertEqual([f.size_bytes for f in listed], [6, 5])
        self.assertEqual([f.relative_path for f in listed], [".towaflow/files/a.txt", ".towaflow/files/b.txt"])

    def test_resolve_files_dir_rejects_missing_work_dir_regular_files_and_files_symlink(self) -> None:
        # Missing work directory raises WorkspaceFileError.
        with self.assertRaises(WorkspaceFileError):
            resolve_files_dir(self.root / "does-not-exist", create=False)

        # .towaflow as a regular file.
        ws_file_tf = self.root / "ws_file_tf"
        ws_file_tf.mkdir()
        (ws_file_tf / ".towaflow").write_text("not a dir", encoding="utf-8")
        with self.assertRaisesRegex(WorkspaceFileError, r"\.towaflow is not a directory"):
            resolve_files_dir(ws_file_tf, create=False)

        # .towaflow/files as a symlink.
        outside = self.root / "outside_files"
        outside.mkdir()
        ws_link_files = self.root / "ws_link_files"
        (ws_link_files / ".towaflow").mkdir(parents=True)
        os.symlink(outside, ws_link_files / ".towaflow" / "files")
        with self.assertRaisesRegex(WorkspaceFileError, r"\.towaflow/files must not be a symbolic link"):
            resolve_files_dir(ws_link_files, create=True)

        # .towaflow/files as a regular file.
        ws_file_files = self.root / "ws_file_files"
        (ws_file_files / ".towaflow").mkdir(parents=True)
        (ws_file_files / ".towaflow" / "files").write_text("not a dir", encoding="utf-8")
        with self.assertRaisesRegex(WorkspaceFileError, r"\.towaflow/files is not a directory"):
            resolve_files_dir(ws_file_files, create=True)

    def test_open_unique_upload_file_validates_name_wraps_os_errors_and_caps_collisions(self) -> None:
        files_dir = resolve_files_dir(self.work_dir, create=True)

        # Direct call with path separator or dot name is rejected.
        for bad in ("a/b.txt", "..", "x\x00y"):
            with self.assertRaisesRegex(WorkspaceFileError, "invalid upload filename"):
                open_unique_upload_file(files_dir, bad)

        # OS filename length limit (ENAMETOOLONG) is wrapped as WorkspaceFileError.
        with self.assertRaisesRegex(WorkspaceFileError, "could not save file"):
            open_unique_upload_file(files_dir, "a" * 300 + ".txt")

        # Exhausting collision attempts raises WorkspaceFileError.
        with mock.patch.object(workspace_files_mod, "_MAX_COLLISION_ATTEMPTS", 2):
            for name in ("dup.txt", "dup (1).txt", "dup (2).txt"):
                (files_dir / name).write_bytes(b"x")
            with self.assertRaisesRegex(WorkspaceFileError, "too many files"):
                open_unique_upload_file(files_dir, "dup.txt")

    def test_unconfigured_work_directory_empty_chunks_and_abort_upload(self) -> None:
        self.workspaces.create(name="ws-nowork", display_name="NoWork", work_directory=None)
        with self.assertRaisesRegex(WorkspaceFileError, "work directory is not configured"):
            self.files.list_files("ws-nowork")
        with self.assertRaisesRegex(WorkspaceFileError, "work directory is not configured"):
            self.files.save_stream("ws-nowork", "note.txt", [b"hi"])

        # Empty chunks in stream are skipped cleanly.
        saved = self.files.save_stream("ws1", "chunked.txt", [b"", b"hel", b"", b"lo", b""])
        self.assertEqual(saved.size_bytes, 5)
        self.assertEqual((self.work_dir / ".towaflow" / "files" / "chunked.txt").read_bytes(), b"hello")

        # abort_upload handles None fd and/or None target_path safely.
        WorkspaceFileService.abort_upload(None, None)
        temp_file = self.work_dir / ".towaflow" / "files" / "to-remove.tmp"
        temp_file.write_bytes(b"partial")
        WorkspaceFileService.abort_upload(None, temp_file)
        self.assertFalse(temp_file.exists())

    def test_unwritable_and_unreadable_directories_wrap_os_errors(self) -> None:
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("permission checks are bypassed when running as root")

        # Read-only work directory prevents mkdir(.towaflow) -> WorkspaceFileError.
        ro_work = self.root / "ro_work"
        ro_work.mkdir()
        ro_work.chmod(0o500)
        self.addCleanup(lambda: ro_work.chmod(0o700))
        with self.assertRaisesRegex(WorkspaceFileError, "could not create workspace files directory"):
            resolve_files_dir(ro_work, create=True)

        # Unreadable .towaflow/files prevents scandir -> WorkspaceFileError.
        files_dir = resolve_files_dir(self.work_dir, create=True)
        files_dir.chmod(0o000)
        self.addCleanup(lambda: files_dir.chmod(0o700))
        with self.assertRaisesRegex(WorkspaceFileError, "could not list workspace files"):
            self.files.list_files("ws1")


if __name__ == "__main__":
    unittest.main()
