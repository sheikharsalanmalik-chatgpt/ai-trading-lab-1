"""Controlled task intake. No arbitrary tool, shell, network, or model execution."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from uuid import uuid4
from .policy import Action,AuthorizationPolicy
from .workflow import WorkflowLedger
class TaskState(str,Enum):
    ACCEPTED="ACCEPTED"; BLOCKED="BLOCKED"
@dataclass(frozen=True)
class Task:
    task_id:str; run_id:str; engine_id:str; operation:str; state:TaskState; idempotency_key:str
class ControlledRuntime:
    def __init__(self,ledger:WorkflowLedger,policy:AuthorizationPolicy): self.ledger=ledger; self.policy=policy
    def submit(self,*,run_id:str,engine_id:str,operation:str,idempotency_key:str,action:Action=Action.RESEARCH)->Task:
        if not all((run_id,engine_id,operation,idempotency_key)): raise ValueError("task identity fields required")
        self.ledger.get_run(run_id); task_id=str(uuid4()); decision=self.policy.authorize(action)
        state=TaskState.ACCEPTED if decision.allowed else TaskState.BLOCKED
        self.ledger.append_event(run_id,"task.submitted",{"task_id":task_id,"engine_id":engine_id,"operation":operation,"state":state.value,"reason":decision.reason},idempotency_key=idempotency_key)
        return Task(task_id,run_id,engine_id,operation,state,idempotency_key)
