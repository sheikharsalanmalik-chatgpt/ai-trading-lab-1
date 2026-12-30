"""Run the frozen 27-symbol Independent Replay v0.2 OOS cohort.

Raw Binance Vision candles remain in memory. Only compact manifests, event rows,
and grouped result summaries are written to the output directory.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean, median
import sys

from atl_replay.ingestion import FROZEN_COHORT
from atl_replay.execution import FAMILIES
from atl_replay.vision import BASE_URL, download_archive_bytes, ingest_vision_cohort
from atl_replay.replay import run_cohort_replay
from atl_replay.portfolio_report import add_portfolio_arguments, portfolio_policy_from_args, build_portfolio_report
from atl_replay.quality import MarketQualityPolicy, load_quality_evidence


UTC = timezone.utc
OOS_START = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)
OOS_END = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
HISTORY_START = datetime(2026, 7, 20, 8, 0, tzinfo=UTC)
# 1h data includes the candle that closes at 09:00 UTC. The 4h ingestion
# automatically aligns this end down to its last completed 4h boundary (08:00).
HISTORY_END = datetime(2026, 12, 31, 9, 0, tzinfo=UTC)


def ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def write_json(path: Path, payload) -> None:
    path.write_text(
        json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def summarize(events):
    closed = [e for e in events if e.status == "CLOSED"]
    pending = sum(e.status == "MATURITY_PENDING" for e in events)
    rejected = sum(e.status == "REJECTED" for e in events)
    returns = [e.net_return for e in closed if e.net_return is not None]
    wins = [x for x in returns if x > 0]
    losses = [x for x in returns if x < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    pf = gross_profit / gross_loss if gross_loss else ("infinite" if gross_profit else None)
    r_values = [e.r_multiple for e in closed if e.r_multiple is not None]
    btc = [e.btc_benchmark_return for e in closed if e.btc_benchmark_return is not None]
    eth = [e.eth_benchmark_return for e in closed if e.eth_benchmark_return is not None]
    symbols = {e.symbol for e in closed}
    symbol_totals = defaultdict(float)
    for event in closed:
        symbol_totals[event.symbol] += event.net_return or 0.0
    regime_breakdown = {}
    for field_name in ("btc_regime", "asset_volatility_regime"):
        buckets = defaultdict(list)
        for event in closed:
            buckets[getattr(event, field_name) or "UNKNOWN"].append(event.net_return)
        regime_breakdown[field_name] = {
            label: {"closed_events": len(values), "mean_net_return": mean(values)}
            for label, values in sorted(buckets.items()) if values
        }
    by_day = defaultdict(set)
    for event in events:
        day = datetime.fromtimestamp(event.signal_time_ms / 1000, UTC).date().isoformat()
        by_day[day].add(event.symbol)
    cross_symbol_days = {day: len(symbols_on_day) for day, symbols_on_day in by_day.items() if len(symbols_on_day) > 1}
    return {
        "events_total": len(events),
        "closed": len(closed),
        "maturity_pending": pending,
        "rejected": rejected,
        "symbols_with_closed_events": len(symbols),
        "per_symbol_arithmetic_net_return_contribution": dict(sorted(symbol_totals.items())),
        "regime_breakdown": regime_breakdown,
        "cross_symbol_signal_clusters": {
            "days_with_multiple_symbols": len(cross_symbol_days),
            "maximum_symbols_on_one_utc_day": max(cross_symbol_days.values(), default=0),
            "symbols_per_day": dict(sorted(cross_symbol_days.items())),
        },
        "mean_net_return": mean(returns) if returns else None,
        "median_net_return": median(returns) if returns else None,
        "profit_factor": pf,
        "win_rate": len(wins) / len(returns) if returns else None,
        "sum_net_trade_returns_arithmetic": sum(returns) if returns else None,
        "compounded_sequential_trade_return_not_portfolio": (
            __import__("math").prod(1 + x for x in returns) - 1 if returns else None
        ),
        "mean_realized_r": mean(r_values) if r_values else None,
        "median_realized_r": median(r_values) if r_values else None,
        "mean_event_matched_btc_return": mean(btc) if btc else None,
        "mean_event_matched_eth_return": mean(eth) if eth else None,
    }



def check_final_daily_archives(*, archive_fetcher=download_archive_bytes):
    """Check required final-day archive sidecars without downloading candle ZIPs.

    Availability is tested for every frozen symbol and both replay intervals.
    The full ingestion later downloads each archive and verifies its SHA-256.
    """
    final_day = datetime.fromtimestamp((ms(HISTORY_END) - 1) / 1000, UTC).date()
    missing = []
    for symbol in FROZEN_COHORT:
        for interval in ("1h", "4h"):
            filename = f"{symbol}-{interval}-{final_day:%Y-%m-%d}.zip"
            url = f"{BASE_URL}/daily/klines/{symbol}/{interval}/{filename}.CHECKSUM"
            try:
                payload = archive_fetcher(url)
                if payload is None:
                    missing.append({"symbol": symbol, "interval": interval, "url": url, "reason": "checksum_not_published"})
                    continue
                digest = payload.decode("utf-8").strip().split()[0]
                if len(digest) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in digest):
                    missing.append({"symbol": symbol, "interval": interval, "url": url, "reason": "invalid_checksum_sidecar"})
            except Exception as exc:
                missing.append({"symbol": symbol, "interval": interval, "url": url, "reason": f"probe_error:{type(exc).__name__}:{exc}"})
    return missing

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", default="stage5-output")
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

    now = datetime.now(UTC)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    unavailable = check_final_daily_archives()
    if unavailable:
        write_json(output_dir / "stage5_ingestion_report.json", {
            "status": "BLOCKED_FINAL_ARCHIVES_NOT_READY",
            "checked_at_utc": now.isoformat(),
            "required_final_day_utc": datetime.fromtimestamp((ms(HISTORY_END) - 1) / 1000, UTC).date().isoformat(),
            "unavailable_archives": unavailable,
            "message": "Required final-day Binance Vision checksum sidecars are not all published. Retry when available; no replay data was ingested.",
        })
        print("Required final-day Binance Vision archives are not all available; replay safely deferred.", file=sys.stderr)
        return 2

    try:
        ingestion = ingest_vision_cohort(
            ms(HISTORY_START),
            ms(HISTORY_END),
            now.isoformat(),
            symbols=FROZEN_COHORT,
            request_spacing_seconds=args.request_spacing_seconds,
        )
    except Exception as exc:
        write_json(output_dir / "stage5_ingestion_report.json", {
            "status": "FAILED_INGESTION_EXCEPTION",
            "checked_at_utc": now.isoformat(),
            "history_start_utc": HISTORY_START.isoformat(),
            "history_end_requested_utc": HISTORY_END.isoformat(),
            "symbols_expected": list(FROZEN_COHORT),
            "datasets_expected": len(FROZEN_COHORT) * 2,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "message": "Historical ingestion raised an unexpected exception. Replay was not started; inspect the failure and retry safely.",
        })
        print(
            f"Historical ingestion raised {type(exc).__name__}; replay safely blocked.",
            file=sys.stderr,
        )
        return 3

    manifests = []
    for (symbol, interval), (candles, manifest) in sorted(ingestion.datasets.items()):
        manifests.append({
            "symbol": symbol,
            "interval": interval,
            "row_count": manifest.row_count,
            "first_open_time_ms": manifest.first_open_time_ms,
            "last_open_time_ms": manifest.last_open_time_ms,
            "interval_ms": manifest.interval_ms,
            "requested_start_time_ms": manifest.requested_start_time_ms,
            "requested_end_time_ms": manifest.requested_end_time_ms,
            "gap_count": manifest.gap_count,
            "gaps": manifest.gaps,
            "leading_missing_candles": manifest.leading_missing_candles,
            "trailing_missing_candles": manifest.trailing_missing_candles,
            "content_sha256": manifest.content_sha256,
            "manifest_sha256": manifest.manifest_sha256,
            "source_artifact_hashes": manifest.source_artifact_hashes,
        })

    ingestion_report = {
        "status": "COMPLETE" if ingestion.complete else "INCOMPLETE",
        "checked_at_utc": now.isoformat(),
        "history_start_utc": HISTORY_START.isoformat(),
        "history_end_requested_utc": HISTORY_END.isoformat(),
        "oos_start_utc_inclusive": OOS_START.isoformat(),
        "oos_end_utc_exclusive": OOS_END.isoformat(),
        "symbols_expected": list(FROZEN_COHORT),
        "dataset_count": len(ingestion.datasets),
        "datasets_expected": len(FROZEN_COHORT) * 2,
        "failures": ingestion.failures,
        "coverage_issues": ingestion.coverage_issues,
        "manifests": manifests,
    }
    write_json(output_dir / "stage5_ingestion_report.json", ingestion_report)

    if not ingestion.complete:
        print("Historical ingestion incomplete. Replay blocked; inspect ingestion report.", file=sys.stderr)
        return 3

    replay = run_cohort_replay(
        ingestion,
        oos_start_ms=ms(OOS_START),
        oos_end_ms=ms(OOS_END),
        horizons=(24, 336),
        slippage_scenarios=(5, 10, 20),
        fee_bps_per_side=10,
        symbols=FROZEN_COHORT,
        quality_evidence_by_signal=quality_evidence,
        quality_policy=quality_policy,
    )

    all_events = [
        asdict(event)
        for run in replay.runs
        for event in run.events
    ]
    write_json(output_dir / "stage5_event_ledger.json", {
        "replay_version": "0.2",
        "event_count": len(all_events),
        "combined_ledger_sha256": replay.ledger_sha256,
        "events": all_events,
    })

    portfolio_report = None
    if portfolio_policy is not None:
        portfolio_payload = {
            "replay_version": "0.2",
            "event_count": len(all_events),
            "combined_ledger_sha256": replay.ledger_sha256,
            "events": all_events,
        }
        portfolio_report = build_portfolio_report(portfolio_payload, portfolio_policy)
        write_json(output_dir / "stage5_portfolio_report.json", portfolio_report)
    else:
        write_json(output_dir / "stage5_portfolio_report_status.json", {
            "status": "NOT_RUN_POLICY_REQUIRED",
            "message": "Supply all --portfolio-* risk-policy inputs to run the portfolio simulator.",
        })

    grouped = defaultdict(list)
    for family in sorted(FAMILIES):
        for horizon in (24, 336):
            for slippage in (5, 10, 20):
                grouped[(family, horizon, slippage)] = []
    for run in replay.runs:
        for event in run.events:
            grouped[(event.family, event.horizon_hours, event.slippage_bps_per_side)].append(event)

    summaries = []
    for (family, horizon, slippage), events in sorted(grouped.items()):
        summaries.append({
            "family": family,
            "horizon_hours": horizon,
            "round_trip_cost_bps": 20 + 2 * slippage,
            "slippage_bps_per_side": slippage,
            **summarize(events),
        })

    unique_quality_results = {}
    for event in all_events:
        context = event.get("signal_context") or {}
        gate = context.get("market_quality_gate")
        if gate is not None:
            key = (event["symbol"], event["signal_time_ms"])
            unique_quality_results[key] = gate
    quality_status_counts = {
        status: sum(item["status"] == status for item in unique_quality_results.values())
        for status in ("PASS", "FAIL", "NOT_EVALUABLE")
    }
    quality_gate_summary = {
        "status": "EVALUATED" if quality_policy is not None else "NOT_EVALUATED_NO_EVIDENCE_FILE",
        "unique_symbol_signal_count": len(unique_quality_results),
        "status_counts": quality_status_counts,
        "evidence_rows_loaded": len(quality_evidence) if quality_evidence is not None else 0,
        "policy": asdict(quality_policy) if quality_policy is not None else None,
    }

    report = {
        "status": "COMPLETE" if replay.complete else "INCOMPLETE",
        "replay_name": "Independent Replay v0.2",
        "checked_at_utc": now.isoformat(),
        "oos_start_utc_inclusive": OOS_START.isoformat(),
        "oos_end_utc_exclusive": OOS_END.isoformat(),
        "history_start_utc": HISTORY_START.isoformat(),
        "history_end_utc": HISTORY_END.isoformat(),
        "symbols": list(FROZEN_COHORT),
        "symbol_runs": len(replay.runs),
        "total_events": replay.total_events,
        "benchmark_issue_count": replay.benchmark_issue_count,
        "errors": replay.errors,
        "combined_ledger_sha256": replay.ledger_sha256,
        "summaries": summaries,
        "market_quality_gate": quality_gate_summary,
        "portfolio_simulation": (
            {"status": "COMPLETE" if portfolio_report["complete"] else "INCOMPLETE",
             "variant_count": portfolio_report["variant_count"]}
            if portfolio_report is not None else {"status": "NOT_RUN_POLICY_REQUIRED"}
        ),
        "limitations": [
            "Sequential trade-return compounding is not a portfolio equity curve.",
            "Portfolio drawdown and capital allocation are not inferred by this report.",
            "The fixed 27-symbol cohort is not survivorship-bias corrected.",
            "External point-in-time turnover, spread/depth, token identity and supply/unlock gates are not supplied by OHLCV; unless a timestamp-matched quality evidence file is supplied, these gates are not evaluated and no signal is quality-qualified.",
            "This is an independent implementation, not exact reproduction of the frozen historical executable.",
        ],
    }
    write_json(output_dir / "stage5_oos_summary.json", report)
    print(json.dumps({
        "status": report["status"],
        "events": replay.total_events,
        "runs": len(replay.runs),
        "errors": len(replay.errors),
        "benchmark_issues": replay.benchmark_issue_count,
        "ledger_sha256": replay.ledger_sha256,
    }, indent=2))
    if not replay.complete:
        return 4
    if portfolio_report is not None and not portfolio_report["complete"]:
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
