import pytest

from atl_replay.ledger import ReplayEvent
from atl_replay.portfolio import PortfolioRiskPolicy, simulate_portfolio


def event(symbol, entry, exit_, ret, *, stop=90.0, price=100.0, status="CLOSED"):
    return ReplayEvent(
        replay_version="0.2",
        family="Trend Continuation",
        horizon_hours=24,
        symbol=symbol,
        signal_time_ms=entry - 1,
        entry_time_ms=entry,
        exit_time_ms=exit_ if status == "CLOSED" else None,
        status=status,
        rejection_reason=None,
        raw_entry=price,
        raw_exit=price * (1 + ret) if status == "CLOSED" else None,
        stop=stop,
        target=None,
        exit_reason="TIME_EXIT" if status == "CLOSED" else None,
        gross_return=ret if status == "CLOSED" else None,
        net_return=ret if status == "CLOSED" else None,
        fee_bps_per_side=10,
        slippage_bps_per_side=5,
        btc_regime="Bull",
        asset_volatility_regime="Normal",
        btc_benchmark_return=None,
        eth_benchmark_return=None,
        dataset_hash="sha256:test",
        r_multiple=ret / ((price - stop) / price) if status == "CLOSED" and price > stop else None,
    )


def policy(**overrides):
    values = dict(
        starting_equity=500,
        risk_per_trade_pct=3,
        max_total_open_risk_pct=6,
        max_positions=2,
        max_position_notional_pct=100,
    )
    values.update(overrides)
    return PortfolioRiskPolicy(**values)


def test_sizes_trade_from_stop_distance_and_applies_net_return():
    result = simulate_portfolio([event("AAA", 1, 2, 0.05)], policy())
    # $15 risk / 10% stop distance = $150 notional; +5% net = $7.50.
    assert result.accepted_trades == 1
    assert result.ending_equity == pytest.approx(507.5)
    assert result.decisions[0].position_notional == pytest.approx(150)
    assert result.decisions[0].planned_risk_amount == pytest.approx(15)


def test_max_positions_rejects_overlapping_entry():
    rows = [
        event("AAA", 1, 10, 0.10),
        event("BBB", 2, 11, 0.10),
        event("CCC", 3, 12, 0.10),
    ]
    result = simulate_portfolio(rows, policy(max_positions=2, max_total_open_risk_pct=10))
    rejected = [d for d in result.decisions if d.status == "REJECTED"]
    assert result.accepted_trades == 2
    assert len(rejected) == 1
    assert rejected[0].reason == "MAX_OPEN_POSITIONS"


def test_total_open_risk_limit_caps_new_position_risk():
    rows = [event("AAA", 1, 10, 0.0), event("BBB", 2, 11, 0.0)]
    result = simulate_portfolio(rows, policy(max_positions=4, max_total_open_risk_pct=4))
    entries = [d for d in result.decisions if d.status == "CLOSED"]
    assert len(entries) == 2
    assert sum(d.planned_risk_amount for d in entries) == pytest.approx(20)


def test_exits_are_settled_before_same_timestamp_new_entry():
    rows = [event("AAA", 1, 5, 0.0), event("BBB", 5, 8, 0.0)]
    result = simulate_portfolio(rows, policy(max_positions=1))
    assert result.accepted_trades == 2
    assert result.rejected_trades == 0


def test_position_notional_cap_prevents_leverage():
    result = simulate_portfolio(
        [event("AAA", 1, 2, 0.10, stop=99.0)],
        policy(max_position_notional_pct=100),
    )
    assert result.decisions[0].position_notional <= 500


def test_pending_events_are_reported_not_compounded():
    result = simulate_portfolio(
        [event("AAA", 1, 2, 0.1), event("BBB", 3, 4, 0.1, status="MATURITY_PENDING")],
        policy(),
    )
    assert result.pending_events == 1
    assert not result.complete
    assert result.accepted_trades == 1


def test_rejects_invalid_long_stop():
    with pytest.raises(ValueError, match="stop below entry"):
        simulate_portfolio([event("AAA", 1, 2, 0.1, stop=100)], policy())


def test_rejects_nonfinite_return():
    with pytest.raises(ValueError, match="invalid numeric"):
        simulate_portfolio([event("AAA", 1, 2, float("nan"))], policy())


def test_realized_drawdown_is_reported_and_basis_is_explicit():
    rows = [event("AAA", 1, 2, 0.10), event("BBB", 3, 4, -0.20)]
    result = simulate_portfolio(rows, policy())
    assert result.realized_max_drawdown_pct > 0
    assert result.drawdown_basis == "REALIZED_EQUITY_ONLY_NO_INTRATRADE_MARK_TO_MARKET"


def test_policy_rejects_invalid_risk_limits():
    with pytest.raises(ValueError):
        policy(risk_per_trade_pct=0)
    with pytest.raises(ValueError):
        policy(max_positions=0)


def test_aggregate_gross_exposure_cap_prevents_multiple_full_equity_positions():
    rows = [
        event("AAA", 1, 10, 0.0, stop=99.0),
        event("BBB", 2, 11, 0.0, stop=99.0),
    ]
    result = simulate_portfolio(rows, policy(max_positions=4, max_total_open_risk_pct=10))
    assert result.accepted_trades == 1
    rejected = [d for d in result.decisions if d.status == "REJECTED"]
    assert len(rejected) == 1
    assert rejected[0].reason == "TOTAL_NOTIONAL_LIMIT"


def test_spot_trade_cannot_lose_more_than_its_entire_notional():
    with pytest.raises(ValueError, match="below -100%"):
        simulate_portfolio([event("AAA", 1, 2, -1.01)], policy())


@pytest.mark.parametrize(
    "field,value",
    [
        ("starting_equity", True),
        ("risk_per_trade_pct", True),
        ("max_total_open_risk_pct", True),
        ("max_position_notional_pct", True),
    ],
)
def test_boolean_portfolio_policy_numbers_are_rejected(field, value):
    with pytest.raises(ValueError, match="finite numbers"):
        policy(**{field: value})


def test_boolean_trade_numeric_field_is_rejected():
    row = event("AAA", 1, 2, 0.1)
    row = ReplayEvent(**{**row.__dict__, "raw_entry": True})
    with pytest.raises(ValueError, match="invalid numeric"):
        simulate_portfolio([row], policy())


@pytest.mark.parametrize("field", ["raw_entry", "stop", "net_return"])
def test_boolean_trade_numeric_fields_are_rejected(field):
    row = event("AAA", 1, 2, 0.1)
    row = ReplayEvent(**{**row.__dict__, field: True})
    with pytest.raises(ValueError, match="invalid numeric"):
        simulate_portfolio([row], policy())


@pytest.mark.parametrize("field", ["signal_time_ms", "entry_time_ms", "exit_time_ms"])
def test_boolean_trade_timestamps_are_rejected(field):
    row = event("AAA", 1, 2, 0.1)
    row = ReplayEvent(**{**row.__dict__, field: True})
    with pytest.raises(ValueError, match="invalid timestamps"):
        simulate_portfolio([row], policy())


def test_blank_dataset_hash_is_rejected():
    row = event("AAA", 1, 2, 0.1)
    row = ReplayEvent(**{**row.__dict__, "dataset_hash": "  "})
    with pytest.raises(ValueError, match="lacks required"):
        simulate_portfolio([row], policy())
