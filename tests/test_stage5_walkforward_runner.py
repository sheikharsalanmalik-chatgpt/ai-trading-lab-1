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
    fold0 = build_fold_summaries(events, windows[0])
    fold1 = build_fold_summaries(events, windows[1])

    assert len(fold0) == 3 * 5 * 2 * 3
    assert len(fold1) == 3 * 5 * 2 * 3
    selected0 = [
        row for row in fold0
        if row["family"] == "Momentum + Volume Expansion"
        and row["horizon_hours"] == 24
        and row["slippage_bps_per_side"] == 5
    ]
    selected1 = [
        row for row in fold1
        if row["family"] == "Momentum + Volume Expansion"
        and row["horizon_hours"] == 24
        and row["slippage_bps_per_side"] == 5
    ]
    assert selected0[0]["phase"] == "development" and selected0[0]["events_total"] == 0
    assert selected0[1]["phase"] == "validation" and selected0[1]["events_total"] == 0
    assert selected0[2]["phase"] == "test" and selected0[2]["events_total"] == 1
    assert selected1[0]["phase"] == "development" and selected1[0]["events_total"] == 0
    assert selected1[1]["phase"] == "validation" and selected1[1]["events_total"] == 1
    assert selected1[2]["phase"] == "test" and selected1[2]["events_total"] == 1
