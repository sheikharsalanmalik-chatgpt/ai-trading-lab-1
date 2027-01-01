# Stage 5 historical market-quality data source assessment v0.1

**Status: research only. No provider selected, connected, licensed or paid for.**

## The actual data requirement

The replay needs evidence available no later than each signal timestamp:

- 24-hour quote turnover (historical trades or exchange ticker observations)
- best bid/ask and spread
- two-sided order-book depth at a documented distance from mid-price
- token identity and point-in-time exchange universe membership
- circulating supply and known unlock schedule, including publication time

A current REST snapshot cannot be backdated to a historical signal. OHLCV candles cannot reconstruct the order book.

## Candidate sources

### 1. Binance public market-data endpoints

Binance documents unauthenticated public market-data endpoints for aggregate trades, order book depth, book ticker, klines and 24-hour ticker. This is useful for collecting forward snapshots and validating a live-data adapter. It does not provide an arbitrary historical order-book snapshot endpoint, so it does not solve the historical spread/depth gap by itself.

Reference: https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md

### 2. Coin Metrics

Coin Metrics exposes market-orderbook coverage and historical order-book/quote data for some Binance Spot markets. Its coverage pages show market-specific start/end times and distinguish Community from Pro data. Coverage is not uniform across the frozen 27-symbol cohort, and some Binance Spot order-book coverage is marked Pro rather than Community. Each required symbol and time range must be checked before relying on it.

Potential advantages:
- historical snapshots and updates
- market-specific coverage visibility
- potential derived liquidity metrics such as spread and depth

Risks:
- likely paid access for relevant order-book datasets
- inconsistent symbol start dates and coverage
- must confirm API access, price, licensing and exact timestamp semantics

References:
- https://download.coinmetrics.io/market-orderbooks
- https://coverage.coinmetrics.io/markets/binance-aero-usdt-spot
- https://docs.coinmetrics.io/market-data/market-data-overview/market-order-books

### 3. CoinAPI Flat Files

CoinAPI advertises historical trades, quotes, full order books and flat-file delivery. Its current pricing page lists a small free-credit offer, then metered charges. The displayed order-book rates are charged per GiB and vary by daily volume tier; limit-book snapshot data is priced separately and more expensively. A narrow sample could be evaluated without committing to a monthly subscription, but a 27-symbol, multi-month full-depth download could become costly.

Potential advantages:
- downloadable historical snapshots and updates
- pay-as-you-go rather than mandatory monthly plan
- exact data volume can be measured on a tiny sample first

Risks:
- order-book storage/transfer cost can scale rapidly
- free credits are not a sustainable full-cohort data plan
- must confirm Binance Spot instrument coverage and available history before purchase

References:
- https://www.coinapi.io/products/flat-files
- https://www.coinapi.io/products/flat-files/pricing

### 4. Tardis.dev

Tardis documents normalized Binance Spot L2 updates at 100ms aggregation intervals and historical snapshots/updates. Its published Spot plans are subscription products, with the displayed entry Academic tier at hundreds of US dollars per month. This is technically strong but does not fit the current low-cost personal-use constraint unless a trial or special academic arrangement is available.

References:
- https://tardis.dev/
- https://docs.tardis.dev/faq/data

### 5. CoinDesk Data

CoinDesk advertises one-minute historical smart snapshots, spread/depth metrics and historical L1/L2 updates, with history back to 2020 depending on exchange. Pricing is quote-based rather than clearly self-serve on the public page. Technically relevant, but likely a commercial procurement route rather than a free personal-use source.

Reference: https://data.coindesk.com/order-book

## Recommended staged approach

1. **Do not buy a subscription yet.** The full frozen cohort and required historical window must be checked first.
2. Build a provider-neutral adapter contract (already represented by the evidence JSON schema) and preserve provider, symbol, timestamp, publication time, depth band, currency conversion, raw artifact hash and licensing metadata.
3. For forward-only monitoring, collect timestamped Binance public market snapshots at signal time and record the actual receive time. These are valid for future signals only, not historical backfill.
4. For historical spread/depth, run a tiny coverage-and-cost proof on BTCUSDT, ETHUSDT and one lower-liquidity frozen-cohort symbol before any purchase. Compare exact coverage and total bytes for the OOS window.
5. Keep turnover derived from timestamped trade data separate from book-derived spread/depth. Do not substitute candle volume for order-book depth.
6. If the full historical window cannot be covered economically, mark historical quality as NOT_EVALUABLE and restrict the gate's use to forward validation until sufficient history accumulates.

## Selection decision

No provider is selected. The current evidence-file loader and replay gate remain provider-neutral. Any future adapter must pass coverage, point-in-time timestamp, provenance, licensing and cost checks before it can supply PASS evidence.


## Updated Binance Vision terms clarification — 2 Jan 2027

The current Binance Vision Dataset Terms v1.1 (21 Dec 2026) and accompanying FAQ clarify that purely personal, non-production historical backtesting and personal trading on the user's own account with the user's own funds are permitted, subject to the terms. The FAQ also distinguishes the user's own permitted storage/retention from an external processor's obligations: the user may retain data and derived records for permitted use, while a cloud/AI provider acting as processor must not retain inputs or derived research beyond processing, train on them, use them for its own purposes, or make them available to others. Non-commercial publication of aggregate statistics/charts is permitted only under the stated free/no-ad/no-paywall/no-lead-generation conditions, with attribution and applicable ShareAlike terms. See [terms v1.1](https://github.com/binance/binance-public-data/blob/master/TERMS_AND_CONDITIONS.md), [FAQ](https://github.com/binance/binance-public-data/blob/master/FAQ.md), and [FAQ PDF](https://data.binance.vision/faq.pdf).

This clarification does not select a market-quality provider. Historical spread/depth, token identity, circulating supply/unlocks and point-in-time universe membership still require timestamp-matched, source-backed evidence. No subscription or paid provider is approved. The full OOS cloud workflow remains gated until its processor/log retention and export controls are reviewed; a separate checksum-only preflight does not download candle archives.
