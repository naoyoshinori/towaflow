"""Structured test reporting, capability evaluation, redaction, and concurrency-safe result retention.

Specification: docs/design/testing.md.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform as platform_mod
import secrets
import shutil
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from collections.abc import Iterator
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]

from tests.conftest import classify_path
from tests.support.sharding import parse_shard
from towaflow.infra.redaction import redact_text, redact_value

ALL_CAPABILITIES = (
    "requires_chromium",
    "requires_docker",
    "requires_network_loopback",
    "requires_node",
    "requires_subprocess",
)

_SAFE_VALUE_FLAGS = frozenset(
    {
        "-k",
        "-m",
        "-n",
        "--numprocesses",
        "--dist",
        "--maxfail",
        "--durations",
        "--durations-min",
        "--tb",
        "--timeout",
        "--timeout-method",
        "-r",
        "--show-capture",
    }
)
_SAFE_STANDALONE_FLAGS = frozenset(
    {
        "-v",
        "-vv",
        "-vvv",
        "-q",
        "-qq",
        "-s",
        "-x",
        "--lf",
        "--last-failed",
        "--ff",
        "--failed-first",
        "--no-header",
        "--no-summary",
        "--collect-only",
        "--strict-markers",
        "--strict-config",
        "--exitfirst",
    }
)
_DEFAULT_KEEP_RESULTS = 5
_IN_PROGRESS_MARKER = ".in_progress"
_RESULTS_LOCK_FILE = ".results.lock"


def probe_node_version() -> str | None:
    """Return the installed Node.js version string (e.g. 'v20.11.0') or None if unavailable."""
    node = shutil.which("node")
    if not node:
        return None
    try:
        return subprocess.check_output([node, "-v"], text=True, timeout=5).strip()
    except Exception:
        return None


def probe_node(min_major: int = 22) -> bool:
    """Return True if Node.js >= ``min_major`` is available on PATH."""
    version = probe_node_version()
    if not version:
        return False
    try:
        return int(version.lstrip("v").split(".", 1)[0]) >= min_major
    except ValueError:
        return False


def probe_chromium() -> bool:
    """Return True if Playwright and its Chromium executable are installed."""
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = p.chromium.executable_path
            return bool(exe and Path(exe).exists())
    except Exception:
        return False


def probe_loopback() -> bool:
    """Return True if binding a local IPv4 loopback socket succeeds."""
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
        return True
    except Exception:
        return False


def probe_docker() -> bool:
    """Return True if ``docker compose version`` succeeds and the Docker daemon is reachable."""
    docker = shutil.which("docker")
    if not docker:
        return False
    try:
        v = subprocess.run([docker, "compose", "version"], capture_output=True, timeout=5, check=False)
        if v.returncode != 0:
            return False
        info = subprocess.run([docker, "info"], capture_output=True, timeout=5, check=False)
        return info.returncode == 0
    except Exception:
        return False


def probe_capabilities(needed: set[str] | None = None) -> dict[str, bool]:
    """Probe runtime capabilities (skipping slow Docker daemon probes when no selected test requires Docker)."""
    need_docker = needed is None or "requires_docker" in needed
    return {
        "requires_node": probe_node(),
        "requires_chromium": probe_chromium(),
        "requires_docker": probe_docker() if need_docker else False,
        "requires_subprocess": True,
        "requires_network_loopback": probe_loopback(),
    }


def evaluate_capabilities(
    plan_data: dict[str, Any],
    js_count: int,
    availability: dict[str, bool],
) -> tuple[dict[str, dict[str, Any]], int, int, list[str]]:
    """Evaluate per-capability status and deduplicated blocked counts across Python and JS runtimes.

    Returns ``(capabilities_map, python_blocked_count, js_blocked_count, missing_python_caps)``.
    """
    req_caps = dict(plan_data.get("required_capabilities", {}))
    if js_count > 0:
        req_caps["requires_node"] = int(req_caps.get("requires_node", 0)) + js_count

    capabilities: dict[str, dict[str, Any]] = {}
    for cap in sorted(ALL_CAPABILITIES):
        avail = bool(availability.get(cap, False))
        selected_count = int(req_caps.get(cap, 0))
        blocked_count = selected_count if (selected_count > 0 and not avail) else 0
        capabilities[cap] = {
            "available": avail,
            "required": selected_count > 0,
            "selected_count": selected_count,
            "blocked_count": blocked_count,
        }

    # Deduplicate blocked Python tests using per-test capability sets from conftest.py
    cap_sets = plan_data.get("capability_sets")
    if isinstance(cap_sets, list):
        python_blocked = 0
        missing_python_caps_set: set[str] = set()
        for entry in cap_sets:
            caps = entry.get("caps", [])
            count = int(entry.get("count", 0))
            missing = [c for c in caps if not availability.get(c, False)]
            if missing and count > 0:
                python_blocked += count
                missing_python_caps_set.update(missing)
        missing_python_caps = sorted(missing_python_caps_set)
    else:
        # Fallback if plan_data predates capability_sets
        py_req = dict(plan_data.get("required_capabilities", {}))
        missing_python_caps = sorted(c for c, cnt in py_req.items() if cnt > 0 and not availability.get(c, False))
        python_blocked = min(
            int(plan_data.get("selected", 0)),
            sum(int(py_req[c]) for c in missing_python_caps),
        )

    js_blocked = js_count if (js_count > 0 and not availability.get("requires_node", False)) else 0
    return capabilities, python_blocked, js_blocked, missing_python_caps


def resolve_blocked_decision(
    *,
    total_selected: int,
    python_selected: int,
    python_blocked: int,
    js_selected: int,
    js_blocked: int,
    strict: bool,
    allow_blocked: bool,
    missing_python_caps: list[str],
) -> dict[str, Any]:
    """Determine pre-flight action and exit code from the canonical blocked truth table.

    - ``total_selected == 0`` -> exit 5 (zero tests).
    - Missing ``requires_node`` when JS tests are selected -> always fail fast (exit 1), even with ``--allow-blocked``.
    - Other missing capabilities -> fail fast (exit 1) under ``--strict`` or default mode; exclude blocked Python
      capabilities and continue under ``--allow-blocked``.
    """
    if total_selected == 0:
        return {
            "action": "zero_tests",
            "exit_code": 5,
            "exclude_python_caps": [],
            "run_python_after_block": False,
            "run_js_after_block": False,
            "message": "Selected 0 tests.",
        }

    total_blocked = python_blocked + js_blocked
    if js_blocked > 0:
        return {
            "action": "fail_blocked",
            "exit_code": 1,
            "exclude_python_caps": [],
            "run_python_after_block": False,
            "run_js_after_block": False,
            "message": "Node.js (>= 22) is required for the selected tests.",
        }

    if total_blocked > 0:
        if strict:
            return {
                "action": "fail_blocked",
                "exit_code": 1,
                "exclude_python_caps": [],
                "run_python_after_block": False,
                "run_js_after_block": False,
                "message": (
                    f"--strict failed because {total_blocked} selected test(s) are blocked by missing capabilities: "
                    f"{', '.join(missing_python_caps)}."
                ),
            }
        if not allow_blocked:
            remediation = ""
            if "requires_chromium" in missing_python_caps:
                remediation = (
                    " Install with: python -m playwright install --with-deps chromium "
                    "(or pass --allow-blocked locally)."
                )
            elif "requires_docker" in missing_python_caps:
                remediation = " Start Docker with the Compose plugin available (or pass --allow-blocked locally)."
            return {
                "action": "fail_blocked",
                "exit_code": 1,
                "exclude_python_caps": [],
                "run_python_after_block": False,
                "run_js_after_block": False,
                "message": (
                    f"{total_blocked} selected test(s) are blocked by missing capabilities "
                    f"({', '.join(missing_python_caps)}).{remediation}"
                ),
            }
        return {
            "action": "run_excluding_blocked",
            "exit_code": 0,
            "exclude_python_caps": list(missing_python_caps),
            "run_python_after_block": (python_selected - python_blocked) > 0,
            "run_js_after_block": (js_selected - js_blocked) > 0,
            "message": (
                f"NOTE: {total_blocked} selected test(s) blocked by missing capabilities "
                f"({', '.join(missing_python_caps)}); continuing due to --allow-blocked."
            ),
        }

    return {
        "action": "run_all",
        "exit_code": 0,
        "exclude_python_caps": [],
        "run_python_after_block": python_selected > 0,
        "run_js_after_block": js_selected > 0,
        "message": "",
    }


def _is_safe_test_path(arg: str) -> bool:
    if ".." in arg or arg.startswith(("-", "/")):
        return False
    file_part = arg.split("::", 1)[0]
    return file_part == "tests" or file_part.startswith("tests/")


def sanitize_extra_args(args: list[str]) -> list[str]:
    """Allowlist-sanitize extra pytest arguments before persisting them into ``summary.json``."""
    sanitized: list[str] = []
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg in _SAFE_STANDALONE_FLAGS:
            sanitized.append(arg)
            idx += 1
            continue

        if arg in _SAFE_VALUE_FLAGS:
            sanitized.append(arg)
            if idx + 1 < len(args):
                sanitized.append(redact_text(args[idx + 1]))
                idx += 2
            else:
                idx += 1
            continue

        if "=" in arg:
            flag, value = arg.split("=", 1)
            if flag in _SAFE_VALUE_FLAGS:
                sanitized.append(f"{flag}={redact_text(value)}")
                idx += 1
                continue

        if _is_safe_test_path(arg):
            sanitized.append(redact_text(arg))
            idx += 1
            continue

        sanitized.append("[REDACTED]")
        idx += 1
    return sanitized


def generate_run_id(now: datetime | None = None) -> str:
    """Generate a collision-free run ID safe for concurrent invocations."""
    ts = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    return f"{ts}-{os.getpid()}-{secrets.token_hex(3)}"


@contextlib.contextmanager
def _results_lock(results_root: Path) -> Iterator[None]:
    results_root.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    lock_path = results_root / _RESULTS_LOCK_FILE
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def prepare_run_dir(results_root: Path, run_id: str | None = None, *, owner_pid: int | None = None) -> Path:
    """Atomically create ``results_root/<run-id>/`` with ``.in_progress`` present, never replacing existing dirs.

    Holds an advisory exclusive lock on ``.results.lock``, verifies ``run_dir`` does not already exist (preventing
    POSIX ``rename`` from replacing an existing empty directory), stages under a hidden ``.staging-*`` path with
    ``.in_progress`` written inside it, and renames into place.
    """
    results_root.mkdir(parents=True, exist_ok=True)
    pid = os.getpid() if owner_pid is None else owner_pid
    with _results_lock(results_root):
        for _ in range(16):
            candidate_id = run_id or generate_run_id()
            run_dir = results_root / candidate_id
            if run_dir.exists() or run_dir.is_symlink():
                if run_id is not None:
                    raise FileExistsError(f"Run directory already exists: {run_dir}")
                continue
            staging_dir = results_root / f".staging-{candidate_id}-{secrets.token_hex(3)}"
            try:
                staging_dir.mkdir(parents=False, exist_ok=False)
            except FileExistsError:
                continue
            try:
                (staging_dir / _IN_PROGRESS_MARKER).write_text(f"{pid}\n", encoding="utf-8")
                if run_dir.exists() or run_dir.is_symlink():
                    raise FileExistsError(f"Run directory already exists: {run_dir}")
                staging_dir.rename(run_dir)
                return run_dir
            except OSError:
                with contextlib.suppress(OSError):
                    shutil.rmtree(staging_dir)
                if run_id is not None:
                    raise
                continue
    raise RuntimeError("Failed to allocate unique test results directory")


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _is_active_run(run_dir: Path) -> bool:
    marker = run_dir / _IN_PROGRESS_MARKER
    if not marker.exists():
        return False
    try:
        pid = int(marker.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return True
    return _pid_is_alive(pid)


def update_latest_pointer(results_root: Path, run_dir: Path) -> None:
    """Atomically update ``results_root/latest`` to point to ``run_dir.name``."""
    latest = results_root / "latest"
    tmp_link = results_root / f".latest.tmp.{os.getpid()}.{secrets.token_hex(3)}"
    try:
        os.symlink(run_dir.name, tmp_link)
        os.replace(tmp_link, latest)
    except OSError:
        with contextlib.suppress(OSError):
            tmp_link.unlink()
        tmp_file = results_root / f".latest.tmp.{os.getpid()}.{secrets.token_hex(3)}"
        tmp_file.write_text(f"{run_dir.name}\n", encoding="utf-8")
        os.replace(tmp_file, latest)


def prune_old_runs(results_root: Path, *, keep: int = _DEFAULT_KEEP_RESULTS, protect: Path | None = None) -> list[str]:
    """Delete stale interrupted runs and completed run directories beyond the most recent ``keep`` runs."""
    if keep < 1 or not results_root.exists():
        return []

    with _results_lock(results_root):
        return _prune_old_runs_locked(results_root, keep=keep, protect=protect)


def _prune_old_runs_locked(results_root: Path, *, keep: int, protect: Path | None) -> list[str]:
    protected_name = protect.name if protect is not None else None
    completed: list[Path] = []
    stale_interrupted: list[Path] = []
    for child in results_root.iterdir():
        if child.name == "latest" or child.name.startswith("."):
            continue
        if child.is_symlink() or not child.is_dir():
            continue
        if child.name == protected_name:
            completed.append(child)
            continue
        if (child / _IN_PROGRESS_MARKER).exists():
            if not _is_active_run(child):
                stale_interrupted.append(child)
            continue
        completed.append(child)

    removed: list[str] = []
    for stale_dir in stale_interrupted:
        if stale_dir.name == protected_name or _is_active_run(stale_dir):
            continue
        with contextlib.suppress(OSError):
            shutil.rmtree(stale_dir)
            removed.append(stale_dir.name)

    completed.sort(key=lambda p: p.name, reverse=True)
    for old_dir in completed[keep:]:
        if old_dir.name == protected_name or (old_dir / _IN_PROGRESS_MARKER).exists():
            continue
        with contextlib.suppress(OSError):
            shutil.rmtree(old_dir)
            removed.append(old_dir.name)
    return removed


def finalize_run_dir(results_root: Path, run_dir: Path, *, keep: int = _DEFAULT_KEEP_RESULTS) -> list[str]:
    """Mark ``run_dir`` complete, update ``latest``, and prune older runs atomically under ``.results.lock``."""
    with _results_lock(results_root):
        with contextlib.suppress(OSError):
            (run_dir / _IN_PROGRESS_MARKER).unlink()
        update_latest_pointer(results_root, run_dir)
        return _prune_old_runs_locked(results_root, keep=keep, protect=run_dir)


def _layer_from_python_classname(classname: str) -> str:
    if not classname:
        return "layer_unknown"
    parts = classname.split(".")
    # Match module path prefix under tests/...
    if parts[0] == "tests":
        for end in range(len(parts), 1, -1):
            rel = PurePosixPath(*parts[:end]).with_suffix(".py")
            layer, _, _ = classify_path(rel)
            if layer:
                return layer
    return "layer_unknown"


def _is_timeout_element(elem: ET.Element) -> bool:
    text = f"{elem.attrib.get('type', '')} {elem.attrib.get('message', '')} {elem.text or ''}".lower()
    return "timeout" in text and ("failed: timeout" in text or "pytest-timeout" in text or "timeout >" in text)


def parse_junit_xml(path: Path, *, runtime: str) -> tuple[dict[str, int], list[tuple[float, str, str]]]:
    """Parse a Python or JS JUnit XML file into canonical outcome counts and duration entries."""
    counts = {"executed": 0, "passed": 0, "failed": 0, "skipped": 0, "timed_out": 0}
    entries: list[tuple[float, str, str]] = []
    if not path.exists():
        return counts, entries

    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return counts, entries

    for tc in root.iter("testcase"):
        name = tc.attrib.get("name", "<unnamed>")
        classname = tc.attrib.get("classname", "")
        try:
            duration = float(tc.attrib.get("time", "0") or 0.0)
        except ValueError:
            duration = 0.0

        label = f"{classname}::{name}" if classname and runtime == "python" else name
        layer = "layer_js" if runtime == "js" else _layer_from_python_classname(classname)
        entries.append((duration, label, layer))

        skipped = tc.find("skipped")
        failure = tc.find("failure")
        error = tc.find("error")

        if skipped is not None:
            counts["skipped"] += 1
        elif failure is not None or error is not None:
            counts["executed"] += 1
            elem = failure if failure is not None else error
            if elem is not None and _is_timeout_element(elem):
                counts["timed_out"] += 1
            else:
                counts["failed"] += 1
        else:
            counts["executed"] += 1
            counts["passed"] += 1

    return counts, entries


def render_durations_report(entries: list[tuple[float, str, str]], *, top_n: int = 20) -> str:
    """Render ``durations.txt`` with top-N slowest tests and per-layer timing totals."""
    lines: list[str] = ["=== Top Slowest Tests ==="]
    sorted_entries = sorted(entries, key=lambda item: item[0], reverse=True)
    if not sorted_entries:
        lines.append("(no test timings recorded)")
    else:
        for duration, label, layer in sorted_entries[:top_n]:
            lines.append(f"{duration:8.3f}s  [{layer}] {redact_text(label)}")

    lines.append("")
    lines.append("=== Per-Layer Timing Totals ===")
    totals: dict[str, float] = defaultdict(float)
    counts: dict[str, int] = defaultdict(int)
    for duration, _, layer in entries:
        totals[layer] += duration
        counts[layer] += 1
    if not totals:
        lines.append("(none)")
    else:
        for layer in sorted(totals):
            lines.append(f"{layer:16s} {totals[layer]:8.3f}s ({counts[layer]} test(s))")
    return "\n".join(lines) + "\n"


def _atomic_write_text(path: Path, content: str) -> None:
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(3)}"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def build_summary_payload(
    *,
    run_id: str,
    started_at: str,
    duration_sec: float,
    exit_code: int,
    python_exit_code: int | None,
    js_exit_code: int | None,
    profile: str,
    layers: list[str],
    domains: list[str],
    without_e2e: bool,
    extra_args: list[str],
    marker_expression: str,
    effective_marker_expression: str,
    shard_spec: str,
    domain_unclassified_count: int,
    python_workers: str,
    browser_workers: str,
    timeout_sec: int | None,
    capabilities: dict[str, dict[str, Any]],
    python_counts: dict[str, int],
    js_counts: dict[str, int],
    node_version: str | None = None,
) -> dict[str, Any]:
    """Assemble the canonical ``summary.json`` payload and scrub it through ``towaflow.infra.redaction``."""
    shard_obj: dict[str, int] | None = None
    if shard_spec and shard_spec != "none":
        idx, total = parse_shard(shard_spec)
        shard_obj = {"index": idx, "total": total}

    total_counts = {
        key: int(python_counts.get(key, 0)) + int(js_counts.get(key, 0))
        for key in ("selected", "executed", "passed", "failed", "skipped", "blocked", "deselected", "timed_out")
    }

    raw: dict[str, Any] = {
        "run_id": run_id,
        "started_at": started_at,
        "duration_sec": round(max(0.0, duration_sec), 3),
        "exit_code": exit_code,
        "runtime_exit_codes": {
            "python": python_exit_code,
            "js": js_exit_code,
        },
        "profile": profile,
        "filters": {
            "layers": layers,
            "domains": domains,
            "without_e2e": without_e2e,
            "extra_args": sanitize_extra_args(extra_args),
        },
        "marker_expression": marker_expression,
        "effective_marker_expression": effective_marker_expression,
        "shard": shard_obj,
        "domain_unclassified_count": domain_unclassified_count,
        "python_version": platform_mod.python_version(),
        "node_version": node_version,
        "platform": platform_mod.platform(),
        "workers": {
            "python": python_workers,
            "browser": browser_workers,
        },
        "timeout_sec": timeout_sec,
        "capabilities": capabilities,
        "counts": {
            "total": total_counts,
            "python": python_counts,
            "js": js_counts,
        },
    }
    return redact_value(raw)


def _load_plan_data(plan_path: Path | None, run_python: bool) -> dict[str, Any]:
    if run_python and plan_path is not None and plan_path.exists():
        return json.loads(plan_path.read_text(encoding="utf-8"))
    return {
        "selected": 0,
        "deselected": 0,
        "by_layer": {},
        "by_tier": {},
        "domain_unclassified_count": 0,
        "required_capabilities": {cap: 0 for cap in sorted(ALL_CAPABILITIES)},
        "capability_sets": [],
    }


def _cmd_plan(args: argparse.Namespace) -> int:
    data = _load_plan_data(Path(args.plan_json) if args.plan_json else None, args.run_python == 1)
    needed = {cap for cap, count in data.get("required_capabilities", {}).items() if int(count) > 0}
    avail = probe_capabilities(needed=needed)
    capabilities, py_blocked, js_blocked, _ = evaluate_capabilities(data, args.js_count, avail)
    total_selected = int(data["selected"]) + args.js_count
    total_blocked = py_blocked + js_blocked

    print("=== TowaFlow Test Plan ===")
    print(f"Profile:    {args.profile}")
    print(f"Layers:     {args.layers}")
    print(f"Domains:    {args.domains}")
    print(f"Shard:      {args.shard}")
    print(f"Workers:    {args.workers}")
    if args.run_python == 1:
        print(f"Pytest -m:  {args.marker_expr}")
    else:
        print("Pytest -m:  (not invoked; Python runtime excluded)")
    print()
    print("Selected counts:")
    print(f"  python:   {data['selected']}")
    print(f"  js:       {args.js_count}")
    print(f"  total:    {total_selected}")
    print(f"  deselected (python):       {data['deselected']}")
    print(f"  domain_unclassified_count: {data['domain_unclassified_count']}")
    if data["by_layer"]:
        print("  by_layer: " + ", ".join(f"{k}={v}" for k, v in data["by_layer"].items()))
    if data["by_tier"]:
        print("  by_tier:  " + ", ".join(f"{k}={v}" for k, v in data["by_tier"].items()))
    print()
    print("Capabilities:")
    for cap in sorted(capabilities):
        info = capabilities[cap]
        status = "available" if info["available"] else "missing"
        req_label = "required" if info["required"] else "not-required"
        print(
            f"  {cap:26s} {status:9s} "
            f"({req_label}, tests={info['selected_count']}, capability_blocked_count={info['blocked_count']})"
        )
    print(f"Total capability_blocked_count: {total_blocked}")

    if total_selected == 0:
        print("ERROR: Test Plan selected 0 tests.", file=sys.stderr)
        return 5
    if args.strict == 1 and total_blocked > 0:
        print(
            f"ERROR: --strict failed because {total_blocked} selected test(s) are blocked by missing capabilities.",
            file=sys.stderr,
        )
        return 1
    return 0


def _cmd_preflight(args: argparse.Namespace) -> int:
    data = _load_plan_data(Path(args.plan_json) if args.plan_json else None, args.run_python == 1)
    needed = {cap for cap, count in data.get("required_capabilities", {}).items() if int(count) > 0}
    avail = probe_capabilities(needed=needed)
    capabilities, py_blocked, js_blocked, missing_py_caps = evaluate_capabilities(data, args.js_count, avail)
    py_selected = int(data["selected"])
    total_selected = py_selected + args.js_count
    decision = resolve_blocked_decision(
        total_selected=total_selected,
        python_selected=py_selected,
        python_blocked=py_blocked,
        js_selected=args.js_count,
        js_blocked=js_blocked,
        strict=args.strict == 1,
        allow_blocked=args.allow_blocked == 1,
        missing_python_caps=missing_py_caps,
    )
    out = {
        "capabilities": capabilities,
        "python_selected": py_selected,
        "python_deselected": int(data["deselected"]),
        "python_blocked": py_blocked,
        "js_selected": args.js_count,
        "js_blocked": js_blocked,
        "domain_unclassified_count": int(data["domain_unclassified_count"]),
        "node_version": probe_node_version(),
        "decision": decision,
    }
    Path(args.out_json).write_text(json.dumps(out, indent=2), encoding="utf-8")
    return 0


def _cmd_prepare(args: argparse.Namespace) -> int:
    run_dir = prepare_run_dir(Path(args.results_root), owner_pid=args.owner_pid)
    print(run_dir.name)
    return 0


def _cmd_finalize(args: argparse.Namespace) -> int:
    results_root = Path(args.results_root)
    run_dir = Path(args.run_dir)
    preflight = json.loads(Path(args.preflight_json).read_text(encoding="utf-8"))

    py_junit_counts, py_entries = parse_junit_xml(run_dir / "junit-python.xml", runtime="python")
    js_junit_counts, js_entries = parse_junit_xml(run_dir / "junit-js.xml", runtime="js")

    python_counts = {
        "selected": int(preflight["python_selected"]),
        "executed": py_junit_counts["executed"],
        "passed": py_junit_counts["passed"],
        "failed": py_junit_counts["failed"],
        "skipped": py_junit_counts["skipped"],
        "blocked": int(preflight["python_blocked"]),
        "deselected": int(preflight["python_deselected"]),
        "timed_out": py_junit_counts["timed_out"],
    }
    js_counts = {
        "selected": int(preflight["js_selected"]),
        "executed": js_junit_counts["executed"],
        "passed": js_junit_counts["passed"],
        "failed": js_junit_counts["failed"],
        "skipped": js_junit_counts["skipped"],
        "blocked": int(preflight["js_blocked"]),
        "deselected": 0,
        "timed_out": js_junit_counts["timed_out"],
    }

    durations_text = render_durations_report([*py_entries, *js_entries])
    _atomic_write_text(run_dir / "durations.txt", durations_text)

    timeout_env = os.environ.get("TOWAFLOW_TEST_TIMEOUT", "").strip()
    timeout_sec = int(timeout_env) if timeout_env.isdigit() else None

    layers = [item for item in args.layers.split(",") if item and item != "all"]
    domains = [item for item in args.domains.split(",") if item and item != "all"]
    extra_args = json.loads(args.extra_args_json) if args.extra_args_json else []
    py_rc = None if args.python_exit_code == "none" else int(args.python_exit_code)
    js_rc = None if args.js_exit_code == "none" else int(args.js_exit_code)

    summary = build_summary_payload(
        run_id=run_dir.name,
        started_at=args.started_at,
        duration_sec=args.duration_sec,
        exit_code=args.exit_code,
        python_exit_code=py_rc,
        js_exit_code=js_rc,
        profile=args.profile,
        layers=layers,
        domains=domains,
        without_e2e=args.without_e2e == 1,
        extra_args=extra_args,
        marker_expression=args.marker_expr,
        effective_marker_expression=args.effective_marker_expr,
        shard_spec=args.shard,
        domain_unclassified_count=int(preflight["domain_unclassified_count"]),
        python_workers=args.python_workers,
        browser_workers=args.browser_workers,
        timeout_sec=timeout_sec,
        capabilities=preflight["capabilities"],
        python_counts=python_counts,
        js_counts=js_counts,
        node_version=preflight.get("node_version"),
    )
    _atomic_write_text(run_dir / "summary.json", json.dumps(summary, indent=2) + "\n")

    keep_raw = os.environ.get("TOWAFLOW_KEEP_TEST_RESULTS", "").strip()
    keep = int(keep_raw) if keep_raw.isdigit() and int(keep_raw) >= 1 else _DEFAULT_KEEP_RESULTS
    finalize_run_dir(results_root, run_dir, keep=keep)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tests.support.reporting")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_plan = sub.add_parser("plan")
    p_plan.add_argument("--plan-json", default="")
    p_plan.add_argument("--profile", required=True)
    p_plan.add_argument("--marker-expr", required=True)
    p_plan.add_argument("--layers", required=True)
    p_plan.add_argument("--domains", required=True)
    p_plan.add_argument("--shard", required=True)
    p_plan.add_argument("--workers", required=True)
    p_plan.add_argument("--run-python", type=int, required=True)
    p_plan.add_argument("--js-count", type=int, required=True)
    p_plan.add_argument("--strict", type=int, required=True)
    p_plan.set_defaults(func=_cmd_plan)

    p_pre = sub.add_parser("preflight")
    p_pre.add_argument("--plan-json", default="")
    p_pre.add_argument("--run-python", type=int, required=True)
    p_pre.add_argument("--js-count", type=int, required=True)
    p_pre.add_argument("--strict", type=int, required=True)
    p_pre.add_argument("--allow-blocked", type=int, required=True)
    p_pre.add_argument("--out-json", required=True)
    p_pre.set_defaults(func=_cmd_preflight)

    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("--results-root", required=True)
    p_prep.add_argument("--owner-pid", type=int, default=None)
    p_prep.set_defaults(func=_cmd_prepare)

    p_fin = sub.add_parser("finalize")
    p_fin.add_argument("--results-root", required=True)
    p_fin.add_argument("--run-dir", required=True)
    p_fin.add_argument("--preflight-json", required=True)
    p_fin.add_argument("--started-at", required=True)
    p_fin.add_argument("--duration-sec", type=float, required=True)
    p_fin.add_argument("--exit-code", type=int, required=True)
    p_fin.add_argument("--python-exit-code", required=True)
    p_fin.add_argument("--js-exit-code", required=True)
    p_fin.add_argument("--profile", required=True)
    p_fin.add_argument("--layers", required=True)
    p_fin.add_argument("--domains", required=True)
    p_fin.add_argument("--without-e2e", type=int, required=True)
    p_fin.add_argument("--extra-args-json", default="[]")
    p_fin.add_argument("--marker-expr", required=True)
    p_fin.add_argument("--effective-marker-expr", required=True)
    p_fin.add_argument("--shard", required=True)
    p_fin.add_argument("--python-workers", required=True)
    p_fin.add_argument("--browser-workers", required=True)
    p_fin.set_defaults(func=_cmd_finalize)

    parsed = parser.parse_args(argv)
    return int(parsed.func(parsed))


if __name__ == "__main__":
    raise SystemExit(main())
