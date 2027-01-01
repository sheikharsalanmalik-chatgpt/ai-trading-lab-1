from datetime import datetime, timezone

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


def test_stage5_uses_five_17th_anchored_rolling_6_1_1_folds():
    from atl_replay.walkforward import build_stage5_walk_forward_windows

    windows = build_stage5_walk_forward_windows(
        datetime(2025, 12, 17, tzinfo=UTC),
        datetime(2026, 12, 17, tzinfo=UTC),
    )
    assert len(windows) == 5
    assert windows[0].development_start_utc == "2025-12-17T00:00:00+00:00"
    assert windows[0].development_end_utc_exclusive == "2026-06-17T00:00:00+00:00"
    assert windows[0].validation_start_utc == "2026-06-17T00:00:00+00:00"
    assert windows[0].validation_end_utc_exclusive == "2026-07-17T00:00:00+00:00"
    assert windows[0].test_start_utc == "2026-07-17T00:00:00+00:00"
    assert windows[0].test_end_utc_exclusive == "2026-08-17T00:00:00+00:00"
    assert windows[-1].development_start_utc == "2026-04-17T00:00:00+00:00"
    assert windows[-1].test_start_utc == "2026-11-17T00:00:00+00:00"
    assert windows[-1].test_end_utc_exclusive == "2026-12-17T00:00:00+00:00"


@pytest.mark.parametrize("start,end", [
    (datetime(2025, 12, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)),
    (datetime(2025, 12, 17), datetime(2026, 12, 17, tzinfo=UTC)),
    (datetime(2025, 12, 17, tzinfo=UTC), datetime(2026, 12, 17, 1, tzinfo=UTC)),
])
def test_stage5_planner_rejects_non_17th_or_non_utc_midnight_bounds(start, end):
    from atl_replay.walkforward import build_stage5_walk_forward_windows

    with pytest.raises(ValueError):
        build_stage5_walk_forward_windows(start, end)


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
