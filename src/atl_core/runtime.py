"""Controlled in-process worker runtime for explicitly registered research/simulation handlers."""
from __future__ import annotations
from dataclasses import dataclass
from enum import Enum
import json
from typing import Callable
from uuid import NAMESPACE_URL, uuid5
from .contracts import canonical_json
from .policy import ActionClass,AuthorizationPolicy
from .workflow import WorkflowLedger

class TaskState(str,Enum):
    ACCEPTED="ACCEPTED"
    BLOCKED="BLOCKED"
    COMPLETED="COMPLETED"
    FAILED="FAILED"
    RECOVERY_REQUIRED="RECOVERY_REQUIRED"

@dataclass(frozen=True)
class Task:
    task_id:str
    run_id:str
    engine_id:str
    operation:str
    state:TaskState
    idempotency_key:str
    action:ActionClass

@dataclass(frozen=True)
class WorkerRegistration:
    engine_id:str
    operation:str
    action:ActionClass
    handler:Callable[[dict,str],dict]

@dataclass(frozen=True)
class PreparedTask:
    task: Task
    worker: WorkerRegistration
    payload: dict


class WorkerRegistry:
    """Only explicitly registered in-process handlers are callable."""
    def __init__(self): self._handlers={}
    def register(self,worker:WorkerRegistration)->None:
        if not worker.engine_id or not worker.operation or not callable(worker.handler):
            raise ValueError("worker identity and callable handler required")
        if worker.action not in (ActionClass.RESEARCH,ActionClass.SIMULATION):
            raise PermissionError("only research and simulation workers may be registered")
        key=(worker.engine_id,worker.operation)
        if key in self._handlers: raise ValueError("worker operation already registered")
        self._handlers[key]=worker
    def get(self,engine_id:str,operation:str)->WorkerRegistration:
        if (engine_id,operation) not in self._handlers: raise KeyError("no registered worker for operation")
        return self._handlers[(engine_id,operation)]

