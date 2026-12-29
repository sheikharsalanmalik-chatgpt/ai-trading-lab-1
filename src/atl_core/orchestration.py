"""Runtime-neutral workflow run/task state model v0.1.0."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Mapping, Sequence

from .policy import DecisionStatus, PolicyDecision


class RunStatus(str, Enum):
    PLANNED = "PLANNED"
    POLICY_CHECK = "POLICY_CHECK"
    INPUT_CHECK = "INPUT_CHECK"
    READY = "READY"
    DISPATCHING = "DISPATCHING"
    IN_PROGRESS = "IN_PROGRESS"
    AGGREGATING = "AGGREGATING"
    FINALIZING = "FINALIZING"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_WARNINGS = "COMPLETED_WITH_WARNINGS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"


class TaskStatus(str, Enum):
    CREATED = "CREATED"
    VALIDATING = "VALIDATING"
    QUEUED = "QUEUED"
    DISPATCHED = "DISPATCHED"
    ACCEPTED = "ACCEPTED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    SUCCEEDED_WITH_WARNINGS = "SUCCEEDED_WITH_WARNINGS"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    BLOCKED = "BLOCKED"


class DependencyType(str, Enum):
    REQUIRED = "REQUIRED"
    OPTIONAL_ENRICHMENT = "OPTIONAL_ENRICHMENT"
    CONDITIONAL = "CONDITIONAL"
    INDEPENDENT = "INDEPENDENT"


RUN_TERMINAL = frozenset({
    RunStatus.COMPLETED, RunStatus.COMPLETED_WITH_WARNINGS,
    RunStatus.PARTIAL, RunStatus.FAILED, RunStatus.CANCELLED,
})
TASK_TERMINAL = frozenset({
    TaskStatus.SUCCEEDED, TaskStatus.SUCCEEDED_WITH_WARNINGS, TaskStatus.PARTIAL,
    TaskStatus.FAILED, TaskStatus.REJECTED, TaskStatus.EXPIRED,
    TaskStatus.CANCELLED, TaskStatus.BLOCKED,
})
TASK_SUCCESS = frozenset({TaskStatus.SUCCEEDED, TaskStatus.SUCCEEDED_WITH_WARNINGS})

RUN_TRANSITIONS = {
    RunStatus.PLANNED: {RunStatus.POLICY_CHECK, RunStatus.CANCELLED},
    RunStatus.POLICY_CHECK: {RunStatus.INPUT_CHECK, RunStatus.FAILED, RunStatus.CANCELLED},
    RunStatus.INPUT_CHECK: {RunStatus.READY, RunStatus.FAILED, RunStatus.CANCELLED},
    RunStatus.READY: {RunStatus.DISPATCHING, RunStatus.CANCELLED},
    RunStatus.DISPATCHING: {RunStatus.IN_PROGRESS, RunStatus.AGGREGATING, RunStatus.CANCELLED, RunStatus.RECOVERY_REQUIRED},
    RunStatus.IN_PROGRESS: {RunStatus.AGGREGATING, RunStatus.CANCELLED, RunStatus.RECOVERY_REQUIRED},
    RunStatus.AGGREGATING: {RunStatus.FINALIZING, RunStatus.RECOVERY_REQUIRED},
    RunStatus.FINALIZING: {
        RunStatus.COMPLETED, RunStatus.COMPLETED_WITH_WARNINGS,
        RunStatus.PARTIAL, RunStatus.FAILED, RunStatus.RECOVERY_REQUIRED,
    },
    RunStatus.RECOVERY_REQUIRED: {RunStatus.CANCELLED},
}

TASK_TRANSITIONS = {
    TaskStatus.CREATED: {TaskStatus.VALIDATING, TaskStatus.QUEUED, TaskStatus.REJECTED, TaskStatus.CANCELLED},
    TaskStatus.VALIDATING: {TaskStatus.QUEUED, TaskStatus.REJECTED, TaskStatus.FAILED},
    TaskStatus.QUEUED: {TaskStatus.DISPATCHED, TaskStatus.BLOCKED, TaskStatus.CANCELLED},
    TaskStatus.DISPATCHED: {TaskStatus.ACCEPTED, TaskStatus.FAILED, TaskStatus.EXPIRED, TaskStatus.REJECTED},
    TaskStatus.ACCEPTED: {TaskStatus.RUNNING, TaskStatus.FAILED, TaskStatus.EXPIRED, TaskStatus.REJECTED},
    TaskStatus.RUNNING: {
        TaskStatus.SUCCEEDED, TaskStatus.SUCCEEDED_WITH_WARNINGS, TaskStatus.PARTIAL,
        TaskStatus.FAILED, TaskStatus.EXPIRED, TaskStatus.CANCELLED,
    },
}


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None or value.utcoffset() != timedelta(0):
        raise ValueError("timestamps must be timezone-aware UTC")
    return value.astimezone(timezone.utc)


@dataclass(frozen=True)
class RunConfig:
    max_concurrency: int
    task_timeout_seconds: int
    run_deadline_seconds: int
    retry_budget: int

    def __post_init__(self) -> None:
        if min(self.max_concurrency, self.task_timeout_seconds, self.run_deadline_seconds) <= 0:
            raise ValueError("concurrency and timeout limits must be explicit positive values")
        if self.retry_budget < 0:
            raise ValueError("retry_budget must be nonnegative")


@dataclass(frozen=True)
class TaskDependency:
    task_id: str
    kind: DependencyType
    condition_met: bool = True


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    agent_role: str
    required_output: str
    dependencies: tuple[TaskDependency, ...]
    input_revisions: tuple[str, ...]
    idempotency_key: str
    required: bool
    max_attempts: int

    def __post_init__(self) -> None:
        for field_name in ("task_id", "agent_role", "required_output", "idempotency_key"):
            if not getattr(self, field_name):
                raise ValueError(f"{field_name} is required")
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")


@dataclass
class TaskRecord:
    spec: TaskSpec
    status: TaskStatus = TaskStatus.CREATED
    attempt_count: int = 0
    started_at_utc: datetime | None = None
    deadline_utc: datetime | None = None
    completed_at_utc: datetime | None = None
    result: Mapping[str, object] | None = None
    warnings: list[str] = field(default_factory=list)
    failure_class: str | None = None
    failure_reason: str | None = None


@dataclass
class WorkflowRun:
    run_id: str
    config: RunConfig
    task_specs: tuple[TaskSpec, ...]
    started_at_utc: datetime
    deadline_utc: datetime
    parent_run_id: str | None = None
    status: RunStatus = RunStatus.PLANNED
    tasks: dict[str, TaskRecord] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    retries_used: int = 0


class Orchestrator:
    """In-memory state machine. Persistence and runtime scheduling are adapters."""

    def __init__(self) -> None:
        self.runs: dict[str, WorkflowRun] = {}

    def create_run(
        self,
        run_id: str,
        config: RunConfig,
        task_specs: Sequence[TaskSpec],
        now_utc: datetime,
        *,
        parent_run_id: str | None = None,
    ) -> WorkflowRun:
        now = _utc(now_utc)
        if not run_id or run_id in self.runs:
            raise ValueError("run_id must be nonempty and unique")
        specs = tuple(task_specs)
        ids = [s.task_id for s in specs]
        if not specs or len(ids) != len(set(ids)):
            raise ValueError("run requires nonempty unique task IDs")
        known = set(ids)
        for spec in specs:
            for dependency in spec.dependencies:
                if dependency.task_id not in known:
                    raise ValueError(f"unknown dependency {dependency.task_id} for {spec.task_id}")
        self._assert_acyclic(specs)
        run = WorkflowRun(
            run_id=run_id,
            config=config,
            task_specs=specs,
            started_at_utc=now,
            deadline_utc=now + timedelta(seconds=config.run_deadline_seconds),
            parent_run_id=parent_run_id,
            tasks={spec.task_id: TaskRecord(spec) for spec in specs},
        )
        self.runs[run_id] = run
        return run

    def transition_run(self, run_id: str, target: RunStatus) -> WorkflowRun:
        run = self._run(run_id)
        if run.status in RUN_TERMINAL:
            raise ValueError("terminal run state is immutable")
        if target not in RUN_TRANSITIONS.get(run.status, set()):
            raise ValueError(f"illegal run transition {run.status.value}->{target.value}")
        run.status = target
        return run

    def queue_ready_tasks(self, run_id: str) -> tuple[str, ...]:
        run = self._run(run_id)
        if run.status not in {RunStatus.READY, RunStatus.DISPATCHING, RunStatus.IN_PROGRESS}:
            raise ValueError("run is not in a dispatchable state")
        queued = []
        for task_id, record in run.tasks.items():
            if record.status not in {TaskStatus.CREATED, TaskStatus.VALIDATING}:
                continue
            blocked = False
            waiting = False
            for dep in record.spec.dependencies:
                if dep.kind == DependencyType.INDEPENDENT:
                    continue
                if dep.kind == DependencyType.CONDITIONAL and not dep.condition_met:
                    continue
                dep_record = run.tasks[dep.task_id]
                if dep.kind == DependencyType.OPTIONAL_ENRICHMENT:
                    if dep_record.status in TASK_TERMINAL and dep_record.status not in TASK_SUCCESS:
                        record.warnings.append(f"OPTIONAL_DEPENDENCY_FAILED:{dep.task_id}")
                    elif dep_record.status not in TASK_SUCCESS:
                        record.warnings.append(f"OPTIONAL_DEPENDENCY_PENDING_SKIPPED:{dep.task_id}")
                    continue
                if dep_record.status in TASK_TERMINAL and dep_record.status not in TASK_SUCCESS:
                    record.status = TaskStatus.BLOCKED
                    record.failure_reason = f"REQUIRED_DEPENDENCY_FAILED:{dep.task_id}"
                    blocked = True
                    break
                if dep_record.status not in TASK_SUCCESS:
                    waiting = True
            if not blocked and not waiting:
                record.status = TaskStatus.QUEUED
                queued.append(task_id)
        return tuple(queued)

    def dispatch_task(
        self,
        run_id: str,
        task_id: str,
        now_utc: datetime,
        policy_decision: PolicyDecision,
    ) -> TaskRecord:
        run = self._run(run_id)
        now = _utc(now_utc)
        if run.status not in {RunStatus.DISPATCHING, RunStatus.IN_PROGRESS}:
            raise ValueError("run is not dispatching")
        if not isinstance(policy_decision, PolicyDecision) or policy_decision.status != DecisionStatus.ALLOW:
            record = self._task(run, task_id)
            self._set_task_state(record, TaskStatus.REJECTED)
            record.failure_reason = "POLICY_NOT_ALLOW"
            return record
        active = sum(r.status in {TaskStatus.DISPATCHED, TaskStatus.ACCEPTED, TaskStatus.RUNNING} for r in run.tasks.values())
        if active >= run.config.max_concurrency:
            raise ValueError("MAX_CONCURRENCY_REACHED")
        record = self._task(run, task_id)
        self._set_task_state(record, TaskStatus.DISPATCHED)
        record.attempt_count += 1
        record.started_at_utc = now
        record.deadline_utc = min(now + timedelta(seconds=run.config.task_timeout_seconds), run.deadline_utc)
        return record

    def accept_task(self, run_id: str, task_id: str) -> TaskRecord:
        record = self._task(self._run(run_id), task_id)
        self._set_task_state(record, TaskStatus.ACCEPTED)
        return record

    def start_task(self, run_id: str, task_id: str) -> TaskRecord:
        record = self._task(self._run(run_id), task_id)
        self._set_task_state(record, TaskStatus.RUNNING)
        return record

    def complete_task(
        self,
        run_id: str,
        task_id: str,
        result: Mapping[str, object],
        now_utc: datetime,
        *,
        with_warnings: bool = False,
    ) -> TaskRecord:
        record = self._task(self._run(run_id), task_id)
        now = _utc(now_utc)
        target = TaskStatus.SUCCEEDED_WITH_WARNINGS if with_warnings or record.warnings else TaskStatus.SUCCEEDED
        self._set_task_state(record, target)
        record.result = dict(result)
        record.completed_at_utc = now
        return record

    def fail_task(
        self,
        run_id: str,
        task_id: str,
        reason: str,
        failure_class: str,
        now_utc: datetime,
    ) -> TaskRecord:
        record = self._task(self._run(run_id), task_id)
        now = _utc(now_utc)
        self._set_task_state(record, TaskStatus.FAILED)
        record.failure_reason = reason
        record.failure_class = failure_class
        record.completed_at_utc = now
        return record

    def retry_task(self, run_id: str, task_id: str) -> TaskRecord:
        run = self._run(run_id)
        record = self._task(run, task_id)
        if record.status not in {TaskStatus.FAILED, TaskStatus.EXPIRED}:
            raise ValueError("only failed or expired tasks can be retried")
        if record.failure_class != "TRANSIENT":
            raise ValueError("NON_RETRYABLE_FAILURE_CLASS_OR_UNRECONCILED_TIMEOUT")
        if record.attempt_count >= record.spec.max_attempts or run.retries_used >= run.config.retry_budget:
            raise ValueError("RETRY_BUDGET_EXHAUSTED")
        record.status = TaskStatus.QUEUED
        record.started_at_utc = None
        record.deadline_utc = None
        record.completed_at_utc = None
        record.failure_reason = None
        record.failure_class = None
        record.result = None
        record.warnings.append("RETRIED_AFTER_TRANSIENT_FAILURE")
        run.retries_used += 1
        return record

    def reconcile_timeout(
        self,
        run_id: str,
        task_id: str,
        commit_status: str,
        *,
        result: Mapping[str, object] | None = None,
    ) -> TaskRecord:
        """Resolve an expired task before any retry of an uncertain write."""
        run = self._run(run_id)
        record = self._task(run, task_id)
        if record.status != TaskStatus.EXPIRED or record.failure_class != "TIMEOUT":
            raise ValueError("task is not an unreconciled timeout")
        if commit_status == "COMMITTED":
            record.status = TaskStatus.SUCCEEDED_WITH_WARNINGS
            record.result = dict(result or {"commit_reconciled": True})
            record.warnings.append("COMMIT_CONFIRMED_AFTER_TIMEOUT")
            return record
        if commit_status == "NOT_COMMITTED":
            record.failure_class = "TRANSIENT"
            return self.retry_task(run_id, task_id)
        raise ValueError("COMMIT_STATUS_UNVERIFIED")

    def check_deadlines(self, run_id: str, now_utc: datetime) -> tuple[str, ...]:
        run = self._run(run_id)
        now = _utc(now_utc)
        expired = []
        for task_id, record in run.tasks.items():
            if record.status in {TaskStatus.DISPATCHED, TaskStatus.ACCEPTED, TaskStatus.RUNNING} and record.deadline_utc and now >= record.deadline_utc:
                self._set_task_state(record, TaskStatus.EXPIRED)
                record.failure_class = "TIMEOUT"
                record.failure_reason = "MISSING_OR_LATE_AGENT_RESPONSE"
                record.completed_at_utc = now
                expired.append(task_id)
        if now >= run.deadline_utc and any(r.status not in TASK_TERMINAL for r in run.tasks.values()):
            run.status = RunStatus.RECOVERY_REQUIRED
        return tuple(expired)

    def finalize_run(
        self,
        run_id: str,
        *,
        manifest_persisted: bool,
        audit_finalized: bool,
    ) -> RunStatus:
        run = self._run(run_id)
        if run.status in RUN_TERMINAL:
            raise ValueError("terminal run state is immutable")
        if any(record.status not in TASK_TERMINAL for record in run.tasks.values()):
            raise ValueError("cannot finalize while tasks remain nonterminal")
        if run.status not in {RunStatus.DISPATCHING, RunStatus.IN_PROGRESS, RunStatus.AGGREGATING, RunStatus.FINALIZING}:
            raise ValueError("run has not reached aggregation")
        if run.status != RunStatus.AGGREGATING:
            if run.status in {RunStatus.DISPATCHING, RunStatus.IN_PROGRESS}:
                run.status = RunStatus.AGGREGATING
            run.status = RunStatus.FINALIZING
        else:
            run.status = RunStatus.FINALIZING
        if not manifest_persisted or not audit_finalized:
            run.status = RunStatus.RECOVERY_REQUIRED
            return run.status

        required = [r for r in run.tasks.values() if r.spec.required]
        optional = [r for r in run.tasks.values() if not r.spec.required]
        required_ok = all(r.status in TASK_SUCCESS for r in required)
        any_success = any(r.status in TASK_SUCCESS for r in run.tasks.values())
        any_warning = bool(run.warnings) or any(r.warnings or r.status == TaskStatus.SUCCEEDED_WITH_WARNINGS for r in run.tasks.values())
        optional_failed = any(r.status not in TASK_SUCCESS for r in optional)

        if required_ok:
            run.status = RunStatus.COMPLETED_WITH_WARNINGS if any_warning or optional_failed else RunStatus.COMPLETED
        else:
            run.status = RunStatus.PARTIAL if any_success else RunStatus.FAILED
        return run.status

    def create_recovery_run(self, parent_run_id: str, new_run_id: str, now_utc: datetime) -> WorkflowRun:
        parent = self._run(parent_run_id)
        if parent.status not in {RunStatus.RECOVERY_REQUIRED, RunStatus.PARTIAL, RunStatus.FAILED}:
            raise ValueError("parent run is not eligible for recovery")
        return self.create_run(
            new_run_id, parent.config, parent.task_specs, now_utc,
            parent_run_id=parent.run_id,
        )

    def _run(self, run_id: str) -> WorkflowRun:
        if run_id not in self.runs:
            raise KeyError(f"unknown run {run_id}")
        return self.runs[run_id]

    @staticmethod
    def _task(run: WorkflowRun, task_id: str) -> TaskRecord:
        if task_id not in run.tasks:
            raise KeyError(f"unknown task {task_id}")
        return run.tasks[task_id]

    @staticmethod
    def _set_task_state(record: TaskRecord, target: TaskStatus) -> None:
        if record.status in TASK_TERMINAL:
            raise ValueError("terminal task state is immutable")
        if target not in TASK_TRANSITIONS.get(record.status, set()):
            raise ValueError(f"illegal task transition {record.status.value}->{target.value}")
        record.status = target

    @staticmethod
    def _assert_acyclic(specs: Sequence[TaskSpec]) -> None:
        graph = {s.task_id: [d.task_id for d in s.dependencies if d.kind != DependencyType.INDEPENDENT] for s in specs}
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(node: str) -> None:
            if node in visiting:
                raise ValueError("DEPENDENCY_CYCLE")
            if node in visited:
                return
            visiting.add(node)
            for nxt in graph[node]:
                visit(nxt)
            visiting.remove(node)
            visited.add(node)

        for node in graph:
            visit(node)
