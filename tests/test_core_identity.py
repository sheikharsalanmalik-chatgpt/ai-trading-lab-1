import pytest
from atl_core.identity import (
    CanonicalEntity, EntityType, ExternalIdentifier, IdentityConfidence,
    InstrumentIdentity, wallet_identifier_key,
)

def test_same_ticker_does_not_define_same_instrument_across_venues():
    first = InstrumentIdentity("i-1", "venue-a", "SPOT", "BTCUSDT", "asset-btc", "asset-usdt", "SPOT_PAIR")
    second = InstrumentIdentity("i-2", "venue-b", "SPOT", "BTCUSDT", "asset-btc", "asset-usdt", "SPOT_PAIR")
    assert first.canonical_key != second.canonical_key

def test_same_wallet_address_on_different_chains_is_distinct():
    assert wallet_identifier_key("ethereum", "0xABC") != wallet_identifier_key("base", "0xabc")

def test_ambiguous_entity_is_not_decision_eligible():
    entity = CanonicalEntity("asset-1", EntityType.ASSET, "Example", IdentityConfidence.AMBIGUOUS)
    assert not entity.decision_eligible

def test_confirmed_entity_is_decision_eligible():
    entity = CanonicalEntity("asset-1", EntityType.ASSET, "Example", IdentityConfidence.CONFIRMED)
    assert entity.decision_eligible

def test_external_identifier_requires_namespace_and_source():
    with pytest.raises(ValueError):
        ExternalIdentifier("", "BTC", "src-1", IdentityConfidence.CONFIRMED)

def test_instrument_requires_venue_and_native_identity():
    with pytest.raises(ValueError):
        InstrumentIdentity("i-1", "", "SPOT", "BTCUSDT", "btc", "usdt", "SPOT_PAIR")

def test_identity_rejects_untyped_confidence_values():
    with pytest.raises(ValueError, match="entity_type and confidence"):
        CanonicalEntity("asset-1", "ASSET", "Example", "CONFIRMED")
