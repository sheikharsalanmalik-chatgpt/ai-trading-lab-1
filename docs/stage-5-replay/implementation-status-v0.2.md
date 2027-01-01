# Stage 5 implementation checkpoint: Independent Replay v0.2

Date: 2026-12-30 UTC  
Authority: approved Notion contract v0.2 and immutable Five Crypto Strategy Families v1.0.

## Delivered in repository

- Cohort identifier correction v1.0.1: original v1.0 symbol tuple retained as `FROZEN_COHORT_V1_0`; active v1.0.1 differs only by `XPLUSUSDT` -> `XPLUSDT` (XPL/USDT). Regression tests prove the old tuple remains intact and exactly one identifier changes. This is an identifier repair, not a strategy-rule or intended asset-membership change. See `docs/stage5-cohort-correction-v1.0.1.md`.

- Python package scaffold, version 0.2.0.
- Completed-candle Binance kline parsing and OHLC, duplicate-timestamp and interval-gap validation.
- SMA-seeded EMA, Wilder ATR(14), Wilder RSI(14), quote-volume RV (4 recent / preceding 16), BTC 4h trend regime and historical volatility-rank primitives.
- Five Spot-long family signal generators, including the breakout-retest state machine, implemented against the frozen v1.0 entry conditions. Signals are now timestamped at the completed UTC close boundary; the exclusive OOS end boundary is tested.
- Binance Vision monthly/daily historical archive ingestion with SHA-256 sidecar verification, post-2025 microsecond timestamp normalization, provenance manifests and explicit missing-archive/gap reporting. For an elapsed calendar month, the adapter now prefers its completed monthly archive even when the replay cutoff is mid-month, falling back to daily archives if the monthly file is not yet published. This reduces final-month archive requests without extending the requested candle range.
- Separate Binance REST adapter retained for API Market Data Terms use; it is not the historical replay source.
- Family-aware execution: 10-bar rolling-low stop proxy minus 0.25 ATR, >1 ATR entry-gap rejection, 2R target, family failure exits, stop-first same-candle precedence, 24h per-symbol/per-family cooldown and maturity-pending state.
- Symbol-level replay orchestration, event-level canonical ledger serialization and SHA-256 integrity hash, benchmark alignment and regime/context capture.
- Corrected signal-time semantics across signal generation, execution validation, replay context and tests. The last eligible synchronized close before the OOS end is 2026-12-17 08:00 UTC; a close at 12:00 UTC is excluded. Added a direct exclusive-boundary regression test.
- Added realized R multiple to each closed event and made it a required ledger field.
- Added interval-aligned archive end bounds so the 1h dataset can include the 08:00-09:00 UTC exit candle while the 4h dataset stops at its last completed 08:00 UTC boundary.
- Added a controlled manual OOS runner for the frozen 27-symbol cohort. It performs a live preflight of all 54 required final-day (27 symbols x 1h/4h) Binance Vision checksum sidecars, then retrieves and verifies the archives in memory. It fails closed on unavailable archives or incomplete coverage and writes only manifests, event ledger and compact summaries.
- Added grouped summaries for all 30 family/horizon/cost combinations, including zero-event variants, per-symbol net contribution, BTC/volatility regime breakdown, event-matched BTC/ETH returns and same-day cross-symbol event clusters. Portfolio drawdown is deliberately not inferred.
- Added a deterministic chronological walk-forward window planner for the approved 6-month development / 1-month validation / 1-month test schedule with monthly advancement. It creates half-open UTC calendar windows only; it does not tune or fit strategies. Integration with a full 12-month dataset and execution of the windows remain outstanding.
- Added a manual GitHub Actions workflow with an explicit `cloud_processing_authorized=true` dispatch input. The workflow no longer uploads or retains replay reports/event ledgers as workflow artifacts. This is a fail-closed operator acknowledgement, not a legal determination that GitHub satisfies the Binance Vision processor conditions. Raw candles are not committed.
- GitHub Actions component-test workflow. Latest verified hosted run: 63 tests passed (run 52820802262, 31 Dec 2026), including monthly-archive preference, walk-forward input validation and archive retrieval timestamp validation.
- The versioned 27-symbol cohort is encoded in the ingestion module; v1.0 and v1.0.1 are both retained for audit/rollback.

