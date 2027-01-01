"""End-to-end workflow execution and durable handoff publication."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any, Callable
from uuid import uuid4

from .contracts import HandoffEnvelope, canonical_json
from .executable import ExecutableStep, ExecutableWorkflow, WorkflowExecutionReport, WorkflowOrchestrator
from .messaging import MessageBus


def _event_id(identity: str) -> str:
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class HandoffPublicationReport:
    execution: WorkflowExecutionReport
    published_message_ids: tuple[str, ...]
    failed_step_ids: tuple[str, ...]
    summary_published: bool


class WorkflowHandoffCoordinator:
    """Publish completed step results immediately, then publish a run summary.

    The completion callback runs on the orchestrator thread after the task result
    has been durably recorded. Publication can be retried by passing the same
    execution report to publish_report. It never dispatches external actions.
    """

    def __init__(
        self,
        orchestrator: WorkflowOrchestrator,
        bus: MessageBus,
        *,
        schema_version: str = "1.0",
    ) -> None:
        if not isinstance(schema_version, str) or not schema_version.strip():
            raise ValueError("schema_version is required")
        self.orchestrator = orchestrator
        self.bus = bus
        self.schema_version = schema_version

    def execute_and_publish(self, workflow: ExecutableWorkflow, **execute_kwargs) -> HandoffPublicationReport:
        prior_callback = execute_kwargs.pop("on_step_completed", None)
        if prior_callback is not None and not callable(prior_callback):
            raise TypeError("on_step_completed must be callable when supplied")

        def publish_then_notify(run_id: str, step: ExecutableStep, result: dict[str, Any]) -> bool:
            message_id = self._publish_step_result(run_id, workflow, step, result)
            if message_id is None:
                return False
            if prior_callback is not None:
                prior_callback(run_id, step, result)
            return True

        execution = self.orchestrator.execute(
            workflow, on_step_completed=publish_then_notify, **execute_kwargs
        )
        return self.publish_report(workflow, execution)

    def _durable_completion(self, run_id: str, step_id: str, result: dict) -> str:
        events = self.orchestrator.ledger.events(run_id)
        submitted_task_ids = {
            json.loads(event["payload_json"]).get("task_id")
            for event in events
            if event["event_type"] == "task.submitted"
            and json.loads(event["payload_json"]).get("workflow_step_id") == step_id
        }
        completed = [
            event for event in events
            if event["event_type"] == "task.completed"
            and json.loads(event["payload_json"]).get("task_id") in submitted_task_ids
        ]
        if not completed:
            raise ValueError(f"step {step_id} has no durable task.completed event")
        payload = json.loads(completed[-1]["payload_json"])
        if canonical_json(payload.get("result")) != canonical_json(result):
            raise ValueError(f"step {step_id} result does not match its durable completion event")
        return completed[-1]["created_at_utc"]

    def _publish_step_result(
        self, run_id: str, workflow: ExecutableWorkflow,
        step: ExecutableStep, result: dict[str, Any],
    ) -> str | None:
        identity = f"{run_id}|{workflow.workflow_id}|{workflow.version}|{step.step_id}|result"
        event_id = _event_id(identity)
        created_at = self._durable_completion(run_id, step.step_id, result)
        envelope = HandoffEnvelope(
            event_id=event_id,
            run_id=run_id,
            source_engine=step.engine_id,
            record_type="workflow_step_result",
            created_at_utc=created_at,
            schema_version=self.schema_version,
            status="COMPLETED",
            payload={
                "workflow_id": workflow.workflow_id,
                "workflow_version": workflow.version,
                "step_id": step.step_id,
                "result": result,
            },
            lineage_refs=tuple(
                f"workflow:{workflow.workflow_id}:{dependency}"
                for dependency in step.depends_on
            ),
            deduplication_key=identity,
        )
        try:
            message_id = self.bus.publish(
                envelope, idempotency_key=f"workflow:{run_id}:{step.step_id}:result"
            )
            self.orchestrator.ledger.append_event(
                run_id, "handoff.published",
                {"step_id": step.step_id, "message_id": message_id, "event_id": event_id},
                idempotency_key=f"handoff:{run_id}:{step.step_id}:published",
            )
            return message_id
        except Exception as exc:
            self.orchestrator.ledger.append_event(
                run_id, "handoff.publish_failed",
                {"step_id": step.step_id, "event_id": event_id,
                 "error_type": type(exc).__name__, "message": str(exc)},
                idempotency_key=f"handoff:{run_id}:{step.step_id}:failed:{uuid4()}",
            )
            return None

    def publish_report(
        self, workflow: ExecutableWorkflow, execution: WorkflowExecutionReport
    ) -> HandoffPublicationReport:
        if not isinstance(execution, WorkflowExecutionReport):
            raise TypeError("execution must be a WorkflowExecutionReport")
        if execution.workflow_id != workflow.workflow_id or execution.workflow_version != workflow.version:
            raise ValueError("execution report does not match the workflow definition")
        if not isinstance(execution.results, dict) or not isinstance(execution.task_states, dict):
            raise ValueError("execution report result and state maps must be objects")

        published: list[str] = []
        failed: list[str] = []
        step_event_ids: list[str] = []
        for step in workflow.steps:
            if step.step_id not in execution.results:
                continue
            identity = f"{execution.run_id}|{workflow.workflow_id}|{workflow.version}|{step.step_id}|result"
            step_event_ids.append(_event_id(identity))
            message_id = self._publish_step_result(
                execution.run_id, workflow, step, execution.results[step.step_id]
            )
            if message_id is None:
                failed.append(step.step_id)
            else:
                published.append(message_id)

        summary_identity = (
            f"{execution.run_id}|{workflow.workflow_id}|{workflow.version}|summary|"
            f"{execution.finished_at_utc}"
        )
        summary_event_id = _event_id(summary_identity)
        summary = HandoffEnvelope(
            event_id=summary_event_id,
            run_id=execution.run_id,
            source_engine="atl_core.orchestrator",
            record_type="workflow_run_summary",
            created_at_utc=execution.finished_at_utc,
            schema_version=self.schema_version,
            status=execution.status.value,
            payload={
                "workflow_id": workflow.workflow_id,
                "workflow_version": workflow.version,
                "workflow_status": execution.status.value,
                "task_states": execution.task_states,
                "completed_step_ids": [
                    step.step_id for step in workflow.steps if step.step_id in execution.results
                ],
            },
            lineage_refs=tuple(step_event_ids),
            deduplication_key=summary_identity,
        )
        summary_published = False
        try:
            message_id = self.bus.publish(
                summary, idempotency_key=f"workflow:{execution.run_id}:summary:{execution.finished_at_utc}"
            )
            self.orchestrator.ledger.append_event(
                execution.run_id, "handoff.summary_published",
                {"message_id": message_id, "event_id": summary_event_id},
                idempotency_key=f"handoff:{execution.run_id}:summary:{execution.finished_at_utc}:published",
            )
            published.append(message_id)
            summary_published = True
        except Exception as exc:
            self.orchestrator.ledger.append_event(
                execution.run_id, "handoff.summary_publish_failed",
                {"event_id": summary_event_id, "error_type": type(exc).__name__, "message": str(exc)},
                idempotency_key=f"handoff:{execution.run_id}:summary:{execution.finished_at_utc}:failed:{uuid4()}",
            )

        return HandoffPublicationReport(
            execution=execution,
            published_message_ids=tuple(published),
            failed_step_ids=tuple(failed),
            summary_published=summary_published,
        )
