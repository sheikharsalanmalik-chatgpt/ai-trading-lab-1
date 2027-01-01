"""Run the frozen Stage 5 17th-anchored rolling 6/1/1 walk-forward test."""
from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean, median
import sys

from atl_replay.execution import FAMILIES
from atl_replay.ingestion import FROZEN_COHORT
from atl_replay.replay import run_cohort_replay
from atl_replay.vision import ingest_vision_cohort
from atl_replay.walkforward import build_stage5_walk_forward_windows


UTC = timezone.utc
WINDOW_START = datetime(2025, 12, 17, 0, 0, tzinfo=UTC)
WINDOW_END = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)
HISTORY_START = WINDOW_START
# Include the completed 14-day exit candle for the final 17 Nov–17 Dec test fold.
HISTORY_END = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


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
    regimes = {}
    for field_name in ("btc_regime", "asset_volatility_regime"):
        buckets = defaultdict(list)
        for event in closed:
            buckets[getattr(event, field_name) or "UNKNOWN"].append(event.net_return)
        regimes[field_name] = {
            label: {"closed_events": len(values), "mean_net_return": mean(values)}
            for label, values in sorted(buckets.items()) if values
        }
    by_day = defaultdict(set)
    for event in events:
        day = datetime.fromtimestamp(event.signal_time_ms / 1000, UTC).date().isoformat()
        by_day[day].add(event.symbol)
    clusters = {day: len(items) for day, items in by_day.items() if len(items) > 1}
    return {
        "events_total": len(events),
        "closed": len(closed),
        "maturity_pending": pending,
        "rejected": rejected,
        "symbols_with_closed_events": len(symbols),
        "per_symbol_arithmetic_net_return_contribution": dict(sorted(symbol_totals.items())),
        "regime_breakdown": regimes,
        "cross_symbol_signal_clusters": {
            "days_with_multiple_symbols": len(clusters),
            "maximum_symbols_on_one_utc_day": max(clusters.values(), default=0),
            "symbols_per_day": dict(sorted(clusters.items())),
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


def build_fold_summaries(events, window):
    """Summarize development, validation and test phases for one fold."""
    phases = (
        ("development", window.development_start_utc, window.development_end_utc_exclusive),
        ("validation", window.validation_start_utc, window.validation_end_utc_exclusive),
        ("test", window.test_start_utc, window.test_end_utc_exclusive),
    )
    summaries = []
    for phase, phase_start, phase_end in phases:
        start_ms = ms(datetime.fromisoformat(phase_start))
        end_ms = ms(datetime.fromisoformat(phase_end))
        for family in sorted(FAMILIES):
            for horizon in (24, 336):
                for slippage in (5, 10, 20):
                    selected = [
                        event for event in events
                        if event.family == family
                        and event.horizon_hours == horizon
                        and event.slippage_bps_per_side == slippage
                        and start_ms <= event.signal_time_ms < end_ms
                    ]
                    summaries.append({
                        "fold_index": window.index,
                        "phase": phase,
                        "phase_start_utc": phase_start,
                        "phase_end_utc_exclusive": phase_end,
                        "development_start_utc": window.development_start_utc,
                        "development_end_utc_exclusive": window.development_end_utc_exclusive,
                        "validation_start_utc": window.validation_start_utc,
                        "validation_end_utc_exclusive": window.validation_end_utc_exclusive,
                        "test_start_utc": window.test_start_utc,
                        "test_end_utc_exclusive": window.test_end_utc_exclusive,
                        "family": family,
                        "horizon_hours": horizon,
                        "round_trip_cost_bps": 20 + 2 * slippage,
                        "slippage_bps_per_side": slippage,
                        **summarize(selected),
                    })
    return summaries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="stage5-walkforward-output")
    parser.add_argument("--request-spacing-seconds", type=float, default=0.2)
    args = parser.parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    windows = build_stage5_walk_forward_windows(WINDOW_START, WINDOW_END)

    try:
        ingestion = ingest_vision_cohort(
            ms(HISTORY_START),
            ms(HISTORY_END),
            now.isoformat(),
            symbols=FROZEN_COHORT,
            request_spacing_seconds=args.request_spacing_seconds,
        )
    except Exception as exc:
        write_json(output_dir / "stage5_walkforward_ingestion_report.json", {
            "status": "FAILED_INGESTION_EXCEPTION",
            "checked_at_utc": now.isoformat(),
            "history_start_utc": HISTORY_START.isoformat(),
            "history_end_exclusive_utc": HISTORY_END.isoformat(),
            "symbols_expected": list(FROZEN_COHORT),
            "datasets_expected": len(FROZEN_COHORT) * 2,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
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
            "requested_start_time_ms": manifest.requested_start_time_ms,
            "requested_end_time_ms": manifest.requested_end_time_ms,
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
        "history_start_utc": HISTORY_START.isoformat(),
        "history_end_exclusive_utc": HISTORY_END.isoformat(),
        "symbols_expected": list(FROZEN_COHORT),
        "dataset_count": len(ingestion.datasets),
        "datasets_expected": len(FROZEN_COHORT) * 2,
        "failures": ingestion.failures,
        "coverage_issues": ingestion.coverage_issues,
        "manifests": manifests,
    }
    write_json(output_dir / "stage5_walkforward_ingestion_report.json", ingestion_report)
    if not ingestion.complete:
        print("Walk-forward ingestion incomplete; execution blocked.", file=sys.stderr)
        return 3

    fold_records = []
    ledger_rows = []
    all_test_events = []
    all_pending = 0
    all_errors = []
    benchmark_issues = 0
    total_symbol_runs = 0
    for window in windows:
        replay = run_cohort_replay(
            ingestion,
            oos_start_ms=ms(datetime.fromisoformat(window.development_start_utc)),
            oos_end_ms=ms(datetime.fromisoformat(window.test_end_utc_exclusive)),
            horizons=(24, 336),
            slippage_scenarios=(5, 10, 20),
            fee_bps_per_side=10,
            symbols=FROZEN_COHORT,
        )
        fold_events = [event for run in replay.runs for event in run.events]
        pending = sum(event.status == "MATURITY_PENDING" for event in fold_events)
        all_pending += pending
        all_errors.extend({"fold_index": window.index, **error} for error in replay.errors)
        benchmark_issues += replay.benchmark_issue_count
        total_symbol_runs += len(replay.runs)
        fold_records.append({
            "fold_index": window.index,
            "replay_complete": replay.complete and pending == 0,
            "events_total": len(fold_events),
            "test_event_rows_across_variants": sum(
                window.test_start_utc <= datetime.fromtimestamp(event.signal_time_ms / 1000, UTC).isoformat()
                < window.test_end_utc_exclusive
                for event in fold_events
            ),
            "maturity_pending_events": pending,
            "benchmark_issue_count": replay.benchmark_issue_count,
            "errors": replay.errors,
            "ledger_sha256": replay.ledger_sha256,
        })
        for event in fold_events:
            ledger_rows.append({"fold_index": window.index, **asdict(event)})
            if (
                ms(datetime.fromisoformat(window.test_start_utc))
                <= event.signal_time_ms
                < ms(datetime.fromisoformat(window.test_end_utc_exclusive))
            ):
                all_test_events.append(event)
        fold_records[-1]["summaries"] = build_fold_summaries(fold_events, window)

    import hashlib
    ledger_bytes = json.dumps(ledger_rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    combined_ledger_sha256 = hashlib.sha256(ledger_bytes).hexdigest()
    status = "COMPLETE" if not all_errors and benchmark_issues == 0 and all_pending == 0 else "INCOMPLETE"
    write_json(output_dir / "stage5_walkforward_event_ledger.json", {
        "replay_version": "0.2",
        "walkforward_protocol": "6m_development_1m_validation_1m_test_step_1m_17th_anchor",
        "fold_event_rows": len(ledger_rows),
        "unique_test_event_rows": len(all_test_events),
        "combined_ledger_sha256": combined_ledger_sha256,
        "events": ledger_rows,
    })
    report = {
        "status": status,
        "walkforward_protocol": "6m_development_1m_validation_1m_test_step_1m_17th_anchor",
        "checked_at_utc": now.isoformat(),
        "history_start_utc": HISTORY_START.isoformat(),
        "history_end_exclusive_utc": HISTORY_END.isoformat(),
        "symbols": list(FROZEN_COHORT),
        "fold_count": len(windows),
        "folds": [asdict(window) for window in windows],
        "symbol_runs_total_across_folds": total_symbol_runs,
        "fold_event_rows_including_overlapping_dev_validation": len(ledger_rows),
        "test_event_rows_across_variants": len(all_test_events),
        "maturity_pending_events_across_folds": all_pending,
        "benchmark_issue_count": benchmark_issues,
        "errors": all_errors,
        "combined_ledger_sha256": combined_ledger_sha256,
        "fold_results": fold_records,
        "limitations": [
            "Development and validation phases are diagnostic only; frozen strategy rules are not tuned or changed.",
            "Test folds are non-overlapping. Development/validation event rows intentionally repeat across adjacent folds.",
            "Raw event counts and same-day cross-symbol clusters are descriptive; the official independent-event clustering method remains a separate approval/evidence gate.",
            "This event replay does not create a portfolio equity curve or portfolio max drawdown.",
            "The fixed 27-symbol cohort is not survivorship-bias corrected.",
            "OHLCV does not supply historical spread/depth, token identity, circulating supply or unlock evidence.",
        ],
    }
    write_json(output_dir / "stage5_walkforward_summary.json", report)
    print(json.dumps({
        "status": status,
        "folds": len(windows),
        "test_event_rows_across_variants": len(all_test_events),
        "fold_event_rows": len(ledger_rows),
        "runs": total_symbol_runs,
        "pending": all_pending,
        "errors": len(all_errors),
        "benchmark_issues": benchmark_issues,
    }, sort_keys=True))
    return 0 if status == "COMPLETE" else 4


if __name__ == "__main__":
    raise SystemExit(main())
