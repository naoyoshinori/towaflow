"""Contract tests for failure-only diagnostic capture and secret redaction."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.diagnostics import (
    ALLOWED_TRACE_TEXT_EXTENSIONS,
    capture_browser_failure_artifacts,
    capture_daemon_log_tail,
    failure_dir_for,
    nodeid_slug,
    redact_diagnostic_text,
    unittest_case_failed,
)

pytestmark = pytest.mark.domain_architecture

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_pytest_on_temp_file(
    test_source: str,
    *,
    results_dir: Path,
    extra_args: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="towaflow-diag-test-") as tmp:
        test_file = Path(tmp) / "test_sample_diag.py"
        test_file.write_text(test_source, encoding="utf-8")
        env = dict(os.environ)
        env["TOWAFLOW_TEST_RESULTS_DIR"] = str(results_dir)
        env["PYTHONPATH"] = str(REPO_ROOT / "src") + os.pathsep + str(REPO_ROOT)
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-c",
                str(REPO_ROOT / "pyproject.toml"),
                "--rootdir",
                str(REPO_ROOT),
                "-o",
                "addopts=",
                "--no-header",
                "-p",
                "tests.conftest",
                "-q",
                *extra_args,
                str(test_file),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )


class FailureDiagnosticsUnitTests(unittest.TestCase):
    def test_nodeid_slug_is_deterministic_filesystem_safe_and_bounded(self) -> None:
        short = nodeid_slug("tests/unit/test_demo.py::TestCase::test_ok[param/1]")
        self.assertEqual(short, "tests_unit_test_demo.py_TestCase_test_ok_param_1")

        prefix = "tests/scenarios/frontend/" + ("a" * 120)
        long_a = nodeid_slug(f"{prefix}::test_case_alpha")
        long_b = nodeid_slug(f"{prefix}::test_case_beta")
        self.assertLessEqual(len(long_a), 120)
        self.assertLessEqual(len(long_b), 120)
        self.assertNotEqual(long_a, long_b)
        self.assertEqual(long_a, nodeid_slug(f"{prefix}::test_case_alpha"))

    def test_redact_diagnostic_text_masks_headers_cookies_urls_and_runtime_secrets(self) -> None:
        raw = (
            "Authorization: Bearer super-secret-bearer-999\n"
            "Cookie: towaflow_session=sess-secret-888\n"
            "GET http://127.0.0.1:8080/api?token=query-secret-777&view=1\n"
            "open http://127.0.0.1:8080/#token=fragment-secret-666\n"
            "bare token value: runtime-daemon-secret-555\n"
        )
        scrubbed = redact_diagnostic_text(raw, extra_secrets=("runtime-daemon-secret-555",))

        for leaked in (
            "super-secret-bearer-999",
            "sess-secret-888",
            "query-secret-777",
            "fragment-secret-666",
            "runtime-daemon-secret-555",
        ):
            self.assertNotIn(leaked, scrubbed)
        self.assertIn("***", scrubbed)
        self.assertIn("view=1", scrubbed)

    def test_unittest_case_failed_is_scoped_per_case_on_shared_result(self) -> None:
        observed: dict[str, bool] = {}

        class PairCase(unittest.TestCase):
            def tearDown(self) -> None:
                observed[self._testMethodName] = unittest_case_failed(self)

            def test_1_fails(self) -> None:
                self.fail("boom")

            def test_2_passes(self) -> None:
                self.assertTrue(True)

        suite = unittest.TestSuite([PairCase("test_1_fails"), PairCase("test_2_passes")])
        result = unittest.TestResult()
        suite.run(result)

        self.assertTrue(observed["test_1_fails"])
        self.assertFalse(observed["test_2_passes"])

    def test_capture_daemon_log_tail_redacts_and_supports_home_log_fallback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="towaflow-diag-daemon-") as tmp:
            root = Path(tmp)
            results_dir = root / "results"
            home = root / "home"
            home.mkdir()
            (home / "daemon.log").write_text(
                "prefix " + ("x" * 200) + "\n"
                "Authorization: Bearer bearer-secret-111\n"
                "raw_token=live-daemon-token-222\n",
                encoding="utf-8",
            )
            daemon = SimpleNamespace(log_path=None, root=root, home=home, token="live-daemon-token-222")

            out = capture_daemon_log_tail(
                "tests/e2e/test_demo.py::Case::test_fail",
                daemon,
                max_bytes=128,
                results_dir=results_dir,
            )
            self.assertIsNotNone(out)
            assert out is not None
            self.assertTrue(out.is_file())
            body = out.read_text(encoding="utf-8")
            self.assertNotIn("bearer-secret-111", body)
            self.assertNotIn("live-daemon-token-222", body)
            self.assertIn("***", body)

    def test_capture_browser_failure_artifacts_writes_and_redacts_all_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="towaflow-diag-browser-") as tmp:
            results_dir = Path(tmp) / "results"
            trace_calls: list[str | None] = []
            jpeg_bytes = b"\xff\xd8\xff\xe0fake-jpeg-frame"

            class FakeTracing:
                def stop(self, *, path: str | None = None) -> None:
                    trace_calls.append(path)
                    if path is not None:
                        with zipfile.ZipFile(path, "w") as zf:
                            zf.writestr(
                                "trace.trace",
                                json.dumps(
                                    {
                                        "type": "before",
                                        "params": {
                                            "url": "http://127.0.0.1:9999/#token=frag-secret-123",
                                            "cookies": [{"name": "towaflow_session", "value": "sess-cookie-555"}],
                                        },
                                    }
                                )
                                + "\n",
                            )
                            zf.writestr(
                                "trace.network",
                                json.dumps(
                                    {
                                        "type": "resource-snapshot",
                                        "snapshot": {
                                            "request": {
                                                "url": "http://127.0.0.1:9999/api?token=query-secret-222",
                                                "headers": [
                                                    {"name": "Authorization", "value": "Bearer header-secret-456"},
                                                    {"name": "Cookie", "value": "towaflow_session=sess-cookie-555"},
                                                ],
                                                "cookies": [{"name": "towaflow_session", "value": "sess-cookie-555"}],
                                            },
                                            "response": {
                                                "headers": [
                                                    {
                                                        "name": "Set-Cookie",
                                                        "value": "towaflow_session=sess-cookie-555; HttpOnly",
                                                    }
                                                ]
                                            },
                                        },
                                    }
                                )
                                + "\n",
                            )
                            zf.writestr(
                                "resources/snapshot.html",
                                "<html><body>runtime-secret-789 http://127.0.0.1:9999/#token=frag-secret-123</body></html>",
                            )
                            zf.writestr(
                                "resources/payload.json",
                                json.dumps(
                                    {
                                        "secret": "json-secret-321",
                                        "token": ["plain-list-secret"],
                                        "authorization": {"raw": "plain-dict-secret"},
                                        "ok": True,
                                    }
                                ),
                            )
                            zf.writestr("resources/", b"")
                            zf.writestr("screencast/frame.jpeg", jpeg_bytes)
                            zf.writestr("screencast/caption.txt", "Authorization: Bearer screencast-secret-111")
                            zf.writestr("nested/screencast/note.txt", "nested screencast text")
                            zf.writestr("resources/blob.bin", b"plain ascii bytes that decode as utf-8")
                            zf.writestr("resources/raw.dat", b"ascii dat payload")
                            zf.writestr("resources/README", b"extensionless ascii file")
                            zf.writestr("resources/empty.txt", b"")
                            zf.writestr("resources/invalid.txt", b"\x80\x81\xfe\xffinvalid-utf8")
                            zf.writestr("resources/NOTES.TXT", "uppercase ext with runtime-secret-789")

            fake_context = SimpleNamespace(tracing=FakeTracing())
            written = capture_browser_failure_artifacts(
                "tests/scenarios/frontend/test_demo.py::Case::test_fail",
                context=fake_context,
                console_lines=[
                    "console.log: visiting http://127.0.0.1:9999/#token=frag-secret-123",
                    "console.error: Authorization: Bearer header-secret-456 runtime-secret-789",
                ],
                extra_secrets=("runtime-secret-789", "sess-cookie-555"),
                tracing_active=True,
                results_dir=results_dir,
            )
            self.assertEqual(set(written.keys()), {"console.log", "browser-trace.zip"})
            self.assertFalse((written["console.log"].parent / "screenshot.png").exists())
            console_text = written["console.log"].read_text(encoding="utf-8")
            for leaked in ("frag-secret-123", "header-secret-456", "runtime-secret-789"):
                self.assertNotIn(leaked, console_text)

            self.assertEqual(len(trace_calls), 1)
            self.assertIsNotNone(trace_calls[0])
            with zipfile.ZipFile(written["browser-trace.zip"], "r") as zf:
                names = set(zf.namelist())
                for excluded in (
                    "resources/",
                    "screencast/frame.jpeg",
                    "screencast/caption.txt",
                    "nested/screencast/note.txt",
                    "resources/blob.bin",
                    "resources/raw.dat",
                    "resources/README",
                    "resources/empty.txt",
                    "resources/invalid.txt",
                ):
                    self.assertNotIn(excluded, names)
                self.assertEqual(
                    names,
                    {
                        "trace.trace",
                        "trace.network",
                        "resources/snapshot.html",
                        "resources/payload.json",
                        "resources/NOTES.TXT",
                    },
                )
                for info in zf.infolist():
                    self.assertFalse(info.is_dir())
                    self.assertIn(Path(info.filename).suffix.lower(), ALLOWED_TRACE_TEXT_EXTENSIONS)
                for info in zf.infolist():
                    raw_entry = zf.read(info.filename)
                    self.assertGreater(len(raw_entry), 0)
                    entry_text = raw_entry.decode("utf-8")
                    for leaked in (
                        "frag-secret-123",
                        "query-secret-222",
                        "header-secret-456",
                        "sess-cookie-555",
                        "runtime-secret-789",
                        "json-secret-321",
                        "plain-list-secret",
                        "plain-dict-secret",
                    ):
                        self.assertNotIn(leaked, entry_text, f"secret {leaked!r} leaked in {info.filename}")
                # Ensure NDJSON/JSON entries stay syntactically valid after scrubbing
                for line in zf.read("trace.network").decode("utf-8").splitlines():
                    parsed = json.loads(line)
                    self.assertEqual(parsed["type"], "resource-snapshot")
                self.assertEqual(
                    json.loads(zf.read("resources/payload.json").decode("utf-8")),
                    {"secret": "***", "token": "***", "authorization": "***", "ok": True},
                )


class PytestFailureDiagnosticsSubprocessTests(unittest.TestCase):
    def test_passing_pytest_run_emits_zero_failure_artifacts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="towaflow-diag-pass-") as tmp:
            results_dir = Path(tmp) / "results"
            proc = _run_pytest_on_temp_file(
                "import pytest\n"
                "@pytest.mark.layer_unit\n"
                "@pytest.mark.fast\n"
                "@pytest.mark.domain_architecture\n"
                "def test_ok():\n"
                "    assert 1 + 1 == 2\n",
                results_dir=results_dir,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse((results_dir / "failures").exists())

    def test_failing_pytest_run_persists_redacted_failure_txt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="towaflow-diag-fail-") as tmp:
            results_dir = Path(tmp) / "results"
            proc = _run_pytest_on_temp_file(
                "import pytest\n"
                "@pytest.mark.layer_unit\n"
                "@pytest.mark.fast\n"
                "@pytest.mark.domain_architecture\n"
                "def test_boom():\n"
                "    raise AssertionError('Authorization: Bearer secret-exc-999 Cookie: sid=cookie-exc-888')\n",
                results_dir=results_dir,
            )
            self.assertNotEqual(proc.returncode, 0)
            failures_root = results_dir / "failures"
            self.assertTrue(failures_root.is_dir(), proc.stdout + proc.stderr)
            failure_files = list(failures_root.rglob("failure.txt"))
            self.assertEqual(len(failure_files), 1)
            body = failure_files[0].read_text(encoding="utf-8")
            self.assertNotIn("secret-exc-999", body)
            self.assertNotIn("cookie-exc-888", body)
            self.assertIn("***", body)

    def test_timed_out_pytest_run_persists_failure_txt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="towaflow-diag-timeout-") as tmp:
            results_dir = Path(tmp) / "results"
            proc = _run_pytest_on_temp_file(
                "import time\n"
                "import pytest\n"
                "@pytest.mark.layer_unit\n"
                "@pytest.mark.fast\n"
                "@pytest.mark.domain_architecture\n"
                "def test_hang():\n"
                "    time.sleep(5)\n",
                results_dir=results_dir,
                extra_args=("--timeout=1",),
            )
            self.assertNotEqual(proc.returncode, 0)
            failure_files = list((results_dir / "failures").rglob("failure.txt"))
            self.assertEqual(len(failure_files), 1, proc.stdout + proc.stderr)
            self.assertIn("Timeout", failure_files[0].read_text(encoding="utf-8"))

    def test_failure_dir_for_returns_none_when_env_unset(self) -> None:
        prev = os.environ.pop("TOWAFLOW_TEST_RESULTS_DIR", None)
        try:
            self.assertIsNone(failure_dir_for("tests/unit/test_x.py::test_y"))
        finally:
            if prev is not None:
                os.environ["TOWAFLOW_TEST_RESULTS_DIR"] = prev

    def test_skipped_unittest_case_emits_zero_failure_artifacts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="towaflow-diag-skip-") as tmp:
            results_dir = Path(tmp) / "results"
            proc = _run_pytest_on_temp_file(
                "import unittest\n"
                "import pytest\n"
                "from tests.support.diagnostics import unittest_case_failed\n\n"
                "@pytest.mark.layer_unit\n"
                "@pytest.mark.fast\n"
                "@pytest.mark.domain_architecture\n"
                "class SkippedSample(unittest.TestCase):\n"
                "    def setUp(self):\n"
                "        self.addCleanup(self._verify_not_failed)\n"
                "    def _verify_not_failed(self):\n"
                "        assert not unittest_case_failed(self)\n"
                "    def test_skip(self):\n"
                "        self.skipTest('intentional skip')\n",
                results_dir=results_dir,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse((results_dir / "failures").exists())
