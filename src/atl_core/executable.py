"""Executable DAG orchestration over the controlled local worker runtime.

Worker handlers run in bounded threads. All workflow-ledger writes remain on
the orchestrator thread. A timed-out running thread cannot be force-killed;
it is marked RECOVERY_REQUIRED and is never automatically replayed.
"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import Event
import json
import math
import time
from typing import Any, Callable
from uuid import uuid4

from .orchestration import WorkflowPlan, WorkflowStep, topological_order
from .policy import ActionClass
from .runtime import ControlledRuntime, Task, TaskState
from .workflow import WorkflowStatus


@dataclass(frozen=True)
class ExecutableStep:
    step_id: str
    engine_id: str
    operation: str
    depends_on: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)
    action: ActionClass = ActionClass.RESEARCH
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        for name in ("step_id", "engine_id", "operation"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if not isinstance(self.depends_on, tuple) or any(not isinstance(x, str) or not x for x in self.depends_on):
            raise ValueError("depends_on must be a tuple of non-empty step IDs")
        if not isinstance(self.payload, dict):
            raise ValueError("step payload must be an object")
        if not isinstance(self.action, ActionClass):
            raise ValueError("action must be an ActionClass")
        if self.timeout_seconds is not None and (
            not isinstance(self.timeout_seconds, (int, float))
            or isinstance(self.timeout_seconds, bool)
            or not math.isfinite(float(self.timeout_seconds))
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive when supplied")


@dataclass(frozen=True)
class ExecutableWorkflow:
    workflow_id: str
    version: str
    steps: tuple[ExecutableStep, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.workflow_id, str) or not self.workflow_id.strip():
            raise ValueError("workflow_id is required")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("workflow version is required")
        if not isinstance(self.steps, tuple) or any(not isinstance(x, ExecutableStep) for x in self.steps):
            raise ValueError("steps must be a tuple of ExecutableStep records")


class CancellationToken:
    """Thread-safe cooperative cancellation request."""

    def __init__(self) -> None:
        self._event = Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()


@dataclass(frozen=True)
class WorkflowExecutionReport:
    run_id: str
    workflow_id: str
    workflow_version: str
    status: WorkflowStatus
    task_states: dict[str, str]
    results: dict[str, dict[str, Any]]
    started_at_utc: str
    finished_at_utc: str
    elapsed_seconds: float


@dataclass(frozen=True)
class _RunningTask:
    step: ExecutableStep
    task: Task
    prepared: Any
    started_monotonic: float
    deadline_monotonic: float | None
    lease_id: str
    owner_id: str
    lease_expires_at_utc: str


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _utc_after(seconds: float) -> str:
    from datetime import timedelta
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


class WorkflowOrchestrator:
    """Runs validated DAGs with bounded parallelism and fail-closed recovery."""

    def __init__(
        self,
        runtime: ControlledRuntime,
        *,
        max_workers: int = 4,
        default_task_timeout_seconds: float | None = 300,
    ) -> None:
        if not isinstance(max_workers, int) or isinstance(max_workers, bool) or max_workers < 1:
            raise ValueError("max_workers must be a positive integer")
        if default_task_timeout_seconds is not None and (
            not isinstance(default_task_timeout_seconds, (int, float))
            or isinstance(default_task_timeout_seconds, bool)
            or not math.isfinite(float(default_task_timeout_seconds))
            or default_task_timeout_seconds <= 0
        ):
            raise ValueError("default_task_timeout_seconds must be positive when supplied")
        self.runtime = runtime
        self.max_workers = max_workers
        self.default_task_timeout_seconds = default_task_timeout_seconds
        self.ledger = runtime.ledger

    def execute(
        self,
        workflow: ExecutableWorkflow,
        *,
        run_id: str | None = None,
        timeout_seconds: float | None = None,
        cancellation: CancellationToken | None = None,
        on_step_completed: Callable[[str, ExecutableStep, dict[str, Any]], None] | None = None,
    ) -> WorkflowExecutionReport:
        if not isinstance(workflow, ExecutableWorkflow):
            raise TypeError("workflow must be an ExecutableWorkflow")
        if run_id is not None and (not isinstance(run_id, str) or not run_id.strip()):
            raise ValueError("run_id must be a non-empty string when supplied")
        if cancellation is not None and not isinstance(cancellation, CancellationToken):
            raise TypeError("cancellation must be a CancellationToken")
        if on_step_completed is not None and not callable(on_step_completed):
            raise TypeError("on_step_completed must be callable when supplied")
        if timeout_seconds is not None and (
            not isinstance(timeout_seconds, (int, float))
            or isinstance(timeout_seconds, bool)
            or not math.isfinite(float(timeout_seconds))
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive when supplied")

        plan = WorkflowPlan(
            workflow.workflow_id,
            workflow.version,
            tuple(WorkflowStep(step.step_id, step.engine_id, step.depends_on) for step in workflow.steps),
        )
        order = topological_order(plan)
        steps = {step.step_id: step for step in workflow.steps}

        if run_id is None:
            run = self.ledger.create_run(f"{workflow.workflow_id}@{workflow.version}")
            run_id = run.run_id
        else:
            try:
                run = self.ledger.get_run(run_id)
            except KeyError:
                run = self.ledger.create_run(f"{workflow.workflow_id}@{workflow.version}", run_id=run_id)
            if run.status is not WorkflowStatus.QUEUED:
                raise ValueError("orchestrator only starts a new QUEUED workflow run")
            if run.workflow_name != f"{workflow.workflow_id}@{workflow.version}":
                raise ValueError("run_id belongs to a different workflow definition")

        self.ledger.transition(run_id, WorkflowStatus.RUNNING, idempotency_key="orchestrator:started")
        started_at = _utc_now()
        started_monotonic = time.monotonic()
        global_deadline = started_monotonic + timeout_seconds if timeout_seconds is not None else None

        pending = set(order)
        states: dict[str, str] = {}
        results: dict[str, dict[str, Any]] = {}
        running: dict[Future, _RunningTask] = {}
        cancelled = False
        executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="atl-worker")
        detached_workers = False

        def submit_and_cancel(step: ExecutableStep, reason: str) -> None:
            payload = {
                "inputs": step.payload,
                "dependency_results": {dep: results[dep] for dep in step.depends_on if dep in results},
            }
            task = self.runtime.submit(
                run_id=run_id,
                engine_id=step.engine_id,
                operation=step.operation,
                idempotency_key=f"orchestrator:{workflow.workflow_id}:{step.step_id}",
                action=step.action,
                input_payload=payload,
                workflow_step_id=step.step_id,
            )
            self.runtime.record_cancelled(task, reason)
            states[step.step_id] = "CANCELLED"

        def record_lease_released(item: _RunningTask, reason: str) -> None:
            self.ledger.append_event(run_id, "task.lease_released",
                {"task_id": item.task.task_id, "lease_id": item.lease_id, "attempt": item.prepared.attempt,
                 "owner_id": item.owner_id, "reason": reason},
                idempotency_key=f"{item.task.idempotency_key}:lease-released:{item.prepared.attempt}")

        def record_lease_expired(item: _RunningTask, reason: str) -> None:
            self.ledger.append_event(run_id, "task.lease_expired",
                {"task_id": item.task.task_id, "lease_id": item.lease_id, "attempt": item.prepared.attempt,
                 "owner_id": item.owner_id, "reason": reason,
                 "lease_expires_at_utc": item.lease_expires_at_utc},
                idempotency_key=f"{item.task.idempotency_key}:lease-expired:{item.prepared.attempt}")

        def record_lease_abandoned(item: _RunningTask, reason: str) -> None:
            self.ledger.append_event(run_id, "task.lease_abandoned",
                {"task_id": item.task.task_id, "lease_id": item.lease_id, "attempt": item.prepared.attempt,
                 "owner_id": item.owner_id, "reason": reason,
                 "lease_expires_at_utc": item.lease_expires_at_utc},
                idempotency_key=f"{item.task.idempotency_key}:lease-abandoned:{item.prepared.attempt}")

        def finish_future(future: Future, item: _RunningTask) -> None:
            try:
                result = future.result()
            except Exception as exc:
                self.runtime.record_failed(item.task, exc, attempt=item.prepared.attempt)
                record_lease_released(item, "worker_failed")
                states[item.step.step_id] = "FAILED"
            else:
                try:
                    self.runtime.record_completed(item.prepared, result)
                except Exception as exc:
                    record_lease_expired(item, f"result_persistence_failed:{type(exc).__name__}")
                    self.runtime.record_recovery_required(
                        item.task, f"worker returned but result persistence failed: {type(exc).__name__}",
                        attempt=item.prepared.attempt
                    )
                    states[item.step.step_id] = "RECOVERY_REQUIRED"
                else:
                    record_lease_released(item, "worker_completed")
                    results[item.step.step_id] = result
                    states[item.step.step_id] = "COMPLETED"
                    if on_step_completed is not None:
                        try:
                            callback_result = on_step_completed(run_id, item.step, result)
                            if callback_result is False:
                                states[item.step.step_id] = "RECOVERY_REQUIRED"
                                self.ledger.append_event(
                                    run_id, "workflow.step_handoff_failed",
                                    {"step_id": item.step.step_id, "reason": "completion handoff was not durably published"},
                                    idempotency_key=(
                                        f"orchestrator:{workflow.workflow_id}:{item.step.step_id}:"
                                        f"handoff-failed:{item.prepared.attempt}"
                                    ),
                                )
                        except Exception as exc:
                            states[item.step.step_id] = "RECOVERY_REQUIRED"
                            self.ledger.append_event(
                                run_id, "workflow.step_callback_failed",
                                {"step_id": item.step.step_id, "error_type": type(exc).__name__,
                                 "message": str(exc)},
                                idempotency_key=(
                                    f"orchestrator:{workflow.workflow_id}:{item.step.step_id}:"
                                    f"callback-failed:{item.prepared.attempt}"
                                ),
                            )

        def stop_running(reason: str) -> None:
            nonlocal detached_workers
            for future, item in list(running.items()):
                if future.done():
                    finish_future(future, item)
                elif future.cancel():
                    self.runtime.record_cancelled(item.task, reason)
                    record_lease_released(item, "cancelled_before_worker_start")
                    states[item.step.step_id] = "CANCELLED"
                elif future.done():
                    # The worker completed during the cancellation race. Preserve its real result.
                    finish_future(future, item)
                else:
                    record_lease_abandoned(item, reason)
                    self.runtime.record_recovery_required(item.task, reason, attempt=item.prepared.attempt)
                    states[item.step.step_id] = "RECOVERY_REQUIRED"
                    detached_workers = True
                del running[future]

        try:
            while pending or running:
                if cancellation is not None and cancellation.is_cancelled:
                    cancelled = True
                    for step_id in sorted(pending, key=order.index):
                        submit_and_cancel(steps[step_id], "workflow cancellation requested before task start")
                    pending.clear()
                    stop_running("workflow cancellation requested while task was running")
                    break

                if global_deadline is not None and time.monotonic() >= global_deadline:
                    for step_id in sorted(pending, key=order.index):
                        submit_and_cancel(steps[step_id], "workflow timeout before task start")
                    pending.clear()
                    stop_running("workflow timeout; active worker could not be forcefully terminated")
                    break

                # Do not schedule descendants of failed, blocked, cancelled or interrupted tasks.
                for step_id in sorted(tuple(pending), key=order.index):
                    step = steps[step_id]
                    dependency_states = [states.get(dep) for dep in step.depends_on]
                    if any(state in ("FAILED", "BLOCKED", "CANCELLED", "RECOVERY_REQUIRED", "SKIPPED")
                           for state in dependency_states):
                        skipped_payload = {
                            "inputs": step.payload,
                            "dependency_results": {dep: results[dep] for dep in step.depends_on if dep in results},
                        }
                        task = self.runtime.submit(
                            run_id=run_id,
                            engine_id=step.engine_id,
                            operation=step.operation,
                            idempotency_key=f"orchestrator:{workflow.workflow_id}:{step.step_id}",
                            action=step.action,
                            input_payload=skipped_payload,
                            workflow_step_id=step.step_id,
                        )
                        self.ledger.append_event(run_id, "task.skipped",
                            {"task_id": task.task_id, "reason": "dependency_not_completed"},
                            idempotency_key=task.idempotency_key + ":skipped")
                        states[step_id] = "SKIPPED"
                        pending.remove(step_id)

                # Schedule every currently-ready step until the worker bound is reached.
                scheduled = True
                while scheduled and len(running) < self.max_workers:
                    scheduled = False
                    for step_id in order:
                        if step_id not in pending:
                            continue
                        step = steps[step_id]
                        if not all(states.get(dep) == "COMPLETED" for dep in step.depends_on):
                            continue
                        payload = {
                            "inputs": step.payload,
                            "dependency_results": {dep: results[dep] for dep in step.depends_on},
                        }
                        task = self.runtime.submit(
                            run_id=run_id,
                            engine_id=step.engine_id,
                            operation=step.operation,
                            idempotency_key=f"orchestrator:{workflow.workflow_id}:{step.step_id}",
                            action=step.action,
                            input_payload=payload,
                            workflow_step_id=step.step_id,
                        )
                        pending.remove(step_id)
                        if task.state is TaskState.BLOCKED:
                            states[step_id] = "BLOCKED"
                            scheduled = True
                            break
                        try:
                            prepared = self.runtime.prepare(task, payload)
                        except Exception as exc:
                            prior_events = self.ledger.events(run_id)
                            recovery_recorded = any(
                                event["event_type"] == "task.recovery_required"
                                and json.loads(event["payload_json"]).get("task_id") == task.task_id
                                for event in prior_events
                            )
                            if recovery_recorded:
                                states[step_id] = "RECOVERY_REQUIRED"
                            else:
                                self.runtime.record_failed(task, exc)
                                states[step_id] = "FAILED"
                            scheduled = True
                            break
                        now = time.monotonic()
                        effective_timeout = (
                            step.timeout_seconds
                            if step.timeout_seconds is not None
                            else self.default_task_timeout_seconds
                        )
                        task_deadline = now + effective_timeout if effective_timeout is not None else None
                        lease_id = str(uuid4())
                        owner_id = f"{step.engine_id}:{step.operation}"
                        lease_expiry = (
                            _utc_after(effective_timeout)
                            if effective_timeout is not None
                            else "NO_EXPIRY"
                        )
                        self.ledger.append_event(run_id, "task.lease_acquired",
                            {"task_id": task.task_id, "lease_id": lease_id, "attempt": prepared.attempt,
                             "owner_id": owner_id, "lease_expires_at_utc": lease_expiry},
                            idempotency_key=f"{task.idempotency_key}:lease-acquired:{prepared.attempt}")
                        future = executor.submit(self.runtime.invoke_prepared, prepared)
                        running[future] = _RunningTask(
                            step, task, prepared, now, task_deadline,
                            lease_id, owner_id, lease_expiry
                        )
                        scheduled = True
                        if len(running) >= self.max_workers:
                            break

                if not pending and not running:
                    break

                if not running:
                    # The DAG is acyclic, so this is a defensive fail-closed guard.
                    for step_id in sorted(tuple(pending), key=order.index):
                        skipped_step = steps[step_id]
                        skipped_payload = {
                            "inputs": skipped_step.payload,
                            "dependency_results": {dep: results[dep] for dep in skipped_step.depends_on if dep in results},
                        }
                        task = self.runtime.submit(
                            run_id=run_id,
                            engine_id=skipped_step.engine_id,
                            operation=skipped_step.operation,
                            idempotency_key=f"orchestrator:{workflow.workflow_id}:{step_id}",
                            action=skipped_step.action,
                            input_payload=skipped_payload,
                            workflow_step_id=skipped_step.step_id,
                        )
                        self.ledger.append_event(run_id, "task.skipped",
                            {"task_id": task.task_id, "reason": "no_runnable_dependency_path"},
                            idempotency_key=task.idempotency_key + ":skipped")
                        states[step_id] = "SKIPPED"
                        pending.remove(step_id)
                    continue

                now = time.monotonic()
                deadlines = [item.deadline_monotonic for item in running.values()
                             if item.deadline_monotonic is not None]
                if global_deadline is not None:
                    deadlines.append(global_deadline)
                next_deadline = min(deadlines) if deadlines else None
                wait_seconds = 0.25 if next_deadline is None else max(0.0, min(0.25, next_deadline - now))
                done, _ = wait(tuple(running), timeout=wait_seconds, return_when=FIRST_COMPLETED)

                for future in done:
                    item = running.pop(future)
                    finish_future(future, item)

                # Per-step timeout. A running Python thread cannot be killed safely.
                now = time.monotonic()
                for future, item in list(running.items()):
                    timed_out = (
                        item.deadline_monotonic is not None
                        and now >= item.deadline_monotonic
                    )
                    if timed_out and not future.done():
                        if future.cancel():
                            self.runtime.record_cancelled(item.task, "step timeout before worker began")
                            record_lease_released(item, "cancelled_before_worker_start")
                            states[item.step.step_id] = "CANCELLED"
                        elif future.done():
                            # The worker completed during the timeout race. Preserve its real result.
                            finish_future(future, item)
                        else:
                            reason = "step timeout; worker thread may still be running; automatic replay withheld"
                            record_lease_expired(item, reason)
                            self.runtime.record_recovery_required(item.task, reason)
                            states[item.step.step_id] = "RECOVERY_REQUIRED"
                            detached_workers = True
                        del running[future]

        finally:
            executor.shutdown(wait=not detached_workers, cancel_futures=True)

        if any(value == "RECOVERY_REQUIRED" for value in states.values()):
            final_status = WorkflowStatus.RECOVERY_REQUIRED
        elif cancelled and all(value == "COMPLETED" for value in states.values()):
            final_status = WorkflowStatus.COMPLETED
        elif cancelled or any(value == "CANCELLED" for value in states.values()):
            final_status = WorkflowStatus.CANCELLED
        elif any(value == "FAILED" for value in states.values()):
            final_status = WorkflowStatus.PARTIAL if results else WorkflowStatus.FAILED
        elif any(value in ("BLOCKED", "SKIPPED") for value in states.values()):
            final_status = WorkflowStatus.PARTIAL
        else:
            final_status = WorkflowStatus.COMPLETED

        self.ledger.transition(
            run_id,
            final_status,
            idempotency_key="orchestrator:finished",
            reason=f"completed_steps={len(results)}; task_states={states}",
        )
        finished_at = _utc_now()
        return WorkflowExecutionReport(
            run_id=run_id,
            workflow_id=workflow.workflow_id,
            workflow_version=workflow.version,
            status=final_status,
            task_states=dict(states),
            results=dict(results),
            started_at_utc=started_at,
            finished_at_utc=finished_at,
            elapsed_seconds=time.monotonic() - started_monotonic,
        )
