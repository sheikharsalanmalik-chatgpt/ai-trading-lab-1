"""Run frozen-rule rolling walk-forward replay without parameter fitting.

The default 12-month evaluation range ends before the frozen Oct-Dec 2026 OOS
window. A 90+ day indicator/regime pre-roll and 15-day exit buffer are included.
Raw candles stay in memory; only manifests, event ledger and summaries are saved.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
from statistics import mean, median

from atl_replay.execution import FAMILIES
from atl_replay.ingestion import FROZEN_COHORT
from atl_replay.vision import ingest_vision_cohort
from atl_replay.walkforward import build_walk_forward_windows, run_walk_forward_cohort
from atl_replay.portfolio_report import add_portfolio_arguments, portfolio_policy_from_args, build_portfolio_report
from atl_replay.quality import MarketQualityPolicy, load_quality_evidence


UTC = timezone.utc
DEFAULT_WINDOW_START = "2025-10-01T00:00:00+00:00"
DEFAULT_WINDOW_END = "2026-10-01T00:00:00+00:00"
DEFAULT_HISTORY_START = "2025-07-01T00:00:00+00:00"
DEFAULT_HISTORY_END = "2026-10-16T00:00:00+00:00"


def parse_utc(value: str, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"{label} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must include an explicit UTC offset")
    if parsed.utcoffset().total_seconds() != 0:
        raise ValueError(f"{label} must use UTC")
    return parsed.astimezone(UTC)


def write_json(path: Path, payload) -> None:
    path.write_text(
        json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def summarize_events(events) -> dict:
    closed = [event for event in events if event.status == "CLOSED"]
    pending = sum(event.status == "MATURITY_PENDING" for event in events)
    rejected = sum(event.status == "REJECTED" for event in events)
    returns = [event.net_return for event in closed if event.net_return is not None]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    profit_factor = gross_profit / gross_loss if gross_loss else (
        "infinite" if gross_profit else None
    )
    return {
        "events_total": len(events),
        "closed": len(closed),
        "maturity_pending": pending,
        "rejected": rejected,
        "mean_net_return": mean(returns) if returns else None,
        "median_net_return": median(returns) if returns else None,
        "profit_factor": profit_factor,
        "win_rate": len(wins) / len(returns) if returns else None,
        "sum_net_trade_returns_arithmetic": sum(returns) if returns else None,
        "mean_realized_r": mean([
            event.r_multiple for event in closed if event.r_multiple is not None
        ]) if any(event.r_multiple is not None for event in closed) else None,
    }


def build_summaries(walkforward_result) -> list[dict]:
    summaries = []
    for window_result in walkforward_result.windows:
        window = window_result.window
        period_bounds = {
            "development": (window.development_start_utc, window.development_end_utc_exclusive),
            "validation": (window.validation_start_utc, window.validation_end_utc_exclusive),
            "test": (window.test_start_utc, window.test_end_utc_exclusive),
        }
        for period_name, replay in window_result.periods:
            grouped = defaultdict(list)
            for family in sorted(FAMILIES):
                for horizon in (24, 336):
                    for slippage in (5, 10, 20):
                        grouped[(family, horizon, slippage)] = []
            for run in replay.runs:
                for event in run.events:
                    grouped[(event.family, event.horizon_hours, event.slippage_bps_per_side)].append(event)
            period_start, period_end = period_bounds[period_name]
            for (family, horizon, slippage), events in sorted(grouped.items()):
                summaries.append({
                    "window_index": window.index,
                    "period": period_name,
                    "period_start_utc": period_start,
                    "period_end_utc_exclusive": period_end,
                    "development_start_utc": window.development_start_utc,
                    "development_end_utc_exclusive": window.development_end_utc_exclusive,
                    "validation_start_utc": window.validation_start_utc,
                    "validation_end_utc_exclusive": window.validation_end_utc_exclusive,
                    "test_start_utc": window.test_start_utc,
                    "test_end_utc_exclusive": window.test_end_utc_exclusive,
                    "family": family,
                    "horizon_hours": horizon,
                    "slippage_bps_per_side": slippage,
                    "round_trip_cost_bps": 20 + 2 * slippage,
                    **summarize_events(events),
                })
    return summaries

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--window-start", default=DEFAULT_WINDOW_START)
    parser.add_argument("--window-end", default=DEFAULT_WINDOW_END)
    parser.add_argument("--history-start", default=DEFAULT_HISTORY_START)
    parser.add_argument("--history-end", default=DEFAULT_HISTORY_END)
    parser.add_argument("--symbols", default=",".join(FROZEN_COHORT))
    parser.add_argument("--output-dir", default="stage5-walkforward-output")
    parser.add_argument("--request-spacing-seconds", type=float, default=0.2)
    add_portfolio_arguments(parser)
    parser.add_argument("--quality-evidence", help="JSON evidence keyed by symbol and exact signal timestamp")
    parser.add_argument("--quality-min-quote-turnover-usd-24h", type=float)
    parser.add_argument("--quality-max-spread-bps", type=float)
    parser.add_argument("--quality-min-bid-depth-usd", type=float)
    parser.add_argument("--quality-min-ask-depth-usd", type=float)
    parser.add_argument("--quality-max-snapshot-age-seconds", type=int)
    parser.add_argument("--quality-max-next-30d-unlock-pct", type=float)
    args = parser.parse_args()
    try:
        portfolio_policy = portfolio_policy_from_args(args)
    except ValueError as exc:
        parser.error(str(exc))

    quality_values = (
        args.quality_min_quote_turnover_usd_24h,
        args.quality_max_spread_bps,
        args.quality_min_bid_depth_usd,
        args.quality_min_ask_depth_usd,
        args.quality_max_snapshot_age_seconds,
        args.quality_max_next_30d_unlock_pct,
    )
    quality_evidence = None
    quality_policy = None
    if args.quality_evidence is None:
        if any(value is not None for value in quality_values):
            parser.error("quality policy thresholds require --quality-evidence")
    else:
        if any(value is None for value in quality_values):
            parser.error("--quality-evidence requires all six --quality-* policy thresholds")
        try:
            quality_payload = json.loads(Path(args.quality_evidence).read_text(encoding="utf-8"))
            quality_evidence = load_quality_evidence(quality_payload)
            quality_policy = MarketQualityPolicy(
                min_quote_turnover_usd_24h=args.quality_min_quote_turnover_usd_24h,
                max_spread_bps=args.quality_max_spread_bps,
                min_bid_depth_usd=args.quality_min_bid_depth_usd,
                min_ask_depth_usd=args.quality_min_ask_depth_usd,
                max_snapshot_age_seconds=args.quality_max_snapshot_age_seconds,
                max_next_30d_unlock_pct_circulating=args.quality_max_next_30d_unlock_pct,
            )
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            parser.error(f"invalid quality evidence/policy: {exc}")

    try:
        window_start = parse_utc(args.window_start, "window-start")
        window_end = parse_utc(args.window_end, "window-end")
        history_start = parse_utc(args.history_start, "history-start")
        history_end = parse_utc(args.history_end, "history-end")
        if history_start > window_start - timedelta(days=90):
            raise ValueError("history-start must provide at least 90 days of pre-roll")
        if history_end < window_end + timedelta(days=15):
            raise ValueError("history-end must provide at least 15 days for 14-day trade maturation")
        if args.request_spacing_seconds < 0:
            raise ValueError("request-spacing-seconds must be nonnegative")
        symbols = tuple(item.strip().upper() for item in args.symbols.split(",") if item.strip())
        if not symbols or len(set(symbols)) != len(symbols):
            raise ValueError("symbols must be a nonempty unique comma-separated list")
        if not {"BTCUSDT", "ETHUSDT"}.issubset(symbols):
            raise ValueError("symbols must include BTCUSDT and ETHUSDT benchmarks")
        if not set(symbols).issubset(set(FROZEN_COHORT)):
            raise ValueError("symbols must be selected from the approved frozen 27-symbol cohort")
        cohort_scope = "FULL_FROZEN_27" if set(symbols) == set(FROZEN_COHORT) else "SUBSET_SENSITIVITY_NOT_FULL_COHORT"
        windows = build_walk_forward_windows(window_start, window_end)
        if not windows:
            raise ValueError("selected date range does not contain a complete 6/1/1 walk-forward window")
    except ValueError as exc:
        parser.error(str(exc))

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    report_path = output_dir / "stage5_walkforward_ingestion_report.json"

    try:
        ingestion = ingest_vision_cohort(
            int(history_start.timestamp() * 1000),
            int(history_end.timestamp() * 1000),
            now.isoformat(),
            symbols=symbols,
            request_spacing_seconds=args.request_spacing_seconds,
        )
    except Exception as exc:
        write_json(report_path, {
            "status": "FAILED_INGESTION_EXCEPTION",
            "checked_at_utc": now.isoformat(),
            "history_start_utc": history_start.isoformat(),
            "history_end_utc": history_end.isoformat(),
            "symbols_expected": list(symbols),
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "replay_started": False,
        })
        print(f"Walk-forward ingestion failed: {type(exc).__name__}", file=sys.stderr)
        return 3

    manifests = []
    for (symbol, interval), (_, manifest) in sorted(ingestion.datasets.items()):
        manifests.append({
            "symbol": symbol,
            "interval": interval,
            "row_count": manifest.row_count,
            "first_open_time_ms": manifest.first_open_time_ms,
            "last_open_time_ms": manifest.last_open_time_ms,
            "gap_count": manifest.gap_count,
            "leading_missing_candles": manifest.leading_missing_candles,
            "trailing_missing_candles": manifest.trailing_missing_candles,
            "content_sha256": manifest.content_sha256,
            "manifest_sha256": manifest.manifest_sha256,
            "source_artifact_hashes": manifest.source_artifact_hashes,
        })

    ingestion_report = {
        "status": "COMPLETE" if ingestion.complete else "INCOMPLETE",
        "checked_at_utc": now.isoformat(),
        "history_start_utc": history_start.isoformat(),
        "history_end_utc": history_end.isoformat(),
        "walkforward_window_start_utc": window_start.isoformat(),
        "walkforward_window_end_utc_exclusive": window_end.isoformat(),
        "symbols_expected": list(symbols),
        "cohort_scope": cohort_scope,
        "dataset_count": len(ingestion.datasets),
        "datasets_expected": len(symbols) * 2,
        "failures": ingestion.failures,
        "coverage_issues": ingestion.coverage_issues,
        "manifests": manifests,
    }
    write_json(report_path, ingestion_report)
    if not ingestion.complete:
        print("Walk-forward ingestion incomplete; replay safely blocked.", file=sys.stderr)
        return 3

    result = run_walk_forward_cohort(
        ingestion,
        windows,
        symbols=symbols,
        horizons=(24, 336),
        slippage_scenarios=(5, 10, 20),
        fee_bps_per_side=10,
        quality_evidence_by_signal=quality_evidence,
        quality_policy=quality_policy,
    )
    event_rows = []
    for window_result in result.windows:
        for period_name, replay in window_result.periods:
            for run in replay.runs:
                for event in run.events:
                    event_rows.append({
                        "window_index": window_result.window.index,
                        "period": period_name,
                        **asdict(event),
                    })
    encoded = json.dumps(event_rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    combined_hash = hashlib.sha256(encoded).hexdigest()
    write_json(output_dir / "stage5_walkforward_event_ledger.json", {
        "replay_version": "0.2",
        "window_count": len(result.windows),
        "event_count": len(event_rows),
        "combined_ledger_sha256": combined_hash,
        "events": event_rows,
    })

    portfolio_report = None
    if portfolio_policy is not None:
        portfolio_payload = {
            "replay_version": "0.2",
            "window_count": len(result.windows),
            "event_count": len(event_rows),
            "combined_ledger_sha256": combined_hash,
            "events": event_rows,
        }
        portfolio_report = build_portfolio_report(portfolio_payload, portfolio_policy)
        write_json(output_dir / "stage5_walkforward_portfolio_report.json", portfolio_report)
    else:
        write_json(output_dir / "stage5_walkforward_portfolio_report_status.json", {
            "status": "NOT_RUN_POLICY_REQUIRED",
            "message": "Supply all --portfolio-* risk-policy inputs to run the portfolio simulator.",
        })

    errors = []
    for window_result in result.windows:
        for period_name, replay in window_result.periods:
            for error in replay.errors:
                errors.append({
                    "window_index": window_result.window.index,
                    "period": period_name,
                    **error,
                })
            for run in replay.runs:
                for issue in run.benchmark_issues:
                    errors.append({
                        "window_index": window_result.window.index,
                        "period": period_name,
                        "type": "BENCHMARK_MISSING",
                        **issue,
                    })

    unique_quality_results = {}
    for row in event_rows:
        gate = (row.get("signal_context") or {}).get("market_quality_gate")
        if gate is not None:
            key = (row["window_index"], row["period"], row["symbol"], row["signal_time_ms"])
            unique_quality_results[key] = gate
    quality_status_counts = {
        status: sum(item["status"] == status for item in unique_quality_results.values())
        for status in ("PASS", "FAIL", "NOT_EVALUABLE")
    }
    quality_gate_summary = {
        "status": "EVALUATED" if quality_policy is not None else "NOT_EVALUATED_NO_EVIDENCE_FILE",
        "unique_period_signal_count": len(unique_quality_results),
        "status_counts": quality_status_counts,
        "evidence_rows_loaded": len(quality_evidence) if quality_evidence is not None else 0,
        "policy": asdict(quality_policy) if quality_policy is not None else None,
    }

    summary = {
        "status": "COMPLETE" if result.complete else "INCOMPLETE",
        "replay_name": "Independent Replay v0.2 Rolling Walk-Forward",
        "checked_at_utc": now.isoformat(),
        "history_start_utc": history_start.isoformat(),
        "history_end_utc": history_end.isoformat(),
        "symbols": list(symbols),
        "cohort_scope": cohort_scope,
        "window_count": len(result.windows),
        "windows": [asdict(item.window) for item in result.windows],
        "total_events": result.total_events,
        "error_count": result.error_count,
        "maturity_pending_events": sum(item.maturity_pending_events for item in result.windows),
        "combined_ledger_sha256": combined_hash,
        "summaries": build_summaries(result),
        "market_quality_gate": quality_gate_summary,
        "portfolio_simulation": (
            {"status": "COMPLETE" if portfolio_report["complete"] else "INCOMPLETE",
             "variant_count": portfolio_report["variant_count"]}
            if portfolio_report is not None else {"status": "NOT_RUN_POLICY_REQUIRED"}
        ),
        "errors": errors,
        "methodology": [
            "Development, validation and test periods are replayed separately with the same frozen rules; development/validation metrics are descriptive only and are not used for fitting or selection.",
            "The frozen v1.0 rules are replayed separately in development, validation and test periods; only the test period is treated as the holdout result.",
            "Each development, validation and test period is evaluated separately; overlapping strategy positions are not combined into a portfolio equity curve.",
            "All five strategy families, both holding horizons and all three frozen cost scenarios are retained, including zero-event variants.",
            "The default 12-month walk-forward range ends before the frozen Oct-Dec 2026 OOS window.",
        ],
        "limitations": [
            "The fixed symbol cohort is not survivorship-bias corrected.",
            "OHLCV cannot certify spread/depth, historical turnover, token identity or supply/unlock gates; unless timestamp-matched external evidence is supplied, those gates are not evaluated and no signal is quality-qualified.",
            "No portfolio drawdown is inferred from independent strategy-family returns.",
        ],
    }
    write_json(output_dir / "stage5_walkforward_summary.json", summary)
    print(json.dumps({
        "status": summary["status"],
        "windows": summary["window_count"],
        "events": summary["total_events"],
        "errors": summary["error_count"],
        "maturity_pending": summary["maturity_pending_events"],
        "ledger_sha256": combined_hash,
    }, indent=2))
    if not result.complete:
        return 4
    if portfolio_report is not None and not portfolio_report["complete"]:
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
