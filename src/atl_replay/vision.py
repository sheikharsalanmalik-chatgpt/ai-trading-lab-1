"""Checksum-verified Binance Vision historical Spot kline archive ingestion.

Unlike the public REST adapter, this module reads data.binance.vision archives.
SPOT archive timestamps from 2025-01-01 onward are microseconds and are
normalized to the replay contract's UTC milliseconds.
"""
from __future__ import annotations

import csv
import hashlib
import io
import math
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .engine import Candle, validate_candles
from .ingestion import (
    BinanceRetrievalError,
    CohortIngestionResult,
    FROZEN_COHORT,
    INTERVAL_MS,
)
from .manifest import DatasetManifest, build_manifest


BASE_URL = "https://data.binance.vision/data/spot"


def _aligned_end_ms(end_ms: int, interval_ms: int) -> int:
    """Return the latest completed-candle boundary at or before end_ms."""
    if end_ms <= 0 or interval_ms <= 0:
        raise ValueError("end_ms and interval_ms must be positive")
    return (end_ms // interval_ms) * interval_ms


def download_archive_bytes(
    url: str,
    *,
    opener=urlopen,
    sleep=time.sleep,
    max_attempts: int = 5,
    timeout: int = 60,
) -> bytes | None:
    """Download one archive/checksum; 404 is represented as None."""
    request = Request(url, headers={"User-Agent": "AI-Trading-Lab-Replay/0.2"})
    for attempt in range(max_attempts):
        try:
            with opener(request, timeout=timeout) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code not in (418, 429, 500, 502, 503, 504) or attempt == max_attempts - 1:
                raise BinanceRetrievalError(f"Binance Vision HTTP {exc.code}: {url}") from exc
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
                raise BinanceRetrievalError(f"Binance Vision network failure: {url}") from exc
            sleep(min(2 ** attempt, 30))
    raise BinanceRetrievalError(f"Binance Vision retries exhausted: {url}")


def check_daily_archive_sidecars(
    final_day: date,
    *,
    symbols: Sequence[str] = FROZEN_COHORT,
    intervals: Sequence[str] = ("1h", "4h"),
    archive_fetcher: Callable[[str], bytes | None] = download_archive_bytes,
    request_spacing_seconds: float = 0.2,
    sleep=time.sleep,
) -> list[dict]:
    """Check daily archive checksum sidecars only; never download candle ZIPs."""
    if not isinstance(final_day, date) or isinstance(final_day, datetime):
        raise ValueError("final_day must be a calendar date")
    symbol_list = tuple(symbols)
    interval_list = tuple(intervals)
    if not symbol_list or len(set(symbol_list)) != len(symbol_list):
        raise ValueError("symbols must be a nonempty unique sequence")
    if not interval_list or len(set(interval_list)) != len(interval_list):
        raise ValueError("intervals must be a nonempty unique sequence")
    if any(interval not in INTERVAL_MS for interval in interval_list):
        raise ValueError("only supported Binance Spot intervals may be checked")
    if (
        not isinstance(request_spacing_seconds, (int, float))
        or isinstance(request_spacing_seconds, bool)
        or not math.isfinite(float(request_spacing_seconds))
        or request_spacing_seconds < 0
    ):
        raise ValueError("request_spacing_seconds must be nonnegative")
    missing = []
    request_index = 0
    for symbol in symbol_list:
        for interval in interval_list:
            if request_index and request_spacing_seconds:
                sleep(request_spacing_seconds)
            request_index += 1
            filename = f"{symbol}-{interval}-{final_day:%Y-%m-%d}.zip"
            url = f"{BASE_URL}/daily/klines/{symbol}/{interval}/{filename}.CHECKSUM"
            try:
                payload = archive_fetcher(url)
                if payload is None:
                    missing.append({
                        "symbol": symbol, "interval": interval, "url": url,
                        "reason": "checksum_not_published",
                    })
                    continue
                digest_parts = payload.decode("utf-8").strip().split()
                digest = digest_parts[0] if digest_parts else ""
                if len(digest) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in digest):
                    missing.append({
                        "symbol": symbol, "interval": interval, "url": url,
                        "reason": "invalid_checksum_sidecar",
                    })
            except Exception as exc:
                missing.append({
                    "symbol": symbol, "interval": interval, "url": url,
                    "reason": f"probe_error:{type(exc).__name__}:{exc}",
                })
    return missing


