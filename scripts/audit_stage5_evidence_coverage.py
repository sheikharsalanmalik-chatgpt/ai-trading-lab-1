"""Audit Stage 5 evidence coverage metadata; no provider calls or data downloads."""
from __future__ import annotations
import argparse, json, sys
from datetime import datetime, timezone
from pathlib import Path
from atl_replay.ingestion import FROZEN_COHORT
from atl_replay.coverage import REQUIRED_QUALITY_FIELDS, audit_coverage, build_requirements, load_coverage_manifest, summarize_decisions

def parse_utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamps must include an explicit UTC offset")
    return int(parsed.astimezone(timezone.utc).timestamp() * 1000)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output", default="stage5_evidence_coverage_report.json")
    parser.add_argument("--start", default="2026-10-18T12:00:00Z")
    parser.add_argument("--end-exclusive", default="2026-12-17T12:00:00Z")
    parser.add_argument("--max-resolution-ms", type=int, default=3600000)
    args = parser.parse_args()
    try:
        evidence = load_coverage_manifest(json.loads(Path(args.manifest).read_text(encoding="utf-8")))
        requirements = build_requirements(FROZEN_COHORT, parse_utc(args.start), parse_utc(args.end_exclusive), args.max_resolution_ms)
        report = summarize_decisions(audit_coverage(requirements, evidence))
        report["schema_version"] = "stage5-evidence-coverage-report-v0.1"
        report["scope"] = {"symbols": list(FROZEN_COHORT), "fields": list(REQUIRED_QUALITY_FIELDS),
            "start_utc_inclusive": args.start, "end_utc_exclusive": args.end_exclusive,
            "max_resolution_ms": args.max_resolution_ms, "provider_queries_performed": False,
            "market_data_downloaded": False}
        Path(args.output).write_text(json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\\n", encoding="utf-8")
        print(json.dumps({k:v for k,v in report.items() if k != "decisions"}, sort_keys=True))
        return 0 if report["status"] == "COVERAGE_COMPLETE" else 1
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(f"coverage audit failed: {exc}", file=sys.stderr); return 2

if __name__ == "__main__":
    raise SystemExit(main())
