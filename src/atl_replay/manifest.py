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


def build_manifest(
    *,
    symbol: str,
    interval: str,
    source: str,
    retrieved_at_utc: str,
    rows: Sequence[Candle],
    interval_ms: int,
) -> DatasetManifest:
    if not all((symbol, interval, source, retrieved_at_utc)):
        raise ValueError("symbol, interval, source and retrieved_at_utc are required")
    candles, detected_gaps = validate_candles(rows, interval_ms)
    gaps = tuple(detected_gaps)
    content_hash = dataset_sha256(candles)
    payload = {
        "schema_version": "1",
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
    }
    manifest_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return DatasetManifest(**payload, manifest_sha256=manifest_hash)


def manifest_json(manifest: DatasetManifest) -> str:
    return json.dumps(asdict(manifest), sort_keys=True, separators=(",", ":"))
