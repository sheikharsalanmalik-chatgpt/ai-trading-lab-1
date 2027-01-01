"""Memory-bounded Binance Spot kline ingestion with explicit gap preservation."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .engine import Candle, validate_candles
from .manifest import DatasetManifest, build_manifest


INTERVAL_MS = {"1h": 3_600_000, "4h": 14_400_000}
BASE_URL = "https://api.binance.com/api/v3/klines"


class BinanceRetrievalError(RuntimeError):
    """A source retrieval failure that must be recorded, not silently skipped."""


def fetch_binance_page(
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    limit: int = 1000,
    *,
    timeout: int = 30,
    opener=urlopen,
    sleep=time.sleep,
    max_attempts: int = 5,
) -> list:
    if interval not in INTERVAL_MS:
        raise ValueError("only 1h and 4h intervals are supported")
    params = urlencode({
        "symbol": symbol,
        "interval": interval,
        "startTime": start_ms,
        "endTime": end_ms - 1,
        "limit": limit,
    })
    request = Request(
        f"{BASE_URL}?{params}",
        headers={"User-Agent": "AI-Trading-Lab-Independent-Replay/0.2"},
    )
    for attempt in range(max_attempts):
        try:
            with opener(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if isinstance(payload, dict):
                raise BinanceRetrievalError(
                    f"Binance returned error for {symbol} {interval}: {payload}"
                )
            if not isinstance(payload, list):
                raise BinanceRetrievalError("Binance kline response was not a list")
            return payload
        except HTTPError as exc:
            if exc.code not in (418, 429, 500, 502, 503, 504) or attempt == max_attempts - 1:
                raise BinanceRetrievalError(
                    f"Binance HTTP {exc.code} for {symbol} {interval}"
                ) from exc
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            try:
                delay = max(1, int(retry_after)) if retry_after else min(2 ** attempt, 30)
            except ValueError:
                try:
                    delay = max(1, int((parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds()))
                except Exception:
                    delay = min(2 ** attempt, 30)
            sleep(delay)
        except URLError as exc:
            if attempt == max_attempts - 1:
                raise BinanceRetrievalError(
                    f"Binance network failure for {symbol} {interval}: {exc}"
                ) from exc
            sleep(min(2 ** attempt, 30))
    raise BinanceRetrievalError("Binance retries exhausted")


def fetch_history(
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    retrieved_at_utc: str,
    *,
    page_fetcher: Callable = fetch_binance_page,
    page_size: int = 1000,
) -> tuple[list[Candle], DatasetManifest]:
    """Fetch [start_ms, end_ms) in bounded pages; never fill missing candles."""
    if not symbol:
        raise ValueError("symbol is required")
    if interval not in INTERVAL_MS:
        raise ValueError("only 1h and 4h intervals are supported")
    if start_ms < 0 or end_ms <= start_ms:
        raise ValueError("invalid history time range")
    if not 1 <= page_size <= 1000:
        raise ValueError("page_size must be between 1 and 1000")

    interval_ms = INTERVAL_MS[interval]
    cursor = start_ms
    rows: list[Candle] = []
    seen: set[int] = set()

    while cursor < end_ms:
        page = page_fetcher(symbol, interval, cursor, end_ms, page_size)
        if not page:
            break
        if len(page) > page_size:
            raise BinanceRetrievalError("source returned more rows than requested page size")
        candles = [row if isinstance(row, Candle) else Candle.from_binance(row) for row in page]
        candles.sort(key=lambda c: c.open_time)
        eligible = [c for c in candles if cursor <= c.open_time < end_ms]
        if not eligible:
            break
        for candle in eligible:
            if candle.open_time in seen:
                raise BinanceRetrievalError(
                    f"duplicate candle timestamp {candle.open_time} for {symbol} {interval}"
                )
            seen.add(candle.open_time)
            rows.append(candle)
        last_open = eligible[-1].open_time
        if last_open < cursor:
            raise BinanceRetrievalError("pagination did not advance")
        cursor = last_open + interval_ms
        if len(page) < page_size:
            break

    candles, gaps = validate_candles(rows, interval_ms)
    if not candles:
        raise BinanceRetrievalError(f"no historical candles returned for {symbol} {interval}")
    manifest = build_manifest(
        symbol=symbol,
        interval=interval,
        source="Binance Spot REST /api/v3/klines",
        retrieved_at_utc=retrieved_at_utc,
        rows=candles,
        interval_ms=interval_ms,
        requested_start_time_ms=start_ms,
        requested_end_time_ms=end_ms,
    )
    # The manifest records gaps; callers must split contiguous spans before
    # signal generation. This function deliberately does not interpolate.
    return candles, manifest


def split_contiguous_segments(candles: Sequence[Candle], interval_ms: int) -> list[list[Candle]]:
    """Split valid candles at gaps so indicators never bridge missing intervals."""
    rows, _ = validate_candles(candles, interval_ms)
    if not rows:
        return []
    segments: list[list[Candle]] = []
    current = [rows[0]]
    for previous, candle in zip(rows, rows[1:]):
        if candle.open_time - previous.open_time != interval_ms:
            segments.append(current)
            current = [candle]
        else:
            current.append(candle)
    segments.append(current)
    return segments


# Immutable record of the originally encoded cohort. Do not edit this tuple.
FROZEN_COHORT_V1_0 = (
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
    "ADAUSDT", "DOGEUSDT", "LINKUSDT", "LTCUSDT", "BCHUSDT",
    "AVAXUSDT", "TRXUSDT", "DOTUSDT", "UNIUSDT", "AAVEUSDT",
    "SUIUSDT", "TAOUSDT", "NEARUSDT", "XLMUSDT", "JUPUSDT",
    "CFXUSDT", "PUMPUSDT", "XPLUSUSDT", "ATUSDT", "MMTUSDT",
    "KAIAUSDT", "SEIUSDT",
)

# Versioned identifier correction only: XPLUSUSDT -> XPLUSDT (XPL/USDT).
# The v1.0 tuple above remains intact for audit and rollback.
FROZEN_COHORT_V1_0_1 = tuple(
    "XPLUSDT" if symbol == "XPLUSUSDT" else symbol
    for symbol in FROZEN_COHORT_V1_0
)
FROZEN_COHORT_VERSION = "1.0.1"
FROZEN_COHORT = FROZEN_COHORT_V1_0_1


@dataclass(frozen=True)
class CohortIngestionResult:
    symbols: tuple[str, ...]
    start_ms: int
    end_ms: int
    datasets: dict
    failures: tuple[dict, ...]
    coverage_issues: tuple[dict, ...]

    @property
    def complete(self) -> bool:
        return (
            len(self.datasets) == len(self.symbols) * len(INTERVAL_MS)
            and not self.failures
            and not self.coverage_issues
        )


def ingest_api_cohort(
    start_ms: int,
    end_ms: int,
    retrieved_at_utc: str,
    *,
    symbols: Sequence[str] = FROZEN_COHORT,
    page_fetcher: Callable = fetch_binance_page,
    request_spacing_seconds: float = 0.1,
    sleep=time.sleep,
    monotonic=time.monotonic,
) -> CohortIngestionResult:
    """REST API adapter under Binance API Market Data Terms.

    Not the historical archive path. For frozen historical replay, use
    vision.ingest_vision_cohort. Candle arrays remain in memory only.
    """
    symbol_list = tuple(symbols)
    if not symbol_list or len(set(symbol_list)) != len(symbol_list):
        raise ValueError("symbols must be a nonempty unique sequence")
    if request_spacing_seconds < 0:
        raise ValueError("request_spacing_seconds must be nonnegative")

    last_request = [None]

    def throttled_fetch(symbol, interval, page_start, page_end, limit):
        if last_request[0] is not None:
            elapsed = monotonic() - last_request[0]
            wait = request_spacing_seconds - elapsed
            if wait > 0:
                sleep(wait)
        result = page_fetcher(symbol, interval, page_start, page_end, limit)
        last_request[0] = monotonic()
        return result

    datasets = {}
    failures = []
    coverage_issues = []
    for symbol in symbol_list:
        for interval in INTERVAL_MS:
            try:
                candles, manifest = fetch_history(
                    symbol, interval, start_ms, end_ms, retrieved_at_utc,
                    page_fetcher=throttled_fetch,
                )
                datasets[(symbol, interval)] = (candles, manifest)
                if manifest.gap_count or manifest.leading_missing_candles or manifest.trailing_missing_candles:
                    coverage_issues.append({
                        "symbol": symbol,
                        "interval": interval,
                        "gap_count": manifest.gap_count,
                        "leading_missing_candles": manifest.leading_missing_candles,
                        "trailing_missing_candles": manifest.trailing_missing_candles,
                    })
            except Exception as exc:
                failures.append({
                    "symbol": symbol,
                    "interval": interval,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                })

    return CohortIngestionResult(
        symbols=symbol_list,
        start_ms=start_ms,
        end_ms=end_ms,
        datasets=datasets,
        failures=tuple(failures),
        coverage_issues=tuple(coverage_issues),
    )
