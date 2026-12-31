"""Versioned, provenance-carrying contracts for inter-component handoffs."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json, math
from typing import Any

def _utc_timestamp(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field_name} is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError(f"{field_name} must be explicitly UTC")

def _validate_json_value(value: Any, path: str = "payload") -> None:
    if value is None or isinstance(value, (str, bool, int)): return
    if isinstance(value, float):
        if not math.isfinite(value): raise ValueError(f"{path} contains a non-finite number")
        return
    if isinstance(value, (list, tuple)):
        for i, item in enumerate(value): _validate_json_value(item, f"{path}[{i}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str): raise ValueError(f"{path} object keys must be strings")
            _validate_json_value(item, f"{path}.{key}")
        return
    raise ValueError(f"{path} contains unsupported type: {type(value).__name__}")

@dataclass(frozen=True)
class HandoffEnvelope:
    event_id: str
    run_id: str
    source_engine: str
    record_type: str
    created_at_utc: str
    schema_version: str
    status: str
    payload: dict[str, Any]
    observed_at_utc: str | None = None
    instrument_id: str | None = None
    timeframe_or_horizon: str | None = None
    source_snapshot_id: str | None = None
    rule_version: str | None = None
    evidence_refs: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    lineage_refs: tuple[str, ...] = ()
    deduplication_key: str | None = None

    def __post_init__(self) -> None:
        required = {"event_id": self.event_id, "run_id": self.run_id, "source_engine": self.source_engine,
                    "record_type": self.record_type, "schema_version": self.schema_version, "status": self.status}
        for name, value in required.items():
            if not isinstance(value, str) or not value.strip(): raise ValueError(f"{name} is required")
        _utc_timestamp(self.created_at_utc, "created_at_utc")
        if self.observed_at_utc is not None: _utc_timestamp(self.observed_at_utc, "observed_at_utc")
        if not isinstance(self.payload, dict): raise ValueError("payload must be an object")
        _validate_json_value(self.payload)
        for name in ("evidence_refs", "warnings", "lineage_refs"):
            values = getattr(self, name)
            if not isinstance(values, tuple) or any(not isinstance(v, str) or not v for v in values):
                raise ValueError(f"{name} must be a tuple of non-empty strings")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

def canonical_json(value: Any) -> str:
    if hasattr(value, "to_dict"): value = value.to_dict()
    _validate_json_value(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
