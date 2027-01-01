# Stage 5 historical evidence coverage auditor v0.1

## Purpose
The auditor checks whether declared historical provider coverage can support point-in-time quality gates for the frozen 27-symbol cohort. It audits metadata only: it does not connect to providers, download market data, validate measured values, or certify provider terms.

## Required coverage dimensions
For every symbol and field, the manifest describes exact time range (start inclusive, end exclusive), resolution, known gap intervals, point-in-time availability status, maximum availability lag, personal-use license status, processing permission status, and source identifiers / immutable provenance.

The eight required fields are turnover, spread, bid depth, ask depth, token identity, circulating supply, next-30-day unlock percentage, and point-in-time universe membership.

## Fail-closed rules
A requirement is COVERED only when the full requested range is covered, resolution is sufficiently fine, no declared gap overlaps the range, point-in-time availability is verified with zero positive lag, personal-use licensing is verified, processing permissions are verified, and source provenance is present.

Missing metadata, unknown licensing, unverified processing permissions, delayed publication, gaps, coarse resolution, or incomplete time coverage yield NOT_EVALUABLE. This auditor never upgrades metadata coverage into evidence-quality PASS.

## CLI
```bash
python scripts/audit_stage5_evidence_coverage.py --manifest provider_coverage_manifest.json --output stage5_evidence_coverage_report.json
```
Defaults audit the frozen OOS period 2026-10-18 12:00 UTC inclusive to 2026-12-17 12:00 UTC exclusive at a maximum 1-hour resolution. Dates and resolution can be overridden for a separately documented assessment.

Manifest schema version: stage5-evidence-coverage-v0.1. Each row is unique by (symbol, field) and includes provider, coverage_start_ms, coverage_end_ms_exclusive, resolution_ms, gaps, availability_status, max_availability_lag_ms, license_status, processing_status, and source_ids.

Exit codes: 0 = all metadata coverage requirements covered; 1 = valid report with one or more NOT_EVALUABLE requirements; 2 = invalid input or execution error.

## Important interpretation
- COVERED means only that declared metadata coverage meets structural checks. It is not independent verification of provider claims or license text.
- A separate quality-evidence file with actual source-backed measurements is still required by the replay quality gate.
- Binance Spot OHLCV candles alone cannot satisfy historical spread/depth fields.
- Do not run a cloud data pull while repository visibility and processor/retention safeguards remain unresolved.
- No provider is selected, connected, or purchased by this component.