## Not delivered / not yet validated

- Confirm that the selected processing environment satisfies Binance Vision's processor conditions before downloading archives. The hosted workflow requires an explicit cloud-processing acknowledgement, but the provider's legal/contractual compliance is not certified by this code.
- Full 27-symbol Binance Vision history for the approved interval, with sufficient pre-roll and post-window exit coverage. The manual runner is implemented, but no complete cohort dataset or dataset manifest set has yet been produced.
- Ten completed family/horizon replay variants over all 27 symbols, including retained accepted, rejected, closed and maturity-pending events.
- Data-derived result summaries for all 30 family/horizon/cost combinations, event-matched BTC/ETH benchmarks, BTC trend and asset-volatility regime attribution, symbol contribution and cross-symbol event clustering. The reporting code is implemented; no full-cohort outputs have yet been generated or validated.
- Reconciliation of independent event-level results against the immutable frozen aggregate records. Do not force-match or overwrite historical results.
- Execute the new rolling chronological walk-forward planner against a full 12-month 1h/4h dataset (6-month development / 1-month validation / 1-month test windows, advancing monthly). The planner is implemented, but dataset expansion and actual window runs remain outstanding.
- Historical point-in-time universe and delisted-asset survivorship controls. The fixed 27-symbol cohort alone is not survivorship-bias correction.
- Portfolio maximum drawdown and concentration under the approved simulation-only 3% planned risk per position / maximum 2 concurrent positions / 6% combined planned risk policy. The $500 accounting record is not assumed to be the risk-policy equity base.
- Final 14-day maturity: the last eligible synchronized signal close is 2026-12-17 08:00 UTC and its maximum-hold deadline is 2026-12-31 08:00 UTC. The execution convention exits at the close of the first completed 1h candle at or after that deadline, so the required 1h history includes the candle closing at 09:00 UTC; the 4h history ends at its last completed 08:00 UTC boundary. The runner no longer waits for a fixed calendar timestamp: it probes the 54 required final-day Binance Vision checksum sidecars and proceeds as soon as they are published. If any are unavailable, it records the exact missing sidecars and exits safely for retry. Affected swing events remain MATURITY_PENDING until their required exit candles are present.
- Independent review of signal timestamp alignment, breakout retest behavior and end-to-end cohort replay outputs. Component tests passing do not validate performance.

## Frozen scope and guardrails

- Binance Spot, long-only, 27-symbol approved intended asset cohort; the active identifier revision is v1.0.1, with original v1.0 preserved.
- OOS signal window: 2026-10-18 12:00 UTC inclusive to 2026-12-17 12:00 UTC exclusive.
- Post-window candles may resolve exits only for signals generated inside the frozen OOS window.
- Ten family/horizon variants: five frozen families x 24h and 14-day maximum holding horizons.
- Cost cases: 30 / 40 / 60 bps round trip (10 bps taker fee per side plus 5 / 10 / 20 bps slippage per side).
- No parameter tuning, threshold relaxation, strategy rule changes or selection based on OOS results.
- Original v1.0 rules and historical aggregate records remain immutable.
- No paper trading, live trading, leverage, exchange account connections or order execution.
- Separate Rapid Gainers Scanner is out of scope and must not be modified.

## Latest verification

- Latest GitHub Actions run 52820802262 completed successfully: **63 passed in 0.13s**. CI also smoke-checks the OOS runner CLI.
- This is component and synthetic-fixture CI only. It does not validate live Binance Vision retrieval or historical strategy performance.
- Timestamp audit found and corrected a material boundary defect: the prior code used the 4h candle open as the signal time, which could misclassify signals at the exclusive OOS end. Signal timestamps now use the completed UTC close boundary, and execution checks enforce the same convention.

## Decision

Stage 5 remains **IN PROGRESS / NOT PASSED**. No strategy qualifies. The paper gate remains closed. The repository is an implemented and unit-tested replay foundation, not a completed historical performance validation.