import math
import threading
import time

import pytest

from atl_core.executable import (
    CancellationToken,
    ExecutableStep,
    ExecutableWorkflow,
    WorkflowOrchestrator,
)
from atl_core.observability import build_run_report
from atl_core.policy import ActionClass, AuthorizationPolicy
from atl_core.runtime import ControlledRuntime, WorkerRegistration, WorkerRegistry
from atl_core.workflow import WorkflowLedger, WorkflowStatus


def runtime_with_workers(registrations=()):
    ledger = WorkflowLedger()
    workers = WorkerRegistry()
    for registration in registrations:
        workers.register(registration)
    runtime = ControlledRuntime(ledger, AuthorizationPolicy(), workers)
    return ledger, runtime


def test_sequential_workflow_passes_dependency_results_and_completes():
    ledger, runtime = runtime_with_workers([
        WorkerRegistration("research", "first", ActionClass.RESEARCH,
                           lambda payload, key: {"value": payload["inputs"]["seed"] + 1}),
        WorkerRegistration("research", "second", ActionClass.RESEARCH,
                           lambda payload, key: {
                               "combined": payload["dependency_results"]["first"]["value"] * 2
                           }),
    ])
    workflow = ExecutableWorkflow("sequential", "1.0", (
        ExecutableStep("first", "research", "first", payload={"seed": 4}),
        ExecutableStep("second", "research", "second", depends_on=("first",)),
    ))
    report = WorkflowOrchestrator(runtime).execute(workflow)
    assert report.status is WorkflowStatus.COMPLETED
    assert report.results["second"] == {"combined": 10}
    assert ledger.get_run(report.run_id).status is WorkflowStatus.COMPLETED
    event_types = [event["event_type"] for event in ledger.events(report.run_id)]
    assert event_types.count("task.lease_acquired") == 2
    assert event_types.count("task.lease_released") == 2


def test_independent_steps_run_in_parallel_with_a_bounded_worker_count():
    lock = threading.Lock()
    active = 0
    peak = 0

    def handler(payload, key):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {"step": payload["inputs"]["step"]}

    ledger, runtime = runtime_with_workers([
        WorkerRegistration("research", "work", ActionClass.RESEARCH, handler)
    ])
    steps = tuple(
        ExecutableStep(f"step-{i}", "research", "work", payload={"step": i})
        for i in range(4)
    )
    report = WorkflowOrchestrator(runtime, max_workers=2).execute(
        ExecutableWorkflow("parallel", "1.0", steps)
    )
    assert report.status is WorkflowStatus.COMPLETED
    assert len(report.results) == 4
    assert peak == 2
    assert ledger.get_run(report.run_id).status is WorkflowStatus.COMPLETED


def test_failed_dependency_is_skipped_but_independent_work_can_finish():
    def fail(payload, key):
        raise RuntimeError("synthetic worker failure")

    ledger, runtime = runtime_with_workers([
        WorkerRegistration("research", "fail", ActionClass.RESEARCH, fail),
        WorkerRegistration("research", "ok", ActionClass.RESEARCH, lambda payload, key: {"ok": True}),
    ])
    workflow = ExecutableWorkflow("failure-path", "1.0", (
        ExecutableStep("failed", "research", "fail"),
        ExecutableStep("dependent", "research", "ok", depends_on=("failed",)),
        ExecutableStep("independent", "research", "ok"),
    ))
    report = WorkflowOrchestrator(runtime, max_workers=2).execute(workflow)
    assert report.status is WorkflowStatus.PARTIAL
    assert report.task_states["failed"] == "FAILED"
    assert report.task_states["dependent"] == "SKIPPED"
    assert report.task_states["independent"] == "COMPLETED"
    assert build_run_report(ledger, report.run_id).task_states["SKIPPED"] == 1


def test_execution_action_is_blocked_and_never_dispatched():
    ledger, runtime = runtime_with_workers()
    workflow = ExecutableWorkflow("blocked", "1.0", (
        ExecutableStep("trade", "broker", "place-order", action=ActionClass.EXECUTION),
    ))
    report = WorkflowOrchestrator(runtime).execute(workflow)
    assert report.status is WorkflowStatus.PARTIAL
    assert report.task_states["trade"] == "BLOCKED"
    assert ledger.get_run(report.run_id).status is WorkflowStatus.PARTIAL


def test_cycle_is_rejected_before_a_workflow_run_is_created():
    ledger, runtime = runtime_with_workers()
    workflow = ExecutableWorkflow("cycle", "1.0", (
        ExecutableStep("a", "research", "x", depends_on=("b",)),
        ExecutableStep("b", "research", "x", depends_on=("a",)),
    ))
    with pytest.raises(ValueError, match="cycle"):
        WorkflowOrchestrator(runtime).execute(workflow)
    assert ledger._db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0


