# Stage 5 cohort identifier correction v1.0.1

Date: 2027-01-02
Status: Controlled code revision; archive preflight and historical eligibility still require verification.

## Why this revision exists

The v1.0 encoded cohort contains `XPLUSUSDT`. The Binance Spot market is displayed by Binance as XPL/USDT, whose concatenated Spot API/archive symbol is `XPLUSDT`. The former string incorrectly inserts an extra `US` into the base-asset portion and therefore points at a different, invalid Spot symbol. The two missing 2026-12-31 checksum sidecars were both for this malformed identifier.

Binance Spot market reference: https://www.binance.com/en-GB/trade/XPL_USDT?_from=markets

## Exact change

| Version | Cohort slot 23 |
|---|---|
| v1.0 (preserved) | `XPLUSUSDT` |
| v1.0.1 (active candidate) | `XPLUSDT` |

- Exactly one symbol string changes.
- Cohort size remains 27.
- No duplicates are introduced.
- All other 26 entries retain their original order and values.
- Strategy rules, horizons, costs, date boundaries, signal rules, acceptance gates and Rapid Gainers Scanner remain unchanged.

## Implementation and rollback

- `FROZEN_COHORT_V1_0` stores the original immutable tuple.
- `FROZEN_COHORT_V1_0_1` stores the corrected tuple.
- `FROZEN_COHORT` points to v1.0.1 for active ingestion/preflight.
- Rollback: set the active alias back to `FROZEN_COHORT_V1_0`; do not delete either version.
- Regression tests assert the original value, corrected value, cohort size, uniqueness and exact one-element difference.

## Validation still required

1. CI must pass on the correction branch.
2. Verify the 1h and 4h Binance Vision checksum sidecars for `XPLUSDT` on 2026-12-31.
3. Re-run all 54 final-day checksum checks and require 54/54.
4. Then validate the complete archive ZIPs and historical coverage. A 54/54 sidecar pass is not proof of ZIP integrity, candle completeness, point-in-time membership or market-quality evidence.
5. No OOS replay until archive integrity, data coverage and processor/log-retention gates are satisfied.

## Evidence and limits

- Binance's Spot market page identifies XPL/USDT.
- The earlier 52/54 preflight had failures for `XPLUSUSDT` at both 1h and 4h.
- The corrected string is consistent with Binance's Spot market naming and concatenated symbol convention.
- The correction does not independently prove that XPL met the original cohort's historical selection criteria at the relevant freeze timestamp. That membership/point-in-time check remains a validation item, not an assumed fact.

## Version log

- v1.0: original frozen cohort, retained unchanged.
- v1.0.1: one symbol identifier correction, `XPLUSUSDT` -> `XPLUSDT`; no other spec changes.
