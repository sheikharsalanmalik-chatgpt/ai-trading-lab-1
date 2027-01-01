from datetime import datetime, timezone
import hashlib
import json

from atl_core.adapters import AdapterGateway, AdapterRegistration, ReplayV02Adapter
from atl_core.auth import HMACIdentityVerifier
from atl_core.contracts import HandoffEnvelope
from atl_core.executable import ExecutableStep, ExecutableWorkflow, WorkflowExecutionReport, WorkflowOrchestrator
from atl_core.governance import ApprovalStore, approval_scope
from atl_core.integration import WorkflowHandoffCoordinator
from atl_core.messaging import MessageBus
from atl_core.monitoring import PhoneNotificationOutbox, WorkflowMonitor
from atl_core.policy import ActionClass, AuthorizationPolicy
from atl_core.recovery import RecoveryAction, RecoveryController
from atl_core.runtime import ControlledRuntime, WorkerRegistration, WorkerRegistry
from atl_core.workflow import WorkflowLedger, WorkflowStatus
from atl_replay.ledger import ReplayEvent


def now_utc():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def build_core(database):
    ledger = WorkflowLedger(database)
    bus = MessageBus(database)
    workers = WorkerRegistry()
    runtime = ControlledRuntime(ledger, AuthorizationPolicy(), workers)
    outbox = PhoneNotificationOutbox(database)
    monitor = WorkflowMonitor(ledger, outbox)
    return ledger, bus, workers, runtime, outbox, monitor


def test_end_to_end_workflow_to_message_bus_consumer_and_audit(tmp_path):
    database = str(tmp_path / "atl-e2e.sqlite")
    ledger, bus, workers, runtime, outbox, monitor = build_core(database)
    workers.register(WorkerRegistration(
        "market-research", "summarize", ActionClass.RESEARCH,
        lambda payload, key: {"summary": payload["inputs"]["topic"], "confidence": 0.82},
        replay_safe=True,
    ))
    observed_upstream = []
    def risk_check(payload, key):
        upstream = bus.claim("reporting-consumer", worker_id="risk-worker", limit=1)
        observed_upstream.extend(item.envelope.payload["step_id"] for item in upstream)
        for item in upstream:
            bus.acknowledge("reporting-consumer", item.message_id, worker_id="risk-worker")
        return {"risk_gate": "PASS", "checks": 7, "upstream_handoffs": len(upstream)}

    workers.register(WorkerRegistration(
        "risk-review", "check", ActionClass.SIMULATION,
        risk_check, replay_safe=True,
    ))
    bus.subscribe("reporting-consumer", record_types=("workflow_step_result", "workflow_run_summary"))
    workflow = ExecutableWorkflow("synthetic-research-flow", "1.0", (
        ExecutableStep("research", "market-research", "summarize", payload={"topic": "synthetic"}),
        ExecutableStep("risk", "risk-review", "check", depends_on=("research",), action=ActionClass.SIMULATION),
    ))

    coordinator = WorkflowHandoffCoordinator(WorkflowOrchestrator(runtime, max_workers=2), bus)
    publication = coordinator.execute_and_publish(workflow)
    report = publication.execution
    failure_events = [
        json.loads(event["payload_json"]) for event in ledger.events(report.run_id)
        if event["event_type"] == "task.failed"
    ]
    assert report.status is WorkflowStatus.COMPLETED, (report.task_states, failure_events)
    assert report.results["risk"]["risk_gate"] == "PASS"
    assert observed_upstream == ["research"]  # Downstream worker received the upstream handoff before it ran.
    assert len(publication.published_message_ids) == 3
    assert publication.summary_published is True

    deliveries = bus.claim("reporting-consumer", worker_id="reporting-worker", limit=10)
    assert len(deliveries) == 2
    assert {item.envelope.record_type for item in deliveries} == {
        "workflow_step_result", "workflow_run_summary"
    }
    assert [item.envelope.payload["step_id"] for item in deliveries
            if item.envelope.record_type == "workflow_step_result"] == ["risk"]
    for item in deliveries:
        bus.acknowledge("reporting-consumer", item.message_id, worker_id="reporting-worker")
    first_events = bus.delivery_events("reporting-consumer", next(
        json.loads(event["payload_json"])["message_id"] for event in ledger.events(report.run_id)
        if event["event_type"] == "handoff.published" and
        json.loads(event["payload_json"]).get("step_id") == "research"
    ))
    assert any(event["event_type"] == "DELIVERY_ACKNOWLEDGED" for event in first_events)
    assert ledger.verify_chain(report.run_id)
    assert monitor.snapshot(report.run_id).status == "COMPLETED"
    assert outbox.pending() == []
    ledger.close()
    bus.close()
    outbox.close()