def _normalize_timestamp(value: str) -> int:
    raw = int(value)
    # Binance Spot archive timestamps changed from milliseconds to
    # microseconds on 2025-01-01.
    return raw // 1000 if raw >= 1_000_000_000_000_000 else raw


def _parse_kline_zip(payload: bytes) -> list[Candle]:
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            csv_names = [name for name in archive.namelist() if name.lower().endswith(".csv")]
            if len(csv_names) != 1:
                raise BinanceRetrievalError("expected exactly one CSV file in kline archive")
            with archive.open(csv_names[0]) as binary:
                text = io.TextIOWrapper(binary, encoding="utf-8", newline="")
                rows = []
                for row in csv.reader(text):
                    if not row or len(row) < 8:
                        continue
                    try:
                        open_time = _normalize_timestamp(row[0])
                        close_time = _normalize_timestamp(row[6])
                    except (TypeError, ValueError):
                        # Ignore a possible header, but never silently ignore a malformed data row.
                        if row[0].strip().lower() in ("open_time", "open time"):
                            continue
                        raise BinanceRetrievalError(f"invalid kline timestamp row: {row[:2]}")
                    normalized = list(row)
                    normalized[0] = str(open_time)
                    normalized[6] = str(close_time)
                    rows.append(Candle.from_binance(normalized))
                return rows
    except zipfile.BadZipFile as exc:
        raise BinanceRetrievalError("Binance Vision archive is not a valid ZIP file") from exc


def fetch_vision_archive(
    url: str,
    *,
    archive_fetcher: Callable = download_archive_bytes,
) -> tuple[list[Candle], str] | None:
    payload = archive_fetcher(url)
    if payload is None:
        return None
    checksum_payload = archive_fetcher(url + ".CHECKSUM")
    if checksum_payload is None:
        # An archive without its checksum sidecar is not trusted. Returning
        # None lets monthly ingestion use the daily-archive fallback; missing
        # daily checksums remain recorded as missing coverage.
        return None
    try:
        expected = checksum_payload.decode("utf-8").strip().split()[0].lower()
    except Exception as exc:
        raise BinanceRetrievalError(f"invalid checksum file for archive: {url}") from exc
    actual = hashlib.sha256(payload).hexdigest()
    if len(expected) != 64 or actual != expected:
        raise BinanceRetrievalError(f"SHA-256 mismatch for archive: {url}")
    return _parse_kline_zip(payload), actual


def _month_start(value: date) -> date:
    return date(value.year, value.month, 1)


def _next_month(value: date) -> date:
    return date(value.year + (value.month == 12), 1 if value.month == 12 else value.month + 1, 1)


def _day_range(start: date, end_inclusive: date):
    current = start
    while current <= end_inclusive:
        yield current
        current += timedelta(days=1)


