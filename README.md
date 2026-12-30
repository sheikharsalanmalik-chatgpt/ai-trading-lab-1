# AI Trading Lab

Personal, private-use research and validation workspace for the AI Trading Lab.

## Stage 5: Independent Historical Replay

The approved Stage 5 contract and immutable strategy rulebook remain authoritative. This implementation is research-only and is not represented as an exact reproduction of the frozen historical experiment.

### Merged foundation (main)

- Deterministic candle validation and indicator primitives.
- Five frozen Spot-long strategy-family signal generators.
- Binance Vision historical-data ingestion with checksum, timestamp, interval-alignment, and coverage validation.
- Cohort replay engine with 24-hour and 14-day holding horizons and three cost scenarios.
- Event-level ledger, provenance manifests, dataset hashes, and compact summaries.
- Fail-closed ingestion error reporting.
- Manual OOS GitHub Actions workflow with an explicit cloud-processing acknowledgement gate.
- CI test suite and OOS runner CLI smoke check.

### Implemented on open PR #2 (not yet merged)

- Rolling walk-forward planner and cohort executor.
- Five monthly-stepped windows, each with 6-month development, 1-month validation, and 1-month test periods.
- Each period is replayed independently under the same frozen rules. No fitting, parameter tuning, or strategy selection occurs.
- Manual walk-forward runner with 90+ day regime/indicator pre-roll and a 15-day exit buffer.
- Coverage/provenance report, labelled event ledger, and 450 summary rows across windows, periods, strategy families, horizons, and cost cases.
- Fail-closed completion for missing/gapped cohort data, replay errors, benchmark issues, or immature trades.
- CI smoke checks for both OOS and walk-forward runner CLIs.

### Verification status

- Merged foundation: 63 tests passed in the post-merge CI run.
- Current PR #2 head: 72 tests passed; both runner CLI smoke checks passed.
- These are code and synthetic-fixture checks only. They do **not** prove that full Binance Vision archives have been downloaded, that the 27-symbol walk-forward dataset is complete, or that any strategy is profitable.
- No full-cohort walk-forward replay or final OOS replay has yet been executed.

## Research guardrails

- Frozen strategy rules, historical aggregates, and original specifications are not to be silently edited.
- Development and validation periods are descriptive; test periods remain separate holdouts.
- Sequential compounding of independent trade returns is not a portfolio equity curve and must not be used to infer portfolio drawdown.
- OHLCV alone cannot establish point-in-time liquidity, spreads/depth, token identity, supply/unlock conditions, or survivorship-bias controls.
- No strategy is qualified. Paper-trading and live-execution gates remain closed.
- No exchange account connection, leverage, order placement, or live trading.
- The separate Rapid Gainers Scanner is out of scope and must not be modified.
- Raw candles are not intentionally persisted as repository artifacts; generated data-derived outputs must not be emitted to public logs or artifacts without an explicit privacy/processor review.
