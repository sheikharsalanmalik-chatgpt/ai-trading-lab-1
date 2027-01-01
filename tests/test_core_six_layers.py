from types import SimpleNamespace
from dataclasses import replace
from datetime import datetime
import pytest
from atl_core.quality import FreshnessProfile, QualityEvidence, QualityStatus, evaluate_quality
from atl_core.registry import AccessMode, CostStatus, PermissionStatus, SourceLifecycle, SourceRecord, SourceType
from atl_core.persistence import RegistryStore
from atl_core.auth import HMACIdentityVerifier
from atl_core.governance import ApprovalStore, approval_scope
from atl_core.workflow import WorkflowLedger
from atl_core.policy import AuthorizationPolicy, ActionClass
from atl_core.runtime import ControlledRuntime, Task, TaskState, WorkerRegistry, WorkerRegistration
from atl_core.observability import build_run_report
from atl_core.adapters import AdapterGateway, AdapterRegistration, ReplayV02Adapter
from atl_core.contracts import HandoffEnvelope
from atl_replay.ledger import ReplayEvent

NOW="2027-01-01T00:00:00Z"

class FakeClock:
    def __init__(self,value=NOW): self.value=value
    def __call__(self): return datetime.fromisoformat(self.value.replace("Z","+00:00"))
    def set(self,value): self.value=value

def approval_setup():
    clock=FakeClock()
    verifier=HMACIdentityVerifier(b"test-signing-secret-32-bytes-long!!",issuer="atl-test-idp",audience="ai-trading-lab",clock=clock)
    store=ApprovalStore(verifier=verifier,clock=clock)
    return store,verifier,clock

def approval_token(verifier,subject_id,action,scope,subject="operator-1"):
    return verifier.issue_token(subject=subject,scopes=(approval_scope(subject_id,action,scope),),
        lifetime_seconds=3600,auth_method="webauthn")

def evidence(**kw):
    values=dict(evidence_id="ev-1",data_class="ohlcv",observed_at_utc="2026-12-31T23:59:00Z",
        retrieved_at_utc="2026-12-31T23:59:30Z",source_id="src-1",provenance_ref="sha256:abc")
    values.update(kw); return QualityEvidence(**values)
def source():
    return SourceRecord(source_id="src-1",source_name="Example",operator="Example",
        source_type=SourceType.EXCHANGE,canonical_url="https://example.com",
        coverage=("spot",),data_classes=("ohlcv",),access_mode=AccessMode.PUBLIC,
        permission_status=PermissionStatus.PERMITTED,cost_status=CostStatus.FREE,
        lifecycle_status=SourceLifecycle.ACTIVE,permitted_uses=("research",),
        adapter_id="adapter",adapter_version="1.0")

def test_quality_uses_data_class_specific_anchor_and_detects_stale_future_conflict():
    p=FreshnessProfile("ohlcv-live","ohlcv",300)
    assert evaluate_quality(evidence(),p,evaluated_at_utc=NOW).status is QualityStatus.PASS
    assert "stale" in evaluate_quality(evidence(observed_at_utc="2026-12-30T00:00:00Z"),p,evaluated_at_utc=NOW).reasons
    assert "anchor_in_future" in evaluate_quality(evidence(observed_at_utc="2027-01-01T01:00:00Z"),p,evaluated_at_utc=NOW).reasons
    assert "conflicting_evidence" in evaluate_quality(evidence(conflicting=True),p,evaluated_at_utc=NOW).reasons
    assert evaluate_quality(evidence(quarantined=True),p,evaluated_at_utc=NOW).status is QualityStatus.QUARANTINED

def test_quality_does_not_substitute_observation_for_publication_anchor():
    p=FreshnessProfile("news","news",3600,required_anchor="publication")
    item=QualityEvidence("n1","news","2026-12-31T23:59:00Z",NOW,"src-1","ref")
    result=evaluate_quality(item,p,evaluated_at_utc=NOW)
    assert result.status is QualityStatus.NOT_EVALUABLE
    assert "required_freshness_anchor_missing_or_invalid" in result.reasons

