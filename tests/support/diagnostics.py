"""Failure-only diagnostic capture and secret redaction.

Specification: docs/design/testing.md.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import tempfile
import unittest
import zipfile
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from towaflow.infra.redaction import MASK, is_sensitive_name, redact_text

_SLUG_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_SLUG_LEN = 120
_DEFAULT_LOG_TAIL_BYTES = 65_536

ALLOWED_TRACE_TEXT_EXTENSIONS = frozenset(
    {
        ".trace",
        ".network",
        ".stacks",
        ".html",
        ".css",
        ".js",
        ".mjs",
        ".json",
        ".txt",
    }
)


def results_dir_from_env() -> Path | None:
    """Return the active run's ``.test-results/<run-id>/`` directory if ``TOWAFLOW_TEST_RESULTS_DIR`` is set."""
    raw = os.environ.get("TOWAFLOW_TEST_RESULTS_DIR", "").strip()
    return Path(raw) if raw else None


def nodeid_slug(nodeid: str) -> str:
    """Convert a pytest nodeid into a deterministic, collision-resistant filesystem directory slug."""
    cleaned = _SLUG_UNSAFE.sub("_", nodeid).strip("._-") or "test"
    if len(cleaned) <= _MAX_SLUG_LEN:
        return cleaned
    digest = hashlib.sha256(nodeid.encode("utf-8")).hexdigest()[:10]
    prefix = cleaned[: _MAX_SLUG_LEN - 11].rstrip("._-")
    return f"{prefix}_{digest}"


def failure_dir_for(nodeid: str, *, results_dir: Path | None = None) -> Path | None:
    """Return ``<results_dir>/failures/<slug>`` without creating it on disk."""
    base = results_dir if results_dir is not None else results_dir_from_env()
    if base is None:
        return None
    return base / "failures" / nodeid_slug(nodeid)


def _expand_secrets(extra_secrets: Iterable[str]) -> tuple[str, ...]:
    expanded: list[str] = []
    seen: set[str] = set()
    for secret in extra_secrets:
        if not isinstance(secret, str) or len(secret) < 6:
            continue
        for variant in (secret, quote(secret, safe="")):
            if len(variant) >= 6 and variant not in seen:
                seen.add(variant)
                expanded.append(variant)
    expanded.sort(key=len, reverse=True)
    return tuple(expanded)


