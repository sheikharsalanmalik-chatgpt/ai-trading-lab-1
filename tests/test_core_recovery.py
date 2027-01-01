from atl_core.executable import ExecutableStep, ExecutableWorkflow
from atl_core.policy import ActionClass, AuthorizationPolicy
from atl_core.recovery import RecoveryAction, RecoveryController
from atl_core.runtime import ControlledRuntime, WorkerRegistration, WorkerRegistry
from atl_core.workflow import WorkflowLedger, WorkflowStatus


def make_runtime(registrations):
    ledger = WorkflowLedger()
    workers = WorkerRegistry()
    for registration in registrations:
        workers.register(registration)
    runtime = ControlledRuntime(ledger, AuthorizationPolicy(), workers)
    return ledger, runtime


def start_run(ledger, workflow):
    run = ledger.create_run(f"{workflow.workflow_id}@{workflow.version}")
    ledger.transition(run.run_id, WorkflowStatus.RUNNING, idempotency_key="test:start")
    return run.run_id


def test_recovery_replays_only_explicitly_replay_safe_started_work():
    calls = []
    def handler(payload, key):
        calls.append(key)
        return {"value": payload["inputs"]["seed"]}

    ledger, runtime = make_runtime([
        WorkerRegistration("research", "calculate", ActionClass.RESEARCH, handler, replay_safe=True)
    ])
    workflow = ExecutableWorkflow("recover-one", "1.0", (
        ExecutableStep("one", "research", "calculate", payload={"seed": 17}),
    ))
    run_id = start_run(ledger, workflow)
    payload = {"inputs": {"seed": 17}, "dependency_results": {}}
    task = runtime.submit(
        run_id=run_id, engine_id="research", operation="calculate",
        idempotency_key="orchestrator:recover-one:one", input_payload=payload, workflow_step_id="one",
    )
    runtime.prepare(task, payload)  # Simulate a process interruption after durable start.
    controller = RecoveryController(runtime)

    inspection = controller.recover(workflow, run_id, auto_resume=False)
    assert inspection.decisions[0].action is RecoveryAction.SAFE_TO_REPLAY
    assert inspection.status is WorkflowStatus.RECOVERY_REQUIRED

    recovered = controller.recover(workflow, run_id, auto_resume=True)
    assert recovered.status is WorkflowStatus.COMPLETED
    assert recovered.resumed_steps == ("one",)
    assert calls == [task.idempotency_key]
    events = ledger.events(run_id)
    assert any(event["event_type"] == "task.replay_authorized" for event in events)
    starts = [event for event in events if event["event_type"] == "task.started"]
    assert len(starts) == 2


def test_recovery_never_replays_a_worker_without_explicit_replay_safety():
    calls = []
    def handler(payload, key):
        calls.append(key)
        return {"value": 1}

    ledger, runtime = make_runtime([
        WorkerRegistration("research", "unsafe", ActionClass.RESEARCH, handler, replay_safe=False)
    ])
    workflow = ExecutableWorkflow("manual-review", "1.0", (
        ExecutableStep("one", "research", "unsafe"),
    ))
    run_id = start_run(ledger, workflow)
    payload = {"inputs": {}, "dependency_results": {}}
    task = runtime.submit(
        run_id=run_id, engine_id="research", operation="unsafe",
        idempotency_key="orchestrator:manual-review:one", input_payload=payload, workflow_step_id="one",
    )
    runtime.prepare(task, payload)

    report = RecoveryController(runtime).recover(workflow, run_id, auto_resume=True)
    assert report.status is WorkflowStatus.RECOVERY_REQUIRED
    assert report.manual_review_steps == ("one",)
    assert calls == []


def test_recovery_resumes_never_started_tasks_and_rebuilds_dependency_inputs():
    calls = []
    def first(payload, key):
        return {"value": payload["inputs"]["seed"] + 1}
    def second(payload, key):
        calls.append(payload["dependency_results"]["first"]["value"])
        return {"combined": calls[-1] * 3}

    ledger, runtime = make_runtime([
        WorkerRegistration("research", "first", ActionClass.RESEARCH, first, replay_safe=True),
        WorkerRegistration("research", "second", ActionClass.RESEARCH, second, replay_safe=False),
    ])
    workflow = ExecutableWorkflow("recover-dag", "1.0", (
        ExecutableStep("first", "research", "first", payload={"seed": 4}),
        ExecutableStep("second", "research", "second", depends_on=("first",)),
    ))
    run_id = start_run(ledger, workflow)
    first_payload = {"inputs": {"seed": 4}, "dependency_results": {}}
    first_task = runtime.submit(
        run_id=run_id, engine_id="research", operation="first",
        idempotency_key="orchestrator:recover-dag:first", input_payload=first_payload, workflow_step_id="first",
    )
    runtime.prepare(first_task, first_payload)  # Interrupted first step.
    # The dependent task was never submitted before the interruption.

    report = RecoveryController(runtime).recover(workflow, run_id, auto_resume=True)
    assert report.status is WorkflowStatus.COMPLETED
    assert report.resumed_steps == ("first", "second")
    assert calls == [5]

def test_repeated_recovery_tracks_latest_submission_by_stable_step_id():
    calls = []
    def handler(payload, key):
        calls.append(key)
        return {"done": True}

    ledger, runtime = make_runtime([
        WorkerRegistration("research", "work", ActionClass.RESEARCH, handler, replay_safe=True)
    ])
    workflow = ExecutableWorkflow("repeat-recovery", "1.0", (
        ExecutableStep("one", "research", "work"),
    ))
    run_id = start_run(ledger, workflow)
    payload = {"inputs": {}, "dependency_results": {}}
    original = runtime.submit(
        run_id=run_id, engine_id="research", operation="work",
        idempotency_key="orchestrator:repeat-recovery:one",
        input_payload=payload, workflow_step_id="one",
    )
    runtime.record_cancelled(original, "simulated cancellation before first start")
    ledger.transition(run_id, WorkflowStatus.RECOVERY_REQUIRED, idempotency_key="recovery-required")

    recovery_task = runtime.submit(
        run_id=run_id, engine_id="research", operation="work",
        idempotency_key="orchestrator:repeat-recovery:one:recovery:previous",
        input_payload=payload, workflow_step_id="one",
    )
    runtime.prepare(recovery_task, payload)  # Simulate interruption during a previous recovery attempt.

    controller = RecoveryController(runtime)
    inspection = controller.inspect_run(workflow, run_id)
    assert inspection[0].task_id == recovery_task.task_id
    assert inspection[0].action is RecoveryAction.SAFE_TO_REPLAY

    report = controller.recover(workflow, run_id, auto_resume=True)
    assert report.status is WorkflowStatus.COMPLETED
    submitted = [event for event in ledger.events(run_id) if event["event_type"] == "task.submitted"]
    assert len(submitted) == 2
    assert calls == [recovery_task.idempotency_key]
