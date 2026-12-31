"""Allowlisted engine adapter boundary using common handoff envelopes."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Protocol
from .contracts import HandoffEnvelope
class EngineAdapter(Protocol):
    engine_id:str
    adapter_version:str
    def export_records(self,*,since_utc:str|None=None)->list[HandoffEnvelope]: ...
@dataclass(frozen=True)
class AdapterRegistration:
    engine_id:str; adapter_version:str; enabled:bool=False; permitted_record_types:tuple[str,...]=()
    def __post_init__(self):
        if not self.engine_id or not self.adapter_version: raise ValueError("engine and adapter version required")
        if self.enabled and not self.permitted_record_types: raise ValueError("enabled adapter needs explicit allowlist")
class AdapterGateway:
    def __init__(self): self._registrations={}
    def register(self,registration:AdapterRegistration)->None:
        if registration.engine_id in self._registrations: raise ValueError("adapter already registered")
        self._registrations[registration.engine_id]=registration
    def accept(self,envelope:HandoffEnvelope)->HandoffEnvelope:
        item=self._registrations.get(envelope.source_engine)
        if item is None or not item.enabled: raise PermissionError("adapter not enabled")
        if envelope.record_type not in item.permitted_record_types: raise PermissionError("record type not allowlisted")
        return envelope
