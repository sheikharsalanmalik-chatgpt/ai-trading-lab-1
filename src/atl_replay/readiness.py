"""Combined Stage 5 input-readiness audit. Metadata only; never downloads market data."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .ingestion import FROZEN_COHORT, INTERVAL_MS
from .coverage import REQUIRED_QUALITY_FIELDS

OOS_START_UTC = "2026-10-18T12:00:00+00:00"
OOS_END_UTC = "2026-12-17T12:00:00+00:00"
REQUIRED_INTERVALS = ("1h", "4h")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_json(path: str | Path) -> tuple[dict[str, Any], str]:
    target = Path(path)
    raw = target.read_bytes()
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{target}: invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{target}: root must be a JSON object")
    return value, hashlib.sha256(raw).hexdigest()


def _audit_ingestion(report: dict[str, Any]) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    if report.get("status") != "COMPLETE":
        issues.append({"code": "ingestion_report_not_complete", "detail": str(report.get("status"))})
    if report.get("symbols_expected") != list(FROZEN_COHORT):
        issues.append({"code": "ingestion_symbol_scope_mismatch", "detail": "expected frozen 27-symbol cohort in canonical order"})
    if report.get("datasets_expected") != len(FROZEN_COHORT) * len(REQUIRED_INTERVALS):
        issues.append({"code": "ingestion_expected_dataset_count_mismatch", "detail": str(report.get("datasets_expected"))})
    manifests = report.get("manifests")
    if not isinstance(manifests, list):
        return issues + [{"code": "ingestion_manifests_missing", "detail": "manifests must be an array"}]

    expected = {(symbol, interval) for symbol in FROZEN_COHORT for interval in REQUIRED_INTERVALS}
    observed: set[tuple[str, str]] = set()
    for index, row in enumerate(manifests):
        if not isinstance(row, dict):
            issues.append({"code": "invalid_manifest_row", "detail": str(index)})
            continue
        key = (row.get("symbol"), row.get("interval"))
        if key not in expected:
            issues.append({"code": "unexpected_dataset_key", "detail": repr(key)})
            continue
        if key in observed:
            issues.append({"code": "duplicate_dataset_key", "detail": repr(key)})
        observed.add(key)
        if type(row.get("row_count")) is not int or row["row_count"] <= 0:
            issues.append({"code": "invalid_row_count", "detail": repr(key)})
        for field in ("content_sha256", "manifest_sha256"):
            value = row.get(field)
            if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value.lower()):
                issues.append({"code": "invalid_manifest_hash", "detail": f"{key!r}:{field}"})
        counts = (row.get("gap_count"), row.get("leading_missing_candles"), row.get("trailing_missing_candles"))
        if any(type(value) is not int or value != 0 for value in counts):
            issues.append({"code": "candle_gaps_or_boundary_missing", "detail": repr(key)})
        start, end = row.get("requested_start_time_ms"), row.get("requested_end_time_ms")
        if type(start) is not int or type(end) is not int or end <= start:
            issues.append({"code": "invalid_requested_range", "detail": repr(key)})
        else:
            # A declared request range is not proof that returned candles cover it.
            oos_start_ms, oos_end_ms = 1792324800000, 1797508800000
            if start > oos_start_ms or end < oos_end_ms:
                issues.append({"code": "dataset_range_does_not_cover_oos", "detail": repr(key)})
            interval_ms = INTERVAL_MS[key[1]]
            first, last = row.get("first_open_time_ms"), row.get("last_open_time_ms")
            if type(first) is not int or type(last) is not int or first > last:
                issues.append({"code": "invalid_observed_candle_bounds", "detail": repr(key)})
            else:
                expected_first = ((oos_start_ms + interval_ms - 1) // interval_ms) * interval_ms
                expected_last = ((oos_end_ms - 1) // interval_ms) * interval_ms
                if first > expected_first or last < expected_last:
                    issues.append({"code": "observed_candles_do_not_cover_oos", "detail": repr(key)})
                if first % interval_ms != 0 or last % interval_ms != 0:
                    issues.append({"code": "observed_candle_timestamp_off_grid", "detail": repr(key)})
                expected_rows = (last - first) // interval_ms + 1
                if (last - first) % interval_ms != 0 or row["row_count"] != expected_rows:
                    issues.append({"code": "observed_candle_count_inconsistent", "detail": repr(key)})
            if type(row.get("interval_ms")) is not int or row.get("interval_ms") != interval_ms:
                issues.append({"code": "dataset_interval_ms_mismatch", "detail": repr(key)})
        if row.get("gaps") not in ([], ()):
            issues.append({"code": "manifest_gap_details_nonempty", "detail": repr(key)})
    for key in sorted(expected - observed):
        issues.append({"code": "required_dataset_missing", "detail": repr(key)})
    return issues


def _audit_evidence(report: dict[str, Any]) -> list[dict[str, str]]:
    issues: list[dict[str, str]] = []
    if report.get("schema_version") != "stage5-evidence-coverage-report-v0.1":
        issues.append({"code": "unsupported_evidence_report_schema", "detail": str(report.get("schema_version"))})
    scope = report.get("scope")
    if not isinstance(scope, dict):
        return issues + [{"code": "evidence_scope_missing", "detail": "scope must be an object"}]
    if scope.get("symbols") != list(FROZEN_COHORT):
        issues.append({"code": "evidence_symbol_scope_mismatch", "detail": "expected frozen 27-symbol cohort in canonical order"})
    if scope.get("fields") != list(REQUIRED_QUALITY_FIELDS):
        issues.append({"code": "evidence_field_scope_mismatch", "detail": "required eight quality fields differ"})
    if scope.get("start_utc_inclusive") != "2026-10-18T12:00:00Z" or scope.get("end_utc_exclusive") != "2026-12-17T12:00:00Z":
        issues.append({"code": "evidence_date_scope_mismatch", "detail": "evidence report does not match frozen OOS dates"})
    if report.get("status") != "COVERAGE_COMPLETE":
        issues.append({"code": "evidence_coverage_incomplete", "detail": str(report.get("status"))})

    decisions = report.get("decisions")
    if not isinstance(decisions, list):
        return issues + [{"code": "evidence_decisions_missing", "detail": "decisions must be an array"}]
    expected = {(symbol, field) for symbol in FROZEN_COHORT for field in REQUIRED_QUALITY_FIELDS}
    observed: set[tuple[str, str]] = set()
    for index, row in enumerate(decisions):
        if not isinstance(row, dict):
            issues.append({"code": "invalid_evidence_decision", "detail": str(index)})
            continue
        key = (row.get("symbol"), row.get("field"))
        if key not in expected:
            issues.append({"code": "unexpected_evidence_key", "detail": repr(key)})
            continue
        if key in observed:
            issues.append({"code": "duplicate_evidence_key", "detail": repr(key)})
        observed.add(key)
        if row.get("status") != "COVERED":
            issues.append({"code": "evidence_not_covered", "detail": f"{key!r}:{row.get('status')}"})
        if not isinstance(row.get("provider"), str) or not row["provider"].strip():
            issues.append({"code": "evidence_provider_missing", "detail": repr(key)})
        sources = row.get("source_ids")
        if not isinstance(sources, list) or not sources or any(not isinstance(x, str) or not x.strip() for x in sources):
            issues.append({"code": "evidence_provenance_missing", "detail": repr(key)})
    for key in sorted(expected - observed):
        issues.append({"code": "evidence_requirement_missing", "detail": repr(key)})
    if len(decisions) != len(expected):
        issues.append({"code": "evidence_requirement_count_mismatch", "detail": f"expected {len(expected)}, got {len(decisions)}"})
    return issues


def build_readiness_report(ingestion_path: str | Path, evidence_path: str | Path) -> dict[str, Any]:
    ingestion, ingestion_hash = _read_json(ingestion_path)
    evidence, evidence_hash = _read_json(evidence_path)
    issues = _audit_ingestion(ingestion) + _audit_evidence(evidence)
    return {
        "schema_version": "stage5-readiness-report-v0.1",
        "status": "READY_FOR_VALIDATION_RUN" if not issues else "BLOCKED",
        "scope": {
            "symbols": list(FROZEN_COHORT),
            "intervals": list(REQUIRED_INTERVALS),
            "oos_start_utc_inclusive": OOS_START_UTC,
            "oos_end_utc_exclusive": OOS_END_UTC,
            "quality_fields": list(REQUIRED_QUALITY_FIELDS),
            "expected_candle_datasets": len(FROZEN_COHORT) * len(REQUIRED_INTERVALS),
            "expected_quality_requirements": len(FROZEN_COHORT) * len(REQUIRED_QUALITY_FIELDS),
        },
        "inputs": {
            "ingestion_report_sha256": ingestion_hash,
            "evidence_coverage_report_sha256": evidence_hash,
        },
        "issues": issues,
        "limitations": [
            "This is a structural preflight of supplied reports, not independent verification of source data or provider claims.",
            "A ready result does not mean replay, walk-forward, portfolio simulation, or strategy qualification has run.",
            "The evidence coverage report must itself be based on verified provider, license, point-in-time availability and processor records.",
        ],
    }
