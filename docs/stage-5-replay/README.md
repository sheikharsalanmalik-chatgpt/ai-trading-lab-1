# Stage 5 Independent Replay

Governed by **Deterministic Independent Replay Contract v0.2 — Approved — 29 Dec 2026** and the immutable **Five Crypto Strategy Families — Executable Rules v1.0**.

## Current status — 2 Jan 2027

- Contract: approved.
- Deterministic indicators, candle validation, family signal generation and family-aware execution primitives: implemented.
- Binance Vision monthly/daily archive ingestion with SHA-256 verification and provenance manifests: implemented; full live cohort ingestion has not yet been run.
- Event-level ledger, symbol replay and cohort orchestration across configured horizons/cost scenarios: implemented; full 27-symbol execution has not yet been run.
- Manual OOS replay runner and GitHub Actions workflow: merged to main in PR #1. The full run requires an explicit `cloud_processing_authorized=true` dispatch acknowledgement, probes all 54 final-day checksum sidecars before ingestion, prefers completed monthly archives for elapsed months, and does not upload replay reports/event ledgers as artifacts.
- A separate manual checksum-only preflight is implemented in PR #12 and also included in the Stage 5 portfolio branch. It checks all 54 final-day sidecars at a controlled request rate, downloads no candle ZIPs, performs no market-data ingestion and executes no replay. GitHub requires a workflow_dispatch file to exist on the default branch before it can be run manually; it is therefore not dispatchable until the workflow is merged to main.
- Stage 5 PR CI before the latest preflight increment: PR #2 passed 72 tests, PR #3 passed 91 tests, and PR #4 passed 169 tests. The latest preflight changes have their own CI run pending.
- Binance Vision Terms v1.1/FAQ (21 Dec 2026) permit personal non-production backtesting and own-funds trading, with processor-only restrictions for cloud/AI providers and specific conditions for aggregate publication. See `docs/stage5-data-processing-compliance-v1.1.md`.
- Stage 5 acceptance: **IN PROGRESS / NOT PASSED**. Paper gate remains closed.
- Stage 5 acceptance: **IN PROGRESS / NOT PASSED**. Paper gate remains closed.

## Verified implementation details

- Five Spot-long family signal generators use the frozen v1.0 entry conditions. Synchronized signals are timestamped at the completed UTC close boundary, not the opening timestamp of the 4h candle. Breakout confirmation is timestamped at the completed retest candle's UTC close boundary.
- The OOS signal window is start-inclusive/end-exclusive. A signal closing exactly at 2026-12-17 12:00 UTC is outside the approved window; the last eligible synchronized close is 2026-12-17 08:00 UTC.
- EMA, ATR(14), RSI(14), quote-volume RV (4 recent / preceding 16), BTC trend and 540-observation volatility-rank primitives are implemented.
- Dataset manifests record requested start/end bounds, leading/trailing missing-candle counts, internal gaps, source artifact SHA-256 hashes and deterministic candle-content hashes.
- Historical ingestion reads Binance Vision monthly/daily Spot archives, verifies ZIP files against SHA-256 sidecars, normalizes post-2025 microsecond timestamps to UTC milliseconds, and records missing archives/gaps. Raw candles remain in memory.
- A separate Binance REST adapter exists for API Market Data Terms use; it is not the historical replay source.
- Family-aware execution implements the 10-bar rolling-low stop proxy, 0.25 ATR buffer, >1 ATR entry-gap rejection, 2R target, family-specific close exits, stop-first same-candle precedence, 24h/14d maturity and explicit 24h per-symbol/per-family cooldown decisions.
- Symbol and cohort replay functions preserve accepted, rejected, closed and maturity-pending events, with event-level canonical serialization and ledger hashes. Closed events now retain realized R multiples. The cohort runner can execute each of five families at 24h and 14d horizons across 5/10/20 bps per-side slippage scenarios with 10 bps per-side fees.
- A deterministic rolling walk-forward planner and cohort executor construct half-open UTC windows for the approved 6-month development / 1-month validation / 1-month test schedule, advancing monthly. The executor separately replays all three periods with frozen rules; development/validation metrics are descriptive only, with no fitting, tuning or parameter selection. `scripts/run_stage5_walkforward.py` runs the full 12-month pre-OOS evaluation (2025-10-01 to 2026-10-01 UTC), with 90+ days of pre-roll and a 15-day exit-maturity buffer. It retains all 450 family/horizon/cost/period summary rows across five windows, including zero-event variants, and fails closed on incomplete data or pending maturities. Changes are isolated on feature branch `stage-5/walkforward-runner-v0.1` pending CI.
- The OOS runner emits all 30 family/horizon/cost summary rows, including zero-event variants, plus symbol contributions, BTC/volatility regime breakdowns, event-matched benchmarks and same-day cross-symbol cluster counts. It explicitly does not invent a portfolio equity curve or drawdown.
- The completed 63-test CI run validates components, synthetic orchestration fixtures, OOS summary logic, walk-forward input validation and archive timestamp handling; CI also smoke-checks the runner CLI. These tests are not evidence of a successful live historical archive ingestion or full-cohort replay.

