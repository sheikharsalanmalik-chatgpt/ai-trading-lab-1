"""Build simulation-only portfolio reports from Stage 5 event ledgers.

Each strategy-family / holding-horizon / cost variant is simulated independently.
This deliberately avoids inventing cross-family capital-allocation priorities.
All risk policy values must be supplied explicitly on the command line.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, fields
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

from atl_replay.ledger import ReplayEvent
from atl_replay.portfolio import PortfolioRiskPolicy, simulate_portfolio


EVENT_FIELDS = {item.name for item in fields(ReplayEvent)}


def build_report(payload: dict, policy: PortfolioRiskPolicy) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise ValueError("input must be a Stage 5 event-ledger object with an events array")
    groups = defaultdict(list)
    for row in payload["events"]:
        if not isinstance(row, dict):
            raise ValueError("each event-ledger row must be an object")
        try:
            event = ReplayEvent(**{key: value for key, value in row.items() if key in EVENT_FIELDS})
        except TypeError as exc:
            raise ValueError(f"event row does not match replay schema: {exc}") from exc
        key = (
            row.get("window_index"),
            row.get("period"),
            event.family,
            event.horizon_hours,
            event.slippage_bps_per_side,
            event.fee_bps_per_side,
        )
        groups[key].append(event)

    reports = []
    for key, events in sorted(groups.items(), key=lambda item: tuple("" if v is None else str(v) for v in item[0])):
        result = simulate_portfolio(events, policy)
        reports.append({
            "window_index": key[0],
            "period": key[1],
            "family": key[2],
            "horizon_hours": key[3],
            "slippage_bps_per_side": key[4],
            "fee_bps_per_side": key[5],
            **asdict(result),
            "complete": result.complete,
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Stage 5 event-ledger JSON")
    parser.add_argument("--output", default="stage5_portfolio_report.json")
    parser.add_argument("--starting-equity", type=float, required=True)
    parser.add_argument("--risk-per-trade-pct", type=float, required=True)
    parser.add_argument("--max-total-open-risk-pct", type=float, required=True)
    parser.add_argument("--max-positions", type=int, required=True)
    parser.add_argument("--max-position-notional-pct", type=float, default=100.0)
    parser.add_argument("--max-total-notional-pct", type=float, default=100.0)
    args = parser.parse_args()

    try:
        policy = PortfolioRiskPolicy(
            starting_equity=args.starting_equity,
            risk_per_trade_pct=args.risk_per_trade_pct,
            max_total_open_risk_pct=args.max_total_open_risk_pct,
            max_positions=args.max_positions,
            max_position_notional_pct=args.max_position_notional_pct,
            max_total_notional_pct=args.max_total_notional_pct,
        )
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        report = build_report(payload, policy)
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\\n", encoding="utf-8")
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"Portfolio report blocked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    print(json.dumps({
        "status": "COMPLETE" if report["complete"] else "INCOMPLETE_MATURITY_PENDING",
        "variants": report["variant_count"],
        "events": report["source_event_count"],
        "output": str(output),
        "source_ledger_sha256": report["source_ledger_sha256"],
    }, indent=2))
    return 0 if report["complete"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
