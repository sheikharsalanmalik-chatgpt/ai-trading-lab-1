# Stage 5 point-in-time market-quality evidence v0.1

## Purpose

The OOS and walk-forward replay runners can apply market-quality gates to each generated strategy signal before entry cooldown and trade simulation. The gate is fail-closed:

- `PASS`: all required evidence is present, point-in-time valid, sourced, fresh and within the explicit policy.
- `FAIL`: at least one measured policy breach exists.
- `NOT_EVALUABLE`: required evidence is missing, malformed, stale, not yet public at the signal timestamp, or lacks provenance.

Both FAIL and NOT_EVALUABLE block the signal from trade simulation. The event ledger retains the rejection reason and quality evidence metadata.

## Evidence file

Supply a UTF-8 JSON object with an `evidence` array. Each row must be unique by `(symbol, signal_time_ms)`. One snapshot may be reused for multiple strategy families that signal on the same symbol and timestamp.

Required row fields:

- `symbol`: exact exchange symbol.
- `signal_time_ms`: UTC Unix milliseconds for the frozen strategy signal.
- `snapshot_as_of_ms`: when the measured market snapshot represents.
- `available_at_ms`: when this evidence was actually available to a trader/system.
- `quote_turnover_usd_24h`: trailing 24-hour quote turnover in USD terms.
- `spread_bps`: measured bid/ask spread in basis points.
- `bid_depth_usd`, `ask_depth_usd`: measured order-book depth in USD terms at a documented depth band.
- `token_identity_verified`: boolean backed by a source.
- `circulating_supply`: circulating token units at the snapshot time.
- `next_30d_unlock_pct_circulating`: next-30-day unlocks as a percentage of circulating supply.
- `point_in_time_universe_member`: boolean showing the asset was in the approved universe at the signal time.
- `source_ids`: one or more source identifiers, ideally including provider, retrieval/snapshot ID, and immutable source artifact hash or URL.

Example structure (illustrative values only, not actual market evidence):

```json
{
  "schema_version": "stage5-market-quality-evidence-v0.1",
  "evidence": [
    {
      "symbol": "EXAMPLEUSDT",
      "signal_time_ms": 1790000000000,
      "snapshot_as_of_ms": 1789999940000,
      "available_at_ms": 1789999945000,
      "quote_turnover_usd_24h": 2500000,
      "spread_bps": 12,
      "bid_depth_usd": 50000,
      "ask_depth_usd": 55000,
      "token_identity_verified": true,
      "circulating_supply": 100000000,
      "next_30d_unlock_pct_circulating": 0.8,
      "point_in_time_universe_member": true,
      "source_ids": ["provider:snapshot-id:artifact-sha256"]
    }
  ]
}
```

Do not use the example row as test data or real evidence. Replace every field with an actual, source-backed observation.

## Policy inputs

Both runners require all six explicit thresholds when `--quality-evidence` is supplied:

- `--quality-min-quote-turnover-usd-24h`
- `--quality-max-spread-bps`
- `--quality-min-bid-depth-usd`
- `--quality-min-ask-depth-usd`
- `--quality-max-snapshot-age-seconds`
- `--quality-max-next-30d-unlock-pct`

No thresholds are silently inferred. Current code requires verified token identity and supply/unlock evidence.

## Important data limitation

Binance Vision Spot kline archives provide OHLCV candles, not historical order-book snapshots. Candles cannot reconstruct historical spread or bid/ask depth. A valid historical run therefore needs an independent, timestamped historical order-book/trade-data provider with evidence available no later than each signal. If that evidence does not exist, affected signals are NOT_EVALUABLE and blocked.

The current integration consumes a user/operator-supplied evidence file. It does not yet fetch, license-check, or independently verify a third-party historical order-book/tokenomics provider. The source identifiers are provenance claims recorded with the result, not cryptographic proof that a provider's data is authentic.

## Runner usage

Add the quality arguments to either `scripts/run_stage5_oos.py` or `scripts/run_stage5_walkforward.py`, for example:

```bash
python scripts/run_stage5_oos.py \
  --quality-evidence path/to/quality-evidence.json \
  --quality-min-quote-turnover-usd-24h 1000000 \
  --quality-max-spread-bps 30 \
  --quality-min-bid-depth-usd 25000 \
  --quality-min-ask-depth-usd 25000 \
  --quality-max-snapshot-age-seconds 300 \
  --quality-max-next-30d-unlock-pct 2
```

The numbers above are an example command policy, not an approved Trading Lab policy. Choose and approve thresholds before interpreting a historical result.

Without a quality evidence file, replay remains an unqualified baseline and the report explicitly states `NOT_EVALUATED_NO_EVIDENCE_FILE`. It must not be described as passing market-quality qualification.
