"""Preflight every required Binance Vision history checksum sidecar without ZIP downloads."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from atl_replay.vision import check_history_archive_sidecars


DEFAULT_START = "2026-07-20T08:00:00+00:00"
DEFAULT_END = "2026-12-31T12:00:00+00:00"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default=DEFAULT_START)
    parser.add_argument("--end", default=DEFAULT_END)
    parser.add_argument("--retrieved-at", default=None)
    parser.add_argument("--request-spacing-seconds", type=float, default=0.2)
    parser.add_argument("--output", default="stage5_history_archive_preflight.json")
    args = parser.parse_args()
    try:
        start = datetime.fromisoformat(args.start.replace("Z", "+00:00"))
        end = datetime.fromisoformat(args.end.replace("Z", "+00:00"))
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must include explicit UTC offsets")
        retrieved_at = args.retrieved_at or datetime.now(timezone.utc).isoformat()
        report = check_history_archive_sidecars(
            int(start.timestamp() * 1000),
            int(end.timestamp() * 1000),
            retrieved_at,
            request_spacing_seconds=args.request_spacing_seconds,
        )
        Path(args.output).write_text(
            json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({
            "status": report["status"],
            "symbols": len(report["symbols"]),
            "intervals": report["intervals"],
            "monthly_sidecars_checked": report["monthly_sidecars_checked"],
            "daily_sidecars_checked": report["daily_sidecars_checked"],
            "sidecars_expected": report["sidecars_expected"],
            "sidecars_available_and_valid": report["sidecars_available_and_valid"],
            "sidecars_missing_or_invalid": report["sidecars_missing_or_invalid"],
            "missing_or_invalid": report["missing_or_invalid"],
            "monthly_fallbacks": report["monthly_fallbacks"],
            "candle_archives_downloaded": report["candle_archives_downloaded"],
            "market_data_ingested": report["market_data_ingested"],
            "replay_executed": report["replay_executed"],
        }, sort_keys=True))
        return 0 if report["sidecars_missing_or_invalid"] == 0 else 2
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