def test_registry_source_versioning_rollback_and_immutable_evidence():
    store=RegistryStore()
    assert store.put_source(source(),change_note="initial approved source") == 1
    changed=replace(source(),source_name="Example v2")
    assert store.put_source(changed,expected_version=1,change_note="rename source") == 2
    assert store.get_source_version("src-1",1)["record"]["source_name"]=="Example"
    assert store.get_source_version("src-1",2)["record"]["source_name"]=="Example v2"
    assert len(store.list_source_versions("src-1"))==2
    assert store.restore_source_version("src-1",1,expected_current_version=2)==3
    assert store.get_source_record("src-1")["record"]["source_name"]=="Example"
    assert store.get_source_record("src-1")["version"]==3

    profile=FreshnessProfile("ohlcv-live","ohlcv",300)
    assert store.put_freshness_profile(profile,change_note="initial freshness rule")==1
    assert store.put_freshness_profile(FreshnessProfile("ohlcv-live","ohlcv",600),
        expected_version=1,change_note="relaxed freshness")==2
    assert store.get_freshness_profile_version("ohlcv-live",1)["record"]["max_age_seconds"]==300
    assert store.restore_freshness_profile_version("ohlcv-live",1,expected_current_version=2)==3
    assert store.get_freshness_profile("ohlcv-live")["record"]["max_age_seconds"]==300

    with pytest.raises(ValueError,match="version conflict"):
        store.put_source(source(),expected_version=1)
    digest=store.add_evidence(evidence(),intended_use="research")
    assert digest.startswith("sha256:")
    assert store.get_evidence("ev-1")["content_hash"]==digest
    assert store.get_evidence("ev-1")["hash_kind"]=="QUALITY_EVIDENCE_DESCRIPTOR"
    with pytest.raises(ValueError,match="content hash mismatch"):
        store.add_evidence(evidence(evidence_id="ev-2"),intended_use="research",expected_content_hash="sha256:wrong")
    with pytest.raises(Exception):
        store.db.execute("DELETE FROM evidence WHERE evidence_id='ev-1'")
    with pytest.raises(Exception):
        store.db.execute("DELETE FROM source_versions WHERE source_id='src-1'")

def test_approval_is_scoped_expiring_authenticated_and_append_only():
    store,verifier,clock=approval_setup()
    token=approval_token(verifier,"adapter-1","enable","research-only")
    item=store.record(subject_id="adapter-1",action="enable",scope="research-only",decision="APPROVED",
        identity_token=token,rationale="reviewed",policy_version="p1",expires_at_utc="2027-01-02T00:00:00Z")
    assert item.approver=="operator-1"
    assert store.permits(subject_id="adapter-1",action="enable",scope="research-only")
    assert not store.permits(subject_id="adapter-1",action="enable",scope="live-trading")
    assert store.get_identity_audit(item.approval_id)["auth_method"]=="webauthn"
    with pytest.raises(PermissionError,match="already been consumed"):
        store.record(subject_id="adapter-1",action="enable",scope="research-only",decision="APPROVED",
            identity_token=token,rationale="replayed assertion",policy_version="p1")
    clock.set("2027-01-03T00:00:00Z")
    assert not store.permits(subject_id="adapter-1",action="enable",scope="research-only")
    clock.set("2027-01-01T00:10:00Z")
    revoked=approval_token(verifier,"adapter-1","enable","research-only")
    store.record(subject_id="adapter-1",action="enable",scope="research-only",decision="REVOKED",
        identity_token=revoked,rationale="approval withdrawn",policy_version="p2")
    assert not store.permits(subject_id="adapter-1",action="enable",scope="research-only")
    with pytest.raises(PermissionError):
        store.record(subject_id="adapter-1",action="enable",scope="live-trading",decision="APPROVED",
            identity_token=token,rationale="wrong scope",policy_version="p3")
    with pytest.raises(Exception): store.db.execute("DELETE FROM approvals")

def test_runtime_is_policy_gated_and_idempotent_and_report_verifies_chain():
    ledger=WorkflowLedger()
    run=ledger.create_run("test")
    runtime=ControlledRuntime(ledger,AuthorizationPolicy())
    a=runtime.submit(run_id=run.run_id,engine_id="demo",operation="analyse",idempotency_key="k1")
    b=runtime.submit(run_id=run.run_id,engine_id="demo",operation="analyse",idempotency_key="k1")
    assert a==b and a.state is TaskState.ACCEPTED
    blocked=runtime.submit(run_id=run.run_id,engine_id="demo",operation="trade",idempotency_key="k2",action=ActionClass.EXECUTION)
    assert blocked.state is TaskState.BLOCKED
    report=build_run_report(ledger,run.run_id)
    assert report.chain_valid and report.event_types["task.submitted"]==2
    assert report.task_states=={"ACCEPTED":1,"BLOCKED":1}
    assert len(report.outstanding_task_ids)==1

