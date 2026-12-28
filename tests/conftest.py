"""Pytest configuration hooks for TowaFlow's four-axis classification, tier timeouts, sharding, and plan summary.

Specification: docs/design/testing.md.
"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path, PurePosixPath

import pytest

from tests.support.diagnostics import (
    capture_daemon_log_tail,
    failure_dir_for,
    results_dir_from_env,
    write_redacted_text_artifact,
)
from tests.support.env.process_groups import reap_all
from tests.support.sharding import parse_shard, select_shard_scopes

LAYER_MARKERS = frozenset({"layer_unit", "layer_backend", "layer_frontend", "layer_e2e", "layer_docs"})
TIER_MARKERS = frozenset({"quick", "fast", "deep"})
DOMAIN_MARKERS = frozenset(
    {
        "domain_work",
        "domain_conversation",
        "domain_workspace",
        "domain_catalog",
        "domain_agent_acl",
        "domain_platform",
        "domain_architecture",
    }
)
CAPABILITY_MARKERS = frozenset(
    {
        "requires_node",
        "requires_chromium",
        "requires_docker",
        "requires_subprocess",
        "requires_network_loopback",
    }
)
TIER_TIMEOUT_SEC: dict[str, int] = {
    "quick": 60,
    "fast": 60,
    "deep": 180,
}


def classify_path(rel_path: PurePosixPath) -> tuple[str | None, str | None, tuple[str, ...]]:
    """Return ``(default_layer, default_tier, default_capabilities)`` for a test file path."""
    parts = rel_path.parts
    if len(parts) < 2 or parts[0] != "tests":
        return None, None, ()

    subdir = parts[1]
    if subdir == "unit":
        return "layer_unit", "fast", ()
    if subdir == "docs":
        return "layer_docs", "quick", ()
    if subdir == "e2e":
        return "layer_e2e", "deep", ("requires_subprocess",)
    if subdir == "scenarios" and len(parts) >= 3:
        if parts[2] == "backend":
            return "layer_backend", "fast", ()
        if parts[2] == "frontend":
            return "layer_frontend", "deep", ("requires_chromium", "requires_subprocess")
    return None, None, ()


def validate_classification(nodeid: str, marker_names: set[str]) -> tuple[str, str]:
    """Validate that a collected Python test has 1 layer, 1 tier, and at least 1 valid domain_* marker."""
    layers = sorted(marker_names & LAYER_MARKERS)
    if len(layers) != 1:
        raise pytest.UsageError(f"{nodeid}: expected exactly 1 layer_* marker, found {layers or 'none'}")

    tiers = sorted(marker_names & TIER_MARKERS)
    if len(tiers) != 1:
        raise pytest.UsageError(f"{nodeid}: expected exactly 1 tier marker (quick/fast/deep), found {tiers or 'none'}")

    unknown_domains = sorted(m for m in marker_names if m.startswith("domain_") and m not in DOMAIN_MARKERS)
    if unknown_domains:
        raise pytest.UsageError(
            f"{nodeid}: unknown domain_* marker(s) {unknown_domains}; expected subset of {sorted(DOMAIN_MARKERS)}"
        )

    domains = sorted(marker_names & DOMAIN_MARKERS)
    if not domains:
        raise pytest.UsageError(
            f"{nodeid}: expected at least 1 domain_* marker ({', '.join(sorted(DOMAIN_MARKERS))}), found none"
        )

    return layers[0], tiers[0]


def effective_timeout_sec(tier: str, env_override: int | None) -> int:
    """Return the effective per-test timeout in seconds (0 disables timeout)."""
    return env_override if env_override is not None else TIER_TIMEOUT_SEC[tier]


def _timeout_override_sec() -> int | None:
    raw = os.environ.get("TOWAFLOW_TEST_TIMEOUT")
    if raw is None or raw.strip() == "":
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise pytest.UsageError(f"TOWAFLOW_TEST_TIMEOUT must be a non-negative integer, got {raw!r}") from exc
    if value < 0:
        raise pytest.UsageError(f"TOWAFLOW_TEST_TIMEOUT must be >= 0, got {value}")
    return value


def _item_rel_path(config: pytest.Config, item: pytest.Item) -> PurePosixPath:
    item_path = Path(str(item.path)).resolve()
    root_path = Path(str(config.rootpath)).resolve()
    try:
        rel = item_path.relative_to(root_path)
    except ValueError:
        rel = item_path
    return PurePosixPath(rel.as_posix())


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("towaflow", "TowaFlow test architecture options")
    group.addoption(
        "--shard",
        action="store",
        default=None,
        help="Deterministic 1-based shard slice '<index>/<total>' (e.g. 1/3).",
    )
    group.addoption(
        "--towaflow-plan-json",
        action="store",
        default=None,
        help="Write a JSON Test Plan summary of collected/deselected items to this path.",
    )


def pytest_configure(config: pytest.Config) -> None:
    shard_spec = config.getoption("shard")
    if shard_spec is not None:
        try:
            index, total = parse_shard(shard_spec)
        except ValueError as exc:
            raise pytest.UsageError(str(exc)) from exc
        config.pluginmanager.register(_ShardPlugin(index=index, total=total), name="towaflow_sharding")

    plan_json = config.getoption("towaflow_plan_json")
    if plan_json is not None:
        config.pluginmanager.register(_PlanSummaryPlugin(Path(plan_json)), name="towaflow_plan_summary")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Apply directory-default markers, bridge @deep, validate exclusivity, and attach tier timeouts.

    Runs ``tryfirst=True`` so markers are in place before pytest's built-in ``-m`` filter executes.
    """
    cli_timeout = getattr(config.option, "timeout", None)
    env_timeout = _timeout_override_sec()

    for item in items:
        rel_path = _item_rel_path(config, item)
        default_layer, default_tier, default_caps = classify_path(rel_path)

        existing = {mark.name for mark in item.iter_markers()}

        has_deep_attr = bool(
            getattr(getattr(item, "cls", None), "_towaflow_deep", False)
            or getattr(getattr(item, "obj", None), "_towaflow_deep", False)
        )
        if has_deep_attr and "deep" not in existing:
            item.add_marker(pytest.mark.deep)
            existing.add("deep")

        if default_layer and not (existing & LAYER_MARKERS):
            item.add_marker(getattr(pytest.mark, default_layer))
            existing.add(default_layer)

        if default_tier and not (existing & TIER_MARKERS):
            item.add_marker(getattr(pytest.mark, default_tier))
            existing.add(default_tier)

        for cap in default_caps:
            if cap not in existing:
                item.add_marker(getattr(pytest.mark, cap))
                existing.add(cap)

        _, tier = validate_classification(item.nodeid, existing)

        if cli_timeout is None and "timeout" not in existing:
            timeout_sec = effective_timeout_sec(tier, env_timeout)
            if timeout_sec > 0:
                item.add_marker(pytest.mark.timeout(timeout_sec))


