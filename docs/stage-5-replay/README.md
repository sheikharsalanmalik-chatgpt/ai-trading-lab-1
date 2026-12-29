# Stage 5 Independent Replay

Governed by **Deterministic Independent Replay Contract v0.2 — Approved — 29 Dec 2026** and the immutable **Five Crypto Strategy Families — Executable Rules v1.0**.

## Current status — 30 Dec 2026

- Contract: approved.
- Core deterministic indicators, candle validation, execution primitives and basic metrics: committed.
- Dataset provenance manifest and event-ledger schema: committed.
- Five Spot-long family signal generator: committed as an initial implementation of the v1.0 entry conditions.
- GitHub Actions: latest hosted run passed **42 tests** on the current branch head.
- Full 27-symbol replay: not executed.
- Stage 5 acceptance: not passed. Paper gate remains closed.

## Implementation boundaries and known gaps

1. Signal generation requires contiguous synchronized completed Spot 1h/4h candles and matching BTC/ETH 4h benchmark candles. Gaps fail closed; a future ingestion layer must segment data and preserve gap boundaries.
2. The signal module does not certify external quality gates such as Spot turnover, spread/depth, token identity, supply/unlock status. These must be supplied by a separate point-in-time eligibility dataset.
3. Family-aware execution is now implemented for the v0.2 rolling-low stop, >1 ATR entry-gap rejection, 2R target, family failure exits, stop-first same-candle handling, 24h/14d maturity and explicit 24h per-symbol/per-family cooldown decisions. These primitives have unit tests but are not yet connected to a full 27-symbol replay runner.
4. The replay runner must generate ten independent family/horizon results, retain rejected and maturity-pending events, and calculate cost scenarios at 5/10/20 bps slippage per side with the approved 10 bps taker fee per side.
5. Dataset retrieval must preserve source, UTC retrieval time, coverage, missing intervals and content hashes. No missing candle or unavailable historical universe member may be fabricated.
6. Walk-forward history and historical point-in-time universe/delisting treatment remain required before qualification.

## Verified implementation details\n\n- Five Spot-long signal families implemented against the frozen v1.0 entry conditions. Signal timestamps use Binance candle-open timestamps; the BTC filter uses the approved EMA50/10-bar-slope trend classification, and volatility regime labels require all 540 preceding completed 4h observations.\n- Dataset manifests record requested start/end bounds, leading/trailing missing-candle counts, internal gaps and deterministic SHA-256 hashes.\n- Historical ingestion uses Binance Vision monthly/daily Spot archives, verifies each ZIP against its SHA-256 sidecar, normalizes post-2025 microsecond timestamps to UTC milliseconds, records archive hashes and requested-range coverage, and preserves missing archives/gaps. Raw candles remain in memory.\n- A separate Binance REST API adapter exists for API Market Data Terms use; it is explicitly not the historical replay source.\n- The execution primitive applies the approved 10-bar rolling-low stop proxy, 0.25 ATR buffer, 2R target, entry gap rejection, family-specific close exits, stop-first intrabar precedence and maturity-pending state. Breakout retests are treated as 1h signals after the original synchronized breakout, with the latest completed 4h context retained.\n- Cooldown decisions are explicit and preserve rejected signals rather than silently dropping them.\n- CI currently validates the component tests only. The ingestion code has only been unit-tested with mocked pages. No full live cohort retrieval, replay run, performance result, walk-forward pass or survivorship correction has been produced.\n\n## Frozen validation gates

- At least 30 independent OOS events across at least 8 symbols.
- Positive net expectancy and profit factor >= 1.20 after base costs.
- Maximum drawdown <= 15%.
- No single symbol contributes >25% of net profit.
- Positive result under 20 bps/side slippage.
- Chronological walk-forward and survivorship-bias controls.

No strategy may pass by relaxing these thresholds or excluding inconvenient events after results are observed.

Research and historical simulation only. No paper trading, live trading, leverage, exchange account connections or order execution. The separate Rapid Gainers Scanner is out of scope and must not be modified.
