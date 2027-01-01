"""Operational task-state projection and bounded reports over the workflow event ledger."""
from dataclasses import dataclass
from collections import Counter
import json
from .workflow import WorkflowLedger

@dataclass(frozen=True)
class RuntimeReport:
    run_id:str
    event_count:int
    event_types:dict[str,int]
    task_states:dict[str,int]
    outstanding_task_ids:tuple[str,...]
    chain_valid:bool

def build_run_report(ledger:WorkflowLedger,run_id:str)->RuntimeReport:
    events=ledger.events(run_id)
    counts=dict(Counter(e["event_type"] for e in events))
    tasks={}
    for event in events:
        payload=json.loads(event["payload_json"])
        task_id=payload.get("task_id")
        if not task_id: continue
        if event["event_type"]=="task.submitted":
            tasks[task_id]="BLOCKED" if payload.get("state")=="BLOCKED" else "ACCEPTED"
        elif event["event_type"]=="task.started": tasks[task_id]="RUNNING"
        elif event["event_type"]=="task.completed": tasks[task_id]="COMPLETED"
        elif event["event_type"]=="task.failed": tasks[task_id]="FAILED"
        elif event["event_type"]=="task.recovery_required": tasks[task_id]="RECOVERY_REQUIRED"
        elif event["event_type"]=="task.cancelled": tasks[task_id]="CANCELLED"
        elif event["event_type"]=="task.skipped": tasks[task_id]="SKIPPED"
        elif event["event_type"]=="recovery.manual_review_required": tasks[task_id]="MANUAL_REVIEW"
        elif event["event_type"]=="recovery.decision" and payload.get("action")=="MANUAL_REVIEW": tasks[task_id]="MANUAL_REVIEW"
    state_counts=dict(Counter(tasks.values()))
    outstanding=tuple(sorted(task_id for task_id,state in tasks.items() if state in ("ACCEPTED","RUNNING","RECOVERY_REQUIRED","MANUAL_REVIEW")))
    return RuntimeReport(run_id,len(events),counts,state_counts,outstanding,ledger.verify_chain(run_id))
