"""Real-Chromium contract tests for failure-only browser diagnostics."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import pytest

from tests.support.diagnostics import ALLOWED_TRACE_TEXT_EXTENSIONS
from tests.support.env.daemon import requires_linux
from tests.support.levels import deep

pytestmark = pytest.mark.domain_architecture

REPO_ROOT = Path(__file__).resolve().parents[3]


def _run_browser_pytest(test_source: str, *, results_dir: Path) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="towaflow-browser-diag-") as tmp:
        test_file = Path(tmp) / "test_browser_diag_sample.py"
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
                str(test_file),
            ],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )


@deep
@requires_linux
class BrowserFailureDiagnosticsContractTests(unittest.TestCase):
    def test_passing_browser_case_persists_zero_diagnostic_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="towaflow-bdiag-pass-") as tmp:
            results_dir = Path(tmp) / "results"
            proc = _run_browser_pytest(
                "import pytest\n"
                "from tests.support.env.browser import BrowserCase\n\n"
                "@pytest.mark.layer_frontend\n"
                "@pytest.mark.deep\n"
                "@pytest.mark.domain_architecture\n"
                "class PassingSample(BrowserCase):\n"
                "    def test_open_shell(self):\n"
                "        self.open()\n"
                "        self.page.get_by_test_id('app-shell').wait_for()\n",
                results_dir=results_dir,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse((results_dir / "failures").exists())

    def test_failing_browser_case_persists_redacted_console_trace_screenshot_and_logs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="towaflow-bdiag-fail-") as tmp:
            results_dir = Path(tmp) / "results"
            secrets_record = Path(tmp) / "recorded_secrets.json"
            proc = _run_browser_pytest(
                "import json\n"
                "from pathlib import Path\n"
                "import pytest\n"
                "from tests.support.env.browser import BrowserCase\n\n"
                "@pytest.mark.layer_frontend\n"
                "@pytest.mark.deep\n"
                "@pytest.mark.domain_architecture\n"
                "class FailingSample(BrowserCase):\n"
                "    def test_fail_with_secret(self):\n"
                "        self.open(via_token=True)\n"
                "        token = self.app.daemon.token\n"
                "        cookies = [c['value'] for c in self.context.cookies() if c.get('value')]\n"
                f"        Path({str(secrets_record)!r}).write_text(\n"
                "            json.dumps({'token': token, 'cookies': cookies}), encoding='utf-8'\n"
                "        )\n"
                "        self.page.evaluate(\n"
                "            '(t) => console.log(\"Authorization: Bearer browser-secret-777 "
                "Cookie: sid=cookie-secret-666 token=\" + t)',\n"
                "            token,\n"
                "        )\n"
                "        raise AssertionError('forced browser failure with Bearer exc-secret-888 ' + token)\n",
                results_dir=results_dir,
            )
            self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            failures_root = results_dir / "failures"
            self.assertTrue(failures_root.is_dir(), proc.stdout + proc.stderr)

            subdirs = [p for p in failures_root.iterdir() if p.is_dir()]
            self.assertEqual(len(subdirs), 1, subdirs)
            bundle = subdirs[0]

            expected_files = {"console.log", "browser-trace.zip", "daemon.log", "failure.txt"}
            actual_files = {p.name for p in bundle.iterdir() if p.is_file()}
            self.assertEqual(actual_files, expected_files)
            self.assertFalse((bundle / "screenshot.png").exists())
            for expected in expected_files:
                self.assertGreater((bundle / expected).stat().st_size, 0, f"empty {expected}")

            self.assertTrue(zipfile.is_zipfile(bundle / "browser-trace.zip"))

            recorded = json.loads(secrets_record.read_text(encoding="utf-8"))
            runtime_token = recorded["token"]
            cookie_values = recorded["cookies"]
            self.assertGreaterEqual(len(runtime_token), 6)
            self.assertGreaterEqual(len(cookie_values), 1)

            forbidden_secrets = {
                runtime_token,
                quote(runtime_token, safe=""),
                "browser-secret-777",
                "cookie-secret-666",
                "exc-secret-888",
            }
            for cookie_val in cookie_values:
                forbidden_secrets.add(cookie_val)
                forbidden_secrets.add(quote(cookie_val, safe=""))

            console_text = (bundle / "console.log").read_text(encoding="utf-8")
            failure_text = (bundle / "failure.txt").read_text(encoding="utf-8")
            daemon_text = (bundle / "daemon.log").read_text(encoding="utf-8")

            for secret in forbidden_secrets:
                self.assertNotIn(secret, console_text)
                self.assertNotIn(secret, failure_text)
                self.assertNotIn(secret, daemon_text)
            self.assertIn("***", console_text)
            self.assertIn("***", failure_text)

            # Verify every entry inside browser-trace.zip: allowlisted text extensions only, no directories,
            # no screencast paths, non-empty, UTF-8 decodable, and zero leaked secrets across all entries.
            with zipfile.ZipFile(bundle / "browser-trace.zip", "r") as zf:
                names = set(zf.namelist())
                self.assertIn("trace.trace", names)
                self.assertIn("trace.network", names)
                for info in zf.infolist():
                    self.assertFalse(info.is_dir(), f"unexpected directory entry: {info.filename}")
                    entry_path = PurePosixPath(info.filename.replace("\\", "/"))
                    self.assertFalse(
                        any(part.lower() == "screencast" for part in entry_path.parts),
                        f"unexpected screencast entry in browser-trace.zip: {info.filename}",
                    )
                    self.assertIn(
                        entry_path.suffix.lower(),
                        ALLOWED_TRACE_TEXT_EXTENSIONS,
                        f"disallowed extension in browser-trace.zip: {info.filename}",
                    )
                    raw_bytes = zf.read(info.filename)
                    self.assertGreater(len(raw_bytes), 0, f"empty entry {info.filename}")
                    entry_text = raw_bytes.decode("utf-8")
                    for secret in forbidden_secrets:
                        self.assertNotIn(
                            secret,
                            entry_text,
                            f"secret leaked inside browser-trace.zip entry {info.filename}",
                        )
