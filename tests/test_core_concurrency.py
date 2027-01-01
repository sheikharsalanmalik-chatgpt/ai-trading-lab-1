from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
import json
import sqlite3

import pytest

from atl_core.auth import HMACIdentityVerifier
from atl_core.governance import ApprovalStore
from atl_core.messaging import MessageBus
from atl_core.registry import AccessMode, CostStatus, PermissionStatus, SourceLifecycle, SourceRecord, SourceType
from atl_core.workflow import WorkflowLedger
from atl_core.persistence import RegistryStore
from atl_core.contracts import HandoffEnvelope


NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def source_record(name="Source"):
    return SourceRecord(
        source_id="source-1", source_name=name, operator="Provider",
        source_type=SourceType.EXCHANGE, canonical_url="https://example.com",
        coverage=("spot",), data_classes=("ohlcv",), access_mode=AccessMode.PUBLIC,
        permission_status=PermissionStatus.PERMITTED, cost_status=CostStatus.FREE,
        lifecycle_status=SourceLifecycle.ACTIVE, permitted_uses=("research",),
        adapter_id="adapter", adapter_version="1.0",
    )


def envelope():
    return HandoffEnvelope(
        event_id="event-1", run_id="run-1", source_engine="engine",
        record_type="finding", created_at_utc="2027-01-01T00:00:00Z",
        schema_version="1.0", status="READY", payload={"signal": "x"},
    )


def test_workflow_event_writes_serialize_across_independent_connections(tmp_path):
    path = str(tmp_path / "shared-workflow.sqlite")
    initial = WorkflowLedger(path)
    run = initial.create_run("concurrent-test", run_id="shared-run")
    initial.close()

    def append(index):
        ledger = WorkflowLedger(path)
        try:
            return ledger.append_event(
                "shared-run", "worker.completed", {"worker": index},
                idempotency_key=f"worker:{index}",
            )
        finally:
            ledger.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        event_ids = list(pool.map(append, range(24)))
    assert len(set(event_ids)) == 24

    verify = WorkflowLedger(path)
    assert len(verify.events(run.run_id)) == 25
    assert verify.verify_chain(run.run_id)
    verify.close()


def test_source_version_compare_and_swap_serializes_concurrent_writers(tmp_path):
    path = str(tmp_path / "shared-registry.sqlite")
    initial = RegistryStore(path)
    initial.put_source(source_record())
    initial.close()

    def update(name):
        store = RegistryStore(path)
        try:
            return store.put_source(
                source_record(name), expected_version=1, change_note=f"rename:{name}"
            )
        finally:
            store.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(update, "Source A"), pool.submit(update, "Source B")]
        outcomes = []
        for future in futures:
            try:
                outcomes.append(future.result())
            except ValueError as exc:
                outcomes.append(str(exc))
    assert outcomes.count(2) == 1
    assert sum(isinstance(value, str) and "version conflict" in value for value in outcomes) == 1

    final = RegistryStore(path)
    assert final.get_source_record("source-1")["version"] == 2
    assert len(final.list_source_versions("source-1")) == 2
    final.close()


def test_only_one_worker_can_claim_a_delivery_across_connections(tmp_path):
    path = str(tmp_path / "shared-bus.sqlite")
    clock = lambda: NOW
    first = MessageBus(path, clock=clock)
    second = MessageBus(path, clock=clock)
    first.subscribe("consumer")
    first.publish(envelope(), idempotency_key="publish-1")

    def claim(bus, worker):
        return bus.claim("consumer", worker_id=worker)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(claim, first, "worker-a")
        b = pool.submit(claim, second, "worker-b")
        results = [a.result(), b.result()]
    assert sorted(len(result) for result in results) == [0, 1]
    first.close()
    second.close()

def test_component_schema_versions_are_tracked_and_immutable(tmp_path):
    path = str(tmp_path / "all-stores.sqlite")
    clock = lambda: NOW
    verifier = HMACIdentityVerifier(
        b"shared-test-secret-at-least-32-bytes",
        issuer="test-idp", audience="test-lab", clock=clock,
    )
    stores = [
        WorkflowLedger(path),
        RegistryStore(path),
        ApprovalStore(path, verifier=verifier, clock=clock),
        MessageBus(path, clock=clock),
    ]
    try:
        rows = stores[0]._db.execute(
            "SELECT component,version FROM atl_schema_migrations ORDER BY component"
        ).fetchall()
        versions = {(row["component"], row["version"]) for row in rows}
        assert versions == {
            ("workflow_ledger", 1),
            ("registry_store", 2),
            ("approval_store", 2),
            ("message_bus", 1),
        }
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            stores[0]._db.execute(
                "DELETE FROM atl_schema_migrations WHERE component='workflow_ledger'"
            )
    finally:
        for store in stores:
            store.close()


def test_legacy_registry_current_row_is_backfilled_into_immutable_history(tmp_path):
    path = str(tmp_path / "legacy-registry.sqlite")
    record_json = json.dumps(asdict(source_record()), sort_keys=True, separators=(",", ":"))
    legacy = sqlite3.connect(path)
    legacy.execute("""
        CREATE TABLE sources(
            source_id TEXT PRIMARY KEY, record_json TEXT NOT NULL,
            version INTEGER NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    legacy.execute(
        "INSERT INTO sources(source_id,record_json,version) VALUES(?,?,?)",
        ("source-1", record_json, 7),
    )
    legacy.commit()
    legacy.close()

    migrated = RegistryStore(path)
    version = migrated.get_source_version("source-1", 7)
    assert version["change_note"] == "legacy_current_snapshot"
    assert version["record"]["source_name"] == "Source"
    assert migrated.get_source_record("source-1")["version"] == 7
    migrated.close()
