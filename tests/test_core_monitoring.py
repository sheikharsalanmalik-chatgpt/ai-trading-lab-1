from datetime import datetime, timedelta, timezone

from atl_core.monitoring import PhoneNotificationOutbox, WorkflowMonitor
from atl_core.workflow import WorkflowLedger, WorkflowStatus


class FakeClock:
    def __init__(self, value):
        self.value = value
    def __call__(self):
        return self.value
    def set(self, value):
        self.value = value


class FakePhoneSink:
    def __init__(self):
        self.sent = []
    def send_phone_notification(self, notification_id, *, title, body, severity):
        self.sent.append((notification_id, title, body, severity))


def test_monitor_builds_run_health_snapshot_and_phone_alert(tmp_path):
    path = str(tmp_path / "monitor.sqlite")
    now = datetime.now(timezone.utc)
    clock = FakeClock(now)
    ledger = WorkflowLedger(path)
    run = ledger.create_run("monitor-test@1.0")
    ledger.transition(run.run_id, WorkflowStatus.RUNNING, idempotency_key="start")
    ledger.append_event(
        run.run_id, "task.failed",
        {"task_id": "task-1", "attempt": 1, "error_type": "RuntimeError", "message": "synthetic failure"},
        idempotency_key="task-1:failed:1",
    )
    ledger.transition(run.run_id, WorkflowStatus.FAILED, idempotency_key="failed", reason="test failure")
    outbox = PhoneNotificationOutbox(path, clock=clock)
    monitor = WorkflowMonitor(ledger, outbox, clock=clock)

    snapshot = monitor.snapshot(run.run_id)
    assert snapshot.status == "FAILED"
    assert snapshot.task_state_counts["FAILED"] == 1
    assert snapshot.failed_task_messages == ("RuntimeError: synthetic failure",)
    assert snapshot.chain_valid is True

    ids = monitor.enqueue_phone_alerts()
    assert len(ids) == 1
    notification = outbox.get(ids[0])
    assert notification["channel"] == "PHONE"
    assert notification["severity"] == "ERROR"
    assert len(monitor.enqueue_phone_alerts()) == 1  # Same latest event is deduplicated.

    sink = FakePhoneSink()
    assert outbox.dispatch_pending(sink) == {"delivered": 1, "failed": 0}
    assert len(sink.sent) == 1
    assert outbox.get(ids[0])["status"] == "DELIVERED"
    assert [event["event_type"] for event in outbox.events(ids[0])] == ["ENQUEUED", "DELIVERED"]
    ledger.close()
    outbox.close()


def test_monitor_detects_stale_running_workflow_and_summarizes_status(tmp_path):
    path = str(tmp_path / "stale.sqlite")
    now = datetime.now(timezone.utc)
    clock = FakeClock(now)
    ledger = WorkflowLedger(path)
    run = ledger.create_run("stale-test@1.0")
    ledger.transition(run.run_id, WorkflowStatus.RUNNING, idempotency_key="start")
    outbox = PhoneNotificationOutbox(path, clock=clock)
    monitor = WorkflowMonitor(ledger, outbox, clock=clock)

    clock.set(now + timedelta(minutes=10))
    assert monitor.stale_runs(older_than_seconds=300) == (run.run_id,)
    summary = monitor.summary(stale_after_seconds=300)
    assert summary.run_count == 1
    assert summary.status_counts["RUNNING"] == 1
    assert summary.stale_running_run_ids == (run.run_id,)
    notification_ids = monitor.enqueue_phone_alerts(stale_after_seconds=300)
    assert len(notification_ids) == 1
    assert outbox.get(notification_ids[0])["severity"] == "WARNING"
    ledger.close()
    outbox.close()


def test_phone_outbox_retries_failed_delivery_with_audited_history(tmp_path):
    path = str(tmp_path / "phone-outbox.sqlite")
    outbox = PhoneNotificationOutbox(path)
    notification_id = outbox.enqueue(
        dedupe_key="run:event:FAILED", run_id="run", severity="CRITICAL",
        title="Workflow needs attention", body="Recovery is required",
    )

    class BrokenSink:
        def send_phone_notification(self, notification_id, *, title, body, severity):
            raise RuntimeError("push provider unavailable")

    assert outbox.dispatch_pending(BrokenSink()) == {"delivered": 0, "failed": 1}
    assert outbox.get(notification_id)["status"] == "FAILED"
    outbox.retry_failed(notification_id, reason="provider restored")
    sink = FakePhoneSink()
    assert outbox.dispatch_pending(sink) == {"delivered": 1, "failed": 0}
    assert outbox.get(notification_id)["status"] == "DELIVERED"
    event_types = [event["event_type"] for event in outbox.events(notification_id)]
    assert event_types == ["ENQUEUED", "FAILED", "RETRY_REQUESTED", "DELIVERED"]
    outbox.close()

