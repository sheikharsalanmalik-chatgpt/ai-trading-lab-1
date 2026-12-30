"""Build auditable simulation-only portfolio reports from replay ledgers."""
from __future__ import annotations

from dataclasses import asdict, fields
from collections import defaultdict
import hashlib
import json

from .ledger import ReplayEvent
from .portfolio import PortfolioRiskPolicy, simulate_portfolio

EVENT_FIELDS = {item.name for item in fields(ReplayEvent)}


def build_portfolio_report(payload: dict, policy: PortfolioRiskPolicy) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("input must be a replay-ledger object with an events array")
    groups = defaultdict(list)
    for row in payload["events"]:
        if not isinstance(row, dict):
            raise ValueError("each event-ledger row must be an object")
        try:
            event = ReplayEvent(**{key: value for key, value in row.items() if key in EVENT_FIELDS})
        except TypeError as exc:
            raise ValueError(f"event row does not match replay schema: {exc}") from exc
        key = (
            row.get("window_index"), row.get("period"), event.family,
            event.horizon_hours, event.slippage_bps_per_side, event.fee_bps_per_side,
        )
        groups[key].append(event)

    reports = []
    for key, events in sorted(groups.items(), key=lambda item: tuple("" if v is None else str(v) for v in item[0])):
        result = simulate_portfolio(events, policy)
        reports.append({
            "window_index": key[0], "period": key[1], "family": key[2],
            "horizon_hours": key[3], "slippage_bps_per_side": key[4],
            "fee_bps_per_side": key[5], **asdict(result), "complete": result.complete,
        })
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return {
        "schema_version": "stage5-portfolio-report-v0.1",
        "source_replay_version": payload.get("replay_version"),
        "source_event_count": len(payload["events"]),
        "source_ledger_sha256": hashlib.sha256(encoded).hexdigest(),
        "simulation_policy": asdict(policy),
        "variant_count": len(reports),
        "complete": bool(reports) and all(item["complete"] for item in reports),
        "allocation_scope": "INDEPENDENT_FAMILY_HORIZON_COST_VARIANTS_NOT_A_CROSS_FAMILY_COMBINED_PORTFOLIO",
        "drawdown_basis": "REALIZED_EQUITY_ONLY_NO_INTRATRADE_MARK_TO_MARKET",
        "variants": reports,
    }


def portfolio_policy_from_args(args) -> PortfolioRiskPolicy | None:
    required = (
        args.portfolio_starting_equity,
        args.portfolio_risk_per_trade_pct,
        args.portfolio_max_total_open_risk_pct,
        args.portfolio_max_positions,
    )
    if all(value is None for value in required):
        return None
    if any(value is None for value in required):
        raise ValueError("portfolio simulation requires all four policy inputs: starting equity, risk per trade, max total open risk and max positions")
    return PortfolioRiskPolicy(
        starting_equity=args.portfolio_starting_equity,
        risk_per_trade_pct=args.portfolio_risk_per_trade_pct,
        max_total_open_risk_pct=args.portfolio_max_total_open_risk_pct,
        max_positions=args.portfolio_max_positions,
        max_position_notional_pct=args.portfolio_max_position_notional_pct,
        max_total_notional_pct=args.portfolio_max_total_notional_pct,
    )


def add_portfolio_arguments(parser) -> None:
    parser.add_argument("--portfolio-starting-equity", type=float)
    parser.add_argument("--portfolio-risk-per-trade-pct", type=float)
    parser.add_argument("--portfolio-max-total-open-risk-pct", type=float)
    parser.add_argument("--portfolio-max-positions", type=int)
    parser.add_argument("--portfolio-max-position-notional-pct", type=float, default=100.0)
    parser.add_argument("--portfolio-max-total-notional-pct", type=float, default=100.0)


def write_portfolio_report(ledger_payload: dict, output_path, policy: PortfolioRiskPolicy) -> dict:
    from pathlib import Path
    report = build_portfolio_report(ledger_payload, policy)
    Path(output_path).write_text(
        json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\\n",
        encoding="utf-8",
    )
    return report
