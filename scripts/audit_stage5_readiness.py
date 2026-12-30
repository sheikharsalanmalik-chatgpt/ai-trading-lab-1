"""Combine Stage 5 ingestion and quality-coverage reports into a fail-closed preflight."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from atl_replay.readiness import build_readiness_report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ingestion-report", required=True)
    parser.add_argument("--evidence-coverage-report", required=True)
    parser.add_argument("--output", default="stage5_readiness_report.json")
    args = parser.parse_args()
    try:
        report = build_readiness_report(args.ingestion_report, args.evidence_coverage_report)
        Path(args.output).write_text(
            json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        print(json.dumps({
            "status": report["status"],
            "issue_count": len(report["issues"]),
            "output": args.output,
        }, sort_keys=True))
        return 0 if report["status"] == "READY_FOR_VALIDATION_RUN" else 1
    except (OSError, ValueError, TypeError) as exc:
        print(f"readiness audit failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
