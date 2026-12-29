"""Runtime-neutral agent-to-agent task handoff contract v0.1.0."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Mapping


REQUIRED_SECTIONS = (
    "request", "scope", "inputs", "findings", "evidence",
    "quality", "identity", "conclusion", "next_action", "audit",
)

REQUIRED_FIELDS = {
    "request": ("task_id", "requesting_agent", "intended_consumer", "required_output"),
    "scope": ("market", "universe", "time_window", "instrument_types", "exclusions"),
    "inputs": ("record_ids", "source_refs", "data_cutoff", "versions"),
    "findings": ("facts", "interpretations", "hypotheses", "unknowns"),
    "evidence": ("items",),
    "quality": ("status", "freshness", "completeness", "unresolved_conflicts"),
    "identity": ("canonical_entity_refs", "confidence_states"),
    "conclusion": ("result", "confidence_method", "limitations", "alternatives_considered"),
    "next_action": ("target", "reason"),
    "audit": ("producer_id", "producer_version", "run_id", "created_at_utc", "completed_at_utc", "lineage_refs"),
}

QUALITY_STATES = frozenset({
    "VALID", "VALID_WITH_WARNING", "INCOMPLETE", "UNVERIFIABLE", "STALE", "CONFLICTED"
})


@dataclass(frozen=True)
class HandoffValidation:
    ok: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class TaskEnvelope:
    schema_version: str
    request: Mapping[str, object]
    scope: Mapping[str, object]
    inputs: Mapping[str, object]
    findings: Mapping[str, object]
    evidence: Mapping[str, object]
    quality: Mapping[str, object]
    identity: Mapping[str, object]
    conclusion: Mapping[str, object]
    next_action: Mapping[str, object]
    audit: Mapping[str, object]

    def as_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "request": dict(self.request),
            "scope": dict(self.scope),
            "inputs": dict(self.inputs),
            "findings": dict(self.findings),
            "evidence": dict(self.evidence),
            "quality": dict(self.quality),
            "identity": dict(self.identity),
            "conclusion": dict(self.conclusion),
            "next_action": dict(self.next_action),
            "audit": dict(self.audit),
        }


def _aware_utc(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def validate_handoff(envelope: TaskEnvelope | Mapping[str, object]) -> HandoffValidation:
    """Validate required structure and temporal/evidence semantics.

    Unknown optional fields are preserved and not rejected. Missing required
    fields, unresolved identity, or incomplete provenance are not upgraded to
    success by this validator.
    """
    data = envelope.as_dict() if isinstance(envelope, TaskEnvelope) else dict(envelope)
    errors: list[str] = []
    warnings: list[str] = []

    if data.get("schema_version") != "a2a-task-handoff-v0.1.0":
        errors.append("UNKNOWN_HANDOFF_SCHEMA_VERSION")

    for section in REQUIRED_SECTIONS:
        value = data.get(section)
        if not isinstance(value, Mapping):
            errors.append(f"MISSING_OR_INVALID_SECTION:{section}")
            continue
        for field in REQUIRED_FIELDS[section]:
            if field not in value:
                errors.append(f"MISSING_REQUIRED_FIELD:{section}.{field}")

    if errors:
        return HandoffValidation(False, tuple(errors), tuple(warnings))

    request = data["request"]
    scope = data["scope"]
    inputs = data["inputs"]
    findings = data["findings"]
    evidence = data["evidence"]
    quality = data["quality"]
    identity = data["identity"]
    conclusion = data["conclusion"]
    next_action = data["next_action"]
    audit = data["audit"]

    for section, fields in (("request", ("task_id", "requesting_agent", "intended_consumer", "required_output")),
                            ("audit", ("producer_id", "producer_version", "run_id"))):
        for field in fields:
            if not isinstance(data[section][field], str) or not data[section][field].strip():
                errors.append(f"EMPTY_REQUIRED_VALUE:{section}.{field}")

    if not isinstance(inputs["data_cutoff"], str) or not _aware_utc(inputs["data_cutoff"]):
        errors.append("INVALID_DATA_CUTOFF_UTC")
    if not isinstance(audit["created_at_utc"], str) or not _aware_utc(audit["created_at_utc"]):
        errors.append("INVALID_CREATED_AT_UTC")
    if not isinstance(audit["completed_at_utc"], str) or not _aware_utc(audit["completed_at_utc"]):
        errors.append("INVALID_COMPLETED_AT_UTC")

    if not isinstance(inputs["versions"], Mapping) or not inputs["versions"]:
        errors.append("MISSING_VERSION_BINDINGS")
    if not isinstance(inputs["record_ids"], (list, tuple)) or not isinstance(inputs["source_refs"], (list, tuple)):
        errors.append("INVALID_INPUT_REFERENCES")
    if not isinstance(audit["lineage_refs"], (list, tuple)):
        errors.append("INVALID_LINEAGE_REFERENCES")

    time_window = scope["time_window"]
    if not isinstance(time_window, Mapping):
        errors.append("INVALID_TIME_WINDOW")
    elif "as_of_utc" in time_window:
        if not _aware_utc(time_window["as_of_utc"]):
            errors.append("INVALID_TIME_WINDOW_AS_OF")
    elif not (_aware_utc(time_window.get("start_utc")) and _aware_utc(time_window.get("end_utc"))):
        errors.append("INVALID_TIME_WINDOW_BOUNDS")

    for field in ("facts", "interpretations", "hypotheses", "unknowns"):
        if not isinstance(findings[field], (list, tuple)):
            errors.append(f"INVALID_FINDINGS_LIST:{field}")
    if not isinstance(evidence["items"], (list, tuple)):
        errors.append("INVALID_EVIDENCE_ITEMS")
    else:
        for index, item in enumerate(evidence["items"]):
            if not isinstance(item, Mapping):
                errors.append(f"INVALID_EVIDENCE_ITEM:{index}")
                continue
            for field in ("source_ref", "source_authority", "corroboration_state", "claim_refs"):
                if field not in item:
                    errors.append(f"MISSING_EVIDENCE_FIELD:{index}.{field}")

    if quality["status"] not in QUALITY_STATES:
        errors.append("UNKNOWN_QUALITY_STATUS")
    if not isinstance(quality["unresolved_conflicts"], (list, tuple)):
        errors.append("INVALID_UNRESOLVED_CONFLICTS")
    if not isinstance(identity["canonical_entity_refs"], (list, tuple)) or not isinstance(identity["confidence_states"], (list, tuple)):
        errors.append("INVALID_IDENTITY_SECTION")
    if identity["confidence_states"] and any(
        not isinstance(x, Mapping) or x.get("state") not in {"HIGH", "MEDIUM", "LOW", "UNRESOLVED"}
        for x in identity["confidence_states"]
    ):
        errors.append("INVALID_IDENTITY_CONFIDENCE_STATE")

    if not isinstance(conclusion["result"], str) or not conclusion["result"].strip():
        errors.append("MISSING_CONCLUSION_RESULT")
    if not isinstance(conclusion["confidence_method"], str) or not conclusion["confidence_method"].strip():
        errors.append("MISSING_CONFIDENCE_METHOD")
    if not isinstance(conclusion["limitations"], (list, tuple)) or not isinstance(conclusion["alternatives_considered"], (list, tuple)):
        errors.append("INVALID_CONCLUSION_LIMITATIONS")

    target = next_action["target"]
    if not isinstance(target, str) or not target.strip():
        errors.append("INVALID_NEXT_ACTION_TARGET")
    if target == "NO_ACTION" and not isinstance(next_action["reason"], str):
        errors.append("NO_ACTION_REQUIRES_REASON")

    if quality["status"] in {"INCOMPLETE", "UNVERIFIABLE", "STALE", "CONFLICTED"}:
        warnings.append("QUALITY_STATUS_BLOCKS_AUTOMATIC_PROMOTION")
    if quality["unresolved_conflicts"]:
        warnings.append("UNRESOLVED_CONFLICTS_PRESENT")
    if any(isinstance(x, Mapping) and x.get("state") == "UNRESOLVED" for x in identity["confidence_states"]):
        warnings.append("UNRESOLVED_IDENTITY_PRESENT")
    if not evidence["items"] and inputs["source_refs"]:
        warnings.append("SOURCE_REFERENCES_WITHOUT_EVIDENCE_ITEMS")

    return HandoffValidation(not errors, tuple(errors), tuple(warnings))