def test_stage5_replay_adapter_passes_authenticated_gateway_then_bus(tmp_path):
    database = str(tmp_path / "atl-stage5-adapter.sqlite")
    ledger, bus, workers, runtime, outbox, monitor = build_core(database)
    event = ReplayEvent(
        replay_version="0.2", family="Trend Reversal", horizon_hours=24,
        symbol="BTCUSDT", signal_time_ms=1798761600000, entry_time_ms=None,
        exit_time_ms=None, status="SIGNAL_ONLY", rejection_reason=None,
        raw_entry=None, raw_exit=None, stop=None, target=None, exit_reason=None,
        gross_return=None, net_return=None, fee_bps_per_side=10,
        slippage_bps_per_side=5, btc_regime="Bull", asset_volatility_regime="Normal",
        btc_benchmark_return=None, eth_benchmark_return=None, dataset_hash="a" * 64,
    )
    adapter = ReplayV02Adapter([event], run_id="stage5-synthetic-run", exported_at_utc=now_utc())
    envelope = adapter.export_records()[0]

    verifier = HMACIdentityVerifier(
        b"test-signing-secret-32-bytes-long!!",
        issuer="atl-test-idp", audience="ai-trading-lab",
    )
    approvals = ApprovalStore(database, verifier=verifier)
    scope = "0.1.0|replay_event"
    token = verifier.issue_token(
        subject="operator-1",
        scopes=(approval_scope("atl_replay", "enable_adapter", scope),),
        lifetime_seconds=3600, auth_method="webauthn",
    )
    approvals.record(
        subject_id="atl_replay", action="enable_adapter", scope=scope,
        decision="APPROVED", identity_token=token,
        rationale="synthetic integration test only", policy_version="test-policy-1",
    )
    gateway = AdapterGateway(approvals)
    gateway.register(AdapterRegistration("atl_replay", "0.1.0", True, ("replay_event",)))
    accepted = gateway.accept(envelope)
    bus.subscribe("stage5-audit-consumer", record_types=("replay_event",), source_engines=("atl_replay",))
    bus.publish(accepted, idempotency_key="stage5-replay-event-1")

    delivery = bus.claim("stage5-audit-consumer", worker_id="audit-worker")[0]
    assert delivery.envelope.payload["replay_version"] == "0.2"
    assert delivery.envelope.payload["symbol"] == "BTCUSDT"
    bus.acknowledge("stage5-audit-consumer", delivery.message_id, worker_id="audit-worker")
    approvals.close()
    ledger.close()
    bus.close()
    outbox.close()


