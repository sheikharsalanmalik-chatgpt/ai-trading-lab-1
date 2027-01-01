# Binance Vision Dataset Terms v1.1 — Stage 5 processing and publication controls

**Source version reviewed:** 1.1, last updated 21 December 2026.  
**Status:** Operational interpretation for this personal-use research workflow, not legal advice or a legal opinion.

## Permitted personal-use scope

The current terms and FAQ expressly describe purely personal, non-production historical backtesting and personal trading on the user's own account with the user's own funds as permitted, subject to the remaining conditions. This permission does not extend to managing third-party funds, selling signals, operating a service for clients or deploying a commercial product.

Official sources:
- https://github.com/binance/binance-public-data/blob/master/TERMS_AND_CONDITIONS.md
- https://github.com/binance/binance-public-data/blob/master/FAQ.md
- https://data.binance.vision/faq.pdf

## Storage versus processor retention

Distinguish the user's own permitted retention from an external processor's retention:

- FAQ 9 says a user may store local files, backups, audit copies and derived records for as long as needed for permitted non-commercial use.
- Terms clause 4.6 and FAQ 10/13 allow a cloud or AI provider only as the user's processor and only to process on the user's behalf. The provider must not retain the datasets or derived research beyond processing, train or improve models with them, use them for its own purposes or make them available to others for their own use.
- The user remains responsible for processor handling. Access permissions, logs, repositories and exports must be checked.
- The FAQ says sending only aggregate indicators to an external AI provider does not automatically resolve the licensing question.

## Publication and attribution

- FAQ 15 permits non-commercial publication of aggregate statistics and charts when free, without advertising, paywall or subscription, and not intended to generate client instructions, leads or product sales.
- Raw archive downloads and raw kline exports must not be redistributed or hosted for others.
- Terms clause 4.7 and FAQ 16 require appropriate Binance Vision attribution for redistributed derivative works and the same CC BY-NC-SA 4.0 licence where applicable. Attribution must not imply Binance endorsement.
- Whether a particular output is a derivative work remains fact-specific; no blanket exemption applies to derived indicators or analytics.

## Stage 5 processing controls

- The existing full OOS workflow requires the explicit cloud_processing_authorized=true dispatch acknowledgement. This is an operator acknowledgement, not a legal certification that GitHub Actions meets clause 4.6.
- The runner does not upload raw archives or output files as workflow artifacts. The runner workspace is ephemeral, but workflow logs are retained by GitHub according to repository/platform settings. The current runner prints a compact status summary and ledger hash; this is still output visible in the workflow log and must be assessed as part of the processor/log review.
- Before full ingestion, inspect and approve the processor's retention, human access, logs, repository visibility, exports and deletion behavior. If those controls cannot be established, do not run the full cloud replay.
- The checksum-only preflight workflow is separate. It retrieves only the 54 small checksum sidecars for the frozen final day; it does not download candle ZIPs, ingest market data or execute replay. Its output is limited to archive availability metadata.

## Stage 5 scope guardrails

- The approved OOS contract, 27-symbol cohort, five strategy-family rules, horizons, costs and date boundaries remain immutable.
- Binance Vision Spot OHLCV cannot establish historical spread/depth, token identity, supply/unlock or point-in-time universe membership.
- No provider is selected or paid for. No fabricated market-quality evidence or policy thresholds may be supplied.
- No paper trading, live trading, leverage, exchange connection or external order execution is enabled.
- A baseline replay without quality evidence must be labelled NOT_EVALUATED_NO_EVIDENCE_FILE and must not be described as market-quality qualified or strategy-qualified.
