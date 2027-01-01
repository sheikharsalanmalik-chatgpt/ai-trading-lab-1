# Stage 5 identical duplicate candle normalization v0.1

## Policy
- A repeated `open_time` with every Candle field exactly identical is a redundant source row, not a conflicting market observation.
- Keep one canonical row and record the duplicate count, UTC timestamp, source archive filename(s), and the fact that values were identical in DatasetManifest schema 1.1.
- Preserve the SHA-256 hash of every original source archive.
- If any duplicate `open_time` has differing OHLCV or close-time values, fail closed. Never choose one value or average conflicting candles.
- No interpolation, synthetic candles, gap filling, or silent correction is permitted.

## Observed case
The AVAXUSDT 4h monthly archive `AVAXUSDT-4h-2026-05.zip` contains one repeated, identical row at 2026-05-06 00:00 UTC. The source archive hash is preserved in the ingestion manifest; one redundant row is removed during normalization.

## Scope
This changes only deterministic input normalization and manifest provenance. It does not change the frozen cohort, signal rules, OOS window, holding horizons, transaction costs, or qualification thresholds.
