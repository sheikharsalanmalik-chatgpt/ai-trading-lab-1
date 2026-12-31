"""Canonical entity and venue-specific instrument identity contracts."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from urllib.parse import quote

class EntityType(str, Enum):
    PROJECT = "PROJECT"
    ORGANIZATION = "ORGANIZATION"
    NETWORK = "NETWORK"
    ASSET = "ASSET"
    CONTRACT_DEPLOYMENT = "CONTRACT_DEPLOYMENT"
    WALLET = "WALLET"
    VENUE = "VENUE"
    INSTRUMENT = "INSTRUMENT"
    PERSON_OR_ORGANIZATION_LABEL = "PERSON_OR_ORGANIZATION_LABEL"

class IdentityConfidence(str, Enum):
    CONFIRMED = "CONFIRMED"
    PROBABLE = "PROBABLE"
    AMBIGUOUS = "AMBIGUOUS"
    DISPUTED = "DISPUTED"
    UNRESOLVED = "UNRESOLVED"

@dataclass(frozen=True)
class ExternalIdentifier:
    namespace: str
    value: str
    source_id: str
    verification_status: IdentityConfidence
    valid_from_utc: str | None = None
    valid_to_utc: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.verification_status, IdentityConfidence):
            raise ValueError("verification_status must be an IdentityConfidence")
        for name in ("namespace", "value", "source_id"):
            if not getattr(self, name):
                raise ValueError(f"{name} is required")

    @property
    def namespaced_key(self) -> str:
        return f"{quote(self.namespace, safe='')}:{quote(self.value, safe='')}"

@dataclass(frozen=True)
class CanonicalEntity:
    entity_id: str
    entity_type: EntityType
    canonical_name: str
    confidence: IdentityConfidence
    aliases: tuple[str, ...] = ()
    external_ids: tuple[ExternalIdentifier, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    identity_version: str = "0.1.0"

    def __post_init__(self) -> None:
        if not isinstance(self.entity_type, EntityType) or not isinstance(self.confidence, IdentityConfidence):
            raise ValueError("entity_type and confidence must use their declared enums")
        for name in ("entity_id", "canonical_name", "identity_version"):
            if not getattr(self, name):
                raise ValueError(f"{name} is required")
        for name in ("aliases", "evidence_refs"):
            values = getattr(self, name)
            if not isinstance(values, tuple) or any(not isinstance(v, str) or not v for v in values):
                raise ValueError(f"{name} must be a tuple of non-empty strings")
        if not isinstance(self.external_ids, tuple) or any(not isinstance(x, ExternalIdentifier) for x in self.external_ids):
            raise ValueError("external_ids must be a tuple of ExternalIdentifier records")

    @property
    def decision_eligible(self) -> bool:
        return self.confidence is IdentityConfidence.CONFIRMED

@dataclass(frozen=True)
class InstrumentIdentity:
    instrument_id: str
    venue_id: str
    market_type: str
    native_symbol: str
    base_asset_id: str
    quote_asset_id: str | None
    product_type: str

    def __post_init__(self) -> None:
        for name in ("instrument_id", "venue_id", "market_type", "native_symbol", "base_asset_id", "product_type"):
            if not getattr(self, name):
                raise ValueError(f"{name} is required")

    @property
    def canonical_key(self) -> str:
        fields = (self.venue_id, self.market_type, self.native_symbol,
                  self.base_asset_id, self.quote_asset_id or "NO_QUOTE", self.product_type)
        return "|".join(quote(value, safe="") for value in fields)

def wallet_identifier_key(chain_namespace: str, address: str) -> str:
    if not chain_namespace or not address:
        raise ValueError("chain_namespace and address are required")
    return f"{quote(chain_namespace, safe='')}:{quote(address.strip().lower(), safe='')}"
