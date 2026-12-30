import pytest
from atl_replay.coverage import EvidenceCoverage, REQUIRED_QUALITY_FIELDS, audit_coverage, build_requirements, load_coverage_manifest, summarize_decisions

def row(**overrides):
    values = dict(provider="ExampleFeed", symbol="BTCUSDT", field="spread_bps",
        coverage_start_ms=100, coverage_end_ms_exclusive=300, resolution_ms=60, gaps=(),
        availability_status="verified_point_in_time", max_availability_lag_ms=0,
        license_status="verified_personal_use", processing_status="verified_local_only",
        source_ids=("snapshot-set:abc",))
    values.update(overrides); return EvidenceCoverage(**values)

def test_complete_coverage_requires_all_dimensions():
    req = build_requirements(["BTCUSDT"], 100, 300, 60)[1:2]
    assert audit_coverage(req, [row()])[0].status == "COVERED"

@pytest.mark.parametrize("change,reason", [
    ({"coverage_start_ms":101}, "requested_time_range_not_fully_covered"),
    ({"coverage_end_ms_exclusive":299}, "requested_time_range_not_fully_covered"),
    ({"resolution_ms":61}, "resolution_too_coarse"),
    ({"gaps":((150,160),)}, "coverage_gap_overlaps_required_range"),
    ({"availability_status":"unknown"}, "point_in_time_availability_unverified"),
    ({"max_availability_lag_ms":1}, "evidence_may_become_available_after_signal"),
    ({"max_availability_lag_ms":None}, "availability_lag_unknown"),
    ({"license_status":"unknown"}, "personal_use_license_not_verified"),
    ({"processing_status":"unknown"}, "processing_permissions_not_verified"),
    ({"source_ids":()}, "source_provenance_missing"),
])
def test_unknown_or_insufficient_metadata_fails_closed(change, reason):
    req = build_requirements(["BTCUSDT"],100,300,60)[1:2]
    result = audit_coverage(req,[row(**change)])[0]
    assert result.status == "NOT_EVALUABLE" and reason in result.reasons

def test_missing_record_is_not_evaluable():
    req = build_requirements(["BTCUSDT"],100,300,60)[0:1]
    result = audit_coverage(req,[row()])[0]
    assert result.reasons == ("coverage_record_missing",)

def test_manifest_rejects_invalid_gap_and_duplicate_keys():
    base = {"provider":"P","symbol":"BTCUSDT","field":"spread_bps","coverage_start_ms":0,
        "coverage_end_ms_exclusive":100,"resolution_ms":1,"gaps":[[20,10]],
        "availability_status":"verified_point_in_time","max_availability_lag_ms":0,
        "license_status":"verified_personal_use","processing_status":"verified_local_only","source_ids":["src"]}
    with pytest.raises(ValueError, match="gap end"):
        load_coverage_manifest({"schema_version":"stage5-evidence-coverage-v0.1","coverage":[base]})

def test_summary_retains_zero_coverage_fields():
    decisions = audit_coverage(build_requirements(["BTCUSDT"],100,300,60),[])
    summary = summarize_decisions(decisions)
    assert summary["status"] == "COVERAGE_INCOMPLETE"
    assert summary["requirements"] == len(REQUIRED_QUALITY_FIELDS)
    assert summary["covered"] == 0 and summary["not_evaluable"] == len(REQUIRED_QUALITY_FIELDS)
    assert set(summary["by_field"]) == set(REQUIRED_QUALITY_FIELDS)

def test_manifest_rejects_unknown_quality_field():
    base = {"provider":"P","symbol":"BTCUSDT","field":"made_up_field","coverage_start_ms":0,
        "coverage_end_ms_exclusive":100,"resolution_ms":1,"gaps":[],
        "availability_status":"verified_point_in_time","max_availability_lag_ms":0,
        "license_status":"verified_personal_use","processing_status":"verified_local_only","source_ids":["src"]}
    with pytest.raises(ValueError, match="unsupported quality field"):
        load_coverage_manifest({"schema_version":"stage5-evidence-coverage-v0.1","coverage":[base]})

def test_manifest_rejects_boolean_timestamps_and_duplicate_keys():
    base = {"provider":"P","symbol":"BTCUSDT","field":"spread_bps","coverage_start_ms":False,
        "coverage_end_ms_exclusive":100,"resolution_ms":1,"gaps":[],
        "availability_status":"verified_point_in_time","max_availability_lag_ms":0,
        "license_status":"verified_personal_use","processing_status":"verified_local_only","source_ids":["src"]}
    with pytest.raises(ValueError, match="coverage_start_ms"):
        load_coverage_manifest({"schema_version":"stage5-evidence-coverage-v0.1","coverage":[base]})
    base["coverage_start_ms"] = 0
    with pytest.raises(ValueError, match="duplicate coverage row"):
        load_coverage_manifest({"schema_version":"stage5-evidence-coverage-v0.1","coverage":[base,base]})
