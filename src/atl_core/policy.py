"""Fail-closed action authorization defaults for the research-only Lab phase."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum

class ActionClass(str, Enum):
    RESEARCH = "RESEARCH"
    SIMULATION = "SIMULATION"
    EXTERNAL_READ = "EXTERNAL_READ"
    EXTERNAL_WRITE = "EXTERNAL_WRITE"
    EXECUTION = "EXECUTION"

@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    action: ActionClass
    reason_code: str
    explanation: str

@dataclass(frozen=True)
class AuthorizationPolicy:
    allow_research: bool = True
    allow_simulation: bool = True
    allow_external_read: bool = False

    def authorize(self, action: ActionClass, *, source_approved_for_use: bool = False,
                  human_approval: bool = False) -> PolicyDecision:
        if action is ActionClass.RESEARCH and self.allow_research:
            return PolicyDecision(True, action, "RESEARCH_ALLOWED", "Research-only processing is permitted.")
        if action is ActionClass.SIMULATION and self.allow_simulation:
            return PolicyDecision(True, action, "SIMULATION_ALLOWED", "Simulation is permitted; this is not paper-account activation.")
        if action is ActionClass.EXTERNAL_READ:
            if self.allow_external_read and source_approved_for_use:
                return PolicyDecision(True, action, "APPROVED_SOURCE_READ", "Read access is allowed for an approved source and use.")
            return PolicyDecision(False, action, "SOURCE_APPROVAL_REQUIRED", "External reads require an explicitly approved source and permitted use.")
        if action is ActionClass.EXTERNAL_WRITE:
            return PolicyDecision(False, action, "EXTERNAL_WRITE_DISABLED", "External writes are disabled in this phase.")
        if action is ActionClass.EXECUTION:
            return PolicyDecision(False, action, "EXECUTION_DISABLED", "Trading execution is disabled; human approval cannot override this policy version.")
        return PolicyDecision(False, action, "ACTION_NOT_ALLOWED", "The requested action is not allowed by this policy.")
