"""Allowlisted adapters for existing intelligence and validation engines."""
from __future__ import annotations
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
from typing import Protocol, Sequence
from .contracts import HandoffEnvelope
from atl_replay.ledger import ReplayEvent, validate_event

class EngineAdapter(Protocol):
    engine_id:str
    adapter_version:str
    def export_records(self,*,since_utc:str|None=None)->list[HandoffEnvelope]: ...

@dataclass(frozen=True)
class AdapterRegistration:
    engine_id:str
    adapter_version:str
    enabled:bool=False
    permitted_record_types:tuple[str,...]=()
    def __post_init__(self):
        if not self.engine_id or not self.adapter_version: raise ValueError("engine and adapter version required")
        if self.enabled and not self.permitted_record_types: raise ValueError("enabled adapter needs explicit allowlist")

class AdapterGateway:
    def __init__(self,approval_store=None):
        self._registrations={}; self._approval_store=approval_store
    def register(self,registration:AdapterRegistration,*,now_utc:str)->None:
        if registration.engine_id in self._registrations: raise ValueError("adapter already registered")
        if registration.enabled:
            if self._approval_store is None: raise PermissionError("durable approval store required to enable adapter")
            scope=f"{registration.adapter_version}|{','.join(sorted(registration.permitted_record_types))}"
            if not self._approval_store.permits(subject_id=registration.engine_id,action="enable_adapter",scope=scope,now_utc=now_utc):
                raise PermissionError("adapter enablement approval missing, expired, or revoked")
        self._registrations[registration.engine_id]=registration
    def accept(self,envelope:HandoffEnvelope)->HandoffEnvelope:
        if not isinstance(envelope,HandoffEnvelope): raise TypeError("gateway accepts only validated HandoffEnvelope records")
        item=self._registrations.get(envelope.source_engine)
        if item is None or not item.enabled: raise PermissionError("adapter not enabled")
        if envelope.record_type not in item.permitted_record_types: raise PermissionError("record type not allowlisted")
        return envelope

def _utc_ms(timestamp_ms:int)->str:
    return datetime.fromtimestamp(timestamp_ms/1000,tz=timezone.utc).isoformat().replace("+00:00","Z")

class ReplayV02Adapter:
    """Read-only bridge from the existing Stage 5 event ledger to Lab Core envelopes."""
    engine_id="atl_replay"
    adapter_version="0.1.0"
    def __init__(self,events:Sequence[ReplayEvent],*,run_id:str,exported_at_utc:str):
        if not run_id: raise ValueError("run_id required")
        parsed=datetime.fromisoformat(exported_at_utc.replace("Z","+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset()!=timezone.utc.utcoffset(parsed):
            raise ValueError("exported_at_utc must be explicit UTC")
        self._events=tuple(events); self._run_id=run_id; self._exported_at=exported_at_utc
        for event in self._events: validate_event(event)
    def export_records(self,*,since_utc:str|None=None)->list[HandoffEnvelope]:
        since=None
        if since_utc is not None:
            since=datetime.fromisoformat(since_utc.replace("Z","+00:00"))
            if since.tzinfo is None: raise ValueError("since_utc must be timezone-aware")
        output=[]
        for event in self._events:
            observed=_utc_ms(event.signal_time_ms)
            if since is not None and datetime.fromisoformat(observed.replace("Z","+00:00")) < since: continue
            identity="|".join((event.replay_version,event.family,event.symbol,str(event.signal_time_ms),str(event.horizon_hours),str(event.slippage_bps_per_side),event.dataset_hash))
            event_id=hashlib.sha256(identity.encode()).hexdigest()
            output.append(HandoffEnvelope(
                event_id=event_id,run_id=self._run_id,source_engine=self.engine_id,
                record_type="replay_event",created_at_utc=self._exported_at,
                observed_at_utc=observed,schema_version="1.0",status=event.status,
                payload=asdict(event),timeframe_or_horizon=f"{event.horizon_hours}h",
                source_snapshot_id=event.dataset_hash,rule_version=event.replay_version,
                evidence_refs=(event.dataset_hash,),lineage_refs=(f"replay-ledger:{event.dataset_hash}",),
                deduplication_key=identity))
        return output
