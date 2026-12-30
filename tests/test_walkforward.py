from datetime import datetime, timezone
from types import SimpleNamespace

import atl_replay.walkforward as walkforward_module
from atl_replay.quality import MarketQualityPolicy
from atl_replay.walkforward import run_walk_forward_cohort

import pytest

from atl_replay.walkforward import build_walk_forward_windows


UTC = timezone.utc


def test_twelve_month_range_produces_five_rolling_6_1_1_windows():
    windows = build_walk_forward_windows(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
    )
    assert len(windows) == 5
    assert windows[0].development_start_utc == "2026-01-01T00:00:00+00:00"
    assert windows[0].development_end_utc_exclusive == "2026-07-01T00:00:00+00:00"
    assert windows[0].validation_start_utc == "2026-07-01T00:00:00+00:00"
    assert windows[0].test_start_utc == "2026-08-01T00:00:00+00:00"
    assert windows[0].test_end_utc_exclusive == "2026-09-01T00:00:00+00:00"
    assert windows[-1].development_start_utc == "2026-05-01T00:00:00+00:00"
    assert windows[-1].test_end_utc_exclusive == "2027-01-01T00:00:00+00:00"


def test_walk_forward_windows_are_half_open_and_advance_monthly():
    windows = build_walk_forward_windows(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 11, 1, tzinfo=UTC),
    )
    assert len(windows) == 3
    assert windows[1].development_start_utc == "2026-02-01T00:00:00+00:00"
    assert windows[1].development_end_utc_exclusive == windows[1].validation_start_utc
    assert windows[1].validation_end_utc_exclusive == windows[1].test_start_utc


@pytest.mark.parametrize("start,end", [
    (datetime(2026, 1, 2, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
    (datetime(2026, 1, 1), datetime(2027, 1, 1)),
    (datetime(2026, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC).replace(hour=1)),
])
def test_rejects_non_month_start_or_naive_bounds(start, end):
    with pytest.raises(ValueError):
        build_walk_forward_windows(start, end)


@pytest.mark.parametrize("kwargs", [
    {"development_months": 0},
    {"validation_months": -1},
    {"test_months": 1.5},
    {"step_months": True},
])
def test_rejects_non_positive_or_non_integer_window_lengths(kwargs):
    with pytest.raises(ValueError):
        build_walk_forward_windows(
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2027, 1, 1, tzinfo=UTC),
            **kwargs,
        )


def test_rejects_invalid_window_lengths():
    with pytest.raises(ValueError):
        build_walk_forward_windows(
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2027, 1, 1, tzinfo=UTC),
            step_months=0,
        )


def test_rejects_non_datetime_bounds():
    with pytest.raises(ValueError):
        build_walk_forward_windows("2026-01-01", datetime(2027, 1, 1, tzinfo=UTC))


def test_walk_forward_passes_quality_evidence_to_each_period(monkeypatch):
    windows = build_walk_forward_windows(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 9, 1, tzinfo=UTC),
    )
    evidence = {("ABCUSDT", 123): object()}
    policy = MarketQualityPolicy(
        min_quote_turnover_usd_24h=1_000_000,
        max_spread_bps=30,
        min_bid_depth_usd=25_000,
        min_ask_depth_usd=25_000,
        max_snapshot_age_seconds=300,
        max_next_30d_unlock_pct_circulating=2.0,
    )
    calls = []

    def fake_replay(data, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            complete=True, errors=(), benchmark_issue_count=0, runs=(), total_events=0
        )

    monkeypatch.setattr(walkforward_module, "run_cohort_replay", fake_replay)
    result = run_walk_forward_cohort(
        object(),
        windows[:1],
        quality_evidence_by_signal=evidence,
        quality_policy=policy,
    )
    assert result.complete
    assert len(calls) == 3
    assert all(call["quality_evidence_by_signal"] is evidence for call in calls)
    assert all(call["quality_policy"] is policy for call in calls)
