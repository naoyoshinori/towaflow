"""Unit tests for UTC clock helpers and centralized test clock overriding."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from towaflow.infra.clock import format_utc, now_utc, override_clock, utc_now

pytestmark = [pytest.mark.domain_platform, pytest.mark.quick]


def test_override_clock_replaces_utc_now_and_now_utc_and_restores_on_exit() -> None:
    fixed = datetime(2026, 12, 19, 1, 2, 3, 456_789, tzinfo=UTC)
    with override_clock(lambda: fixed):
        assert utc_now() == fixed
        assert now_utc() == "2026-12-19T01:02:03.456Z"

    # Restored to live system UTC clock.
    assert now_utc() != "2026-12-19T01:02:03.456Z"


def test_override_clock_normalizes_non_utc_offset_and_supports_nesting() -> None:
    jst = timezone(timedelta(hours=9))
    outer = datetime(2026, 12, 19, 9, 0, 0, tzinfo=jst)
    inner = datetime(2026, 12, 20, 0, 0, 0, tzinfo=UTC)

    with override_clock(lambda: outer):
        assert now_utc() == "2026-12-19T00:00:00.000Z"
        with override_clock(lambda: inner):
            assert now_utc() == "2026-12-20T00:00:00.000Z"
        assert now_utc() == "2026-12-19T00:00:00.000Z"


def test_override_clock_restores_on_exception_and_rejects_naive_datetime() -> None:
    fixed = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    with pytest.raises(RuntimeError, match="boom"), override_clock(lambda: fixed):
        assert now_utc() == format_utc(fixed)
        raise RuntimeError("boom")

    assert now_utc() != "2026-01-01T00:00:00.000Z"

    with override_clock(lambda: datetime(2026, 1, 1, 0, 0, 0)), pytest.raises(ValueError, match="time zone"):
        utc_now()
