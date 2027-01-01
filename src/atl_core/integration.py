"""End-to-end workflow execution and durable handoff publication."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Callable
from uuid import uuid4
from datetime import datetime, timezone, timedelta

from .contracts import HandoffEnvelope
from .executable import ExecutableWorkflow, WorkflowExecutionReport, WorkflowOrchestrator
from .messaging import MessageBus


def _utc(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("integration clock must return an explicitly UTC datetime")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _event_id(identity: str) -> str:
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class HandoffPublicationReport:
    execution: WorkflowExecutionReport
    published_message_ids: tuple[str, ...]
    failed_step_ids: tuple[str, ...]
    summary_published: bool


class WorkflowHandoffCoordinator:
    """Execute a workflow, then publish every durable completed result and its run summary.

    Publication is idempotent and retryable by calling publish_report with the same
    execution report. It never dispatches external reads, writes or trading orders.
    """

    def __init__(
        self,
        orchestrator: WorkflowOrchestrator,
        bus: MessageBus,
        *,
        schema_version: str = "1.0",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not isinstance(schema_version, str) or not schema_version.strip():
            raise ValueError("schema_version is required")
        self.orchestrator = orchestrator
        self.bus = bus
        self.schema_version = schema_version
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def execute_and_publish(self, workflow: ExecutableWorkflow, **execute_kwargs) -> HandoffPublicationReport:
        execution = self.orchestrator.execute(workflow, **execute_kwargs)
        return self.publish_report(workflow, execution)

    def publish_report(
        self, workflow: ExecutableWorkflow, execution: WorkflowExecutionReport
    ) -> HandoffPublicationReport:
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
            event_id = _event_id(identity)
            step_event_ids.append(event_id)
            envelope = HandoffEnvelope(
                event_id=event_id,
                run_id=execution.run_id,
                source_engine=step.engine_id,
                record_type="workflow_step_result",
                created_at_utc=execution.finished_at_utc,
                schema_version=self.schema_version,
                status="COMPLETED",
                payload={
                    "workflow_id": workflow.workflow_id,
                    "workflow_version": workflow.version,
                    "step_id": step.step_id,
                    "result": execution.results[step.step_id],
                },
                lineage_refs=tuple(
                    f"workflow:{workflow.workflow_id}:{dependency}"
                    for dependency in step.depends_on
                ),
                deduplication_key=identity,
            )
            try:
                message_id = self.bus.publish(
                    envelope, idempotency_key=f"workflow:{execution.run_id}:{step.step_id}:result"
                )
                self.orchestrator.ledger.append_event(
                    execution.run_id, "handoff.published",
                    {"step_id": step.step_id, "message_id": message_id, "event_id": event_id},
                    idempotency_key=f"handoff:{execution.run_id}:{step.step_id}:published",
                )
                published.append(message_id)
            except Exception as exc:
                failed.append(step.step_id)
                self.orchestrator.ledger.append_event(
                    execution.run_id, "handoff.publish_failed",
                    {"step_id": step.step_id, "event_id": event_id,
                     "error_type": type(exc).__name__, "message": str(exc)},
                    idempotency_key=f"handoff:{execution.run_id}:{step.step_id}:failed:{uuid4()}",
                )

        summary_identity = f"{execution.run_id}|{workflow.workflow_id}|{workflow.version}|summary"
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
                "completed_step_ids": [step.step_id for step in workflow.steps if step.step_id in execution.results],
                "publication_failures": sorted(failed),
            },
            lineage_refs=tuple(step_event_ids),
            deduplication_key=summary_identity,
        )
        summary_published = False
        try:
            message_id = self.bus.publish(
                summary, idempotency_key=f"workflow:{execution.run_id}:summary"
            )
            self.orchestrator.ledger.append_event(
                execution.run_id, "handoff.summary_published",
                {"message_id": message_id, "event_id": summary_event_id},
                idempotency_key=f"handoff:{execution.run_id}:summary:published",
            )
            published.append(message_id)
            summary_published = True
        except Exception as exc:
            self.orchestrator.ledger.append_event(
                execution.run_id, "handoff.summary_publish_failed",
                {"event_id": summary_event_id, "error_type": type(exc).__name__, "message": str(exc)},
                idempotency_key=f"handoff:{execution.run_id}:summary:failed:{uuid4()}",
            )

        return HandoffPublicationReport(
            execution=execution,
            published_message_ids=tuple(published),
            failed_step_ids=tuple(failed),
            summary_published=summary_published,
        )
