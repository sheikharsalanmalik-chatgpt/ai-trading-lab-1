import json

from atl_replay.coverage import REQUIRED_QUALITY_FIELDS
from atl_replay.ingestion import FROZEN_COHORT, INTERVAL_MS
from atl_replay.readiness import build_readiness_report


def _inputs(tmp_path):
    manifests = []
    for symbol in FROZEN_COHORT:
        for interval in INTERVAL_MS:
            manifests.append({
                "symbol": symbol, "interval": interval,
                "content_sha256": "a" * 64, "manifest_sha256": "b" * 64,
                "gap_count": 0, "gaps": [], "leading_missing_candles": 0, "trailing_missing_candles": 0,
                "requested_start_time_ms": 1790000000000, "requested_end_time_ms": 1800000000000,
                "interval_ms": INTERVAL_MS[interval],
                "first_open_time_ms": ((1792324800000 + INTERVAL_MS[interval] - 1) // INTERVAL_MS[interval]) * INTERVAL_MS[interval],
                "last_open_time_ms": ((1797508800000 - 1) // INTERVAL_MS[interval]) * INTERVAL_MS[interval],
                "row_count": (((1797508800000 - 1) // INTERVAL_MS[interval]) - ((1792324800000 + INTERVAL_MS[interval] - 1) // INTERVAL_MS[interval])) // INTERVAL_MS[interval] + 1,
            })
    ingestion = {"status": "COMPLETE", "symbols_expected": list(FROZEN_COHORT),
                 "datasets_expected": len(FROZEN_COHORT) * len(INTERVAL_MS), "manifests": manifests}
    decisions = [
        {"symbol": symbol, "field": field, "status": "COVERED",
         "provider": "ExampleProvider", "source_ids": ["record:" + symbol + ":" + field]}
        for symbol in FROZEN_COHORT for field in REQUIRED_QUALITY_FIELDS
    ]
    evidence = {
        "schema_version": "stage5-evidence-coverage-report-v0.1",
        "status": "COVERAGE_COMPLETE",
        "scope": {"symbols": list(FROZEN_COHORT), "fields": list(REQUIRED_QUALITY_FIELDS),
                  "start_utc_inclusive": "2026-10-18T12:00:00Z",
                  "end_utc_exclusive": "2026-12-17T12:00:00Z"},
        "decisions": decisions,
    }
    ip, ep = tmp_path / "ingestion.json", tmp_path / "evidence.json"
    ip.write_text(json.dumps(ingestion)); ep.write_text(json.dumps(evidence))
    return ip, ep


def test_complete_inputs_are_ready_for_validation_only(tmp_path):
    ip, ep = _inputs(tmp_path)
    report = build_readiness_report(ip, ep)
    assert report["status"] == "READY_FOR_VALIDATION_RUN"
    assert report["issues"] == []
    assert report["scope"]["expected_candle_datasets"] == 54
    assert report["scope"]["expected_quality_requirements"] == 216
    assert len(report["inputs"]["ingestion_report_sha256"]) == 64


def test_missing_dataset_blocks_readiness(tmp_path):
    ip, ep = _inputs(tmp_path)
    ingestion = json.loads(ip.read_text())
    ingestion["manifests"].pop()
    ip.write_text(json.dumps(ingestion))
    report = build_readiness_report(ip, ep)
    assert report["status"] == "BLOCKED"
    assert any(x["code"] == "required_dataset_missing" for x in report["issues"])


def test_candle_gap_blocks_readiness(tmp_path):
    ip, ep = _inputs(tmp_path)
    ingestion = json.loads(ip.read_text())
    ingestion["manifests"][0]["gap_count"] = 1
    ip.write_text(json.dumps(ingestion))
    report = build_readiness_report(ip, ep)
    assert report["status"] == "BLOCKED"
    assert any(x["code"] == "candle_gaps_or_boundary_missing" for x in report["issues"])


def test_missing_quality_provenance_blocks_readiness(tmp_path):
    ip, ep = _inputs(tmp_path)
    evidence = json.loads(ep.read_text())
    evidence["decisions"][0]["source_ids"] = []
    ep.write_text(json.dumps(evidence))
    report = build_readiness_report(ip, ep)
    assert report["status"] == "BLOCKED"
    assert any(x["code"] == "evidence_provenance_missing" for x in report["issues"])


def test_duplicate_evidence_decision_blocks_readiness(tmp_path):
    ip, ep = _inputs(tmp_path)
    evidence = json.loads(ep.read_text())
    evidence["decisions"].append(evidence["decisions"][0])
    ep.write_text(json.dumps(evidence))
    report = build_readiness_report(ip, ep)
    assert report["status"] == "BLOCKED"
    assert any(x["code"] == "duplicate_evidence_key" for x in report["issues"])



def test_boolean_gap_count_is_rejected(tmp_path):
    ip, ep = _inputs(tmp_path)
    ingestion = json.loads(ip.read_text())
    ingestion["manifests"][0]["gap_count"] = False
    ip.write_text(json.dumps(ingestion))
    report = build_readiness_report(ip, ep)
    assert report["status"] == "BLOCKED"
    assert any(x["code"] == "candle_gaps_or_boundary_missing" for x in report["issues"])


def test_wrong_ingestion_cohort_blocks_readiness(tmp_path):
    ip, ep = _inputs(tmp_path)
    ingestion = json.loads(ip.read_text())
    ingestion["symbols_expected"] = ["BTCUSDT"]
    ip.write_text(json.dumps(ingestion))
    report = build_readiness_report(ip, ep)
    assert report["status"] == "BLOCKED"
    assert any(x["code"] == "ingestion_symbol_scope_mismatch" for x in report["issues"])


def test_declared_request_range_cannot_hide_missing_observed_candles(tmp_path):
    ip, ep = _inputs(tmp_path)
    ingestion = json.loads(ip.read_text())
    ingestion["manifests"][0]["first_open_time_ms"] += INTERVAL_MS["1h"]
    ip.write_text(json.dumps(ingestion))
    report = build_readiness_report(ip, ep)
    assert report["status"] == "BLOCKED"
    assert any(x["code"] == "observed_candles_do_not_cover_oos" for x in report["issues"])


def test_manifest_interval_and_gap_details_are_checked(tmp_path):
    ip, ep = _inputs(tmp_path)
    ingestion = json.loads(ip.read_text())
    ingestion["manifests"][0]["interval_ms"] = INTERVAL_MS["4h"]
    ingestion["manifests"][1]["gaps"] = [[1793000000000, 1793003600000]]
    ip.write_text(json.dumps(ingestion))
    report = build_readiness_report(ip, ep)
    codes = {x["code"] for x in report["issues"]}
    assert "dataset_interval_ms_mismatch" in codes
    assert "manifest_gap_details_nonempty" in codes

def test_off_grid_candle_bounds_block_readiness(tmp_path):
    ip, ep = _inputs(tmp_path)
    ingestion = json.loads(ip.read_text())
    ingestion["manifests"][0]["first_open_time_ms"] += 1
    ip.write_text(json.dumps(ingestion))
    report = build_readiness_report(ip, ep)
    assert report["status"] == "BLOCKED"
    assert any(x["code"] == "observed_candle_timestamp_off_grid" for x in report["issues"])
