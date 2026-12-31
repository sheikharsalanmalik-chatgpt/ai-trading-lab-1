import pytest
from atl_core.contracts import HandoffEnvelope, canonical_json

def envelope(**overrides):
    values = dict(event_id="evt-1", run_id="run-1", source_engine="crypto_intelligence",
        record_type="candidate_observation", created_at_utc="2027-01-01T00:00:00Z",
        schema_version="0.1.0", status="OBSERVED", payload={"symbol": "BTCUSDT"},
        observed_at_utc="2026-12-31T23:59:00Z", instrument_id="inst:venue:spot:BTCUSDT",
        evidence_refs=("source:1",))
    values.update(overrides)
    return HandoffEnvelope(**values)

def test_handoff_envelope_preserves_provenance_and_is_stable():
    item = envelope()
    assert item.to_dict()["instrument_id"] == "inst:venue:spot:BTCUSDT"
    assert canonical_json(item) == canonical_json(item.to_dict())

@pytest.mark.parametrize("timestamp", ["2027-01-01", "2027-01-01T00:00:00", "2027-01-01T00:00:00+05:00"])
def test_created_timestamp_must_be_explicit_utc(timestamp):
    with pytest.raises(ValueError): envelope(created_at_utc=timestamp)

@pytest.mark.parametrize("payload", [{"bad": float("nan")}, {"bad": object()}])
def test_payload_rejects_non_json_or_non_finite_values(payload):
    with pytest.raises(ValueError): envelope(payload=payload)

def test_optional_observation_timestamp_is_validated():
    with pytest.raises(ValueError): envelope(observed_at_utc="yesterday")
