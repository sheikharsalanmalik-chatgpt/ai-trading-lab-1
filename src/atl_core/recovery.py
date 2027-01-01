"""Operator-directed recovery inspection and explicitly gated safe replay."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
from uuid import uuid4

from .executable import ExecutableWorkflow
from .policy import ActionClass
from .runtime import ControlledRuntime, Task, TaskState
from .workflow import WorkflowStatus
from .orchestration import WorkflowPlan, WorkflowStep, topological_order


class RecoveryAction(str, Enum):
    COMPLETED = "COMPLETED"
    SAFE_TO_RESUME = "SAFE_TO_RESUME"
    SAFE_TO_REPLAY = "SAFE_TO_REPLAY"
    WAITING_FOR_DEPENDENCIES = "WAITING_FOR_DEPENDENCIES"
    MANUAL_REVIEW = "MANUAL_REVIEW"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class RecoveryDecision:
    step_id: str
    task_id: str | None
    action: RecoveryAction
    reason: str
    attempts: int
    replay_safe: bool


@dataclass(frozen=True)
class RecoveryReport:
    run_id: str
    recovery_id: str
    workflow_id: str
    decisions: tuple[RecoveryDecision, ...]
    resumed_steps: tuple[str, ...]
    manual_review_steps: tuple[str, ...]
    status: WorkflowStatus


class RecoveryController:
    """Inspect incomplete workflow runs; replay only explicitly replay-safe local handlers."""

    def __init__(self, runtime: ControlledRuntime) -> None:
        self.runtime = runtime
        self.ledger = runtime.ledger

    def _workflow_order(self, workflow: ExecutableWorkflow) -> list[str]:
        plan = WorkflowPlan(
            workflow.workflow_id,
            workflow.version,
            tuple(WorkflowStep(step.step_id, step.engine_id, step.depends_on) for step in workflow.steps),
        )
        return topological_order(plan)

    def inspect_run(self, workflow: ExecutableWorkflow, run_id: str) -> tuple[RecoveryDecision, ...]:
        run = self.ledger.get_run(run_id)
        if run.workflow_name != f"{workflow.workflow_id}@{workflow.version}":
            raise ValueError("run_id belongs to a different workflow definition")
        events = self.ledger.events(run_id)
        by_step: dict[str, tuple[dict, dict]] = {}
        for event in events:
            if event["event_type"] != "task.submitted":
                continue
            submitted_payload = json.loads(event["payload_json"])
            step_id = submitted_payload.get("workflow_step_id")
            if step_id:
                by_step[step_id] = (event, submitted_payload)
            else:
                for workflow_step in workflow.steps:
                    expected_key = f"orchestrator:{workflow.workflow_id}:{workflow_step.step_id}"
                    if event["idempotency_key"] == expected_key:
                        by_step[workflow_step.step_id] = (event, submitted_payload)
                        break
        by_task: dict[str, list[tuple[dict, dict]]] = {}
        for event in events:
            payload = json.loads(event["payload_json"])
            task_id = payload.get("task_id")
            if task_id:
                by_task.setdefault(task_id, []).append((event, payload))

        completed_results: dict[str, dict] = {}
        decisions: list[RecoveryDecision] = []
        steps = {step.step_id: step for step in workflow.steps}
        for step_id in self._workflow_order(workflow):
            step = steps[step_id]
            key = f"orchestrator:{workflow.workflow_id}:{step_id}"
            submitted = by_step.get(step_id)
            if submitted is None:
                if all(dep in completed_results for dep in step.depends_on):
                    action = RecoveryAction.SAFE_TO_RESUME
                    reason = "step was never submitted; no worker side effect could have started"
                else:
                    action = RecoveryAction.WAITING_FOR_DEPENDENCIES
                    reason = "one or more prerequisite steps are not complete"
                decisions.append(RecoveryDecision(step_id, None, action, reason, 0, False))
                continue

            submitted_event, submitted_payload = submitted
            task_id = submitted_payload["task_id"]
            task_events = by_task.get(task_id, [])
            event_types = [event["event_type"] for event, _ in task_events]
            completed = [payload for event, payload in task_events if event["event_type"] == "task.completed"]
            if completed:
                completed_results[step_id] = completed[-1]["result"]
                decisions.append(RecoveryDecision(
                    step_id, task_id, RecoveryAction.COMPLETED, "a durable task.completed result exists",
                    len([1 for kind in event_types if kind == "task.started"]), False,
                ))
                continue

            if not all(dep in completed_results for dep in step.depends_on):
                decisions.append(RecoveryDecision(
                    step_id, task_id, RecoveryAction.WAITING_FOR_DEPENDENCIES,
                    "one or more prerequisite steps are not complete",
                    len([1 for kind in event_types if kind == "task.started"]), False,
                ))
                continue

            if submitted_payload.get("state") == TaskState.BLOCKED.value:
                decisions.append(RecoveryDecision(
                    step_id, task_id, RecoveryAction.BLOCKED,
                    "the original policy decision blocked this task",
                    len([1 for kind in event_types if kind == "task.started"]), False,
                ))
                continue

            starts = len([1 for kind in event_types if kind == "task.started"])
            input_payload_present = "input_payload" in submitted_payload
            try:
                worker = self.runtime.workers.get(step.engine_id, step.operation)
                replay_safe = worker.replay_safe and worker.action in (
                    ActionClass.RESEARCH, ActionClass.SIMULATION
                )
            except KeyError:
                replay_safe = False

            if starts > 0:
                if replay_safe and input_payload_present:
                    action = RecoveryAction.SAFE_TO_REPLAY
                    reason = "worker explicitly declares replay_safe and the original input is durable"
                else:
                    action = RecoveryAction.MANUAL_REVIEW
                    reason = "worker may have run; replay safety or original input provenance is not established"
            else:
                action = RecoveryAction.SAFE_TO_RESUME
                reason = "task has no durable start event; it can be safely submitted or resumed"
            decisions.append(RecoveryDecision(step_id, task_id, action, reason, starts, replay_safe))
        return tuple(decisions)

    def recover(
        self,
        workflow: ExecutableWorkflow,
        run_id: str,
        *,
        auto_resume: bool = False,
    ) -> RecoveryReport:
        if not isinstance(auto_resume, bool):
            raise ValueError("auto_resume must be a boolean")
        run = self.ledger.get_run(run_id)
        recovery_id = str(uuid4())
        if run.status is WorkflowStatus.RUNNING:
            run = self.ledger.transition(
                run_id, WorkflowStatus.RECOVERY_REQUIRED,
                idempotency_key=f"recovery:{recovery_id}:detected",
                reason="recovery controller inspected an interrupted RUNNING workflow",
            )
        if run.status is not WorkflowStatus.RECOVERY_REQUIRED:
            raise ValueError("recovery is only available for RUNNING or RECOVERY_REQUIRED workflows")
        decisions = self.inspect_run(workflow, run_id)
        self.ledger.append_event(
            run_id, "recovery.inspected",
            {"recovery_id": recovery_id, "workflow_id": workflow.workflow_id,
             "workflow_version": workflow.version, "auto_resume": auto_resume},
            idempotency_key=f"recovery:{recovery_id}:inspected",
        )
        for decision in decisions:
            self.ledger.append_event(
                run_id, "recovery.decision",
                {"recovery_id": recovery_id, "step_id": decision.step_id,
                 "task_id": decision.task_id, "action": decision.action.value,
                 "reason": decision.reason, "attempts": decision.attempts,
                 "replay_safe": decision.replay_safe},
                idempotency_key=f"recovery:{recovery_id}:decision:{decision.step_id}",
            )

        if not auto_resume:
            return RecoveryReport(
                run_id, recovery_id, workflow.workflow_id, decisions, (), 
                tuple(d.step_id for d in decisions if d.action is RecoveryAction.MANUAL_REVIEW),
                WorkflowStatus.RECOVERY_REQUIRED,
            )

        self.ledger.transition(
            run_id, WorkflowStatus.RUNNING,
            idempotency_key=f"recovery:{recovery_id}:resume",
            reason="operator explicitly authorized safe recovery actions",
        )
        events = self.ledger.events(run_id)
        by_step: dict[str, tuple[dict, dict]] = {}
        for event in events:
            if event["event_type"] != "task.submitted":
                continue
            submitted_payload = json.loads(event["payload_json"])
            step_id = submitted_payload.get("workflow_step_id")
            if step_id:
                by_step[step_id] = (event, submitted_payload)
            else:
                for workflow_step in workflow.steps:
                    expected_key = f"orchestrator:{workflow.workflow_id}:{workflow_step.step_id}"
                    if event["idempotency_key"] == expected_key:
                        by_step[workflow_step.step_id] = (event, submitted_payload)
                        break
        by_task: dict[str, list[tuple[dict, dict]]] = {}
        for event in events:
            payload = json.loads(event["payload_json"])
            if payload.get("task_id"):
                by_task.setdefault(payload["task_id"], []).append((event, payload))

        results: dict[str, dict] = {}
        resumed: list[str] = []
        manual: list[str] = []
        failed: list[str] = []
        blocked: list[str] = []
        steps = {step.step_id: step for step in workflow.steps}
        decision_by_step = {decision.step_id: decision for decision in decisions}

        for step_id in self._workflow_order(workflow):
            step = steps[step_id]
            decision = decision_by_step[step_id]
            key = f"orchestrator:{workflow.workflow_id}:{step_id}"
            submitted = by_step.get(step_id)
            if submitted is not None:
                task_id = submitted[1]["task_id"]
                task_events = by_task.get(task_id, [])
                completed = [payload for event, payload in task_events if event["event_type"] == "task.completed"]
                if completed:
                    results[step_id] = completed[-1]["result"]
                    continue

            if not all(dep in results for dep in step.depends_on):
                if decision.action is not RecoveryAction.COMPLETED:
                    manual.append(step_id)
                continue
            if decision.action is RecoveryAction.BLOCKED:
                blocked.append(step_id)
                continue
            if decision.action is RecoveryAction.MANUAL_REVIEW:
                manual.append(step_id)
                self.ledger.append_event(
                    run_id, "recovery.manual_review_required",
                    {"recovery_id": recovery_id, "step_id": step_id,
                     "task_id": decision.task_id, "reason": decision.reason},
                    idempotency_key=f"recovery:{recovery_id}:manual:{step_id}",
                )
                continue
            if decision.action is RecoveryAction.COMPLETED:
                continue

            dependency_results = {dep: results[dep] for dep in step.depends_on}
            payload = {"inputs": step.payload, "dependency_results": dependency_results}
            starts = 0
            skipped_before = False
            allow_replay = decision.action is RecoveryAction.SAFE_TO_REPLAY
            if submitted is not None:
                task_events = by_task.get(submitted[1]["task_id"], [])
                starts = len([1 for event, _ in task_events if event["event_type"] == "task.started"])
                skipped_before = any(event["event_type"] == "task.skipped" for event, _ in task_events)

            if decision.action is RecoveryAction.WAITING_FOR_DEPENDENCIES and starts > 0:
                try:
                    worker = self.runtime.workers.get(step.engine_id, step.operation)
                    replay_allowed = worker.replay_safe and submitted is not None and "input_payload" in submitted[1]
                except KeyError:
                    replay_allowed = False
                if replay_allowed:
                    allow_replay = True
                    payload = submitted[1]["input_payload"]
                    self.ledger.append_event(
                        run_id, "recovery.decision_revised",
                        {"recovery_id": recovery_id, "step_id": step_id,
                         "action": RecoveryAction.SAFE_TO_REPLAY.value,
                         "reason": "dependencies completed earlier in this recovery pass"},
                        idempotency_key=f"recovery:{recovery_id}:decision-revised:{step_id}",
                    )
                else:
                    manual.append(step_id)
                    continue

            if decision.action in (RecoveryAction.SAFE_TO_REPLAY, RecoveryAction.SAFE_TO_RESUME):
                if submitted is not None and "input_payload" in submitted[1] and not skipped_before:
                    payload = submitted[1]["input_payload"]

            use_new_submission = (
                submitted is None
                or (submitted is not None and "input_payload" not in submitted[1])
                or skipped_before
                or (decision.action is RecoveryAction.WAITING_FOR_DEPENDENCIES and starts == 0)
            )
            if use_new_submission:
                task_key = f"{key}:recovery:{recovery_id}" if submitted is not None else key
                task = self.runtime.submit(
                    run_id=run_id,
                    engine_id=step.engine_id,
                    operation=step.operation,
                    idempotency_key=task_key,
                    action=step.action,
                    input_payload=payload,
                    workflow_step_id=step.step_id,
                )
            else:
                submitted_event, submitted_payload = submitted
                task = Task(
                    submitted_payload["task_id"], run_id, submitted_payload["engine_id"],
                    submitted_payload["operation"], TaskState(submitted_payload["state"]),
                    submitted_event["idempotency_key"], ActionClass(submitted_payload["action"]),
                    submitted_payload.get("input_payload", {}),
                )
            if task.state is TaskState.BLOCKED:
                blocked.append(step_id)
                continue
            prepared = None
            try:
                prepared = self.runtime.prepare(
                    task, payload, allow_replay=allow_replay,
                    recovery_decision_id=recovery_id if allow_replay else None,
                )
                result = self.runtime.invoke_prepared(prepared)
                self.runtime.record_completed(prepared, result)
                results[step_id] = result
                resumed.append(step_id)
            except Exception as exc:
                try:
                    self.runtime.record_failed(task, exc, attempt=prepared.attempt if prepared else 1)
                except Exception:
                    pass
                failed.append(step_id)
                self.ledger.append_event(
                    run_id, "recovery.task_failed",
                    {"recovery_id": recovery_id, "step_id": step_id,
                     "task_id": task.task_id, "error_type": type(exc).__name__, "message": str(exc)},
                    idempotency_key=f"recovery:{recovery_id}:failed:{step_id}",
                )

        if manual or any(decision.action is RecoveryAction.MANUAL_REVIEW for decision in decisions):
            final_status = WorkflowStatus.RECOVERY_REQUIRED
        elif failed:
            final_status = WorkflowStatus.PARTIAL if results else WorkflowStatus.FAILED
        elif blocked:
            final_status = WorkflowStatus.PARTIAL
        elif len(results) == len(workflow.steps):
            final_status = WorkflowStatus.COMPLETED
        else:
            final_status = WorkflowStatus.RECOVERY_REQUIRED

        self.ledger.transition(
            run_id, final_status,
            idempotency_key=f"recovery:{recovery_id}:finished",
            reason=f"resumed={resumed}; manual_review={manual}; failed={failed}; blocked={blocked}",
        )
        return RecoveryReport(
            run_id, recovery_id, workflow.workflow_id, decisions, tuple(resumed),
            tuple(sorted(set(manual))), final_status,
        )
