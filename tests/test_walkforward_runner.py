from datetime import datetime, timezone

import pytest

from atl_replay.walkforward import (
    WalkForwardCohortResult,
    WalkForwardWindowReplay,
    build_walk_forward_windows,
)
from scripts.run_stage5_walkforward import (
    DEFAULT_HISTORY_END,
    DEFAULT_HISTORY_START,
    DEFAULT_WINDOW_END,
    DEFAULT_WINDOW_START,
    build_summaries,
    parse_utc,
)
from atl_replay.replay import CohortReplayResult


UTC = timezone.utc


def empty_replay():
    return CohortReplayResult(
        symbols=("BTCUSDT", "ETHUSDT"),
        runs=(),
        errors=(),
        total_events=0,
        benchmark_issue_count=0,
        ledger_sha256="empty",
    )


def test_default_walkforward_period_is_twelve_months_before_frozen_oos():
    start = parse_utc(DEFAULT_WINDOW_START, "window-start")
    end = parse_utc(DEFAULT_WINDOW_END, "window-end")
    history_start = parse_utc(DEFAULT_HISTORY_START, "history-start")
    history_end = parse_utc(DEFAULT_HISTORY_END, "history-end")

    assert (end - start).days == 365
    assert (start - history_start).days >= 90
    assert (history_end - end).days >= 15
    assert end <= datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


def test_summary_preserves_all_zero_event_family_horizon_cost_periods():
    windows = build_walk_forward_windows(
        datetime(2025, 10, 1, tzinfo=UTC),
        datetime(2026, 10, 1, tzinfo=UTC),
    )
    empty = empty_replay()
    result = WalkForwardCohortResult(windows=tuple(
        WalkForwardWindowReplay(
            window=window,
            development_replay=empty,
            validation_replay=empty,
            test_replay=empty,
        )
        for window in windows
    ))

    summaries = build_summaries(result)
    assert len(windows) == 5
    assert len(summaries) == 5 * 3 * 5 * 2 * 3
    assert {row["period"] for row in summaries} == {"development", "validation", "test"}
    assert all(row["events_total"] == 0 for row in summaries)
    assert all(row["profit_factor"] is None for row in summaries)


@pytest.mark.parametrize("value", [
    "2026-01-01T00:00:00",
    "2026-01-01T03:00:00+03:00",
    "not-a-date",
])
def test_cli_timestamp_parser_requires_explicit_utc(value):
    with pytest.raises(ValueError):
        parse_utc(value, "test-bound")
