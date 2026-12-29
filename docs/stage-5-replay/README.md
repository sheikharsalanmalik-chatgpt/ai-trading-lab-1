# Stage 5 Independent Replay

Governed by **Deterministic Independent Replay Contract v0.2 — Approved — 29 Dec 2026** and the immutable **Five Crypto Strategy Families — Executable Rules v1.0**.

## Current status — 30 Dec 2026

- Contract: approved.
- Core deterministic indicators, candle validation, execution primitives and basic metrics: committed.
- Dataset provenance manifest and event-ledger schema: committed.
- Five Spot-long family signal generator: committed as an initial implementation of the v1.0 entry conditions.
- Unit-test workflow: configured; latest hosted run is not yet visible/verified.
- Full 27-symbol replay: not executed.
- Stage 5 acceptance: not passed. Paper gate remains closed.

## Implementation boundaries and known gaps

1. Signal generation requires contiguous synchronized completed Spot 1h/4h candles and matching BTC/ETH 4h benchmark candles. Gaps fail closed; a future ingestion layer must segment data and preserve gap boundaries.
2. The signal module does not certify external quality gates such as Spot turnover, spread/depth, token identity, supply/unlock status. These must be supplied by a separate point-in-time eligibility dataset.
3. Family-specific structural stops, entry-gap rejection, failure exits, 24h per-symbol/per-family cooldown, 24h/14d holding horizons, stop-first same-candle handling and trade/event orchestration still need integration and tests.
4. The replay runner must generate ten independent family/horizon results, retain rejected and maturity-pending events, and calculate cost scenarios at 5/10/20 bps slippage per side with the approved 10 bps taker fee per side.
5. Dataset retrieval must preserve source, UTC retrieval time, coverage, missing intervals and content hashes. No missing candle or unavailable historical universe member may be fabricated.
6. Walk-forward history and historical point-in-time universe/delisting treatment remain required before qualification.

## Frozen validation gates

- At least 30 independent OOS events across at least 8 symbols.
- Positive net expectancy and profit factor >= 1.20 after base costs.
- Maximum drawdown <= 15%.
- No single symbol contributes >25% of net profit.
- Positive result under 20 bps/side slippage.
- Chronological walk-forward and survivorship-bias controls.

No strategy may pass by relaxing these thresholds or excluding inconvenient events after results are observed.

Research and historical simulation only. No paper trading, live trading, leverage, exchange account connections or order execution. The separate Rapid Gainers Scanner is out of scope and must not be modified.