def redact_diagnostic_text(text: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub secrets from diagnostic text using ``towaflow.infra.redaction`` plus runtime-known secret literals."""
    if not text:
        return text
    scrubbed = redact_text(text)
    for secret in _expand_secrets(extra_secrets):
        scrubbed = scrubbed.replace(secret, MASK)
    return scrubbed


def _scrub_json_value(value: Any, *, expanded_secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return redact_diagnostic_text(value, extra_secrets=expanded_secrets)
    if isinstance(value, list):
        return [_scrub_json_value(item, expanded_secrets=expanded_secrets) for item in value]
    if isinstance(value, dict):
        name_field = value.get("name")
        if isinstance(name_field, str) and "value" in value and is_sensitive_name(name_field):
            scrubbed_dict: dict[str, Any] = {}
            for k, v in value.items():
                if k == "value" and v is not None:
                    scrubbed_dict[k] = MASK
                else:
                    scrubbed_dict[k] = _scrub_json_value(v, expanded_secrets=expanded_secrets)
            return scrubbed_dict

        out: dict[str, Any] = {}
        for k, v in value.items():
            if k == "cookies" and isinstance(v, list):
                scrubbed_cookies = []
                for cookie in v:
                    if isinstance(cookie, dict):
                        entry = {
                            ck: (
                                MASK
                                if ck == "value" and cv is not None
                                else _scrub_json_value(cv, expanded_secrets=expanded_secrets)
                            )
                            for ck, cv in cookie.items()
                        }
                        scrubbed_cookies.append(entry)
                    else:
                        scrubbed_cookies.append(_scrub_json_value(cookie, expanded_secrets=expanded_secrets))
                out[k] = scrubbed_cookies
            elif isinstance(k, str) and is_sensitive_name(k) and v is not None:
                out[k] = MASK
            else:
                out[k] = _scrub_json_value(v, expanded_secrets=expanded_secrets)
        return out
    return value


def _scrub_structured_or_plain_text(filename: str, text: str, *, expanded_secrets: tuple[str, ...]) -> str:
    lower = filename.lower()
    if lower.endswith((".trace", ".network", ".stacks")):
        out_lines: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                out_lines.append(line)
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                out_lines.append(redact_diagnostic_text(line, extra_secrets=expanded_secrets))
                continue
            scrubbed_obj = _scrub_json_value(parsed, expanded_secrets=expanded_secrets)
            out_lines.append(json.dumps(scrubbed_obj, separators=(",", ":"), ensure_ascii=False))
        trailing = "\n" if text.endswith("\n") else ""
        return "\n".join(out_lines) + trailing

    if lower.endswith(".json"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return redact_diagnostic_text(text, extra_secrets=expanded_secrets)
        scrubbed_obj = _scrub_json_value(parsed, expanded_secrets=expanded_secrets)
        return json.dumps(scrubbed_obj, separators=(",", ":"), ensure_ascii=False)

    return redact_diagnostic_text(text, extra_secrets=expanded_secrets)


def _is_allowed_trace_entry(filename: str) -> bool:
    """Allow only non-screencast files whose lowercased suffix is in ``ALLOWED_TRACE_TEXT_EXTENSIONS``."""
    posix_path = PurePosixPath(filename.replace("\\", "/"))
    if any(part.lower() == "screencast" for part in posix_path.parts):
        return False
    return posix_path.suffix.lower() in ALLOWED_TRACE_TEXT_EXTENSIONS


def scrub_trace_zip(raw_zip: Path, dest_zip: Path, *, extra_secrets: Iterable[str] = ()) -> Path:
    """Rewrite a Playwright trace ZIP keeping only non-empty, scrubbed, allowlisted UTF-8 text files."""
    expanded = _expand_secrets(extra_secrets)
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = dest_zip.parent / f".{dest_zip.name}.tmp.{os.getpid()}.{secrets.token_hex(3)}"
    try:
        with (
            zipfile.ZipFile(raw_zip, "r") as src,
            zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as dst,
        ):
            for info in src.infolist():
                if info.is_dir() or not _is_allowed_trace_entry(info.filename):
                    continue
                data = src.read(info.filename)
                if not data:
                    continue
                try:
                    decoded = data.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                scrubbed_text = _scrub_structured_or_plain_text(info.filename, decoded, expanded_secrets=expanded)
                scrubbed_bytes = scrubbed_text.encode("utf-8")
                if not scrubbed_bytes:
                    continue
                out_info = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
                out_info.compress_type = zipfile.ZIP_DEFLATED
                dst.writestr(out_info, scrubbed_bytes)
        os.replace(tmp_zip, dest_zip)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_zip.unlink()
        raise
    return dest_zip


def _non_failure_exc_types() -> tuple[type[BaseException], ...]:
    types: list[type[BaseException]] = [unittest.SkipTest]
    with contextlib.suppress(ImportError):
        import pytest

        types.append(pytest.skip.Exception)
        types.append(pytest.xfail.Exception)
    return tuple(types)


def _is_non_failure_outcome_exc(exc_entry: Any) -> bool:
    exc_type = getattr(exc_entry, "type", None)
    return isinstance(exc_type, type) and issubclass(exc_type, _non_failure_exc_types())


def unittest_case_failed(case: unittest.TestCase) -> bool:
    """Return True if ``case`` has recorded a failure or error in either pytest or stdlib unittest."""
    outcome = getattr(case, "_outcome", None)
    result = getattr(outcome, "result", None)
    if result is None:
        return False
    excinfo = getattr(result, "_excinfo", None)
    if excinfo:
        return any(not _is_non_failure_outcome_exc(entry) for entry in excinfo)
    for attr in ("errors", "failures"):
        entries = getattr(result, attr, None)
        if entries and any(entry[0] is case for entry in entries):
            return True
    return False


def unittest_case_nodeid(case: unittest.TestCase) -> str:
    """Return the pytest nodeid for ``case`` when running under pytest, falling back to ``case.id()``."""
    outcome = getattr(case, "_outcome", None)
    result = getattr(outcome, "result", None)
    nodeid = getattr(result, "nodeid", None)
    if isinstance(nodeid, str) and nodeid:
        return nodeid
    return case.id()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(3)}"
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def write_redacted_text_artifact(
    nodeid: str,
    filename: str,
    content: str,
    *,
    extra_secrets: Iterable[str] = (),
    results_dir: Path | None = None,
    append: bool = False,
) -> Path | None:
    """Persist a redacted text diagnostic file under ``failures/<slug>/<filename>``."""
    target_dir = failure_dir_for(nodeid, results_dir=results_dir)
    if target_dir is None:
        return None
    scrubbed = redact_diagnostic_text(content, extra_secrets=extra_secrets)
    target = target_dir / filename
    if append and target.is_file():
        existing = target.read_text(encoding="utf-8", errors="replace")
        scrubbed = existing.rstrip("\n") + "\n\n" + scrubbed
    _atomic_write_text(target, scrubbed)
    return target


def _resolve_daemon_log_path(daemon: Any) -> Path | None:
    candidates: list[Path] = []
    log_path = getattr(daemon, "log_path", None)
    if isinstance(log_path, Path) and log_path.is_file():
        candidates.append(log_path)

    root = getattr(daemon, "root", None)
    if isinstance(root, Path) and root.is_dir():
        for path in sorted(root.glob("daemon-*.log"), key=lambda p: p.stat().st_mtime_ns, reverse=True):
            if path.is_file() and path not in candidates:
                candidates.append(path)

    home = getattr(daemon, "home", None)
    if isinstance(home, Path):
        home_log = home / "daemon.log"
        if home_log.is_file() and home_log not in candidates:
            candidates.append(home_log)

    for candidate in candidates:
        with contextlib.suppress(OSError):
            if candidate.stat().st_size > 0:
                return candidate
    return candidates[0] if candidates else None


def capture_daemon_log_tail(
    nodeid: str,
    daemon: Any,
    *,
    extra_secrets: Iterable[str] = (),
    max_bytes: int = _DEFAULT_LOG_TAIL_BYTES,
    results_dir: Path | None = None,
) -> Path | None:
    """Copy the redacted tail of a daemon's log into ``failures/<slug>/daemon.log``."""
    target_dir = failure_dir_for(nodeid, results_dir=results_dir)
    if target_dir is None or daemon is None:
        return None

    log_path = _resolve_daemon_log_path(daemon)
    if log_path is None:
        return None

    raw = log_path.read_bytes()
    if len(raw) > max_bytes:
        raw = raw[-max_bytes:]
    text = raw.decode("utf-8", errors="replace")
    token = getattr(daemon, "token", "")
    secrets_list = list(extra_secrets)
    if isinstance(token, str) and token:
        secrets_list.append(token)
    return write_redacted_text_artifact(nodeid, "daemon.log", text, extra_secrets=secrets_list, results_dir=results_dir)


def capture_browser_failure_artifacts(
    nodeid: str,
    *,
    context: Any,
    console_lines: Iterable[str],
    extra_secrets: Iterable[str] = (),
    tracing_active: bool = False,
    results_dir: Path | None = None,
) -> dict[str, Path]:
    """Capture redacted ``console.log`` and scrubbed text-only ``browser-trace.zip`` on browser failure."""
    target_dir = failure_dir_for(nodeid, results_dir=results_dir)
    if target_dir is None:
        if tracing_active and context is not None:
            with contextlib.suppress(Exception):
                context.tracing.stop()
        return {}

    target_dir.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    secrets_tuple = tuple(extra_secrets)

    lines = list(console_lines)
    console_body = "\n".join(lines) + ("\n" if lines else "")
    console_path = write_redacted_text_artifact(
        nodeid,
        "console.log",
        console_body,
        extra_secrets=secrets_tuple,
        results_dir=results_dir,
    )
    if console_path is not None:
        written["console.log"] = console_path

    if tracing_active and context is not None:
        trace_path = target_dir / "browser-trace.zip"
        with tempfile.TemporaryDirectory(prefix="towaflow-trace-raw-") as raw_tmp:
            raw_zip = Path(raw_tmp) / "raw-trace.zip"
            with contextlib.suppress(Exception):
                context.tracing.stop(path=str(raw_zip))
                if raw_zip.is_file():
                    scrub_trace_zip(raw_zip, trace_path, extra_secrets=secrets_tuple)
                    if trace_path.is_file():
                        written["browser-trace.zip"] = trace_path

    return written
