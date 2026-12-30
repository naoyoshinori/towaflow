"""Contract tests for Phase 3-A structured test reporting, blocked model, redaction, and concurrency-safe retention."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from tests.support.reporting import (
    build_summary_payload,
    evaluate_capabilities,
    finalize_run_dir,
    generate_run_id,
    parse_junit_xml,
    prepare_run_dir,
    prune_old_runs,
    render_durations_report,
    resolve_blocked_decision,
    sanitize_extra_args,
    update_latest_pointer,
)
from tests.support.waiters.polling import wait_until

pytestmark = pytest.mark.domain_architecture

REPO_ROOT = Path(__file__).resolve().parents[2]


class DeduplicatedBlockedAndTruthTableTests(unittest.TestCase):
    def test_blocked_total_deduplicates_tests_missing_multiple_capabilities(self) -> None:
        plan_data = {
            "selected": 5,
            "deselected": 10,
            "domain_unclassified_count": 5,
            "required_capabilities": {
                "requires_chromium": 3,
                "requires_network_loopback": 1,
                "requires_node": 0,
                "requires_subprocess": 4,
            },
            # 3 frontend tests require BOTH chromium & subprocess; 1 e2e test requires subprocess; 1 needs loopback
            "capability_sets": [
                {"caps": ["requires_chromium", "requires_subprocess"], "count": 3},
                {"caps": ["requires_subprocess"], "count": 1},
                {"caps": ["requires_network_loopback"], "count": 1},
            ],
        }
        availability = {
            "requires_chromium": False,
            "requires_subprocess": False,
            "requires_network_loopback": True,
            "requires_node": True,
        }

        caps, py_blocked, js_blocked, missing_py = evaluate_capabilities(
            plan_data, js_count=2, availability=availability
        )
        # Per-capability counts reflect each capability individually (3 and 4)
        self.assertEqual(caps["requires_chromium"]["blocked_count"], 3)
        self.assertEqual(caps["requires_subprocess"]["blocked_count"], 4)
        self.assertEqual(caps["requires_network_loopback"]["blocked_count"], 0)
        self.assertEqual(caps["requires_node"]["selected_count"], 2)
        self.assertEqual(caps["requires_node"]["blocked_count"], 0)
        # Deduplicated total blocked is 4 (3 + 1), NOT 3 + 4 = 7
        self.assertEqual(py_blocked, 4)
        self.assertEqual(js_blocked, 0)
        self.assertEqual(missing_py, ["requires_chromium", "requires_subprocess"])

    def test_blocked_exit_code_truth_table(self) -> None:
        # 1. Zero selected -> exit 5
        zero = resolve_blocked_decision(
            total_selected=0,
            python_selected=0,
            python_blocked=0,
            js_selected=0,
            js_blocked=0,
            strict=False,
            allow_blocked=False,
            missing_python_caps=[],
        )
        self.assertEqual((zero["action"], zero["exit_code"]), ("zero_tests", 5))

        # 2. Missing Node for JS -> always exit 1, even with --allow-blocked
        for strict, allow in ((True, False), (False, False), (False, True)):
            with self.subTest(case="js_blocked", strict=strict, allow=allow):
                res = resolve_blocked_decision(
                    total_selected=2,
                    python_selected=0,
                    python_blocked=0,
                    js_selected=2,
                    js_blocked=2,
                    strict=strict,
                    allow_blocked=allow,
                    missing_python_caps=[],
                )
                self.assertEqual((res["action"], res["exit_code"]), ("fail_blocked", 1))

        # 3. Missing Chromium -> exit 1 under --strict and default; excluded + exit 0 under --allow-blocked
        strict_res = resolve_blocked_decision(
            total_selected=10,
            python_selected=10,
            python_blocked=4,
            js_selected=0,
            js_blocked=0,
            strict=True,
            allow_blocked=False,
            missing_python_caps=["requires_chromium"],
        )
        self.assertEqual((strict_res["action"], strict_res["exit_code"]), ("fail_blocked", 1))

        default_res = resolve_blocked_decision(
            total_selected=10,
            python_selected=10,
            python_blocked=4,
            js_selected=0,
            js_blocked=0,
            strict=False,
            allow_blocked=False,
            missing_python_caps=["requires_chromium"],
        )
        self.assertEqual((default_res["action"], default_res["exit_code"]), ("fail_blocked", 1))

        allow_res = resolve_blocked_decision(
            total_selected=10,
            python_selected=10,
            python_blocked=4,
            js_selected=0,
            js_blocked=0,
            strict=False,
            allow_blocked=True,
            missing_python_caps=["requires_chromium"],
        )
        self.assertEqual(allow_res["action"], "run_excluding_blocked")
        self.assertEqual(allow_res["exit_code"], 0)
        self.assertEqual(allow_res["exclude_python_caps"], ["requires_chromium"])
        self.assertTrue(allow_res["run_python_after_block"])

        # 4. All Python tests blocked under --allow-blocked -> skip pytest, exit 0
        all_blocked = resolve_blocked_decision(
            total_selected=4,
            python_selected=4,
            python_blocked=4,
            js_selected=0,
            js_blocked=0,
            strict=False,
            allow_blocked=True,
            missing_python_caps=["requires_chromium"],
        )
        self.assertEqual(all_blocked["action"], "run_excluding_blocked")
        self.assertFalse(all_blocked["run_python_after_block"])


class SummarySanitizationAndConcurrencyTests(unittest.TestCase):
    def test_sanitize_extra_args_uses_allowlist_and_redacts_secrets(self) -> None:
        raw = [
            "-v",
            "-k",
            "auth and Authorization: Bearer supersecret123",
            "--maxfail=2",
            "tests/unit/test_auth.py::TestAuth",
            "--api-token=rawsecret",
            "/etc/shadow",
            "--unknown-flag",
        ]
        sanitized = sanitize_extra_args(raw)
        self.assertEqual(sanitized[0], "-v")
        self.assertEqual(sanitized[1], "-k")
        self.assertNotIn("supersecret123", sanitized[2])
        self.assertEqual(sanitized[3], "--maxfail=2")
        self.assertEqual(sanitized[4], "tests/unit/test_auth.py::TestAuth")
        self.assertEqual(sanitized[5], "[REDACTED]")
        self.assertEqual(sanitized[6], "[REDACTED]")
        self.assertEqual(sanitized[7], "[REDACTED]")

    def test_summary_payload_schema_and_redaction(self) -> None:
        payload = build_summary_payload(
            run_id="20261218T000000Z-123-abcdef",
            started_at="2026-12-18T00:00:00Z",
            duration_sec=1.2345,
            exit_code=0,
            python_exit_code=0,
            js_exit_code=0,
            profile="quick",
            layers=["docs", "js"],
            domains=[],
            without_e2e=False,
            extra_args=["-k", "token=verysecretvalue", "--custom-secret=abc"],
            marker_expression="(quick)",
            effective_marker_expression="(quick)",
            shard_spec="1/3",
            domain_unclassified_count=2,
            python_workers="auto",
            browser_workers="2",
            timeout_sec=60,
            capabilities={
                "requires_node": {"available": True, "required": True, "selected_count": 2, "blocked_count": 0}
            },
            python_counts={
                "selected": 2,
                "executed": 2,
                "passed": 2,
                "failed": 0,
                "skipped": 0,
                "blocked": 0,
                "deselected": 100,
                "timed_out": 0,
            },
            js_counts={
                "selected": 2,
                "executed": 14,
                "passed": 14,
                "failed": 0,
                "skipped": 0,
                "blocked": 0,
                "deselected": 0,
                "timed_out": 0,
            },
            node_version="v20.11.0",
        )
        serialized = json.dumps(payload)
        self.assertNotIn("verysecretvalue", serialized)
        self.assertNotIn("--custom-secret", serialized)
        self.assertEqual(payload["shard"], {"index": 1, "total": 3})
        self.assertEqual(payload["runtime_exit_codes"], {"python": 0, "js": 0})
        self.assertEqual(payload["counts"]["total"]["passed"], 16)
        self.assertEqual(payload["counts"]["total"]["executed"], 16)
        self.assertEqual(payload["node_version"], "v20.11.0")

    def test_concurrency_safe_run_ids_atomic_latest_and_active_pruning_guard(self) -> None:
        ids = {generate_run_id() for _ in range(25)}
        self.assertEqual(len(ids), 25)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            # Create 4 older completed runs
            for idx in range(4):
                rd = prepare_run_dir(root, run_id=f"20261218T00000{idx}Z-100-aaa{idx}")
                finalize_run_dir(root, rd, keep=10)

            # Create 1 active in-progress run (with our live PID) that is older lexicographically
            active = prepare_run_dir(root, run_id="20261217T000000Z-active-111111")
            # Create 1 stale in-progress run with a dead PID
            stale = root / "20261216T000000Z-stale-222222"
            stale.mkdir()
            (stale / ".in_progress").write_text("999999\n", encoding="utf-8")

            newest = prepare_run_dir(root, run_id="20261218T000009Z-100-zzzzzz")
            removed = finalize_run_dir(root, newest, keep=2)

            # Active run MUST NOT be pruned even though it is older than keep=2
            self.assertTrue(active.exists())
            # Stale dead-PID run and older completed runs beyond keep=2 MUST be pruned
            self.assertFalse(stale.exists())
            self.assertIn("20261216T000000Z-stale-222222", removed)
            self.assertTrue(newest.exists())
            self.assertTrue((root / "20261218T000003Z-100-aaa3").exists())
            self.assertFalse((root / "20261218T000000Z-100-aaa0").exists())

            # Latest symlink atomically points to newest
            latest = root / "latest"
            self.assertTrue(latest.is_symlink())
            self.assertEqual(os.readlink(latest), newest.name)

            # Another atomic swap works cleanly
            update_latest_pointer(root, active)
            self.assertEqual(os.readlink(latest), active.name)

            # Prune again directly with keep=1
            prune_old_runs(root, keep=1, protect=newest)
            self.assertTrue(active.exists())
            self.assertTrue(newest.exists())

    def test_prepare_run_dir_never_overwrites_existing_empty_or_active_dir_and_retries_staging_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)

            # 1. Existing empty directory with same run_id must NOT be replaced
            empty_existing = root / "20261218T000000Z-empty-111111"
            empty_existing.mkdir()
            empty_inode_before = empty_existing.stat().st_ino
            with self.assertRaises(FileExistsError):
                prepare_run_dir(root, run_id=empty_existing.name)
            self.assertTrue(empty_existing.is_dir())
            self.assertEqual(empty_existing.stat().st_ino, empty_inode_before)
            self.assertFalse((empty_existing / ".in_progress").exists())

            # 2. Existing active run directory with same run_id must preserve its .in_progress marker
            active_existing = prepare_run_dir(root, run_id="20261218T000001Z-active-222222", owner_pid=424242)
            with self.assertRaises(FileExistsError):
                prepare_run_dir(root, run_id=active_existing.name, owner_pid=999999)
            self.assertEqual((active_existing / ".in_progress").read_text(encoding="utf-8").strip(), "424242")

            # 3. Staging directory name collision retries cleanly and succeeds
            target_id = "20261218T000002Z-retry-333333"
            (root / f".staging-{target_id}-aaaaaa").mkdir()
            with mock.patch("tests.support.reporting.secrets.token_hex", side_effect=["aaaaaa", "bbbbbb"]):
                created = prepare_run_dir(root, run_id=target_id)
            self.assertEqual(created, root / target_id)
            self.assertTrue((created / ".in_progress").exists())

    def test_finalize_run_dir_holds_single_results_lock_across_unlink_latest_and_prune(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            older = prepare_run_dir(root, run_id="20261218T000000Z-older-111111")
            finalize_run_dir(root, older, keep=5)
            target = prepare_run_dir(root, run_id="20261218T000001Z-target-222222")

            events: list[str] = []
            from tests.support import reporting as reporting_mod

            orig_lock = reporting_mod._results_lock
            orig_update = reporting_mod.update_latest_pointer
            orig_prune_locked = reporting_mod._prune_old_runs_locked

            import contextlib

            @contextlib.contextmanager
            def traced_lock(path: Path):
                events.append("lock_enter")
                with orig_lock(path):
                    try:
                        yield
                    finally:
                        events.append("lock_exit")

            def traced_update(r: Path, d: Path) -> None:
                self.assertFalse((d / ".in_progress").exists())
                events.append("update_latest")
                orig_update(r, d)

            def traced_prune(r: Path, *, keep: int, protect: Path | None) -> list[str]:
                events.append("prune_locked")
                return orig_prune_locked(r, keep=keep, protect=protect)

            with (
                mock.patch.object(reporting_mod, "_results_lock", side_effect=traced_lock),
                mock.patch.object(reporting_mod, "update_latest_pointer", side_effect=traced_update),
                mock.patch.object(reporting_mod, "_prune_old_runs_locked", side_effect=traced_prune),
            ):
                removed = finalize_run_dir(root, target, keep=1)

            self.assertEqual(events, ["lock_enter", "update_latest", "prune_locked", "lock_exit"])
            self.assertEqual(removed, [older.name])
            self.assertEqual(os.readlink(root / "latest"), target.name)

    def test_junit_parsing_detects_timeout_and_renders_durations(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            junit = Path(tmpdir) / "junit-python.xml"
            junit.write_text(
                '<?xml version="1.0" encoding="utf-8"?>'
                "<testsuites><testsuite>"
                '<testcase classname="tests.unit.test_alpha.AlphaTests" name="test_fast" time="0.125" />'
                '<testcase classname="tests.e2e.test_daemon_flows.FlowTests" name="test_slow" time="3.500">'
                '<failure message="Failed: Timeout &gt;1.0s">pytest-timeout</failure>'
                "</testcase>"
                '<testcase classname="tests.docs.test_links.DocTests" name="test_skip" time="0.001">'
                "<skipped />"
                "</testcase>"
                "</testsuite></testsuites>",
                encoding="utf-8",
            )
            counts, entries = parse_junit_xml(junit, runtime="python")
            self.assertEqual(counts, {"executed": 2, "passed": 1, "failed": 0, "skipped": 1, "timed_out": 1})
            report = render_durations_report(entries)
            self.assertIn("3.500s  [layer_e2e]", report)
            self.assertIn("0.125s  [layer_unit]", report)
            self.assertIn("layer_e2e", report)
            self.assertIn("layer_unit", report)


class EndToEndReportingContractTests(unittest.TestCase):
    def _run_test_sh(self, *args: str, env_overrides: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env.pop("BASH_ENV", None)
        env["PYTHON"] = sys.executable
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            ["bash", str(REPO_ROOT / "tools/test.sh"), *args],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_plan_never_creates_or_mutates_test_results_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            results_root = Path(tmpdir) / "results"
            proc = self._run_test_sh(
                "--plan",
                "--profile",
                "quick",
                env_overrides={"TOWAFLOW_TEST_RESULTS_ROOT": str(results_root)},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(results_root.exists(), "--plan must not create .test-results/")

    def test_quick_execution_writes_summary_junit_durations_and_latest(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            results_root = Path(tmpdir) / "results"
            # Scope to representative quick layer_docs + layer_unit files with -n 0 so this
            # reporting contract test does not spawn nested xdist workers or re-collect all 1500+ tests.
            proc = self._run_test_sh(
                "--profile",
                "quick",
                "--strict",
                "--",
                "-n",
                "0",
                "tests/docs/test_links_and_terminology.py",
                "tests/unit/test_frontend_selector_policy.py",
                env_overrides={"TOWAFLOW_TEST_RESULTS_ROOT": str(results_root)},
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            latest = results_root / "latest"
            self.assertTrue(latest.is_symlink())
            run_dir = latest.resolve()
            self.assertTrue((run_dir / "summary.json").is_file())
            self.assertTrue((run_dir / "junit-python.xml").is_file())
            self.assertTrue((run_dir / "junit-js.xml").is_file())
            self.assertTrue((run_dir / "durations.txt").is_file())
            self.assertFalse((run_dir / ".in_progress").exists())

            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["exit_code"], 0)
            self.assertEqual(summary["runtime_exit_codes"], {"python": 0, "js": 0})
            self.assertEqual(summary["profile"], "quick")
            self.assertGreater(summary["counts"]["python"]["passed"], 2)
            self.assertEqual(summary["counts"]["python"]["passed"], summary["counts"]["python"]["selected"])
            self.assertEqual(summary["counts"]["python"]["failed"], 0)
            js_files = len(list((REPO_ROOT / "tests" / "js").glob("*.test.mjs")))
            self.assertGreaterEqual(summary["counts"]["js"]["passed"], js_files)
            self.assertEqual(summary["counts"]["js"]["failed"], 0)
            self.assertEqual(summary["counts"]["js"]["passed"], summary["counts"]["js"]["executed"])
            self.assertEqual(summary["counts"]["total"]["blocked"], 0)

            durations = (run_dir / "durations.txt").read_text(encoding="utf-8")
            self.assertIn("layer_docs", durations)
            self.assertIn("layer_unit", durations)
            self.assertIn("layer_js", durations)

    def test_ci_workflow_uploads_unique_reports_and_failure_diagnostics(self) -> None:
        ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        for expected in (
            "test-reports-fast-py${{ matrix.python-version }}",
            "test-failures-fast-py${{ matrix.python-version }}",
            "test-reports-deep-backend-py${{ matrix.python-version }}",
            "test-failures-deep-backend-py${{ matrix.python-version }}",
            "test-reports-daemon-py${{ matrix.python-version }}",
            "test-failures-daemon-py${{ matrix.python-version }}",
            "test-reports-browser-shard-${{ matrix.shard }}",
            "test-failures-browser-shard-${{ matrix.shard }}",
            ".test-results/latest/summary.json",
            ".test-results/latest/junit-*.xml",
            ".test-results/latest/durations.txt",
            ".test-results/latest/failures/",
        ):
            self.assertIn(expected, ci_text)

    def _assert_missing_chromium_blocked_mode(
        self,
        extra_flags: tuple[str, ...],
        expected_rc: int,
        *,
        expect_excluded: bool = False,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            results_root = Path(tmpdir) / "results"
            base_env = {
                "TOWAFLOW_TEST_RESULTS_ROOT": str(results_root),
                "PLAYWRIGHT_BROWSERS_PATH": str(Path(tmpdir) / "no-browsers"),
            }
            proc = self._run_test_sh(
                "--profile",
                "deep",
                "--layer",
                "frontend",
                "--shard",
                "1/3",
                *extra_flags,
                env_overrides=base_env,
            )
            self.assertEqual(proc.returncode, expected_rc, proc.stderr + proc.stdout)
            summary = json.loads((results_root / "latest" / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["exit_code"], expected_rc)
            self.assertFalse(summary["capabilities"]["requires_chromium"]["available"])
            self.assertGreater(summary["counts"]["python"]["selected"], 0)
            self.assertEqual(
                summary["counts"]["python"]["blocked"],
                summary["counts"]["python"]["selected"],
            )
            self.assertEqual(summary["counts"]["python"]["executed"], 0)
            if expect_excluded:
                self.assertIn("not requires_chromium", summary["effective_marker_expression"])

    def test_missing_chromium_blocked_default_mode_exits_1(self) -> None:
        self._assert_missing_chromium_blocked_mode((), 1)

    def test_missing_chromium_blocked_strict_mode_exits_1(self) -> None:
        self._assert_missing_chromium_blocked_mode(("--strict",), 1)

    def test_missing_chromium_blocked_allow_blocked_mode_exits_0(self) -> None:
        self._assert_missing_chromium_blocked_mode(("--allow-blocked",), 0, expect_excluded=True)

    def test_user_junitxml_override_is_rejected_with_exit_2_without_creating_results(self) -> None:
        for extra_args in (
            ("--", "--junitxml=/tmp/custom.xml"),
            ("--", "--junitxml", "/tmp/custom.xml"),
            ("--", "--junit-xml=/tmp/custom.xml"),
        ):
            with self.subTest(extra_args=extra_args), tempfile.TemporaryDirectory() as tmpdir:
                results_root = Path(tmpdir) / "results"
                proc = self._run_test_sh(
                    "--profile",
                    "quick",
                    *extra_args,
                    env_overrides={"TOWAFLOW_TEST_RESULTS_ROOT": str(results_root)},
                )
                self.assertEqual(proc.returncode, 2, proc.stderr + proc.stdout)
                self.assertIn("--junitxml", proc.stderr)
                self.assertFalse(results_root.exists())

    def test_concurrent_prepare_and_prune_processes_never_delete_active_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            stop_file = root / ".stop_pruner"
            passes_file = root / ".prune_passes"
            pruner_code = (
                "import os, pathlib, sys, time\n"
                "from tests.support.reporting import prune_old_runs\n"
                f"root = pathlib.Path({str(root)!r})\n"
                f"stop = pathlib.Path({str(stop_file)!r})\n"
                f"passes = pathlib.Path({str(passes_file)!r})\n"
                "count = 0\n"
                "while not stop.exists():\n"
                "    prune_old_runs(root, keep=1)\n"
                "    count += 1\n"
                "    tmp = passes.with_suffix('.tmp')\n"
                "    tmp.write_text(str(count), encoding='utf-8')\n"
                "    os.replace(tmp, passes)\n"
                "    time.sleep(0.002)\n"
            )
            env = {**os.environ, "PYTHONPATH": f"{REPO_ROOT / 'src'}{os.pathsep}{REPO_ROOT}"}
            pruner = subprocess.Popen([sys.executable, "-c", pruner_code], cwd=REPO_ROOT, env=env)
            created: list[Path] = []
            try:
                for _ in range(30):
                    rd = prepare_run_dir(root)
                    created.append(rd)
                    self.assertTrue(rd.exists(), f"Active run {rd.name} was deleted during concurrent prune")
                    self.assertTrue((rd / ".in_progress").exists())
                baseline = int(passes_file.read_text(encoding="utf-8")) if passes_file.exists() else 0
                wait_until(
                    lambda: passes_file.exists() and int(passes_file.read_text(encoding="utf-8")) > baseline,
                    "concurrent pruner to complete a post-creation pass",
                    timeout=5.0,
                    every=0.01,
                )
                for rd in created:
                    self.assertTrue(rd.exists(), f"Active run {rd.name} was pruned while still in progress")
            finally:
                stop_file.write_text("1", encoding="utf-8")
                pruner.wait(timeout=10)
            self.assertEqual(pruner.returncode, 0)

    def test_sigterm_leaves_in_progress_marker_and_next_prune_removes_stale_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            results_root = Path(tmpdir) / "results"
            js_dir = Path(tmpdir) / "js"
            js_dir.mkdir()
            (js_dir / "slow.test.mjs").write_text(
                'import test from "node:test";\n'
                'test("sleep for sigterm", (t) => new Promise((resolve) => {\n'
                "  if (t.signal?.aborted) {\n"
                "    resolve();\n"
                "    return;\n"
                "  }\n"
                "  const timer = setTimeout(resolve, 30000);\n"
                '  process.once("SIGTERM", () => {\n'
                "    clearTimeout(timer);\n"
                "    process.exit(143);\n"
                "  });\n"
                '  t.signal?.addEventListener("abort", () => {\n'
                "    clearTimeout(timer);\n"
                "    resolve();\n"
                "  }, { once: true });\n"
                "}));\n",
                encoding="utf-8",
            )
            env = dict(os.environ)
            env.pop("BASH_ENV", None)
            env["PYTHON"] = sys.executable
            env["TOWAFLOW_TEST_RESULTS_ROOT"] = str(results_root)
            env["TOWAFLOW_JS_TEST_DIR"] = str(js_dir)
            proc = subprocess.Popen(
                ["bash", str(REPO_ROOT / "tools/test.sh"), "--layer", "js"],
                cwd=REPO_ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            interrupted_dir: Path | None = None
            try:

                def _find_in_progress() -> Path | None:
                    if not results_root.exists():
                        return None
                    dirs = [p for p in results_root.iterdir() if p.is_dir() and not p.name.startswith(".")]
                    if dirs and (dirs[0] / ".in_progress").exists():
                        return dirs[0]
                    return None

                interrupted_dir = wait_until(
                    _find_in_progress,
                    ".in_progress run dir to appear before SIGTERM",
                    timeout=10.0,
                    every=0.05,
                )
                recorded_pid = int((interrupted_dir / ".in_progress").read_text(encoding="utf-8").strip())
                self.assertEqual(recorded_pid, proc.pid)

                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=10)
            finally:
                import contextlib

                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                if proc.poll() is None:
                    proc.wait(timeout=5)
                if proc.stdout is not None:
                    proc.stdout.close()
                if proc.stderr is not None:
                    proc.stderr.close()

            assert interrupted_dir is not None
            self.assertTrue((interrupted_dir / ".in_progress").exists(), "SIGTERM must leave .in_progress intact")
            self.assertFalse((interrupted_dir / "summary.json").exists())

            removed = prune_old_runs(results_root, keep=5)
            self.assertIn(interrupted_dir.name, removed)
            self.assertFalse(interrupted_dir.exists())
