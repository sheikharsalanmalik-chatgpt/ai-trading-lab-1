"""Preflight Binance Vision daily checksum sidecars without downloading candle archives."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path

from atl_replay.ingestion import FROZEN_COHORT
from atl_replay.vision import check_daily_archive_sidecars


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--final-day", default="2026-12-31")
    parser.add_argument("--output", default="stage5_archive_preflight.json")
    parser.add_argument("--request-spacing-seconds", type=float, default=0.2)
    args = parser.parse_args()
    try:
        final_day = date.fromisoformat(args.final_day)
        if args.request_spacing_seconds < 0:
            raise ValueError("request-spacing-seconds must be nonnegative")
        missing = check_daily_archive_sidecars(
            final_day,
            symbols=FROZEN_COHORT,
            intervals=("1h", "4h"),
            request_spacing_seconds=args.request_spacing_seconds,
        )
        expected = len(FROZEN_COHORT) * 2
        report = {
            "schema_version": "stage5-archive-preflight-v0.1",
            "checked_at_utc": datetime.now(timezone.utc).isoformat(),
            "final_day_utc": final_day.isoformat(),
            "symbols": list(FROZEN_COHORT),
            "intervals": ["1h", "4h"],
            "sidecars_expected": expected,
            "sidecars_available_and_valid": expected - len(missing),
            "sidecars_missing_or_invalid": len(missing),
            "missing_or_invalid": missing,
            "status": "READY_FOR_INGESTION_PREFLIGHT_ONLY" if not missing else "BLOCKED_ARCHIVES_NOT_READY",
            "candle_archives_downloaded": False,
            "market_data_ingested": False,
            "replay_executed": False,
        }
        Path(args.output).write_text(
            json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        # Print the complete diagnostic list so GitHub Actions logs identify
        # every unavailable or malformed sidecar, not just the aggregate count.
        print(json.dumps({
            "status": report["status"],
            "sidecars_expected": expected,
            "sidecars_available_and_valid": report["sidecars_available_and_valid"],
            "sidecars_missing_or_invalid": len(missing),
            "missing_or_invalid": missing,
            "candle_archives_downloaded": False,
            "market_data_ingested": False,
            "replay_executed": False,
        }, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
