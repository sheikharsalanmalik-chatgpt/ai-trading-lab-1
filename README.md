# AI Trading Lab

Personal research and validation workspace for the AI Trading Lab.

## Stage 5 Independent Replay v0.2

The approved Notion contract governs this separately versioned historical research implementation. This is not an exact reproduction of the frozen historical run.

### Current implementation status

- Deterministic primitives committed: candle validation, EMA, Wilder ATR/RSI, relative volume, BTC regime labels, cost calculation, stop/target/time-exit simulation, dataset hashing and summary metrics.
- Automated unit tests committed.
- Full family signal-generation, full 27-symbol ingestion, ten family/horizon runs, complete event ledger, walk-forward validation and survivorship-bias correction remain outstanding.
- No strategy is qualified. Paper gate remains closed. No live execution.

## Safety boundaries

- Research and historical simulation only.
- No live trading, order placement, exchange account connection, leverage, or futures execution.
- Do not modify the separate Rapid Gainers Scanner.
- Preserve frozen strategy specifications and historical experiment records.