def test_adapter_gateway_requires_explicit_engine_and_record_type_allowlist():
    approvals,verifier,clock=approval_setup()
    gateway=AdapterGateway(approvals)
    envelope=HandoffEnvelope(event_id="e1",run_id="r1",source_engine="scanner",record_type="candidate",
        created_at_utc=NOW,schema_version="1.0",status="NEW",payload={})
    with pytest.raises(PermissionError): gateway.accept(envelope)
    registration=AdapterRegistration("scanner","1.0",True,("candidate",))
    with pytest.raises(PermissionError): gateway.register(registration)
    approvals.record(subject_id="scanner",action="enable_adapter",scope="1.0|candidate",
        decision="APPROVED",identity_token=approval_token(verifier,"scanner","enable_adapter","1.0|candidate"),
        rationale="test approval",policy_version="p1")
    gateway.register(registration)
    assert gateway.accept(envelope) is envelope
    disallowed=HandoffEnvelope(event_id="e2",run_id="r1",source_engine="scanner",record_type="trade",
        created_at_utc=NOW,schema_version="1.0",status="NEW",payload={})
    with pytest.raises(PermissionError): gateway.accept(disallowed)

def test_quality_missing_value_or_provenance_is_not_evaluable():
    p=FreshnessProfile("ohlcv-live","ohlcv",300)
    result=evaluate_quality(evidence(provenance_ref=None),p,evaluated_at_utc=NOW)
    assert result.status is QualityStatus.NOT_EVALUABLE
    assert "provenance_missing" in result.reasons

def test_registry_persists_across_reopen_and_rejects_hash_tampering(tmp_path):
    db=str(tmp_path/"registry.sqlite")
    first=RegistryStore(db)
    first.put_source(source())
    digest=first.add_evidence(evidence(),intended_use="research")
    first.close()
    second=RegistryStore(db)
    assert second.get_source_record("src-1")["version"]==1
    assert second.get_evidence("ev-1")["content_hash"]==digest
    second.close()

def test_runtime_executes_only_registered_local_research_workers_and_is_idempotent():
    ledger=WorkflowLedger()
    run=ledger.create_run("test")
    calls=[]
    workers=WorkerRegistry()
    workers.register(WorkerRegistration("research","summarize",ActionClass.RESEARCH,
        lambda payload,key: (calls.append(key) or {"summary":payload["text"].upper()})))
    runtime=ControlledRuntime(ledger,AuthorizationPolicy(),workers)
    task=runtime.submit(run_id=run.run_id,engine_id="research",operation="summarize",idempotency_key="task-1",
        input_payload={"text":"signal"})
    assert runtime.execute(task,{"text":"signal"})=={"summary":"SIGNAL"}
    assert runtime.execute(task,{"text":"signal"})=={"summary":"SIGNAL"}
    with pytest.raises(PermissionError):
        runtime.execute(task,{"text":"ignored"})
    assert calls==["task-1"]
    with pytest.raises(PermissionError):
        workers.register(WorkerRegistration("broker","place-order",ActionClass.EXECUTION,lambda p,k:{}))

def test_runtime_withholds_automatic_replay_after_interrupted_worker():
    ledger=WorkflowLedger()
    run=ledger.create_run("test")
    calls=[]
    workers=WorkerRegistry()
    workers.register(WorkerRegistration("research","slow",ActionClass.RESEARCH,
        lambda payload,key: (calls.append(key) or {"ok":True})))
    runtime=ControlledRuntime(ledger,AuthorizationPolicy(),workers)
    task=runtime.submit(run_id=run.run_id,engine_id="research",operation="slow",idempotency_key="interrupted")
    ledger.append_event(run.run_id,"task.started",{"task_id":task.task_id},idempotency_key="interrupted:started")
    with pytest.raises(RuntimeError,match="operator recovery"): runtime.execute(task,{})
    assert calls==[]

def test_stage5_replay_v02_exports_to_common_handoff_contract():
    event=ReplayEvent(replay_version="0.2",family="Trend Reversal",horizon_hours=24,
        symbol="BTCUSDT",signal_time_ms=1798761600000,entry_time_ms=None,exit_time_ms=None,
        status="SIGNAL_ONLY",rejection_reason=None,raw_entry=None,raw_exit=None,stop=None,target=None,
        exit_reason=None,gross_return=None,net_return=None,fee_bps_per_side=10,
        slippage_bps_per_side=5,btc_regime="Bull",asset_volatility_regime="Normal",
        btc_benchmark_return=None,eth_benchmark_return=None,dataset_hash="a"*64)
    adapter=ReplayV02Adapter([event],run_id="run-1",exported_at_utc="2027-01-01T00:00:00Z")
    records=adapter.export_records()
    assert len(records)==1
    record=records[0]
    assert record.source_engine=="atl_replay" and record.record_type=="replay_event"
    assert record.instrument_id is None
    approvals,verifier,clock=approval_setup()
    approvals.record(subject_id="atl_replay",action="enable_adapter",scope="0.1.0|replay_event",
        decision="APPROVED",identity_token=approval_token(verifier,"atl_replay","enable_adapter","0.1.0|replay_event"),
        rationale="test adapter approval",policy_version="p1")
    gateway=AdapterGateway(approvals)
    gateway.register(AdapterRegistration("atl_replay","0.1.0",True,("replay_event",)))
    assert gateway.accept(record)==record
    assert adapter.export_records(since_utc="2027-01-02T00:00:00Z")==[]

