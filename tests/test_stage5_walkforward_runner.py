from datetime import datetime, timezone

from atl_replay.ledger import ReplayEvent
from atl_replay.walkforward import build_stage5_walk_forward_windows
from scripts.run_stage5_walkforward import (
    HISTORY_END,
    WINDOW_END,
    WINDOW_START,
    build_fold_summaries,
)


UTC = timezone.utc


def make_event(signal_time, *, family="Momentum + Volume Expansion", horizon=24, slippage=5, symbol="BTCUSDT"):
    timestamp = int(datetime.fromisoformat(signal_time).timestamp() * 1000)
    return ReplayEvent(
        replay_version="0.2",
        family=family,
        horizon_hours=horizon,
        symbol=symbol,
        signal_time_ms=timestamp,
        entry_time_ms=timestamp,
        exit_time_ms=timestamp + 3_600_000,
        status="CLOSED",
        rejection_reason=None,
        raw_entry=100.0,
        raw_exit=101.0,
        stop=98.0,
        target=104.0,
        exit_reason="TARGET",
        gross_return=0.01,
        net_return=0.008,
        fee_bps_per_side=10,
        slippage_bps_per_side=slippage,
        btc_regime="Bull",
        asset_volatility_regime="Normal",
        btc_benchmark_return=0.005,
        eth_benchmark_return=0.004,
        dataset_hash="fixture-hash",
        r_multiple=0.4,
    )


def test_stage5_walkforward_dates_match_frozen_five_folds():
    windows = build_stage5_walk_forward_windows(WINDOW_START, WINDOW_END)
    assert len(windows) == 5
    assert windows[0].test_start_utc == "2026-07-17T00:00:00+00:00"
    assert windows[-1].test_end_utc_exclusive == "2026-12-17T00:00:00+00:00"
    assert HISTORY_END >= datetime(2026, 12, 31, 1, tzinfo=UTC)


def test_fold_summaries_assign_boundary_events_to_next_half_open_fold():
    windows = build_stage5_walk_forward_windows(WINDOW_START, WINDOW_END)
    events = [
        make_event("2026-08-16T23:00:00+00:00"),
        make_event("2026-08-17T00:00:00+00:00"),
    ]
    summaries = build_fold_summaries(events, windows)

    assert len(summaries) == 5 * 5 * 2 * 3
    selected = [
        row for row in summaries
        if row["family"] == "Momentum + Volume Expansion"
        and row["horizon_hours"] == 24
        and row["slippage_bps_per_side"] == 5
    ]
    assert selected[0]["events_total"] == 1
    assert selected[0]["closed"] == 1
    assert selected[1]["events_total"] == 1
    assert selected[1]["closed"] == 1
    assert all(row["events_total"] == 0 for row in selected[2:])
