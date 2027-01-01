# Stage 5 data-window maturity correction v0.1

**Applies to:** Independent Replay v0.2  
**Status:** Versioned data-window correction. The original v0.2 contract and earlier 09:00 UTC record remain preserved for audit/rollback.

## Finding

The OOS window ends at 2026-12-17 12:00 UTC (exclusive). The longest frozen holding horizon is 336 hours. Breakout Confirmation can emit a 1h signal during the final three hours before the OOS boundary, with entry on the next 1h candle. A trade opened at 2026-12-17 11:00 UTC reaches its 336-hour exit candle at 2026-12-31 11:00 UTC; that candle closes at 12:00 UTC.

The prior history cutoff of 2026-12-31 09:00 UTC did not guarantee that such a trade could be fully matured. It stopped three hours before the required closing boundary.

## Correction

- Previous history end (exclusive): 2026-12-31 09:00 UTC.
- Corrected history end (exclusive): 2026-12-31 12:00 UTC.
- 1h data now includes the candle opening at 11:00 UTC and closing at 12:00 UTC.
- 4h data now includes the candle opening at 08:00 UTC and closing at 12:00 UTC.
- OOS signal window remains exactly 2026-10-18 12:00 UTC inclusive to 2026-12-17 12:00 UTC exclusive.
- The 24h/336h horizons, five families, 27-symbol cohort, 30 variants, fees, slippage and execution rules remain unchanged.

## Validation

A regression test asserts that the history end is at least OOS end + 336 hours. The full-history checksum preflight default is extended to the same boundary. The original 09:00 value is not overwritten in the historical contract record.
