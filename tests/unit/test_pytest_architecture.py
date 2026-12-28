"""Unit tests for pytest classification, marker exclusivity, sharding, native JS tests, and test.sh CLI."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath

import pytest

from tests.conftest import TIER_TIMEOUT_SEC, classify_path, effective_timeout_sec, validate_classification
from tests.support.levels import deep
from tests.support.sharding import assign_shards, parse_shard, raw_hash_shard, select_shard_scopes

pytestmark = pytest.mark.domain_architecture

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.quick
class ClassificationAndMarkerExclusivityTests(unittest.TestCase):
    def test_directory_defaults_match_specification(self) -> None:
        self.assertEqual(classify_path(PurePosixPath("tests/unit/test_auth.py")), ("layer_unit", "fast", ()))
        self.assertEqual(classify_path(PurePosixPath("tests/docs/test_links.py")), ("layer_docs", "quick", ()))
        self.assertEqual(
            classify_path(PurePosixPath("tests/scenarios/backend/test_tasks.py")),
            ("layer_backend", "fast", ()),
        )
        self.assertEqual(
            classify_path(PurePosixPath("tests/scenarios/frontend/test_chat_ui.py")),
            ("layer_frontend", "deep", ("requires_chromium", "requires_subprocess")),
        )
        self.assertEqual(
            classify_path(PurePosixPath("tests/e2e/test_daemon_flows.py")),
            ("layer_e2e", "deep", ("requires_subprocess",)),
        )

    def test_valid_single_layer_and_tier_passes(self) -> None:
        layer, tier = validate_classification("tests/unit/test_x.py::test_ok", {"layer_unit", "fast", "domain_work"})
        self.assertEqual((layer, tier), ("layer_unit", "fast"))

    def test_valid_multiple_domains_pass(self) -> None:
        layer, tier = validate_classification(
            "tests/unit/test_x.py::test_multi_domain",
            {"layer_unit", "fast", "domain_work", "domain_conversation"},
        )
        self.assertEqual((layer, tier), ("layer_unit", "fast"))

    def test_missing_or_conflicting_layer_raises_usage_error(self) -> None:
        with self.assertRaisesRegex(pytest.UsageError, r"layer_\*"):
            validate_classification("tests/unit/test_x.py::test_no_layer", {"fast", "domain_work"})
        with self.assertRaisesRegex(pytest.UsageError, r"layer_\*"):
            validate_classification(
                "tests/unit/test_x.py::test_two_layers", {"layer_unit", "layer_backend", "fast", "domain_work"}
            )

    def test_missing_or_conflicting_tier_raises_usage_error(self) -> None:
        with self.assertRaisesRegex(pytest.UsageError, r"tier marker"):
            validate_classification("tests/unit/test_x.py::test_no_tier", {"layer_unit", "domain_work"})
        with self.assertRaisesRegex(pytest.UsageError, r"tier marker"):
            validate_classification(
                "tests/unit/test_x.py::test_two_tiers", {"layer_unit", "quick", "deep", "domain_work"}
            )

    def test_missing_or_unknown_domain_raises_usage_error(self) -> None:
        with self.assertRaisesRegex(pytest.UsageError, r"tests/unit/test_x\.py::test_no_domain.*domain_\*"):
            validate_classification("tests/unit/test_x.py::test_no_domain", {"layer_unit", "fast"})
        with self.assertRaisesRegex(pytest.UsageError, r"tests/unit/test_x\.py::test_bad_domain.*domain_typo"):
            validate_classification("tests/unit/test_x.py::test_bad_domain", {"layer_unit", "fast", "domain_typo"})

    def test_tier_timeouts_and_env_override(self) -> None:
        self.assertEqual(TIER_TIMEOUT_SEC, {"quick": 60, "fast": 60, "deep": 180})
        self.assertEqual(effective_timeout_sec("fast", None), 60)
        self.assertEqual(effective_timeout_sec("deep", None), 180)
        self.assertEqual(effective_timeout_sec("fast", 90), 90)
        self.assertEqual(effective_timeout_sec("deep", 0), 0)

    def test_deep_decorator_bridges_to_pytest_marker_without_runtime_skip(self) -> None:
        @deep
        class SampleDeepCase(unittest.TestCase):
            def test_example(self) -> None:
                pass

        self.assertTrue(getattr(SampleDeepCase, "_towaflow_deep", False))
        self.assertFalse(getattr(SampleDeepCase, "__unittest_skip__", False))
        mark_names = {m.name for m in getattr(SampleDeepCase, "pytestmark", [])}
        self.assertIn("deep", mark_names)


@pytest.mark.quick
class ShardingTests(unittest.TestCase):
    def test_parse_shard_valid_and_invalid(self) -> None:
        self.assertEqual(parse_shard("1/3"), (1, 3))
        self.assertEqual(parse_shard("3/3"), (3, 3))
        for bad in ("", "0/3", "4/3", "1/0", "1", "a/b", "1/2/3"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_shard(bad)

    def test_shards_form_exact_partition_without_duplicates_or_omissions(self) -> None:
        scopes = [f"tests/scenarios/frontend/test_screen_{i:02d}.py" for i in range(20)]
        for total in (1, 2, 3, 4, 5):
            buckets = assign_shards(scopes, total)
            self.assertEqual(len(buckets), total)
            flattened = [s for bucket in buckets for s in bucket]
            self.assertEqual(len(flattened), len(scopes))
            self.assertEqual(set(flattened), set(scopes))
            self.assertTrue(all(len(bucket) >= 1 for bucket in buckets))

    def test_normal_hash_assignment_is_stable_when_unrelated_scope_added(self) -> None:
        by_shard: dict[int, list[str]] = {0: [], 1: [], 2: []}
        idx = 0
        while any(len(v) < 2 for v in by_shard.values()):
            candidate = f"tests/scenarios/frontend/test_stable_{idx:03d}.py"
            by_shard[raw_hash_shard(candidate, 3)].append(candidate)
            idx += 1

        base_scopes = [s for group in by_shard.values() for s in group]
        before = {
            scope: shard_idx for shard_idx, bucket in enumerate(assign_shards(base_scopes, 3)) for scope in bucket
        }

        added = f"tests/scenarios/frontend/test_stable_{idx + 50:03d}.py"
        after = {
            scope: shard_idx
            for shard_idx, bucket in enumerate(assign_shards([*base_scopes, added], 3))
            for scope in bucket
        }

        for scope, original_shard in before.items():
            self.assertEqual(after[scope], original_shard)

    def test_empty_shard_rebalancing_is_deterministic_and_explicit_exception_to_stability(self) -> None:
        colliding: list[str] = []
        idx = 0
        while len(colliding) < 3:
            candidate = f"tests/scenarios/frontend/test_collide_{idx:03d}.py"
            if raw_hash_shard(candidate, 3) == 2:
                colliding.append(candidate)
            idx += 1
        colliding.sort()
        a, b, c = colliding

        buckets = assign_shards(colliding, 3)
        self.assertEqual(buckets, [[c], [b], [a]])
        self.assertEqual(assign_shards(list(reversed(colliding)), 3), buckets)

        extra = ""
        while not extra:
            candidate = f"tests/scenarios/frontend/test_collide_{idx:03d}.py"
            if raw_hash_shard(candidate, 3) == 2 and candidate > c:
                extra = candidate
            idx += 1
        rebalanced = assign_shards([*colliding, extra], 3)
        self.assertEqual(rebalanced, [[extra], [c], [a, b]])
        self.assertEqual(select_shard_scopes([*colliding, extra], 1, 3), {extra})

    def test_duration_aware_lpt_assignment_balances_heavy_scopes(self) -> None:
        scopes = ["s_heavy_1", "s_heavy_2", "s_heavy_3", "s_light_1", "s_light_2", "s_light_3"]
        durations = {
            "s_heavy_1": 30.0,
            "s_heavy_2": 28.0,
            "s_heavy_3": 26.0,
            "s_light_1": 4.0,
            "s_light_2": 3.0,
            "s_light_3": 2.0,
        }
        buckets = assign_shards(scopes, 3, durations=durations)
        self.assertEqual(len(buckets), 3)
        shard_totals = [sum(durations[s] for s in bucket) for bucket in buckets]
        self.assertLessEqual(max(shard_totals) - min(shard_totals), 4.0)


class TestOrchestratorCliTests(unittest.TestCase):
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

    @staticmethod
    def _js_test_file_count() -> int:
        return len(list((REPO_ROOT / "tests" / "js").glob("*.test.mjs")))

    def test_plan_fast_reports_counts_unclassified_and_capabilities(self) -> None:
        js_files = self._js_test_file_count()
        self.assertGreater(js_files, 0)
        proc = self._run_test_sh("--plan", "--profile", "fast")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Profile:    fast", proc.stdout)
        self.assertIn("Pytest -m:  (quick or fast)", proc.stdout)
        self.assertIn(f"js:       {js_files}", proc.stdout)
        self.assertIn("domain_unclassified_count:", proc.stdout)
        self.assertIn("capability_blocked_count=", proc.stdout)

    def test_plan_layer_js_alone_excludes_python_and_selects_native_js(self) -> None:
        js_files = self._js_test_file_count()
        self.assertGreater(js_files, 0)
        for profile in ("quick", "fast", "deep"):
            with self.subTest(profile=profile):
                proc = self._run_test_sh("--plan", "--profile", profile, "--layer", "js")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertIn(f"Profile:    {profile}", proc.stdout)
                self.assertIn("Python runtime excluded", proc.stdout)
                self.assertIn("python:   0", proc.stdout)
                self.assertIn(f"js:       {js_files}", proc.stdout)
                self.assertIn(f"total:    {js_files}", proc.stdout)

    def test_layer_js_execution_passes_without_invoking_pytest(self) -> None:
        js_files = self._js_test_file_count()
        with tempfile.TemporaryDirectory() as tmpdir:
            guard_python = Path(tmpdir) / "python_no_pytest"
            guard_python.write_text(
                "#!/bin/sh\n"
                'for arg in "$@"; do\n'
                '  if [ "$arg" = "pytest" ]; then\n'
                '    echo "ERROR: pytest must not be invoked for --layer js" >&2\n'
                "    exit 99\n"
                "  fi\n"
                "done\n"
                f'exec "{sys.executable}" "$@"\n',
                encoding="utf-8",
            )
            guard_python.chmod(0o755)
            proc = self._run_test_sh("--layer", "js", env_overrides={"PYTHON": str(guard_python)})
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        match = re.search(r"pass (\d+)", proc.stdout)
        self.assertIsNotNone(match, proc.stdout)
        assert match is not None
        self.assertGreaterEqual(int(match.group(1)), js_files)
        self.assertIn("fail 0", proc.stdout)

    def test_layer_js_propagates_node_test_failure_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as js_dir:
            failing = Path(js_dir) / "failing.test.mjs"
            failing.write_text(
                'import test from "node:test";\n'
                'import assert from "node:assert/strict";\n'
                'test("intentional failure", () => { assert.equal(1, 2); });\n',
                encoding="utf-8",
            )
            proc = self._run_test_sh("--layer", "js", env_overrides={"TOWAFLOW_JS_TEST_DIR": js_dir})
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotEqual(proc.returncode, 5)

    def test_layer_js_exits_5_when_zero_js_files_found(self) -> None:
        with tempfile.TemporaryDirectory() as empty_js_dir:
            plan_proc = self._run_test_sh(
                "--plan", "--layer", "js", env_overrides={"TOWAFLOW_JS_TEST_DIR": empty_js_dir}
            )
            exec_proc = self._run_test_sh("--layer", "js", env_overrides={"TOWAFLOW_JS_TEST_DIR": empty_js_dir})
        self.assertEqual(plan_proc.returncode, 5)
        self.assertIn("js:       0", plan_proc.stdout)
        self.assertEqual(exec_proc.returncode, 5)
        self.assertIn("Selected 0 tests", exec_proc.stderr)

    def test_plan_zero_selected_domain_exits_5(self) -> None:
        proc = self._run_test_sh("--plan", "--layer", "docs", "--domain", "work")
        self.assertEqual(proc.returncode, 5)
        self.assertIn("python:   0", proc.stdout)
        self.assertIn("js:       0", proc.stdout)

    def test_plan_domain_work_selects_tests(self) -> None:
        work_proc = self._run_test_sh("--plan", "--domain", "work")
        self.assertEqual(work_proc.returncode, 0, work_proc.stderr)
        self.assertIn("domain_work", work_proc.stdout)
        self.assertNotIn("python:   0", work_proc.stdout)
        self.assertIn("domain_unclassified_count: 0", work_proc.stdout)

    def test_full_deep_plan_has_zero_unclassified(self) -> None:
        full_proc = self._run_test_sh("--plan", "--profile", "deep")
        self.assertEqual(full_proc.returncode, 0, full_proc.stderr)
        self.assertIn("domain_unclassified_count: 0", full_proc.stdout)

    def test_collection_rejects_missing_or_unknown_domain_before_filter_deselection(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(REPO_ROOT / "src") + os.pathsep + str(REPO_ROOT)

        with tempfile.TemporaryDirectory() as tmpdir:
            missing_file = Path(tmpdir) / "test_missing_domain.py"
            missing_file.write_text(
                "import pytest\n@pytest.mark.layer_unit\n@pytest.mark.fast\ndef test_unclassified():\n    pass\n",
                encoding="utf-8",
            )
            # Filter with -k that would deselect test_unclassified: tryfirst=True must still reject it first.
            missing_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "--collect-only",
                    "-c",
                    str(REPO_ROOT / "pyproject.toml"),
                    "--rootdir",
                    tmpdir,
                    "-p",
                    "tests.conftest",
                    "-m",
                    "domain_work",
                    "-k",
                    "nonexistent_selector_xyz",
                    str(missing_file),
                ],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(missing_proc.returncode, 0)
            combined_missing = missing_proc.stdout + missing_proc.stderr
            self.assertIn("test_missing_domain.py::test_unclassified", combined_missing)
            self.assertIn("domain_*", combined_missing)

            unknown_file = Path(tmpdir) / "test_unknown_domain.py"
            unknown_file.write_text(
                "import pytest\n"
                "pytestmark = [pytest.mark.layer_unit, pytest.mark.fast, pytest.mark.domain_typo]\n"
                "def test_bad_mark():\n"
                "    pass\n",
                encoding="utf-8",
            )
            unknown_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "--collect-only",
                    "-c",
                    str(REPO_ROOT / "pyproject.toml"),
                    "-p",
                    "tests.conftest",
                    str(unknown_file),
                ],
                cwd=REPO_ROOT,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(unknown_proc.returncode, 0)
            combined_unknown = unknown_proc.stdout + unknown_proc.stderr
            self.assertIn("domain_typo", combined_unknown)

    def test_without_e2e_conflicts_with_layer_e2e(self) -> None:
        proc = self._run_test_sh("--layer", "e2e", "--without-e2e")
        self.assertEqual(proc.returncode, 2)

    def test_extra_marker_intersects_with_profile_and_selects_daemon_setup(self) -> None:
        proc = self._run_test_sh("--plan", "--profile", "deep", "--layer", "backend", "--", "-m", "daemon_setup")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("(quick or fast or deep) and (layer_backend) and (daemon_setup)", proc.stdout)
        self.assertIn("python:   45", proc.stdout)

    def test_strict_and_allow_blocked_conflict_exits_2(self) -> None:
        proc = self._run_test_sh("--strict", "--allow-blocked")
        self.assertEqual(proc.returncode, 2)

    def test_strict_fails_when_node_is_too_old_or_missing_and_unit_does_not_require_node(self) -> None:
        with tempfile.TemporaryDirectory() as fake_bin:
            fake_node = Path(fake_bin) / "node"
            fake_node.write_text("#!/bin/sh\necho v20.0.0\n", encoding="utf-8")
            fake_node.chmod(0o755)
            old_node_path = f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"

            plan_js = self._run_test_sh("--plan", "--layer", "js", "--strict", env_overrides={"PATH": old_node_path})
            exec_js = self._run_test_sh("--layer", "js", "--strict", env_overrides={"PATH": old_node_path})
            plan_unit = self._run_test_sh(
                "--plan", "--layer", "unit", "--strict", env_overrides={"PATH": old_node_path}
            )

        self.assertEqual(plan_js.returncode, 1)
        self.assertIn("requires_node              missing", plan_js.stdout)
        self.assertIn(f"capability_blocked_count={self._js_test_file_count()}", plan_js.stdout)
        self.assertIn("--strict failed", plan_js.stderr)

        self.assertEqual(exec_js.returncode, 1)
        self.assertIn("Node.js (>= 22) is required", exec_js.stderr)

        self.assertEqual(plan_unit.returncode, 0, plan_unit.stderr)
        self.assertIn(
            "requires_node              missing   (not-required, tests=0, capability_blocked_count=0)", plan_unit.stdout
        )

        # Also verify missing node executable on PATH
        with tempfile.TemporaryDirectory() as no_node_bin:
            for cmd in ("bash", "dirname", "find", "mktemp", "rm", "sort"):
                resolved = shutil.which(cmd)
                if resolved:
                    (Path(no_node_bin) / cmd).symlink_to(resolved)
            plan_missing = self._run_test_sh("--plan", "--layer", "js", "--strict", env_overrides={"PATH": no_node_bin})
            exec_missing = self._run_test_sh("--layer", "js", "--strict", env_overrides={"PATH": no_node_bin})

        self.assertEqual(plan_missing.returncode, 1)
        self.assertIn("requires_node              missing", plan_missing.stdout)
        self.assertEqual(exec_missing.returncode, 1)
        self.assertIn("Node.js (>= 22) is required", exec_missing.stderr)

    def _assert_deep_group_shorthand(self, group: str, expected_layer: str) -> None:
        proc = self._run_test_sh("--plan", "--deep", group)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Profile:    deep", proc.stdout)
        self.assertIn(f"{expected_layer}=", proc.stdout)

    def test_deep_group_shorthand_cli_resolves_non_empty_plan(self) -> None:
        self._assert_deep_group_shorthand("cli", "layer_backend")

    def test_deep_group_shorthand_daemon_resolves_non_empty_plan(self) -> None:
        self._assert_deep_group_shorthand("daemon", "layer_backend")

    def test_deep_group_shorthand_browser_resolves_non_empty_plan(self) -> None:
        self._assert_deep_group_shorthand("browser", "layer_frontend")

    def test_deep_group_shorthand_e2e_resolves_non_empty_plan(self) -> None:
        self._assert_deep_group_shorthand("e2e", "layer_e2e")

    def test_deep_group_shorthand_network_resolves_non_empty_plan(self) -> None:
        self._assert_deep_group_shorthand("network", "layer_backend")

    def test_deep_group_shorthand_events_resolves_non_empty_plan(self) -> None:
        self._assert_deep_group_shorthand("events", "layer_backend")

    def test_coverage_marker_expression_selects_unit_and_fast_backend_only(self) -> None:
        proc = self._run_test_sh(
            "--plan",
            "--profile",
            "fast",
            "--layer",
            "unit,backend",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Pytest -m:  (quick or fast) and (layer_unit or layer_backend)", proc.stdout)
        self.assertIn("js:       0", proc.stdout)
        self.assertIn("layer_unit=", proc.stdout)
        self.assertIn("layer_backend=", proc.stdout)
        self.assertNotIn("layer_docs=", proc.stdout)
        self.assertNotIn("layer_frontend=", proc.stdout)
        self.assertNotIn("layer_e2e=", proc.stdout)
        self.assertNotIn("deep=", proc.stdout)

    def test_coverage_sh_cli_help_and_invalid_argument(self) -> None:
        env = dict(os.environ)
        env.pop("BASH_ENV", None)
        env["PYTHON"] = sys.executable
        help_proc = subprocess.run(
            ["bash", str(REPO_ROOT / "tools/coverage.sh"), "--help"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        bad_proc = subprocess.run(
            ["bash", str(REPO_ROOT / "tools/coverage.sh"), "--unknown"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(help_proc.returncode, 0)
        self.assertIn("Usage: bash tools/coverage.sh [--html]", help_proc.stderr)
        self.assertEqual(bad_proc.returncode, 2)


@pytest.mark.quick
class SupportLayerBoundaryAndFacadeTests(unittest.TestCase):
    """Contract tests for support package layering and thin public facades."""

    FACADE_PATHS = (
        Path("tests/e2e/harness.py"),
        Path("tests/support/app.py"),
        Path("tests/support/agents.py"),
        Path("tests/support/browser.py"),
        Path("tests/support/cli.py"),
        Path("tests/support/events.py"),
        Path("tests/support/openapi_contract.py"),
    )

    def test_support_package_never_imports_tests_e2e(self) -> None:
        violations: list[str] = []
        for path in sorted((REPO_ROOT / "tests" / "support").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "tests.e2e" or alias.name.startswith("tests.e2e."):
                            violations.append(f"{path.relative_to(REPO_ROOT)}: import {alias.name}")
                elif (
                    isinstance(node, ast.ImportFrom)
                    and node.module
                    and (node.module == "tests.e2e" or node.module.startswith("tests.e2e."))
                ):
                    violations.append(f"{path.relative_to(REPO_ROOT)}: from {node.module} import ...")
        self.assertEqual(violations, [], f"Upward imports from tests/support/ into tests/e2e/: {violations}")

    def test_public_facades_contain_no_implementation_definitions(self) -> None:
        violations: list[str] = []
        for rel in self.FACADE_PATHS:
            path = REPO_ROOT / rel
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in tree.body:
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    violations.append(f"{rel}: defines {type(node).__name__} {node.name}")
        self.assertEqual(violations, [], f"Thin facades must only re-export symbols: {violations}")

    def test_facades_reexport_canonical_objects_and_drop_dead_wait_until_quiet(self) -> None:
        from tests.e2e import harness as harness_facade
        from tests.support import agents as agents_facade
        from tests.support import app as app_facade
        from tests.support import browser as browser_facade
        from tests.support import cli as cli_facade
        from tests.support import events as events_facade
        from tests.support import openapi_contract as openapi_facade
        from tests.support.drivers import agents as agents_canonical
        from tests.support.drivers import cli as cli_driver_canonical
        from tests.support.drivers import events as events_canonical
        from tests.support.env import app as app_canonical
        from tests.support.env import browser as browser_canonical
        from tests.support.env import cli as cli_env_canonical
        from tests.support.env import daemon as daemon_canonical
        from tests.support.oracles import openapi_contract as openapi_canonical
        from tests.support.waiters import polling as polling_canonical

        self.assertIs(harness_facade.Daemon, daemon_canonical.Daemon)
        self.assertIs(harness_facade.EndToEnd, daemon_canonical.EndToEnd)
        self.assertIs(harness_facade.ApiError, daemon_canonical.ApiError)
        self.assertIs(harness_facade.wait_until, polling_canonical.wait_until)
        self.assertFalse(hasattr(harness_facade, "wait_until_quiet"))
        self.assertFalse(hasattr(polling_canonical, "wait_until_quiet"))

        self.assertIs(app_facade.RunningApp, app_canonical.RunningApp)
        self.assertIs(app_facade.BackendCase, app_canonical.BackendCase)
        self.assertIs(app_facade.InProcessDaemon, daemon_canonical.InProcessDaemon)

        self.assertIs(agents_facade.add_agent, agents_canonical.add_agent)
        self.assertIs(agents_facade.add_acp_agent, agents_canonical.add_acp_agent)
        self.assertIs(agents_facade.wait_for_job, polling_canonical.wait_for_job)
        self.assertIs(agents_facade.wait_for_queue, polling_canonical.wait_for_queue)

        self.assertIs(browser_facade.BrowserCase, browser_canonical.BrowserCase)
        self.assertIs(browser_facade.chip, browser_canonical.chip)

        self.assertIs(cli_facade.run_cli, cli_driver_canonical.run_cli)
        self.assertIs(cli_facade.CliResult, cli_driver_canonical.CliResult)
        self.assertIs(cli_facade.CliCase, cli_env_canonical.CliCase)

        self.assertIs(events_facade.EventStream, events_canonical.EventStream)

        self.assertIs(openapi_facade.validate_response, openapi_canonical.validate_response)
        self.assertIs(openapi_facade.validate_sse_event, openapi_canonical.validate_sse_event)
        self.assertIs(openapi_facade._match_operation, openapi_canonical._match_operation)

    def test_shared_browser_lifecycle_releases_before_non_browser_tests_and_on_sessionfinish(self) -> None:
        from types import SimpleNamespace
        from unittest import mock

        from tests import conftest as root_conftest
        from tests.support.env import browser as browser_mod

        class FakeBrowserCase(browser_mod.BrowserCase):
            pass

        class PlainUnitCase(unittest.TestCase):
            pass

        fake_browser = mock.Mock()
        fake_playwright = mock.Mock()
        with (
            mock.patch.object(browser_mod, "_SHARED_BROWSER", fake_browser),
            mock.patch.object(browser_mod, "_SHARED_PLAYWRIGHT", fake_playwright),
        ):
            self.assertTrue(browser_mod.has_shared_browser())

            # Consecutive BrowserCase items keep the worker-shared browser alive.
            root_conftest.pytest_runtest_setup(SimpleNamespace(cls=FakeBrowserCase))  # type: ignore[arg-type]
            fake_browser.close.assert_not_called()
            fake_playwright.stop.assert_not_called()
            self.assertTrue(browser_mod.has_shared_browser())

            # Switching to a non-BrowserCase item closes both browser and Playwright loop.
            root_conftest.pytest_runtest_setup(SimpleNamespace(cls=PlainUnitCase))  # type: ignore[arg-type]
            fake_browser.close.assert_called_once_with()
            fake_playwright.stop.assert_called_once_with()
            self.assertFalse(browser_mod.has_shared_browser())

            # Re-running close_shared_browser is a safe no-op.
            browser_mod.close_shared_browser()
            fake_browser.close.assert_called_once_with()
            fake_playwright.stop.assert_called_once_with()

        # pytest_sessionfinish also closes any shared browser still active in the worker.
        fake_browser2 = mock.Mock()
        fake_playwright2 = mock.Mock()
        with (
            mock.patch.object(browser_mod, "_SHARED_BROWSER", fake_browser2),
            mock.patch.object(browser_mod, "_SHARED_PLAYWRIGHT", fake_playwright2),
            mock.patch.object(root_conftest, "reap_all") as mock_reap,
        ):
            root_conftest.pytest_sessionfinish(SimpleNamespace(), 0)  # type: ignore[arg-type]
            fake_browser2.close.assert_called_once_with()
            fake_playwright2.stop.assert_called_once_with()
            self.assertFalse(browser_mod.has_shared_browser())
            mock_reap.assert_called_once_with()

    @staticmethod
    def _is_private_segment(segment: str) -> bool:
        return segment.startswith("_") and not segment.startswith("__")

    @classmethod
    def _find_private_towaflow_imports(cls, source: str, rel: str) -> list[tuple[int, str, str]]:
        """Return (lineno, target, statement) for every private towaflow module or symbol import."""
        findings: list[tuple[int, str, str]] = []
        tree = ast.parse(source, filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "towaflow" or alias.name.startswith("towaflow."):
                        parts = alias.name.split(".")
                        if any(cls._is_private_segment(seg) for seg in parts[1:]):
                            findings.append((node.lineno, alias.name, f"import {alias.name}"))
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and (node.module == "towaflow" or node.module.startswith("towaflow."))
            ):
                mod_parts = node.module.split(".")
                has_private_mod = any(cls._is_private_segment(seg) for seg in mod_parts[1:])
                for alias in node.names:
                    if has_private_mod or cls._is_private_segment(alias.name):
                        target = f"{node.module}.{alias.name}"
                        findings.append((node.lineno, target, f"from {node.module} import {alias.name}"))
        return findings

    def test_private_towaflow_import_guard_detects_import_and_from_forms(self) -> None:
        """Self-test ensuring import, nested private modules, and private symbols are all caught."""
        sample = "\n".join(
            [
                "import towaflow.infra.platform",
                "from towaflow import __version__",
                "from towaflow.infra.logs import configure_logging",
                "import towaflow.infra._platform_win32",
                "from towaflow.infra._platform_win32 import ProcessTree",
                "from towaflow.infra.logs import _Format",
            ]
        )
        detected = [target for _line, target, _stmt in self._find_private_towaflow_imports(sample, "sample.py")]
        self.assertEqual(
            detected,
            [
                "towaflow.infra._platform_win32",
                "towaflow.infra._platform_win32.ProcessTree",
                "towaflow.infra.logs._Format",
            ],
        )

    def test_unit_tests_do_not_import_private_towaflow_symbols(self) -> None:
        """Unit tests must target public contracts rather than importing private towaflow modules/symbols."""
        allowlist = {
            # Linux CI loads _platform_posix via `platform`; Windows kill fallback tests import _platform_win32.
            ("tests/unit/test_platform.py", "towaflow.infra._platform_win32"),
            # Architecture boundary test verifies leaf `_version.__version__` matches root `__version__`.
            ("tests/unit/test_architecture_boundaries.py", "towaflow._version.__version__"),
        }
        violations: list[str] = []
        for path in sorted((REPO_ROOT / "tests" / "unit").rglob("*.py")):
            rel = path.relative_to(REPO_ROOT).as_posix()
            for lineno, target, stmt in self._find_private_towaflow_imports(path.read_text(encoding="utf-8"), rel):
                if (rel, target) not in allowlist:
                    violations.append(f"{rel}:{lineno}: {stmt}")
        self.assertEqual(violations, [], f"Disallowed private towaflow imports in tests/unit: {violations}")


class EventStreamLifecycleTests(unittest.TestCase):
    def _build_stream_with_fake_io(self, *, fp_factory, sock_shutdown_hook=None):
        import threading
        from types import SimpleNamespace
        from unittest import mock

        from tests.support.drivers import events as events_mod

        order: list[str] = []

        class FakeSocket:
            def shutdown(self, how: int) -> None:
                order.append(f"shutdown:{how}")
                if sock_shutdown_hook is not None:
                    sock_shutdown_hook()

        class FakeResponse:
            def __init__(self) -> None:
                self.status = 200
                self.fp = fp_factory()

        class FakeConnection:
            def __init__(self, host: str, port: int, timeout: float = 10) -> None:
                del host, port, timeout
                self.sock = FakeSocket()
                self._resp = FakeResponse()
                self.close_calls = 0

            def request(self, method: str, path: str, headers: dict[str, str]) -> None:
                del method, path, headers

            def getresponse(self) -> FakeResponse:
                return self._resp

            def close(self) -> None:
                order.append("connection.close")
                self.close_calls += 1
                self._resp.fp = None

        fake_app = SimpleNamespace(daemon=SimpleNamespace(token="tok", host=None, port=9999))
        with mock.patch.object(events_mod.http.client, "HTTPConnection", FakeConnection):
            stream = events_mod.EventStream(fake_app)
        return stream, order, threading

    def test_close_orders_shutdown_before_join_and_connection_close_and_signals_eof(self) -> None:
        import threading

        unblock = threading.Event()
        delivered = [b"event: hello\n", b'data: {"revision": 1}\n', b"\n"]

        class BlockingFP:
            def readline(self) -> bytes:
                if delivered:
                    return delivered.pop(0)
                unblock.wait(timeout=5.0)
                return b""

        stream, order, _ = self._build_stream_with_fake_io(
            fp_factory=BlockingFP,
            sock_shutdown_hook=unblock.set,
        )
        self.assertEqual(stream._reader.name, "towaflow-event-stream-reader")
        self.assertEqual(stream.next_event(timeout=2.0), ("hello", {"revision": 1}))

        stream.close(join_timeout=2.0)

        self.assertFalse(stream._reader.is_alive())
        self.assertEqual(order, [f"shutdown:{__import__('socket').SHUT_RDWR}", "connection.close"])
        self.assertEqual(stream.connection.close_calls, 1)
        self.assertIsNone(stream.next_event(timeout=1.0))

    def test_immediate_and_concurrent_repeated_close_is_idempotent_without_thread_errors(self) -> None:
        import threading

        unblock = threading.Event()

        class ImmediateWaitFP:
            def readline(self) -> bytes:
                unblock.wait(timeout=5.0)
                return b""

        stream, _order, _ = self._build_stream_with_fake_io(
            fp_factory=ImmediateWaitFP,
            sock_shutdown_hook=unblock.set,
        )

        barrier = threading.Barrier(4)
        errors: list[BaseException] = []

        def call_close() -> None:
            try:
                barrier.wait(timeout=2.0)
                stream.close(join_timeout=2.0)
            except BaseException as exc:  # pragma: no cover - asserted empty
                errors.append(exc)

        threads = [threading.Thread(target=call_close) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)

        self.assertEqual(errors, [])
        self.assertFalse(stream._reader.is_alive())
        self.assertEqual(stream.connection.close_calls, 1)

        # Additional sequential close remains a safe no-op.
        stream.close(join_timeout=2.0)
        self.assertEqual(stream.connection.close_calls, 1)

    def test_close_refuses_connection_close_when_reader_join_times_out(self) -> None:
        import threading

        release = threading.Event()
        entered = threading.Event()

        class StuckFP:
            def readline(self) -> bytes:
                entered.set()
                release.wait(timeout=5.0)
                return b""

        stream, _order, _ = self._build_stream_with_fake_io(fp_factory=StuckFP)
        try:
            self.assertTrue(entered.wait(timeout=2.0))
            with self.assertRaises(RuntimeError) as ctx:
                stream.close(join_timeout=0.05)
            self.assertIn("did not exit", str(ctx.exception))
            self.assertTrue(stream._reader.is_alive())
            self.assertEqual(stream.connection.close_calls, 0)
            self.assertIsNotNone(stream.response.fp)
        finally:
            release.set()

        # Once the reader can exit, a subsequent close completes cleanly.
        stream.close(join_timeout=2.0)
        self.assertFalse(stream._reader.is_alive())
        self.assertEqual(stream.connection.close_calls, 1)

    def test_close_suppresses_expected_stream_errors_and_signals_eof(self) -> None:
        import threading

        for exc_type, msg in (
            (OSError, "socket shutdown"),
            (ValueError, "I/O operation on closed file"),
        ):
            with self.subTest(exc=exc_type.__name__):
                unblock = threading.Event()

                class ErrorOnCloseFP:
                    _unblock = unblock
                    _exc_type = exc_type
                    _msg = msg

                    def readline(self) -> bytes:
                        self._unblock.wait(timeout=5.0)
                        raise self._exc_type(self._msg)

                stream, _order, _ = self._build_stream_with_fake_io(
                    fp_factory=ErrorOnCloseFP,
                    sock_shutdown_hook=unblock.set,
                )
                stream.close(join_timeout=2.0)
                self.assertFalse(stream._reader.is_alive())
                self.assertIsNone(stream._error)
                self.assertIsNone(stream.next_event(timeout=1.0))

    def test_unexpected_stream_errors_while_open_propagate_from_next_event(self) -> None:
        for exc_type, msg in (
            (OSError, "connection reset by peer"),
            (ValueError, "unexpected closed stream"),
        ):
            with self.subTest(exc=exc_type.__name__):

                class FailingFP:
                    _exc_type = exc_type
                    _msg = msg

                    def readline(self) -> bytes:
                        raise self._exc_type(self._msg)

                stream, _order, _ = self._build_stream_with_fake_io(fp_factory=FailingFP)
                try:
                    with self.assertRaises(exc_type) as first_ctx:
                        stream.next_event(timeout=1.0)
                    self.assertIn(msg, str(first_ctx.exception))

                    # EOF sentinel is re-enqueued even when raising, so a second read does not hang.
                    with self.assertRaises(exc_type) as second_ctx:
                        stream.next_event(timeout=1.0)
                    self.assertIs(second_ctx.exception, first_ctx.exception)
                finally:
                    stream.close(join_timeout=2.0)
                    self.assertIsNone(stream.next_event(timeout=1.0))


@pytest.mark.quick
class StubBoundaryGuardrailTests(unittest.TestCase):
    """Enforce centralized UTC clock usage so tests override time in one place instead of per-module patching."""

    def test_production_code_uses_infra_clock_instead_of_direct_datetime_now(self) -> None:
        offenders: list[str] = []
        src_root = REPO_ROOT / "src" / "towaflow"
        allowed = src_root / "infra" / "clock.py"
        for path in sorted(src_root.rglob("*.py")):
            if path == allowed:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "now"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "datetime"
                ):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}")
        self.assertEqual(offenders, [], f"Use towaflow.infra.clock.utc_now()/now_utc() instead: {offenders}")

    def test_tests_do_not_patch_now_utc_or_datetime_per_module(self) -> None:
        offenders: list[str] = []
        tests_root = REPO_ROOT / "tests"
        for path in sorted(tests_root.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                first = node.args[0]
                if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                    continue
                target = first.value
                is_patch_call = (isinstance(node.func, ast.Name) and node.func.id == "patch") or (
                    isinstance(node.func, ast.Attribute) and node.func.attr == "patch"
                )
                if is_patch_call and target.endswith((".now_utc", ".datetime")):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} ({target})")
        self.assertEqual(
            offenders,
            [],
            f"Use towaflow.infra.clock.override_clock() instead of per-module time patching: {offenders}",
        )