def test_interrupted_workflow_recovers_safely_then_publishes_recovered_result(tmp_path):
    database = str(tmp_path / "atl-recovery-e2e.sqlite")
    ledger, bus, workers, runtime, outbox, monitor = build_core(database)
    calls = []
    workers.register(WorkerRegistration(
        "research", "recoverable", ActionClass.RESEARCH,
        lambda payload, key: (calls.append(key) or {"recovered": payload["inputs"]["seed"] + 1}),
        replay_safe=True,
    ))
    bus.subscribe("downstream", record_types=("workflow_step_result",))
    workflow = ExecutableWorkflow("recovery-flow", "1.0", (
        ExecutableStep("one", "research", "recoverable", payload={"seed": 41}),
    ))
    run = ledger.create_run("recovery-flow@1.0")
    ledger.transition(run.run_id, WorkflowStatus.RUNNING, idempotency_key="test:start")
    task_payload = {"inputs": {"seed": 41}, "dependency_results": {}}
    task = runtime.submit(
        run_id=run.run_id, engine_id="research", operation="recoverable",
        idempotency_key="orchestrator:recovery-flow:one",
        input_payload=task_payload, workflow_step_id="one",
    )
    runtime.prepare(task, task_payload)  # Durable start exists; simulate process loss before completion.

    controller = RecoveryController(runtime)
    inspected = controller.recover(workflow, run.run_id, auto_resume=False)
    assert inspected.decisions[0].action is RecoveryAction.SAFE_TO_REPLAY
    recovered = controller.recover(workflow, run.run_id, auto_resume=True)
    assert recovered.status is WorkflowStatus.COMPLETED
    assert calls == [task.idempotency_key]

    report = WorkflowExecutionReport(
        run_id=run.run_id, workflow_id=workflow.workflow_id, workflow_version=workflow.version,
        status=recovered.status, task_states={"one": "COMPLETED"},
        results={"one": {"recovered": 42}},
        started_at_utc=now_utc(), finished_at_utc=now_utc(), elapsed_seconds=0.0,
    )
    publication = WorkflowHandoffCoordinator(WorkflowOrchestrator(runtime), bus).publish_report(workflow, report)
    assert publication.summary_published is True
    assert publication.failed_step_ids == ()
    delivery = bus.claim("downstream", worker_id="downstream-worker")[0]
    assert delivery.envelope.payload["result"] == {"recovered": 42}
    bus.acknowledge("downstream", delivery.message_id, worker_id="downstream-worker")
    assert monitor.snapshot(run.run_id).chain_valid is True
    ledger.close()
    bus.close()
    outbox.close()


def test_external_execution_remains_blocked_across_workflow_and_handoff_boundary(tmp_path):
    database = str(tmp_path / "atl-execution-block.sqlite")
    ledger, bus, workers, runtime, outbox, monitor = build_core(database)
    bus.subscribe("consumer", record_types=("workflow_step_result",))
    workflow = ExecutableWorkflow("execution-denied", "1.0", (
        ExecutableStep(
            "place-order", "broker", "submit-order",
            action=ActionClass.EXECUTION,
            payload={"symbol": "BTCUSDT", "side": "BUY"},
        ),
    ))
    publication = WorkflowHandoffCoordinator(WorkflowOrchestrator(runtime), bus).execute_and_publish(workflow)
    report = publication.execution
    assert report.status is WorkflowStatus.PARTIAL
    assert report.task_states["place-order"] == "BLOCKED"
    assert publication.summary_published is True
    assert bus.claim("consumer", worker_id="consumer-worker") == []
    assert monitor.snapshot(report.run_id).chain_valid is True
    ledger.close()
    bus.close()
    outbox.close()

def test_handoff_publication_retry_is_idempotent_and_does_not_duplicate_messages(tmp_path):
    database = str(tmp_path / "atl-handoff-retry.sqlite")
    ledger, bus, workers, runtime, outbox, monitor = build_core(database)
    workers.register(WorkerRegistration(
        "research", "summarize", ActionClass.RESEARCH,
        lambda payload, key: {"summary": "ready"}, replay_safe=True,
    ))
    bus.subscribe("retry-consumer", record_types=("workflow_step_result", "workflow_run_summary"))
    workflow = ExecutableWorkflow("retry-publication", "1.0", (
        ExecutableStep("one", "research", "summarize"),
    ))
    execution = WorkflowOrchestrator(runtime).execute(workflow)

    class FailOnceBus:
        def __init__(self, inner):
            self.inner = inner
            self.fail = True
        def publish(self, envelope, *, idempotency_key):
            if self.fail and envelope.record_type == "workflow_step_result":
                self.fail = False
                raise RuntimeError("synthetic bus interruption")
            return self.inner.publish(envelope, idempotency_key=idempotency_key)

    first = WorkflowHandoffCoordinator(
        WorkflowOrchestrator(runtime), FailOnceBus(bus)
    ).publish_report(workflow, execution)
    assert first.failed_step_ids == ("one",)
    assert first.summary_published is True

    retry = WorkflowHandoffCoordinator(
        WorkflowOrchestrator(runtime), bus
    ).publish_report(workflow, execution)
    assert retry.failed_step_ids == ()
    assert retry.summary_published is True
    deliveries = bus.claim("retry-consumer", worker_id="consumer", limit=10)
    assert len(deliveries) == 2
    assert {item.envelope.record_type for item in deliveries} == {
        "workflow_step_result", "workflow_run_summary"
    }
    assert ledger.verify_chain(execution.run_id)
    ledger.close()
    bus.close()
    outbox.close()