def check_history_archive_sidecars(
    start_ms: int,
    end_ms: int,
    retrieved_at_utc: str,
    *,
    symbols: Sequence[str] = FROZEN_COHORT,
    intervals: Sequence[str] = ("1h", "4h"),
    archive_fetcher: Callable[[str], bytes | None] = download_archive_bytes,
    request_spacing_seconds: float = 0.2,
    sleep=time.sleep,
) -> dict:
    """Check required monthly/daily checksum sidecars without downloading ZIPs.

    Completed months use a valid monthly sidecar when available. If the monthly
    sidecar is unpublished, the requested daily sidecars for that month are
    checked as the ingestion fallback. This checks sidecar availability/format
    only; ZIP integrity and candle coverage remain separate gates.
    """
    if start_ms < 0 or end_ms <= start_ms:
        raise ValueError("invalid history time range")
    try:
        retrieved_at = datetime.fromisoformat(retrieved_at_utc.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError("retrieved_at_utc must be valid ISO-8601") from exc
    if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
        raise ValueError("retrieved_at_utc must include an explicit UTC offset")
    if not isinstance(request_spacing_seconds, (int, float)) or isinstance(request_spacing_seconds, bool) or not math.isfinite(float(request_spacing_seconds)) or request_spacing_seconds < 0:
        raise ValueError("request_spacing_seconds must be nonnegative")
    symbol_list = tuple(symbols)
    interval_list = tuple(intervals)
    if not symbol_list or len(set(symbol_list)) != len(symbol_list):
        raise ValueError("symbols must be a nonempty unique sequence")
    if not interval_list or len(set(interval_list)) != len(interval_list) or any(x not in INTERVAL_MS for x in interval_list):
        raise ValueError("intervals must be a nonempty unique sequence of supported intervals")

    start_dt = datetime.fromtimestamp(start_ms / 1000, timezone.utc)
    end_dt = datetime.fromtimestamp((end_ms - 1) / 1000, timezone.utc)
    retrieval_time_ms = int(retrieved_at.astimezone(timezone.utc).timestamp() * 1000)
    missing_or_invalid = []
    monthly_fallbacks = []
    checked_monthly = 0
    checked_daily = 0
    required_sidecars = 0
    request_index = 0

    def check_sidecar(url: str, symbol: str, interval: str, archive_kind: str) -> bool:
        nonlocal request_index, required_sidecars
        if request_index and request_spacing_seconds:
            sleep(request_spacing_seconds)
        request_index += 1
        try:
            payload = archive_fetcher(url + ".CHECKSUM")
            if payload is None:
                if archive_kind == "monthly":
                    monthly_fallbacks.append({
                        "symbol": symbol, "interval": interval,
                        "url": url + ".CHECKSUM",
                        "reason": "monthly_checksum_not_published_fallback_to_daily",
                    })
                    return False
                required_sidecars += 1
                missing_or_invalid.append({
                    "symbol": symbol, "interval": interval, "archive_kind": archive_kind,
                    "url": url + ".CHECKSUM", "reason": "checksum_not_published",
                })
                return False
            parts = payload.decode("utf-8").strip().split()
            digest = parts[0] if parts else ""
            required_sidecars += 1
            if len(digest) != 64 or any(ch not in "0123456789abcdefABCDEF" for ch in digest):
                missing_or_invalid.append({
                    "symbol": symbol, "interval": interval, "archive_kind": archive_kind,
                    "url": url + ".CHECKSUM", "reason": "invalid_checksum_sidecar",
                })
                return False
            return True
        except Exception as exc:
            required_sidecars += 1
            missing_or_invalid.append({
                "symbol": symbol, "interval": interval, "archive_kind": archive_kind,
                "url": url + ".CHECKSUM", "reason": f"probe_error:{type(exc).__name__}:{exc}",
            })
            return False

    for symbol in symbol_list:
        for interval in interval_list:
            current_month = _month_start(start_dt.date())
            last_month = _month_start(end_dt.date())
            while current_month <= last_month:
                next_month = _next_month(current_month)
                month_end_ms = int(datetime.combine(next_month, datetime.min.time(), timezone.utc).timestamp() * 1000)
                month_start_ms = int(datetime.combine(current_month, datetime.min.time(), timezone.utc).timestamp() * 1000)
                monthly_url = (
                    f"{BASE_URL}/monthly/klines/{symbol}/{interval}/"
                    f"{symbol}-{interval}-{current_month:%Y-%m}.zip"
                )
                use_monthly = month_end_ms <= retrieval_time_ms
                monthly_ok = False
                if use_monthly:
                    checked_monthly += 1
                    issues_before = len(missing_or_invalid)
                    monthly_ok = check_sidecar(monthly_url, symbol, interval, "monthly")
                    if monthly_ok:
                        current_month = next_month
                        continue
                    # Only an unpublished monthly sidecar falls back to daily.
                    # A newly recorded invalid digest or transport error is a hard failure.
                    if len(missing_or_invalid) > issues_before:
                        current_month = next_month
                        continue

                day_start = max(current_month, start_dt.date())
                day_end = min(next_month - timedelta(days=1), end_dt.date())
                for day in _day_range(day_start, day_end):
                    daily_url = (
                        f"{BASE_URL}/daily/klines/{symbol}/{interval}/"
                        f"{symbol}-{interval}-{day:%Y-%m-%d}.zip"
                    )
                    checked_daily += 1
                    check_sidecar(daily_url, symbol, interval, "daily")
                current_month = next_month

    expected = required_sidecars
    return {
        "schema_version": "stage5-history-archive-preflight-v0.1",
        "history_start_utc": start_dt.isoformat(),
        "history_end_exclusive_utc": datetime.fromtimestamp(end_ms / 1000, timezone.utc).isoformat(),
        "retrieved_at_utc": retrieved_at.astimezone(timezone.utc).isoformat(),
        "symbols": list(symbol_list),
        "intervals": list(interval_list),
        "monthly_sidecars_checked": checked_monthly,
        "daily_sidecars_checked": checked_daily,
        "sidecars_expected": expected,
        "sidecars_available_and_valid": expected - len(missing_or_invalid),
        "sidecars_missing_or_invalid": len(missing_or_invalid),
        "missing_or_invalid": missing_or_invalid,
        "monthly_fallbacks": monthly_fallbacks,
        "candle_archives_downloaded": False,
        "market_data_ingested": False,
        "replay_executed": False,
        "status": "READY_FOR_ARCHIVE_INGESTION_PREFLIGHT_ONLY" if not missing_or_invalid else "BLOCKED_HISTORY_ARCHIVES_NOT_READY",
    }


def deduplicate_identical_archive_rows(source_rows: Sequence[tuple[str, Candle]]) -> tuple[list[Candle], tuple[dict, ...], int]:
    """Remove only byte-equivalent candle duplicates; conflicting rows fail closed."""
    by_open_time: dict[int, dict] = {}
    for source_name, candle in source_rows:
        existing = by_open_time.get(candle.open_time)
        if existing is None:
            by_open_time[candle.open_time] = {"candle": candle, "sources": [source_name]}
            continue
        if existing["candle"] != candle:
            raise BinanceRetrievalError(
                "conflicting duplicate candle open_time "
                f"{candle.open_time} in archives {existing['sources']} and {source_name}"
            )
        existing["sources"].append(source_name)

    unique_candles = []
    duplicate_details = []
    duplicate_rows_removed = 0
    for open_time, item in sorted(by_open_time.items()):
        unique_candles.append(item["candle"])
        if len(item["sources"]) > 1:
            removed = len(item["sources"]) - 1
            duplicate_rows_removed += removed
            duplicate_details.append({
                "open_time_ms": open_time,
                "open_time_utc": datetime.fromtimestamp(open_time / 1000, timezone.utc).isoformat(),
                "sources": list(item["sources"]),
                "identical_values": True,
                "duplicate_rows_removed": removed,
            })
    return unique_candles, tuple(duplicate_details), duplicate_rows_removed


def fetch_vision_history(
    symbol: str,
    interval: str,
    start_ms: int,
    end_ms: int,
    retrieved_at_utc: str,
    *,
    archive_fetcher: Callable = download_archive_bytes,
) -> tuple[list[Candle], DatasetManifest, tuple[str, ...]]:
    """Load monthly archives and daily partial-month archives for [start,end)."""
    if not symbol or interval not in INTERVAL_MS or end_ms <= start_ms:
        raise ValueError("invalid symbol, interval or requested time range")
    try:
        retrieved_at = datetime.fromisoformat(
            retrieved_at_utc.replace("Z", "+00:00")
        )
    except (AttributeError, ValueError) as exc:
        raise ValueError("retrieved_at_utc must be an ISO-8601 timestamp with a UTC offset") from exc
    if retrieved_at.tzinfo is None or retrieved_at.utcoffset() is None:
        raise ValueError("retrieved_at_utc must include an explicit UTC offset")
    retrieval_time_ms = int(retrieved_at.astimezone(timezone.utc).timestamp() * 1000)

    start_dt = datetime.fromtimestamp(start_ms / 1000, timezone.utc)
    end_dt = datetime.fromtimestamp((end_ms - 1) / 1000, timezone.utc)
    current_month = _month_start(start_dt.date())
    last_month = _month_start(end_dt.date())
    source_rows: list[tuple[str, Candle]] = []
    artifact_hashes: list[tuple[str, str]] = []
    missing_archives: list[str] = []

    while current_month <= last_month:
        next_month = _next_month(current_month)
        month_end_ms = int(datetime.combine(next_month, datetime.min.time(), timezone.utc).timestamp() * 1000)
        month_start_ms = int(datetime.combine(current_month, datetime.min.time(), timezone.utc).timestamp() * 1000)
        monthly_url = (
            f"{BASE_URL}/monthly/klines/{symbol}/{interval}/"
            f"{symbol}-{interval}-{current_month:%Y-%m}.zip"
        )
        # Prefer a completed monthly archive whenever the calendar month has
        # ended by retrieval time, even when the replay cutoff is mid-month.
        # This keeps partial-month historical cutoffs compact after month-end.
        use_monthly = month_end_ms <= retrieval_time_ms
        monthly_result = fetch_vision_archive(monthly_url, archive_fetcher=archive_fetcher) if use_monthly else None

        if monthly_result is not None:
            rows, digest = monthly_result
            source_name = monthly_url.rsplit("/", 1)[-1]
            source_rows.extend((source_name, c) for c in rows if start_ms <= c.open_time < end_ms)
            artifact_hashes.append((source_name, digest))
        else:
            # Missing monthly file or an incomplete final month: use daily archives.
            day_start = max(current_month, start_dt.date())
            day_end = min(next_month - timedelta(days=1), end_dt.date())
            for day in _day_range(day_start, day_end):
                daily_url = (
                    f"{BASE_URL}/daily/klines/{symbol}/{interval}/"
                    f"{symbol}-{interval}-{day:%Y-%m-%d}.zip"
                )
                daily_result = fetch_vision_archive(daily_url, archive_fetcher=archive_fetcher)
                if daily_result is None:
                    missing_archives.append(daily_url)
                    continue
                rows, digest = daily_result
                source_name = daily_url.rsplit("/", 1)[-1]
                source_rows.extend((source_name, c) for c in rows if start_ms <= c.open_time < end_ms)
                artifact_hashes.append((source_name, digest))
        current_month = next_month

    candles, duplicate_details, duplicate_rows_removed = deduplicate_identical_archive_rows(source_rows)
    candles, gaps = validate_candles(candles, INTERVAL_MS[interval])
    if not candles:
        raise BinanceRetrievalError(f"no Binance Vision history returned for {symbol} {interval}")
    manifest = build_manifest(
        symbol=symbol,
        interval=interval,
        source="Binance Vision Spot monthly/daily kline archives",
        retrieved_at_utc=retrieved_at_utc,
        rows=candles,
        interval_ms=INTERVAL_MS[interval],
        requested_start_time_ms=start_ms,
        requested_end_time_ms=end_ms,
        source_artifact_hashes=artifact_hashes,
        duplicate_rows_removed=duplicate_rows_removed,
        duplicate_open_time_details=duplicate_details,
    )
    return candles, manifest, tuple(missing_archives)


def ingest_vision_cohort(
    start_ms: int,
    end_ms: int,
    retrieved_at_utc: str,
    *,
    symbols=FROZEN_COHORT,
    archive_fetcher: Callable = download_archive_bytes,
    request_spacing_seconds: float = 0.2,
    sleep=time.sleep,
    monotonic=time.monotonic,
) -> CohortIngestionResult:
    """Fetch the frozen cohort without persisting raw candles."""
    symbol_list = tuple(symbols)
    if not symbol_list or len(set(symbol_list)) != len(symbol_list):
        raise ValueError("symbols must be a nonempty unique sequence")
    if request_spacing_seconds < 0:
        raise ValueError("request_spacing_seconds must be nonnegative")

    last_request = [None]

    def throttled_fetch(url):
        if last_request[0] is not None:
            wait = request_spacing_seconds - (monotonic() - last_request[0])
            if wait > 0:
                sleep(wait)
        result = archive_fetcher(url)
        last_request[0] = monotonic()
        return result

    datasets = {}
    failures = []
    coverage_issues = []
    for symbol in symbol_list:
        for interval in INTERVAL_MS:
            try:
                interval_end_ms = _aligned_end_ms(end_ms, INTERVAL_MS[interval])
                if interval_end_ms <= start_ms:
                    raise ValueError(f"requested range contains no completed {interval} candle")
                candles, manifest, missing = fetch_vision_history(
                    symbol, interval, start_ms, interval_end_ms, retrieved_at_utc,
                    archive_fetcher=throttled_fetch,
                )
                datasets[(symbol, interval)] = (candles, manifest)
                if missing or manifest.gap_count or manifest.leading_missing_candles or manifest.trailing_missing_candles:
                    coverage_issues.append({
                        "symbol": symbol,
                        "interval": interval,
                        "missing_archives": missing,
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