def test_workflow_activity_refreshes_stale_run_clock(tmp_path):
    path = str(tmp_path / "activity.sqlite")
    ledger = WorkflowLedger(path)
    run = ledger.create_run("active-test@1.0")
    ledger.transition(run.run_id, WorkflowStatus.RUNNING, idempotency_key="start")
    ledger.append_event(run.run_id, "worker.heartbeat", {"worker_id": "worker-1"}, idempotency_key="heartbeat-1")
    latest = ledger.events(run.run_id)[-1]["created_at_utc"]
    updated = ledger.get_run(run.run_id).updated_at_utc
    assert updated == latest
    from datetime import datetime
    clock = FakeClock(datetime.fromisoformat(latest.replace("Z", "+00:00")) + timedelta(seconds=30))
    outbox = PhoneNotificationOutbox(path, clock=clock)
    monitor = WorkflowMonitor(ledger, outbox, clock=clock)
    assert monitor.stale_runs(older_than_seconds=60) == ()
    outbox.close()
    ledger.close()

def test_manual_review_is_reported_as_outstanding_recovery_work(tmp_path):
    path = str(tmp_path / "manual-review.sqlite")
    ledger = WorkflowLedger(path)
    run = ledger.create_run("manual-review@1.0")
    ledger.transition(run.run_id, WorkflowStatus.RUNNING, idempotency_key="start")
    ledger.append_event(
        run.run_id, "task.submitted",
        {"task_id": "task-manual", "engine_id": "research", "operation": "unsafe",
         "state": "ACCEPTED", "action": "RESEARCH", "input_payload": {}, "workflow_step_id": "one"},
        idempotency_key="submit-manual",
    )
    ledger.append_event(
        run.run_id, "recovery.decision",
        {"task_id": "task-manual", "step_id": "one", "action": "MANUAL_REVIEW",
         "reason": "worker replay safety is unknown"},
        idempotency_key="manual-review-decision",
    )
    ledger.transition(run.run_id, WorkflowStatus.RECOVERY_REQUIRED, idempotency_key="recovery-required")
    from atl_core.observability import build_run_report
    report = build_run_report(ledger, run.run_id)
    assert report.task_states["MANUAL_REVIEW"] == 1
    assert report.outstanding_task_ids == ("task-manual",)
    outbox = PhoneNotificationOutbox(path)
    summary = WorkflowMonitor(ledger, outbox).summary()
    assert summary.recovery_required_task_count == 1
    outbox.close()
    ledger.close()

def test_worker_heartbeat_registry_detects_stale_instances_and_alerts_phone_only(tmp_path):
    from atl_core.monitoring import WorkerHeartbeatRegistry
    path = str(tmp_path / "worker-heartbeats.sqlite")
    now = datetime.now(timezone.utc)
    clock = FakeClock(now)
    ledger = WorkflowLedger(path)
    outbox = PhoneNotificationOutbox(path, clock=clock)
    heartbeats = WorkerHeartbeatRegistry(path, clock=clock)
    monitor = WorkflowMonitor(ledger, outbox, clock=clock, worker_heartbeats=heartbeats)

    heartbeats.heartbeat("research-worker", "instance-7", metadata={"host": "local"})
    assert monitor.stale_worker_instances(older_than_seconds=60) == ()
    clock.set(now + timedelta(minutes=3))
    stale = heartbeats.stale_instances(older_than_seconds=60)
    assert len(stale) == 1
    assert stale[0]["worker_id"] == "research-worker"
    assert monitor.stale_worker_instances(older_than_seconds=60) == ("research-worker/instance-7",)
    summary = monitor.summary(stale_worker_after_seconds=60)
    assert summary.stale_worker_instance_ids == ("research-worker/instance-7",)

    notification_ids = monitor.enqueue_phone_alerts(stale_after_seconds=60)
    assert len(notification_ids) == 1
    notification = outbox.get(notification_ids[0])
    assert notification["channel"] == "PHONE"
    assert notification["severity"] == "CRITICAL"
    assert "instance-7" in notification["body"]

    heartbeats.heartbeat("research-worker", "instance-7", metadata={"host": "local"})
    assert monitor.stale_worker_instances(older_than_seconds=60) == ()
    heartbeats.mark_stopped("research-worker", "instance-7", reason="clean shutdown")
    assert heartbeats.list_instances()[0]["status"] == "STOPPED"
    heartbeats.close()
    outbox.close()
    ledger.close()
