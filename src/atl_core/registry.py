"""Source registry contract with use-scoped permission and lifecycle checks."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlparse

class SourceType(str, Enum):
    EXCHANGE = "EXCHANGE"
    OFFICIAL_ISSUER = "OFFICIAL_ISSUER"
    REGULATOR = "REGULATOR"
    BLOCKCHAIN = "BLOCKCHAIN"
    ANALYTICS_PROVIDER = "ANALYTICS_PROVIDER"
    NEWS = "NEWS"
    SOCIAL = "SOCIAL"
    RESEARCH = "RESEARCH"
    USER_SUPPLIED = "USER_SUPPLIED"

class AccessMode(str, Enum):
    PUBLIC = "PUBLIC"
    API_KEY = "API_KEY"
    OAUTH = "OAUTH"
    AUTHENTICATED = "AUTHENTICATED"
    PAID = "PAID"
    USER_PROVIDED = "USER_PROVIDED"
    UNAVAILABLE = "UNAVAILABLE"

class PermissionStatus(str, Enum):
    NOT_REVIEWED = "NOT_REVIEWED"
    PERMITTED = "PERMITTED"
    RESTRICTED = "RESTRICTED"
    PROHIBITED = "PROHIBITED"
    NEEDS_REVIEW = "NEEDS_REVIEW"

class CostStatus(str, Enum):
    FREE = "FREE"
    USAGE_LIMITED_FREE = "USAGE_LIMITED_FREE"
    PAID = "PAID"
    UNKNOWN = "UNKNOWN"

class SourceLifecycle(str, Enum):
    DISCOVERED = "DISCOVERED"
    DOCUMENTED = "DOCUMENTED"
    EVALUATED = "EVALUATED"
    APPROVED_LIMITED = "APPROVED_LIMITED"
    ACTIVE = "ACTIVE"
    DEGRADED = "DEGRADED"
    SUSPENDED = "SUSPENDED"
    RETIRED = "RETIRED"

@dataclass(frozen=True)
class SourceRecord:
    source_id: str
    source_name: str
    operator: str
    source_type: SourceType
    canonical_url: str
    coverage: tuple[str, ...]
    data_classes: tuple[str, ...]
    access_mode: AccessMode
    permission_status: PermissionStatus
    cost_status: CostStatus
    lifecycle_status: SourceLifecycle
    permitted_uses: tuple[str, ...] = ()
    cost_approved: bool = False
    rate_limit_notes: str | None = None
    freshness_profile_id: str | None = None
    adapter_id: str | None = None
    adapter_version: str | None = None
    known_limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        enum_fields = {
            "source_type": SourceType, "access_mode": AccessMode,
            "permission_status": PermissionStatus, "cost_status": CostStatus,
            "lifecycle_status": SourceLifecycle,
        }
        for field_name, enum_type in enum_fields.items():
            if not isinstance(getattr(self, field_name), enum_type):
                raise ValueError(f"{field_name} must be a {enum_type.__name__}")
        if not isinstance(self.cost_approved, bool):
            raise ValueError("cost_approved must be a boolean")
        for field_name in ("source_id", "source_name", "operator", "canonical_url"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field_name} is required")
        parsed = urlparse(self.canonical_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("canonical_url must be an absolute HTTP(S) URL")
        for field_name in ("coverage", "data_classes", "permitted_uses", "known_limitations"):
            values = getattr(self, field_name)
            if not isinstance(values, tuple) or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError(f"{field_name} must be a tuple of non-empty strings")
        if self.lifecycle_status is SourceLifecycle.ACTIVE:
            if self.permission_status is not PermissionStatus.PERMITTED:
                raise ValueError("ACTIVE source requires PERMITTED permission status")
            if self.access_mode is AccessMode.UNAVAILABLE:
                raise ValueError("UNAVAILABLE source cannot be ACTIVE")
            if not self.adapter_id or not self.adapter_version:
                raise ValueError("ACTIVE source requires an identified adapter and version")

    def permits(self, *, data_class: str, intended_use: str) -> bool:
        return (
            self.lifecycle_status is SourceLifecycle.ACTIVE
            and self.permission_status is PermissionStatus.PERMITTED
            and self.access_mode is not AccessMode.UNAVAILABLE
            and data_class in self.data_classes
            and intended_use in self.permitted_uses
            and (
                self.cost_status in (CostStatus.FREE, CostStatus.USAGE_LIMITED_FREE)
                or (self.cost_status is CostStatus.PAID and self.cost_approved)
            )
            and (self.access_mode is not AccessMode.PAID or self.cost_status is CostStatus.PAID)
        )
