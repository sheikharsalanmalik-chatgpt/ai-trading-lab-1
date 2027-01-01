"""Controlled in-process worker runtime with durable inputs and explicit replay safety."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import json
from typing import Callable
from uuid import NAMESPACE_URL, uuid5

from .contracts import canonical_json
from .policy import ActionClass, AuthorizationPolicy
from .workflow import WorkflowLedger


MAX_TASK_INPUT_BYTES = 256 * 1024
MAX_TASK_RESULT_BYTES = 1024 * 1024


class TaskState(str, Enum):
    ACCEPTED = "ACCEPTED"
    BLOCKED = "BLOCKED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"


@dataclass(frozen=True)
class Task:
    task_id: str
    run_id: str
    engine_id: str
    operation: str
    state: TaskState
    idempotency_key: str
    action: ActionClass
    input_payload: dict = field(default_factory=dict)


@dataclass(frozen=True)
class WorkerRegistration:
    engine_id: str
    operation: str
    action: ActionClass
    handler: Callable[[dict, str], dict]
    replay_safe: bool = False


@dataclass(frozen=True)
class PreparedTask:
    task: Task
    worker: WorkerRegistration
    payload: dict
    attempt: int = 1


class WorkerRegistry:
    """Only explicitly registered in-process handlers are callable."""

    def __init__(self):
        self._handlers = {}

    def register(self, worker: WorkerRegistration) -> None:
        if not worker.engine_id or not worker.operation or not callable(worker.handler):
            raise ValueError("worker identity and callable handler required")
        if worker.action not in (ActionClass.RESEARCH, ActionClass.SIMULATION):
            raise PermissionError("only research and simulation workers may be registered")
        if not isinstance(worker.replay_safe, bool):
            raise ValueError("replay_safe must be an explicit boolean")
        key = (worker.engine_id, worker.operation)
        if key in self._handlers:
            raise ValueError("worker operation already registered")
        self._handlers[key] = worker

    def get(self, engine_id: str, operation: str) -> WorkerRegistration:
        if (engine_id, operation) not in self._handlers:
            raise KeyError("no registered worker for operation")
        return self._handlers[(engine_id, operation)]


class ControlledRuntime:
    """Durable task intake and local worker execution; never dispatches external tools."""

    def __init__(
        self,
        ledger: WorkflowLedger,
        policy: AuthorizationPolicy,
        workers: WorkerRegistry | None = None,
    ):
        self.ledger = ledger
        self.policy = policy
        self.workers = workers or WorkerRegistry()

    def submit(
        self,
        *,
        run_id: str,
        engine_id: str,
        operation: str,
        idempotency_key: str,
        action: ActionClass = ActionClass.RESEARCH,
        input_payload: dict | None = None,
        workflow_step_id: str | None = None,
    ) -> Task:
        if not all((run_id, engine_id, operation, idempotency_key)):
            raise ValueError("task identity fields required")
        payload = {} if input_payload is None else input_payload
        if not isinstance(payload, dict):
            raise ValueError("input_payload must be a JSON object")
        if workflow_step_id is not None and (not isinstance(workflow_step_id, str) or not workflow_step_id.strip()):
            raise ValueError("workflow_step_id must be a non-empty string when supplied")
        if len(canonical_json(payload).encode("utf-8")) > MAX_TASK_INPUT_BYTES:
            raise ValueError("task input payload exceeds the 256 KiB limit; store evidence references, not raw datasets")
        self.ledger.get_run(run_id)
        task_id = str(uuid5(NAMESPACE_URL, run_id + ":" + idempotency_key))
        decision = self.policy.authorize(action)
        state = TaskState.ACCEPTED if decision.allowed else TaskState.BLOCKED
        self.ledger.append_event(
            run_id,
            "task.submitted",
            {
                "task_id": task_id,
                "engine_id": engine_id,
                "operation": operation,
                "action": action.value,
                "state": state.value,
                "reason": decision.reason_code,
                "workflow_step_id": workflow_step_id,
                "input_payload": payload,
            },
            idempotency_key=idempotency_key,
        )
        return Task(task_id, run_id, engine_id, operation, state, idempotency_key, action, payload)

    def _task_events(self, task: Task) -> list[dict]:
        matches = []
        for event in self.ledger.events(task.run_id):
            payload = json.loads(event["payload_json"])
            if payload.get("task_id") == task.task_id:
                matches.append((event, payload))
        return matches

    def _validate_submitted_task(self, task: Task) -> dict:
        if not isinstance(task, Task):
            raise TypeError("runtime accepts only Task records")
        if not isinstance(task.action, ActionClass) or not isinstance(task.state, TaskState):
            raise PermissionError("task action and state must use declared enums")
        if not all(isinstance(value, str) and value for value in
                   (task.task_id, task.run_id, task.engine_id, task.operation, task.idempotency_key)):
            raise PermissionError("task identity fields are invalid")
        expected_task_id = str(uuid5(NAMESPACE_URL, task.run_id + ":" + task.idempotency_key))
        if task.task_id != expected_task_id:
            raise PermissionError("task identity does not match its idempotency key")
        if not isinstance(task.input_payload, dict):
            raise PermissionError("task input payload must be an object")
        try:
            self.ledger.get_run(task.run_id)
        except KeyError as exc:
            raise PermissionError("task run does not exist") from exc
        submitted = None
        for event, event_payload in self._task_events(task):
            if event["event_type"] == "task.submitted":
                submitted = (event, event_payload)
                break
        if submitted is None:
            raise PermissionError("task has no durable submission record")
        event, event_payload = submitted
        if (
            event["idempotency_key"] != task.idempotency_key
            or event_payload.get("engine_id") != task.engine_id
            or event_payload.get("operation") != task.operation
            or event_payload.get("action") != task.action.value
            or event_payload.get("state") != task.state.value
            or canonical_json(event_payload.get("input_payload", {})) != canonical_json(task.input_payload)
        ):
            raise PermissionError("task object does not match its durable submission record")
        return event_payload

    def prepare(
        self,
        task: Task,
        payload: dict,
        *,
        allow_replay: bool = False,
        recovery_decision_id: str | None = None,
    ) -> PreparedTask:
        self._validate_submitted_task(task)
        if task.state is not TaskState.ACCEPTED:
            raise PermissionError("only accepted tasks may execute")
        if task.action not in (ActionClass.RESEARCH, ActionClass.SIMULATION):
            raise PermissionError("external reads, writes and execution are not executable")
        if not isinstance(payload, dict) or canonical_json(payload) != canonical_json(task.input_payload):
            raise PermissionError("execution payload does not match the durable submitted input")
        if len(canonical_json(payload).encode("utf-8")) > MAX_TASK_INPUT_BYTES:
            raise ValueError("task input payload exceeds the 256 KiB limit")
        worker = self.workers.get(task.engine_id, task.operation)
        if worker.action is not task.action:
            raise PermissionError("worker action does not match task authorization")

        events = self._task_events(task)
        completed = [payload for event, payload in events if event["event_type"] == "task.completed"]
        if completed:
            raise RuntimeError("task is already completed")
        started_events = [event for event, _ in events if event["event_type"] == "task.started"]
        prior_attempts = []
        for event, event_payload in events:
            if event["event_type"] in ("task.started", "task.failed", "task.recovery_required", "task.replay_authorized"):
                prior_attempts.append(event_payload.get("attempt", 1))
        attempt = max(prior_attempts, default=0) + 1
        if started_events:
            if not allow_replay:
                self.record_recovery_required(
                    task, "worker_started_without_terminal_record; automatic replay withheld",
                    attempt=attempt - 1,
                )
                raise RuntimeError("task requires operator recovery; worker was not replayed")
            if not worker.replay_safe or task.action not in (ActionClass.RESEARCH, ActionClass.SIMULATION):
                raise PermissionError("worker is not approved for automatic replay")
            if not isinstance(recovery_decision_id, str) or not recovery_decision_id.strip():
                raise PermissionError("replay requires a durable recovery decision ID")
            self.ledger.append_event(
                task.run_id,
                "task.replay_authorized",
                {"task_id": task.task_id, "attempt": attempt,
                 "recovery_decision_id": recovery_decision_id,
                 "worker_replay_safe": worker.replay_safe},
                idempotency_key=f"{task.idempotency_key}:replay-authorized:{attempt}",
            )
        self.ledger.append_event(
            task.run_id,
            "task.started",
            {"task_id": task.task_id, "engine_id": task.engine_id,
             "operation": task.operation, "attempt": attempt},
            idempotency_key=f"{task.idempotency_key}:started:{attempt}",
        )
        return PreparedTask(task, worker, payload, attempt)

    def invoke_prepared(self, prepared: PreparedTask) -> dict:
        result = prepared.worker.handler(prepared.payload, prepared.task.idempotency_key)
        if not isinstance(result, dict):
            raise ValueError("worker must return a JSON object")
        if len(canonical_json(result).encode("utf-8")) > MAX_TASK_RESULT_BYTES:
            raise ValueError("worker result exceeds the 1 MiB limit; persist large artifacts by reference")
        return result

    def record_completed(self, prepared: PreparedTask, result: dict) -> None:
        if not isinstance(result, dict):
            raise ValueError("worker result must be a JSON object")
        if len(canonical_json(result).encode("utf-8")) > MAX_TASK_RESULT_BYTES:
            raise ValueError("worker result exceeds the 1 MiB limit; persist large artifacts by reference")
        task = prepared.task
        self.ledger.append_event(
            task.run_id,
            "task.completed",
            {"task_id": task.task_id, "attempt": prepared.attempt, "result": result},
            idempotency_key=f"{task.idempotency_key}:completed:{prepared.attempt}",
        )

    def record_failed(self, task: Task, error: Exception, *, attempt: int = 1) -> None:
        self.ledger.append_event(
            task.run_id,
            "task.failed",
            {"task_id": task.task_id, "attempt": attempt,
             "error_type": type(error).__name__, "message": str(error)},
            idempotency_key=f"{task.idempotency_key}:failed:{attempt}",
        )

    def record_recovery_required(self, task: Task, reason: str, *, attempt: int = 1) -> None:
        self.ledger.append_event(
            task.run_id,
            "task.recovery_required",
            {"task_id": task.task_id, "attempt": attempt, "reason": reason},
            idempotency_key=f"{task.idempotency_key}:recovery-required:{attempt}",
        )

    def record_cancelled(self, task: Task, reason: str) -> None:
        self.ledger.append_event(
            task.run_id,
            "task.cancelled",
            {"task_id": task.task_id, "reason": reason},
            idempotency_key=task.idempotency_key + ":cancelled",
        )

    def execute(self, task: Task, payload: dict) -> dict:
        self._validate_submitted_task(task)
        if not isinstance(payload, dict) or canonical_json(payload) != canonical_json(task.input_payload):
            raise PermissionError("execution payload does not match the durable submitted input")
        events = self._task_events(task)
        completed = [
            event_payload for event, event_payload in events
            if event["event_type"] == "task.completed"
        ]
        if completed:
            return completed[-1]["result"]
        prepared = self.prepare(task, payload)
        try:
            result = self.invoke_prepared(prepared)
        except Exception as exc:
            self.record_failed(task, exc, attempt=prepared.attempt)
            raise
        self.record_completed(prepared, result)
        return result