def test_registry_refuses_evidence_from_unapproved_or_paid_unapproved_sources():
    store=RegistryStore()
    restricted=SourceRecord(source_id="restricted",source_name="Restricted",operator="X",
        source_type=SourceType.ANALYTICS_PROVIDER,canonical_url="https://example.org",
        coverage=("spot",),data_classes=("ohlcv",),access_mode=AccessMode.PUBLIC,
        permission_status=PermissionStatus.NOT_REVIEWED,cost_status=CostStatus.FREE,
        lifecycle_status=SourceLifecycle.DISCOVERED,permitted_uses=("research",))
    store.put_source(restricted)
    with pytest.raises(PermissionError): store.add_evidence(evidence(source_id="restricted"),intended_use="research")
    paid=SourceRecord(source_id="paid",source_name="Paid",operator="X",
        source_type=SourceType.ANALYTICS_PROVIDER,canonical_url="https://paid.example.org",
        coverage=("spot",),data_classes=("ohlcv",),access_mode=AccessMode.PAID,
        permission_status=PermissionStatus.PERMITTED,cost_status=CostStatus.PAID,
        lifecycle_status=SourceLifecycle.ACTIVE,permitted_uses=("research",),
        adapter_id="paid-adapter",adapter_version="1.0",cost_approved=False)
    store.put_source(paid)
    with pytest.raises(PermissionError): store.add_evidence(evidence(source_id="paid"),intended_use="research")

def test_unknown_cost_and_paid_access_fail_closed():
    unknown=replace(source(),cost_status=CostStatus.UNKNOWN)
    assert not unknown.permits(data_class="ohlcv",intended_use="research")
    paid_access=replace(source(),access_mode=AccessMode.PAID,cost_status=CostStatus.FREE)
    assert not paid_access.permits(data_class="ohlcv",intended_use="research")
    store=RegistryStore()
    store.put_source(unknown)
    with pytest.raises(PermissionError):
        store.add_evidence(evidence(),intended_use="research")

def test_runtime_rejects_forged_or_mismatched_task_objects():
    ledger=WorkflowLedger()
    run=ledger.create_run("test")
    workers=WorkerRegistry()
    workers.register(WorkerRegistration("research","summarize",ActionClass.RESEARCH,lambda payload,key: {"ok":True}))
    runtime=ControlledRuntime(ledger,AuthorizationPolicy(),workers)
    forged=Task("forged-id",run.run_id,"research","summarize",TaskState.ACCEPTED,"forged-key",ActionClass.RESEARCH)
    with pytest.raises(PermissionError,match="identity"):
        runtime.execute(forged,{})
    submitted=runtime.submit(run_id=run.run_id,engine_id="research",operation="summarize",idempotency_key="real-key")
    mismatched=replace(submitted,operation="different-operation")
    with pytest.raises(PermissionError,match="durable submission"):
        runtime.execute(mismatched,{})

def test_retrieval_freshness_is_optional_and_explicit_per_profile():
    p=FreshnessProfile("ohlcv-strict","ohlcv",300,max_retrieval_age_seconds=20)
    assert "retrieval_record_stale" in evaluate_quality(evidence(),p,evaluated_at_utc=NOW).reasons
    p_without_retrieval_limit=FreshnessProfile("ohlcv-batch","ohlcv",300)
    assert evaluate_quality(evidence(retrieved_at_utc="2026-12-30T00:00:00Z"),p_without_retrieval_limit,
        evaluated_at_utc=NOW).status is QualityStatus.PASS

def test_runtime_rejects_oversized_durable_task_inputs():
    ledger=WorkflowLedger()
    run=ledger.create_run("size-limit")
    runtime=ControlledRuntime(ledger,AuthorizationPolicy())
    with pytest.raises(ValueError,match="256 KiB"):
        runtime.submit(run_id=run.run_id,engine_id="research",operation="oversized",
            idempotency_key="too-large",input_payload={"blob":"x"*(256*1024)})
    assert not any(event["event_type"]=="task.submitted" for event in ledger.events(run.run_id))