class _ShardPlugin:
    """Apply deterministic module-scoped sharding after ``-m`` and ``-k`` deselection."""

    def __init__(self, index: int, total: int) -> None:
        self.index = index
        self.total = total

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config: pytest.Config, items: list[pytest.Item]) -> None:
        if not items:
            return

        scope_by_item = [_item_rel_path(config, item).as_posix() for item in items]
        selected_scopes = select_shard_scopes(scope_by_item, self.index, self.total)

        kept: list[pytest.Item] = []
        deselected: list[pytest.Item] = []
        for item, scope in zip(items, scope_by_item, strict=True):
            if scope in selected_scopes:
                kept.append(item)
            else:
                deselected.append(item)

        if deselected:
            config.hook.pytest_deselected(items=deselected)
        items[:] = kept


class _PlanSummaryPlugin:
    """Record selected/deselected counts, layers, tiers, unclassified domains, and capabilities for ``--plan``."""

    def __init__(self, output_path: Path) -> None:
        self.output_path = output_path
        self.deselected_count = 0

    def pytest_deselected(self, items: list[pytest.Item]) -> None:
        self.deselected_count += len(items)

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        by_layer: Counter[str] = Counter()
        by_tier: Counter[str] = Counter()
        required_caps: Counter[str] = Counter()
        cap_sets: Counter[tuple[str, ...]] = Counter()
        domain_unclassified_count = 0

        for item in session.items:
            marks = {mark.name for mark in item.iter_markers()}
            for layer in marks & LAYER_MARKERS:
                by_layer[layer] += 1
            for tier in marks & TIER_MARKERS:
                by_tier[tier] += 1
            if not (marks & DOMAIN_MARKERS):
                domain_unclassified_count += 1
            item_caps = tuple(sorted(marks & CAPABILITY_MARKERS))
            for cap in item_caps:
                required_caps[cap] += 1
            if item_caps:
                cap_sets[item_caps] += 1

        payload = {
            "selected": len(session.items),
            "deselected": self.deselected_count,
            "by_layer": dict(sorted(by_layer.items())),
            "by_tier": dict(sorted(by_tier.items())),
            "domain_unclassified_count": domain_unclassified_count,
            "required_capabilities": {cap: required_caps.get(cap, 0) for cap in sorted(CAPABILITY_MARKERS)},
            "capability_sets": [{"caps": list(caps), "count": count} for caps, count in sorted(cap_sets.items())],
        }
        self.output_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[object]):
    """Persist redacted failure diagnostics only when a test fails or times out."""
    outcome = yield
    report = outcome.get_result()
    if not report.failed or results_dir_from_env() is None:
        return

    instance = getattr(item, "instance", None)
    daemon = getattr(getattr(instance, "app", None), "daemon", None) or getattr(instance, "daemon", None)
    extra_list: list[str] = []
    token = getattr(daemon, "token", "")
    if isinstance(token, str) and token:
        extra_list.append(token)
    for runtime_secret in getattr(instance, "_runtime_secrets", ()):
        if isinstance(runtime_secret, str) and runtime_secret:
            extra_list.append(runtime_secret)
    extra_secrets = tuple(extra_list)

    longrepr = report.longreprtext or str(report.longrepr)
    header = f"[{report.when}] {item.nodeid}\n"
    write_redacted_text_artifact(
        item.nodeid,
        "failure.txt",
        header + longrepr + "\n",
        extra_secrets=extra_secrets,
        append=True,
    )

    target_dir = failure_dir_for(item.nodeid)
    if daemon is not None and target_dir is not None and not (target_dir / "daemon.log").is_file():
        capture_daemon_log_tail(item.nodeid, daemon, extra_secrets=extra_secrets)


def _close_shared_browser_if_loaded() -> None:
    browser_mod = sys.modules.get("tests.support.env.browser")
    if browser_mod is not None and browser_mod.has_shared_browser():
        browser_mod.close_shared_browser()


def _is_browser_case_item(item: pytest.Item) -> bool:
    browser_mod = sys.modules.get("tests.support.env.browser")
    if browser_mod is None:
        return False
    cls = getattr(item, "cls", None)
    return isinstance(cls, type) and issubclass(cls, browser_mod.BrowserCase)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Release the worker-shared Playwright loop before running any non-BrowserCase test."""
    if not _is_browser_case_item(item):
        _close_shared_browser_if_loaded()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Safety-net cleanup for worker-shared browser resources and harness-owned process groups."""
    del session, exitstatus
    _close_shared_browser_if_loaded()
    reap_all()
