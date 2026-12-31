"""Controlled task intake. No arbitrary tool, shell, network, or model execution."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
from uuid import NAMESPACE_URL, uuid5
from .policy import ActionClass,AuthorizationPolicy
from .workflow import WorkflowLedger
class TaskState(str,Enum):
    ACCEPTED="ACCEPTED"; BLOCKED="BLOCKED"
@dataclass(frozen=True)
class Task:
    task_id:str; run_id:str; engine_id:str; operation:str; state:TaskState; idempotency_key:str
class ControlledRuntime:
    def __init__(self,ledger:WorkflowLedger,policy:AuthorizationPolicy): self.ledger=ledger; self.policy=policy
    def submit(self,*,run_id:str,engine_id:str,operation:str,idempotency_key:str,action:ActionClass=ActionClass.RESEARCH)->Task:
        if not all((run_id,engine_id,operation,idempotency_key)): raise ValueError("task identity fields required")
        self.ledger.get_run(run_id)
        task_id=str(uuid5(NAMESPACE_URL,run_id+":"+idempotency_key))
        decision=self.policy.authorize(action)
        state=TaskState.ACCEPTED if decision.allowed else TaskState.BLOCKED
        self.ledger.append_event(run_id,"task.submitted",{"task_id":task_id,"engine_id":engine_id,"operation":operation,"action":action.value,"state":state.value,"reason":decision.reason_code},idempotency_key=idempotency_key)
        return Task(task_id,run_id,engine_id,operation,state,idempotency_key)
