"""Deterministic deny-by-default policy POC.

Local reference implementation only. It has no network, database, credential,
scheduler or financial-action integration. HMAC signing is test-fixture plumbing,
not a production capability-token design.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
import hashlib
import hmac
import json
from typing import Callable, Mapping, Sequence


class DecisionStatus(str, Enum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    NEEDS_REVIEW = "NEEDS_REVIEW"


POLICY_OPERATIONS = frozenset({
    "READ", "PROPOSE", "REVIEW", "APPROVE", "PERSIST", "DISPATCH", "EXECUTE"
})

# Explicit role allow-lists from the Deterministic Policy Evaluator Contract v0.1.0.
ROLE_ALLOWED_OPERATIONS: dict[str, frozenset[str]] = {
    "data_collector": frozenset({"READ", "PERSIST"}),
    "parser_normalizer": frozenset({"READ", "PROPOSE"}),
    "intelligence_engine": frozenset({"READ", "PROPOSE"}),
    "research_agent": frozenset({"READ", "PROPOSE"}),
    "independent_challenger": frozenset({"READ", "REVIEW"}),
    "strategy_agent": frozenset({"READ", "PROPOSE"}),
    "risk_engine": frozenset({"READ", "REVIEW"}),
    "paper_simulator": frozenset({"PERSIST"}),
    "portfolio_monitor": frozenset({"READ", "PROPOSE"}),
    "auditor": frozenset({"READ", "REVIEW"}),
    "orchestrator": frozenset({"DISPATCH"}),
    "human_owner": frozenset({"READ", "APPROVE"}),
}

APPROVAL_REQUIRED_PURPOSES = frozenset({
    "SOURCE_ACTIVATION",
    "SOURCE_PROCESSOR_SCOPE_CHANGE",
    "FRESHNESS_PROFILE_ACTIVATION",
    "RISK_POLICY_CHANGE",
    "PAPER_PORTFOLIO_ACTIVATION",
    "SCHEDULE_CHANGE",
    "CREDENTIAL_SCOPE_CHANGE",
    "PAID_SERVICE_PURCHASE",
    "LIVE_EXECUTION_ENABLEMENT",
})


def _utc(value: str | datetime | None) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class PolicyRequest:
    request_id: str
    correlation_id: str
    idempotency_key: str
    subject_id: str
    operation: str
    resource_type: str
    resource_id: str
    resource_revision: str
    source_ids: tuple[str, ...]
    data_classes: tuple[str, ...]
    destination: str
    purpose: str
    retention_class: str
    external_processor: str | None
    capability_token_id: str
    policy_version: str
    approval_reference: str | None = None
    current_state: str | None = None
    target_state: str | None = None
    claimed_role: str | None = None  # Untrusted model/tool text; never used for authorization.
    payload: Mapping[str, object] | None = None

    def canonical_payload(self) -> dict:
        return {
            "request_id": self.request_id,
            "correlation_id": self.correlation_id,
            "idempotency_key": self.idempotency_key,
            "subject_id": self.subject_id,
            "operation": self.operation,
            "resource_type": self.resource_type,
            "resource_id": self.resource_id,
            "resource_revision": self.resource_revision,
            "source_ids": sorted(self.source_ids),
            "data_classes": sorted(self.data_classes),
            "destination": self.destination,
            "purpose": self.purpose,
            "retention_class": self.retention_class,
            "external_processor": self.external_processor,
            "capability_token_id": self.capability_token_id,
            "policy_version": self.policy_version,
            "approval_reference": self.approval_reference,
            "current_state": self.current_state,
            "target_state": self.target_state,
            "claimed_role": self.claimed_role,
            "payload": dict(self.payload or {}),
        }

    @property
    def payload_hash(self) -> str:
        return _canonical_hash(self.canonical_payload())


@dataclass(frozen=True)
class CapabilityToken:
    token_id: str
    key_id: str
    subject_id: str
    agent_role: str
    operations: tuple[str, ...]
    resource_scopes: tuple[tuple[str, str, str], ...]
    source_ids: tuple[str, ...]
    data_classes: tuple[str, ...]
    destinations: tuple[str, ...]
    purposes: tuple[str, ...]
    retention_classes: tuple[str, ...]
    external_processors: tuple[str, ...]
    policy_version: str
    issued_at_utc: str
    not_before_utc: str
    expires_at_utc: str
    signature: str = ""

    def signing_payload(self) -> dict:
        return {
            "token_id": self.token_id,
            "key_id": self.key_id,
            "subject_id": self.subject_id,
            "agent_role": self.agent_role,
            "operations": sorted(self.operations),
            "resource_scopes": sorted([list(x) for x in self.resource_scopes]),
            "source_ids": sorted(self.source_ids),
            "data_classes": sorted(self.data_classes),
            "destinations": sorted(self.destinations),
            "purposes": sorted(self.purposes),
            "retention_classes": sorted(self.retention_classes),
            "external_processors": sorted(self.external_processors),
            "policy_version": self.policy_version,
            "issued_at_utc": self.issued_at_utc,
            "not_before_utc": self.not_before_utc,
            "expires_at_utc": self.expires_at_utc,
        }


def sign_capability(token: CapabilityToken, secret: bytes) -> CapabilityToken:
    """Create a synthetic HMAC signature for local tests only."""
    if "EXECUTE" in token.operations:
        raise ValueError("EXECUTE capability cannot be issued in the current project phase")
    payload = json.dumps(token.signing_payload(), sort_keys=True, separators=(",", ":")).encode()
    signature = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    return replace(token, signature=signature)


@dataclass(frozen=True)
class SourcePermission:
    source_id: str
    data_class: str
    terms_approved: bool
    active: bool
    allowed_destinations: tuple[str, ...]
    allowed_purposes: tuple[str, ...]
    allowed_retention_classes: tuple[str, ...]
    allowed_external_processors: tuple[str, ...] = ()


@dataclass(frozen=True)
class ResourcePolicy:
    resource_type: str
    resource_id: str
    revision: str
    owner_subject_id: str | None
    proposer_subject_id: str | None
    current_state: str | None
    allowed_transitions: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ApprovalGrant:
    approval_id: str
    approved_by_subject_id: str
    requestor_subject_id: str
    operation: str
    resource_type: str
    resource_id: str
    resource_revision: str
    purpose: str
    policy_version: str
    approved: bool
    expires_at_utc: str


@dataclass(frozen=True)
class PolicyDecision:
    status: DecisionStatus
    reason_codes: tuple[str, ...]
    request_id: str
    idempotency_key: str
    policy_version: str
    evaluated_at_utc: str | None
    payload_hash: str
    trusted_role: str | None = None
    warnings: tuple[str, ...] = ()
    duplicate: bool = False


@dataclass(frozen=True)
class PolicyAuditEvent:
    event_id: str
    request_id: str
    correlation_id: str
    idempotency_key: str
    subject_id: str
    trusted_role: str | None
    operation: str
    resource_type: str
    resource_id: str
    resource_revision: str
    source_ids: tuple[str, ...]
    data_classes: tuple[str, ...]
    destination: str
    purpose: str
    retention_class: str
    external_processor: str | None
    capability_token_id: str
    approval_reference: str | None
    policy_version: str
    decision: str
    reason_codes: tuple[str, ...]
    evaluated_at_utc: str | None
    payload_hash: str


class InMemoryAuditSink:
    """Synthetic audit sink used by tests; not a durable production store."""

    def __init__(self) -> None:
        self.events: list[PolicyAuditEvent] = []
        self.fail_next = False

    def append(self, event: PolicyAuditEvent) -> bool:
        if self.fail_next:
            self.fail_next = False
            return False
        if any(existing.event_id == event.event_id for existing in self.events):
            return True
        self.events.append(event)
        return True


class PolicyEvaluator:
    def __init__(
        self,
        *,
        policy_version: str,
        identity_roles: Mapping[str, str],
        signing_keys: Mapping[str, bytes],
        source_permissions: Mapping[tuple[str, str], SourcePermission],
        resource_policies: Mapping[tuple[str, str, str], ResourcePolicy],
        approval_grants: Mapping[str, ApprovalGrant],
        revoked_token_ids: set[str],
        now_provider: Callable[[], datetime],
        paper_portfolio_active: bool = False,
    ) -> None:
        self.policy_version = policy_version
        self.identity_roles = dict(identity_roles)
        self.signing_keys = dict(signing_keys)
        self.source_permissions = dict(source_permissions)
        self.resource_policies = dict(resource_policies)
        self.approval_grants = dict(approval_grants)
        self.revoked_token_ids = set(revoked_token_ids)
        self.now_provider = now_provider
        self.paper_portfolio_active = paper_portfolio_active

    def evaluate(
        self,
        request: PolicyRequest,
        token: CapabilityToken | None,
    ) -> PolicyDecision:
        evaluated_at = None
        try:
            now = self.now_provider()
            if now.tzinfo is None or now.utcoffset() is None:
                raise ValueError("clock returned naive timestamp")
            evaluated_at = _iso(now)
        except Exception:
            return self._decision(request, DecisionStatus.NEEDS_REVIEW, "CLOCK_UNAVAILABLE", None)

        required = (
            request.request_id, request.correlation_id, request.idempotency_key,
            request.subject_id, request.operation, request.resource_type,
            request.resource_id, request.resource_revision, request.destination,
            request.purpose, request.retention_class, request.capability_token_id,
            request.policy_version,
        )
        if any(not isinstance(x, str) or not x.strip() for x in required):
            return self._decision(request, DecisionStatus.DENY, "MISSING_REQUIRED_REQUEST_FIELD", evaluated_at)
        if not request.source_ids and request.data_classes:
            return self._decision(request, DecisionStatus.DENY, "DATA_CLASS_WITHOUT_SOURCE", evaluated_at)
        if request.source_ids and not request.data_classes:
            return self._decision(request, DecisionStatus.DENY, "SOURCE_WITHOUT_DATA_CLASS", evaluated_at)
        if request.operation not in POLICY_OPERATIONS:
            return self._decision(request, DecisionStatus.DENY, "UNKNOWN_OPERATION", evaluated_at)
        if request.operation == "EXECUTE":
            return self._decision(request, DecisionStatus.DENY, "EXECUTE_NOT_PROVISIONED", evaluated_at)
        if token is None or token.token_id != request.capability_token_id:
            return self._decision(request, DecisionStatus.DENY, "CAPABILITY_TOKEN_MISSING_OR_MISMATCHED", evaluated_at)

        trusted_role = self.identity_roles.get(request.subject_id)
        if trusted_role is None:
            return self._decision(request, DecisionStatus.DENY, "UNAUTHENTICATED_SUBJECT", evaluated_at)
        warnings = ()
        if request.claimed_role and request.claimed_role != trusted_role:
            warnings = ("UNTRUSTED_ROLE_CLAIM_IGNORED",)

        if token.subject_id != request.subject_id or token.agent_role != trusted_role:
            return self._decision(request, DecisionStatus.DENY, "TOKEN_SUBJECT_OR_ROLE_MISMATCH", evaluated_at, trusted_role, warnings)
        if "EXECUTE" in token.operations or not set(token.operations).issubset(POLICY_OPERATIONS):
            return self._decision(request, DecisionStatus.DENY, "OVERBROAD_OR_UNKNOWN_CAPABILITY_OPERATION", evaluated_at, trusted_role, warnings)
        if any("*" in item for item in (
            *token.source_ids, *token.data_classes, *token.destinations,
            *token.purposes, *token.retention_classes, *token.external_processors,
        )) or any("*" in part for scope in token.resource_scopes for part in scope):
            return self._decision(request, DecisionStatus.DENY, "WILDCARD_CAPABILITY_SCOPE_FORBIDDEN", evaluated_at, trusted_role, warnings)
        secret = self.signing_keys.get(token.key_id)
        if secret is None:
            return self._decision(request, DecisionStatus.DENY, "UNKNOWN_SIGNING_KEY", evaluated_at, trusted_role, warnings)
        expected = sign_capability(replace(token, signature=""), secret).signature
        if not hmac.compare_digest(expected, token.signature):
            return self._decision(request, DecisionStatus.DENY, "INVALID_CAPABILITY_SIGNATURE", evaluated_at, trusted_role, warnings)

        not_before = _utc(token.not_before_utc)
        expires = _utc(token.expires_at_utc)
        issued = _utc(token.issued_at_utc)
        if not_before is None or expires is None or issued is None or not (issued <= not_before < expires):
            return self._decision(request, DecisionStatus.DENY, "INVALID_CAPABILITY_TIME_CLAIMS", evaluated_at, trusted_role, warnings)
        if now < not_before or now >= expires:
            return self._decision(request, DecisionStatus.DENY, "CAPABILITY_NOT_YET_VALID_OR_EXPIRED", evaluated_at, trusted_role, warnings)
        try:
            revoked = token.token_id in self.revoked_token_ids
        except Exception:
            return self._decision(request, DecisionStatus.NEEDS_REVIEW, "REVOCATION_LOOKUP_UNAVAILABLE", evaluated_at, trusted_role, warnings)
        if revoked:
            return self._decision(request, DecisionStatus.DENY, "CAPABILITY_REVOKED", evaluated_at, trusted_role, warnings)
        if request.policy_version != self.policy_version or token.policy_version != self.policy_version:
            return self._decision(request, DecisionStatus.NEEDS_REVIEW, "UNKNOWN_OR_MISMATCHED_POLICY_VERSION", evaluated_at, trusted_role, warnings)

        allowed_for_role = ROLE_ALLOWED_OPERATIONS.get(trusted_role, frozenset())
        if request.operation not in allowed_for_role:
            return self._decision(request, DecisionStatus.DENY, "ROLE_OPERATION_NOT_ALLOWED", evaluated_at, trusted_role, warnings)
        if request.operation not in token.operations:
            return self._decision(request, DecisionStatus.DENY, "OPERATION_NOT_IN_CAPABILITY", evaluated_at, trusted_role, warnings)

        resource_scope = (request.resource_type, request.resource_id, request.resource_revision)
        if resource_scope not in token.resource_scopes:
            return self._decision(request, DecisionStatus.DENY, "RESOURCE_SCOPE_MISMATCH", evaluated_at, trusted_role, warnings)
        if not set(request.source_ids).issubset(token.source_ids):
            return self._decision(request, DecisionStatus.DENY, "SOURCE_SCOPE_MISMATCH", evaluated_at, trusted_role, warnings)
        if not set(request.data_classes).issubset(token.data_classes):
            return self._decision(request, DecisionStatus.DENY, "DATA_CLASS_SCOPE_MISMATCH", evaluated_at, trusted_role, warnings)
        if request.destination not in token.destinations or request.purpose not in token.purposes:
            return self._decision(request, DecisionStatus.DENY, "DESTINATION_OR_PURPOSE_SCOPE_MISMATCH", evaluated_at, trusted_role, warnings)
        if request.retention_class not in token.retention_classes:
            return self._decision(request, DecisionStatus.DENY, "RETENTION_SCOPE_MISMATCH", evaluated_at, trusted_role, warnings)
        if request.external_processor is not None and request.external_processor not in token.external_processors:
            return self._decision(request, DecisionStatus.DENY, "EXTERNAL_PROCESSOR_SCOPE_MISMATCH", evaluated_at, trusted_role, warnings)

        resource = self.resource_policies.get(resource_scope)
        if resource is None:
            return self._decision(request, DecisionStatus.NEEDS_REVIEW, "RESOURCE_REVISION_NOT_REGISTERED", evaluated_at, trusted_role, warnings)
        if request.current_state is not None and resource.current_state != request.current_state:
            return self._decision(request, DecisionStatus.NEEDS_REVIEW, "STALE_RESOURCE_STATE", evaluated_at, trusted_role, warnings)
        if request.target_state is not None:
            if request.current_state is None or (request.current_state, request.target_state) not in resource.allowed_transitions:
                return self._decision(request, DecisionStatus.DENY, "ILLEGAL_STATE_TRANSITION", evaluated_at, trusted_role, warnings)

        for source_id in request.source_ids:
            for data_class in request.data_classes:
                source_policy = self.source_permissions.get((source_id, data_class))
                if source_policy is None:
                    return self._decision(request, DecisionStatus.NEEDS_REVIEW, "SOURCE_PERMISSION_NOT_REGISTERED", evaluated_at, trusted_role, warnings)
                if not source_policy.terms_approved or not source_policy.active:
                    return self._decision(request, DecisionStatus.NEEDS_REVIEW, "SOURCE_NOT_APPROVED_OR_ACTIVE", evaluated_at, trusted_role, warnings)
                if request.destination not in source_policy.allowed_destinations:
                    return self._decision(request, DecisionStatus.DENY, "SOURCE_DESTINATION_NOT_ALLOWED", evaluated_at, trusted_role, warnings)
                if request.purpose not in source_policy.allowed_purposes:
                    return self._decision(request, DecisionStatus.DENY, "SOURCE_PURPOSE_NOT_ALLOWED", evaluated_at, trusted_role, warnings)
                if request.retention_class not in source_policy.allowed_retention_classes:
                    return self._decision(request, DecisionStatus.NEEDS_REVIEW, "SOURCE_RETENTION_NOT_APPROVED", evaluated_at, trusted_role, warnings)
                if request.external_processor is not None and request.external_processor not in source_policy.allowed_external_processors:
                    return self._decision(request, DecisionStatus.NEEDS_REVIEW, "EXTERNAL_PROCESSOR_NOT_APPROVED", evaluated_at, trusted_role, warnings)

        if request.operation == "REVIEW":
            if resource.proposer_subject_id == request.subject_id or resource.owner_subject_id == request.subject_id:
                return self._decision(request, DecisionStatus.DENY, "SEPARATION_OF_DUTIES_VIOLATION", evaluated_at, trusted_role, warnings)
        if request.operation == "APPROVE":
            # The authenticated human approval UI is not connected in this POC.
            return self._decision(request, DecisionStatus.NEEDS_REVIEW, "HUMAN_APPROVAL_ADAPTER_NOT_PROVISIONED", evaluated_at, trusted_role, warnings)

        requires_approval = (
            request.operation == "APPROVE"
            or request.purpose in APPROVAL_REQUIRED_PURPOSES
            or (request.operation == "PERSIST" and request.resource_type in {"paper_portfolio", "paper_fill"})
        )
        if requires_approval:
            if not request.approval_reference:
                return self._decision(request, DecisionStatus.NEEDS_REVIEW, "APPROVAL_REFERENCE_REQUIRED", evaluated_at, trusted_role, warnings)
            grant = self.approval_grants.get(request.approval_reference)
            if grant is None:
                return self._decision(request, DecisionStatus.NEEDS_REVIEW, "APPROVAL_REFERENCE_NOT_VERIFIABLE", evaluated_at, trusted_role, warnings)
            grant_expiry = _utc(grant.expires_at_utc)
            if (
                not grant.approved
                or grant.approved_by_subject_id == request.subject_id
                or self.identity_roles.get(grant.approved_by_subject_id) != "human_owner"
                or grant.requestor_subject_id != request.subject_id
                or grant.operation != request.operation
                or grant.resource_type != request.resource_type
                or grant.resource_id != request.resource_id
                or grant.resource_revision != request.resource_revision
                or grant.purpose != request.purpose
                or grant.policy_version != self.policy_version
                or grant_expiry is None
                or now >= grant_expiry
            ):
                return self._decision(request, DecisionStatus.NEEDS_REVIEW, "APPROVAL_SCOPE_OR_EXPIRY_MISMATCH", evaluated_at, trusted_role, warnings)

        if request.operation == "PERSIST" and request.resource_type in {"paper_portfolio", "paper_fill"} and not self.paper_portfolio_active:
            return self._decision(request, DecisionStatus.DENY, "PAPER_PORTFOLIO_DISABLED", evaluated_at, trusted_role, warnings)

        return PolicyDecision(
            DecisionStatus.ALLOW, (), request.request_id, request.idempotency_key,
            self.policy_version, evaluated_at, request.payload_hash, trusted_role, warnings,
        )

    def _decision(
        self,
        request: PolicyRequest,
        status: DecisionStatus,
        reason: str,
        evaluated_at: str | None,
        trusted_role: str | None = None,
        warnings: tuple[str, ...] = (),
    ) -> PolicyDecision:
        return PolicyDecision(
            status, (reason,), request.request_id, request.idempotency_key,
            self.policy_version, evaluated_at, request.payload_hash, trusted_role, warnings,
        )


class PolicyEnforcer:
    """Audit-before-action boundary with idempotent replay protection."""

    def __init__(self, evaluator: PolicyEvaluator, audit_sink: InMemoryAuditSink) -> None:
        self.evaluator = evaluator
        self.audit_sink = audit_sink
        self._requests: dict[str, dict] = {}

    def authorize_and_execute(
        self,
        request: PolicyRequest,
        token: CapabilityToken | None,
        action: Callable[[str], object],
        *,
        commit_lookup: Callable[[str], bool] | None = None,
    ) -> PolicyDecision:
        payload_hash = request.payload_hash
        prior = self._requests.get(request.idempotency_key)
        if prior is not None:
            if prior["payload_hash"] != payload_hash:
                return self.evaluator._decision(request, DecisionStatus.DENY, "IDEMPOTENCY_KEY_COLLISION", prior["decision"].evaluated_at_utc)
            if prior["action_state"] == "COMMITTED":
                return replace(prior["decision"], duplicate=True)
            if prior["action_state"] == "UNCERTAIN":
                if commit_lookup is None:
                    return self.evaluator._decision(request, DecisionStatus.NEEDS_REVIEW, "COMMIT_STATUS_UNVERIFIED", prior["decision"].evaluated_at_utc)
                try:
                    if commit_lookup(request.idempotency_key):
                        prior["action_state"] = "COMMITTED"
                        return replace(prior["decision"], duplicate=True)
                except Exception:
                    return self.evaluator._decision(request, DecisionStatus.NEEDS_REVIEW, "COMMIT_LOOKUP_UNAVAILABLE", prior["decision"].evaluated_at_utc)
                # A verified non-commit allows the same idempotent operation to be retried.
        else:
            decision = self.evaluator.evaluate(request, token)
            prior = {
                "payload_hash": payload_hash,
                "decision": decision,
                "audit_written": False,
                "action_state": "NOT_STARTED",
            }
            self._requests[request.idempotency_key] = prior

        decision = prior["decision"]
        if decision.status != DecisionStatus.ALLOW:
            if not self._append_audit(request, decision):
                return replace(decision, warnings=decision.warnings + ("AUDIT_PERSISTENCE_FAILED",))
            prior["audit_written"] = True
            return decision

        if not prior["audit_written"]:
            if not self._append_audit(request, decision):
                return self.evaluator._decision(request, DecisionStatus.NEEDS_REVIEW, "AUDIT_PERSISTENCE_FAILED", decision.evaluated_at_utc, decision.trusted_role, decision.warnings)
            prior["audit_written"] = True

        try:
            action(request.idempotency_key)
            prior["action_state"] = "COMMITTED"
            return decision
        except Exception:
            prior["action_state"] = "UNCERTAIN"
            return self.evaluator._decision(request, DecisionStatus.NEEDS_REVIEW, "ACTION_OUTCOME_UNCERTAIN", decision.evaluated_at_utc, decision.trusted_role, decision.warnings)

    def _append_audit(self, request: PolicyRequest, decision: PolicyDecision) -> bool:
        event = PolicyAuditEvent(
            event_id=f"policy:{request.request_id}:{request.idempotency_key}",
            request_id=request.request_id,
            correlation_id=request.correlation_id,
            idempotency_key=request.idempotency_key,
            subject_id=request.subject_id,
            trusted_role=decision.trusted_role,
            operation=request.operation,
            resource_type=request.resource_type,
            resource_id=request.resource_id,
            resource_revision=request.resource_revision,
            source_ids=tuple(request.source_ids),
            data_classes=tuple(request.data_classes),
            destination=request.destination,
            purpose=request.purpose,
            retention_class=request.retention_class,
            external_processor=request.external_processor,
            capability_token_id=request.capability_token_id,
            approval_reference=request.approval_reference,
            policy_version=decision.policy_version,
            decision=decision.status.value,
            reason_codes=decision.reason_codes,
            evaluated_at_utc=decision.evaluated_at_utc,
            payload_hash=decision.payload_hash,
        )
        return self.audit_sink.append(event)
