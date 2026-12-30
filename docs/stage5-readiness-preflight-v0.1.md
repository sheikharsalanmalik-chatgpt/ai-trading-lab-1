# Stage 5 combined readiness preflight v0.1

## Purpose

Combine the historical candle-ingestion report and point-in-time market-quality coverage report into one deterministic, fail-closed readiness decision before expensive validation runs.

## Run

```bash
python scripts/audit_stage5_readiness.py \
  --ingestion-report stage5-output/stage5_ingestion_report.json \
  --evidence-coverage-report stage5_evidence_coverage_report.json \
  --output stage5_readiness_report.json
```

Exit codes: 0 = READY_FOR_VALIDATION_RUN; 1 = BLOCKED; 2 = invalid/missing input or execution error.

## Required checks

- Exactly 54 candle datasets: every symbol in the frozen 27-symbol cohort at 1h and 4h.
- Each candle manifest has a positive row count, valid SHA-256 hashes, zero gaps and zero leading/trailing missing candles.
- Each candle dataset's declared request range covers the frozen OOS interval.
- Exactly 216 quality decisions: 27 symbols x 8 required quality fields.
- Exact frozen symbols, fields and OOS date range.
- Every quality decision is COVERED and has provider and source provenance.

## Interpretation

READY_FOR_VALIDATION_RUN means only that the supplied reports are structurally complete and mutually match the frozen experiment scope. It does not independently prove provider claims, source data correctness, license rights or processor safeguards. It does not mean OOS replay, walk-forward, portfolio simulation or strategy qualification has run.

The tool is metadata-only. It does not download candles, query providers, execute trades or dispatch cloud processing. A missing, malformed, duplicate, incomplete or mismatched input blocks readiness.
