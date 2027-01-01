"""Data-class-aware quality and freshness evaluation. Evaluation only; never repairs evidence."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum

class QualityStatus(str, Enum):
    PASS="PASS"
    FAIL="FAIL"
    NOT_EVALUABLE="NOT_EVALUABLE"
    QUARANTINED="QUARANTINED"

@dataclass(frozen=True)
class FreshnessProfile:
    profile_id: str
    data_class: str
    max_age_seconds: int
    future_clock_skew_seconds: int = 60
    required_anchor: str = "observation"
    max_retrieval_age_seconds: int | None = None
    def __post_init__(self):
        if not self.profile_id or not self.data_class: raise ValueError("profile_id and data_class required")
        if self.max_age_seconds <= 0 or self.future_clock_skew_seconds < 0: raise ValueError("invalid freshness bounds")
        if self.max_retrieval_age_seconds is not None and self.max_retrieval_age_seconds <= 0: raise ValueError("max_retrieval_age_seconds must be positive")
        if self.required_anchor not in ("observation","publication","period_end"): raise ValueError("unsupported freshness anchor")

@dataclass(frozen=True)
class QualityEvidence:
    evidence_id: str
    data_class: str
    observed_at_utc: str | None
    retrieved_at_utc: str | None
    source_id: str | None
    provenance_ref: str | None
    value_present: bool = True
    structurally_valid: bool = True
    conflicting: bool = False
    quarantined: bool = False
    publication_at_utc: str | None = None
    period_end_at_utc: str | None = None

@dataclass(frozen=True)
class QualityResult:
    status: QualityStatus
    reasons: tuple[str,...]
    age_seconds: float | None
    anchor_used: str | None

def _parse(value: str | None) -> datetime | None:
    if not value: return None
    try: dt=datetime.fromisoformat(value.replace("Z","+00:00"))
    except (ValueError, AttributeError): return None
    if dt.tzinfo is None or dt.utcoffset() is None: return None
    return dt.astimezone(timezone.utc)

def evaluate_quality(evidence: QualityEvidence, profile: FreshnessProfile, *, evaluated_at_utc: str) -> QualityResult:
    if evidence.quarantined: return QualityResult(QualityStatus.QUARANTINED,("evidence_quarantined",),None,None)
    failures=[]
    if not evidence.evidence_id: failures.append("evidence_identity_missing")
    if evidence.data_class != profile.data_class: failures.append("data_class_profile_mismatch")
    if not evidence.structurally_valid: failures.append("structural_validation_failed")
    if evidence.conflicting: failures.append("conflicting_evidence")
    if failures: return QualityResult(QualityStatus.FAIL,tuple(failures),None,profile.required_anchor)
    missing=[]
    if not evidence.value_present: missing.append("value_missing")
    if not evidence.source_id: missing.append("source_identity_missing")
    if not evidence.provenance_ref: missing.append("provenance_missing")
    anchor_field={"observation":"observed_at_utc","publication":"publication_at_utc","period_end":"period_end_at_utc"}[profile.required_anchor]
    anchor=_parse(getattr(evidence,anchor_field))
    evaluated=_parse(evaluated_at_utc)
    retrieved=_parse(evidence.retrieved_at_utc)
    if evaluated is None: missing.append("evaluation_timestamp_missing_or_invalid")
    if retrieved is None: missing.append("retrieval_timestamp_missing_or_invalid")
    if anchor is None: missing.append("required_freshness_anchor_missing_or_invalid")
    if missing: return QualityResult(QualityStatus.NOT_EVALUABLE,tuple(missing),None,profile.required_anchor)
    age=(evaluated-anchor).total_seconds()
    retrieval_age=(evaluated-retrieved).total_seconds()
    reasons=[]
    if age < -profile.future_clock_skew_seconds: reasons.append("anchor_in_future")
    if retrieval_age < -profile.future_clock_skew_seconds: reasons.append("retrieval_timestamp_in_future")
    if age > profile.max_age_seconds: reasons.append("stale")
    if profile.max_retrieval_age_seconds is not None and retrieval_age > profile.max_retrieval_age_seconds: reasons.append("retrieval_record_stale")
    return QualityResult(QualityStatus.FAIL if reasons else QualityStatus.PASS,tuple(reasons),age,profile.required_anchor)
