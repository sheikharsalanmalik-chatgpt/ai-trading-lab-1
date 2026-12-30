import pytest

from atl_replay.quality import (
    MarketQualityEvidence,
    MarketQualityPolicy,
    evaluate_market_quality,
    evaluate_quality_batch,
)


NOW = 1_800_000_000_000


def policy():
    return MarketQualityPolicy(
        min_quote_turnover_usd_24h=1_000_000,
        max_spread_bps=30,
        min_bid_depth_usd=25_000,
        min_ask_depth_usd=25_000,
        max_snapshot_age_seconds=300,
        max_next_30d_unlock_pct_circulating=2.0,
    )


def evidence(**overrides):
    values = dict(
        symbol="ABCUSDT",
        signal_time_ms=NOW,
        snapshot_as_of_ms=NOW - 60_000,
        available_at_ms=NOW - 60_000,
        quote_turnover_usd_24h=2_000_000,
        spread_bps=8,
        bid_depth_usd=100_000,
        ask_depth_usd=120_000,
        token_identity_verified=True,
        circulating_supply=1_000_000,
        next_30d_unlock_pct_circulating=0.5,
        point_in_time_universe_member=True,
        source_ids=("exchange-snapshot:123", "token-unlock-source:456"),
    )
    values.update(overrides)
    return MarketQualityEvidence(**values)


def test_complete_point_in_time_evidence_passes():
    result = evaluate_market_quality(evidence(), policy())
    assert result.status == "PASS"
    assert result.eligible
    assert result.reasons == ()


@pytest.mark.parametrize(
    "field",
    [
        "snapshot_as_of_ms",
        "available_at_ms",
        "quote_turnover_usd_24h",
        "spread_bps",
        "bid_depth_usd",
        "ask_depth_usd",
        "token_identity_verified",
        "circulating_supply",
        "next_30d_unlock_pct_circulating",
        "point_in_time_universe_member",
    ],
)
def test_missing_required_evidence_is_not_evaluable(field):
    result = evaluate_market_quality(evidence(**{field: None}), policy())
    assert result.status == "NOT_EVALUABLE"
    assert not result.eligible


def test_future_snapshot_is_not_evaluable():
    result = evaluate_market_quality(evidence(snapshot_as_of_ms=NOW + 1), policy())
    assert result.status == "NOT_EVALUABLE"
    assert "snapshot_is_after_signal_time" in result.reasons


def test_evidence_published_after_signal_is_not_evaluable():
    result = evaluate_market_quality(evidence(available_at_ms=NOW + 1), policy())
    assert result.status == "NOT_EVALUABLE"
    assert "evidence_not_yet_public_at_signal_time" in result.reasons


def test_stale_snapshot_is_not_evaluable():
    result = evaluate_market_quality(evidence(snapshot_as_of_ms=NOW - 301_000), policy())
    assert result.status == "NOT_EVALUABLE"
    assert "snapshot_stale_at_signal_time" in result.reasons


def test_measured_liquidity_breach_fails():
    result = evaluate_market_quality(evidence(quote_turnover_usd_24h=900_000), policy())
    assert result.status == "FAIL"
    assert "quote_turnover_below_minimum" in result.reasons


def test_nonmember_and_unlock_breach_fail():
    result = evaluate_market_quality(
        evidence(point_in_time_universe_member=False, next_30d_unlock_pct_circulating=2.1),
        policy(),
    )
    assert result.status == "FAIL"
    assert "not_in_point_in_time_universe" in result.reasons
    assert "next_30d_unlock_above_maximum" in result.reasons


def test_missing_provenance_blocks_pass():
    result = evaluate_market_quality(evidence(source_ids=()), policy())
    assert result.status == "NOT_EVALUABLE"
    assert "source_provenance" in result.reasons


def test_batch_rejects_duplicate_symbols():
    with pytest.raises(ValueError, match="one row per symbol"):
        evaluate_quality_batch((evidence(), evidence()), policy())


def test_batch_keeps_each_symbols_result_separate():
    rows = (evidence(), evidence(symbol="XYZUSDT", quote_turnover_usd_24h=1))
    results = evaluate_quality_batch(rows, policy())
    assert [item.status for item in results] == ["PASS", "FAIL"]


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numeric_evidence_is_not_evaluable(bad_value):
    result = evaluate_market_quality(evidence(spread_bps=bad_value), policy())
    assert result.status == "NOT_EVALUABLE"
    assert "spread_bps_invalid" in result.reasons


def test_non_finite_policy_threshold_is_rejected():
    with pytest.raises(ValueError, match="finite nonnegative"):
        MarketQualityPolicy(
            min_quote_turnover_usd_24h=float("nan"),
            max_spread_bps=30,
            min_bid_depth_usd=25_000,
            min_ask_depth_usd=25_000,
            max_snapshot_age_seconds=300,
            max_next_30d_unlock_pct_circulating=2.0,
        )


def test_boolean_numeric_evidence_is_not_evaluable():
    result = evaluate_market_quality(evidence(spread_bps=True), policy())
    assert result.status == "NOT_EVALUABLE"
    assert "spread_bps_invalid" in result.reasons


def test_boolean_policy_threshold_is_rejected():
    with pytest.raises(ValueError, match="finite nonnegative"):
        MarketQualityPolicy(
            min_quote_turnover_usd_24h=True,
            max_spread_bps=30,
            min_bid_depth_usd=25_000,
            min_ask_depth_usd=25_000,
            max_snapshot_age_seconds=300,
            max_next_30d_unlock_pct_circulating=2.0,
        )


def test_malformed_boolean_evidence_type_is_rejected():
    with pytest.raises(ValueError, match="must be boolean"):
        evaluate_market_quality(evidence(token_identity_verified="yes"), policy())


def test_malformed_source_provenance_blocks_pass_without_crashing():
    result = evaluate_market_quality(evidence(source_ids=(None,)), policy())
    assert result.status == "NOT_EVALUABLE"
    assert "source_provenance" in result.reasons
