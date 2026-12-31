"""Bounded operational reporting over the durable workflow event ledger."""
from dataclasses import dataclass
from collections import Counter
from .workflow import WorkflowLedger
@dataclass(frozen=True)
class RuntimeReport:
    run_id:str; event_count:int; event_types:dict[str,int]; chain_valid:bool
def build_run_report(ledger:WorkflowLedger,run_id:str)->RuntimeReport:
    events=ledger.events(run_id)
    return RuntimeReport(run_id,len(events),dict(Counter(e["event_type"] for e in events)),ledger.verify_chain(run_id))
