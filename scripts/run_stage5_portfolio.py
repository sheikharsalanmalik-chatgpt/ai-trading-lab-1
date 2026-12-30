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

from atl_replay.portfolio import PortfolioRiskPolicy
from atl_replay.portfolio_report import build_portfolio_report

# Kept as a compatibility alias for the runner's unit tests and CLI callers.
build_report = build_portfolio_report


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
