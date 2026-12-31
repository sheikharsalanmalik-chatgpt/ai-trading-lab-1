import sqlite3
import pytest
from atl_core.workflow import IdempotencyConflict, WorkflowLedger, WorkflowStatus

def test_run_lifecycle_checkpoint_and_hash_chain():
    ledger = WorkflowLedger()
    run = ledger.create_run("daily_research", run_id="run-1")
    assert run.status is WorkflowStatus.QUEUED
    ledger.transition("run-1", WorkflowStatus.RUNNING, idempotency_key="start")
    ledger.record_checkpoint("run-1", "market_context", idempotency_key="checkpoint-1", cursor="page-4")
    final = ledger.transition("run-1", WorkflowStatus.COMPLETED, idempotency_key="finish")
    assert final.status is WorkflowStatus.COMPLETED
    assert [e["event_type"] for e in ledger.events("run-1")] == [
        "run.created", "run.transitioned", "workflow.checkpoint", "run.transitioned"]
    assert ledger.verify_chain("run-1")

def test_idempotent_retry_returns_original_event():
    ledger = WorkflowLedger()
    ledger.create_run("scan", run_id="run-1")
    first = ledger.append_event("run-1", "source.completed", {"count": 10}, idempotency_key="source:1")
    second = ledger.append_event("run-1", "source.completed", {"count": 10}, idempotency_key="source:1")
    assert first == second
    assert len(ledger.events("run-1")) == 2

def test_reusing_idempotency_key_with_different_payload_fails():
    ledger = WorkflowLedger()
    ledger.create_run("scan", run_id="run-1")
    ledger.append_event("run-1", "source.completed", {"count": 10}, idempotency_key="source:1")
    with pytest.raises(IdempotencyConflict):
        ledger.append_event("run-1", "source.completed", {"count": 11}, idempotency_key="source:1")

def test_invalid_lifecycle_transition_is_rejected():
    ledger = WorkflowLedger()
    ledger.create_run("scan", run_id="run-1")
    with pytest.raises(ValueError, match="invalid workflow transition"):
        ledger.transition("run-1", WorkflowStatus.COMPLETED, idempotency_key="skip")

def test_events_are_append_only():
    ledger = WorkflowLedger()
    ledger.create_run("scan", run_id="run-1")
    event_id = ledger.events("run-1")[0]["event_id"]
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        ledger._db.execute("DELETE FROM workflow_events WHERE event_id=?", (event_id,))