class ControlledRuntime:
    """Durable task intake and local worker execution; never dispatches external tools."""
    def __init__(self,ledger:WorkflowLedger,policy:AuthorizationPolicy,workers:WorkerRegistry|None=None):
        self.ledger=ledger; self.policy=policy; self.workers=workers or WorkerRegistry()
    def submit(self,*,run_id:str,engine_id:str,operation:str,idempotency_key:str,action:ActionClass=ActionClass.RESEARCH)->Task:
        if not all((run_id,engine_id,operation,idempotency_key)): raise ValueError("task identity fields required")
        self.ledger.get_run(run_id)
        task_id=str(uuid5(NAMESPACE_URL,run_id+":"+idempotency_key))
        decision=self.policy.authorize(action)
        state=TaskState.ACCEPTED if decision.allowed else TaskState.BLOCKED
        self.ledger.append_event(run_id,"task.submitted",{"task_id":task_id,"engine_id":engine_id,"operation":operation,"action":action.value,"state":state.value,"reason":decision.reason_code},idempotency_key=idempotency_key)
        return Task(task_id,run_id,engine_id,operation,state,idempotency_key,action)
    def _validate_submitted_task(self, task: Task) -> None:
        if not isinstance(task, Task):
            raise TypeError("runtime accepts only Task records")
        if not isinstance(task.action, ActionClass) or not isinstance(task.state, TaskState):
            raise PermissionError("task action and state must use declared enums")
        if not all(isinstance(value, str) and value for value in
                   (task.task_id, task.run_id, task.engine_id, task.operation, task.idempotency_key)):
            raise PermissionError("task identity fields are invalid")
        expected_task_id=str(uuid5(NAMESPACE_URL,task.run_id+":"+task.idempotency_key))
        if task.task_id != expected_task_id:
            raise PermissionError("task identity does not match its idempotency key")
        try:
            self.ledger.get_run(task.run_id)
        except KeyError as exc:
            raise PermissionError("task run does not exist") from exc
        submitted=None
        for event in self.ledger.events(task.run_id):
            if event["event_type"] != "task.submitted":
                continue
            event_payload=json.loads(event["payload_json"])
            if event_payload.get("task_id")==task.task_id:
                submitted=(event,event_payload)
                break
        if submitted is None:
            raise PermissionError("task has no durable submission record")
        event,event_payload=submitted
        if (
            event["idempotency_key"] != task.idempotency_key
            or event_payload.get("engine_id") != task.engine_id
            or event_payload.get("operation") != task.operation
            or event_payload.get("action") != task.action.value
            or event_payload.get("state") != task.state.value
        ):
            raise PermissionError("task object does not match its durable submission record")

    def prepare(self, task: Task, payload: dict) -> PreparedTask:
        self._validate_submitted_task(task)
        if task.state is not TaskState.ACCEPTED:
            raise PermissionError("only accepted tasks may execute")
        if task.action not in (ActionClass.RESEARCH, ActionClass.SIMULATION):
            raise PermissionError("external reads, writes and execution are not executable")
        worker=self.workers.get(task.engine_id,task.operation)
        if worker.action is not task.action:
            raise PermissionError("worker action does not match task authorization")
        canonical_json(payload)
        events=self.ledger.events(task.run_id)
        completed=next((e for e in reversed(events)
            if e["event_type"]=="task.completed"
            and json.loads(e["payload_json"]).get("task_id")==task.task_id),None)
        if completed is not None:
            raise RuntimeError("task is already completed")
        started=next((e for e in reversed(events)
            if e["event_type"]=="task.started"
            and json.loads(e["payload_json"]).get("task_id")==task.task_id),None)
        if started is not None:
            self.record_recovery_required(task, "worker_started_without_terminal_record; automatic replay withheld")
            raise RuntimeError("task requires operator recovery; worker was not replayed")
        self.ledger.append_event(task.run_id,"task.started",
            {"task_id":task.task_id,"engine_id":task.engine_id,"operation":task.operation},
            idempotency_key=task.idempotency_key+":started")
        return PreparedTask(task,worker,payload)

    def invoke_prepared(self, prepared: PreparedTask) -> dict:
        result=prepared.worker.handler(prepared.payload,prepared.task.idempotency_key)
        if not isinstance(result,dict):
            raise ValueError("worker must return a JSON object")
        canonical_json(result)
        return result

    def record_completed(self, prepared: PreparedTask, result: dict) -> None:
        if not isinstance(result,dict):
            raise ValueError("worker result must be a JSON object")
        canonical_json(result)
        task=prepared.task
        self.ledger.append_event(task.run_id,"task.completed",
            {"task_id":task.task_id,"result":result},
            idempotency_key=task.idempotency_key+":completed")

    def record_failed(self, task: Task, error: Exception) -> None:
        self.ledger.append_event(task.run_id,"task.failed",
            {"task_id":task.task_id,"error_type":type(error).__name__,"message":str(error)},
            idempotency_key=task.idempotency_key+":failed")

    def record_recovery_required(self, task: Task, reason: str) -> None:
        self.ledger.append_event(task.run_id,"task.recovery_required",
            {"task_id":task.task_id,"reason":reason},
            idempotency_key=task.idempotency_key+":recovery-required")

    def record_cancelled(self, task: Task, reason: str) -> None:
        self.ledger.append_event(task.run_id,"task.cancelled",
            {"task_id":task.task_id,"reason":reason},
            idempotency_key=task.idempotency_key+":cancelled")

    def execute(self,task:Task,payload:dict)->dict:
        self._validate_submitted_task(task)
        events=self.ledger.events(task.run_id)
        completed=next((e for e in reversed(events)
            if e["event_type"]=="task.completed"
            and json.loads(e["payload_json"]).get("task_id")==task.task_id),None)
        if completed is not None:
            return json.loads(completed["payload_json"])["result"]
        prepared=self.prepare(task,payload)
        try:
            result=self.invoke_prepared(prepared)
        except Exception as exc:
            self.record_failed(task,exc)
            raise
        self.record_completed(prepared,result)
        return result
