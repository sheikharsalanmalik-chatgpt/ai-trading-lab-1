import pytest

from atl_replay.engine import Candle
from atl_replay.manifest import build_manifest, manifest_json
from atl_replay.ledger import ReplayEvent, canonical_event_json, ledger_sha256


def candles():
    return [
        Candle(0, 10, 11, 9, 10.5, 10, 1000, 59_999),
        Candle(60_000, 10.5, 12, 10, 11.5, 12, 1200, 119_999),
    ]


def event(**overrides):
    values = dict(
        replay_version="0.2", family="Momentum + Volume Expansion",
        horizon_hours=24, symbol="BTCUSDT", signal_time_ms=0,
        entry_time_ms=60_000, exit_time_ms=120_000, status="CLOSED",
        rejection_reason=None, raw_entry=10.5, raw_exit=11.5,
        stop=9.0, target=13.5, exit_reason="TIME_EXIT",
        gross_return=11.5/10.5-1, net_return=0.08,
        fee_bps_per_side=10, slippage_bps_per_side=10,
        btc_regime="Bull", asset_volatility_regime="Normal",
        btc_benchmark_return=0.02, eth_benchmark_return=0.03,
        dataset_hash="abc123", r_multiple=0.5,
    )
    values.update(overrides)
    return ReplayEvent(**values)


def test_manifest_is_deterministic():
    args = dict(symbol="BTCUSDT", interval="1h", source="fixture",
                retrieved_at_utc="2026-12-30T00:00:00Z",
                rows=candles(), interval_ms=60_000)
    first, second = build_manifest(**args), build_manifest(**args)
    assert first == second
    assert first.content_sha256
    assert first.manifest_sha256
    assert '"symbol":"BTCUSDT"' in manifest_json(first)


def test_manifest_records_gaps_instead_of_filling():
    rows = [candles()[0], Candle(180_000, 11, 12, 10, 11, 10, 1000, 239_999)]
    result = build_manifest(symbol="BTCUSDT", interval="1h", source="fixture",
                            retrieved_at_utc="2026-12-30T00:00:00Z",
                            rows=rows, interval_ms=60_000)
    assert result.gap_count == 1
    assert result.gaps == ((0, 180_000),)


def test_ledger_hash_is_stable():
    assert ledger_sha256([event()]) == ledger_sha256([event()])


def test_ledger_hash_changes_when_event_changes():
    assert ledger_sha256([event()]) != ledger_sha256([event(net_return=0.07)])


def test_closed_event_requires_execution_fields():
    with pytest.raises(ValueError, match="closed event requires"):
        canonical_event_json(event(exit_time_ms=None))


def test_event_rejects_unknown_horizon():
    with pytest.raises(ValueError, match="horizon_hours"):
        canonical_event_json(event(horizon_hours=48))