def test_failed_step_handoff_blocks_dependents_until_recovery(tmp_path):
    database = str(tmp_path / "atl-handoff-gate.sqlite")
    ledger, bus, workers, runtime, outbox, monitor = build_core(database)
    downstream_calls = []
    workers.register(WorkerRegistration(
        "research", "produce", ActionClass.RESEARCH,
        lambda payload, key: {"evidence": "synthetic-result"}, replay_safe=True,
    ))
    workers.register(WorkerRegistration(
        "risk-review", "consume", ActionClass.SIMULATION,
        lambda payload, key: (downstream_calls.append(key) or {"reviewed": True}),
        replay_safe=True,
    ))
    bus.subscribe("handoff-consumer", record_types=("workflow_step_result", "workflow_run_summary"))
    workflow = ExecutableWorkflow("handoff-gate", "1.0", (
        ExecutableStep("source", "research", "produce"),
        ExecutableStep(
            "dependent", "risk-review", "consume", depends_on=("source",),
            action=ActionClass.SIMULATION,
        ),
    ))

    class FailFirstStepPublication:
        def __init__(self, inner):
            self.inner = inner
            self.failed = False
        def publish(self, envelope, *, idempotency_key):
            if not self.failed and envelope.record_type == "workflow_step_result":
                self.failed = True
                raise RuntimeError("temporary handoff outage")
            return self.inner.publish(envelope, idempotency_key=idempotency_key)

    coordinator = WorkflowHandoffCoordinator(
        WorkflowOrchestrator(runtime), FailFirstStepPublication(bus)
    )
    first = coordinator.execute_and_publish(workflow)
    assert first.execution.status is WorkflowStatus.RECOVERY_REQUIRED
    assert first.execution.task_states["source"] == "RECOVERY_REQUIRED"
    assert first.execution.task_states["dependent"] == "SKIPPED"
    assert downstream_calls == []  # The dependent worker did not run without its prerequisite handoff.
    assert first.failed_step_ids == ()  # publish_report retried the transient failure successfully.

    recovered = RecoveryController(runtime).recover(
        workflow, first.execution.run_id, auto_resume=True
    )
    assert recovered.status is WorkflowStatus.COMPLETED
    assert downstream_calls
    recovered_report = WorkflowExecutionReport(
        run_id=first.execution.run_id, workflow_id=workflow.workflow_id,
        workflow_version=workflow.version, status=recovered.status,
        task_states={"source": "COMPLETED", "dependent": "COMPLETED"},
        results={"source": {"evidence": "synthetic-result"}, "dependent": {"reviewed": True}},
        started_at_utc=now_utc(), finished_at_utc=now_utc(), elapsed_seconds=0.0,
    )
    second = coordinator.publish_report(workflow, recovered_report)
    assert second.summary_published is True
    assert second.failed_step_ids == ()
    deliveries = bus.claim("handoff-consumer", worker_id="consumer", limit=10)
    assert len(deliveries) == 4  # Initial summary, source result, recovered dependent result, recovery summary.
    summary_statuses = {
        item.envelope.payload["workflow_status"]
        for item in deliveries if item.envelope.record_type == "workflow_run_summary"
    }
    assert summary_statuses == {"RECOVERY_REQUIRED", "COMPLETED"}
    assert ledger.verify_chain(first.execution.run_id)
    ledger.close()
    bus.close()
    outbox.close()
