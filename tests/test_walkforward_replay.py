from datetime import datetime, timezone

import pytest

import atl_replay.walkforward as walkforward
from atl_replay.ledger import ReplayEvent
from atl_replay.replay import CohortReplayResult, SymbolReplayResult
from atl_replay.walkforward import (
    WalkForwardWindow,
    WalkForwardWindowReplay,
    build_walk_forward_windows,
    run_walk_forward_cohort,
)


UTC = timezone.utc


def make_pending_event():
    return ReplayEvent(
        replay_version="0.2",
        family="Trend Reversal",
        horizon_hours=336,
        symbol="BTCUSDT",
        signal_time_ms=1_790_000_000_000,
        entry_time_ms=1_790_000_000_000,
        exit_time_ms=None,
        status="MATURITY_PENDING",
        rejection_reason=None,
        raw_entry=100.0,
        raw_exit=None,
        stop=95.0,
        target=110.0,
        exit_reason=None,
        gross_return=None,
        net_return=None,
        fee_bps_per_side=10,
        slippage_bps_per_side=10,
        btc_regime="Bull",
        asset_volatility_regime="Normal",
        btc_benchmark_return=None,
        eth_benchmark_return=None,
        dataset_hash="fixture",
    )


def empty_replay():
    return CohortReplayResult(
        symbols=("BTCUSDT", "ETHUSDT"),
        runs=(),
        errors=(),
        total_events=0,
        benchmark_issue_count=0,
        ledger_sha256="empty",
    )


def test_run_walk_forward_cohort_runs_all_three_periods_per_window(monkeypatch):
    windows = build_walk_forward_windows(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2027, 1, 1, tzinfo=UTC),
    )
    calls = []

    def fake_runner(cohort_data, **kwargs):
        calls.append(kwargs)
        return empty_replay()

    monkeypatch.setattr(walkforward, "run_cohort_replay", fake_runner)
    result = run_walk_forward_cohort(
        object(),
        windows,
        symbols=("BTCUSDT", "ETHUSDT"),
    )

    assert result.complete
    assert len(result.windows) == 5
    assert len(calls) == 15
    assert calls[0]["oos_start_ms"] == int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1000)
    assert calls[0]["oos_end_ms"] == int(datetime(2026, 7, 1, tzinfo=UTC).timestamp() * 1000)
    assert calls[1]["oos_start_ms"] == int(datetime(2026, 7, 1, tzinfo=UTC).timestamp() * 1000)
    assert calls[1]["oos_end_ms"] == int(datetime(2026, 8, 1, tzinfo=UTC).timestamp() * 1000)
    assert calls[2]["oos_start_ms"] == int(datetime(2026, 8, 1, tzinfo=UTC).timestamp() * 1000)
    assert calls[2]["oos_end_ms"] == int(datetime(2026, 9, 1, tzinfo=UTC).timestamp() * 1000)
    assert calls[0]["horizons"] == (24, 336)
    assert calls[0]["slippage_scenarios"] == (5, 10, 20)


def test_pending_14_day_event_prevents_walk_forward_completion():
    window = build_walk_forward_windows(
        datetime(2026, 1, 1, tzinfo=UTC),
        datetime(2026, 9, 1, tzinfo=UTC),
    )[0]
    pending = make_pending_event()
    run = SymbolReplayResult(
        symbol="BTCUSDT",
        horizon_hours=336,
        slippage_bps_per_side=10,
        raw_signal_count=1,
        cooldown_rejected_count=0,
        events=(pending,),
        benchmark_issues=(),
        ledger_sha256="pending",
    )
    replay = CohortReplayResult(
        symbols=("BTCUSDT", "ETHUSDT"),
        runs=(run,),
        errors=(),
        total_events=1,
        benchmark_issue_count=0,
        ledger_sha256="pending",
    )
    result = WalkForwardWindowReplay(\n        window=window,\n        development_replay=replay,\n        validation_replay=empty_replay(),\n        test_replay=empty_replay(),\n    )

    assert result.maturity_pending_events == 1
    assert not result.complete


def test_rejects_overlapping_or_noncontiguous_internal_periods():
    invalid = WalkForwardWindow(
        index=0,
        development_start_utc="2026-01-01T00:00:00+00:00",
        development_end_utc_exclusive="2026-07-01T00:00:00+00:00",
        validation_start_utc="2026-07-02T00:00:00+00:00",
        validation_end_utc_exclusive="2026-08-01T00:00:00+00:00",
        test_start_utc="2026-08-01T00:00:00+00:00",
        test_end_utc_exclusive="2026-09-01T00:00:00+00:00",
    )
    with pytest.raises(ValueError, match="contiguous"):
        run_walk_forward_cohort(object(), (invalid,))


def test_rejects_non_utc_window_boundary():
    invalid = WalkForwardWindow(
        index=0,
        development_start_utc="2026-01-01T00:00:00+00:00",
        development_end_utc_exclusive="2026-07-01T00:00:00+00:00",
        validation_start_utc="2026-07-01T00:00:00+00:00",
        validation_end_utc_exclusive="2026-08-01T00:00:00+00:00",
        test_start_utc="2026-08-01T03:00:00+03:00",
        test_end_utc_exclusive="2026-09-01T00:00:00+00:00",
    )
    with pytest.raises(ValueError, match="UTC"):
        run_walk_forward_cohort(object(), (invalid,))