## Remaining blockers

1. Run the checksum-only preflight for all 54 final-day sidecars. If available, review the selected processor's retention, access, logs and export controls before any full archive download. Then retrieve and validate complete 1h/4h Binance Vision history for all 27 symbols, including sufficient indicator pre-roll and post-window exit candles. Preserve every manifest and coverage issue.
2. Execute all ten family/horizon variants over the frozen OOS signal window. The last eligible synchronized signal close is 2026-12-17 08:00 UTC; its 14-day deadline is 2026-12-31 08:00 UTC. The execution rule requires the first completed 1h candle at/after that deadline, which closes at 09:00 UTC. The 4h series stops at its last completed 08:00 UTC boundary. Affected events remain pending until the required exit candle and archive are available.
3. Confirm that the chosen processing environment satisfies the applicable Binance Vision processor conditions before any archive download. The hosted workflow's explicit cloud-processing authorization input is an operator acknowledgement, not a legal determination. The runner does not upload artifacts, but GitHub workflow logs are retained by platform settings and must be reviewed; a compact status summary and ledger hash are currently printed.
4. Produce full event-level outputs and 30/40/60 bps cost sensitivity, event-matched BTC/ETH benchmarks, BTC trend and asset-volatility regime attribution, symbol contribution and cross-symbol event-cluster analysis.
5. Reconcile event-level differences against immutable frozen aggregate records. Do not force-match or overwrite historical records.
6. Validate and merge the walk-forward executor/runner feature branch, then retrieve the full historical cohort and execute the rolling chronological development/validation/test windows. The runner fails closed if any selected symbol/interval has missing archives, gaps or insufficient coverage; cohort history limitations must be surfaced, not concealed.
7. Obtain a defensible historical point-in-time universe and delisted-asset treatment. The fixed 27-symbol cohort alone does not correct survivorship bias.
8. Validate portfolio drawdown only under the approved simulation-only risk policy and a correctly evidenced equity base and allocation model. The $500 accounting record is not automatically the policy equity base.
9. Validate external point-in-time quality gates (turnover, spread/depth, token identity, supply/unlock checks). OHLCV alone cannot certify these conditions.

## Frozen validation gates

- At least 30 independent OOS events across at least 8 symbols.
- Positive net expectancy and profit factor >= 1.20 after base costs.
- Maximum drawdown <= 15%.
- No single symbol contributes >25% of net profit.
- Positive result under 20 bps/side slippage.
- Chronological walk-forward and survivorship-bias controls.

No strategy may pass by relaxing thresholds or excluding inconvenient events after results are observed.

Research and historical simulation only. No paper trading, live trading, leverage, exchange account connections or order execution. The separate Rapid Gainers Scanner is out of scope and must not be modified.
