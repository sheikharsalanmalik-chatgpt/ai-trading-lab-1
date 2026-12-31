import pytest
from dataclasses import asdict

from atl_replay.ledger import ReplayEvent
from atl_replay.portfolio import PortfolioRiskPolicy
from scripts.run_stage5_portfolio import build_report
from atl_replay.portfolio_report import portfolio_policy_from_args
from argparse import Namespace


def make_event(symbol="AAA", status="CLOSED", family="Trend Continuation", slip=5):
    return ReplayEvent(
        replay_version="0.2", family=family, horizon_hours=24, symbol=symbol,
        signal_time_ms=1, entry_time_ms=2,
        exit_time_ms=3 if status == "CLOSED" else None,
        status=status, rejection_reason=None,
        raw_entry=100.0, raw_exit=105.0 if status == "CLOSED" else None,
        stop=90.0, target=None, exit_reason="TIME_EXIT" if status == "CLOSED" else None,
        gross_return=0.05 if status == "CLOSED" else None,
        net_return=0.05 if status == "CLOSED" else None,
        fee_bps_per_side=10, slippage_bps_per_side=slip,
        btc_regime="Bull", asset_volatility_regime="Normal",
        btc_benchmark_return=None, eth_benchmark_return=None,
        dataset_hash="sha256:test",
        r_multiple=0.5 if status == "CLOSED" else None,
    )


def policy():
    return PortfolioRiskPolicy(
        starting_equity=500, risk_per_trade_pct=3,
        max_total_open_risk_pct=6, max_positions=2,
    )


def test_report_separates_family_and_cost_variants():
    payload = {
        "replay_version": "0.2",
        "events": [
            asdict(make_event()),
            asdict(make_event(symbol="BBB", family="Breakout")),
            asdict(make_event(symbol="CCC", slip=10)),
        ],
    }
    report = build_report(payload, policy())
    assert report["variant_count"] == 3
    assert report["source_event_count"] == 3
    assert report["complete"]
    assert report["allocation_scope"].startswith("INDEPENDENT_FAMILY")


def test_report_keeps_walkforward_window_and_period_separate():
    row = asdict(make_event())
    row.update({"window_index": 2, "period": "test"})
    report = build_report({"events": [row]}, policy())
    assert report["variants"][0]["window_index"] == 2
    assert report["variants"][0]["period"] == "test"


def test_maturity_pending_makes_report_incomplete():
    payload = {"events": [asdict(make_event(status="MATURITY_PENDING"))]}
    report = build_report(payload, policy())
    assert not report["complete"]
    assert report["variants"][0]["pending_events"] == 1


def test_empty_ledger_is_not_reported_as_complete():
    report = build_report({"events": []}, policy())
    assert report["variant_count"] == 0
    assert not report["complete"]


def test_portfolio_policy_is_not_inferred_when_inputs_absent():
    args = Namespace(
        portfolio_starting_equity=None,
        portfolio_risk_per_trade_pct=None,
        portfolio_max_total_open_risk_pct=None,
        portfolio_max_positions=None,
    )
    assert portfolio_policy_from_args(args) is None


def test_partial_portfolio_policy_inputs_fail_closed():
    args = Namespace(
        portfolio_starting_equity=500,
        portfolio_risk_per_trade_pct=None,
        portfolio_max_total_open_risk_pct=6,
        portfolio_max_positions=2,
    )
    with pytest.raises(ValueError, match="requires all four"):
        portfolio_policy_from_args(args)
