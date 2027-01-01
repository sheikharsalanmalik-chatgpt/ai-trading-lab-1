"""Dataset provenance records for Independent Replay v0.2."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from typing import Sequence

from .engine import Candle, dataset_sha256, validate_candles


@dataclass(frozen=True)
class DatasetManifest:
    schema_version: str
    replay_version: str
    symbol: str
    interval: str
    source: str
    retrieved_at_utc: str
    row_count: int
    first_open_time_ms: int | None
    last_open_time_ms: int | None
    interval_ms: int
    gap_count: int
    gaps: tuple[tuple[int, int], ...]
    content_sha256: str
    manifest_sha256: str
    requested_start_time_ms: int | None = None
    requested_end_time_ms: int | None = None
    leading_missing_candles: int = 0
    trailing_missing_candles: int = 0
    source_artifact_hashes: tuple[tuple[str, str], ...] = ()
    duplicate_rows_removed: int = 0
    duplicate_open_time_details: tuple[dict, ...] = ()


def build_manifest(
    *,
    symbol: str,
    interval: str,
    source: str,
    retrieved_at_utc: str,
    rows: Sequence[Candle],
    interval_ms: int,
    requested_start_time_ms: int | None = None,
    requested_end_time_ms: int | None = None,
    source_artifact_hashes: Sequence[tuple[str, str]] = (),
    duplicate_rows_removed: int = 0,
    duplicate_open_time_details: Sequence[dict] = (),
) -> DatasetManifest:
    if not all((symbol, interval, source, retrieved_at_utc)):
        raise ValueError("symbol, interval, source and retrieved_at_utc are required")
    candles, detected_gaps = validate_candles(rows, interval_ms)
    gaps = tuple(detected_gaps)
    if (requested_start_time_ms is None) != (requested_end_time_ms is None):
        raise ValueError("requested_start_time_ms and requested_end_time_ms must be supplied together")
    if requested_start_time_ms is not None and requested_end_time_ms <= requested_start_time_ms:
        raise ValueError("requested history range must be positive")
    leading_missing = trailing_missing = 0
    if requested_start_time_ms is not None and candles:
        expected_first = ((requested_start_time_ms + interval_ms - 1) // interval_ms) * interval_ms
        expected_last = ((requested_end_time_ms - 1) // interval_ms) * interval_ms
        leading_missing = max(0, (candles[0].open_time - expected_first) // interval_ms)
        trailing_missing = max(0, (expected_last - candles[-1].open_time) // interval_ms)
    content_hash = dataset_sha256(candles)
    payload = {
        "schema_version": "1.1",
        "replay_version": "0.2",
        "symbol": symbol,
        "interval": interval,
        "source": source,
        "retrieved_at_utc": retrieved_at_utc,
        "row_count": len(candles),
        "first_open_time_ms": candles[0].open_time if candles else None,
        "last_open_time_ms": candles[-1].open_time if candles else None,
        "interval_ms": interval_ms,
        "gap_count": len(gaps),
        "gaps": gaps,
        "content_sha256": content_hash,
        "requested_start_time_ms": requested_start_time_ms,
        "requested_end_time_ms": requested_end_time_ms,
        "leading_missing_candles": leading_missing,
        "trailing_missing_candles": trailing_missing,
        "source_artifact_hashes": tuple(sorted(source_artifact_hashes)),
        "duplicate_rows_removed": duplicate_rows_removed,
        "duplicate_open_time_details": tuple(duplicate_open_time_details),
    }
    manifest_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return DatasetManifest(**payload, manifest_sha256=manifest_hash)


def manifest_json(manifest: DatasetManifest) -> str:
    return json.dumps(asdict(manifest), sort_keys=True, separators=(",", ":"))
