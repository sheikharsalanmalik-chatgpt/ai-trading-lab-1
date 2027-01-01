"""Provider-neutral historical evidence coverage audit. Metadata only; no market data is fetched."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Sequence

REQUIRED_QUALITY_FIELDS = (
    "quote_turnover_usd_24h", "spread_bps", "bid_depth_usd", "ask_depth_usd",
    "token_identity_verified", "circulating_supply",
    "next_30d_unlock_pct_circulating", "point_in_time_universe_member",
)

@dataclass(frozen=True)
class CoverageRequirement:
    symbol: str
    field: str
    start_ms: int
    end_ms_exclusive: int
    max_resolution_ms: int

@dataclass(frozen=True)
class EvidenceCoverage:
    provider: str
    symbol: str
    field: str
    coverage_start_ms: int
    coverage_end_ms_exclusive: int
    resolution_ms: int
    gaps: tuple[tuple[int, int], ...]
    availability_status: str
    max_availability_lag_ms: int | None
    license_status: str
    processing_status: str
    source_ids: tuple[str, ...]

@dataclass(frozen=True)
class CoverageDecision:
    symbol: str
    field: str
    status: str
    reasons: tuple[str, ...]
    provider: str | None
    source_ids: tuple[str, ...]

def _strict_int(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value

def load_coverage_manifest(payload: dict) -> tuple[EvidenceCoverage, ...]:
    if not isinstance(payload, dict) or payload.get("schema_version") != "stage5-evidence-coverage-v0.1":
        raise ValueError("unsupported or missing coverage manifest schema_version")
    rows = payload.get("coverage")
    if not isinstance(rows, list):
        raise ValueError("coverage manifest must contain a coverage array")
    parsed, seen = [], set()
    for index, raw in enumerate(rows):
        if not isinstance(raw, dict):
            raise ValueError(f"coverage row {index} must be an object")
        try:
            gaps_raw, sources_raw = raw.get("gaps", []), raw.get("source_ids", [])
            if not isinstance(gaps_raw, list) or not isinstance(sources_raw, list):
                raise ValueError("gaps and source_ids must be arrays")
            gaps = []
            for gap in gaps_raw:
                if not isinstance(gap, list) or len(gap) != 2:
                    raise ValueError("each gap must be [start_ms, end_ms_exclusive]")
                start, end = gap
                _strict_int(start, "gap start"); _strict_int(end, "gap end")
                if end <= start:
                    raise ValueError("gap end must be greater than gap start")
                gaps.append((start, end))
            row_obj = EvidenceCoverage(
                provider=raw["provider"], symbol=raw["symbol"], field=raw["field"],
                coverage_start_ms=_strict_int(raw["coverage_start_ms"], "coverage_start_ms"),
                coverage_end_ms_exclusive=_strict_int(raw["coverage_end_ms_exclusive"], "coverage_end_ms_exclusive"),
                resolution_ms=_strict_int(raw["resolution_ms"], "resolution_ms"),
                gaps=tuple(gaps), availability_status=raw["availability_status"],
                max_availability_lag_ms=raw.get("max_availability_lag_ms"),
                license_status=raw["license_status"], processing_status=raw["processing_status"],
                source_ids=tuple(sources_raw),
            )
        except (KeyError, TypeError) as exc:
            raise ValueError(f"coverage row {index} is missing or invalid: {exc}") from exc
        text_fields = (row_obj.provider, row_obj.symbol, row_obj.field, row_obj.availability_status,
                       row_obj.license_status, row_obj.processing_status)
        if any(not isinstance(x, str) or not x.strip() for x in text_fields):
            raise ValueError(f"coverage row {index} has blank or non-text identifiers/status")
        if row_obj.field not in REQUIRED_QUALITY_FIELDS:
            raise ValueError(f"unsupported quality field: {row_obj.field}")
        if row_obj.coverage_end_ms_exclusive <= row_obj.coverage_start_ms or row_obj.resolution_ms <= 0:
            raise ValueError(f"coverage row {index} has invalid range or resolution")
        if row_obj.max_availability_lag_ms is not None:
            _strict_int(row_obj.max_availability_lag_ms, "max_availability_lag_ms")
        if any(not isinstance(x, str) or not x.strip() for x in row_obj.source_ids):
            raise ValueError(f"coverage row {index} has invalid source_ids")
        key = (row_obj.symbol, row_obj.field)
        if key in seen:
            raise ValueError(f"duplicate coverage row for {row_obj.symbol} / {row_obj.field}")
        seen.add(key); parsed.append(row_obj)
    return tuple(parsed)

def audit_coverage(requirements: Sequence[CoverageRequirement], evidence: Sequence[EvidenceCoverage]) -> tuple[CoverageDecision, ...]:
    by_key = {(row.symbol, row.field): row for row in evidence}
    if len(by_key) != len(evidence):
        raise ValueError("evidence coverage must be unique by symbol and field")
    decisions = []
    for req in requirements:
        _strict_int(req.start_ms, "requirement start_ms")
        _strict_int(req.end_ms_exclusive, "requirement end_ms_exclusive")
        _strict_int(req.max_resolution_ms, "max_resolution_ms")
        if not req.symbol or not req.field or req.end_ms_exclusive <= req.start_ms or req.max_resolution_ms <= 0:
            raise ValueError("invalid coverage requirement")
        row = by_key.get((req.symbol, req.field))
        if row is None:
            decisions.append(CoverageDecision(req.symbol, req.field, "NOT_EVALUABLE", ("coverage_record_missing",), None, ()))
            continue
        reasons = []
        if row.coverage_start_ms > req.start_ms or row.coverage_end_ms_exclusive < req.end_ms_exclusive:
            reasons.append("requested_time_range_not_fully_covered")
        if row.resolution_ms > req.max_resolution_ms:
            reasons.append("resolution_too_coarse")
        if any(start < req.end_ms_exclusive and end > req.start_ms for start, end in row.gaps):
            reasons.append("coverage_gap_overlaps_required_range")
        if row.availability_status != "verified_point_in_time":
            reasons.append("point_in_time_availability_unverified")
        if row.max_availability_lag_ms is None:
            reasons.append("availability_lag_unknown")
        elif row.max_availability_lag_ms > 0:
            reasons.append("evidence_may_become_available_after_signal")
        if row.license_status != "verified_personal_use":
            reasons.append("personal_use_license_not_verified")
        if row.processing_status not in ("verified_local_only", "verified_processor"):
            reasons.append("processing_permissions_not_verified")
        if not row.source_ids:
            reasons.append("source_provenance_missing")
        status = "COVERED" if not reasons else "NOT_EVALUABLE"
        decisions.append(CoverageDecision(req.symbol, req.field, status, tuple(sorted(set(reasons))), row.provider, row.source_ids))
    return tuple(decisions)

def build_requirements(symbols: Sequence[str], start_ms: int, end_ms_exclusive: int, max_resolution_ms: int) -> tuple[CoverageRequirement, ...]:
    _strict_int(start_ms, "start_ms"); _strict_int(end_ms_exclusive, "end_ms_exclusive")
    _strict_int(max_resolution_ms, "max_resolution_ms")
    if end_ms_exclusive <= start_ms or max_resolution_ms <= 0:
        raise ValueError("invalid required time range or resolution")
    if not symbols or len(set(symbols)) != len(symbols) or any(not isinstance(s, str) or not s.strip() for s in symbols):
        raise ValueError("symbols must be a nonempty unique list")
    return tuple(CoverageRequirement(symbol, field, start_ms, end_ms_exclusive, max_resolution_ms)
                 for symbol in symbols for field in REQUIRED_QUALITY_FIELDS)

def summarize_decisions(decisions: Sequence[CoverageDecision]) -> dict:
    covered = sum(x.status == "COVERED" for x in decisions)
    return {
        "status": "COVERAGE_COMPLETE" if covered == len(decisions) else "COVERAGE_INCOMPLETE",
        "requirements": len(decisions), "covered": covered, "not_evaluable": len(decisions) - covered,
        "by_field": {field: {
            "covered": sum(x.field == field and x.status == "COVERED" for x in decisions),
            "not_evaluable": sum(x.field == field and x.status != "COVERED" for x in decisions),
        } for field in REQUIRED_QUALITY_FIELDS},
        "decisions": [{"symbol": x.symbol, "field": x.field, "status": x.status,
                       "reasons": list(x.reasons), "provider": x.provider, "source_ids": list(x.source_ids)}
                      for x in decisions],
    }
