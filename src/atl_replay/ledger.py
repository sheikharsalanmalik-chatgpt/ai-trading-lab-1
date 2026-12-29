"""Event ledger serialization and integrity checks for replay outputs."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import json
from typing import Iterable


@dataclass(frozen=True)
class ReplayEvent:
    replay_version: str
    family: str
    horizon_hours: int
    symbol: str
    signal_time_ms: int
    entry_time_ms: int | None
    exit_time_ms: int | None
    status: str
    rejection_reason: str | None
    raw_entry: float | None
    raw_exit: float | None
    stop: float | None
    target: float | None
    exit_reason: str | None
    gross_return: float | None
    net_return: float | None
    fee_bps_per_side: float
    slippage_bps_per_side: float
    btc_regime: str | None
    asset_volatility_regime: str | None
    btc_benchmark_return: float | None
    eth_benchmark_return: float | None
    dataset_hash: str
    r_multiple: float | None = None
    signal_context: dict = field(default_factory=dict)


def validate_event(event: ReplayEvent) -> None:
    if event.replay_version != "0.2":
        raise ValueError("event replay_version must be 0.2")
    if event.horizon_hours not in (24, 336):
        raise ValueError("horizon_hours must be 24 or 336")
    if not event.family or not event.symbol or not event.dataset_hash:
        raise ValueError("family, symbol and dataset_hash are required")
    if event.status not in {"CLOSED", "MATURITY_PENDING", "REJECTED", "SIGNAL_ONLY"}:
        raise ValueError("unsupported event status")
    if not isinstance(event.signal_context, dict):
        raise ValueError("signal_context must be an object")
    if event.status == "CLOSED" and (
        event.entry_time_ms is None or event.exit_time_ms is None or event.net_return is None
    ):
        raise ValueError("closed event requires entry, exit and net return")
    if event.status == "CLOSED" and event.r_multiple is None:
        raise ValueError("closed event requires realized R multiple")


def canonical_event_json(event: ReplayEvent) -> str:
    validate_event(event)
    return json.dumps(asdict(event), sort_keys=True, separators=(",", ":"), allow_nan=False)


def ledger_sha256(events: Iterable[ReplayEvent]) -> str:
    lines = [canonical_event_json(event) for event in events]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
