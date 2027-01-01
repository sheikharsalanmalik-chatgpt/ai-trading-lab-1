"""Diagnose duplicate candle open-times and identify the Binance Vision archive sources."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, time as dt_time, timedelta, timezone
import json
from pathlib import Path
import time

from atl_replay.vision import BASE_URL, download_archive_bytes, fetch_vision_archive


def month_start(value: date) -> date:
    return date(value.year, value.month, 1)


def next_month(value: date) -> date:
    return date(value.year + (value.month == 12), 1 if value.month == 12 else value.month + 1, 1)


def day_range(start: date, end: date):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def candle_values(candle) -> dict:
    return {
        "open_time": candle.open_time,
        "close_time": candle.close_time,
        "open": candle.open,
        "high": candle.high,
        "low": candle.low,
        "close": candle.close,
        "volume": candle.volume,
        "quote_volume": candle.quote_volume,
    }


def find_duplicate_candles(rows: list[tuple[str, object]]) -> list[dict]:
    grouped = defaultdict(list)
    for source, candle in rows:
        grouped[candle.open_time].append((source, candle))
    duplicates = []
    for open_time, items in sorted(grouped.items()):
        if len(items) < 2:
            continue
        values = [candle_values(candle) for _, candle in items]
        duplicates.append({
            "open_time": open_time,
            "sources": [source for source, _ in items],
            "identical_values": all(value == values[0] for value in values[1:]),
            "values": values,
        })
    return duplicates


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="AVAXUSDT")
    parser.add_argument("--interval", default="4h", choices=("1h", "4h"))
    parser.add_argument("--start", default="2025-12-17T00:00:00+00:00")
    parser.add_argument("--end", default="2026-12-31T12:00:00+00:00")
    parser.add_argument("--retrieved-at", default=None)
    parser.add_argument("--request-spacing-seconds", type=float, default=0.2)
    parser.add_argument("--output", default="stage5_duplicate_archive_diagnostic.json")
    args = parser.parse_args()

    start = datetime.fromisoformat(args.start.replace("Z", "+00:00"))
    end = datetime.fromisoformat(args.end.replace("Z", "+00:00"))
    retrieved = datetime.fromisoformat((args.retrieved_at or datetime.now(timezone.utc).isoformat()).replace("Z", "+00:00"))
    if start.tzinfo is None or end.tzinfo is None or retrieved.tzinfo is None:
        parser.error("start, end and retrieved-at must include explicit UTC offsets")
    if end <= start or args.request_spacing_seconds < 0:
        parser.error("invalid time range or request spacing")

    start = start.astimezone(timezone.utc)
    end = end.astimezone(timezone.utc)
    retrieved = retrieved.astimezone(timezone.utc)
    start_ms = int(start.timestamp() * 1000)
    end_ms = int(end.timestamp() * 1000)
    retrieved_ms = int(retrieved.timestamp() * 1000)
    interval_ms = 3_600_000 if args.interval == "1h" else 14_400_000

    last_request = [None]
    def throttled_fetch(url: str):
        now = time.monotonic()
        if last_request[0] is not None:
            wait = args.request_spacing_seconds - (now - last_request[0])
            if wait > 0:
                time.sleep(wait)
        result = download_archive_bytes(url)
        last_request[0] = time.monotonic()
        return result

    source_rows = []
    sources = []
    missing_archives = []
    errors = []
    current_month = month_start(start.date())
    last_month = month_start((datetime.fromtimestamp((end_ms - 1) / 1000, timezone.utc)).date())

    while current_month <= last_month:
        following_month = next_month(current_month)
        month_end_ms = int(datetime.combine(following_month, dt_time.min, timezone.utc).timestamp() * 1000)
        monthly_url = (
            f"{BASE_URL}/monthly/klines/{args.symbol}/{args.interval}/"
            f"{args.symbol}-{args.interval}-{current_month:%Y-%m}.zip"
        )
        monthly_result = None
        if month_end_ms <= retrieved_ms:
            try:
                monthly_result = fetch_vision_archive(monthly_url, archive_fetcher=throttled_fetch)
            except Exception as exc:
                errors.append({"url": monthly_url, "error_type": type(exc).__name__, "message": str(exc)})

        if monthly_result is not None:
            rows, digest = monthly_result
            selected = [c for c in rows if start_ms <= c.open_time < end_ms]
            source_name = monthly_url.rsplit("/", 1)[-1]
            source_rows.extend((source_name, candle) for candle in selected)
            sources.append({"archive": source_name, "sha256": digest, "rows_in_range": len(selected)})
        else:
            day_start = max(current_month, start.date())
            day_end = min(following_month - timedelta(days=1), (datetime.fromtimestamp((end_ms - 1) / 1000, timezone.utc)).date())
            for day in day_range(day_start, day_end):
                daily_url = (
                    f"{BASE_URL}/daily/klines/{args.symbol}/{args.interval}/"
                    f"{args.symbol}-{args.interval}-{day:%Y-%m-%d}.zip"
                )
                try:
                    daily_result = fetch_vision_archive(daily_url, archive_fetcher=throttled_fetch)
                except Exception as exc:
                    errors.append({"url": daily_url, "error_type": type(exc).__name__, "message": str(exc)})
                    continue
                if daily_result is None:
                    missing_archives.append(daily_url)
                    continue
                rows, digest = daily_result
                selected = [c for c in rows if start_ms <= c.open_time < end_ms]
                source_name = daily_url.rsplit("/", 1)[-1]
                source_rows.extend((source_name, candle) for candle in selected)
                sources.append({"archive": source_name, "sha256": digest, "rows_in_range": len(selected)})
        current_month = following_month

    duplicates = find_duplicate_candles(source_rows)
    unique_open_times = len({c.open_time for _, c in source_rows})
    expected_candles = (end_ms - start_ms) // interval_ms
    report = {
        "schema_version": "stage5-duplicate-archive-diagnostic-v0.1",
        "symbol": args.symbol,
        "interval": args.interval,
        "history_start_utc": start.isoformat(),
        "history_end_exclusive_utc": end.isoformat(),
        "retrieved_at_utc": retrieved.isoformat(),
        "archives_checked": len(sources),
        "source_archives": sources,
        "rows_total": len(source_rows),
        "unique_open_times": unique_open_times,
        "expected_candles_for_full_aligned_window": expected_candles,
        "duplicate_open_time_count": len(duplicates),
        "duplicate_row_excess": sum(len(item["sources"]) - 1 for item in duplicates),
        "duplicates": duplicates,
        "missing_archives": missing_archives,
        "errors": errors,
        "status": "INCOMPLETE_SOURCE_ERRORS" if errors or missing_archives else ("DUPLICATES_FOUND" if duplicates else "NO_DUPLICATES"),
    }
    Path(args.output).write_text(json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": report["status"],
        "symbol": report["symbol"],
        "interval": report["interval"],
        "archives_checked": report["archives_checked"],
        "rows_total": report["rows_total"],
        "unique_open_times": report["unique_open_times"],
        "duplicate_open_time_count": report["duplicate_open_time_count"],
        "duplicate_row_excess": report["duplicate_row_excess"],
        "missing_archives": len(missing_archives),
        "errors": len(errors),
        "duplicates": duplicates,
    }, sort_keys=True))
    return 0 if not errors and not missing_archives else 2


if __name__ == "__main__":
    raise SystemExit(main())