def test_cancellation_before_start_cancels_all_pending_steps():
    calls = []
    ledger, runtime = runtime_with_workers([
        WorkerRegistration("research", "work", ActionClass.RESEARCH,
                           lambda payload, key: (calls.append(key) or {"ok": True})),
    ])
    token = CancellationToken()
    token.cancel()
    workflow = ExecutableWorkflow("cancelled", "1.0", (
        ExecutableStep("one", "research", "work"),
        ExecutableStep("two", "research", "work"),
    ))
    report = WorkflowOrchestrator(runtime).execute(workflow, cancellation=token)
    assert report.status is WorkflowStatus.CANCELLED
    assert set(report.task_states.values()) == {"CANCELLED"}
    assert calls == []
    assert build_run_report(ledger, report.run_id).task_states["CANCELLED"] == 2


def test_step_timeout_requires_recovery_and_is_not_automatically_replayed():
    finished = threading.Event()
    calls = []

    def slow(payload, key):
        calls.append(key)
        time.sleep(0.12)
        finished.set()
        return {"finished": True}

    ledger, runtime = runtime_with_workers([
        WorkerRegistration("research", "slow", ActionClass.RESEARCH, slow),
    ])
    workflow = ExecutableWorkflow("timeout", "1.0", (
        ExecutableStep("slow", "research", "slow", timeout_seconds=0.01),
    ))
    report = WorkflowOrchestrator(runtime).execute(workflow)
    assert report.status is WorkflowStatus.RECOVERY_REQUIRED
    assert report.task_states["slow"] == "RECOVERY_REQUIRED"
    assert finished.wait(1)
    event_types = [event["event_type"] for event in ledger.events(report.run_id)]
    assert "task.lease_abandoned" in event_types
    assert len(calls) == 1
    event_types = [event["event_type"] for event in ledger.events(report.run_id)]
    assert "task.lease_acquired" in event_types
    assert "task.lease_expired" in event_types
    assert build_run_report(ledger, report.run_id).task_states["RECOVERY_REQUIRED"] == 1


def test_workflow_timeout_and_invalid_run_id_fail_closed():
    finished = threading.Event()

    def slow(payload, key):
        time.sleep(0.12)
        finished.set()
        return {"finished": True}

    ledger, runtime = runtime_with_workers([
        WorkerRegistration("research", "ok", ActionClass.RESEARCH, lambda payload, key: {"ok": True}),
        WorkerRegistration("research", "slow", ActionClass.RESEARCH, slow),
    ])
    orchestrator = WorkflowOrchestrator(runtime)
    workflow = ExecutableWorkflow("timeout-check", "1.0", (
        ExecutableStep("one", "research", "ok"),
    ))
    with pytest.raises(ValueError, match="run_id"):
        orchestrator.execute(workflow, run_id=" ")
    with pytest.raises(ValueError, match="positive"):
        orchestrator.execute(workflow, timeout_seconds=math.nan)

    global_timeout = ExecutableWorkflow("global-timeout", "1.0", (
        ExecutableStep("slow", "research", "slow"),
    ))
    report = orchestrator.execute(global_timeout, timeout_seconds=0.01)
    assert report.status is WorkflowStatus.RECOVERY_REQUIRED
    assert report.task_states["slow"] == "RECOVERY_REQUIRED"
    assert finished.wait(1)


def test_orchestrator_rejects_invalid_parallelism_and_non_finite_step_timeout():
    ledger, runtime = runtime_with_workers()
    with pytest.raises(ValueError, match="max_workers"):
        WorkflowOrchestrator(runtime, max_workers=0)
    with pytest.raises(ValueError, match="timeout_seconds"):
        ExecutableStep("bad", "research", "work", timeout_seconds=float("inf"))


def test_orchestrator_does_not_resume_a_non_queued_run_implicitly():
    ledger, runtime = runtime_with_workers([
        WorkerRegistration("research", "ok", ActionClass.RESEARCH, lambda payload, key: {"ok": True}),
    ])
    run = ledger.create_run("resume@1.0", run_id="existing-run")
    ledger.transition(run.run_id, WorkflowStatus.RUNNING, idempotency_key="already-started")
    workflow = ExecutableWorkflow("resume", "1.0", (
        ExecutableStep("one", "research", "ok"),
    ))
    with pytest.raises(ValueError, match="QUEUED"):
        WorkflowOrchestrator(runtime).execute(workflow, run_id="existing-run")
